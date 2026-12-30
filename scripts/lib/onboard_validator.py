"""Unified fail-closed Wave 2 factory validator and human provenance guard (M1, M7, H3).

Extracted from onboard_factory_v2.py to keep both modules cleanly under 250 lines.
Enforces strict repo containment on --config, auto-discovers monorepo `.factory/*/factory.yaml`
siblings, detects cross-factory prefix/coordinator/skill collisions, validates human `confirmed_by`
provenance (blocking LLM/bot tokens), enforces `<= 2 KB` per factory AGENTS.md block (warning when total AGENTS.md > 6 KB) without blocking legacy customer
prose, and runs the 4-rule Dockerfile linter.
"""
from __future__ import annotations

import pathlib
import re
import unicodedata
from typing import Any

import yaml

from scripts.lib.ci_gate import validate_ci_gate_and_commands
from scripts.lib.dockerfile_linter import validate_customer_dockerfile
from scripts.lib.github_preset import validate_github_preset
from scripts.lib.io_utils import assert_no_symlink_escape, assert_read_path_inside_repo, validate_safe_relative_path
from scripts.lib.model_routing import validate_factory_routing
from scripts.lib.onboard_roles import (
    PACK_PREFIXES,
    is_legacy_lean_kaizen_disable,
    normalize_overlay_role,
    valid_roles_for_pack,
)
from scripts.lib.onboard_tier_a import scan_tier_a_signals
from scripts.lib.schema_validator import validate_against_schema
from scripts.lib.sdd_preset import validate_sdd_preset

AGENTS_MD_MAX_BYTES = 6144
FACTORY_BLOCK_MAX_BYTES = 2048
ADVISORY_OVERLAY_SKILL_LINES = 500
AGENT_QUOTA_LIMIT_KEYS = ("max_agents_per_project", "max_never_suspend_agents_per_project")
AGENT_QUOTA_MAX_VALUE = 10_000
DEFAULT_CONCURRENT_ISSUES = 4
MAX_CONCURRENT_ISSUES_CEILING = 20
VETO_LABEL_MAX_LENGTH = 64
DEFAULT_VETO_LABELS: tuple[str, ...] = ("type:epic", "owner:human", "epic", "type/epic", "kind/epic")
_VETO_HTML_COMMENT_RE = re.compile(r"<!--(?:.*?-->|.*$)", re.DOTALL)
_VETO_INVISIBLE_RE = re.compile(r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\U000e0000-\U000e007f]")
LEGACY_MAX_WIP_ERROR = (
    "roster.max_wip was removed in v0.13.0 and is not converted automatically. "
    "Remove roster.max_wip and set limits.max_agents_per_project for active Hub containers "
    "and intake.max_concurrent_issues for issue concurrency."
)
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", re.DOTALL)
_LEADING_KNOWLEDGE_ID_RE = re.compile(r"^(?:##\s+|-\s+\*\*)((?:ADR|REQ)-\d{3,})\b")
FORBIDDEN_PROVENANCE_TOKENS = frozenset({
    "llm",
    "ai",
    "agent",
    "auto",
    "bot",
    "tbd",
    "todo",
    "unknown",
    "none",
    "placeholder",
    "gemini",
    "claude",
    "gpt",
    "openai",
    "anthropic",
    "copilot",
    "assistant",
})
TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")
FACTORY_BLOCK_RE = re.compile(
    r"<!-- gcp-fde-factory(?::[a-z0-9-]+)?:start -->.*?<!-- gcp-fde-factory(?::[a-z0-9-]+)?:end -->",
    re.DOTALL,
)


_FACTORY_MARKER_HINT_RE = re.compile(r"<!--\s*gcp-fde-factory\b", re.IGNORECASE)
_FENCE_OPEN_RE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)$")


def strip_commonmark_fences(text: str) -> str:
    """Removes line-anchored CommonMark fenced code blocks while preserving line endings and prose.

    Why: Both inspect_factory_blocks and Knowledge Plane ID drift scanning must ignore backtick
    and tilde fenced blocks identically to _find_unquoted_marker_spans in onboard_emitter.
    """
    visible: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        if not fence_char:
            fm = _FENCE_OPEN_RE.match(body)
            if fm and (fm.group(1)[0] == "~" or "`" not in fm.group(2)):
                fence_char = fm.group(1)[0]
                fence_len = len(fm.group(1))
                continue
            visible.append(line)
        elif re.match(r" {0,3}" + re.escape(fence_char) + r"{" + str(fence_len) + r",}[ \t]*$", body):
            fence_char = ""
            fence_len = 0
    return "".join(visible)


