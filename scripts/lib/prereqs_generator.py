"""Dynamic GCP prerequisite and tfvars generator derived from Terraform HCL and factory profiles.

Computes least-privilege Stage 01/02 toggles, project APIs, Service Accounts, Custom Roles,
and applicable Org Policies directly from `deploy/01-landing-zone/*.tf` with zero manual drift.
"""
from __future__ import annotations

import pathlib
from typing import Any

from scripts.lib.gcp_org_policies import filter_applicable_org_policies
from scripts.lib.onboard_roles import PACK_PREFIXES
from scripts.lib.prereqs_tfvars import (
    default_prefix,
    parse_github_slug,
    render_stage01_delta_tfvars,
    render_stage01_tfvars,
    render_stage02_tfvars,
    validate_github_repo,
    validate_name_prefix,
    validate_project_id,
    validate_region_and_zone,
    validate_slug,
)
from scripts.lib.tf_prereqs_parser import parse_terraform_catalog, safe_evaluate_tf_condition

_PACK_VAR_PREFIX = {"adk": "ADK", "gecx": "GECX", "generic": "GENERIC"}


def _detect_live_probe_overrides(live_probe: dict[str, Any] | None) -> dict[str, bool]:
    """Extracts deterministic tfvars adjustments from a prior `doctor --json` probe."""
    out = {"drs_enforced": False, "locations_enforced": False, "cmek_enforced": False, "trusted_img_enforced": False}
    for chk in (live_probe.get("checks") or []) if isinstance(live_probe, dict) else ():
        if not isinstance(chk, dict) or chk.get("status") != "warn" or "Enforced on" not in str(chk.get("detail") or ""):
            continue
        name = str(chk.get("name") or "")
        if name.endswith("iam.allowedPolicyMemberDomains"):
            out["drs_enforced"] = True
        elif name.endswith("gcp.resourceLocations"):
            out["locations_enforced"] = True
        elif name.endswith("gcp.restrictNonCmekServices"):
            out["cmek_enforced"] = True
        elif name.endswith("compute.trustedImageProjects"):
            out["trusted_img_enforced"] = True
    return out


def _resolve_apis(catalog_apis: dict[str, Any], flags: dict[str, Any]) -> dict[str, list[str]]:
    """Evaluates `apis.tf` branches against Stage 01 flags and deduplicates per project role."""

    def collect(section_key: str) -> list[str]:
        """Collects base and active flag-gated APIs for one Stage 01 project section."""
        sec = catalog_apis.get(section_key) or {}
        items = list(sec.get("base") or [])
        for branch in sec.get("conditional") or []:
            if flags.get(branch["flag"]):
                for api in branch["apis"]:
                    if api not in items:
                        items.append(api)
        return items

    return {
        "hub": collect("hub_apis"),
        "inference": collect("inference_apis"),
        "sandbox": collect("sandbox_apis") if flags.get("enable_sandbox_project") else [],
    }


def _resolve_projects_and_topology(
    *, topology: str, pack: str, mode: str, deploy_target: str,
    hub_project_id: str, inference_project_id: str, sandbox_project_id: str, strict_project_ids: bool,
) -> tuple[bool, str, str, str, str, bool]:
    """Resolves project IDs, effective topology label, and cross-project exposure."""
    enable_sandbox = False if topology == "no-sandbox" else not (
        topology == "auto" and deploy_target == "none" and (mode == "ci-only" or pack == "generic")
    )
    hub_p = validate_project_id(hub_project_id, "hub", allow_empty=True, strict=strict_project_ids) or "<HUB_PROJECT_ID>"
    inf_default = hub_p if topology in ("1-project", "2-project") else "<INFERENCE_PROJECT_ID>"
    inf_p = validate_project_id(inference_project_id, "inference", allow_empty=True, strict=strict_project_ids) or inf_default
    sbx_default = hub_p if topology == "1-project" else "<SANDBOX_PROJECT_ID>"
    sbx_raw = validate_project_id(sandbox_project_id, "sandbox", allow_empty=True, strict=strict_project_ids)
    sbx_p = (sbx_raw or sbx_default) if enable_sandbox else ""

    real_ids = {p for p in (hub_p, inf_p, sbx_p) if p and not p.startswith("<")}
    if topology == "1-project" and len(real_ids) > 1:
        raise ValueError(f"topology='1-project' conflicts with multiple distinct project IDs: {sorted(real_ids)}.")

    if not enable_sandbox:
        resolved_topology = "no-sandbox"
    elif topology != "auto":
        resolved_topology = topology
    elif len(real_ids) == 1 and not any(p.startswith("<") for p in (hub_p, inf_p, sbx_p)):
        resolved_topology = "1-project"
    elif hub_p == inf_p and not hub_p.startswith("<"):
        resolved_topology = "2-project"
    else:
        resolved_topology = "3-project"

    if real_ids and not any(p.startswith("<") for p in (hub_p, inf_p, *([sbx_p] if enable_sandbox else []))):
        cross_project = len(real_ids) > 1
    elif not enable_sandbox:
        cross_project = hub_p != inf_p
    else:
        cross_project = resolved_topology != "1-project"
    return enable_sandbox, resolved_topology, hub_p, inf_p, sbx_p, cross_project


