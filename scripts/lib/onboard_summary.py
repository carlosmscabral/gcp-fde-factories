"""Structured Factory Blueprint Summary builder and Markdown renderer for pre-emit PO sign-off.

Combines Tier-A brownfield discovery facts with PO/Engineering decisions (roles,
harnesses, per-role model tiers, thinking levels, cost limits, effective skills,
intake/Kaizen schedules, and planned file outputs) with zero jsonschema dependency,
and formats sanitized Markdown readouts neutralizing control chars and backtick breakouts (M5).
"""
from __future__ import annotations

import pathlib
import re
import unicodedata
from typing import Any

from scripts.lib.ci_gate import resolve_effective_ci_gate
from scripts.lib.github_preset import plan_github_preset, plan_shared_pr_template
from scripts.lib.io_utils import load_yaml
from scripts.lib.model_routing import build_default_harnesses_and_routing
from scripts.lib.onboard_factory_v2 import (
    DEFAULT_FACTORY_KAIZEN,
    DEFAULT_FACTORY_LIMITS,
    GENERATED_DOCKERFILE_HEADER,
    check_v2_readiness,
    compute_harness_config_prefix,
    effective_post_issue_updates,
    ensure_scion_gitignore_bytes,
    merge_factory_v2_config,
    resolve_conventions_skill_dir,
    resolve_factory_dir_rel,
)
from scripts.lib.onboard_parsers import detect_binaries_and_commands, detect_sdd_framework, detect_spec_knowledge_sources
from scripts.lib.onboard_roles import PACK_PREFIXES, normalize_overlay_role
from scripts.lib.onboard_tier_a import read_git_origin_url, scan_tier_a_signals
from scripts.lib.onboard_validator import (
    DEFAULT_CONCURRENT_ISSUES,
    DEFAULT_VETO_LABELS,
    check_monorepo_sibling_collisions,
    merge_default_veto_labels,
)
from scripts.lib.prereqs_renderer import build_summary_gcp_prerequisites
from scripts.lib.sdd_preset import plan_sdd_preset, resolve_sdd_mode

_BACKTICK_RUN_RE = re.compile(r"`+")

DEFAULT_LIMITS: dict[str, Any] = dict(DEFAULT_FACTORY_LIMITS)
DEFAULT_KAIZEN: dict[str, Any] = dict(DEFAULT_FACTORY_KAIZEN)


def _safe_bool(val: Any, default: bool = False) -> bool:
    """Parses booleans safely so string 'false' or '0' never evaluates truthy (L9)."""
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "yes", "1", "on"):
            return True
        if low in ("false", "no", "0", "off", ""):
            return False
    if isinstance(val, (int, float)):
        return bool(val)
    return default


def _safe_int(val: Any, default: int, field_name: str, warnings: list[str]) -> int:
    """Parses integer fields without crashing summary rendering and records invalid inputs (L9)."""
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        warnings.append(f"{field_name}: expected integer, got boolean {val!r}; showing default {default}.")
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        warnings.append(f"{field_name}: invalid integer {val!r}; showing default {default}.")
        return default


def find_pack_manifest(pack: str, explicit_manifest: pathlib.Path | None = None) -> pathlib.Path | None:
    """Locates packs/<pack>/pack.yaml relative to the repository root when available."""
    if explicit_manifest and explicit_manifest.is_file():
        return explicit_manifest
    cand = pathlib.Path(__file__).resolve().parent.parent.parent / "packs" / pack / "pack.yaml"
    return cand if cand.is_file() else None


def load_pack_skill_catalog(pack: str, pack_manifest: pathlib.Path | None = None) -> dict[str, Any]:
    """Reads project-wide skills and role-scoped skills declared by a Factory Pack."""
    manifest_path = find_pack_manifest(pack, pack_manifest)
    if manifest_path is None:
        return {"project_skills": [], "role_skills": {}}
    raw = load_yaml(manifest_path)
    if not isinstance(raw, dict):
        return {"project_skills": [], "role_skills": {}}
    project_skills = [
        str(item["name"])
        for item in (raw.get("project_skills") or [])
        if isinstance(item, dict) and item.get("attach_to_project") and item.get("name")
    ]
    role_skills = {
        str(tpl["name"]): [str(s) for s in (tpl.get("role_skills") or [])]
        for tpl in (raw.get("specialist_templates") or [])
        if isinstance(tpl, dict) and tpl.get("name")
    }
    return {"project_skills": project_skills, "role_skills": role_skills}


def _resolve_role_routing(role: str, routing: dict[str, dict[str, Any]], default_harness: str) -> dict[str, Any]:
    """Resolves effective harness, model tier, and thinking_level for one role."""
    fallback = routing.get("default") or {"harness": default_harness, "model": "extra-large", "thinking_level": 100}
    spec = routing.get(role) or fallback
    return {
        "harness": str(spec.get("harness") or fallback.get("harness") or default_harness),
        "model": str(spec.get("model") or fallback.get("model") or "extra-large"),
        "thinking_level": spec.get("thinking_level", fallback.get("thinking_level", 100)),
    }


def _normalize_disabled_roles(raw_disabled: list[Any]) -> list[dict[str, str]]:
    """Normalizes string or object disabled_roles entries into {role, reason} dicts."""
    out: list[dict[str, str]] = []
    for item in raw_disabled:
        if isinstance(item, dict) and item.get("role"):
            out.append({"role": str(item["role"]), "reason": str(item.get("reason") or "Disabled by PO")})
        elif item:
            out.append({"role": str(item), "reason": "Disabled by PO"})
    return out


def _needs_scion_gitignore(repo_dir: pathlib.Path | None) -> bool:
    """Returns True when emit will create or append Scion runtime ignores in .gitignore (P2-6, P2-L5)."""
    if repo_dir is None or not repo_dir.is_dir():
        return True
    gi = repo_dir / ".gitignore"
    if gi.is_symlink():
        return False
    existing = gi.read_bytes() if gi.is_file() else None
    return ensure_scion_gitignore_bytes(existing) is not None


def _needs_claude_bridge(repo_dir: pathlib.Path | None) -> bool:
    """Returns True when emit will create or update CLAUDE.md as an @AGENTS.md bridge (P2-6)."""
    if repo_dir is None or not repo_dir.is_dir():
        return True
    claude = repo_dir / "CLAUDE.md"
    if claude.is_symlink():
        return False
    if not claude.exists():
        return True
    if not claude.is_file():
        return False
    try:
        text = claude.read_bytes().decode("utf-8", errors="strict")
    except (OSError, UnicodeDecodeError):
        return False
    return "@AGENTS.md" not in text


def _is_preserved_custom_dockerfile(repo_dir: pathlib.Path | None, rel_path: str) -> bool:
    """Returns True when rel_path already holds a hand-authored Dockerfile on disk (L3, P2-L5)."""
    if not rel_path or repo_dir is None or not repo_dir.is_dir():
        return False
    cand = repo_dir / rel_path
    if cand.is_symlink() or not cand.is_file():
        return False
    return not cand.read_text(encoding="utf-8", errors="ignore").startswith(GENERATED_DOCKERFILE_HEADER)


def _mirrors_gemini_sibling(repo_dir: pathlib.Path | None) -> bool:
    """Matches onboard_emitter mirror_siblings predicate so planned_outputs lists GEMINI.md when mirrored (L2)."""
    if repo_dir is None or not repo_dir.is_dir():
        return False
    agents = repo_dir / "AGENTS.md"
    claude = repo_dir / "CLAUDE.md"
    gemini = repo_dir / "GEMINI.md"
    if not (agents.is_file() and claude.is_file() and gemini.is_file()):
        return False
    if agents.is_symlink() or claude.is_symlink() or gemini.is_symlink():
        return False
    raw = agents.read_bytes()
    return claude.read_bytes() == raw and gemini.read_bytes() == raw