def inspect_factory_blocks(agents_text: str) -> tuple[list[str], list[str], list[int]]:
    """Strip fenced and inline code spans and return factory marker tags, blocks, and UTF-8 byte lengths.

    Why: Both validate_factory_repo and onboard_emitter must measure per-factory AGENTS.md blocks
    with the exact same line-anchored rule so emit never writes an invalid block.
    """
    prose_without_code = strip_commonmark_fences(agents_text)
    prose_without_code = re.sub(r"`[^`\n]+`", "", prose_without_code)
    all_marker_tags = re.findall(r"<!--\s*gcp-fde-factory\b[^>]*-->", prose_without_code, re.IGNORECASE)
    blocks = FACTORY_BLOCK_RE.findall(prose_without_code)
    block_sizes = [len(b.encode("utf-8")) for b in blocks]
    return all_marker_tags, blocks, block_sizes


def measure_factory_block_bytes(agents_text: str, scope_id: str = "") -> int | None:
    """Return the maximum UTF-8 prose byte size of blocks for scope_id, or None when absent.

    Why: Returning the maximum avoids under-counting when an earlier prose mention or tilde fence
    appears before the real block, and returning None prevents callers from treating a hidden block as 0 bytes.
    """
    _, blocks, block_sizes = inspect_factory_blocks(agents_text)
    start_tag = f"<!-- gcp-fde-factory:{scope_id}:start -->" if scope_id else "<!-- gcp-fde-factory:start -->"
    end_tag = f"<!-- gcp-fde-factory:{scope_id}:end -->" if scope_id else "<!-- gcp-fde-factory:end -->"
    matching = [sz for blk, sz in zip(blocks, block_sizes, strict=True) if blk.startswith(start_tag) and blk.endswith(end_tag)]
    return max(matching) if matching else None


def _load_pack_skill_names(pack: str) -> set[str]:
    """Reads installed pack skill names from packs/<pack>/pack.yaml when present on disk."""
    if not pack:
        return set()
    parents = pathlib.Path(__file__).resolve().parents
    repo_root = parents[2] if len(parents) > 2 else parents[-1]
    manifest = repo_root / "packs" / pack / "pack.yaml"
    if not manifest.is_file():
        return set()
    try:
        raw = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return set()
    if not isinstance(raw, dict):
        return set()
    return {
        str(item["name"])
        for item in (raw.get("project_skills") or [])
        if isinstance(item, dict) and item.get("name")
    }


def validate_overlay_skill_dir(
    skill_dir: pathlib.Path,
    pack_skill_names: set[str],
    *,
    declared_roles: list[str] | None = None,
    valid_roles: set[str] | frozenset[str] | None = None,
    disabled_roles: set[str] | frozenset[str] | None = None,
    pack: str = "",
) -> tuple[list[str], list[str]]:
    """Validates an overlay skill directory for both Shift-Left validate and Stage 03 apply.

    Fails closed on missing SKILL.md, pack skill name collision, YAML frontmatter `name`
    mismatching the directory basename, floating `gh://` URIs, or unknown target roles.
    Emits advisory warnings when SKILL.md exceeds 500 lines or targets a disabled role.
    """
    errors: list[str] = []
    warnings: list[str] = []
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return [f"Overlay skill missing SKILL.md: {skill_dir}"], warnings
    sname = skill_dir.name
    if sname in pack_skill_names:
        errors.append(f"Overlay skill '{sname}' collides with an installed pack skill name.")
    text = skill_md.read_text(encoding="utf-8")
    fm_match = _FRONTMATTER_RE.match(text)
    if fm_match:
        try:
            fm = yaml.safe_load(fm_match.group(1))
        except yaml.YAMLError as exc:
            errors.append(f"Overlay skill '{sname}' has invalid YAML frontmatter: {exc}")
            fm = None
        if isinstance(fm, dict) and fm.get("name") is not None:
            fm_name = str(fm["name"]).strip()
            if fm_name and fm_name != sname:
                errors.append(
                    f"Overlay skill '{sname}' frontmatter name '{fm_name}' does not match directory name '{sname}'."
                )
    if re.search(r"(?:^|\s)gh://", text):
        errors.append(f"Overlay skill '{sname}' contains a forbidden floating gh:// URI.")
    line_count = len(text.splitlines())
    if line_count > ADVISORY_OVERLAY_SKILL_LINES:
        warnings.append(
            f"Overlay skill '{sname}' has {line_count} lines (advisory guideline: <= {ADVISORY_OVERLAY_SKILL_LINES}; keep detailed references in sibling files)."
        )
    if declared_roles:
        effective_valid = valid_roles if valid_roles is not None else (valid_roles_for_pack(pack) if pack else None)
        norm_disabled = {
            normalize_overlay_role(r, pack) if pack else str(r).strip()
            for r in (disabled_roles or set())
        }
        for raw_r in declared_roles:
            norm_r = normalize_overlay_role(raw_r, pack) if pack else str(raw_r).strip()
            if effective_valid is not None and norm_r not in effective_valid:
                errors.append(
                    f"Overlay skill '{sname}' targets unknown role '{raw_r}' for pack '{pack or 'unknown'}'."
                )
            elif norm_r in norm_disabled:
                warnings.append(
                    f"Overlay skill '{sname}' targets role '{norm_r}' which is currently in roster.disabled_roles."
                )
    return errors, warnings


