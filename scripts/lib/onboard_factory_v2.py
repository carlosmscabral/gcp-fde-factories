"""Wave 2 unified .factory/[<prefix>/]factory.yaml builder and zero-placeholder Day-0 planner.

Consolidates factory-profile.yaml + hub-project.yaml into a single .factory/[<prefix>/]factory.yaml,
preserves Day-2 operational overrides (M6), derives non-colliding monorepo coordinator names and
harness_config_prefix hints (H2, H3), renders surgical <= 2 KB per-factory AGENTS.md blocks (warning > 6 KB total), and omits empty
Day-0 Knowledge Plane placeholders. Validation logic lives in scripts/lib/onboard_validator.py.
"""
from __future__ import annotations

import hashlib
import pathlib
import re
from typing import Any

import yaml

from scripts.lib.io_utils import assert_no_symlink_escape
from scripts.lib.model_routing import build_default_harnesses_and_routing, upgrade_legacy_reviewer_specs
from scripts.lib.onboard_roles import PACK_PREFIXES
from scripts.lib.onboard_tier_a import read_git_origin_url
from scripts.lib.onboard_validator import (
    AGENTS_MD_MAX_BYTES,
    check_v2_readiness,
    validate_agent_quotas,
    validate_confirmed_by,
    validate_factory_repo,
    validate_no_legacy_max_wip,
)
from scripts.lib.schema_validator import (
    extract_schema_defaults,
    find_schema_path,
    validate_against_schema,
)
from scripts.lib.sdd_preset import resolve_sdd_mode, resolve_sdd_specs_root

__all__ = [
    "AGENTS_MD_MAX_BYTES",
    "DEFAULT_FACTORY_KAIZEN",
    "DEFAULT_FACTORY_LIMITS",
    "GENERATED_DOCKERFILE_HEADER",
    "SEED_PROVENANCE_KEY",
    "build_unified_factory_yaml",
    "check_v2_readiness",
    "compute_config_seed_provenance",
    "compute_harness_config_prefix",
    "default_token_budgets",
    "effective_post_issue_updates",
    "ensure_scion_gitignore_bytes",
    "merge_factory_v2_config",
    "plan_optional_v2_knowledge_files",
    "render_surgical_agents_block",
    "resolve_conventions_skill_dir",
    "resolve_factory_dir_rel",
    "validate_confirmed_by",
    "validate_factory_repo",
]

GENERATED_DOCKERFILE_HEADER = "# Conditional Layer 3 derived customer image"


def ensure_scion_gitignore_bytes(existing: bytes | None) -> bytes | None:
    """Appends Scion local runtime metadata paths to .gitignore idempotently while preserving CRLF/LF (HC-05 F5, P2-L5, R2-M1)."""
    required_entries = (".scion/agents/", ".scion/harness-configs/", ".scion/managed-skills.json")
    if existing is None:
        return (
            "# Scion project-local agent runtime metadata\n"
            ".scion/agents/\n"
            ".scion/harness-configs/\n"
            ".scion/managed-skills.json\n"
        ).encode("utf-8")
    text = existing.decode("utf-8", errors="replace")
    present = {ln.strip().rstrip("/") for ln in text.splitlines()}
    if ".scion" in present:
        return None
    missing = [entry for entry in required_entries if entry.rstrip("/") not in present]
    if not missing:
        return None
    eol = "\r\n" if "\r\n" in text else "\n"
    suffix = "" if (not text or text.endswith(("\n", "\r"))) else eol
    header = "" if ".scion/agents" in present else f"# Scion project-local agent runtime metadata{eol}"
    return (text + suffix + header + eol.join(missing) + eol).encode("utf-8")


SEED_PROVENANCE_KEY = "x_seeded_from"


def compute_config_seed_provenance(repo_root: pathlib.Path, cfg_path: pathlib.Path) -> str:
    """Computes an ephemeral draft provenance token binding a seeded draft to the exact existing factory.yaml bytes (N-1)."""
    rel = cfg_path.resolve().relative_to(repo_root.resolve()).as_posix()
    digest = hashlib.sha256(cfg_path.read_bytes()).hexdigest()
    return f"{rel}@sha256:{digest}"

def _load_factory_schema_section(section: str, *, exclude: tuple[str, ...] = ()) -> dict[str, Any]:
    """Reads section defaults directly from schemas/factory.schema.json (M-01 SSOT)."""
    schema_path = find_schema_path("factory.schema.json")
    if schema_path is None:
        raise FileNotFoundError("Required schema 'factory.schema.json' not found.")
    data = extract_schema_defaults(schema_path, section=section)
    for key in exclude:
        data.pop(key, None)
    return data


DEFAULT_FACTORY_LIMITS: dict[str, Any] = _load_factory_schema_section("limits")


def default_token_budgets(roster_preset: str = "lean") -> dict[str, Any]:
    """Returns preset-scaled Scion native token budget defaults for onboarding suggestions (ADR-026)."""
    base = _load_factory_schema_section("limits.token_budgets")
    if str(roster_preset or "lean").strip().lower() == "full":
        return {**base, "project_daily_tokens": 50_000_000, "project_monthly_tokens": 600_000_000}
    return {**base, "project_daily_tokens": 25_000_000, "project_monthly_tokens": 300_000_000}


DEFAULT_FACTORY_KAIZEN: dict[str, Any] = _load_factory_schema_section(
    "kaizen", exclude=("coordinator_agent",)
)

DEFAULT_FACTORY_HARNESSES: dict[str, Any] = _load_factory_schema_section("harnesses")

DEFAULT_FACTORY_INTAKE: dict[str, Any] = _load_factory_schema_section(
    "intake", exclude=("provider",)
)


def effective_post_issue_updates(cfg: dict[str, Any]) -> bool:
    """Resolves intake.post_issue_updates consistently across onboarding, summary, brief, and Stage 03 (L1 SSOT).

    Defaults to true on native_github repositories and false on best_effort repositories when omitted.
    """
    tier_a = cfg.get("tier_a") if isinstance(cfg.get("tier_a"), dict) else {}
    git_support_tier = str(cfg.get("git_support_tier") or tier_a.get("git_support_tier") or "native_github")
    default_val = git_support_tier == "native_github"
    intake = cfg.get("intake") if isinstance(cfg.get("intake"), dict) else {}
    raw_val = intake.get("post_issue_updates")
    if raw_val is None:
        return default_val
    if isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, str):
        low = raw_val.strip().lower()
        if low in ("true", "yes", "1", "on"):
            return True
        if low in ("false", "no", "0", "off", ""):
            return False
    if isinstance(raw_val, (int, float)):
        return bool(raw_val)
    return default_val


