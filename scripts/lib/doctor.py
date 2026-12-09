"""Preflight diagnostic engine for `fde-factory doctor` (pre-hub, post-hub, delta, and local modes).

Follows ADR-001 (upstream-first): delegates host, Hub, and broker diagnostics to native
`scion doctor --format json` when `scion` is installed, and adds GCP Landing Zone,
Org Policy, Post-Hub, Stage 02 IAP auto-detection, and Shared-Hub delta checks across
1, 2, or 3 target projects. Catalog-maintainer checks live in `fde-factory check` (M-04).
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
from typing import Any

import yaml

from scripts.lib.doctor_delta import compute_shared_hub_delta
from scripts.lib.doctor_gcp import HttpGetFn, HttpPostFn, RunFn, check_post_hub_readiness, check_pre_hub_readiness, lz_bool, lz_val, make_check
from scripts.lib.doctor_hub_budgets import check_hub_token_budgets_readiness
from scripts.lib.doctor_probes import is_remote_hub_local_docker_only_fail
from scripts.lib.iap_sa_auth import (
    IAPLoopbackProxy,
    SignFn,
    redact_auth_secrets,
    validate_https_hub_url,
    validate_service_account_email,
)
from scripts.lib.io_utils import assert_read_path_inside_repo, load_json, load_yaml
from scripts.lib.onboard_factory_v2 import resolve_factory_dir_rel
from scripts.lib.onboard_validator import discover_factory_configs, validate_factory_repo
from scripts.lib.prereqs_generator import generate_prereqs_plan

SCION_VER_RE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.]+)?")


def default_run(cmd: list[str]) -> tuple[int, str, str]:
    """Runs an external CLI command with a bounded 25-second timeout."""
    try:
        proc = subprocess.run(cmd, text=True, capture_output=True, timeout=25, check=False)
        return proc.returncode, proc.stdout, proc.stderr
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return 127, "", str(exc)


def _resolve_scion_bin(explicit: str) -> str:
    """Resolves scion CLI path from explicit arg, SCION_BIN env var, or PATH."""
    return explicit or os.environ.get("SCION_BIN", "").strip() or (shutil.which("scion") or "")


def _check_scion_cli(
    repo_root: pathlib.Path,
    scion_bin: str,
    hub_url: str,
    run_fn: RunFn,
    *,
    skip_native_doctor: bool = False,
    skip_reason: str = "",
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Checks Scion binary version against compat.yaml and composes native `scion doctor --format json`."""
    checks: list[dict[str, Any]] = []
    resolved = _resolve_scion_bin(scion_bin)
    if not resolved:
        checks.append(make_check("scion_binary", "warn", "scion CLI not found on PATH. Skipped live Scion checks."))
        return checks, None

    rc, out, err = run_fn([resolved, "version"])
    match = SCION_VER_RE.search(out + err)
    detected = match.group(0).rstrip(".") if match else ""
    compat = load_yaml(repo_root / "compat.yaml")
    tested = list((compat.get("scion") or {}).get("tested") or [])

    if rc != 0 or not detected:
        checks.append(make_check("scion_version", "fail", f"Could not determine scion version from '{resolved}'."))
    elif detected in tested:
        checks.append(make_check("scion_version", "pass", f"scion {detected} matches compat.yaml tested list {tested}."))
    else:
        checks.append(make_check("scion_version", "fail", f"scion {detected} is outside compat.yaml closed tested list {tested}."))

    # Cloud-mode runs without --hub must skip localhost probing so an unrelated local Hub cannot fail pre-hub (Q01-F1).
    if skip_native_doctor:
        reason = skip_reason or "Skipped localhost scion doctor because --hub was not provided."
        checks.append(make_check("scion_native_doctor", "skip", reason))
        return checks, None

    doc_cmd = [resolved, "doctor", "--format", "json"] + (["--hub", hub_url] if hub_url else [])
    d_rc, d_out, d_err = run_fn(doc_cmd)
    native_payload: dict[str, Any] | None = None
    if d_out.strip():
        try:
            parsed = json.loads(d_out)
            if isinstance(parsed, dict):
                native_payload = parsed
                nat_status = str(parsed.get("status") or ("fail" if d_rc != 0 else "unknown")).lower()
                if hub_url and nat_status == "fail" and is_remote_hub_local_docker_only_fail(parsed):
                    checks.append(make_check("scion_native_doctor", "warn", "Remote Hub is healthy. Local workstation Docker is unavailable because remote broker runs containers."))
                else:
                    mapped = "pass" if nat_status == "pass" and d_rc == 0 else ("warn" if nat_status == "warn" and d_rc == 0 else "fail")
                    checks.append(make_check("scion_native_doctor", mapped, f"Native scion doctor reported status='{nat_status}' (rc={d_rc})."))
        except json.JSONDecodeError:
            checks.append(make_check("scion_native_doctor", "fail" if d_rc != 0 else "warn", f"Native scion doctor returned non-JSON output (rc={d_rc})."))
    else:
        checks.append(make_check("scion_native_doctor", "fail" if d_rc != 0 else "warn", f"Native scion doctor did not return JSON (rc={d_rc}): {(d_err or d_out).strip()[:160]}"))
    return checks, native_payload