def validate_confirmed_by(profile: dict[str, Any]) -> list[str]:
    """Enforces human provenance in confirmed_by rejecting empty, short, or AI/bot tokens (M1)."""
    raw = str(profile.get("confirmed_by") or "").strip()
    if len(raw) < 3 or raw.lower() == "n/a":
        return ["confirmed_by is required and must identify the human PO or Engineer who approved onboarding."]
    tokens = [t for t in TOKEN_SPLIT_RE.split(raw.lower()) if t]
    if not tokens or any(tok in FORBIDDEN_PROVENANCE_TOKENS for tok in tokens):
        return [
            f"confirmed_by '{raw}' rejected as non-human or placeholder provenance. "
            "Record a real human name or email (for example 'Ana Silva <ana@example.com>')."
        ]
    return []


def validate_no_legacy_max_wip(profile: dict[str, Any]) -> list[str]:
    """Rejects removed roster.max_wip before schema validation so operators see the migration message."""
    roster = profile.get("roster")
    if isinstance(roster, dict) and "max_wip" in roster:
        return [LEGACY_MAX_WIP_ERROR]
    return []


def validate_agent_quotas(profile: dict[str, Any], *, source_label: str = "factory.yaml") -> list[str]:
    """Enforces strict int (rejecting bool and whole-number float such as 1.0) or null on project agent quotas."""
    limits = profile.get("limits")
    if not isinstance(limits, dict):
        return []
    errors: list[str] = []
    for quota_key in AGENT_QUOTA_LIMIT_KEYS:
        if quota_key not in limits:
            continue
        raw_q = limits.get(quota_key)
        if raw_q is None:
            continue
        if isinstance(raw_q, bool) or not isinstance(raw_q, int):
            errors.append(
                f"Invalid limits.{quota_key} in {source_label}. Use an integer 0..{AGENT_QUOTA_MAX_VALUE}, null, or omit."
            )
            continue
        if raw_q < 0 or raw_q > AGENT_QUOTA_MAX_VALUE:
            errors.append(
                f"Invalid limits.{quota_key} range in {source_label}. Allowed range is 0..{AGENT_QUOTA_MAX_VALUE}."
            )
    return errors


def _normalize_veto_key(raw: str) -> str:
    """Normalizes a veto label identically to scripts/delta-watcher/intake_models.py for floor deduplication."""
    normalized = unicodedata.normalize("NFKC", raw or "")
    cleaned = _VETO_HTML_COMMENT_RE.sub(" ", _VETO_INVISIBLE_RE.sub("", normalized))
    return " ".join(cleaned.split())[:VETO_LABEL_MAX_LENGTH].lower()


def merge_default_veto_labels(raw_labels: list[str] | tuple[str, ...] | None) -> list[str]:
    """Returns the union of DEFAULT_VETO_LABELS and repository labels so prereqs and Stage 03 never shrink the floor."""
    merged: list[str] = []
    seen: set[str] = set()
    extras = raw_labels if isinstance(raw_labels, (list, tuple)) else ()
    for raw in (*DEFAULT_VETO_LABELS, *extras):
        if not isinstance(raw, str):
            continue
        trimmed = raw.strip()
        key = _normalize_veto_key(trimmed)
        if trimmed and key and key not in seen:
            seen.add(key)
            merged.append(trimmed)
    return merged


def validate_intake_config(profile: dict[str, Any], *, source_label: str = "factory.yaml") -> list[str]:
    """Enforces strict integer max_concurrent_issues (rejecting bool and floats) and non-blank veto_labels entries."""
    intake = profile.get("intake")
    if intake is None:
        return []
    if not isinstance(intake, dict):
        return [f"Invalid intake section in {source_label}. Expected a YAML mapping."]
    errors: list[str] = []
    if "max_concurrent_issues" in intake:
        raw_cap = intake.get("max_concurrent_issues")
        if isinstance(raw_cap, bool) or not isinstance(raw_cap, int):
            errors.append(
                f"Invalid intake.max_concurrent_issues in {source_label}. "
                f"Use an integer 1..{MAX_CONCURRENT_ISSUES_CEILING}."
            )
        elif raw_cap < 1 or raw_cap > MAX_CONCURRENT_ISSUES_CEILING:
            errors.append(
                f"Invalid intake.max_concurrent_issues range in {source_label}. "
                f"Allowed range is 1..{MAX_CONCURRENT_ISSUES_CEILING}."
            )
    if "scope_label" in intake and intake.get("scope_label") is not None:
        raw_scope = intake.get("scope_label")
        if not isinstance(raw_scope, str) or (raw_scope and not all(0x20 <= ord(ch) <= 0x7E for ch in raw_scope)):
            errors.append(
                f"Invalid intake.scope_label in {source_label}. "
                "Use printable ASCII characters only so Terraform and Delta Watcher normalization match."
            )
    if "veto_labels" in intake:
        raw_veto = intake.get("veto_labels")
        if not isinstance(raw_veto, list):
            errors.append(f"Invalid intake.veto_labels in {source_label}. Expected a list of non-empty strings.")
        else:
            for idx, item in enumerate(raw_veto):
                if not isinstance(item, str) or len(item) > VETO_LABEL_MAX_LENGTH or not item.strip() or not _normalize_veto_key(item):
                    errors.append(
                        f"Invalid intake.veto_labels[{idx}] in {source_label}. "
                        f"Use a non-empty, non-blank string of at most {VETO_LABEL_MAX_LENGTH} characters."
                    )
    return errors