def resolve_factory_dir_rel(profile: dict[str, Any]) -> str:
    """Returns '.factory/<agent_prefix>' for monorepo subprojects or '.factory' for single-factory repos."""
    mono = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
    if mono.get("enabled") and str(mono.get("agent_prefix") or "").strip():
        return f".factory/{str(mono['agent_prefix']).strip()}"
    return ".factory"


def resolve_conventions_skill_dir(profile: dict[str, Any]) -> str:
    """Returns a non-colliding repo-conventions skill directory across monorepo siblings (H3)."""
    slug = str(profile["slug"])
    mono = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
    if mono.get("enabled") and str(mono.get("agent_prefix") or "").strip():
        prefix = str(mono["agent_prefix"]).strip()
        return f"skills/{slug}-{prefix}-repo-conventions"
    return f"skills/{slug}-repo-conventions"


def compute_harness_config_prefix(
    pack: str,
    slug: str,
    monorepo: dict[str, Any] | None,
    has_custom_dockerfile: bool,
    origin_url: str = "",
) -> str:
    """Computes a collision-free harness-config prefix across shared Hubs (H2, M10)."""
    pack_prefix = PACK_PREFIXES.get(pack, pack)
    if not has_custom_dockerfile:
        return pack_prefix
    mono = monorepo if isinstance(monorepo, dict) else {}
    mono_prefix = str(mono.get("agent_prefix") or "").strip() if mono.get("enabled") else ""
    base = f"{pack_prefix}-{slug or 'customer'}"
    if mono_prefix and mono_prefix != pack_prefix:
        base = f"{base}-{mono_prefix}"
    if origin_url.strip():
        short_hash = hashlib.sha256(origin_url.strip().encode("utf-8")).hexdigest()[:6]
        return f"{base}-{short_hash}"
    return base


def _merge_section_preserving_day2(
    section_name: str,
    defaults: dict[str, Any],
    existing_sec: dict[str, Any],
    profile_sec: dict[str, Any],
    preserved_notes: list[str],
) -> dict[str, Any]:
    """Merges one config section so explicit PO overrides win while untouched draft defaults keep Day-2 edits."""
    merged: dict[str, Any] = {}
    for k, dval in defaults.items():
        if k in profile_sec and (k not in existing_sec or profile_sec[k] != dval):
            merged[k] = profile_sec[k]
        elif k in existing_sec:
            merged[k] = existing_sec[k]
            if k in profile_sec and existing_sec[k] != profile_sec[k]:
                preserved_notes.append(
                    f"{section_name}.{k}: kept Day-2 '{existing_sec[k]}' over draft default '{profile_sec[k]}'"
                )
        else:
            merged[k] = dval
    return merged


def _merge_token_budgets_preserving_day2(
    *,
    is_day2: bool,
    existing_tb: dict[str, Any],
    profile_tb: dict[str, Any],
    tb_explicit: bool,
    roster_preset: str,
    preserved_notes: list[str],
) -> dict[str, Any] | None:
    """Merges limits.token_budgets with parser semantics (missing=0) without silently injecting or clobbering Day-2 caps."""
    if not existing_tb and not profile_tb:
        return None
    if is_day2 and not existing_tb and not tb_explicit:
        # Preserve pre-ADR unlimited factories on Day-2 re-onboarding unless the PO explicitly opted into caps.
        preserved_notes.append(
            "limits.token_budgets: kept pre-ADR unlimited config (omitted) instead of injecting preset defaults"
        )
        return None

    tb_schema_defaults = _load_factory_schema_section("limits.token_budgets")
    parser_defaults: dict[str, Any] = {
        "project_daily_tokens": 0,
        "project_monthly_tokens": 0,
        "action": tb_schema_defaults["action"],
        "unmeasured_harness_policy": tb_schema_defaults["unmeasured_harness_policy"],
    }
    preset_defaults = default_token_budgets(roster_preset)
    all_preset_vals = {
        k: {default_token_budgets("lean")[k], default_token_budgets("full")[k]}
        for k in parser_defaults
    }
    merged: dict[str, Any] = {}
    for k, parser_def in parser_defaults.items():
        if tb_explicit and k in profile_tb:
            merged[k] = profile_tb[k]
        elif existing_tb:
            base_val = existing_tb.get(k, parser_def)
            if k in profile_tb and profile_tb[k] not in all_preset_vals[k]:
                merged[k] = profile_tb[k]
            else:
                merged[k] = base_val
                if k in profile_tb and base_val != profile_tb[k]:
                    preserved_notes.append(
                        f"limits.token_budgets.{k}: kept Day-2 '{base_val}' over draft default '{profile_tb[k]}'"
                    )
        else:
            merged[k] = profile_tb.get(k, preset_defaults[k])
    return merged


