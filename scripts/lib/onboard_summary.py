"""Structured Factory Blueprint Summary builder for pre-emit PO sign-off.

Combines Tier-A brownfield discovery facts with PO/Engineering decisions (roles,
harnesses, per-role model tiers, thinking levels, cost limits, effective skills,
intake/Kaizen schedules, and planned file outputs) with zero jsonschema dependency.
Markdown formatting lives in `scripts/lib/onboard_summary_md.py`.
"""
from __future__ import annotations

import pathlib
from typing import Any

from scripts.lib.io_utils import load_yaml
from scripts.lib.model_routing import build_default_harnesses_and_routing
from scripts.lib.onboard_factory_v2 import (
    DEFAULT_FACTORY_KAIZEN,
    DEFAULT_FACTORY_LIMITS,
    GENERATED_DOCKERFILE_HEADER,
    check_v2_readiness,
    compute_harness_config_prefix,
    ensure_scion_gitignore_bytes,
    merge_factory_v2_config,
    resolve_conventions_skill_dir,
    resolve_factory_dir_rel,
    should_emit_verdict_gate_workflow,
)
from scripts.lib.onboard_parsers import detect_binaries_and_commands
from scripts.lib.onboard_roles import PACK_PREFIXES, normalize_overlay_role
from scripts.lib.onboard_summary_md import (
    render_blueprint_markdown,
    render_scan_sanity_check_markdown,
)
from scripts.lib.onboard_tier_a import read_git_origin_url, scan_tier_a_signals
from scripts.lib.onboard_validator import check_monorepo_sibling_collisions
from scripts.lib.prereqs_renderer import build_summary_gcp_prerequisites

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
    if should_emit_verdict_gate_workflow(repo_dir, effective):
        planned_outputs.append(f".github/workflows/{pack}-verdict-gate.yml")

    existing_hub = _safe_bool(effective.get("existing_hub"), default=False)
    # Reflect Stage 03 per-project limit and token budget enforcement vs Hub-inherited auto_suspend_idle (L7, ADR-026).
    shared_hub_warning = (
        "existing_hub=true preserves Hub-global settings so sibling factories stay intact. "
        "Stage 03 enforces default_max_duration, default_max_turns, default_max_model_calls, and project-scoped "
        "limits.token_budgets on this project only (fail-closed; requires SCION_HUB_TOKEN with quota:read/create/update "
        "or --allow-missing-project-limits override). auto_suspend_idle and lifecycle.* experiments stay inherited from Phase A platform-init."
        if existing_hub
        else None
    )
    intake_cfg = effective.get("intake") if isinstance(effective.get("intake"), dict) else {"enabled": False}
    hub_experiments = [
        "web.decisions",
        "hub.artifacts",
        "web.artifact_review_editor",
        "hub.artifact_archive",
        "lifecycle.never_suspend",
        "hub.admin_managed_brokers",
        "tokenomics.usage_ledger",
        "tokenomics.token_budgets",
    ]
    # On shared Hubs, lifecycle.idle_suspend is managed once by Phase A platform-init rather than per-factory limits (L7).
    if existing_hub or limits.get("auto_suspend_idle", True):
        hub_experiments.insert(4, "lifecycle.idle_suspend")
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

    max_wip = _safe_int(roster.get("max_wip"), 3, "roster.max_wip", validation_warnings)
    reviewer_replicas = _safe_int(roster.get("reviewer_replicas"), 1, "roster.reviewer_replicas", validation_warnings)

    catalog_root = pathlib.Path(__file__).resolve().parent.parent.parent
    gcp_prerequisites, prereq_warn = build_summary_gcp_prerequisites(catalog_root, effective, existing_hub)
    if prereq_warn:
        validation_warnings.append(prereq_warn)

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
            "max_wip": max_wip,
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
            "evaluation_pyramid": effective.get("evaluation_pyramid") or {},
            "toolchain": tc,
            "planned_dockerfile": planned_core_df,
            "planned_tester_dockerfile": planned_tester_df,
            "not_verifiable_in_sandbox": list(effective.get("not_verifiable_in_sandbox") or []),
        },
        "scion_platform_defaults": scion_platform_defaults,
        "gcp_prerequisites": gcp_prerequisites,
        "backlog": {
            "wave_0_open": len([g for g in (effective.get("wave_0") or []) if isinstance(g, dict) and g.get("status", "open") != "done"]),
            "wave_1_tasks": len(effective.get("waves") or []),
            "invariants": list(effective.get("invariants") or []),
        },
        "planned_outputs": planned_outputs,
        "preserved_day2_overrides": preserved_day2_overrides,
        # Deduplicate repeated ADR-025 or readiness warnings while preserving first-seen order (P2-2).
        "validation_warnings": list(dict.fromkeys(validation_warnings)),
        "editable_before_signoff": True,
    }


__all__ = [
    "DEFAULT_KAIZEN",
    "DEFAULT_LIMITS",
    "build_blueprint_summary",
    "find_pack_manifest",
    "load_pack_skill_catalog",
    "render_blueprint_markdown",
    "render_scan_sanity_check_markdown",
]