def check_v2_readiness(profile: dict[str, Any], schema_path: pathlib.Path) -> dict[str, Any]:
    """Validates a Wave 2 factory.yaml mapping against factory.schema.json and semantic rules (M7)."""
    # Strip ephemeral in-draft seed provenance before strict additionalProperties=false schema validation (N-1).
    clean_profile = {k: v for k, v in profile.items() if k != "x_seeded_from"}
    # Derive evaluation_pyramid.l1_offline from commands.test when l1_offline stays empty on non-Python drafts (P1-10).
    cmds_raw = clean_profile.get("commands") if isinstance(clean_profile.get("commands"), dict) else {}
    ep_raw = clean_profile.get("evaluation_pyramid") if isinstance(clean_profile.get("evaluation_pyramid"), dict) else None
    if ep_raw is not None and not str(ep_raw.get("l1_offline") or "").strip() and str(cmds_raw.get("test") or "").strip():
        clean_profile["evaluation_pyramid"] = {**ep_raw, "l1_offline": str(cmds_raw["test"]).strip()}
    # Check removed roster.max_wip, strict integer quotas, and intake types (JSON Schema integer allows 1.0) before schema validation.
    # Strip max_wip from the schema target only so other unknown roster keys stay reported.
    legacy_max_wip_errs = validate_no_legacy_max_wip(clean_profile)
    quota_errs = validate_agent_quotas(clean_profile)
    intake_errs = validate_intake_config(clean_profile)
    schema_target = dict(clean_profile)
    if legacy_max_wip_errs and isinstance(schema_target.get("roster"), dict):
        schema_target["roster"] = {k: v for k, v in schema_target["roster"].items() if k != "max_wip"}
    schema_issues = validate_against_schema(schema_target, schema_path)
    issues = legacy_max_wip_errs + quota_errs + intake_errs + schema_issues
    warnings: list[str] = []
    # Return early on structural schema errors so malformed types never trigger AttributeError (M7).
    if issues:
        return {"ready": False, "missing_or_weak": issues, "warnings": warnings}

    issues.extend(validate_confirmed_by(profile))
    issues.extend(validate_ci_gate_and_commands(profile))
    issues.extend(validate_github_preset(profile))
    issues.extend(validate_sdd_preset(profile))

    cmds = profile.get("commands") or {}
    if "configure lint command" in str(cmds.get("lint", "")):
        issues.append("commands.lint still contains the placeholder value. Confirm the real lint command.")
    if not str(cmds.get("test", "")).strip():
        issues.append("commands.test must not be empty. Confirm the canonical test command.")

    pack = str(profile.get("pack") or "")
    pack_prefix = PACK_PREFIXES.get(pack, pack)
    if pack == "generic":
        dt = str(profile.get("deploy_target") or "")
        if not dt:
            issues.append("Pack 'generic' requires an explicit 'deploy_target' (cloud-run, gke, custom, or none).")
        elif dt in ("agent-engine", "ces"):
            issues.append(f"Pack 'generic' does not support deploy_target '{dt}'. Use cloud-run, gke, custom, or none.")

    for list_key in ("invariants", "non_goals"):
        for idx, item in enumerate(profile.get(list_key) or []):
            if isinstance(item, str) and _FACTORY_MARKER_HINT_RE.search(item):
                issues.append(
                    f"{list_key}[{idx}] must not contain gcp-fde-factory HTML markers because they corrupt AGENTS.md block delimiting."
                )
            if isinstance(item, str) and "```" in item:
                issues.append(
                    f"{list_key}[{idx}] must not contain triple backticks because they break AGENTS.md marker scanning."
                )

    mono = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
    raw_subdir = mono.get("subdir")
    if isinstance(raw_subdir, str) and raw_subdir:
        subdir_err = validate_safe_relative_path(raw_subdir, "monorepo.subdir")
        if subdir_err:
            issues.append(subdir_err)
    if mono.get("enabled"):
        prefix = str(mono.get("agent_prefix") or "").strip()
        if not prefix or prefix == pack_prefix:
            issues.append(
                f"monorepo.enabled=true requires a unique monorepo.agent_prefix distinct from pack prefix '{pack_prefix}' (H3)."
            )

    roster = profile.get("roster") or {}
    intake_cfg = profile.get("intake") if isinstance(profile.get("intake"), dict) else {}
    raw_conc = intake_cfg.get("max_concurrent_issues")
    conc_issues = raw_conc if (isinstance(raw_conc, int) and not isinstance(raw_conc, bool)) else 4
    intake_active_or_explicit = bool(intake_cfg.get("enabled")) or ("max_concurrent_issues" in intake_cfg)
    if intake_active_or_explicit and conc_issues >= 4 and int(roster.get("reviewer_replicas") or 1) < 2:
        warnings.append(
            "intake.max_concurrent_issues >= 4 with reviewer_replicas < 2 may bottleneck PR reviews. Set reviewer_replicas: 2."
        )
    if intake_active_or_explicit and conc_issues > 4 and str(profile.get("autonomy") or "") == "supervised":
        warnings.append(
            f"intake.max_concurrent_issues={conc_issues} exceeds 4 under autonomy=supervised. "
            "Four concurrent issues on e2-standard-8 can start roughly 8 to 9 containers and increase human approval load."
        )
    limits_cfg = profile.get("limits") if isinstance(profile.get("limits"), dict) else {}
    raw_max_agents = limits_cfg.get("max_agents_per_project")
    if (
        intake_active_or_explicit
        and isinstance(raw_max_agents, int)
        and not isinstance(raw_max_agents, bool)
        and raw_max_agents > 0
        and conc_issues >= raw_max_agents
    ):
        warnings.append(
            f"intake.max_concurrent_issues ({conc_issues}) is >= limits.max_agents_per_project ({raw_max_agents}). "
            "Four concurrent issues on e2-standard-8 can start roughly 8 to 9 containers including coordinator, workers, and kaizen-analyst."
        )

    # Fail closed when daily Kaizen is active while kaizen-analyst is explicitly disabled (P0-4).
    # Warn rather than break existing v0.9.0 lean configs that auto-deferred kaizen-analyst (H-4).
    kaizen = profile.get("kaizen") if isinstance(profile.get("kaizen"), dict) else {}
    kz_enabled = True if kaizen.get("enabled") is None else bool(kaizen.get("enabled"))
    roster_preset = str(roster.get("preset") or "lean")
    kaizen_disabled_entries = [
        d
        for d in (roster.get("disabled_roles") or [])
        if (
            str(d["role"] if isinstance(d, dict) else d).strip()
            in ("kaizen-analyst", f"{pack_prefix}-kaizen-analyst")
        )
    ]
    if kz_enabled and kaizen_disabled_entries:
        if all(is_legacy_lean_kaizen_disable(d, roster_preset, pack) for d in kaizen_disabled_entries):
            warnings.append(
                "Legacy v0.9.0 lean config lists 'kaizen-analyst' in roster.disabled_roles while kaizen.enabled=true. "
                "Stage 03 auto-migrates this entry to keep daily Kaizen active; re-run scan --emit-draft to clean up factory.yaml."
            )
        else:
            issues.append(
                "kaizen.enabled is true while 'kaizen-analyst' is listed in roster.disabled_roles. "
                "Remove 'kaizen-analyst' from roster.disabled_roles (recommended, zero idle cost) "
                "or explicitly set kaizen.enabled: false."
            )

    if str(profile.get("git_support_tier") or "native_github") == "best_effort":
        intake = profile.get("intake") or {}
        if intake.get("enabled") and str(intake.get("provider") or "github") != "github":
            warnings.append("External Delta Watcher natively polls GitHub; non-GitHub hosts operate in best_effort manual mode.")

    return {"ready": len(issues) == 0, "missing_or_weak": issues, "warnings": warnings}


