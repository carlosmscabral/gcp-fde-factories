"""Declarative GCP prerequisite and tfvars generator backed by deploy/01-landing-zone/prereqs.yaml.

Computes least-privilege Stage 01/02 toggles, project APIs, Service Accounts, Custom Roles,
and applicable Org Policies from the CI-tested `prereqs.yaml` manifest (W2-1) and fills
Stage 01 -> Stage 02 handoff outputs automatically when `--landing-zone` is provided (W2-3).
"""
from __future__ import annotations

import pathlib
import re
from typing import Any

from scripts.lib.ci_gate import PR_HYGIENE_CHECK_NAME, SDD_GATE_CHECK_NAME, resolve_effective_ci_gate
from scripts.lib.gcp_org_policies import filter_applicable_org_policies
from scripts.lib.io_utils import load_yaml
from scripts.lib.onboard_roles import PACK_PREFIXES
from scripts.lib.onboard_validator import (
    DEFAULT_CONCURRENT_ISSUES,
    merge_default_veto_labels,
    validate_intake_config,
)
from scripts.lib.prereqs_tfvars import (
    default_prefix,
    parse_github_slug,
    render_stage01_delta_tfvars,
    render_stage01_tfvars,
    render_stage02_tfvars,
    validate_custom_role_id,
    validate_github_repo,
    validate_name_prefix,
    validate_project_id,
    validate_region_and_zone,
    validate_slug,
)

_PACK_VAR_PREFIX = {"adk": "ADK", "gecx": "GECX", "generic": "GENERIC"}
_SCION_TAG_RE = re.compile(r"/releases/download/([^/]+)/")


def load_prereqs_catalog(repo_root: pathlib.Path) -> dict[str, Any]:
    """Loads the declarative Stage 01/02 prerequisite manifest verified by terraform test (W2-1)."""
    manifest = repo_root / "deploy" / "01-landing-zone" / "prereqs.yaml"
    if not manifest.is_file():
        raise FileNotFoundError(f"Missing declarative prerequisite manifest: {manifest}")
    data = load_yaml(manifest)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid prerequisite manifest (expected mapping): {manifest}")
    return data


def matches_prereq_when(when: dict[str, Any] | None, flags: dict[str, Any]) -> bool:
    """Evaluates declarative `when` rules from prereqs.yaml against computed Stage 01 flags."""
    if not isinstance(when, dict) or when.get("always"):
        return True
    for key in when.get("all_flags") or ():
        if not bool(flags.get(key, False)):
            return False
    any_flags = when.get("any_flags") or ()
    if any_flags and not any(bool(flags.get(key, False)) for key in any_flags):
        return False
    neg_nonempty = when.get("not_nonempty_flag")
    if neg_nonempty and bool(str(flags.get(str(neg_nonempty), "") or "").strip()):
        return False
    return True


def _lz_str(landing_zone: dict[str, Any] | None, key: str) -> str:
    """Unwraps a Terraform output JSON scalar (`{"value": ...}` or direct string) cleanly."""
    if not isinstance(landing_zone, dict) or key not in landing_zone:
        return ""
    entry = landing_zone[key]
    val = entry.get("value") if isinstance(entry, dict) and "value" in entry else entry
    return "" if val is None else str(val).strip()