def generate_prereqs_plan(
    repo_root: pathlib.Path, profile: dict[str, Any], *, topology: str = "auto", runtime: str | None = None,
    hub_project_id: str = "", inference_project_id: str = "", sandbox_project_id: str = "",
    region: str = "us-central1", zone: str = "", name_prefix: str = "", create_custom_vpc: bool = True,
    enable_delta_watcher: bool | None = None, enable_scheduled_janitor: bool | None = None,
    enable_github_wif: bool | None = None, enable_iap_proxy: bool | None = None,
    github_repo: str = "", live_probe: dict[str, Any] | None = None, strict_project_ids: bool = True,
) -> dict[str, Any]:
    """Builds a complete least-privilege GCP prerequisite plan from Terraform and a factory profile."""
    pack = str(profile.get("pack") or "generic")
    slug = validate_slug(str(profile.get("slug") or f"{pack}-factory"))
    mode = str(profile.get("mode") or "sandbox-direct")
    deploy_target = str(profile.get("deploy_target") or "none")
    existing_hub = bool(profile.get("existing_hub", False))
    diversity = str(profile.get("diversity_profile") or "cross-model")
    harnesses = profile.get("harnesses") if isinstance(profile.get("harnesses"), dict) else {}
    claude_enabled = bool(harnesses.get("claude_model_garden_enabled", False)) or diversity == "cross-vendor"
    intake = profile.get("intake") if isinstance(profile.get("intake"), dict) else {}
    hub_cfg = profile.get("hub") if isinstance(profile.get("hub"), dict) else {}
    finops_cfg = profile.get("finops") if isinstance(profile.get("finops"), dict) else {}
    ci_cfg = profile.get("ci") if isinstance(profile.get("ci"), dict) else {}
    mono_cfg = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
    kaizen_cfg = profile.get("kaizen") if isinstance(profile.get("kaizen"), dict) else {}
    git_tier = str(profile.get("git_support_tier") or "native_github")
    pack_prefix = PACK_PREFIXES.get(pack, pack)
    default_coord_prefix = (
        str(mono_cfg.get("agent_prefix") or pack_prefix).strip()
        if mono_cfg.get("enabled")
        else pack_prefix
    )
    dw_coordinator_agent = str(kaizen_cfg.get("coordinator_agent") or f"{default_coord_prefix}-coordinator").strip()
    dw_max_issues = int(intake.get("max_concurrent_issues") or 2)
    dw_scope_label = str(intake.get("scope_label") or "").strip()

    using_default_rt_jan = runtime is None and enable_scheduled_janitor is None and not hub_cfg.get("runtime") and finops_cfg.get("scheduled_janitor") is None
    eff_runtime = str(runtime or hub_cfg.get("runtime") or "lite-vm")
    eff_janitor_req = enable_scheduled_janitor if enable_scheduled_janitor is not None else bool(finops_cfg.get("scheduled_janitor", False))
    eff_iap_proxy = enable_iap_proxy if enable_iap_proxy is not None else bool(hub_cfg.get("enable_iap_proxy", False))
    clean_region, clean_zone = validate_region_and_zone(region, zone)
    eff_prefix = validate_name_prefix(name_prefix) if name_prefix else default_prefix(slug, pack)
    clean_gh_repo = validate_github_repo(github_repo)

    enable_sandbox, resolved_topology, hub_p, inf_p, sbx_p, cross_project = _resolve_projects_and_topology(
        topology=topology, pack=pack, mode=mode, deploy_target=deploy_target,
        hub_project_id=hub_project_id, inference_project_id=inference_project_id,
        sandbox_project_id=sandbox_project_id, strict_project_ids=strict_project_ids,
    )
    dw_enabled = enable_delta_watcher if enable_delta_watcher is not None else (bool(intake.get("enabled", False)) and str(intake.get("provider") or "github") == "github")
    ci_provider = str(ci_cfg.get("provider") or "").lower()
    prof_wif = ci_cfg.get("enable_github_wif")
    default_wif = enable_sandbox and git_tier == "native_github" and ci_provider != "self-hosted" and prof_wif is not False
    wif_req = enable_github_wif if enable_github_wif is not None else default_wif

    ignored_flags: list[str] = []
    if not enable_sandbox:
        if enable_github_wif is True:
            ignored_flags.append("enable_github_wif ignored because sandbox is disabled.")
        if eff_janitor_req:
            ignored_flags.append("enable_scheduled_janitor ignored because sandbox is disabled.")

    probe = _detect_live_probe_overrides(live_probe)
    gecx_on = enable_sandbox and pack == "gecx"
    adk_on = enable_sandbox and pack == "adk"
    generic_on = enable_sandbox and pack == "generic" and deploy_target != "none"
    enabled_packs = [p for p, on in (("gecx", gecx_on), ("adk", adk_on), ("generic", generic_on)) if on]
    flags: dict[str, Any] = {
        "enable_sandbox_project": enable_sandbox, "packs": enabled_packs,
        "enable_gecx_sandbox_roles": gecx_on, "enable_adk_sandbox_roles": adk_on, "enable_generic_sandbox_roles": generic_on,
        "enable_github_wif": bool(wif_req and enable_sandbox), "enable_delta_watcher": dw_enabled,
        "enable_scheduled_janitor": bool(eff_janitor_req and enable_sandbox),
        "enable_agent_engine_re_ar_reader": False, "create_custom_vpc": create_custom_vpc,
        "staging_bucket_location": clean_region if probe["locations_enforced"] else "US",
        "staging_bucket_kms_key_name": "<KMS_KEY_NAME>" if probe["cmek_enforced"] else "",
        "delta_watcher_token_secret_id": "delta-watcher-github-token" if dw_enabled else "",
        "delta_watcher_bucket_kms_key_name": "<KMS_KEY_NAME>" if (dw_enabled and probe["cmek_enforced"]) else "",
        "github_repository": clean_gh_repo, "github_repositories": [],
    }

    catalog = parse_terraform_catalog(repo_root)
    warnings = list(ignored_flags)
    sas, roles = [], []
    for item in catalog["service_accounts"]:
        inc, ok = safe_evaluate_tf_condition(item["count_expr"], flags)
        if not ok:
            warnings.append(f"Kept SA {item['resource_name']} with unsupported count expression: {item['count_expr']}")
        if inc:
            sas.append(item)
    for role in catalog["custom_roles"]:
        inc, ok = safe_evaluate_tf_condition(role["count_expr"], flags)
        if not ok:
            warnings.append(f"Kept Custom Role {role['role_id']} with unsupported count expression: {role['count_expr']}")
        if inc:
            roles.append(role)

    triggers = {eff_runtime.replace("-", "_")}
    if cross_project:
        triggers.add("cross_project")
    if flags["enable_github_wif"]:
        triggers.add("github_wif")
    if claude_enabled:
        triggers.add("cross_vendor")

    var_pfx = _PACK_VAR_PREFIX.get(pack, "GENERIC")
    req_vars = [
        "GCP_WIF_PROVIDER", f"{var_pfx}_SANDBOX_PROJECT_ID", f"{var_pfx}_SANDBOX_PROJECT_NUMBER",
        f"{var_pfx}_EVALUATOR_SA_EMAIL", f"{var_pfx}_JANITOR_SA_EMAIL", f"{var_pfx}_RUNTIME_IMAGE_DIGEST",
    ]
    if pack == "generic" and clean_region != "us-central1":
        req_vars.append("GENERIC_SANDBOX_REGION")
    opt_vars = [f"{var_pfx}_FACTORY_CONFIG"] if mono_cfg.get("enabled") else []
    github_ci = {
        "enabled": flags["enable_github_wif"], "repository": clean_gh_repo, "required_variables": req_vars,
        "optional_variables": opt_vars,
        "labels": ["eval-change-approved", "no-verdict-approved"], "protected_paths": [".github/**", ".factory/**"],
    }
    stage02_vars = (catalog.get("stage02_variables") or {}).get(eff_runtime) or {}
    return {
        "schema_version": "1",
        "identity": {
            "slug": slug, "pack": pack, "mode": mode, "deploy_target": deploy_target,
            "existing_hub": existing_hub, "diversity_profile": diversity, "topology": resolved_topology,
            "runtime": eff_runtime, "region": clean_region, "zone": clean_zone, "name_prefix": eff_prefix,
            "projects": {"hub": hub_p, "inference": inf_p, "sandbox": sbx_p},
            "using_default_runtime_and_janitor": using_default_rt_jan,
        },
        "stage01_toggles": flags, "apis_by_project": _resolve_apis(catalog["apis"], flags),
        "service_accounts": sas, "custom_roles": roles, "org_policies": filter_applicable_org_policies(triggers),
        "probe_overrides": probe,
        "finops_and_licensing": {"model_garden_partner_opt_in": claude_enabled, "gemini_enterprise_license": enable_sandbox and pack == "adk", "native_token_budgets_guidance": True, "tpm_quota_guidance": True},
        "github_ci": github_ci if flags["enable_github_wif"] else None,
        "delta_watcher": {
            "enabled": dw_enabled,
            "coordinator_agent": dw_coordinator_agent,
            "max_concurrent_issues": dw_max_issues,
            "scope_label": dw_scope_label,
        },
        "iap_proxy": {
            "enabled": eff_iap_proxy,
        },
        "ignored_flags": ignored_flags, "warnings": warnings,
        "all_stage01_variables": sorted(catalog["stage01_variables"].keys()),
        "stage02_required_variables": sorted(k for k, v in stage02_vars.items() if v.get("required")),
    }


__all__ = ["generate_prereqs_plan", "parse_github_slug", "render_stage01_delta_tfvars", "render_stage01_tfvars", "render_stage02_tfvars"]
