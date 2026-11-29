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
    compute_harness_config_prefix,
    resolve_conventions_skill_dir,
    resolve_factory_dir_rel,
)
from scripts.lib.onboard_roles import PACK_PREFIXES
from scripts.lib.onboard_summary_md import (
    render_blueprint_markdown,
    render_scan_sanity_check_markdown,
)
from scripts.lib.onboard_tier_a import read_git_origin_url, scan_tier_a_signals

DEFAULT_LIMITS: dict[str, Any] = {
    "default_max_duration": "2h",
    "default_max_turns": 60,
    "default_max_model_calls": 150,
    "auto_suspend_idle": True,
}

DEFAULT_KAIZEN: dict[str, Any] = {
    "enabled": True,
    "schedule_cron": "0 0 * * *",
    "time_zone": "America/Sao_Paulo",
    "enable_gcp_obs": False,
}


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


def _collect_brownfield_inferred(profile: dict[str, Any], repo_dir: pathlib.Path | None) -> dict[str, Any]:
    """Combines profile-recorded discovery fields with live Tier-A signals when repo_dir is provided."""
    tier_a = scan_tier_a_signals(repo_dir.resolve()) if (repo_dir and repo_dir.is_dir()) else {}
    gf = profile.get("git_flow") if isinstance(profile.get("git_flow"), dict) else {}
    mono = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
    return {
        "git_host": str(tier_a.get("remote_host") or ("github" if profile.get("git_support_tier") == "native_github" else "unknown")),
        "git_support_tier": str(profile.get("git_support_tier") or tier_a.get("git_support_tier") or "native_github"),
        "base_branch": str(gf.get("base_branch") or "main"),
        "ci_platform": str(gf.get("ci_platform") or "none"),
        "ci_workflows": list(gf.get("workflows") or tier_a.get("ci_workflow_pointers") or []),
        "task_wrappers": list(tier_a.get("task_wrappers") or []),
        "monorepo_detected": bool(mono.get("enabled") or (tier_a.get("monorepo") or {}).get("detected")),
        "monorepo_tool": mono.get("tool") or (tier_a.get("monorepo") or {}).get("tool"),
        "runtime_versions": dict(tier_a.get("version_pins") or {}),
        "detected_binaries": list(profile.get("detected_binaries") or []),
        "missing_binaries": list(profile.get("missing_binaries") or []),
        "heavy_test_binaries": list(profile.get("heavy_test_binaries") or []),
        "ai_files_detected": list(profile.get("ai_files_detected") or tier_a.get("ai_files") or []),
        "acknowledged_workspace_hazards": list(profile.get("acknowledged_workspace_hazards") or []),
        "local_services": list(tier_a.get("local_services") or []),
        "private_registries": list(tier_a.get("private_registries") or []),
        "tier_c_warnings": list(tier_a.get("tier_c_warnings") or []),
        "knowledge_sources": list(profile.get("knowledge_sources") or []),
    }