def _collect_brownfield_inferred(profile: dict[str, Any], repo_dir: pathlib.Path | None) -> dict[str, Any]:
    """Combines profile-recorded discovery fields with live Tier-A signals when repo_dir is provided."""
    resolved_repo = repo_dir.resolve() if (repo_dir and repo_dir.is_dir()) else None
    tier_a = scan_tier_a_signals(resolved_repo) if resolved_repo else {}
    live_stacks: list[str] = []
    live_bins: list[str] = []
    if resolved_repo is not None:
        live_bins, _, live_stacks, _ = detect_binaries_and_commands(resolved_repo)
    gf = profile.get("git_flow") if isinstance(profile.get("git_flow"), dict) else {}
    mono = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
    ci_workflows = list(gf.get("workflows") or tier_a.get("ci_workflow_pointers") or [])
    task_wrappers = list(tier_a.get("task_wrappers") or [])
    monorepo_detected = bool(mono.get("enabled") or (tier_a.get("monorepo") or {}).get("detected"))
    runtime_versions = dict(tier_a.get("version_pins") or {})
    detected_binaries = list(profile.get("detected_binaries") or live_bins)
    ai_files_detected = list(profile.get("ai_files_detected") or tier_a.get("ai_files") or [])
    local_services = list(tier_a.get("local_services") or [])
    private_registries = list(tier_a.get("private_registries") or [])
    # Match onboard_scanner.is_greenfield (stacks, workflows, binaries, monorepo) when repo_dir is available (L1).
    if resolved_repo is not None:
        is_greenfield = (
            not live_stacks
            and not ci_workflows
            and not detected_binaries
            and not monorepo_detected
        )
    else:
        has_w0_scaffold = any(
            isinstance(g, dict) and str(g.get("id") or "") == "GAP-W0-SCAFFOLD"
            for g in (profile.get("wave_0") or [])
        )
        is_greenfield = (
            not ci_workflows
            and not detected_binaries
            and not monorepo_detected
            and not ai_files_detected
            and (has_w0_scaffold or not str((profile.get("commands") or {}).get("test") or "").strip())
        )
    return {
        "is_greenfield": is_greenfield,
        "git_host": str(tier_a.get("remote_host") or ("github" if profile.get("git_support_tier") == "native_github" else "unknown")),
        "git_support_tier": str(profile.get("git_support_tier") or tier_a.get("git_support_tier") or "native_github"),
        "base_branch": str(gf.get("base_branch") or "main"),
        "ci_platform": str(gf.get("ci_platform") or "none"),
        "ci_workflows": ci_workflows,
        "task_wrappers": task_wrappers,
        "monorepo_detected": monorepo_detected,
        "monorepo_tool": mono.get("tool") or (tier_a.get("monorepo") or {}).get("tool"),
        "runtime_versions": runtime_versions,
        "detected_binaries": detected_binaries,
        "missing_binaries": list(profile.get("missing_binaries") or []),
        "heavy_test_binaries": list(profile.get("heavy_test_binaries") or []),
        "ai_files_detected": ai_files_detected,
        "acknowledged_workspace_hazards": list(profile.get("acknowledged_workspace_hazards") or []),
        "local_services": local_services,
        "private_registries": private_registries,
        "tier_c_warnings": list(tier_a.get("tier_c_warnings") or []),
        "knowledge_sources": list(profile.get("knowledge_sources") or []),
    }


