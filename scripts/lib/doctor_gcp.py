"""Read-only Google Cloud pre-hub and post-hub orchestrators for `fde-factory doctor`.

Inspects cold-start APIs, enterprise Organization Policies across hub, inference, and
sandbox projects, role-aware Stage 01 IAM permissions, and provisioned Landing Zone outputs.
"""
from __future__ import annotations

from typing import Any

from scripts.lib.doctor_probes import (
    HttpGetFn,
    HttpPostFn,
    RunFn,
    check_active_gcloud_auth,
    check_iam_inventory,
    default_http_get,
    default_http_post,
    gcloud_base,
    lz_bool,
    lz_obj,
    lz_val,
    make_check,
    probe_project_apis_and_iam,
)
from scripts.lib.gcp_org_policies import (
    ENTERPRISE_ORG_POLICIES,
    evaluate_effective_org_policy,
    filter_applicable_org_policies,
)
from scripts.lib.model_family import claude_enablement_guidance, resolve_claude_review_model
from scripts.lib.prereqs_tfvars import validate_project_id

_ZERO_TOKEN_CLAUDE_PAYLOAD: dict[str, Any] = {
    "anthropic_version": "vertex-2023-10-16",
    "max_tokens": 0,
    "messages": [],
}


def _vertex_anthropic_url(project_id: str, region: str, model_id: str) -> str:
    """Returns the Vertex AI `rawPredict` URL for `global` or a regional endpoint."""
    loc = (region or "global").strip() or "global"
    host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
    return f"https://{host}/v1/projects/{project_id}/locations/{loc}/publishers/anthropic/models/{model_id}:rawPredict"


def _is_anthropic_validator_reply(body: dict[str, Any]) -> bool:
    """Returns True when the response came from Anthropic's serving validator (model enabled)."""
    if str(body.get("error_type") or "") == "invalid_request_error":
        return True
    if str(body.get("request_id") or "").startswith("req_vrtx_"):
        return True
    if body.get("type") != "error":
        return False
    inner = body.get("error")
    return isinstance(inner, dict) and str(inner.get("type") or "") == "invalid_request_error"


def _extract_error_message(body: dict[str, Any]) -> str:
    """Extracts a compact error summary from GCP or Anthropic JSON error envelopes."""
    err = body.get("error")
    if isinstance(err, dict):
        msg = str(err.get("message") or err.get("status") or "")
        return msg[:220]
    if isinstance(err, str):
        return err[:220]
    return str(body.get("status") or "")[:220]


def probe_vertex_claude_readiness(
    inference_project: str,
    token: str,
    *,
    claude_region: str = "global",
    required: bool = False,
    check_name: str = "claude_model_garden",
    model_id: str = "",
    http_post_fn: HttpPostFn = default_http_post,
) -> dict[str, Any]:
    """Probes Claude availability on Vertex AI Model Garden at zero token cost ($0, ADR-025)."""
    proj = inference_project.strip()
    region = (claude_region or "global").strip() or "global"
    target_model = model_id.strip() or resolve_claude_review_model()
    guide = claude_enablement_guidance(proj, region=region)
    fail_status = "fail" if required else "warn"

    if not token:
        return make_check(
            check_name,
            "warn",
            f"Skipped live Vertex AI Claude probe on {proj} (no access token). Enable Claude at {guide['console_url']} for cross-vendor review, or use 1P Gemini cross-model.",
        )

    url = _vertex_anthropic_url(proj, region, target_model)
    headers = {"Authorization": f"Bearer {token}", "x-goog-user-project": proj}
    code, body = http_post_fn(url, headers, _ZERO_TOKEN_CLAUDE_PAYLOAD)

    if code == 200 or (code == 400 and _is_anthropic_validator_reply(body)):
        return make_check(
            check_name,
            "pass",
            f"Anthropic Claude ({target_model}) is enabled and reachable on {proj} ({region}) at zero token cost (cross-vendor ready).",
        )

    reason = _extract_error_message(body)
    if code == 404:
        return make_check(
            check_name,
            fail_status,
            f"Anthropic Claude ({target_model}) is not enabled on {proj} ({region}) (HTTP 404: {reason}). "
            f"Enable it in Vertex AI Model Garden ({guide['console_url']}), verify Org Policies, and re-run doctor; "
            f"{guide['gemini_only_fallback']}",
        )

    if code in (400, 403):
        return make_check(
            check_name,
            fail_status,
            f"Anthropic Claude ({target_model}) was blocked on {proj} ({region}) (HTTP {code}: {reason}). "
            f"Check caller IAM (`aiplatform.endpoints.predict`) and Org Policies `constraints/vertexai.allowedModels` + "
            f"`constraints/vertexai.allowedPartnerModelFeatures`, then enable Claude at {guide['console_url']}. "
            f"{guide['gemini_only_fallback']}",
        )

    return make_check(
        check_name,
        "warn",
        f"Could not verify Anthropic Claude ({target_model}) on {proj} ({region}) (HTTP {code}: {reason}). "
        f"Enable Claude at {guide['console_url']} for cross-vendor review, or use 1P Gemini cross-model.",
    )