def build_blueprint_summary(
    profile: dict[str, Any],
    *,
    repo_dir: pathlib.Path | None = None,
    pack_manifest: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Builds a structured Factory Blueprint Summary from a draft or emitted factory.yaml."""
    pack = str(profile.get("pack") or "generic")
    pack_prefix = PACK_PREFIXES.get(pack, pack)
    slug = str(profile.get("slug") or "app-factory")
    diversity = str(profile.get("diversity_profile") or "cross-model")

    harnesses, routing = build_default_harnesses_and_routing(
        diversity_profile=diversity,
        raw_harnesses=profile.get("harnesses") if isinstance(profile.get("harnesses"), dict) else None,
        raw_routing=profile.get("model_routing") if isinstance(profile.get("model_routing"), dict) else None,
    )
    limits = {**DEFAULT_LIMITS, **(profile.get("limits") if isinstance(profile.get("limits"), dict) else {})}
    mono = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
    mono_enabled = bool(mono.get("enabled"))
    coord_prefix = str(mono.get("agent_prefix") or pack_prefix) if mono_enabled else pack_prefix
    raw_kaizen = profile.get("kaizen") if isinstance(profile.get("kaizen"), dict) else {}
    kaizen = {**DEFAULT_KAIZEN, "coordinator_agent": str(raw_kaizen.get("coordinator_agent") or f"{coord_prefix}-coordinator"), **raw_kaizen}

    roster = profile.get("roster") if isinstance(profile.get("roster"), dict) else {}
    enabled_roles = [str(r) for r in (roster.get("enabled_roles") or [])]
    disabled_roles = _normalize_disabled_roles(list(roster.get("disabled_roles") or []))
    role_table = [
        {"role": role, "template": f"{pack_prefix}-{role}", **_resolve_role_routing(role, routing, str(harnesses.get("default") or "antigravity-vertex"))}
        for role in enabled_roles
    ]

    catalog = load_pack_skill_catalog(pack, pack_manifest)
    excluded = [str(s) for s in (profile.get("exclude_skills") or [])]
    excluded_set = set(excluded)
    active_project_skills = [s for s in catalog["project_skills"] if s not in excluded_set]
    active_role_skills = {
        role: [s for s in catalog["role_skills"].get(role, []) if s not in excluded_set]
        for role in enabled_roles
        if catalog["role_skills"].get(role)
    }

    factory_dir_rel = resolve_factory_dir_rel(profile)
    conv_dir_rel = resolve_conventions_skill_dir(profile)
    custom_overlays = [
        str(ov["dir"])
        for ov in (profile.get("overlay_skills") or [])
        if isinstance(ov, dict) and ov.get("dir") and str(ov["dir"]) != conv_dir_rel
    ]
    overlay_skills = [f"{conv_dir_rel} (auto)", *custom_overlays]

    tc = profile.get("toolchain") if isinstance(profile.get("toolchain"), dict) else {}
    has_custom_df = bool(tc.get("dockerfile") or tc.get("tester_dockerfile") or profile.get("missing_binaries"))
    origin_url = read_git_origin_url(repo_dir.resolve()) if (repo_dir and repo_dir.is_dir()) else ""
    hc_prefix = compute_harness_config_prefix(pack, slug, mono, has_custom_df, origin_url=origin_url)

    planned_outputs = [
        f"{factory_dir_rel}/factory.yaml",
        f"{factory_dir_rel}/coordinator-bootstrap-brief.md",
        f"{conv_dir_rel}/SKILL.md",
        "AGENTS.md (surgical <= 6 KB block)",
    ]
    if tc.get("dockerfile") or profile.get("missing_binaries"):
        planned_outputs.append(str(tc.get("dockerfile") or f"{factory_dir_rel}/Dockerfile.customer"))
    if tc.get("tester_dockerfile") or profile.get("heavy_test_binaries"):
        planned_outputs.append(str(tc.get("tester_dockerfile") or f"{factory_dir_rel}/Dockerfile.customer-tester"))
    for key, fname in (("requirements", "requirements.md"), ("decisions", "decisions.md"), ("glossary", "glossary.md")):
        if profile.get(key):
            planned_outputs.append(f"{factory_dir_rel}/knowledge/{fname}")

    existing_hub = bool(profile.get("existing_hub", False))
    shared_hub_warning = (
        "existing_hub=true preserves Hub-global limits so sibling factories stay intact. "
        "Pass tighter per-factory limits on agent start or in coordinator instructions."
        if existing_hub
        else None
    )
    intake_cfg = profile.get("intake") if isinstance(profile.get("intake"), dict) else {"enabled": False}
    hub_experiments = [
        "web.decisions",
        "hub.artifacts",
        "web.artifact_review_editor",
        "hub.artifact_archive",
        "lifecycle.never_suspend",
        "hub.admin_managed_brokers",
    ]
    if limits.get("auto_suspend_idle", True):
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
                if intake_cfg.get("enabled")
                else "not registered (intake disabled)"
            ),
        },
    }

    return {
        "identity": {
            "slug": slug,
            "pack": pack,
            "pack_version": str(profile.get("pack_version") or ""),
            "confirmed_by": str(profile.get("confirmed_by") or "(pending human sign-off)"),
            "existing_hub": existing_hub,
            "mode": str(profile.get("mode") or "sandbox-direct"),
            "deploy_target": str(profile.get("deploy_target") or "none"),
            "autonomy": str(profile.get("autonomy") or "supervised"),
            "diversity_profile": diversity,
            "git_support_tier": str(profile.get("git_support_tier") or "native_github"),
            "mission": str(profile.get("mission") or "(pending)"),
            "non_goals": list(profile.get("non_goals") or []),
            "monorepo": mono if mono_enabled else {"enabled": False},
            "harness_config_prefix": hc_prefix,
        },
        "brownfield_inferred": _collect_brownfield_inferred(profile, repo_dir),
        "harnesses": harnesses,
        "roles_and_models": {
            "preset": str(roster.get("preset") or "lean"),
            "max_wip": int(roster.get("max_wip") or 3),
            "reviewer_replicas": int(roster.get("reviewer_replicas") or 1),
            "enabled": role_table,
            "disabled": disabled_roles,
        },
        "cost_and_limits": {
            "limits": limits,
            "shared_hub_limits_warning": shared_hub_warning,
            "kaizen": kaizen,
            "intake": intake_cfg,
        },
        "skills": {
            "project_skills": active_project_skills,
            "role_skills": active_role_skills,
            "overlay_skills": overlay_skills,
            "excluded_skills": excluded,
        },
        "verification_and_toolchain": {
            "commands": profile.get("commands") or {},
            "evaluation_pyramid": profile.get("evaluation_pyramid") or {},
            "toolchain": tc,
            "not_verifiable_in_sandbox": list(profile.get("not_verifiable_in_sandbox") or []),
        },
        "scion_platform_defaults": scion_platform_defaults,
        "backlog": {
            "wave_0_open": len([g for g in (profile.get("wave_0") or []) if isinstance(g, dict) and g.get("status", "open") != "done"]),
            "wave_1_tasks": len(profile.get("waves") or []),
            "invariants": list(profile.get("invariants") or []),
        },
        "planned_outputs": planned_outputs,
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