def discover_factory_configs(repo: pathlib.Path, explicit_config: pathlib.Path | None = None) -> list[pathlib.Path]:
    """Resolves explicit --config strictly inside repo, or discovers root / monorepo sibling factory configs (M7)."""
    if explicit_config is not None:
        raw_target = explicit_config if explicit_config.is_absolute() else (repo / explicit_config)
        safe = assert_read_path_inside_repo(repo, raw_target)
        return [safe]
    if (repo / ".factory" / "factory.yaml").is_file():
        return [assert_read_path_inside_repo(repo, repo / ".factory" / "factory.yaml")]
    siblings = sorted(
        assert_read_path_inside_repo(repo, p)
        for p in (repo / ".factory").glob("*/factory.yaml")
        if p.is_file()
    ) if (repo / ".factory").is_dir() else []
    if siblings:
        return siblings
    return [repo / ".factory" / "factory.yaml"]


def check_monorepo_sibling_collisions(
    repo: pathlib.Path,
    *,
    pending_config: tuple[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Scans factory configs (plus an optional pending emit config) for duplicate prefixes, coordinators, overlays, or intake watchers (H3, P0-3, M-6)."""
    factory_root = repo / ".factory"
    entries: list[tuple[str, dict[str, Any]]] = []
    pending_rel = pending_config[0] if pending_config else ""
    if factory_root.is_dir():
        candidates: list[pathlib.Path] = []
        root_cfg = factory_root / "factory.yaml"
        if root_cfg.is_file():
            candidates.append(root_cfg)
        candidates.extend(sorted(factory_root.glob("*/factory.yaml")))
        for cfg in candidates:
            try:
                safe = assert_read_path_inside_repo(repo, cfg)
                data = yaml.safe_load(safe.read_text(encoding="utf-8"))
            except (OSError, ValueError, yaml.YAMLError):
                continue
            if not isinstance(data, dict):
                continue
            rel = safe.relative_to(repo).as_posix()
            if pending_rel and rel == pending_rel:
                continue
            entries.append((rel, data))
    if pending_config is not None:
        entries.append(pending_config)

    seen_prefixes: dict[str, str] = {}
    seen_coords: dict[str, str] = {}
    seen_overlays: dict[str, str] = {}
    intake_enabled_entries: list[tuple[str, str, str]] = []
    errors: list[str] = []
    for rel, data in entries:
        mono = data.get("monorepo") if isinstance(data.get("monorepo"), dict) else {}
        prefix = str(mono.get("agent_prefix") or "").strip()
        if prefix:
            if prefix in seen_prefixes:
                if not pending_rel or pending_rel in (seen_prefixes[prefix], rel):
                    errors.append(f"Duplicate monorepo.agent_prefix '{prefix}' across {seen_prefixes[prefix]} and {rel}.")
            seen_prefixes[prefix] = rel
        coord = str((data.get("kaizen") or {}).get("coordinator_agent") or "").strip()
        if coord:
            if coord in seen_coords:
                if not pending_rel or pending_rel in (seen_coords[coord], rel):
                    errors.append(f"Duplicate kaizen.coordinator_agent '{coord}' across {seen_coords[coord]} and {rel}.")
            seen_coords[coord] = rel
        for ov in data.get("overlay_skills") or []:
            if isinstance(ov, dict) and ov.get("dir"):
                odir = str(ov["dir"])
                if odir in seen_overlays:
                    if not pending_rel or pending_rel in (seen_overlays[odir], rel):
                        errors.append(f"Duplicate overlay_skills dir '{odir}' across {seen_overlays[odir]} and {rel}.")
                seen_overlays[odir] = rel
        intake = data.get("intake") if isinstance(data.get("intake"), dict) else {}
        if bool(intake.get("enabled")):
            raw_scope = str(intake.get("scope_label") or "")
            intake_enabled_entries.append((rel, raw_scope, raw_scope.strip().lower()))
    intake_enabled_cfgs = [rel for rel, _, _ in intake_enabled_entries]
    if len(intake_enabled_entries) > 1 and (not pending_rel or pending_rel in intake_enabled_cfgs):
        missing_scope = [rel for rel, _, norm in intake_enabled_entries if not norm]
        non_ascii_scope = [rel for rel, raw, norm in intake_enabled_entries if norm and not all(0x20 <= ord(c) <= 0x7E for c in raw)]
        by_scope: dict[str, list[str]] = {}
        for rel, _, norm in intake_enabled_entries:
            if norm:
                by_scope.setdefault(norm, []).append(rel)
        dup_scopes = {s: rels for s, rels in by_scope.items() if len(rels) > 1}
        by_norm_path: dict[str, list[str]] = {}
        for rel, _, _ in intake_enabled_entries:
            norm_p = rel.strip().removeprefix("./").lstrip("/")
            by_norm_path.setdefault(norm_p, []).append(rel)
        dup_paths = {p: rels for p, rels in by_norm_path.items() if len(rels) > 1}
        reasons: list[str] = []
        if missing_scope:
            reasons.append(f"missing intake.scope_label in {', '.join(missing_scope)}")
        if non_ascii_scope:
            reasons.append(f"non-ASCII intake.scope_label in {', '.join(non_ascii_scope)}")
        for scope_val, rels in sorted(dup_scopes.items()):
            reasons.append(f"duplicate intake.scope_label '{scope_val}' (case-insensitive) in {', '.join(rels)}")
        for path_val, rels in sorted(dup_paths.items()):
            reasons.append(f"duplicate config path '{path_val}' in {', '.join(rels)}")
        if reasons:
            errors.append(
                f"Multiple factories enable intake.enabled=true ({', '.join(intake_enabled_cfgs)}): "
                + "; ".join(reasons)
                + ". Deploy Stage 02 var.delta_watchers (for_each) with distinct non-empty ASCII intake.scope_label values and distinct config paths, or keep intake enabled on at most one factory."
            )
    return errors


def _check_monorepo_sibling_collisions(repo: pathlib.Path) -> list[str]:
    """Backwards-compatible alias delegating to check_monorepo_sibling_collisions."""
    return check_monorepo_sibling_collisions(repo)


def _validate_single_config(
    repo: pathlib.Path,
    cfg_path: pathlib.Path,
    sdir: pathlib.Path,
    strict_dockerfile: bool,
) -> tuple[str, list[str], list[str]]:
    """Validates one factory.yaml config file, its links, REQ traceability, and Dockerfile."""
    errors: list[str] = []
    warnings: list[str] = []
    if not cfg_path.is_file():
        return "2", [f"Missing factory config: {cfg_path}"], warnings

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return "2", [f"{cfg_path} must contain a YAML mapping."], warnings

    ver = str(raw.get("schema_version") or "")
    if ver != "2":
        return ver or "unknown", [
            f"{cfg_path} declares unsupported schema_version '{ver or 'missing'}'. "
            "Only schema_version '2' (.factory/factory.yaml) is supported."
        ], warnings
    gate = check_v2_readiness(raw, sdir / "factory.schema.json")
    errors.extend(gate["missing_or_weak"])
    warnings.extend(gate["warnings"])
    if errors:
        return ver, errors, warnings

    # Cross-model premise (ADR-025, INV-24): fail closed when a reviewer shares the author family.
    errors.extend(validate_factory_routing(raw))
    errors.extend(validate_sdd_preset(raw, repo=repo))

    # Warn (non-blocking) when leading ADR/REQ definitions in .factory/[<prefix>/]knowledge/*.md drift from factory.yaml.
    knowledge_dir = cfg_path.parent / "knowledge"
    if knowledge_dir.is_dir() and not knowledge_dir.is_symlink():
        for fname, list_key, id_prefix in (
            ("requirements.md", "requirements", "REQ-"),
            ("decisions.md", "decisions", "ADR-"),
        ):
            doc_path = knowledge_dir / fname
            if not doc_path.is_file() or doc_path.is_symlink():
                continue
            try:
                safe_doc = assert_read_path_inside_repo(repo, doc_path)
                doc_text = safe_doc.read_text(encoding="utf-8", errors="ignore")
            except (OSError, ValueError):
                continue
            doc_ids: set[str] = set()
            for line in strip_commonmark_fences(doc_text).splitlines():
                hit = _LEADING_KNOWLEDGE_ID_RE.match(line)
                if hit and hit.group(1).startswith(id_prefix):
                    doc_ids.add(hit.group(1))
            cfg_ids = {
                str(item.get("id") or "").strip()
                for item in (raw.get(list_key) or [])
                if isinstance(item, dict) and str(item.get("id") or "").strip().startswith(id_prefix)
            }
            if doc_ids != cfg_ids:
                only_doc = sorted(doc_ids - cfg_ids)
                only_cfg = sorted(cfg_ids - doc_ids)
                diff_parts: list[str] = []
                if only_doc:
                    diff_parts.append(f"only in {fname}: {', '.join(only_doc)}")
                if only_cfg:
                    diff_parts.append(f"only in factory.yaml: {', '.join(only_cfg)}")
                repo_res = repo.resolve()
                warnings.append(
                    f"Knowledge Plane ID drift between {safe_doc.relative_to(repo_res).as_posix()} and "
                    f"{cfg_path.resolve().relative_to(repo_res).as_posix()} ({', '.join(diff_parts)})."
                )

    for src in raw.get("knowledge_sources") or []:
        try:
            target = assert_read_path_inside_repo(repo, repo / str(src))
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if not target.exists():
            errors.append(f"Broken knowledge_sources path: '{src}' does not exist.")

    req_ids = {str(r["id"]) for r in (raw.get("requirements") or []) if isinstance(r, dict) and r.get("id")}
    seen_tids: set[str] = set()
    for task in raw.get("waves") or []:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or "")
        if tid in seen_tids:
            errors.append(f"Duplicate Wave-1 task ID '{tid}'.")
        seen_tids.add(tid)
        for ref in task.get("req_ids") or []:
            if str(ref) not in req_ids:
                errors.append(f"Wave task '{tid}' references unknown requirement ID '{ref}'.")

    tc = raw.get("toolchain") if isinstance(raw.get("toolchain"), dict) else {}
    for df_key, bins in (
        ("dockerfile", list(tc.get("verify_binaries") or [])),
        ("tester_dockerfile", list(tc.get("tester_verify_binaries") or [])),
    ):
        df_rel = tc.get(df_key)
        if not df_rel:
            continue
        try:
            df_path = assert_no_symlink_escape(repo, repo / str(df_rel))
        except ValueError as exc:
            errors.append(str(exc))
            continue
        df_rep = validate_customer_dockerfile(df_path, strict=strict_dockerfile, verify_binaries=bins)
        if not df_rep["ok"]:
            errors.extend(df_rep["structural_errors"])
            errors.extend(f"[{f['code']}] {f['message']}" for f in df_rep["advisory_findings"])

    pack = str(raw.get("pack") or "")
    pack_skill_names = _load_pack_skill_names(pack)
    roster = raw.get("roster") if isinstance(raw.get("roster"), dict) else {}
    disabled_roles = {
        str(d["role"] if isinstance(d, dict) else d)
        for d in (roster.get("disabled_roles") or [])
    }
    for ov in raw.get("overlay_skills") or []:
        if not isinstance(ov, dict) or not ov.get("dir"):
            continue
        try:
            ov_dir = assert_read_path_inside_repo(repo, repo / str(ov["dir"]))
        except ValueError as exc:
            errors.append(str(exc))
            continue
        ov_roles = [str(r) for r in (ov.get("roles") or []) if str(r).strip()]
        ov_errs, ov_warns = validate_overlay_skill_dir(
            ov_dir,
            pack_skill_names,
            declared_roles=ov_roles or None,
            disabled_roles=disabled_roles,
            pack=pack,
        )
        errors.extend(ov_errs)
        warnings.extend(ov_warns)

    return ver, errors, warnings


def validate_factory_repo(
    repo_dir: pathlib.Path,
    *,
    config_path: pathlib.Path | None = None,
    schemas_dir: pathlib.Path | None = None,
    strict_dockerfile: bool = True,
) -> dict[str, Any]:
    """Unified fail-closed validator across single-factory and multi-factory monorepo layouts (M7, H3)."""
    repo = repo_dir.resolve()
    sdir = schemas_dir or (pathlib.Path(__file__).resolve().parent.parent.parent / "schemas")
    try:
        configs = discover_factory_configs(repo, config_path)
    except ValueError as exc:
        return {"ok": False, "config_path": str(config_path or ""), "errors": [str(exc)], "warnings": []}

    errors: list[str] = []
    warnings: list[str] = []
    schema_ver = "2"
    for cfg in configs:
        schema_ver, cfg_errs, cfg_warns = _validate_single_config(repo, cfg, sdir, strict_dockerfile)
        errors.extend(cfg_errs)
        warnings.extend(cfg_warns)

    errors.extend(_check_monorepo_sibling_collisions(repo))

    # Validate AGENTS.md size: hard-fail only when an individual factory block exceeds 2 KB.
    # Report customer-owned prose exceeding the 6 KB target as a warning rather than an error (M7, P1-4).
    agents_path = repo / "AGENTS.md"
    if not agents_path.is_file():
        errors.append("Missing AGENTS.md in repository root.")
    else:
        agents_bytes = agents_path.read_bytes()
        agents_text = agents_bytes.decode("utf-8", errors="ignore")
        # Fail closed on unbalanced or malformed gcp-fde-factory markers outside code spans so blocks cannot bypass the 2 KB cap (L3, R3).
        all_marker_tags, blocks, block_sizes = inspect_factory_blocks(agents_text)
        if len(all_marker_tags) != len(blocks) * 2:
            errors.append(
                f"Malformed or unbalanced gcp-fde-factory marker tags in AGENTS.md "
                f"(found {len(all_marker_tags)} marker tag(s) for {len(blocks)} complete block(s))."
            )
        factory_total_bytes = sum(block_sizes)
        max_block_bytes = max(block_sizes, default=0)
        customer_bytes = len(FACTORY_BLOCK_RE.sub("", agents_text).strip().encode("utf-8"))
        if max_block_bytes > FACTORY_BLOCK_MAX_BYTES:
            errors.append(
                f"Emitted factory overlay in AGENTS.md has a block of {max_block_bytes} bytes "
                f"(max {FACTORY_BLOCK_MAX_BYTES} bytes per factory block)."
            )
        elif len(agents_bytes) > AGENTS_MD_MAX_BYTES:
            warnings.append(
                f"Pre-existing customer AGENTS.md prose ({customer_bytes} B) plus {factory_total_bytes} B across "
                f"{len(blocks)} factory block(s) totals {len(agents_bytes)} B (above {AGENTS_MD_MAX_BYTES} B target). "
                "Consider trimming customer prose."
            )
        for cfg in configs:
            if cfg.is_file() and schema_ver == "2":
                rel_cfg = cfg.relative_to(repo).as_posix()
                if rel_cfg not in agents_text:
                    warnings.append(f"AGENTS.md does not reference '{rel_cfg}'.")

    for col in scan_tier_a_signals(repo)["skill_collisions"]:
        errors.append(f"Skill name collision: {col}.")

    return {
        "ok": len(errors) == 0,
        "schema_version": schema_ver,
        "config_path": str(configs[0]) if len(configs) == 1 else [str(c) for c in configs],
        "errors": errors,
        "warnings": warnings,
    }