def build_blueprint_summary(
    profile: dict[str, Any],
    *,
    repo_dir: pathlib.Path | None = None,
    pack_manifest: pathlib.Path | None = None,
    replace_existing: bool = False,
    explicit_token_budgets: bool = False,
) -> dict[str, Any]:
    """Builds a structured Factory Blueprint Summary matching the exact v2 merge used by `emit` (H3, M6, L7-L9, L12)."""
    validation_warnings: list[str] = []
    preserved_day2_overrides: list[str] = []

    raw_pack = str(profile.get("pack") or "generic")
    raw_slug = str(profile.get("slug") or "app-factory")
    profile_with_defaults = {**profile, "pack": raw_pack, "slug": raw_slug}
    factory_dir_rel = resolve_factory_dir_rel(profile_with_defaults)
    conv_dir_rel = resolve_conventions_skill_dir(profile_with_defaults)

    # Run the exact same v2 Day-2 merge as `emit` so the signed-off summary never diverges from emitted factory.yaml (H3).
    effective = dict(profile_with_defaults)
    merged_coord = ""
    if str(profile.get("schema_version") or "2") == "2":
        effective, merged_coord, preserved_day2_overrides, routing_errs = merge_factory_v2_config(
            repo_dir.resolve() if (repo_dir and repo_dir.is_dir()) else None,
            profile_with_defaults,
            factory_dir_rel=factory_dir_rel,
            conv_dir_rel=conv_dir_rel,
            replace_existing=replace_existing,
            strict_routing=False,
            explicit_token_budgets=explicit_token_budgets,
        )
        validation_warnings.extend(routing_errs)
        # Validate schema readiness proactively so invalid drafts surface warnings before PO sign-off (L9).
        v2_schema = pathlib.Path(__file__).resolve().parent.parent.parent / "schemas" / "factory.schema.json"
        if v2_schema.is_file():
            try:
                readiness = check_v2_readiness(effective, v2_schema)
                if not readiness.get("ready"):
                    for msg in readiness.get("missing_or_weak") or []:
                        if msg not in validation_warnings:
                            validation_warnings.append(str(msg))
            except ImportError:
                pass
        # Surface the same sibling collision checks in PO sign-off that emit enforces (N-6).
        if repo_dir and repo_dir.is_dir():
            for col_err in check_monorepo_sibling_collisions(
                repo_dir.resolve(), pending_config=(f"{factory_dir_rel}/factory.yaml", effective)
            ):
                if col_err not in validation_warnings:
                    validation_warnings.append(col_err)

    pack = str(effective.get("pack") or "generic")
    pack_prefix = PACK_PREFIXES.get(pack, pack)
    slug = str(effective.get("slug") or "app-factory")
    diversity = str(effective.get("diversity_profile") or "cross-model")

    if isinstance(effective.get("harnesses"), dict) and isinstance(effective.get("model_routing"), dict) and merged_coord:
        harnesses = dict(effective["harnesses"])
        routing = dict(effective["model_routing"])
        # Show the cross-model gate result to the PO before emit, even for preserved Day-2 routing (ADR-025).
        try:
            build_default_harnesses_and_routing(diversity, raw_harnesses=harnesses, raw_routing=routing)
        except ValueError as exc:
            validation_warnings.append(str(exc))
    else:
        try:
            harnesses, routing = build_default_harnesses_and_routing(
                diversity_profile=diversity,
                raw_harnesses=effective.get("harnesses") if isinstance(effective.get("harnesses"), dict) else None,
                raw_routing=effective.get("model_routing") if isinstance(effective.get("model_routing"), dict) else None,
            )
        except ValueError as exc:
            validation_warnings.append(str(exc))
            harnesses = dict(effective.get("harnesses") or {"default": "antigravity-vertex", "claude_model_garden_enabled": False})
            routing = dict(effective.get("model_routing") or {})

    limits = {**DEFAULT_LIMITS, **(effective.get("limits") if isinstance(effective.get("limits"), dict) else {})}
    limits["auto_suspend_idle"] = _safe_bool(limits.get("auto_suspend_idle"), default=True)
    raw_tb = limits.get("token_budgets") if isinstance(limits.get("token_budgets"), dict) else None
    token_budgets_summary = (
        {
            "configured": True,
            "project_daily_tokens": (
                None
                if raw_tb.get("project_daily_tokens") is None
                else _safe_int(raw_tb.get("project_daily_tokens"), 0, "limits.token_budgets.project_daily_tokens", validation_warnings)
            ),
            "project_monthly_tokens": (
                None
                if raw_tb.get("project_monthly_tokens") is None
                else _safe_int(raw_tb.get("project_monthly_tokens"), 0, "limits.token_budgets.project_monthly_tokens", validation_warnings)
            ),
            "action": str(raw_tb.get("action") or "pause_new"),
            "unmeasured_harness_policy": str(raw_tb.get("unmeasured_harness_policy") or "allow"),
            "reset_window": "00:00 UTC (21:00 BRT)",
        }
        if raw_tb is not None
        else {
            "configured": False,
            "project_daily_tokens": 0,
            "project_monthly_tokens": 0,
            "action": "pause_new",
            "unmeasured_harness_policy": "allow",
            "reset_window": "00:00 UTC (21:00 BRT)",
        }
    )
    mono = effective.get("monorepo") if isinstance(effective.get("monorepo"), dict) else {}
    mono_enabled = _safe_bool(mono.get("enabled"), default=False)
    coord_prefix = str(mono.get("agent_prefix") or pack_prefix) if mono_enabled else pack_prefix
    raw_kaizen = effective.get("kaizen") if isinstance(effective.get("kaizen"), dict) else {}
    kaizen = {
        **DEFAULT_KAIZEN,
        "coordinator_agent": str(merged_coord or raw_kaizen.get("coordinator_agent") or f"{coord_prefix}-coordinator"),
        **raw_kaizen,
    }
    kaizen["enabled"] = _safe_bool(kaizen.get("enabled"), default=True)

    roster = effective.get("roster") if isinstance(effective.get("roster"), dict) else {}
    enabled_roles = [str(r) for r in (roster.get("enabled_roles") or [])]
    disabled_roles = _normalize_disabled_roles(list(roster.get("disabled_roles") or []))
    role_table = [
        {
            "role": role,
            # Match release_kit._prefixed_name so adk-deployer and gecx-eval-tester never double-prefix (P2-1).
            "template": role if role.startswith(f"{pack_prefix}-") else f"{pack_prefix}-{role}",
            **_resolve_role_routing(role, routing, str(harnesses.get("default") or "antigravity-vertex")),
        }
        for role in enabled_roles
    ]
    # Warn when cross-vendor diversity has zero enabled roles routed to claude-vertex (L12).
    if diversity == "cross-vendor" and role_table and not any(row["harness"] == "claude-vertex" for row in role_table):
        validation_warnings.append(
            "diversity_profile is 'cross-vendor' but 0 enabled roles route to 'claude-vertex'. "
            "Assign a reviewer/auditor role to 'claude-vertex' or switch diversity_profile to 'cross-model'."
        )

    catalog = load_pack_skill_catalog(pack, pack_manifest)
    excluded = [str(s) for s in (effective.get("exclude_skills") or [])]
    excluded_set = set(excluded)
    active_project_skills = [s for s in catalog["project_skills"] if s not in excluded_set]
    active_role_skills: dict[str, list[str]] = {
        role: [s for s in catalog["role_skills"].get(role, []) if s not in excluded_set]
        for role in enabled_roles
        if catalog["role_skills"].get(role)
    }

    custom_overlays: list[str] = []
    role_scoped_overlays: dict[str, list[str]] = {}
    for ov in effective.get("overlay_skills") or []:
        if not isinstance(ov, dict) or not ov.get("dir") or str(ov["dir"]) == conv_dir_rel:
            continue
        ov_dir = str(ov["dir"])
        ov_name = pathlib.PurePosixPath(ov_dir).name
        ov_roles = [normalize_overlay_role(str(r), pack) for r in (ov.get("roles") or []) if str(r).strip()]
        if ov_roles:
            custom_overlays.append(f"{ov_dir} (roles: {', '.join(ov_roles)})")
            for role in ov_roles:
                role_scoped_overlays.setdefault(role, []).append(ov_dir)
                if role in enabled_roles:
                    active_role_skills.setdefault(role, []).append(f"{ov_name} [overlay]")
        else:
            custom_overlays.append(ov_dir)
    overlay_skills = [f"{conv_dir_rel} (auto)", *custom_overlays]

    tc = effective.get("toolchain") if isinstance(effective.get("toolchain"), dict) else {}
    # Mirror emitter logic: heavy_test_binaries also builds an isolated tester image (L8).
    has_custom_df = bool(
        tc.get("dockerfile")
        or tc.get("tester_dockerfile")
        or effective.get("missing_binaries")
        or effective.get("heavy_test_binaries")
    )
    origin_url = read_git_origin_url(repo_dir.resolve()) if (repo_dir and repo_dir.is_dir()) else ""
    hc_prefix = compute_harness_config_prefix(pack, slug, mono, has_custom_df, origin_url=origin_url)

    planned_core_df = (
        str(tc.get("dockerfile"))
        if tc.get("dockerfile")
        else (f"{factory_dir_rel}/Dockerfile.customer" if effective.get("missing_binaries") else "")
    )
    planned_tester_df = (
        str(tc.get("tester_dockerfile"))
        if tc.get("tester_dockerfile")
        else (f"{factory_dir_rel}/Dockerfile.customer-tester" if effective.get("heavy_test_binaries") else "")
    )
    planned_outputs = [
        f"{factory_dir_rel}/factory.yaml",
        f"{factory_dir_rel}/coordinator-bootstrap-brief.md",
        f"{conv_dir_rel}/SKILL.md",
        "AGENTS.md (surgical <= 2 KB factory block)",
    ]
    if _mirrors_gemini_sibling(repo_dir):
        planned_outputs.extend(["CLAUDE.md (mirrored with AGENTS.md)", "GEMINI.md (mirrored with AGENTS.md)"])
    elif _needs_claude_bridge(repo_dir):
        planned_outputs.append("CLAUDE.md (@AGENTS.md bridge)")
    if _needs_scion_gitignore(repo_dir):
        planned_outputs.append(".gitignore (Scion runtime ignores)")
    if planned_core_df:
        suffix = " (preserved)" if _is_preserved_custom_dockerfile(repo_dir, planned_core_df) else ""
        planned_outputs.append(f"{planned_core_df}{suffix}")
    if planned_tester_df:
        suffix = " (preserved)" if _is_preserved_custom_dockerfile(repo_dir, planned_tester_df) else ""
        planned_outputs.append(f"{planned_tester_df}{suffix}")
    for key, fname in (("requirements", "requirements.md"), ("decisions", "decisions.md"), ("glossary", "glossary.md")):
        if effective.get(key):
            planned_outputs.append(f"{factory_dir_rel}/knowledge/{fname}")
    # Include .github/CODEOWNERS before the CI workflow when native_github has no existing CODEOWNERS (C2).
    has_existing_co = bool(
        repo_dir is not None
        and repo_dir.is_dir()
        and any((repo_dir / p).exists() or (repo_dir / p).is_symlink() for p in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"))
    )
    if str(effective.get("git_support_tier") or "native_github") == "native_github" and not has_existing_co:
        planned_outputs.append(".github/CODEOWNERS")
    existing_listed_wfs: set[str] = set()
    existing_github_preset = ""
    existing_sdd_mode = ""
    existing_git_support_tier = "native_github"
    existing_has_knowledge_sources = False
    cfg_rel = f"{factory_dir_rel}/factory.yaml"
    if repo_dir is not None and repo_dir.is_dir():
        ex_cfg_path = repo_dir / cfg_rel
        if ex_cfg_path.is_file() and not ex_cfg_path.is_symlink():
            try:
                ex_loaded = load_yaml(ex_cfg_path)
            except (OSError, ValueError):
                ex_loaded = {}
            if isinstance(ex_loaded.get("git_flow"), dict):
                existing_listed_wfs.update(
                    str(w).strip() for w in (ex_loaded["git_flow"].get("workflows") or []) if str(w).strip()
                )
                existing_github_preset = str(ex_loaded["git_flow"].get("github_preset") or "").strip().lower()
            existing_sdd_mode = resolve_sdd_mode(ex_loaded)
            existing_git_support_tier = str(ex_loaded.get("git_support_tier") or "native_github").strip().lower()
            existing_has_knowledge_sources = (not replace_existing) and isinstance(ex_loaded, dict) and "knowledge_sources" in ex_loaded
    resolved_repo_dir = repo_dir.resolve() if (repo_dir and repo_dir.is_dir()) else None
    ci_gate_plan = resolve_effective_ci_gate(
        resolved_repo_dir,
        effective,
        known_listed_workflows=existing_listed_wfs,
    )
    if ci_gate_plan["emit_workflow"] and ci_gate_plan["target_workflow"]:
        planned_outputs.append(str(ci_gate_plan["target_workflow"]))
    gp_plan = plan_github_preset(
        resolved_repo_dir,
        effective,
        existing_github_preset=existing_github_preset,
        current_config_rel=cfg_rel,
        manage_pr_template=False,
    )
    for _, _, rel in gp_plan["emit_files"]:
        planned_outputs.append(rel)
    if gp_plan["emit_workflow"] is not None:
        planned_outputs.append(str(gp_plan["emit_workflow"][2]))
    mono_sub_eff = str(mono.get("subdir") or "") if mono_enabled else ""
    det_sdd_specs = detect_spec_knowledge_sources(resolved_repo_dir, subdir=mono_sub_eff) if (resolved_repo_dir and resolve_sdd_mode(effective) != "none") else []
    det_sdd_fw = detect_sdd_framework(resolved_repo_dir, subdir=mono_sub_eff) if resolved_repo_dir else None
    sdd_plan = plan_sdd_preset(
        resolved_repo_dir,
        effective,
        existing_sdd_mode=existing_sdd_mode,
        current_config_rel=cfg_rel,
        detected_specs=det_sdd_specs,
        detected_sdd_framework=det_sdd_fw,
    )
    existing_eff_ks = {str(x) for x in (effective.get("knowledge_sources") or []) if str(x).strip()}
    sdd_auto_added_specs = (
        [
            src
            for src in det_sdd_specs
            if src not in existing_eff_ks and len(src) <= 160 and not any(ch in src for ch in ("\r", "\n", "`"))
        ]
        if (sdd_plan["active"] and det_sdd_specs and profile.get("knowledge_sources") is None and not existing_has_knowledge_sources)
        else []
    )
    pr_tpl_plan = plan_shared_pr_template(
        resolved_repo_dir,
        effective,
        current_config_rel=cfg_rel,
        existing_github_preset=existing_github_preset,
        existing_sdd_mode=existing_sdd_mode,
        existing_git_support_tier=existing_git_support_tier,
    )
    if pr_tpl_plan["emit_file"] is not None:
        planned_outputs.append(str(pr_tpl_plan["emit_file"][2]))
    if sdd_plan["emit_workflow"] is not None:
        planned_outputs.append(str(sdd_plan["emit_workflow"][2]))
    pr_tpl_superseded = pr_tpl_plan.get("superseded_files") or []
    if gp_plan["superseded_managed_workflows"] or sdd_plan["superseded_managed_workflows"] or pr_tpl_superseded:
        ci_gate_plan = {
            **ci_gate_plan,
            "superseded_managed_workflows": [
                *(ci_gate_plan.get("superseded_managed_workflows") or []),
                *gp_plan["superseded_managed_workflows"],
                *sdd_plan["superseded_managed_workflows"],
                *pr_tpl_superseded,
            ],
        }
    gp_preserved_all = [*gp_plan["preserved_files"], *pr_tpl_plan["preserved_files"], *gp_plan["preserved_workflows"]]
    if gp_plan["active"] and gp_preserved_all:
        validation_warnings.append(
            "git_flow.github_preset='issue-driven' preserved existing brownfield repository files/workflows untouched: "
            + ", ".join(gp_preserved_all)
        )
    sdd_preserved_all = [*sdd_plan["preserved_workflows"], *(pr_tpl_plan["preserved_files"] if not gp_plan["active"] else [])]
    if sdd_plan["active"] and sdd_preserved_all:
        validation_warnings.append(
            "sdd.mode='lite' preserved existing brownfield repository files/workflows untouched: "
            + ", ".join(sdd_preserved_all)
        )
    if pr_tpl_plan["action"] == "updated":
        validation_warnings.append(
            "Existing unchanged starter .github/PULL_REQUEST_TEMPLATE.md will be updated in place to match the repository-wide preset union."
        )
    if sdd_plan["active"] and sdd_plan["check_name"]:
        validation_warnings.append(
            f"SDD check '{sdd_plan['check_name']}' is advisory until added to a GitHub Ruleset (paired with CODEOWNERS or verdict-gate) and does not trigger on merge_group merge queues."
        )
    will_emit_verdict_wf = bool(
        ci_gate_plan["emit_workflow"] and ci_gate_plan.get("resolved_gate") == "verdict-gate"
    )
    # Surface an explicit sign-off prompt when generic auto downgrades to l1-only despite a cloud deploy target (LOW-F1-f).
    if ci_gate_plan["downgraded_with_deploy_target"]:
        validation_warnings.append(
            f"CI gate downgraded to 'l1-only' while deploy_target='{effective.get('deploy_target')}' because "
            "'test-engineer' is disabled. Confirm fast L1-only CI (no live cloud verdict) or enable "
            "'test-engineer' / set git_flow.ci_gate: verdict-gate."
        )
    if ci_gate_plan.get("inv07_manual_wiring_required"):
        src_gate = str(ci_gate_plan.get("manual_verdict_gate_source") or "")
        validation_warnings.append(
            f"INV-07 Verdict Gate is inactive on this brownfield '{pack}' repository because existing "
            f"unmanaged workflows were preserved (INV-12). Copy '{src_gate}' into .github/workflows/ or set "
            "git_flow.ci_gate: verdict-gate."
        )
    for mod_wf in ci_gate_plan.get("modified_legacy_workflows") or []:
        validation_warnings.append(
            f"Human-modified legacy factory workflow '{mod_wf}' was preserved untouched (INV-12). "
            "Migrate manually to the hardened onboarding bootstrap guard or git rm it before re-emitting."
        )
    req_delta = ci_gate_plan.get("required_check_delta") if isinstance(ci_gate_plan.get("required_check_delta"), dict) else {}
    if req_delta.get("remove") or req_delta.get("add"):
        rem = ", ".join(str(x) for x in (req_delta.get("remove") or [])) or "none"
        add = ", ".join(str(x) for x in (req_delta.get("add") or [])) or "none"
        validation_warnings.append(
            f"Day-2 CI gate transition: update GitHub ruleset required checks (remove: [{rem}], add: [{add}])."
        )
    l1_toolchain_caveat = ""
    if ci_gate_plan["resolved_gate"] == "l1-only" and (has_custom_df or effective.get("missing_binaries")):
        miss_str = ", ".join(str(b) for b in (effective.get("missing_binaries") or [])) or "custom Dockerfile tools"
        l1_toolchain_caveat = (
            f"{ci_gate_plan.get('target_workflow') or 'l1-ci.yml'} runs on stock ubuntu-latest without Layer-3 Dockerfile tools ({miss_str}). "
            "Add commands.install or stack setup-* actions if GitHub Actions lint/test needs those binaries."
        )

    existing_hub = _safe_bool(effective.get("existing_hub"), default=False)
    # Reflect Stage 03 template-enforced worker limits vs Hub-inherited globals and orchestrator exemptions (ADR-019, ADR-026).
    shared_hub_warning = (
        "existing_hub=true preserves Hub-global settings so sibling factories stay intact. "
        "Stage 03 stamps default_max_duration, default_max_turns, and default_max_model_calls onto project-scoped "
        "worker templates (keeping orchestrator templates with hub_role='full' such as coordinator and eng-manager "
        "exempt at 0s/400/800) and unsets project defaultMax* clamps. Project-scoped limits.token_budgets still "
        "reconcile fail-closed (requires SCION_HUB_TOKEN with quota:read/create/update/delete or --allow-missing-project-limits). "
        "auto_suspend_idle and lifecycle.* experiments stay inherited from Phase A platform-init."
        if existing_hub
        else None
    )
    raw_intake_cfg = effective.get("intake") if isinstance(effective.get("intake"), dict) else {}
    # Delegate default resolution to the shared SSOT helper so summary, brief, and Stage 03 never diverge (L1).
    post_issue_updates = effective_post_issue_updates(effective)
    intake_cfg = {
        **raw_intake_cfg,
        "enabled": _safe_bool(raw_intake_cfg.get("enabled"), default=False),
        "post_issue_updates": post_issue_updates,
    }
    hub_experiments = [
        "web.decisions",
        "hub.artifact_archive",
        "lifecycle.never_suspend",
        "hub.admin_managed_brokers",
        "tokenomics.usage_ledger",
        "tokenomics.token_budgets",
    ]
    # On shared Hubs, lifecycle.idle_suspend is managed once by Phase A platform-init rather than per-factory limits (L7).
    if existing_hub or limits.get("auto_suspend_idle", True):
        hub_experiments.insert(2, "lifecycle.idle_suspend")
    scion_platform_defaults = {
        "hub_scope_note": (
            "inherited from Phase A platform-init (existing_hub=true)"
            if existing_hub
            else "applied during Stage 03 apply (dedicated Hub)"
        ),
        "hub_experiments": hub_experiments,
        "hub_governance": {
            "gcp_iam_check_mode": "enforce (deny_unknown=fail-open)",
            "default_gcp_identity_mode": "block (project default SA: factory-worker, sandbox_janitor excluded)",
            "default_agent_role": "baseline (--role full only on coordinator and eng-manager)",
            "telemetry": "Cloud Telemetry GCP enabled on Hub project",
        },
        "project_and_container_defaults": {
            "coordinator_startup": "--never-suspend in standby (sciontool status blocked until PO confirms)",
            "vertex_env_injection": "--always (GOOGLE_GENAI_USE_VERTEXAI=true, AGY_ADC_AUTH=true, inference project/location)",
            "container_isolation": "non-root USER scion, core.hooksPath=/dev/null, HUSKY=0",
            "delta_watcher_rbac": (
                "delta-watcher-messenger (2 perms: agent.message, agent.read)"
                if _safe_bool(intake_cfg.get("enabled"), default=False)
                else "not registered (intake disabled)"
            ),
        },
    }

    reviewer_replicas = _safe_int(roster.get("reviewer_replicas"), 1, "roster.reviewer_replicas", validation_warnings)

    catalog_root = pathlib.Path(__file__).resolve().parent.parent.parent
    gcp_prerequisites, prereq_warn = build_summary_gcp_prerequisites(catalog_root, effective, existing_hub)
    if prereq_warn:
        validation_warnings.append(prereq_warn)

    # Starter CODEOWNERS emits a placeholder team handle (@<owner>/factory-maintainers), so keep GAP-CODEOWNERS open until confirmed (N8).
    will_resolve_codeowners = False
    return {
        "identity": {
            "slug": slug,
            "pack": pack,
            "pack_version": str(effective.get("pack_version") or ""),
            "confirmed_by": str(effective.get("confirmed_by") or "(pending human sign-off)"),
            "existing_hub": existing_hub,
            "mode": str(effective.get("mode") or "sandbox-direct"),
            "deploy_target": str(effective.get("deploy_target") or "none"),
            "autonomy": str(effective.get("autonomy") or "supervised"),
            "diversity_profile": diversity,
            "git_support_tier": str(effective.get("git_support_tier") or "native_github"),
            "mission": str(effective.get("mission") or "(pending)"),
            "non_goals": list(effective.get("non_goals") or []),
            "monorepo": mono if mono_enabled else {"enabled": False},
            "harness_config_prefix": hc_prefix,
        },
        "brownfield_inferred": _collect_brownfield_inferred(effective, repo_dir),
        "harnesses": harnesses,
        "roles_and_models": {
            "preset": str(roster.get("preset") or "lean"),
            "reviewer_replicas": reviewer_replicas,
            "enabled": role_table,
            "disabled": disabled_roles,
        },
        "cost_and_limits": {
            "limits": limits,
            "token_budgets": token_budgets_summary,
            "usd_pricing_disclosure": (
                "All USD figures in PR comments and Kaizen snapshots are public Vertex AI "
                "list-price estimates only and are not Cloud Billing invoices (ADR-026)."
            ),
            "shared_hub_limits_warning": shared_hub_warning,
            "kaizen": kaizen,
            "intake": intake_cfg,
        },
        "skills": {
            "project_skills": active_project_skills,
            "role_skills": active_role_skills,
            "overlay_skills": overlay_skills,
            "role_scoped_overlays": role_scoped_overlays,
            "excluded_skills": excluded,
        },
        "verification_and_toolchain": {
            "commands": effective.get("commands") or {},
            "ci_gate": ci_gate_plan,
            "github_preset": {
                "requested": gp_plan["requested"],
                "active": gp_plan["active"],
                "recommended_preset": gp_plan["recommended_preset"],
                "emit_files": [rel for _, _, rel in gp_plan["emit_files"]],
                "emit_workflow": gp_plan["emit_workflow"][2] if gp_plan["emit_workflow"] is not None else "",
                "preserved_files": [*gp_plan["preserved_files"], *pr_tpl_plan["preserved_files"]],
                "preserved_workflows": gp_plan["preserved_workflows"],
                "superseded_managed_workflows": gp_plan["superseded_managed_workflows"],
                "check_name": gp_plan["check_name"],
            },
            "sdd": {
                "requested": sdd_plan["requested"],
                "active": sdd_plan["active"],
                "specs_root": sdd_plan["specs_root"],
                "emit_workflow": sdd_plan["emit_workflow"][2] if sdd_plan["emit_workflow"] is not None else "",
                "preserved_workflows": sdd_plan["preserved_workflows"],
                "preserved_files": pr_tpl_plan["preserved_files"],
                "pr_template_action": pr_tpl_plan["action"],
                "superseded_managed_workflows": sdd_plan["superseded_managed_workflows"],
                "check_name": sdd_plan["check_name"],
                "detected_specs": sdd_plan["detected_specs"],
                "auto_added_specs": sdd_auto_added_specs,
                "detected_sdd_framework": sdd_plan["detected_sdd_framework"],
            },
            "l1_toolchain_caveat": l1_toolchain_caveat,
            "evaluation_pyramid": effective.get("evaluation_pyramid") or {},
            "toolchain": tc,
            "planned_dockerfile": planned_core_df,
            "planned_tester_dockerfile": planned_tester_df,
            "not_verifiable_in_sandbox": list(effective.get("not_verifiable_in_sandbox") or []),
        },
        "scion_platform_defaults": scion_platform_defaults,
        "gcp_prerequisites": gcp_prerequisites,
        "backlog": {
            "wave_0_open": len([
                g
                for g in (effective.get("wave_0") or [])
                if isinstance(g, dict)
                and g.get("status", "open") != "done"
                and not (will_emit_verdict_wf and g.get("id") == "GAP-VERDICT-CI")
                and not (will_resolve_codeowners and g.get("id") == "GAP-CODEOWNERS")
            ]),
            "wave_1_tasks": len(effective.get("waves") or []),
            "invariants": list(effective.get("invariants") or []),
        },
        "planned_outputs": planned_outputs,
        "preserved_day2_overrides": preserved_day2_overrides,
        # Deduplicate repeated ADR-025 or readiness warnings while preserving first-seen order (P2-2).
        "validation_warnings": list(dict.fromkeys(validation_warnings)),
        "editable_before_signoff": True,
    }


def _strip_unsafe_chars(value: Any) -> str:
    """Removes CR/LF, ASCII/C1 control chars, and invisible Unicode format/bidi/tag characters (M5)."""
    raw = str(value).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    cleaned = "".join(
        ch for ch in raw if unicodedata.category(ch) not in ("Cc", "Cf", "Zl", "Zp")
    )
    return " ".join(cleaned.split())


def _md_cell(value: Any) -> str:
    """Formats untrusted prose safely for single-line Markdown bullets or table cells (M5)."""
    return _strip_unsafe_chars(value).replace("|", r"\|")


def _md_code(value: Any, *, in_table: bool = False) -> str:
    """Wraps untrusted text in an adaptive CommonMark backtick fence that cannot break out (M5)."""
    text = _strip_unsafe_chars(value)
    if in_table:
        text = text.replace("|", r"\|")
    runs = _BACKTICK_RUN_RE.findall(text)
    fence = "`" * (max((len(r) for r in runs), default=0) + 1)
    if text.startswith("`") or text.endswith("`") or (len(fence) > 1 and (text.startswith(" ") or text.endswith(" "))):
        return f"{fence} {text} {fence}"
    return f"{fence}{text}{fence}"


def _compact_list(items: list[Any], limit: int = 6) -> str:
    """Formats a list compactly with a (+N more) suffix so summary tables stay scannable."""
    vals = [_strip_unsafe_chars(item) for item in items if item]
    vals = [v for v in vals if v]
    if not vals:
        return "none"
    if len(vals) <= limit:
        return ", ".join(vals)
    return ", ".join(vals[:limit]) + f" (+{len(vals) - limit} more)"


def _format_kv_map(mapping: dict[str, Any] | None) -> str:
    """Formats a small key/value dict cleanly without injecting newlines or raw control chars."""
    if not mapping:
        return "{}"
    parts = [f"{_strip_unsafe_chars(k)}={_strip_unsafe_chars(v)}" for k, v in mapping.items()]
    return "{" + ", ".join(parts) + "}"


def render_scan_sanity_check_markdown(scan_facts: dict[str, Any]) -> str:
    """Renders an upfront Brownfield Discovery Sanity Check right after `scan` completes."""
    tier_a = scan_facts.get("tier_a") or {}
    gf = scan_facts.get("git_flow") or {}
    mono = scan_facts.get("monorepo") or {}
    rec = scan_facts.get("recommended_pack") or {}
    cmds = scan_facts.get("commands") or {}
    hazards = [f for f in (scan_facts.get("advisory_findings") or []) if isinstance(f, dict) and f.get("blocking")]

    mono_desc = f"yes ({_md_code(mono.get('tool') or 'custom', in_table=True)})" if mono.get("detected") else "no (single repo)"
    repo_name = pathlib.Path(str(scan_facts.get("repo_path") or ".")).name
    stacks_txt = ", ".join(_strip_unsafe_chars(s) for s in (scan_facts.get("stacks") or [])) or "none"
    wrappers_txt = ", ".join(_strip_unsafe_chars(w) for w in (tier_a.get("task_wrappers") or [])) or "none"
    det_bins = ", ".join(_strip_unsafe_chars(b) for b in (scan_facts.get("detected_binaries") or [])) or "none"
    miss_bins = ", ".join(_strip_unsafe_chars(b) for b in (scan_facts.get("missing_binaries") or [])) or "none"
    heavy_bins = ", ".join(_strip_unsafe_chars(b) for b in (scan_facts.get("heavy_test_binaries") or [])) or "none"

    is_greenfield = bool(scan_facts.get("is_greenfield"))
    heading = (
        f"# Greenfield Target Check ({_md_code(repo_name)})"
        if is_greenfield
        else f"# Brownfield Discovery Sanity Check ({_md_code(repo_name)})"
    )
    check_prompt = (
        "- **PO / Tech Lead Greenfield Check:** Repository has no existing stack manifests or CI workflows yet. Confirm the target stack, commands, deploy target, and Wave-0 scaffold before answering Block 1 and Block 2."
        if is_greenfield
        else "- **PO / Tech Lead Sanity Check:** Confirm whether any inferred stack, Git/CI structure, binary, or AI file above is wrong or missing before answering Block 1 and Block 2."
    )
    sel_pack = scan_facts.get("selected_pack") or rec.get("pack") or "generic"
    rec_pack = rec.get("pack") or sel_pack
    pack_txt = (
        f"selected pack: {_md_code(sel_pack, in_table=True)} (recommended: {_md_code(rec_pack, in_table=True)})"
        if sel_pack != rec_pack
        else f"recommended pack: {_md_code(sel_pack, in_table=True)}"
    )
    lines = [
        heading,
        "",
        "| Signal | Inferred by Tier-A Scan |",
        "| :--- | :--- |",
        f"| **Stacks & Runtime Pins** | {_md_code(stacks_txt, in_table=True)} · pins: {_md_code(_format_kv_map(scan_facts.get('runtime_versions')), in_table=True)} |",
        f"| **Repo & Monorepo Layout** | {mono_desc} · {pack_txt} · deploy: {_md_code(scan_facts.get('suggested_deploy_target') or 'none', in_table=True)} |",
        f"| **Git & CI Structure** | host {_md_code(tier_a.get('remote_host') or 'unknown', in_table=True)} ({_md_code(scan_facts.get('git_support_tier') or 'best_effort', in_table=True)}) · base {_md_code(gf.get('base_branch') or 'main', in_table=True)} · CI {_md_code(gf.get('ci_platform') or 'none', in_table=True)} · workflows: `{len(tier_a.get('ci_workflow_pointers') or [])}` · wrappers: {_md_code(wrappers_txt, in_table=True)} |",
        f"| **Binaries (Detected / Missing / Heavy)** | detected: {_md_code(det_bins, in_table=True)} · missing: {_md_code(miss_bins, in_table=True)} · heavy: {_md_code(heavy_bins, in_table=True)} |",
        f"| **Inferred Commands** | lint: {_md_code(cmds.get('lint') or '', in_table=True)} · test: {_md_code(cmds.get('test') or '', in_table=True)} · build: {_md_code(cmds.get('build') or 'none', in_table=True)} · e2e: {_md_code(cmds.get('e2e') or 'none', in_table=True)} |",
        f"| **Pre-Existing AI Files & Collisions** | AI files: {_md_code(_compact_list(scan_facts.get('ai_files_detected') or [], 5), in_table=True)} · skill collisions: {_md_code(_compact_list(scan_facts.get('skill_collisions') or [], 5), in_table=True)} |",
        f"| **Workspace Hazards & Warnings** | blocking hazards: `{len(hazards)}` · local services: {_md_code(_compact_list(tier_a.get('local_services') or [], 5), in_table=True)} · private registries: {_md_code(_compact_list(tier_a.get('private_registries') or [], 5), in_table=True)} · Tier-C warnings: `{len(tier_a.get('tier_c_warnings') or [])}` |",
        f"| **Knowledge Sources** | {_md_code(_compact_list(scan_facts.get('knowledge_sources') or [], 6), in_table=True)} |",
        "",
        check_prompt,
    ]
    return "\n".join(lines) + "\n"


def render_blueprint_markdown(summary: dict[str, Any]) -> str:
    """Renders a structured Blueprint Summary into a sanitized single-screen Markdown sign-off readout."""
    ident = summary["identity"]
    bf = summary["brownfield_inferred"]
    rm = summary["roles_and_models"]
    cl = summary["cost_and_limits"]
    lim = cl["limits"]
    kz = cl["kaizen"]
    intake = cl["intake"]
    sk = summary["skills"]
    vt = summary["verification_and_toolchain"]
    cmds = vt["commands"]
    bl = summary["backlog"]
    sd = summary.get("scion_platform_defaults") or {}
    sd_gov = sd.get("hub_governance") or {}
    sd_proj = sd.get("project_and_container_defaults") or {}
    preserved_day2 = list(summary.get("preserved_day2_overrides") or [])
    val_warnings = list(summary.get("validation_warnings") or [])

    pack_ref = f"{ident['pack']}@{ident['pack_version']}"
    non_goals_txt = ", ".join(_md_cell(ng) for ng in ident["non_goals"]) if ident["non_goals"] else "(none declared)"
    is_greenfield = bool(bf.get("is_greenfield"))
    sec1_heading = (
        "## 1. Greenfield Target Check (Inferred from Repo)"
        if is_greenfield
        else "## 1. Brownfield Discovery Sanity Check (Inferred from Repo)"
    )
    mono_ident = ident.get("monorepo") if isinstance(ident.get("monorepo"), dict) else {}
    mono_scope_lines = (
        [
            f"- **Monorepo Scope:** subdir {_md_code(mono_ident.get('subdir') or '(repo root)')} | agent_prefix {_md_code(mono_ident.get('agent_prefix') or '(unset)')}"
        ]
        if mono_ident.get("enabled")
        else []
    )
    lines = [
        f"# Factory Blueprint Summary ({_md_code(ident['slug'])})",
        "",
        sec1_heading,
        f"- **Git & CI:** host {_md_code(bf['git_host'])} ({_md_code(bf['git_support_tier'])}) | base {_md_code(bf['base_branch'])} | CI {_md_code(bf['ci_platform'])} | workflows `{len(bf['ci_workflows'])}` | wrappers {_md_code(', '.join(_strip_unsafe_chars(w) for w in bf['task_wrappers']) or 'none')}",
        f"- **Repo Structure:** monorepo `{str(bf['monorepo_detected']).lower()}` ({_md_code(bf['monorepo_tool'] or 'single-repo')}) | runtime pins {_md_code(_format_kv_map(bf['runtime_versions']))}",
        f"- **Binaries:** detected {_md_code(', '.join(_strip_unsafe_chars(b) for b in bf['detected_binaries']) or 'none')} | missing {_md_code(', '.join(_strip_unsafe_chars(b) for b in bf['missing_binaries']) or 'none')} | heavy {_md_code(', '.join(_strip_unsafe_chars(b) for b in bf['heavy_test_binaries']) or 'none')}",
        f"- **Pre-Existing AI & Hazards:** AI files {_md_code(', '.join(_strip_unsafe_chars(a) for a in bf['ai_files_detected']) or 'none')} | acknowledged hazards `{len(bf['acknowledged_workspace_hazards'])}` | local services {_md_code(', '.join(_strip_unsafe_chars(s) for s in bf['local_services']) or 'none')} | private registries {_md_code(', '.join(_strip_unsafe_chars(r) for r in bf['private_registries']) or 'none')}",
        "",
        "## 2. Identity, Scope, and Cloud Boundary",
        f"- **Pack:** {_md_code(pack_ref)} | **Mode:** {_md_code(ident['mode'])} | **Deploy:** {_md_code(ident['deploy_target'])} | **Autonomy:** {_md_code(ident['autonomy'])}",
        *mono_scope_lines,
        f"- **Hub Topology:** `existing_hub={str(ident['existing_hub']).lower()}` | **Harness Prefix:** {_md_code(ident['harness_config_prefix'])} | **Diversity:** {_md_code(ident['diversity_profile'])}",
        f"- **Default Harness:** {_md_code(summary['harnesses']['default'])} (Claude Model Garden: `{str(summary['harnesses']['claude_model_garden_enabled']).lower()}`)",
        *(
            [
                "- **Diversity Recommendation (`ADR-025`):** `cross-vendor` (Gemini writes + Claude on Vertex Model Garden reviews, zero hardcoded model IDs) is recommended for production. Keep `cross-model` (`extra-large` vs `medium`) when partner models are restricted, or run `fde-factory doctor --mode pre-hub` to verify Claude readiness."
            ]
            if ident["diversity_profile"] == "cross-model"
            else []
        ),
        f"- **Mission:** {_md_cell(ident['mission'])}",
        f"- **Non-Goals:** {non_goals_txt}",
        f"- **Approver (`confirmed_by`):** {_md_code(ident['confirmed_by'])}",
        "",
        f"## 3. Team Roster, Harnesses, and Per-Role Model Routing (`preset: {_strip_unsafe_chars(rm['preset'])}`, `reviewer_replicas: {rm['reviewer_replicas']}`)",
        "| Role | Template | Harness | Model Tier / ID | Thinking |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for row in rm["enabled"]:
        lines.append(
            f"| {_md_code(row['role'], in_table=True)} | {_md_code(row['template'], in_table=True)} | "
            f"{_md_code(row['harness'], in_table=True)} | {_md_code(row['model'], in_table=True)} | "
            f"{_md_code(row['thinking_level'], in_table=True)} |"
        )
    if rm["disabled"]:
        lines.append(f"- **Disabled Roles ({len(rm['disabled'])}):** {', '.join(_md_code(d['role']) for d in rm['disabled'])}")

    tb = cl.get("token_budgets") if isinstance(cl.get("token_budgets"), dict) else {}
    daily_cap = tb.get("project_daily_tokens")
    monthly_cap = tb.get("project_monthly_tokens")
    daily_txt = f"{daily_cap:,}" if isinstance(daily_cap, int) and daily_cap > 0 else "unlimited"
    monthly_txt = f"{monthly_cap:,}" if isinstance(monthly_cap, int) and monthly_cap > 0 else "unlimited"
    tb_action = _strip_unsafe_chars(tb.get("action") or "pause_new")
    tb_unmeasured = _strip_unsafe_chars(tb.get("unmeasured_harness_policy") or "allow")
    tb_reset = _strip_unsafe_chars(tb.get("reset_window") or "00:00 UTC (21:00 BRT)")
    usd_note = cl.get("usd_pricing_disclosure") or (
        "All USD figures in PR comments and Kaizen snapshots are public Vertex AI list-price estimates only and are not Cloud Billing invoices (ADR-026)."
    )

    def _fmt_quota(key: str) -> str:
        if key not in lim:
            return "unmanaged"
        val = lim.get(key)
        if val is None:
            return "remove override (null)"
        if val == 0 and not isinstance(val, bool):
            return "0 (unlimited)"
        return _strip_unsafe_chars(val)

    lines.extend([
        "",
        "## 4. Cost Controls, Limits, Intake, and Schedules",
        f"- **Agent Limits:** `max_duration={_strip_unsafe_chars(lim['default_max_duration'])}` | `max_turns={_strip_unsafe_chars(lim['default_max_turns'])}` | `max_model_calls={_strip_unsafe_chars(lim['default_max_model_calls'])}` | `auto_suspend_idle={str(lim['auto_suspend_idle']).lower()}`",
        f"- **Project Agent Quotas:** `max_agents_per_project={_fmt_quota('max_agents_per_project')}` | `max_never_suspend_agents_per_project={_fmt_quota('max_never_suspend_agents_per_project')}`",
        f"- **Scion Native Token Budgets (`ADR-026`):** `daily={daily_txt}` | `monthly={monthly_txt}` | `action={tb_action}` | `unmeasured={tb_unmeasured}` (resets `{tb_reset}`)",
        f"- **USD Estimate Disclosure:** {_md_cell(usd_note)}",
    ])
    if cl["shared_hub_limits_warning"]:
        lines.append(f"- **Shared-Hub Warning:** {_md_cell(cl['shared_hub_limits_warning'])}")
    lines.append(
        f"- **Kaizen Schedule:** `enabled={str(kz.get('enabled', True)).lower()}` | {_md_code(kz.get('schedule_cron'))} ({_md_cell(kz.get('time_zone'))}) -> {_md_code(kz.get('coordinator_agent'))}"
    )
    if intake.get("enabled"):
        scope_suffix = f" | scope {_md_code(intake['scope_label'])}" if str(intake.get("scope_label") or "").strip() else ""
        eff_provider = str(intake.get("provider") or "github")
        eff_label = str(intake.get("release_label") or "factory:ready")
        raw_cap = intake.get("max_concurrent_issues")
        cap_txt = (
            _md_code(raw_cap)
            if (isinstance(raw_cap, int) and not isinstance(raw_cap, bool))
            else f"`{DEFAULT_CONCURRENT_ISSUES}` (default)"
        )
        eff_cron = str(intake.get("cadence_cron") or "*/5 * * * *")
        raw_veto = intake.get("veto_labels")
        default_list = list(DEFAULT_VETO_LABELS)
        if isinstance(raw_veto, list):
            merged_veto = merge_default_veto_labels(raw_veto)
            veto_codes = ", ".join(_md_code(v) for v in merged_veto)
            if not raw_veto:
                veto_desc = f"repo `[]` -> floor union ({len(merged_veto)}): {veto_codes}"
            elif merged_veto == default_list:
                veto_desc = f"default ({len(merged_veto)}): {veto_codes}"
            else:
                veto_desc = f"floor union ({len(default_list)} default + {len(merged_veto) - len(default_list)} extra): {veto_codes}"
        else:
            veto_codes = ", ".join(_md_code(v) for v in default_list)
            veto_desc = f"default ({len(default_list)}): {veto_codes}"
        lines.append(
            f"- **External Delta Watcher:** `enabled=true` | provider {_md_code(eff_provider)} | label {_md_code(eff_label)}{scope_suffix} | cap {cap_txt} | cron {_md_code(eff_cron)}"
        )
        lines.append(
            f"- **Delta Watcher Veto Floor:** {veto_desc} (reducing the default floor requires an explicit Stage 02 Terraform edit)"
        )
        if ident.get("existing_hub") or bf.get("monorepo_detected"):
            lines.append(
                "- **Delta Watcher Multi-Factory Mode:** Stage 02 supports multiple External Delta Watcher jobs per Hub via `var.delta_watchers` (`for_each`) with isolated GCS cursors. Keep `enable_delta_watcher = true` in Stage 01, and declare a distinct non-empty ASCII `intake.scope_label` on every intake-enabled factory sharing one repository."
            )
    else:
        lines.append("- **External Delta Watcher:** `enabled=false` (manual trigger via Scion Hub Chat)")
    post_issue_updates = effective_post_issue_updates({"git_support_tier": ident.get("git_support_tier"), "intake": intake})
    if ident.get("git_support_tier") == "best_effort":
        issue_note = (
            "skipped automatically on `best_effort` non-GitHub hosting"
            if post_issue_updates
            else "disabled on `best_effort` hosting (updates stay in Scion Web Chat)"
        )
    elif post_issue_updates:
        issue_note = "1 kickoff comment + bounded milestone updates with `<!-- scion-factory -->` (`INV-19`)"
    else:
        issue_note = "disabled (updates stay in Scion Web Chat)"
    lines.append(
        f"- **GitHub Issue Updates (`intake.post_issue_updates`):** `{str(post_issue_updates).lower()}` ({issue_note})"
    )

    lines.extend([
        "",
        "## 5. Effective Skills",
        f"- **Project-Wide Pack Skills:** {', '.join(_md_code(s) for s in sk['project_skills']) or '(none)'}",
        f"- **Overlay Skills:** {', '.join(_md_code(s) for s in sk['overlay_skills']) or '(none)'}",
        f"- **Excluded Skills:** {', '.join(_md_code(s) for s in sk['excluded_skills']) or '(none)'}",
    ])
    if sk["role_skills"]:
        lines.append(
            "- **Role-Scoped Skills:** "
            + " | ".join(f"{_md_code(r)}: {', '.join(_md_cell(x) for x in sl)}" for r, sl in sk["role_skills"].items())
        )

    verify_bins = [_strip_unsafe_chars(v) for v in (vt["toolchain"].get("verify_binaries") or [])]
    tester_verify_bins = [_strip_unsafe_chars(v) for v in (vt["toolchain"].get("tester_verify_binaries") or [])]
    core_df = vt["toolchain"].get("dockerfile") or (
        f"{vt['planned_dockerfile']} (planned)" if vt.get("planned_dockerfile") else ""
    )
    tester_df = vt["toolchain"].get("tester_dockerfile") or (
        f"{vt['planned_tester_dockerfile']} (planned)" if vt.get("planned_tester_dockerfile") else ""
    )
    teardown_suffix = f" | teardown {_md_code(cmds['teardown'])}" if str(cmds.get("teardown") or "").strip() else ""
    not_verifiable = [str(item) for item in (vt.get("not_verifiable_in_sandbox") or []) if str(item).strip()]
    ci_gate = vt.get("ci_gate") if isinstance(vt.get("ci_gate"), dict) else {}
    ci_gate_lines: list[str] = []
    if ci_gate:
        req_g = _md_code(ci_gate.get("requested") or "auto")
        res_g = _md_code(ci_gate.get("resolved_gate") or "none")
        ci_gate_lines.append(
            f"- **CI Gate (`git_flow.ci_gate`):** requested {req_g} -> resolved {res_g} ({_md_cell(ci_gate.get('reason') or '')})"
        )
        superseded_wfs = list(ci_gate.get("superseded_managed_workflows") or [])
        if superseded_wfs:
            rm_cmds = ", ".join(_md_code(item["command"]) for item in superseded_wfs if isinstance(item, dict) and item.get("command"))
            if rm_cmds:
                ci_gate_lines.append(f"- **Superseded Managed Workflows (remove manually):** {rm_cmds}")
    l1_caveat = str(vt.get("l1_toolchain_caveat") or "").strip()
    if l1_caveat:
        ci_gate_lines.append(f"- **L1 CI Toolchain Note:** {_md_cell(l1_caveat)}")
    gp_info = vt.get("github_preset") if isinstance(vt.get("github_preset"), dict) else {}
    if gp_info and (gp_info.get("active") or gp_info.get("requested") not in ("", "none") or gp_info.get("superseded_managed_workflows") or gp_info.get("preserved_workflows")):
        gp_parts = [f"requested {_md_code(gp_info.get('requested') or 'none')}"]
        if gp_info.get("preserved_files") or gp_info.get("preserved_workflows"):
            gp_parts.append("existing brownfield conventions preserved")
        if gp_info.get("active"):
            gp_parts.append("run `fde-factory onboard sync-github --repo . --apply` for missing labels")
            if gp_info.get("check_name"):
                gp_parts.append(f"link `Closes #N` in onboarding PR for `{gp_info['check_name']}`")
        ci_gate_lines.append(f"- **GitHub Preset (`git_flow.github_preset`):** {' · '.join(gp_parts)}")
    sdd_info = vt.get("sdd") if isinstance(vt.get("sdd"), dict) else {}
    if sdd_info and (sdd_info.get("active") or sdd_info.get("requested") not in ("", "none") or sdd_info.get("superseded_managed_workflows") or sdd_info.get("preserved_workflows") or sdd_info.get("detected_sdd_framework")):
        sdd_parts = [f"mode {_md_code(sdd_info.get('requested') or 'none')}"]
        if sdd_info.get("specs_root"):
            sdd_parts.append(f"specs_root {_md_code(sdd_info['specs_root'])}")
        if sdd_info.get("detected_sdd_framework"):
            sdd_parts.append(f"detected {_md_code(sdd_info['detected_sdd_framework'])} (preserved untouched)")
        if sdd_info.get("pr_template_action") == "updated":
            sdd_parts.append("starter PR template updated in place")
        elif sdd_info.get("preserved_files") or sdd_info.get("preserved_workflows"):
            sdd_parts.append("existing brownfield SDD files/workflows preserved")
        if sdd_info.get("auto_added_specs"):
            sdd_parts.append(f"adds specs to `knowledge_sources`: {_md_code(_compact_list(sdd_info['auto_added_specs'], 5))}")
        elif sdd_info.get("detected_specs"):
            sdd_parts.append(f"detected specs: {_md_code(_compact_list(sdd_info['detected_specs'], 5))}")
        if sdd_info.get("active"):
            if sdd_info.get("check_name"):
                sdd_parts.append(f"check `{sdd_info['check_name']}` (no `merge_group` trigger)")
            elif sdd_info.get("preserved_workflows"):
                sdd_parts.append("enforced by preserved existing workflow (no managed workflow emitted)")
            else:
                sdd_parts.append("verified by `code-reviewer` Stage 1 only (no CI workflow emitted)")
            sdd_parts.append("restage updated Release Kit before `bootstrap-hub-project.sh overlay-sync`")
        ci_gate_lines.append(f"- **SDD (`sdd.mode`):** {' · '.join(sdd_parts)}")
    lines.extend([
        "",
        "## 6. Commands, Toolchain, Backlog, and Planned Outputs",
        f"- **Commands:** lint {_md_code(cmds.get('lint', ''))} | test {_md_code(cmds.get('test', ''))} | build {_md_code(cmds.get('build') or 'none')} | e2e {_md_code(cmds.get('e2e') or 'none')}{teardown_suffix}",
        *ci_gate_lines,
        *(
            [f"- **Not Verifiable in Sandbox:** {', '.join(_md_cell(item) for item in not_verifiable)}"]
            if not_verifiable
            else []
        ),
        f"- **Custom Dockerfile (`antigravity-vertex` only, `claude-vertex` uses pack image):** {_md_code(core_df or 'none (pack runtime image)')} | **Verify Binaries:** {_md_code(verify_bins)}",
        *(
            [
                f"- **Tester Dockerfile (`qa-tester` / `test-engineer`):** {_md_code(tester_df)} | **Tester Verify Binaries:** {_md_code(tester_verify_bins)}"
            ]
            if tester_df
            else []
        ),
        f"- **Backlog & Guardrails:** `wave_0` open={bl['wave_0_open']} | `wave_1` tasks={bl['wave_1_tasks']} | invariants={len(bl['invariants'])}",
        f"- **Files To Emit:** {', '.join(_md_code(p) for p in summary['planned_outputs'])}",
        "",
        f"## 7. Scion Platform Defaults (Read-Only Transparency — {_md_cell(sd.get('hub_scope_note', 'applied automatically'))})",
        f"- **Hub Experiments:** {', '.join(_md_code(e) for e in (sd.get('hub_experiments') or []))}",
        f"- **Hub Governance & Telemetry:** IAM {_md_code(sd_gov.get('gcp_iam_check_mode', ''))} | identity {_md_code(sd_gov.get('default_gcp_identity_mode', ''))} | role {_md_code(sd_gov.get('default_agent_role', ''))} | {_md_code(sd_gov.get('telemetry', ''))}",
        f"- **Coordinator & Vertex Env:** {_md_code(sd_proj.get('coordinator_startup', ''))} | env {_md_code(sd_proj.get('vertex_env_injection', ''))}",
        f"- **Container & Intake RBAC:** {_md_code(sd_proj.get('container_isolation', ''))} | Delta Watcher RBAC: {_md_code(sd_proj.get('delta_watcher_rbac', ''))}",
    ])
    gcp_prereqs = summary.get("gcp_prerequisites")
    if isinstance(gcp_prereqs, dict) and gcp_prereqs.get("compact_lines"):
        lines.extend([
            "",
            "### GCP Landing Zone & Access Delta",
            *[str(item) for item in gcp_prereqs["compact_lines"]],
        ])
    if preserved_day2:
        lines.extend([
            "",
            "### Day-2 Values Preserved from Existing factory.yaml",
            *[f"- {_md_cell(note)}" for note in preserved_day2],
            "- To overwrite these Day-2 values with draft defaults, pass `--replace-existing` to both `summary` and `emit`.",
        ])
    if val_warnings:
        lines.extend([
            "",
            "### Validation Warnings (Resolve Before Emit)",
            *[f"- {_md_cell(warn)}" for warn in val_warnings],
        ])
    sec8_scope = "inferred greenfield target" if is_greenfield else "inferred brownfield facts"
    lines.extend([
        "",
        "## 8. Sign-Off Gate (Adjust Anything Before Emit)",
        f"- Review the {sec8_scope} (Section 1), planned factory choices (Sections 2-6), and Scion defaults applied automatically (Section 7).",
        "- You can adjust ANY field in Sections 1-6 (inferred commands/binaries, mission, roles, harnesses, per-role models or thinking levels, cost limits, skills, intake, or autonomy) before anything is written or deployed.",
        "- Reply with adjustments to regenerate this summary, or reply **approve** to proceed to `emit --dry-run` / `emit --pr`.",
    ])
    profile_sha = str(summary.get("profile_sha256") or "").strip()
    if profile_sha:
        lines.extend(["", f"> Draft SHA-256 (`--expect-sha`): `{_strip_unsafe_chars(profile_sha)}`"])
    return "\n".join(lines) + "\n"


__all__ = [
    "DEFAULT_KAIZEN",
    "DEFAULT_LIMITS",
    "build_blueprint_summary",
    "find_pack_manifest",
    "load_pack_skill_catalog",
    "render_blueprint_markdown",
    "render_scan_sanity_check_markdown",
]