def _load_profile_safely(
    profile_path: pathlib.Path | None,
    target_repo: pathlib.Path | None,
    config_name: str,
) -> tuple[dict[str, Any] | None, pathlib.Path | None, list[dict[str, Any]]]:
    """Loads an explicit `--profile` or disambiguated `.factory` config without silent fallback."""
    if profile_path is not None:
        if not profile_path.is_file():
            return None, None, [make_check("profile_input", "fail", f"Profile file not found: {profile_path}")]
        try:
            return load_yaml(profile_path), profile_path, []
        except (OSError, ValueError, yaml.YAMLError) as exc:
            return None, None, [make_check("profile_input", "fail", f"Invalid profile YAML in {profile_path}: {exc}")]

    if target_repo is not None and target_repo.is_dir():
        cfgs = discover_factory_configs(target_repo)
        if not cfgs:
            return None, None, []
        if config_name:
            chosen = next((p for p in cfgs if p.parent.name == config_name or str(p.relative_to(target_repo)) == config_name), None)
            if chosen is None:
                return None, None, [make_check("target_repo_config", "fail", f"Config '{config_name}' not found among {[p.parent.name for p in cfgs]}.")]
        elif len(cfgs) > 1:
            names = [p.parent.name for p in cfgs]
            return None, None, [make_check("target_repo_ambiguous_config", "fail", f"Multiple factory configs found ({names}). Pass --profile or --config <name>.")]
        else:
            chosen = cfgs[0]
        try:
            return load_yaml(chosen), chosen, []
        except (OSError, ValueError, yaml.YAMLError) as exc:
            return None, None, [make_check("profile_input", "fail", f"Invalid factory YAML in {chosen}: {exc}")]
    return None, None, []