def _merge_sdd_config(
    *,
    existing: dict[str, Any],
    profile: dict[str, Any],
    is_seeded_match: bool,
    preserved_notes: list[str],
) -> dict[str, Any] | None:
    """Deep-merges optional sdd config and returns None when mode is 'none' or absent (ADR-019).

    When the draft is seeded from the exact current factory.yaml bytes, applies it verbatim.
    When unseeded, preserves Day-2 sdd and specs_root over omitted keys, clears specs_root on
    explicit null, resets specs_root on mode change unless set, and opts out on explicit mode 'none'.
    """
    has_ex = isinstance(existing.get("sdd"), dict)
    ex_sdd = dict(existing["sdd"]) if has_ex else {}
    has_pr = "sdd" in profile and isinstance(profile.get("sdd"), dict)
    pr_sdd = dict(profile["sdd"]) if has_pr else {}

    if is_seeded_match or not has_ex:
        merged: dict[str, Any] | None = dict(pr_sdd) if has_pr else None
    elif not has_pr:
        merged = dict(ex_sdd)
        if str(ex_sdd.get("mode") or "none").strip().lower() != "none":
            preserved_notes.append(f"sdd: kept Day-2 '{ex_sdd}' over omitted draft key")
    else:
        ex_mode = str(ex_sdd.get("mode") or "none").strip().lower()
        pr_mode = str(pr_sdd.get("mode") or "").strip().lower()
        if "mode" in pr_sdd and pr_mode == "none":
            return None
        eff_mode = pr_mode if ("mode" in pr_sdd and pr_mode) else ex_mode
        merged = {"mode": eff_mode}
        if eff_mode != ex_mode:
            if "specs_root" in pr_sdd and pr_sdd["specs_root"] is not None:
                merged["specs_root"] = pr_sdd["specs_root"]
            elif ex_sdd.get("specs_root") is not None:
                preserved_notes.append(
                    f"sdd.specs_root: reset Day-2 '{ex_sdd['specs_root']}' because sdd.mode changed from '{ex_mode}' to '{eff_mode}'"
                )
        else:
            if "specs_root" in pr_sdd:
                if pr_sdd["specs_root"] is not None:
                    merged["specs_root"] = pr_sdd["specs_root"]
            elif ex_sdd.get("specs_root") is not None:
                merged["specs_root"] = ex_sdd["specs_root"]
                preserved_notes.append(
                    f"sdd.specs_root: kept Day-2 '{ex_sdd['specs_root']}' over omitted draft key"
                )

    if not merged:
        return None
    final_mode = str(merged.get("mode") or "none").strip().lower()
    if final_mode == "none":
        return None
    out: dict[str, Any] = {"mode": final_mode}
    if merged.get("specs_root") is not None:
        out["specs_root"] = merged["specs_root"]
    return out