def _read_scion_pin(repo_root: pathlib.Path) -> dict[str, str]:
    """Reads pinned scion_version and scion_binary_sha256 from root compat.yaml (2D-2)."""
    compat_path = repo_root / "compat.yaml"
    if not compat_path.is_file():
        return {"scion_version": "", "scion_binary_sha256": ""}
    compat = load_yaml(compat_path) or {}
    sc = compat.get("scion") if isinstance(compat.get("scion"), dict) else {}
    url_match = _SCION_TAG_RE.search(str(sc.get("binary_url") or ""))
    tag = url_match.group(1) if url_match else str((sc.get("tested") or [""])[0])
    sha = str(sc.get("binary_sha256") or "").strip().lower()
    return {"scion_version": tag, "scion_binary_sha256": sha}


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
    region: str = "", zone: str = "", name_prefix: str = "", create_custom_vpc: bool = True,
    existing_inference_predict_role_id: str = "",
    enable_delta_watcher: bool | None = None, enable_scheduled_janitor: bool | None = None,
    enable_github_wif: bool | None = None, enable_iap_proxy: bool | None = None,
    github_repo: str = "", target_repo: pathlib.Path | None = None, live_probe: dict[str, Any] | None = None,
    landing_zone: dict[str, Any] | None = None, strict_project_ids: bool = True,
) -> dict[str, Any]:
    """Builds a complete least-privilege GCP prerequisite plan from prereqs.yaml and a factory profile."""
    hub_project_id = hub_project_id or _lz_str(landing_zone, "hub_project_id")
    inference_project_id = inference_project_id or _lz_str(landing_zone, "inference_project_id")
    sandbox_project_id = sandbox_project_id or _lz_str(landing_zone, "sandbox_project_id")
    region = region or _lz_str(landing_zone, "region") or "us-central1"
    zone = zone or _lz_str(landing_zone, "zone")
    name_prefix = name_prefix or _lz_str(landing_zone, "name_prefix")
    pack = str(profile.get("pack") or "generic")
    slug = validate_slug(str(profile.get("slug") or f"{pack}-factory"))
    mode = str(profile.get("mode") or "sandbox-direct")
    deploy_target = str(profile.get("deploy_target") or "none")
    existing_hub = bool(profile.get("existing_hub", False))
    diversity = str(profile.get("diversity_profile") or "cross-model")
    harnesses = profile.get("harnesses") if isinstance(profile.get("harnesses"), dict) else {}
    claude_enabled = bool(harnesses.get("claude_model_garden_enabled", False)) or diversity == "cross-vendor"
    intake = profile.get("intake") if isinstance(profile.get("intake"), dict) else {}
    if "intake" in profile:
        intake_errs = validate_intake_config(profile, source_label="factory.yaml")
        if intake_errs:
            raise ValueError(intake_errs[0])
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
    dw_max_issues = intake["max_concurrent_issues"] if "max_concurrent_issues" in intake else DEFAULT_CONCURRENT_ISSUES
    dw_scope_label = str(intake.get("scope_label") or "").strip()
    # Emit the union with the 5 defaults so repository lists such as [] or ["spike"] never shrink the Terraform floor.
    dw_veto_labels = merge_default_veto_labels(intake.get("veto_labels"))

    # Runtime, janitor, IAP proxy, and WIF overrides come from explicit CLI/API arguments rather than non-schema profile keys (P2-4).
    using_default_rt_jan = runtime is None and enable_scheduled_janitor is None
    eff_runtime = str(runtime or "lite-vm").strip().lower()
    if eff_runtime not in ("lite-vm", "ha-gke"):
        raise ValueError(f"Unsupported runtime {runtime!r}: expected 'lite-vm' or 'ha-gke'.")
    eff_janitor_req = bool(enable_scheduled_janitor) if enable_scheduled_janitor is not None else (eff_runtime != "ha-gke")
    eff_iap_proxy = bool(enable_iap_proxy) if enable_iap_proxy is not None else False
    clean_region, clean_zone = validate_region_and_zone(region, zone)
    eff_prefix = validate_name_prefix(name_prefix) if name_prefix else default_prefix(slug, pack)
    clean_gh_repo = validate_github_repo(github_repo)
    clean_existing_inf_role = validate_custom_role_id(existing_inference_predict_role_id)

    enable_sandbox, resolved_topology, hub_p, inf_p, sbx_p, cross_project = _resolve_projects_and_topology(
        topology=topology, pack=pack, mode=mode, deploy_target=deploy_target,
        hub_project_id=hub_project_id, inference_project_id=inference_project_id,
        sandbox_project_id=sandbox_project_id, strict_project_ids=strict_project_ids,
    )
    dw_enabled = enable_delta_watcher if enable_delta_watcher is not None else (bool(intake.get("enabled", False)) and str(intake.get("provider") or "github") == "github")
    ci_gate_info = resolve_effective_ci_gate(target_repo, profile)
    resolved_ci_gate = str(ci_gate_info["resolved_gate"])
    default_wif = enable_sandbox and git_tier == "native_github" and bool(ci_gate_info["requires_wif_and_vars"])
    wif_req = enable_github_wif if enable_github_wif is not None else default_wif
    preserved_live_wif = False
    if enable_github_wif is None and not wif_req and enable_sandbox and _lz_str(landing_zone, "github_wif_provider_name"):
        wif_req = True
        preserved_live_wif = True

    ignored_flags: list[str] = []
    if preserved_live_wif:
        ignored_flags.append(
            "Preserved enable_github_wif = true because landing_zone has an active github_wif_provider_name "
            "(deleting a WIF pool reserves its ID for 30 days). This repository is not enrolled in github_repositories "
            "and needs no L2 WIF variables. Pass --no-enable-github-wif explicitly to remove the pool."
        )
    if eff_runtime == "ha-gke" and enable_sandbox:
        if enable_scheduled_janitor is None:
            ignored_flags.append(
                "enable_scheduled_janitor defaults to false on ha-gke because Stage 02 has no HA GKE Janitor module yet. "
                "Pass --enable-scheduled-janitor only when pairing with a custom CronJob or Cloud Run Job."
            )
        elif enable_scheduled_janitor is True:
            ignored_flags.append(
                "enable_scheduled_janitor = true on ha-gke provisions Stage 01 Scheduler IAM and APIs only. "
                "Deploy a matching Janitor Job separately because Stage 02 ha-gke omits the lite-vm Job."
            )
    if not enable_sandbox:
        if enable_github_wif is True:
            ignored_flags.append("enable_github_wif ignored because sandbox is disabled.")
        if enable_scheduled_janitor is True:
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
        "existing_inference_predict_role_id": clean_existing_inf_role,
        "staging_bucket_location": clean_region if probe["locations_enforced"] else "US",
        "staging_bucket_kms_key_name": "<KMS_KEY_NAME>" if probe["cmek_enforced"] else "",
        "delta_watcher_token_secret_id": "delta-watcher-github-token" if dw_enabled else "",
        "delta_watcher_bucket_kms_key_name": "<KMS_KEY_NAME>" if (dw_enabled and probe["cmek_enforced"]) else "",
        "github_repository": clean_gh_repo, "github_repositories": [],
    }

    catalog = load_prereqs_catalog(repo_root)
    warnings = list(ignored_flags)
    sas = [item for item in (catalog.get("service_accounts") or []) if matches_prereq_when(item.get("when"), flags)]
    roles = [role for role in (catalog.get("custom_roles") or []) if matches_prereq_when(role.get("when"), flags)]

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
    if pack == "gecx":
        req_vars.append("GECX_DEPLOYER_SA_EMAIL")
    if pack == "generic" and clean_region != "us-central1":
        req_vars.append("GENERIC_SANDBOX_REGION")
    opt_vars = [f"{var_pfx}_FACTORY_CONFIG"] if mono_cfg.get("enabled") else []
    recommended_hygiene_checks: list[str] = []
    if git_tier.strip().lower() == "native_github":
        _gf_cfg = profile.get("git_flow") if isinstance(profile.get("git_flow"), dict) else {}
        if str(_gf_cfg.get("github_preset") or "none").strip().lower() == "issue-driven":
            recommended_hygiene_checks.append(PR_HYGIENE_CHECK_NAME)
        _sdd_cfg = profile.get("sdd") if isinstance(profile.get("sdd"), dict) else {}
        _ci_plat = str(_gf_cfg.get("ci_platform") or "none").strip().lower()
        if str(_sdd_cfg.get("mode") or "none").strip().lower() == "lite" and _ci_plat in ("", "none", "github-actions"):
            recommended_hygiene_checks.append(SDD_GATE_CHECK_NAME)
    # Separate pool retention from repo CI enrollment so preserve-only L1/none repos never get appended to WIF (Q10-R2-1).
    wif_repo_enroll = bool(flags["enable_github_wif"] and not preserved_live_wif)
    github_ci = {
        "enabled": wif_repo_enroll, "repository": clean_gh_repo, "required_variables": req_vars,
        "optional_variables": opt_vars,
        "labels": [],
        "recommended_hygiene_checks": recommended_hygiene_checks,
        "ruleset_settings": [
            "dismiss_stale_reviews_on_push",
            "require_last_push_approval",
            "require_code_owner_review",
        ],
        "protected_paths": [".github/**", ".github/CODEOWNERS", ".factory/**", "evals/**"],
    }
    stage02_req = list(((catalog.get("stage02_required_variables") or {}).get(eff_runtime)) or [])
    lz_outputs = {
        key: _lz_str(landing_zone, key)
        for key in (
            "subnet_self_link", "hub_sa_email", "artifact_registry_url",
            "delta_watcher_sa_email", "delta_watcher_state_bucket",
            "sandbox_project_id", "sandbox_janitor_sa_email",
            "iap_proxy_sa_email", "hub_admin_sa_email",
        )
        if _lz_str(landing_zone, key)
    }
    adk_has_ge_manifest = bool(
        enable_sandbox
        and pack == "adk"
        and target_repo is not None
        and (target_repo / "ge_manifest.json").is_file()
    )
    return {
        "schema_version": "1",
        "identity": {
            "slug": slug, "pack": pack, "mode": mode, "deploy_target": deploy_target,
            "existing_hub": existing_hub, "diversity_profile": diversity, "topology": resolved_topology,
            "runtime": eff_runtime, "region": clean_region, "zone": clean_zone, "name_prefix": eff_prefix,
            "resolved_ci_gate": resolved_ci_gate,
            "wif_pool_preserved_only": bool(preserved_live_wif and flags["enable_github_wif"]),
            "recommended_hygiene_checks": recommended_hygiene_checks,
            "projects": {"hub": hub_p, "inference": inf_p, "sandbox": sbx_p},
            "using_default_runtime_and_janitor": using_default_rt_jan,
        },
        "stage01_toggles": flags, "apis_by_project": _resolve_apis(catalog["apis"], flags),
        "service_accounts": sas, "custom_roles": roles, "org_policies": filter_applicable_org_policies(triggers),
        "probe_overrides": probe,
        "landing_zone_outputs": lz_outputs,
        "scion_pin": _read_scion_pin(repo_root),
        "finops_and_licensing": {
            "model_garden_partner_opt_in": claude_enabled,
            "gemini_enterprise_license": adk_has_ge_manifest,
            "gemini_enterprise_optional": bool(enable_sandbox and pack == "adk" and not adk_has_ge_manifest),
            "native_token_budgets_guidance": True,
            "tpm_quota_guidance": True,
        },
        "github_ci": github_ci if wif_repo_enroll else None,
        "delta_watcher": {
            "enabled": dw_enabled,
            "coordinator_agent": dw_coordinator_agent,
            "max_concurrent_issues": dw_max_issues,
            "scope_label": dw_scope_label,
            "veto_labels": dw_veto_labels,
        },
        "iap_proxy": {
            "enabled": eff_iap_proxy,
        },
        "ignored_flags": ignored_flags, "warnings": warnings,
        "all_stage01_variables": sorted(catalog.get("stage01_variables") or []),
        "stage02_required_variables": sorted(stage02_req),
    }


__all__ = [
    "generate_prereqs_plan",
    "load_prereqs_catalog",
    "matches_prereq_when",
    "parse_github_slug",
    "render_stage01_delta_tfvars",
    "render_stage01_tfvars",
    "render_stage02_tfvars",
]