def _load_json_input(path: pathlib.Path | None, check_name: str, label: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Loads an optional Terraform outputs JSON file or returns a fail-closed diagnostic check."""
    if path is None:
        return None, []
    if not path.is_file():
        return None, [make_check(check_name, "fail", f"{label} JSON file not found: {path}")]
    try:
        return load_json(path), []
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return None, [make_check(check_name, "fail", f"Invalid {label} JSON in {path}: {exc}")]


def _resolve_mode(requested: str, *, existing_hub: bool, profile: dict[str, Any] | None, landing_zone: dict[str, Any] | None, has_projects: bool) -> str:
    """Resolves `auto` into `delta`, `post-hub`, `pre-hub`, or `local`."""
    if requested != "auto":
        return requested
    prof_existing = bool(profile.get("existing_hub")) if isinstance(profile, dict) else False
    if (existing_hub or prof_existing) and landing_zone is not None:
        return "delta"
    if landing_zone is not None:
        return "post-hub"
    if has_projects:
        return "pre-hub"
    return "local"


def run_doctor(
    repo_root: pathlib.Path, *, mode: str = "auto", target_repo: pathlib.Path | None = None, config_name: str = "",
    hub_url: str = "", auth_mode: str = "token", hub_admin_sa: str = "",
    gcp_project: str = "", hub_project: str = "", inference_project: str = "", sandbox_project: str = "",
    profile_path: pathlib.Path | None = None, landing_zone_path: pathlib.Path | None = None,
    stage02_outputs_path: pathlib.Path | None = None, existing_hub: bool = False,
    runtime: str | None = None, enable_github_wif: bool | None = None, enable_iap_proxy: bool | None = None,
    github_repo: str = "", gcloud_config: str = "", scion_bin: str = "",
    run_fn: RunFn = default_run, http_post_fn: HttpPostFn | None = None, http_get_fn: HttpGetFn | None = None,
    sign_fn: SignFn | None = None,
) -> dict[str, Any]:
    """Executes customer factory diagnostics in `pre-hub`, `post-hub`, `delta`, or `local` mode."""
    checks: list[dict[str, Any]] = []
    profile, eff_prof_path, prof_errs = _load_profile_safely(profile_path, target_repo, config_name)
    checks.extend(prof_errs)

    landing_zone, lz_errs = _load_json_input(landing_zone_path, "landing_zone_input", "Landing Zone")
    checks.extend(lz_errs)
    stage02_outputs, s02_errs = _load_json_input(stage02_outputs_path, "stage02_outputs_input", "Stage 02 outputs")
    checks.extend(s02_errs)

    eff_hub = hub_project or gcp_project
    eff_inf = inference_project or (gcp_project if (gcp_project and not hub_project) else "")
    eff_sbx = sandbox_project or (gcp_project if (gcp_project and not hub_project) else "")
    has_projects = bool(eff_hub or eff_inf or eff_sbx)
    resolved_mode = _resolve_mode(mode, existing_hub=existing_hub, profile=profile, landing_zone=landing_zone, has_projects=has_projects)

    # In delta mode with an explicit draft --profile, skip target_repo_factory_config before emit (P1-3, L7).
    if target_repo is not None:
        if resolved_mode == "delta" and profile_path is not None and isinstance(profile, dict):
            expected_rel = f"{resolve_factory_dir_rel(profile)}/factory.yaml"
            try:
                expected_cfg = assert_read_path_inside_repo(target_repo.resolve(), target_repo.resolve() / expected_rel)
            except ValueError as exc:
                checks.append(make_check("target_repo_factory_config", "fail", f"Unsafe target factory config path '{expected_rel}': {exc}"))
                expected_cfg = None
            if expected_cfg is not None:
                if not expected_cfg.is_file():
                    checks.append(make_check("target_repo_factory_config", "skip", f"Pre-emit delta check: {expected_rel} does not exist yet in {target_repo}."))
                else:
                    rep = validate_factory_repo(target_repo, config_path=expected_cfg, schemas_dir=repo_root / "schemas")
                    checks.append(make_check("target_repo_factory_config", "pass" if rep["ok"] else "fail", f"Validated {target_repo} factory config." if rep["ok"] else "; ".join(rep.get("errors", [])[:3])))
        else:
            rep = validate_factory_repo(target_repo, schemas_dir=repo_root / "schemas")
            checks.append(make_check("target_repo_factory_config", "pass" if rep["ok"] else "fail", f"Validated {target_repo} factory config." if rep["ok"] else "; ".join(rep.get("errors", [])[:3])))

    s02_iap_uri = lz_val(stage02_outputs, "iap_proxy_service_uri") if stage02_outputs is not None else ""
    s02_hub_admin = lz_val(stage02_outputs, "hub_admin_sa_email") if stage02_outputs is not None else ""
    eff_hub_url = hub_url or (s02_iap_uri if auth_mode == "iap-sa" else "")
    eff_hub_admin_sa = hub_admin_sa or s02_hub_admin or (lz_val(landing_zone, "hub_admin_sa_email") if landing_zone is not None else "")

    cli_hub_url = eff_hub_url
    iap_auth_failed = False
    iap_proxy: IAPLoopbackProxy | None = None

    if auth_mode not in ("token", "iap-sa"):
        checks.append(make_check("post_hub_auth_mode", "fail", f"Invalid --auth-mode '{auth_mode}'. Expected 'token' or 'iap-sa'."))
        iap_auth_failed = True
    elif auth_mode == "iap-sa" and eff_hub_url:
        try:
            clean_hub = validate_https_hub_url(eff_hub_url)
            clean_sa = validate_service_account_email(eff_hub_admin_sa)
            # Route real scion CLI and Hub REST calls through one in-memory loopback forwarder (P-2).
            if run_fn is default_run and sign_fn is None and http_get_fn is None:
                iap_proxy = IAPLoopbackProxy(clean_hub, clean_sa, gcloud_config=gcloud_config)
                cli_hub_url = iap_proxy.start()
                checks.append(make_check("post_hub_iap_sa_auth", "pass", f"Bound loopback IAP forwarder for {clean_sa} targeting {clean_hub}."))
        except (ValueError, RuntimeError) as exc:
            checks.append(make_check("post_hub_iap_sa_auth", "fail", redact_auth_secrets(str(exc))))
            iap_auth_failed = True

    try:
        skip_native = (resolved_mode in ("pre-hub", "post-hub", "delta") and not eff_hub_url) or iap_auth_failed
        skip_reason = "Skipped native scion doctor because --auth-mode iap-sa preflight failed." if iap_auth_failed else ""
        scion_checks, native_doctor = _check_scion_cli(repo_root, scion_bin, cli_hub_url, run_fn, skip_native_doctor=skip_native, skip_reason=skip_reason)
        checks.extend(scion_checks)

        tfvars_adjustments: list[str] = []
        shared_hub_delta: dict[str, Any] | None = None

        if resolved_mode == "pre-hub":
            if not has_projects:
                checks.append(make_check("mode_input", "fail", "pre-hub mode requires --hub-project, --inference-project, or --sandbox-project."))
            else:
                try:
                    plan = generate_prereqs_plan(repo_root, profile, runtime=runtime, hub_project_id=eff_hub, inference_project_id=eff_inf, sandbox_project_id=eff_sbx, github_repo=github_repo, enable_github_wif=enable_github_wif, enable_iap_proxy=enable_iap_proxy, strict_project_ids=False) if profile else None
                    post_kw = {"http_post_fn": http_post_fn} if http_post_fn is not None else {}
                    gcp_checks, tfvars_adjustments = check_pre_hub_readiness(eff_hub, eff_inf, eff_sbx, plan=plan, gcloud_config=gcloud_config, run_fn=run_fn, **post_kw)
                    checks.extend(gcp_checks)
                except ValueError as exc:
                    checks.append(make_check("pre_hub_input", "fail", str(exc)))
        elif resolved_mode == "post-hub":
            if landing_zone is None:
                checks.append(make_check("mode_input", "fail", "post-hub mode requires a readable --landing-zone JSON file."))
            elif profile is None:
                checks.append(make_check("post_hub_profile", "fail", "post-hub mode requires --profile or a single factory config under --repo."))
            else:
                try:
                    eff_rt = runtime or "lite-vm"
                    # D-1 / D-2 / H3: derive IAP enablement from Stage 02 iap_proxy_service_uri (never Stage 01 iap_proxy_sa_email).
                    eff_jan = True if lz_bool(landing_zone, "scheduled_janitor_enabled") else None
                    eff_iap = enable_iap_proxy if enable_iap_proxy is not None else bool(s02_iap_uri)
                    plan = generate_prereqs_plan(repo_root, profile, runtime=eff_rt, hub_project_id=lz_val(landing_zone, "hub_project_id"), inference_project_id=lz_val(landing_zone, "inference_project_id"), sandbox_project_id=lz_val(landing_zone, "sandbox_project_id"), enable_scheduled_janitor=eff_jan, enable_github_wif=enable_github_wif, enable_iap_proxy=eff_iap, github_repo=github_repo, strict_project_ids=False)
                    http_kw: dict[str, Any] = {}
                    if http_get_fn is not None:
                        http_kw["http_get_fn"] = http_get_fn
                    if http_post_fn is not None:
                        http_kw["http_post_fn"] = http_post_fn
                    checks.extend(check_post_hub_readiness(landing_zone, plan, gcloud_config=gcloud_config, run_fn=run_fn, **http_kw))
                    if eff_hub_url and not iap_auth_failed:
                        resolved_scion = _resolve_scion_bin(scion_bin)
                        checks.extend(
                            check_hub_token_budgets_readiness(
                                resolved_scion,
                                eff_hub_url,
                                profile=profile,
                                run_fn=run_fn,
                                http_get_fn=http_get_fn,
                                auth_mode=auth_mode,
                                hub_admin_sa=eff_hub_admin_sa,
                                gcloud_config=gcloud_config,
                                sign_fn=sign_fn,
                                cli_hub_url=cli_hub_url,
                            )
                        )
                except ValueError as exc:
                    checks.append(make_check("post_hub_input", "fail", str(exc)))
        elif resolved_mode == "delta":
            if landing_zone is None:
                checks.append(make_check("mode_input", "fail", "delta mode requires a readable --landing-zone JSON file."))
            else:
                try:
                    shared_hub_delta = compute_shared_hub_delta(repo_root, landing_zone, profile or {"pack": "generic", "existing_hub": True}, target_repo=target_repo, profile_path=eff_prof_path, github_repo=github_repo, enable_github_wif=enable_github_wif)
                    checks.extend(shared_hub_delta["checks"])
                except ValueError as exc:
                    checks.append(make_check("delta_input", "fail", str(exc)))
    finally:
        if iap_proxy is not None:
            iap_proxy.stop()

    statuses = {c["status"] for c in checks}
    overall = "fail" if "fail" in statuses else ("warn" if "warn" in statuses else "pass")
    result: dict[str, Any] = {"ok": overall != "fail", "status": overall, "mode": resolved_mode, "checks": checks, "scion_doctor": native_doctor}
    if tfvars_adjustments:
        result["tfvars_adjustments"] = tfvars_adjustments
    if shared_hub_delta is not None:
        result["shared_hub_delta"] = shared_hub_delta
    return result