def merge_factory_v2_config(
    repo: pathlib.Path | None,
    profile: dict[str, Any],
    *,
    factory_dir_rel: str,
    conv_dir_rel: str,
    skill_ver: str = "1.0.0",
    core_df_rel: str | None = None,
    tester_df_rel: str | None = None,
    replace_existing: bool = False,
    strict_routing: bool = True,
    explicit_token_budgets: bool = False,
) -> tuple[dict[str, Any], str, list[str], list[str]]:
    """Computes the exact merged v2 factory.yaml shared by both `summary` sign-off and `emit` (H3, M6, L12).

    Returns `(merged_cfg, coordinator_name, preserved_day2_notes, routing_errors)`.
    """
    existing: dict[str, Any] = {}
    existing_cfg_path: pathlib.Path | None = None
    if repo is not None and repo.is_dir() and not replace_existing:
        cfg_rel = f"{factory_dir_rel}/factory.yaml"
        cfg_path = assert_no_symlink_escape(repo, repo / cfg_rel)
        if cfg_path.is_file():
            loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
                existing_cfg_path = cfg_path

    # Detect whether this draft was seeded from the exact current factory.yaml bytes (N-1).
    # Seeded drafts honor intentional edits back to defaults verbatim. Unseeded drafts keep Day-2 protections.
    seed_prov = str(profile.get(SEED_PROVENANCE_KEY) or "").strip()
    clean_profile = {k: v for k, v in profile.items() if k != SEED_PROVENANCE_KEY}
    is_seeded_match = bool(
        existing
        and existing_cfg_path is not None
        and repo is not None
        and seed_prov
        and seed_prov == compute_config_seed_provenance(repo, existing_cfg_path)
    )
    profile = clean_profile

    preserved_notes: list[str] = []
    if existing and seed_prov and not is_seeded_match:
        preserved_notes.append(
            "x_seeded_from: draft was seeded from an older factory.yaml. "
            "Day-2 safety guards stay active. Re-run scan --emit-draft to apply edits back to defaults."
        )
    routing_errors: list[str] = []

    # Guard factory slug, pack, and shared-Hub topology on Day-2 merges (P0-1, H-2).
    # Preventing silent existing_hub true -> false flips protects shared Hub globals from Stage 03 overwrite (H4).
    existing_slug = str(existing.get("slug") or "").strip()
    profile_slug = str(profile.get("slug") or "").strip()
    if existing_slug and profile_slug and existing_slug != profile_slug:
        slug_err = (
            f"slug mismatch: existing {factory_dir_rel}/factory.yaml declares slug '{existing_slug}', "
            f"while draft declares '{profile_slug}'. Keep slug '{existing_slug}' or pass --replace-existing "
            "to rename this factory intentionally."
        )
        if strict_routing:
            raise ValueError(slug_err)
        routing_errors.append(slug_err)

    existing_pack = str(existing.get("pack") or "").strip()
    profile_pack = str(profile.get("pack") or "").strip()
    if existing_pack and profile_pack and existing_pack != profile_pack:
        pack_err = (
            f"pack mismatch: existing {factory_dir_rel}/factory.yaml declares pack '{existing_pack}', "
            f"while draft declares '{profile_pack}'. Keep pack '{existing_pack}' or pass --replace-existing."
        )
        if strict_routing:
            raise ValueError(pack_err)
        routing_errors.append(pack_err)

    if existing.get("existing_hub") is True and profile.get("existing_hub") is False:
        hub_err = (
            f"existing_hub mismatch: existing {factory_dir_rel}/factory.yaml declares existing_hub=true (shared Hub), "
            "while draft declares existing_hub=false. Keep existing_hub=true so Stage 03 does not overwrite Hub-global "
            "settings, or pass --replace-existing."
        )
        if strict_routing:
            raise ValueError(hub_err)
        routing_errors.append(hub_err)

    # Preserve Day-2 overlay_skills unless replace_existing=True and record every kept overlay for PO sign-off (H3).
    profile_overlay_dirs = {
        str(ov["dir"])
        for ov in (profile.get("overlay_skills") or [])
        if isinstance(ov, dict) and ov.get("dir")
    }
    merged_overlays_map: dict[str, dict[str, Any]] = {}
    for ov in (existing.get("overlay_skills") or []):
        if isinstance(ov, dict) and ov.get("dir") and str(ov["dir"]) != conv_dir_rel:
            ov_dir = str(ov["dir"])
            entry: dict[str, Any] = {"dir": ov_dir, "version": str(ov.get("version") or "1.0.0")}
            ov_roles = [str(r).strip() for r in (ov.get("roles") or []) if str(r).strip()]
            if ov_roles:
                entry["roles"] = ov_roles
            merged_overlays_map[ov_dir] = entry
            if ov_dir not in profile_overlay_dirs:
                preserved_notes.append(f"overlay_skills: kept Day-2 '{ov_dir}' from existing factory.yaml")
    for ov in (profile.get("overlay_skills") or []):
        if isinstance(ov, dict) and ov.get("dir") and str(ov["dir"]) != conv_dir_rel:
            ov_dir = str(ov["dir"])
            entry = {"dir": ov_dir, "version": str(ov.get("version") or "1.0.0")}
            ov_roles = [str(r).strip() for r in (ov.get("roles") or []) if str(r).strip()]
            if ov_roles:
                entry["roles"] = ov_roles
            merged_overlays_map[ov_dir] = entry
    preserved_overlays = list(merged_overlays_map.values())
    preserved_overlays.append({"dir": conv_dir_rel, "version": skill_ver})

    existing_limits = existing.get("limits") if isinstance(existing.get("limits"), dict) else {}
    profile_limits = profile.get("limits") if isinstance(profile.get("limits"), dict) else {}
    if is_seeded_match:
        merged_limits = {**DEFAULT_FACTORY_LIMITS, **profile_limits}
    else:
        merged_limits = _merge_section_preserving_day2(
            "limits", DEFAULT_FACTORY_LIMITS, existing_limits, profile_limits, preserved_notes
        )
        # Preserve optional three-state agent quotas (omitted, null, or int >= 0) because they carry no schema default.
        for aq_key in ("max_agents_per_project", "max_never_suspend_agents_per_project"):
            if aq_key in profile_limits:
                merged_limits[aq_key] = profile_limits[aq_key]
            elif aq_key in existing_limits:
                merged_limits[aq_key] = existing_limits[aq_key]
                preserved_notes.append(
                    f"limits.{aq_key}: kept Day-2 '{existing_limits[aq_key]}' because unseeded draft omitted it"
                )
    # Preserve Day-2 project token budgets without silently injecting caps into pre-ADR repos or clobbering partial edits (ADR-026).
    existing_tb = existing_limits.get("token_budgets") if isinstance(existing_limits.get("token_budgets"), dict) else {}
    profile_tb = profile_limits.get("token_budgets") if isinstance(profile_limits.get("token_budgets"), dict) else {}
    roster_preset = str(
        ((profile.get("roster") or {}).get("preset"))
        or ((existing.get("roster") or {}).get("preset"))
        or "lean"
    )
    merged_tb = _merge_token_budgets_preserving_day2(
        is_day2=bool(existing),
        existing_tb=existing_tb,
        profile_tb=profile_tb,
        tb_explicit=explicit_token_budgets or (is_seeded_match and bool(profile_tb)),
        roster_preset=roster_preset,
        preserved_notes=preserved_notes,
    )
    if merged_tb is not None:
        merged_limits["token_budgets"] = merged_tb
    elif "token_budgets" in merged_limits:
        merged_limits.pop("token_budgets", None)

    diversity_profile = str(profile.get("diversity_profile") or "cross-model")
    existing_h = existing.get("harnesses") if isinstance(existing.get("harnesses"), dict) else {}
    profile_h = profile.get("harnesses") if isinstance(profile.get("harnesses"), dict) else {}
    if is_seeded_match:
        merged_raw_h = {**DEFAULT_FACTORY_HARNESSES, **profile_h}
    else:
        merged_raw_h = _merge_section_preserving_day2(
            "harnesses", DEFAULT_FACTORY_HARNESSES, existing_h, profile_h, preserved_notes
        )

    # Apply the same Day-2 preservation rule to model_routing so re-emit never reverts cost tuning (M6)
    # and auto-upgrades untouched cross-model draft presets when PO switches to cross-vendor (L12).
    _, cross_model_defaults = build_default_harnesses_and_routing("cross-model")
    _, target_defaults = build_default_harnesses_and_routing(
        diversity_profile,
        raw_harnesses={"claude_model_garden_enabled": True} if diversity_profile == "cross-vendor" else None,
    )
    existing_r = existing.get("model_routing") if isinstance(existing.get("model_routing"), dict) else {}
    profile_r = profile.get("model_routing") if isinstance(profile.get("model_routing"), dict) else {}
    # Re-emit upgrades untouched pre-ADR-025 same-family reviewer presets so the gate can pass.
    existing_r, upgrade_notes = upgrade_legacy_reviewer_specs(diversity_profile, existing_r)
    profile_r, _ = upgrade_legacy_reviewer_specs(diversity_profile, profile_r)
    preserved_notes.extend(upgrade_notes)
    if diversity_profile == "cross-vendor" and profile_r == cross_model_defaults:
        profile_r = dict(target_defaults)

    merged_raw_r: dict[str, dict[str, Any]] = {}
    if is_seeded_match and profile_r:
        for role, spec in profile_r.items():
            if isinstance(spec, dict):
                merged_raw_r[role] = dict(spec)
    else:
        all_roles = list(dict.fromkeys([*target_defaults.keys(), *existing_r.keys(), *profile_r.keys()]))
        for role in all_roles:
            p_spec = profile_r.get(role) if isinstance(profile_r.get(role), dict) else None
            e_spec = existing_r.get(role) if isinstance(existing_r.get(role), dict) else None
            d_spec = target_defaults.get(role) or cross_model_defaults.get(role)
            p_is_default = p_spec is not None and (p_spec == d_spec or (diversity_profile == "cross-vendor" and p_spec == cross_model_defaults.get(role)))
            if p_spec is not None and (e_spec is None or not p_is_default):
                merged_raw_r[role] = dict(p_spec)
            elif e_spec is not None:
                merged_raw_r[role] = dict(e_spec)
                if p_spec is not None and e_spec != p_spec:
                    preserved_notes.append(
                        f"model_routing.{role}: kept Day-2 {e_spec.get('harness')}/{e_spec.get('model')}/thinking={e_spec.get('thinking_level')} over draft default"
                    )
            elif d_spec is not None:
                merged_raw_r[role] = dict(d_spec)

    try:
        harnesses_cfg, model_routing_cfg = build_default_harnesses_and_routing(
            diversity_profile=diversity_profile,
            raw_harnesses=merged_raw_h or None,
            raw_routing=merged_raw_r or None,
        )
    except ValueError as exc:
        if strict_routing:
            raise
        routing_errors.append(str(exc))
        harnesses_cfg = dict(merged_raw_h)
        model_routing_cfg = dict(merged_raw_r or target_defaults)

    pack = str(profile.get("pack") or "generic")
    pack_prefix = PACK_PREFIXES.get(pack, pack)
    mono_cfg = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else None
    mono_enabled = bool(mono_cfg and mono_cfg.get("enabled"))
    coord_prefix = str(mono_cfg.get("agent_prefix") or pack_prefix) if mono_enabled else pack_prefix
    existing_coord = str(((existing.get("kaizen") or {}).get("coordinator_agent")) or "")
    requested_coord = str(((profile.get("kaizen") or {}).get("coordinator_agent")) or "")
    # Derive monorepo coordinator from agent_prefix unless operator explicitly specified a custom name (H3, M6).
    if requested_coord and (not mono_enabled or requested_coord != f"{pack_prefix}-coordinator"):
        coordinator_name = requested_coord
    elif existing_coord and existing_coord != "coordinator" and (not mono_enabled or existing_coord.startswith(f"{coord_prefix}-")):
        coordinator_name = existing_coord
    else:
        coordinator_name = f"{coord_prefix}-coordinator"

    # Preserve PO-marked 'done' status on wave_0 items without resurrecting items the PO removed (M6).
    prev_w0 = {str(g["id"]): g for g in (existing.get("wave_0") or []) if isinstance(g, dict) and g.get("id")}
    merged_w0: list[dict[str, Any]] = []
    for item in (profile.get("wave_0") or []):
        gid = str(item["id"])
        if gid in prev_w0:
            merged_w0.append({**item, "status": prev_w0[gid].get("status", "open")})
        else:
            merged_w0.append(dict(item))

    existing_tc = existing.get("toolchain") if isinstance(existing.get("toolchain"), dict) else {}
    profile_tc = profile.get("toolchain") if isinstance(profile.get("toolchain"), dict) else {}
    tester_verify_bins = list(profile_tc.get("tester_verify_binaries") or existing_tc.get("tester_verify_binaries") or [])
    toolchain_cfg: dict[str, Any] = {
        "dockerfile": profile_tc.get("dockerfile") or core_df_rel or existing_tc.get("dockerfile"),
        "tester_dockerfile": profile_tc.get("tester_dockerfile") or tester_df_rel or existing_tc.get("tester_dockerfile"),
        "verify_binaries": list(profile_tc.get("verify_binaries") or existing_tc.get("verify_binaries") or []),
        "pinned_image": profile_tc.get("pinned_image") or existing_tc.get("pinned_image"),
    }
    if tester_verify_bins:
        toolchain_cfg["tester_verify_binaries"] = tester_verify_bins

    existing_kz = existing.get("kaizen") if isinstance(existing.get("kaizen"), dict) else {}
    profile_kz = profile.get("kaizen") if isinstance(profile.get("kaizen"), dict) else {}
    if is_seeded_match:
        kaizen_merged = {**DEFAULT_FACTORY_KAIZEN, **profile_kz}
    else:
        kaizen_merged = _merge_section_preserving_day2(
            "kaizen", DEFAULT_FACTORY_KAIZEN, existing_kz, profile_kz, preserved_notes
        )
    kaizen_cfg: dict[str, Any] = {
        "enabled": bool(kaizen_merged["enabled"]),
        "schedule_cron": str(kaizen_merged["schedule_cron"]),
        "time_zone": str(kaizen_merged["time_zone"]),
        "coordinator_agent": coordinator_name,
    }
    raw_ops = [str(s).strip() for s in (kaizen_merged.get("operator_senders") or []) if str(s).strip()]
    if raw_ops:
        kaizen_cfg["operator_senders"] = list(dict.fromkeys(raw_ops))

    profile_excl = list(profile.get("exclude_skills") or [])
    existing_excl = list(existing.get("exclude_skills") or [])
    if is_seeded_match or profile_excl:
        merged_excl = profile_excl
    elif existing_excl:
        merged_excl = existing_excl
        preserved_notes.append(f"exclude_skills: kept Day-2 {existing_excl} over empty draft list")
    else:
        merged_excl = []

    # Merge existing -> profile. Seeded drafts honor intentional edits verbatim (N-1, N-2, M-7),
    # while unseeded drafts guard Day-2 operational scalars, commands, and intent lists (M6, P0-1, H-2).
    unified = {**existing, **profile}
    if existing:
        if existing_slug and profile_slug and existing_slug != profile_slug:
            unified["slug"] = existing_slug
        if existing_pack and profile_pack and existing_pack != profile_pack:
            unified["pack"] = existing_pack
        if existing.get("existing_hub") is True and profile.get("existing_hub") is False:
            unified["existing_hub"] = True
    if existing and not is_seeded_match:
        for scalar_key in ("mission", "confirmed_by"):
            existing_val = str(existing.get(scalar_key) or "").strip()
            profile_val = str(profile.get(scalar_key) or "").strip()
            if existing_val and not profile_val:
                unified[scalar_key] = existing[scalar_key]
                preserved_notes.append(f"{scalar_key}: kept Day-2 value over empty draft field")
        # Preserve Day-2 operational scalars when an unseeded draft carries untouched default values (H-2).
        for op_key, op_default in (("mode", "sandbox-direct"), ("autonomy", "supervised")):
            existing_op = str(existing.get(op_key) or "").strip()
            profile_op = str(profile.get(op_key) or "").strip()
            if existing_op and existing_op != op_default and (not profile_op or profile_op == op_default):
                unified[op_key] = existing[op_key]
                preserved_notes.append(f"{op_key}: kept Day-2 '{existing_op}' over draft default '{profile_op or op_default}'")
        existing_roster = existing.get("roster") if isinstance(existing.get("roster"), dict) else {}
        profile_roster = profile.get("roster") if isinstance(profile.get("roster"), dict) else {}
        if existing_roster.get("preset") == "full" and profile_roster.get("preset") == "lean":
            unified["roster"] = dict(existing_roster)
            preserved_notes.append("roster: kept Day-2 preset 'full' over unseeded draft default 'lean'")
        if "max_wip" in existing_roster and isinstance(unified.get("roster"), dict) and "max_wip" not in unified["roster"]:
            # Retain legacy roster.max_wip on unseeded merges so emit raises the migration error instead of dropping it silently.
            unified["roster"] = {**unified["roster"], "max_wip": existing_roster["max_wip"]}
        existing_intake = existing.get("intake") if isinstance(existing.get("intake"), dict) else {}
        profile_intake = profile.get("intake") if isinstance(profile.get("intake"), dict) else {}
        if existing_intake:
            target_tier = str(unified.get("git_support_tier") or "native_github")
            intake_defaults = {
                **DEFAULT_FACTORY_INTAKE,
                "post_issue_updates": target_tier == "native_github",
            }
            # Keep post_issue_updates omitted on best_effort re-emits when neither config set it explicitly (R2-M1).
            if (
                target_tier == "best_effort"
                and "post_issue_updates" not in existing_intake
                and "post_issue_updates" not in profile_intake
            ):
                intake_defaults.pop("post_issue_updates", None)
            merged_intake = _merge_section_preserving_day2(
                "intake", intake_defaults, existing_intake, profile_intake, preserved_notes
            )
            merged_intake["provider"] = str(profile_intake.get("provider") or existing_intake.get("provider") or "github")
            unified["intake"] = merged_intake
        existing_cmds = existing.get("commands") if isinstance(existing.get("commands"), dict) else {}
        profile_cmds = profile.get("commands") if isinstance(profile.get("commands"), dict) else {}
        if existing_cmds:
            # Protect custom Day-2 commands from unseeded scan-guessed commands (H-2).
            merged_cmds = dict(profile_cmds)
            for cmd_key, existing_cmd in existing_cmds.items():
                ex_s = str(existing_cmd or "").strip()
                pr_s = str(profile_cmds.get(cmd_key) or "").strip()
                if ex_s and pr_s != ex_s:
                    merged_cmds[cmd_key] = existing_cmd
                    preserved_notes.append(f"commands.{cmd_key}: kept Day-2 '{ex_s}' over unseeded draft '{pr_s}'")
            unified["commands"] = merged_cmds
        existing_gf = existing.get("git_flow") if isinstance(existing.get("git_flow"), dict) else {}
        profile_gf = unified.get("git_flow") if isinstance(unified.get("git_flow"), dict) else {}
        if existing_gf:
            existing_ci_gate = str(existing_gf.get("ci_gate") or "").strip().lower()
            profile_ci_gate = str(profile_gf.get("ci_gate") or "").strip().lower()
            if existing_ci_gate and existing_ci_gate != "auto" and (not profile_ci_gate or profile_ci_gate == "auto"):
                profile_gf = {**profile_gf, "ci_gate": existing_ci_gate}
                unified["git_flow"] = profile_gf
                preserved_notes.append(
                    f"git_flow.ci_gate: kept Day-2 '{existing_ci_gate}' over draft default '{profile_ci_gate or 'auto'}'"
                )
            existing_gp = str(existing_gf.get("github_preset") or "").strip().lower()
            raw_profile_gp = profile_gf.get("github_preset") if "github_preset" in profile_gf else None
            profile_gp = str(raw_profile_gp or "").strip().lower()
            target_tier = str(unified.get("git_support_tier") or "native_github").strip().lower()
            # Keep Day-2 github_preset only when omitted on native_github so explicit 'none' opts out and best_effort stays valid.
            if existing_gp and existing_gp != "none" and not profile_gp:
                if target_tier == "native_github":
                    profile_gf = {**profile_gf, "github_preset": existing_gp}
                    unified["git_flow"] = profile_gf
                    preserved_notes.append(
                        f"git_flow.github_preset: kept Day-2 '{existing_gp}' over omitted draft key"
                    )
                else:
                    profile_gf = {**profile_gf, "github_preset": "none"}
                    unified["git_flow"] = profile_gf
                    preserved_notes.append(
                        f"git_flow.github_preset: reset Day-2 '{existing_gp}' to 'none' because git_support_tier is '{target_tier}'"
                    )
        if existing_gf and existing_gf.get("workflows"):
            merged_wfs = list(profile_gf.get("workflows") or [])
            for wf in existing_gf.get("workflows") or []:
                wf_s = str(wf or "").strip()
                if not wf_s or wf_s in merged_wfs or pathlib.Path(wf_s).is_absolute():
                    continue
                if repo is None:
                    merged_wfs.append(wf_s)
                else:
                    try:
                        safe_wf = assert_no_symlink_escape(repo, repo / wf_s)
                        if safe_wf.is_file():
                            merged_wfs.append(wf_s)
                    except ValueError:
                        continue
            if merged_wfs != list(profile_gf.get("workflows") or []):
                unified["git_flow"] = {**profile_gf, "workflows": sorted(set(merged_wfs))}
        for list_key in (
            "non_goals",
            "invariants",
            "requirements",
            "decisions",
            "glossary",
            "waves",
            "absorbed_conventions",
            "not_verifiable_in_sandbox",
            "acknowledged_workspace_hazards",
        ):
            existing_items = existing.get(list_key)
            profile_items = profile.get(list_key)
            if isinstance(existing_items, list) and existing_items and not profile_items:
                unified[list_key] = list(existing_items)
                preserved_notes.append(
                    f"{list_key}: kept Day-2 list ({len(existing_items)} item(s)) over empty draft list"
                )
    unified.update({
        "schema_version": "2",
        "limits": merged_limits,
        "harnesses": harnesses_cfg,
        "model_routing": model_routing_cfg,
        "exclude_skills": merged_excl,
        "overlay_skills": preserved_overlays,
        "toolchain": toolchain_cfg,
        "kaizen": kaizen_cfg,
        "wave_0": merged_w0,
    })
    ep_cfg = unified.get("evaluation_pyramid") if isinstance(unified.get("evaluation_pyramid"), dict) else None
    cmds_cfg = unified.get("commands") if isinstance(unified.get("commands"), dict) else {}
    if ep_cfg is not None and not str(ep_cfg.get("l1_offline") or "").strip() and str(cmds_cfg.get("test") or "").strip():
        unified["evaluation_pyramid"] = {**ep_cfg, "l1_offline": str(cmds_cfg["test"]).strip()}
    merged_sdd = _merge_sdd_config(
        existing=existing,
        profile=profile,
        is_seeded_match=is_seeded_match,
        preserved_notes=preserved_notes,
    )
    # Omit sdd when mode is 'none' so untouched factories stay compatible with older Release Kits (ADR-019).
    if merged_sdd is None:
        unified.pop("sdd", None)
    else:
        unified["sdd"] = merged_sdd
    return unified, coordinator_name, preserved_notes, routing_errors