def _dedupe_projects(hub: str, inf: str, sbx: str) -> dict[str, list[str]]:
    """Groups role labels (`hub`, `inference`, `sandbox`) under each unique project ID."""
    grouped: dict[str, list[str]] = {}
    for role, pid in (("hub", hub), ("inference", inf), ("sandbox", sbx)):
        clean = pid.strip()
        if clean:
            grouped.setdefault(clean, []).append(role)
    return grouped


def check_pre_hub_readiness(
    hub_project: str,
    inference_project: str,
    sandbox_project: str,
    *,
    plan: dict[str, Any] | None = None,
    create_custom_vpc: bool | None = None,
    enable_delta_watcher: bool | None = None,
    existing_inference_predict_role_id: str = "",
    runtime: str | None = None,
    gcloud_config: str = "",
    run_fn: RunFn,
    http_post_fn: HttpPostFn = default_http_post,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Runs Mode A read-only Org Policy, cold-start API, and caller IAM checks across projects."""
    grouped = _dedupe_projects(hub_project, inference_project, sandbox_project)
    for pid in grouped:
        try:
            validate_project_id(pid, "target", strict=False)
        except ValueError as exc:
            return [make_check("gcp_project_input", "fail", str(exc))], []

    base, err_chk = gcloud_base(gcloud_config)
    if err_chk is not None or base is None:
        return ([err_chk] if err_chk else []), []
    ok_auth, auth_chk = check_active_gcloud_auth(base, run_fn)
    checks: list[dict[str, Any]] = [auth_chk]
    if not ok_auth:
        return checks, []

    t_rc, t_out, _ = run_fn([*base, "auth", "print-access-token"])
    token = t_out.strip().splitlines()[0] if t_rc == 0 and t_out.strip() else ""
    multi_project = len(grouped) > 1
    role_to_project = {role: pid for pid, roles in grouped.items() for role in roles}
    wif_enabled = bool((plan.get("stage01_toggles") or {}).get("enable_github_wif")) if plan else False
    if create_custom_vpc is None:
        eff_custom_vpc = bool((plan.get("stage01_toggles") or {}).get("create_custom_vpc", True)) if plan else True
    else:
        eff_custom_vpc = bool(create_custom_vpc)
    if enable_delta_watcher is None:
        eff_dw = bool((plan.get("stage01_toggles") or {}).get("enable_delta_watcher", False)) if plan else False
    else:
        eff_dw = bool(enable_delta_watcher)
    eff_existing_inf_role = bool(
        str(existing_inference_predict_role_id or "").strip()
        or str((plan.get("stage01_toggles") or {}).get("existing_inference_predict_role_id") or "").strip()
        if plan
        else str(existing_inference_predict_role_id or "").strip()
    )
    eff_rt = str(runtime or (plan.get("identity") or {}).get("runtime") or "lite-vm").strip().lower() if plan else str(runtime or "lite-vm").strip().lower()
    adjustments: list[str] = []

    for pid, roles in grouped.items():
        checks.extend(
            probe_project_apis_and_iam(
                base,
                pid,
                roles,
                f":{pid}" if multi_project else "",
                run_fn,
                token,
                http_post_fn,
                wif_enabled,
                create_custom_vpc=eff_custom_vpc,
                enable_delta_watcher=eff_dw,
                existing_inference_predict_role=eff_existing_inf_role,
            )
        )

    if not eff_custom_vpc and "hub" in role_to_project:
        checks.append(
            make_check(
                "pre_hub_existing_subnet_shared_vpc_checklist",
                "warn",
                f"Existing/Shared VPC mode enabled for {role_to_project['hub']}. Confirm Shared VPC service-project attachment, roles/compute.networkUser (compute.subnetworks.use) on the host subnet for the Stage 02 executor and Hub service agents, and Host Project ingress firewalls.",
            )
        )

    if plan:
        policies = plan.get("org_policies") or []
    else:
        rt_trigger = eff_rt.replace("-", "_")
        triggers = {rt_trigger} | ({"cross_project"} if len(grouped) > 1 else set()) | ({"cross_vendor"} if "inference" in role_to_project else set())
        policies = filter_applicable_org_policies(triggers)
        checks.append(make_check("org_policy_profile_dependent", "skip", "Pass --profile to also inspect github_wif and pack-specific Org Policies."))

    seen_pairs: set[tuple[str, str]] = set()
    for pol in policies:
        constraint = str(pol["constraint"])
        hint = str(pol.get("tfvars_hint") or pol.get("zero_relaxation_alt") or "")
        compat_design = bool(pol.get("compatible_by_design", False))
        target_pids = [role_to_project[r] for r in (pol.get("projects") or []) if r in role_to_project] or list(grouped.keys())
        for pid in dict.fromkeys(target_pids):
            if (pid, constraint) in seen_pairs:
                continue
            seen_pairs.add((pid, constraint))
            chk_name = f"org_policy:{pid}:{constraint}" if multi_project else f"org_policy:{constraint}"
            # Managed constraints (for example iam.managed.*) exist only in Org Policy v2 (`gcloud org-policies`).
            if ".managed." in constraint:
                op_cmd = [*base, "org-policies", "describe", constraint, f"--project={pid}", "--effective", "--format=json"]
            else:
                op_cmd = [*base, "resource-manager", "org-policies", "describe", constraint, f"--project={pid}", "--effective", "--format=json"]
            o_rc, o_out, _ = run_fn(op_cmd)
            if o_rc != 0:
                checks.append(make_check(chk_name, "warn", f"Could not inspect effective policy {constraint} on {pid} (lacks orgpolicy viewer or API disabled)."))
            else:
                enforced, note = evaluate_effective_org_policy(constraint, o_out, runtime=eff_rt)
                if enforced and compat_design:
                    checks.append(make_check(chk_name, "pass", f"Enforced on {pid} and compatible by design. {hint}"))
                elif enforced:
                    checks.append(make_check(chk_name, "warn", f"Enforced on {pid}. {hint}"))
                    if hint and hint not in adjustments:
                        adjustments.append(hint)
                else:
                    checks.append(make_check(chk_name, "pass", f"{note} ({pid})" if note else f"Not restricting {pid}."))
    inf_pid = role_to_project.get("inference", "")
    if inf_pid:
        claude_required = bool((plan.get("finops_and_licensing") or {}).get("model_garden_partner_opt_in")) if plan else False
        checks.append(probe_vertex_claude_readiness(inf_pid, token, required=claude_required, check_name="pre_hub_claude_model_garden", http_post_fn=http_post_fn))
    return checks, adjustments


def check_post_hub_readiness(
    landing_zone: dict[str, Any],
    plan: dict[str, Any],
    *,
    gcloud_config: str = "",
    run_fn: RunFn,
    http_get_fn: HttpGetFn = default_http_get,
    http_post_fn: HttpPostFn = default_http_post,
    explicit_github_wif: bool = True,
) -> list[dict[str, Any]]:
    """Runs Mode B read-only API, Service Account, Custom Role, and WIF checks against Stage 01 outputs."""
    base, err_chk = gcloud_base(gcloud_config)
    if err_chk is not None or base is None:
        return [err_chk] if err_chk else []
    ok_auth, auth_chk = check_active_gcloud_auth(base, run_fn)
    checks: list[dict[str, Any]] = [auth_chk]
    if not ok_auth:
        return checks

    projects = {"hub": lz_val(landing_zone, "hub_project_id"), "inference": lz_val(landing_zone, "inference_project_id"), "sandbox": lz_val(landing_zone, "sandbox_project_id")}
    api_cache: dict[str, tuple[int, set[str]]] = {}
    for role, apis in (plan.get("apis_by_project") or {}).items():
        pid = projects.get(role, "")
        if not pid or not apis:
            continue
        if pid not in api_cache:
            rc, out, _ = run_fn([*base, "services", "list", "--enabled", f"--project={pid}", "--format=value(config.name)"])
            api_cache[pid] = (rc, {line.strip() for line in out.splitlines() if line.strip()})
        rc, enabled = api_cache[pid]
        if rc != 0:
            checks.append(make_check(f"post_hub_apis:{role}", "warn", f"Could not verify APIs on {pid} (missing serviceusage.services.list)."))
        else:
            missing = [api for api in apis if api not in enabled]
            checks.append(make_check(f"post_hub_apis:{role}", "fail" if missing else "pass", f"Missing {role} APIs on {pid}: {missing}" if missing else f"All {len(apis)} {role} APIs enabled on {pid}."))

    prefix = lz_val(landing_zone, "name_prefix") or plan["identity"]["name_prefix"]
    checks.extend(check_iam_inventory(base, projects, plan.get("service_accounts") or [], ["iam", "service-accounts", "list", "--format=value(email)"], "post_hub_sas", "SAs", lambda sa, pid: f"{sa['account_id'].replace('${var.name_prefix}', prefix)}@{pid}.iam.gserviceaccount.com", run_fn, lambda s: s))
    expected_roles = list(plan.get("custom_roles") or [])
    reused_role = lz_val(landing_zone, "inference_predict_role_id")
    if reused_role:
        # Match check_iam_inventory's project_var schema and replace the default role when a shared role is reused (Q05-F1).
        reused_short = reused_role.rsplit("/", 1)[-1]
        expected_roles = [
            r for r in expected_roles
            if not (r.get("project_var") == "inference_project_id" and r.get("role_id") in ("vertexInferencePredict", reused_short))
        ]
        expected_roles.append({"project_var": "inference_project_id", "role_id": reused_short})
    checks.extend(check_iam_inventory(base, projects, expected_roles, ["iam", "roles", "list", "--format=value(name)"], "post_hub_roles", "Custom Roles", lambda r, _pid: r["role_id"], run_fn, lambda s: s.rsplit("/", 1)[-1]))

    if plan.get("github_ci"):
        wif = lz_val(landing_zone, "github_wif_provider_name")
        if wif:
            checks.append(make_check("post_hub_wif", "pass", f"WIF provider present: {wif}"))
        elif explicit_github_wif:
            checks.append(make_check("post_hub_wif", "fail", "enable_github_wif expected github_wif_provider_name in landing-zone outputs."))
        else:
            # Advisory only when Stage 01 opted out of WIF and caller did not pass --enable-github-wif (Q08-F3).
            checks.append(make_check("post_hub_wif", "warn", "GitHub Actions workflow detected, but github_wif_provider_name is absent in landing-zone outputs (Stage 01 enable_github_wif=false). Pass --enable-github-wif to require WIF."))
    if (plan.get("iap_proxy") or {}).get("enabled"):
        iap_sa = lz_val(landing_zone, "iap_proxy_sa_email")
        checks.append(make_check("post_hub_iap_proxy_sa", "pass" if iap_sa else "fail", f"IAP proxy SA present: {iap_sa}" if iap_sa else "enable_iap_proxy expected iap_proxy_sa_email in landing-zone outputs."))
        hub_admin_sa = lz_val(landing_zone, "hub_admin_sa_email")
        checks.append(make_check("post_hub_iap_hub_admin_sa", "pass" if hub_admin_sa else "warn", f"Headless IAP Hub admin SA present: {hub_admin_sa}" if hub_admin_sa else "hub_admin_sa_email missing in landing-zone outputs. Re-apply Stage 01 to enable headless --auth-mode iap-sa (Issue #53)."))
    if (plan.get("finops_and_licensing") or {}).get("model_garden_partner_opt_in") and projects["inference"]:
        t_rc, t_out, _ = run_fn([*base, "auth", "print-access-token"])
        token = t_out.strip().splitlines()[0] if t_rc == 0 and t_out.strip() else ""
        checks.append(probe_vertex_claude_readiness(projects["inference"], token, required=True, check_name="post_hub_model_garden", http_post_fn=http_post_fn))
    if (plan.get("finops_and_licensing") or {}).get("gemini_enterprise_license"):
        checks.append(make_check("post_hub_ge_license", "warn", f"Run ge_export.py preflight against {projects['sandbox']} to verify an active Gemini Enterprise licenseConfig."))
    return checks


__all__ = [
    "ENTERPRISE_ORG_POLICIES",
    "HttpGetFn",
    "HttpPostFn",
    "RunFn",
    "check_post_hub_readiness",
    "check_pre_hub_readiness",
    "lz_bool",
    "lz_obj",
    "lz_val",
    "make_check",
    "probe_vertex_claude_readiness",
]