def build_unified_factory_yaml(
    repo: pathlib.Path,
    profile: dict[str, Any],
    *,
    factory_dir_rel: str,
    conv_dir_rel: str,
    skill_ver: str,
    core_df_rel: str | None,
    tester_df_rel: str | None,
    factory_schema_path: pathlib.Path,
    replace_existing: bool = False,
    explicit_token_budgets: bool = False,
) -> tuple[dict[str, Any], str]:
    """Builds and validates consolidated .factory/[<prefix>/]factory.yaml preserving Day-2 overrides (M6, H3)."""
    unified, coordinator_name, _, _ = merge_factory_v2_config(
        repo,
        profile,
        factory_dir_rel=factory_dir_rel,
        conv_dir_rel=conv_dir_rel,
        skill_ver=skill_ver,
        core_df_rel=core_df_rel,
        tester_df_rel=tester_df_rel,
        replace_existing=replace_existing,
        strict_routing=True,
        explicit_token_budgets=explicit_token_budgets,
    )
    legacy_errs = validate_no_legacy_max_wip(unified)
    if legacy_errs:
        raise ValueError(" | ".join(legacy_errs))
    quota_errs = validate_agent_quotas(unified)
    if quota_errs:
        raise ValueError(" | ".join(quota_errs))
    if factory_schema_path.is_file():
        errs = validate_against_schema(unified, factory_schema_path)
        if errs:
            raise ValueError("Generated factory.yaml failed schema validation: " + " | ".join(errs))
    return unified, coordinator_name


def render_surgical_agents_block(
    profile: dict[str, Any],
    factory_dir_rel: str,
    conv_dir_rel: str,
    *,
    compact: bool = False,
) -> str:
    """Renders a compact, non-discoverable AGENTS.md overlay block (well under the 6 KB budget).

    When compact is True, shortens heading and pointer labels and omits the Fast checks line
    (commands remain in SKILL.md) so borderline blocks fit inside FACTORY_BLOCK_MAX_BYTES without
    dropping any hard invariant or non-goal.
    """
    cmds = profile.get("commands") or {}
    invs = list(profile.get("invariants") or [])[:5]
    non_goals = list(profile.get("non_goals") or [])[:3]
    if any("```" in str(item) for item in (*invs, *non_goals)):
        raise ValueError("invariants and non_goals must not contain triple backticks.")
    if any(re.search(r"<!--\s*gcp-fde-factory\b", str(item), re.IGNORECASE) for item in (*invs, *non_goals)):
        raise ValueError("invariants and non_goals must not contain gcp-fde-factory HTML markers.")
    preset = str((profile.get("roster") or {}).get("preset") or "lean")
    gf = profile.get("git_flow") if isinstance(profile.get("git_flow"), dict) else {}
    git_tier = str(profile.get("git_support_tier") or "native_github").strip().lower()
    issue_driven = str(gf.get("github_preset") or "none").strip().lower() == "issue-driven" and git_tier == "native_github"
    if compact:
        lines = [
            f"## `{profile['slug']}` · `{profile['pack']}@{profile['pack_version']}` · `{preset}`",
            f"- `{factory_dir_rel}/factory.yaml` | `{factory_dir_rel}/coordinator-bootstrap-brief.md` | `{conv_dir_rel}/SKILL.md`",
        ]
    else:
        lines = [
            f"## Factory Overlay (`{profile['slug']}` · `{profile['pack']}@{profile['pack_version']}` · roster `{preset}`)",
            f"- Config: `{factory_dir_rel}/factory.yaml` | Brief: `{factory_dir_rel}/coordinator-bootstrap-brief.md` | Skill: `{conv_dir_rel}/SKILL.md`",
            f"- Fast checks: lint `{cmds.get('lint', '')}` | test `{cmds.get('test', '')}`"
            + (f" | build `{cmds['build']}`" if cmds.get("build") else ""),
        ]
    if invs:
        lines.append(("- Invariants: " if compact else "- Hard invariants: ") + " · ".join(invs))
    if non_goals:
        lines.append("- Non-goals: " + " · ".join(non_goals))
    sdd_mode = resolve_sdd_mode(profile)
    if compact:
        # Wrap compact preset pointers inside one code span so schema-max blocks stay within FACTORY_BLOCK_MAX_BYTES.
        compact_tags: list[str] = []
        if issue_driven:
            compact_tags.append("issue-driven (Skill §3)")
        if sdd_mode == "lite":
            compact_tags.append(f"sdd:lite (Skill §{4 if issue_driven else 3})")
        if compact_tags:
            lines.append(f"- `{' | '.join(compact_tags)}`")
    else:
        if issue_driven:
            # Keep AGENTS.md compact by pointing to the conventions skill instead of duplicating rule text.
            lines.append("- GitHub preset: `issue-driven` (rules: Skill §3)")
        if sdd_mode == "lite":
            specs_root = resolve_sdd_specs_root(profile)
            if specs_root:
                lines.append(
                    f"- SDD (`lite`): read `{specs_root}` and `knowledge_sources` first, update contracts with code, and add `## Mini-Spec` to every PR."
                )
            else:
                lines.append(
                    "- SDD (`lite`): read `knowledge_sources` first, update contracts with code, and add `## Mini-Spec` to every PR."
                )
    return "\n".join(lines)


def plan_optional_v2_knowledge_files(
    repo: pathlib.Path,
    profile: dict[str, Any],
    factory_dir_rel: str,
    coordinator_name: str,
    *,
    force_knowledge: bool = False,
) -> dict[str, Any]:
    """Plans zero-placeholder Day-0 artifacts: emits knowledge docs only when PO supplied content."""
    planned: list[tuple[pathlib.Path, bytes, str]] = []
    preserved: list[str] = []

    optional_docs: list[tuple[str, str]] = []
    if profile.get("requirements"):
        req_lines = [f"# Requirements (`{profile['slug']}`)", ""]
        for req in profile["requirements"]:
            req_lines.append(f"## {req['id']}: {req['summary']}")
            for ac in req.get("acceptance_criteria") or []:
                req_lines.append(f"- {ac}")
            req_lines.append("")
        optional_docs.append((f"{factory_dir_rel}/knowledge/requirements.md", "\n".join(req_lines).rstrip() + "\n"))
    if profile.get("decisions"):
        dec_lines = [f"# Architecture Decisions (`{profile['slug']}`)", ""]
        for dec in profile["decisions"]:
            dec_lines.append(f"- **{dec['id']} ({dec.get('status', 'accepted')}) — {dec['title']}:** {dec['decision']}")
        optional_docs.append((f"{factory_dir_rel}/knowledge/decisions.md", "\n".join(dec_lines) + "\n"))
    if profile.get("glossary"):
        gl_lines = [f"# Domain Glossary (`{profile['slug']}`)", ""]
        for item in profile["glossary"]:
            gl_lines.append(f"- **{item['term']}:** {item['definition']}")
        optional_docs.append((f"{factory_dir_rel}/knowledge/glossary.md", "\n".join(gl_lines) + "\n"))

    for rel, content in optional_docs:
        path = assert_no_symlink_escape(repo, repo / rel)
        if path.exists() and not force_knowledge:
            preserved.append(rel)
        else:
            planned.append((path, content.encode("utf-8"), rel))

    roster = profile.get("roster") or {}
    preset = str(roster.get("preset") or "lean")
    enabled = roster.get("enabled_roles") or []
    disabled = [d["role"] if isinstance(d, dict) else str(d) for d in (roster.get("disabled_roles") or [])]
    mono = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
    subdir = str(mono.get("subdir") or "").strip() if mono.get("enabled") else ""
    w0_open = [g for g in (profile.get("wave_0") or []) if isinstance(g, dict) and g.get("status", "open") != "done"]
    tc = profile.get("toolchain") if isinstance(profile.get("toolchain"), dict) else {}
    origin_url = read_git_origin_url(repo)
    hc_prefix = compute_harness_config_prefix(
        str(profile["pack"]),
        str(profile["slug"]),
        mono,
        bool(tc.get("dockerfile") or tc.get("tester_dockerfile")),
        origin_url=origin_url,
    )

    autonomy_mode = str(profile.get("autonomy") or "supervised")
    dispatch_gate_note = (
        "Small (Depth-1) issues dispatch directly; Chunky or Large (Depth-3) issues pause on `web.decisions` until human approval."
        if autonomy_mode == "supervised"
        else "`factory:ready` or direct chat requests authorize immediate Depth-1 and Depth-3 dispatch (Day-0 standby and human PR merge still apply)."
    )
    git_support_tier = str(profile.get("git_support_tier") or "native_github")
    post_issue_updates = effective_post_issue_updates(profile)
    # Defer live opt-out resolution to factory.yaml so manual Day-2 edits never contradict this brief (M2).
    if git_support_tier == "best_effort":
        issue_updates_note = (
            f"read `intake.post_issue_updates` from `{factory_dir_rel}/factory.yaml` before posting "
            f"(value at emit time: `intake.post_issue_updates={str(post_issue_updates).lower()}`, "
            "inactive on `best_effort` hosting — keep kickoff and milestone updates in Scion Web Chat)"
        )
    elif post_issue_updates:
        issue_updates_note = (
            f"read `intake.post_issue_updates` from `{factory_dir_rel}/factory.yaml` before posting "
            "(value at emit time: `intake.post_issue_updates=true` — follow `gcp-fde-guardrails` Rule 8 "
            "with `<!-- scion-factory -->` and skip silently if set to `false`)"
        )
    else:
        issue_updates_note = (
            f"read `intake.post_issue_updates` from `{factory_dir_rel}/factory.yaml` before posting "
            "(value at emit time: `intake.post_issue_updates=false`, opt-out active — "
            "keep kickoff and milestone updates in Scion Web Chat)"
        )
    brief_lines = [
        f"# Coordinator Standby Brief (`{coordinator_name}`)",
        "",
        f"- Factory config: `{factory_dir_rel}/factory.yaml` (confirmed by `{profile['confirmed_by']}`)",
        f"- Pack: `{profile['pack']}@{profile['pack_version']}` | Preset: `{preset}` | Autonomy: `{autonomy_mode}` | Deploy: `{profile.get('deploy_target', 'default')}`",
        f"- Dispatch gate: {dispatch_gate_note}",
        f"- Issue updates: {issue_updates_note}",
        f"- Harness config prefix for ALL spawned workers: `harness_config_prefix={hc_prefix}` (pass `--harness-config {hc_prefix}-<harness>` on every `scion start`)",
    ]
    if tc.get("tester_dockerfile"):
        brief_lines.append(
            f"- Heavy tester harness config (qa-tester / E2E): `--harness-config {hc_prefix}-tester-antigravity-vertex`"
        )
    brief_lines.extend([
        f"- Scope: `{subdir or 'repository root'}` | Git hosting: `{profile.get('git_support_tier', 'native_github')}`",
        f"- Enabled roles: `{', '.join(enabled) if enabled else 'preset defaults'}`",
        f"- Disabled roles (do not spawn): `{', '.join(disabled) if disabled else 'none'}`",
        f"- Open Wave-0 modernization gaps: `{len(w0_open)}` | Seeded Wave-1 tasks: `{len(profile.get('waves') or [])}`",
        "",
        "## First-Turn Standby Gate",
        f"1. Read `{factory_dir_rel}/factory.yaml` and `AGENTS.md`.",
        "2. Post a concise readiness summary in Scion Chat listing Wave-1 tasks, active roster preset, and open Wave-0 items.",
        "3. Do NOT spawn workers or open PRs yet. Run `sciontool status blocked` until the Product Owner approves execution.",
    ])
    brief_rel = f"{factory_dir_rel}/coordinator-bootstrap-brief.md"
    planned.append((assert_no_symlink_escape(repo, repo / brief_rel), ("\n".join(brief_lines) + "\n").encode("utf-8"), brief_rel))
    return {"writes": planned, "preserved": preserved}
