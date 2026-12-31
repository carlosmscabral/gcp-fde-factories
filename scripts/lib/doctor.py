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
import sys
import urllib.error
import urllib.request
from typing import Any

import yaml

from scripts.lib.ci_gate import resolve_effective_ci_gate
from scripts.lib.doctor_gcp import HttpGetFn, HttpPostFn, RunFn, check_post_hub_readiness, check_pre_hub_readiness, lz_bool, lz_val, make_check
from scripts.lib.doctor_github import GithubGetFn, check_github_control_plane
from scripts.lib.doctor_probes import is_remote_hub_local_docker_only_fail, platform_health_warnings
from scripts.lib.iap_sa_auth import (
    INHERITED_SCION_AUTH_ENV_VARS,
    SignFn,
    build_transport_token_cmd,
    format_hub_admin_promote_hint,
    mint_iap_sa_jwt,
    validate_https_hub_url,
    validate_service_account_email,
)
from scripts.lib.io_utils import NoRedirectHandler, assert_read_path_inside_repo, load_json, load_yaml, redact_secrets
from scripts.lib.onboard_factory_v2 import compute_harness_config_prefix, resolve_factory_dir_rel
from scripts.lib.onboard_tier_a import read_git_origin_url
from scripts.lib.onboard_validator import AGENT_QUOTA_MAX_VALUE, discover_factory_configs, validate_factory_repo
from scripts.lib.prereqs_generator import generate_prereqs_plan, parse_github_slug

SCION_VER_RE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.]+)?")
REQUIRED_EXPERIMENTS = ("tokenomics.usage_ledger", "tokenomics.token_budgets")
REQUIRED_SEEDED_LIMITS = ("llm_tokens_per_project_day", "llm_tokens_per_project_month")
AGENT_QUOTA_LIMIT_NAMES = ("max_agents_per_project", "max_never_suspend_agents_per_project")
_HUB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _default_hub_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
    """Sends a bounded no-redirect GET request with explicit auth headers and returns (status, body_dict)."""
    opener = urllib.request.build_opener(NoRedirectHandler)
    req = urllib.request.Request(url, headers=headers)
    try:
        with opener.open(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            body = json.loads(raw) if raw.strip() else {}
            return resp.status, body if isinstance(body, dict) else {"items": body}
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            body = {}
        return exc.code, body if isinstance(body, dict) else {}
    except Exception as exc:
        return 0, {"error": redact_secrets(str(exc))}


def _has_active_caps(profile: dict[str, Any] | None) -> bool:
    """Returns True when the factory profile declares positive project token budget caps."""
    if not isinstance(profile, dict):
        return False
    tb = (profile.get("limits") or {}).get("token_budgets")
    if not isinstance(tb, dict):
        return False
    return int(tb.get("project_daily_tokens") or 0) > 0 or int(tb.get("project_monthly_tokens") or 0) > 0


# Strict ASCII SemVer 2.0.0 with optional leading 'v' (rejects leading zeroes on numeric core and prerelease identifiers).
_HUB_SEMVER_MAX_LEN = 128
_HUB_SEMVER_RE = re.compile(
    r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(-(0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?",
    re.ASCII,
)


def _wk008_hub_version_state(native_doctor: dict[str, Any] | None) -> str | None:
    """Classifies the remote Hub version for the retired WK-008 Antigravity warning.

    Returns 'pre_0_5' below v0.5.0, 'v0_5_prerelease' for pre-GA v0.5.0 builds, or None
    for v0.5.0 GA and newer, missing values, overlong strings, or malformed version strings.
    """
    if not isinstance(native_doctor, dict):
        return None
    hub_obj = native_doctor.get("hub")
    raw_version = hub_obj.get("version") if isinstance(hub_obj, dict) else None
    if not isinstance(raw_version, str) or len(raw_version) > _HUB_SEMVER_MAX_LEN:
        return None
    match = _HUB_SEMVER_RE.fullmatch(raw_version)
    if not match:
        return None
    base = tuple(int(part) for part in match.groups()[:3])
    if base < (0, 5, 0):
        return "pre_0_5"
    if base == (0, 5, 0) and match.group(4):
        return "v0_5_prerelease"
    return None


def _uses_antigravity_with_deny(profile: dict[str, Any] | None) -> bool:
    """Returns True when a profile pairs antigravity-vertex with unmeasured_harness_policy=deny."""
    if not isinstance(profile, dict):
        return False
    tb = (profile.get("limits") or {}).get("token_budgets")
    if not isinstance(tb, dict) or str(tb.get("unmeasured_harness_policy") or "allow").strip().lower() != "deny":
        return False
    harnesses = profile.get("harnesses") or {}
    if str(harnesses.get("default") or "antigravity-vertex") == "antigravity-vertex":
        return True
    routing = profile.get("model_routing") or {}
    return any(isinstance(v, dict) and v.get("harness") == "antigravity-vertex" for v in routing.values())


def _build_iap_scion_env(
    hub_url: str,
    hub_admin_sa: str,
    gcloud_config: str = "",
    *,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Builds a clean subprocess env for `scion` using SCION_TRANSPORT_TOKEN_CMD with inherited auth keys stripped."""
    src = os.environ if base_env is None else base_env
    env = {k: v for k, v in src.items() if k not in INHERITED_SCION_AUTH_ENV_VARS}
    script_path = str(pathlib.Path(__file__).resolve().with_name("iap_sa_auth.py"))
    env["SCION_TRANSPORT_MODE"] = "iap"
    env["SCION_TRANSPORT_TOKEN_CMD"] = build_transport_token_cmd(
        sys.executable, script_path, hub_url, hub_admin_sa, gcloud_config=gcloud_config
    )
    return env


def _make_iap_scion_run_fn(run_fn: RunFn, hub_url: str, hub_admin_sa: str, gcloud_config: str) -> RunFn:
    """Wraps default_run with an explicit stripped IAP env while keeping custom run_fn signatures intact.

    Custom or wrapped run_fn callers (such as functools.partial) own their subprocess environment and must
    strip INHERITED_SCION_AUTH_ENV_VARS and set SCION_TRANSPORT_MODE=iap plus SCION_TRANSPORT_TOKEN_CMD.
    """
    iap_env = _build_iap_scion_env(hub_url, hub_admin_sa, gcloud_config=gcloud_config)
    if run_fn is not default_run:
        return run_fn

    def _run_with_iap_env(cmd: list[str]) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(cmd, env=iap_env, text=True, capture_output=True, timeout=25, check=False)
            return proc.returncode, proc.stdout, proc.stderr
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
            return 127, "", redact_secrets(str(exc))

    return _run_with_iap_env
def _iap_cli_auth_source_check(native_doctor: dict[str, Any] | None, clean_hub: str) -> dict[str, Any] | None:
    """Fails closed when scion doctor reports a CLI auth source other than 'transport' in iap-sa mode."""
    if not isinstance(native_doctor, dict):
        return None
    hub_obj = native_doctor.get("hub") if isinstance(native_doctor.get("hub"), dict) else {}
    auth_obj = hub_obj.get("auth") if isinstance(hub_obj.get("auth"), dict) else {}
    src = auth_obj.get("source")
    if not isinstance(src, str) or not src.strip():
        return None
    clean_src = src.strip()
    if clean_src == "transport":
        return make_check("post_hub_iap_cli_auth_source", "pass", "Scion CLI selected auth source 'transport' for --auth-mode iap-sa.")
    return make_check(
        "post_hub_iap_cli_auth_source",
        "fail",
        f"Scion CLI selected auth source '{clean_src}' instead of 'transport' for {clean_hub}. "
        "A stored login or ~/.scion/scion-token overrides --auth-mode iap-sa. "
        f'Run \'scion hub auth logout --hub "{clean_hub}"\' (or remove ~/.scion/scion-token) and retry.',
    )


def _extract_envelope_list(body: Any, keys: tuple[str, ...]) -> list[Any] | None:
    """Returns a validated list from a Hub JSON envelope, or None when no array is present."""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for key in keys:
            val = body.get(key)
            if isinstance(val, list):
                return val
    return None


def _superseding_system_grant(rows: list[Any], cap_value: int) -> str | None:
    """Returns 'unlimited' or the highest integer when a system-scoped system_default grant beats cap_value."""
    # Matches Scion v0.5.0 pkg/hub/quota.go matchesScope: any scopeType == "system" applies regardless of scopeId.
    if cap_value <= 0:
        return None
    highest: int | None = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        if (
            str(row.get("scopeType") or "") == "system"
            and str(row.get("subjectType") or "") == "system_default"
            and not str(row.get("subjectId") or "")
        ):
            val = row.get("value")
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                continue
            if val <= 0:
                return "unlimited"
            if val > cap_value and (highest is None or val > highest):
                highest = int(val)
    return str(highest) if highest is not None else None


def _declared_agent_quotas(profile: dict[str, Any] | None) -> dict[str, tuple[str, int | None]]:
    """Extracts declared three-state agent quotas (set, clear, invalid) from profile.limits, omitting absent keys."""
    if not isinstance(profile, dict):
        return {}
    limits = profile.get("limits")
    if not isinstance(limits, dict):
        return {}
    out: dict[str, tuple[str, int | None]] = {}
    for key in AGENT_QUOTA_LIMIT_NAMES:
        if key not in limits:
            continue
        val = limits.get(key)
        if val is None:
            out[key] = ("clear", None)
        elif isinstance(val, int) and not isinstance(val, bool) and 0 <= val <= AGENT_QUOTA_MAX_VALUE:
            out[key] = ("set", val)
        else:
            out[key] = ("invalid", None)
    return out


def _resolve_local_project_uuid(profile: dict[str, Any] | None, target_repo: pathlib.Path | None) -> tuple[str, str]:
    """Reads hub.project_id from target_repo/.scion/settings.yaml for non-monorepo projects, returning (uuid, reason)."""
    if target_repo is None or not target_repo.is_dir():
        return "", "no_repo"
    mono = (profile or {}).get("monorepo") if isinstance(profile, dict) else None
    if isinstance(mono, dict) and mono.get("enabled"):
        return "", "monorepo"
    settings_file = target_repo / ".scion" / "settings.yaml"
    if not settings_file.is_file() or settings_file.is_symlink():
        return "", "unlinked"
    try:
        loaded = load_yaml(settings_file)
    except (OSError, ValueError, yaml.YAMLError):
        return "", "invalid_yaml"
    hub_sec = loaded.get("hub") if isinstance(loaded, dict) and isinstance(loaded.get("hub"), dict) else {}
    pid = str(hub_sec.get("project_id") or "").strip()
    if not pid:
        return "", "unlinked"
    if not _UUID_RE.fullmatch(pid):
        return "", "invalid_id"
    return pid, ""


def check_hub_token_budgets_readiness(
    scion_bin: str,
    hub_url: str,
    *,
    profile: dict[str, Any] | None = None,
    target_repo: pathlib.Path | None = None,
    run_fn: RunFn,
    http_get_fn: HttpGetFn | None = None,
    hub_token: str | None = None,
    auth_mode: str = "token",
    hub_admin_sa: str = "",
    gcloud_config: str = "",
    sign_fn: SignFn | None = None,
    cli_hub_url: str = "",
    native_doctor: dict[str, Any] | None = None,
    check_cli_auth_source: bool = True,
) -> list[dict[str, Any]]:
    """Checks Hub tokenomics experiments and system-seeded token budget limits when --hub is set (ADR-026, INV-25)."""
    if not hub_url:
        return []
    checks: list[dict[str, Any]] = []
    if auth_mode not in ("token", "iap-sa"):
        checks.append(make_check("post_hub_auth_mode", "fail", f"Invalid --auth-mode '{auth_mode}'. Expected 'token' or 'iap-sa'."))
        return checks

    caps_active = _has_active_caps(profile)
    declared_quotas = _declared_agent_quotas(profile)
    iap_jwt = ""
    clean_hub = ""
    effective_sa_email = hub_admin_sa.strip()
    effective_cli_hub = cli_hub_url or hub_url
    scion_run_fn = run_fn

    if auth_mode == "iap-sa":
        try:
            clean_hub = validate_https_hub_url(hub_url)
            clean_sa = validate_service_account_email(hub_admin_sa)
            effective_sa_email = clean_sa
            effective_cli_hub = cli_hub_url or clean_hub
            scion_run_fn = _make_iap_scion_run_fn(run_fn, clean_hub, clean_sa, gcloud_config)
            iap_jwt, _ = mint_iap_sa_jwt(clean_hub, clean_sa, gcloud_config=gcloud_config, sign_fn=sign_fn)
        except (ValueError, RuntimeError) as exc:
            checks.append(make_check("post_hub_iap_sa_auth", "fail", redact_secrets(str(exc))))
            return checks
        checks.append(make_check("post_hub_iap_sa_auth", "pass", f"Minted short-lived IAP JWT for {clean_sa} targeting {clean_hub}."))

    doc_payload = native_doctor
    if auth_mode == "iap-sa" and scion_bin and check_cli_auth_source:
        if doc_payload is None:
            _, d_out, _ = scion_run_fn([scion_bin, "doctor", "--format", "json", "--hub", effective_cli_hub])
            if d_out.strip().startswith("{"):
                try:
                    parsed_doc = json.loads(d_out)
                    if isinstance(parsed_doc, dict):
                        doc_payload = parsed_doc
                except json.JSONDecodeError:
                    doc_payload = None
        src_chk = _iap_cli_auth_source_check(doc_payload, clean_hub)
        if src_chk is not None:
            checks.append(src_chk)

    # Gate the retired WK-008 warning strictly to remote Hubs verified below v0.5.0 GA.
    wk008_state = _wk008_hub_version_state(doc_payload) if _uses_antigravity_with_deny(profile) else None
    if wk008_state == "pre_0_5":
        checks.append(
            make_check(
                "post_hub_wk008_agy_unmeasured_policy",
                "warn",
                "WK-008 (retired on Scion v0.5.0 GA): This remote Hub reports Scion below v0.5.0, where Antigravity degrades Track 1 usage to calls_only. Upgrade to Scion v0.5.0 GA for native OTLP telemetry or set unmeasured_harness_policy to allow.",
            )
        )
    elif wk008_state == "v0_5_prerelease":
        checks.append(
            make_check(
                "post_hub_wk008_agy_unmeasured_policy",
                "warn",
                "WK-008 (retired on Scion v0.5.0 GA): This remote Hub reports a pre-GA Scion v0.5.0 build, where older previews can degrade Antigravity Track 1 usage to calls_only. Confirm live measured telemetry in scion usage, upgrade to Scion v0.5.0 GA, or set unmeasured_harness_policy to allow.",
            )
        )

    if scion_bin:
        rc, out, err = scion_run_fn([scion_bin, "hub", "experiments", "list", "--format", "json", "--hub", effective_cli_hub])
        if rc == 0 and out.strip():
            try:
                parsed = json.loads(out)
                items = parsed if isinstance(parsed, list) else (parsed.get("items") or parsed.get("experiments") or [])
                enabled = {
                    str(it.get("key") or it.get("name") or "")
                    for it in items
                    if isinstance(it, dict) and bool(it.get("enabled"))
                }
                missing = [k for k in REQUIRED_EXPERIMENTS if k not in enabled]
                if not missing:
                    checks.append(make_check("post_hub_token_budget_experiments", "pass", "Hub experiments tokenomics.usage_ledger and tokenomics.token_budgets are enabled."))
                else:
                    checks.append(make_check("post_hub_token_budget_experiments", "fail" if caps_active else "warn", f"Disabled Hub tokenomics experiment(s): {missing}. Run platform-init or scion hub experiments set."))
            except json.JSONDecodeError:
                checks.append(make_check("post_hub_token_budget_experiments", "warn", "scion hub experiments list returned non-JSON output."))
        else:
            checks.append(make_check("post_hub_token_budget_experiments", "warn", f"Could not inspect Hub experiments (rc={rc}): {redact_secrets((err or out).strip())[:140]}"))

    rest_base = clean_hub if auth_mode == "iap-sa" else hub_url.strip().rstrip("/")
    limits_url = f"{rest_base}/api/v1/admin/limits"
    getter = http_get_fn or _default_hub_get
    if auth_mode == "iap-sa":
        iap_headers = {"Proxy-Authorization": f"Bearer {iap_jwt}", "Accept": "application/json"}
        me_url = f"{rest_base}/api/v1/auth/me"
        me_code, me_body = getter(me_url, iap_headers)
        if me_code == 200:
            body_dict = me_body if isinstance(me_body, dict) else {}
            user_obj = body_dict.get("user") if isinstance(body_dict.get("user"), dict) else body_dict
            role = str((user_obj or {}).get("role") or "").strip().lower()
            if role == "admin":
                checks.append(make_check("post_hub_iap_admin_role", "pass", "Headless IAP SA authenticated with Hub role='admin' via /api/v1/auth/me."))
            elif role:
                sa_hint = effective_sa_email or "<HUB_ADMIN_SA>"
                checks.append(make_check("post_hub_iap_admin_role", "fail", f"{format_hub_admin_promote_hint(sa_hint, role=role)} (If only admin_emails drifted, run platform-init --stage02-outputs, ADV-M2.)"))
            else:
                checks.append(make_check("post_hub_iap_admin_role", "warn", "GET /api/v1/auth/me returned HTTP 200 without a role field (ADV-R2)."))
            # Always emit post_hub_public_url on HTTP 200 and validate strictly via validate_https_hub_url without echoing raw remote text.
            hub_pub_raw = body_dict.get("hubPublicUrl")
            if hub_pub_raw is None and user_obj is not body_dict:
                hub_pub_raw = user_obj.get("hubPublicUrl")
            if hub_pub_raw is None or (isinstance(hub_pub_raw, str) and not hub_pub_raw.strip()):
                checks.append(make_check("post_hub_public_url", "warn", "GET /api/v1/auth/me returned HTTP 200 without hubPublicUrl. On Scion v0.5.0, set SCION_SERVER_BASE_URL in /home/scion/.scion/hub.env and server.hub.public_url, then restart scion-hub.service."))
            elif not isinstance(hub_pub_raw, str):
                checks.append(make_check("post_hub_public_url", "fail", f"GET /api/v1/auth/me returned non-string hubPublicUrl ({type(hub_pub_raw).__name__})."))
            else:
                try:
                    norm_pub = validate_https_hub_url(hub_pub_raw)
                except ValueError:
                    checks.append(make_check("post_hub_public_url", "fail", "GET /api/v1/auth/me returned an invalid hubPublicUrl (expected a canonical origin-only https:// URL). Update SCION_SERVER_BASE_URL in /home/scion/.scion/hub.env and server.hub.public_url, then restart scion-hub.service."))
                else:
                    if norm_pub == clean_hub:
                        checks.append(make_check("post_hub_public_url", "pass", f"Hub hubPublicUrl matches target Hub URL ({clean_hub})."))
                    else:
                        safe_pub = redact_secrets(norm_pub)[:140]
                        checks.append(make_check("post_hub_public_url", "fail", f"Hub hubPublicUrl ({safe_pub}) does not match target Hub URL ({clean_hub}). Update SCION_SERVER_BASE_URL in /home/scion/.scion/hub.env, run 'scion hub settings set server.hub.public_url {clean_hub}', and restart scion-hub.service."))
        elif me_code in (401, 403):
            checks.append(make_check("post_hub_iap_admin_role", "fail", f"Hub rejected headless IAP SA on GET /api/v1/auth/me (HTTP {me_code}). Verify roles/iap.httpsResourceAccessor and server.hub.admin_emails."))
        elif 300 <= me_code < 400:
            checks.append(make_check("post_hub_iap_admin_role", "fail", f"Refused HTTP {me_code} redirect on GET /api/v1/auth/me (credential redirect blocked, ADV-L5)."))
        else:
            checks.append(make_check("post_hub_iap_admin_role", "warn", f"Could not confirm headless IAP SA admin role via GET /api/v1/auth/me (HTTP {me_code}, ADV-R2)."))
        code, body = getter(limits_url, iap_headers)
        req_headers = iap_headers
    else:
        token = os.environ.get("SCION_HUB_TOKEN", "").strip() if hub_token is None else hub_token.strip()
        if "\r" in token or "\n" in token:
            checks.append(make_check("post_hub_token_budget_limits", "fail", "SCION_HUB_TOKEN contains embedded CR/LF characters. Export a single-line token."))
            return checks
        if not token:
            checks.append(make_check("post_hub_token_budget_limits", "warn", "SCION_HUB_TOKEN unset. Export a token with quota:read scope or pass --auth-mode iap-sa to verify system-seeded token budget limits."))
            if declared_quotas:
                checks.append(make_check("post_hub_agent_quotas", "warn", "SCION_HUB_TOKEN unset. Export a token with quota:read scope or pass --auth-mode iap-sa to inspect declared project agent quotas."))
            return checks
        req_headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        code, body = getter(limits_url, req_headers)

    if code == 200:
        raw_items = _extract_envelope_list(body, ("items", "limits"))
        if raw_items is None:
            checks.append(make_check("post_hub_token_budget_limits", "fail" if caps_active else "warn", "GET /api/v1/admin/limits returned a malformed JSON envelope (expected array or items/limits array)."))
            if declared_quotas:
                checks.append(make_check("post_hub_agent_quotas", "fail", "GET /api/v1/admin/limits returned a malformed JSON envelope while project agent quotas are declared."))
            return checks
        names = {str(it.get("name") or "") for it in raw_items if isinstance(it, dict)}
        limit_ids = {
            str(it.get("name") or ""): str(it.get("id") or "")
            for it in raw_items
            if isinstance(it, dict) and it.get("name")
        }
        missing = [n for n in REQUIRED_SEEDED_LIMITS if n not in names]
        if not missing:
            checks.append(make_check("post_hub_token_budget_limits", "pass", "System-seeded Hub limits llm_tokens_per_project_day and llm_tokens_per_project_month are present."))
        else:
            checks.append(make_check("post_hub_token_budget_limits", "fail" if caps_active else "warn", f"Missing system-seeded Hub token limit(s): {missing}. Verify tokenomics.token_budgets is enabled."))
        if not declared_quotas:
            seeded_aq = [n for n in AGENT_QUOTA_LIMIT_NAMES if n in names]
            checks.append(
                make_check(
                    "post_hub_agent_quotas",
                    "pass",
                    f"Project agent quotas are unmanaged in factory.yaml (Hub seeded: {seeded_aq or 'none'}).",
                )
            )
        else:
            proj_uuid, uuid_reason = _resolve_local_project_uuid(profile, target_repo)
            aq_status = "pass"
            aq_parts: list[str] = []
            for qname, (qstate, qval) in declared_quotas.items():
                if qstate == "invalid":
                    aq_status = "fail"
                    aq_parts.append(f"{qname}: invalid value in factory.yaml (use integer 0..{AGENT_QUOTA_MAX_VALUE} or null)")
                    continue
                lid = limit_ids.get(qname, "")
                desired_txt = "delete (null)" if qstate == "clear" else ("0 (unlimited)" if qval == 0 else str(qval))
                if not lid and qname not in names:
                    if qstate == "clear":
                        aq_parts.append(f"{qname}: desired={desired_txt} (limit absent)")
                    else:
                        aq_status = "fail"
                        aq_parts.append(f"{qname}: missing on Hub (desired={desired_txt}, upgrade to Scion v0.5.0+)")
                    continue
                if not lid or not _HUB_ID_RE.fullmatch(lid):
                    aq_status = "fail"
                    aq_parts.append(f"{qname}: Hub returned missing or unsafe limit id")
                    continue
                if proj_uuid and _HUB_ID_RE.fullmatch(lid):
                    ec, ebody = getter(f"{rest_base}/api/v1/admin/limits/{lid}/entitlements", req_headers)
                    if ec == 200:
                        rows = _extract_envelope_list(ebody, ("items", "entitlements"))
                        if rows is None:
                            aq_status = "fail"
                            aq_parts.append(f"{qname}: malformed JSON envelope reading entitlements")
                            continue
                        matches = [
                            r for r in rows
                            if isinstance(r, dict)
                            and str(r.get("scopeType") or "") == "project"
                            and str(r.get("scopeId") or "") == proj_uuid
                            and str(r.get("subjectType") or "") == "system_default"
                            and not str(r.get("subjectId") or "")
                        ]
                        if len(matches) > 1:
                            aq_status = "fail"
                            aq_parts.append(f"{qname}: ambiguous ({len(matches)} system_default entitlements)")
                        elif qstate == "clear":
                            if not matches:
                                aq_parts.append(f"{qname}: absent (matches null)")
                            else:
                                if aq_status != "fail":
                                    aq_status = "warn"
                                aq_parts.append(f"{qname}: current={matches[0].get('value')}, desired=delete (null)")
                        else:
                            cur = matches[0].get("value") if matches else None
                            if matches and isinstance(cur, int) and not isinstance(cur, bool) and cur == qval:
                                sys_eff = _superseding_system_grant(rows, cur) if cur > 0 else None
                                if sys_eff is not None:
                                    if aq_status != "fail":
                                        aq_status = "warn"
                                    aq_parts.append(f"{qname}: current={cur}, effective={sys_eff} (overridden by system-scoped grant)")
                                elif cur == 0:
                                    aq_parts.append(f"{qname}: current=0 (unlimited, in sync)")
                                else:
                                    aq_parts.append(f"{qname}: current={cur} (in sync)")
                            else:
                                if aq_status != "fail":
                                    aq_status = "warn"
                                aq_parts.append(f"{qname}: current={'absent' if not matches else cur}, desired={desired_txt}")
                    elif ec in (401, 403) or (300 <= ec < 400):
                        aq_status = "fail"
                        aq_parts.append(f"{qname}: HTTP {ec} reading entitlements (INV-18)")
                    else:
                        if aq_status != "fail":
                            aq_status = "warn"
                        aq_parts.append(f"{qname}: HTTP {ec} reading entitlements")
                elif uuid_reason in ("invalid_id", "invalid_yaml"):
                    aq_status = "fail"
                    aq_parts.append(f"{qname}: seeded, desired={desired_txt} (not verified: .scion/settings.yaml {uuid_reason})")
                else:
                    if aq_status != "fail":
                        aq_status = "warn"
                    aq_parts.append(f"{qname}: seeded, desired={desired_txt} (not verified: project UUID unresolved, {uuid_reason or 'missing'})")
            checks.append(make_check("post_hub_agent_quotas", aq_status, "Project agent quotas: " + ", ".join(aq_parts) + "."))
    elif 300 <= code < 400:
        checks.append(make_check("post_hub_token_budget_limits", "fail", f"Refused HTTP {code} redirect on /api/v1/admin/limits so auth credentials are never sent cross-host (ADV-L5)."))
        if declared_quotas:
            checks.append(make_check("post_hub_agent_quotas", "fail", f"Refused HTTP {code} redirect on /api/v1/admin/limits while project agent quotas are declared (ADV-L5)."))
    elif code == 401:
        checks.append(make_check("post_hub_token_budget_limits", "fail" if caps_active else "warn", "Hub returned HTTP 401 on GET /api/v1/admin/limits (invalid or expired credentials)."))
        if declared_quotas:
            checks.append(make_check("post_hub_agent_quotas", "fail", "Hub returned HTTP 401 on GET /api/v1/admin/limits while project agent quotas are declared."))
    elif code == 403:
        checks.append(make_check("post_hub_token_budget_limits", "fail" if caps_active else "warn", "Hub returned HTTP 403 on GET /api/v1/admin/limits (caller requires quota:read scope, INV-18)."))
        if declared_quotas:
            checks.append(make_check("post_hub_agent_quotas", "fail", "Hub returned HTTP 403 on GET /api/v1/admin/limits while project agent quotas are declared (caller requires quota:read scope, INV-18)."))
    elif code in (404, 501):
        checks.append(make_check("post_hub_token_budget_limits", "warn", f"Hub returned HTTP {code} on /api/v1/admin/limits. Upgrade Hub to Scion v0.5.0+."))
        if declared_quotas:
            checks.append(make_check("post_hub_agent_quotas", "fail", f"Hub returned HTTP {code} on /api/v1/admin/limits while project agent quotas are declared. Upgrade Hub to Scion v0.5.0+."))
    else:
        checks.append(make_check("post_hub_token_budget_limits", "warn", f"Could not probe /api/v1/admin/limits (HTTP {code})."))
        if declared_quotas:
            checks.append(make_check("post_hub_agent_quotas", "warn", f"Could not verify declared project agent quotas via GET /api/v1/admin/limits (HTTP {code})."))
    return checks


def check_shared_hub_project_limit_clamps(
    scion_bin: str,
    hub_url: str,
    *,
    profile: dict[str, Any] | None = None,
    target_repo: pathlib.Path | None = None,
    run_fn: RunFn,
    cli_hub_url: str = "",
) -> list[dict[str, Any]]:
    """Verifies Hub projects carry no stale defaultMax* settings that clamp orchestrator templates (ADR-019, M-F2-e, R2-L4)."""
    if not hub_url or not scion_bin or not isinstance(profile, dict):
        return []
    proj_target = ""
    mono_cfg = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
    is_monorepo = bool(mono_cfg.get("enabled"))
    if not is_monorepo and target_repo is not None and target_repo.is_dir():
        settings_file = target_repo / ".scion" / "settings.yaml"
        if settings_file.is_file() and not settings_file.is_symlink():
            try:
                loaded = load_yaml(settings_file)
                hub_sec = loaded.get("hub") if isinstance(loaded.get("hub"), dict) else {}
                proj_target = str(hub_sec.get("project_id") or "").strip()
            except (OSError, ValueError, yaml.YAMLError):
                proj_target = ""
    if not proj_target:
        proj_target = str(profile.get("slug") or "").strip()
    if not proj_target:
        return []

    eff_hub = cli_hub_url or hub_url
    rc, out, err = run_fn([scion_bin, "project", "settings", "get", "--project", proj_target, "--format", "json", "--hub", eff_hub])
    if rc != 0:
        return [
            make_check(
                "post_hub_shared_hub_project_limit_clamps",
                "warn",
                f"Could not inspect project settings on '{proj_target}' (rc={rc}): {redact_secrets((err or out).strip())[:140]}",
            )
        ]
    try:
        parsed = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError:
        return [
            make_check(
                "post_hub_shared_hub_project_limit_clamps",
                "warn",
                f"scion project settings get returned non-JSON output for '{proj_target}'.",
            )
        ]
    if not isinstance(parsed, dict):
        parsed = {}
    if isinstance(parsed.get("settings"), dict):
        parsed = parsed["settings"]
    clamps: list[str] = []
    unlimited_overrides: list[str] = []
    for camel, snake in (
        ("defaultMaxDuration", "default_max_duration"),
        ("defaultMaxTurns", "default_max_turns"),
        ("defaultMaxModelCalls", "default_max_model_calls"),
    ):
        val = parsed.get(camel) if parsed.get(camel) not in (None, "") else parsed.get(snake)
        if val in (None, ""):
            continue
        if val in (0, "0", "0s"):
            unlimited_overrides.append(f"{snake}={val}")
        else:
            clamps.append(f"{snake}={val}")
    if clamps:
        return [
            make_check(
                "post_hub_shared_hub_project_limit_clamps",
                "fail",
                f"Project '{proj_target}' has project-level defaultMax* clamp(s) ({', '.join(clamps)}) "
                "which override coordinator and eng-manager template limits in Scion v0.4.0+ (ADR-019). "
                "Re-run Stage 03 apply or run `scion project settings unset`, then migrate pre-existing agents with `scion reincarnate`.",
            )
        ]
    if unlimited_overrides:
        return [
            make_check(
                "post_hub_shared_hub_project_limit_clamps",
                "warn",
                f"Project '{proj_target}' sets project-level Unlimited override(s) ({', '.join(unlimited_overrides)}) "
                "which override per-template worker caps in Scion v0.4.0+ (R3-L1). "
                "Run `scion project settings unset` so worker limits are enforced by project templates.",
            )
        ]
    return [
        make_check(
            "post_hub_shared_hub_project_limit_clamps",
            "pass",
            f"Project '{proj_target}' has no project-level defaultMax* overrides. Worker limits live on project templates.",
        )
    ]


_DW_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _extract_cloud_run_job_container(job: Any) -> dict[str, Any] | None:
    """Extracts the primary container dict from gcloud run jobs describe JSON (v1 Knative shape or v2 REST fallback)."""
    if not isinstance(job, dict):
        return None
    # gcloud run jobs describe pins Cloud Run API v1 (spec.template.spec.template.spec.containers).
    v1_containers = (
        ((((job.get("spec") or {}).get("template") or {}).get("spec") or {}).get("template") or {}).get("spec") or {}
    ).get("containers")
    if isinstance(v1_containers, list) and v1_containers and isinstance(v1_containers[0], dict):
        return v1_containers[0]
    v2_containers = (((job.get("template") or {}).get("template") or {}).get("containers"))
    if isinstance(v2_containers, list) and v2_containers and isinstance(v2_containers[0], dict):
        return v2_containers[0]
    return None


def _unwrap_tf_output_list(outputs: dict[str, Any], key: str) -> list[str] | None:
    """Unwraps a list-valued Terraform output (returns None when the output key is absent)."""
    if not isinstance(outputs, dict) or key not in outputs:
        return None
    raw = outputs[key]
    val = raw.get("value") if isinstance(raw, dict) and "value" in raw else raw
    if not isinstance(val, list):
        return None
    return [str(v).strip() for v in val if str(v).strip()]


def check_post_hub_delta_watchers(
    stage02_outputs: dict[str, Any] | None,
    landing_zone: dict[str, Any],
    *,
    profile: dict[str, Any] | None = None,
    profile_path: pathlib.Path | None = None,
    target_repo: pathlib.Path | None = None,
    gcloud_config: str = "",
    run_fn: RunFn | None = None,
) -> list[dict[str, Any]]:
    """Verifies live Cloud Run Jobs from Stage 02 delta_watchers map against expected Terraform outputs and local profiles."""
    if not isinstance(stage02_outputs, dict):
        return []
    raw_map = stage02_outputs.get("delta_watchers")
    dw_map = raw_map.get("value") if isinstance(raw_map, dict) and "value" in raw_map else raw_map
    if not isinstance(dw_map, dict) or not dw_map:
        return []
    hub_project = lz_val(landing_zone, "hub_project_id")
    region = lz_val(landing_zone, "region") or "us-central1"
    if not hub_project:
        return [make_check("post_hub_delta_watchers", "warn", "Cannot inspect live delta_watchers jobs because hub_project_id is missing from landing-zone outputs.")]

    def _fallback_run(cmd: list[str]) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(cmd, text=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=25, check=False)
            return proc.returncode, proc.stdout, proc.stderr
        except OSError as exc:
            return 127, "", str(exc)

    exec_fn = run_fn or _fallback_run
    base = ["gcloud", f"--configuration={gcloud_config}"] if gcloud_config else ["gcloud"]

    inspected: dict[str, dict[str, Any]] = {}
    checks: list[dict[str, Any]] = []
    seen_objects: dict[str, str] = {}
    seen_repo_configs: dict[tuple[str, str], str] = {}
    lz_secret_ids = _unwrap_tf_output_list(landing_zone, "delta_watcher_token_secret_ids")
    lz_secret_set = set(lz_secret_ids) if lz_secret_ids is not None else None
    if lz_secret_set is None and "delta_watcher_token_secret_id" in landing_zone:
        single_sec = lz_val(landing_zone, "delta_watcher_token_secret_id")
        lz_secret_set = {single_sec} if single_sec else set()

    for key in sorted(dw_map):
        entry = dw_map[key]
        if not isinstance(entry, dict) or not str(entry.get("job_name") or "").strip():
            checks.append(make_check(f"post_hub_delta_watcher:{key}", "fail", f"Stage 02 delta_watchers['{key}'] is missing job_name."))
            continue
        job_name = str(entry["job_name"]).strip()
        rc, out, err = exec_fn([*base, "run", "jobs", "describe", job_name, f"--project={hub_project}", f"--region={region}", "--format=json"])
        if rc != 0:
            checks.append(make_check(f"post_hub_delta_watcher:{key}", "warn", f"Could not describe Cloud Run Job '{job_name}' (rc={rc}): {redact_secrets((err or out).strip())[:140]}"))
            continue
        try:
            job = json.loads(out)
        except json.JSONDecodeError:
            checks.append(make_check(f"post_hub_delta_watcher:{key}", "warn", f"gcloud run jobs describe '{job_name}' returned non-JSON output."))
            continue
        container = _extract_cloud_run_job_container(job)
        if container is None:
            checks.append(
                make_check(
                    f"post_hub_delta_watcher:{key}",
                    "warn",
                    f"gcloud run jobs describe '{job_name}' returned an unrecognized Cloud Run Job JSON shape (missing containers).",
                )
            )
            continue
        command = [str(a) for a in (container.get("command") or [])]
        args = [str(a) for a in (container.get("args") or [])]
        env_map: dict[str, str] = {}
        token_secret = ""
        for item in container.get("env") or []:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            name = str(item["name"])
            if "value" in item:
                env_map[name] = str(item.get("value") or "")
            elif name == "GITHUB_TOKEN":
                v1_ref = ((item.get("valueFrom") or {}).get("secretKeyRef")) or {}
                v2_ref = ((item.get("valueSource") or {}).get("secretKeyRef")) or {}
                token_secret = str(v1_ref.get("name") or v2_ref.get("secret") or "").strip()
        repo = env_map.get("DELTA_WATCHER_REPO", "").strip().lower()
        scope = env_map.get("DELTA_WATCHER_SCOPE_LABEL", "").strip().lower()
        proj_id = env_map.get("SCION_HUB_PROJECT_ID", "").strip()
        coord = env_map.get("DELTA_WATCHER_COORDINATOR_AGENT", "").strip()
        state_obj = env_map.get("DELTA_WATCHER_STATE_OBJECT", "").strip()
        cfg_path = env_map.get("DELTA_WATCHER_CONFIG_PATH", "").strip().removeprefix("./")
        siblings_raw = env_map.get("DELTA_WATCHER_SIBLING_SCOPE_LABELS", "").strip()
        require_scoped_live = env_map.get("DELTA_WATCHER_REQUIRE_SCOPED_DESTINATION", "").strip().lower() in ("1", "true", "yes", "on")

        if not proj_id or not _DW_UUID_RE.fullmatch(proj_id):
            checks.append(make_check(f"post_hub_delta_watcher:{key}", "fail", f"Job '{job_name}' has missing or non-UUID SCION_HUB_PROJECT_ID '{proj_id}'."))
        if not coord:
            checks.append(make_check(f"post_hub_delta_watcher:{key}", "fail", f"Job '{job_name}' is missing DELTA_WATCHER_COORDINATOR_AGENT."))
        if state_obj:
            if state_obj in seen_objects:
                checks.append(make_check(f"post_hub_delta_watcher:{key}", "fail", f"Job '{job_name}' shares cursor object '{state_obj}' with '{seen_objects[state_obj]}'."))
            seen_objects[state_obj] = key
        if repo and cfg_path:
            rc_key = (repo, cfg_path)
            if rc_key in seen_repo_configs:
                checks.append(make_check(f"post_hub_delta_watcher:{key}", "fail", f"Job '{job_name}' shares config_path '{cfg_path}' for '{repo}' with '{seen_repo_configs[rc_key]}'."))
            seen_repo_configs[rc_key] = key

        # Compare live container env, command, and args against expected Stage 02 output metadata when present.
        drift: list[str] = []
        for out_key, live_val, norm_lower in (
            ("tracker_repo", repo, True),
            ("project_id", proj_id, False),
            ("coordinator_agent", coord, False),
            ("scope_label", scope, True),
            ("state_object", state_obj, False),
        ):
            if out_key in entry and entry[out_key] is not None:
                exp = str(entry[out_key]).strip()
                exp_cmp = exp.lower() if norm_lower else exp
                if live_val != exp_cmp:
                    drift.append(f"{out_key} live='{live_val}' expected='{exp_cmp}'")
        if "config_path" in entry and entry["config_path"] is not None:
            exp_cfg = str(entry["config_path"]).strip().removeprefix("./")
            if cfg_path != exp_cfg:
                drift.append(f"config_path live='{cfg_path}' expected='{exp_cfg}'")
        if "token_secret_id" in entry and entry["token_secret_id"] is not None:
            exp_sec = str(entry["token_secret_id"]).strip()
            if token_secret != exp_sec:
                drift.append(f"token_secret_id live='{token_secret}' expected='{exp_sec}'")
        if entry.get("require_scoped_destination") is True and not require_scoped_live:
            drift.append("missing DELTA_WATCHER_REQUIRE_SCOPED_DESTINATION=true")
        if "sibling_scope_labels" in entry and isinstance(entry["sibling_scope_labels"], list):
            exp_sibs = sorted(str(s).strip().lower() for s in entry["sibling_scope_labels"] if str(s).strip())
            try:
                parsed_sibs = json.loads(siblings_raw) if siblings_raw else []
            except json.JSONDecodeError:
                parsed_sibs = None
            if parsed_sibs != exp_sibs:
                drift.append(f"DELTA_WATCHER_SIBLING_SCOPE_LABELS live={parsed_sibs!r} expected={exp_sibs!r}")
            if exp_sibs:
                if command != ["python3", "/app/watcher.py"]:
                    drift.append(f"command live={command!r} expected=['python3', '/app/watcher.py']")
                if "--sibling-contract=1" not in args:
                    drift.append("missing '--sibling-contract=1' arg")
            else:
                if "--sibling-contract=1" in args:
                    drift.append("stale '--sibling-contract=1' arg while sibling_scope_labels is empty")
        if drift:
            checks.append(make_check(f"post_hub_delta_watcher:{key}", "fail", f"Job '{job_name}' drifted from Stage 02 output: {', '.join(drift)}."))

        if token_secret and lz_secret_set is not None and token_secret not in lz_secret_set:
            checks.append(
                make_check(
                    f"post_hub_delta_watcher_secret:{key}",
                    "warn",
                    f"Job '{job_name}' references Secret Manager ID '{token_secret}' which is absent from Stage 01 delta_watcher_token_secret_ids.",
                )
            )
        inspected[key] = {
            "job_name": job_name,
            "command": command,
            "args": args,
            "repo": repo,
            "scope": scope,
            "siblings_raw": siblings_raw,
            "proj_id": proj_id,
            "coord": coord,
            "cfg_path": cfg_path,
            "entry": entry,
        }

    # Verify sibling repo groups share identical sorted DELTA_WATCHER_SIBLING_SCOPE_LABELS, command, and --sibling-contract=1.
    groups: dict[str, list[str]] = {}
    for key, info in inspected.items():
        if info["repo"]:
            groups.setdefault(info["repo"], []).append(key)
    all_inspected = len(inspected) == sum(1 for v in dw_map.values() if isinstance(v, dict) and str(v.get("job_name") or "").strip())
    for repo, keys in sorted(groups.items()):
        if len(keys) < 2:
            if all_inspected and len(keys) == 1:
                k = keys[0]
                info = inspected[k]
                if "sibling_scope_labels" not in info["entry"] and "--sibling-contract=1" in info["args"]:
                    checks.append(make_check(f"post_hub_delta_watcher:{k}", "fail", f"Sole-repo job '{info['job_name']}' for '{repo}' still carries stale '--sibling-contract=1' container arg."))
            continue
        expected_scopes = sorted(inspected[k]["scope"] for k in keys)
        if any(not s for s in expected_scopes) or len(set(expected_scopes)) != len(keys):
            checks.append(make_check(f"post_hub_delta_watcher_siblings:{repo}", "fail", f"Repo '{repo}' siblings ({', '.join(keys)}) lack distinct non-empty DELTA_WATCHER_SCOPE_LABEL values."))
            continue
        group_ok = True
        for k in keys:
            info = inspected[k]
            if "sibling_scope_labels" not in info["entry"]:
                if "--sibling-contract=1" not in info["args"]:
                    checks.append(make_check(f"post_hub_delta_watcher:{k}", "fail", f"Sibling job '{info['job_name']}' for '{repo}' is missing '--sibling-contract=1' container arg."))
                    group_ok = False
                if info["command"] != ["python3", "/app/watcher.py"]:
                    checks.append(make_check(f"post_hub_delta_watcher:{k}", "fail", f"Sibling job '{info['job_name']}' uses unexpected command {info['command']!r}."))
                    group_ok = False
                try:
                    parsed_sibs = json.loads(info["siblings_raw"]) if info["siblings_raw"] else []
                except json.JSONDecodeError:
                    parsed_sibs = None
                if all_inspected and parsed_sibs != expected_scopes:
                    checks.append(make_check(f"post_hub_delta_watcher:{k}", "fail", f"Sibling job '{info['job_name']}' DELTA_WATCHER_SIBLING_SCOPE_LABELS drifted (got {parsed_sibs!r}, expected {expected_scopes!r})."))
                    group_ok = False
            else:
                out_sibs = sorted(str(s).strip().lower() for s in (info["entry"].get("sibling_scope_labels") or []) if str(s).strip())
                if all_inspected and out_sibs != expected_scopes:
                    checks.append(make_check(f"post_hub_delta_watcher:{k}", "fail", f"Sibling job '{info['job_name']}' Stage 02 sibling_scope_labels {out_sibs!r} disagrees with repo group scopes {expected_scopes!r}."))
                    group_ok = False
                elif any(c["name"] == f"post_hub_delta_watcher:{k}" and c["status"] == "fail" for c in checks):
                    group_ok = False
        if group_ok and all_inspected:
            checks.append(make_check(f"post_hub_delta_watcher_siblings:{repo}", "pass", f"All {len(keys)} sibling jobs for '{repo}' enforce --sibling-contract=1 with identical scopes {expected_scopes}."))

    # Correlate local factory profile by both target repository slug and effective config path (F3, G6).
    if isinstance(profile, dict) and (profile.get("intake") or {}).get("enabled") and profile_path and target_repo:
        target_slug = parse_github_slug(read_git_origin_url(target_repo.resolve())).strip().lower()
        try:
            rel_cfg = profile_path.resolve().relative_to(target_repo.resolve()).as_posix().removeprefix("./")
        except ValueError:
            rel_cfg = ""
        if target_slug and rel_cfg:
            expected_scope = str((profile.get("intake") or {}).get("scope_label") or "").strip().lower()
            expected_coord = str((profile.get("kaizen") or {}).get("coordinator_agent") or "").strip()
            for k, info in inspected.items():
                if info["repo"] == target_slug and info["cfg_path"] == rel_cfg:
                    mismatches: list[str] = []
                    if expected_scope and info["scope"] != expected_scope:
                        mismatches.append(f"scope_label '{info['scope']}' != '{expected_scope}'")
                    if expected_coord and info["coord"] != expected_coord:
                        mismatches.append(f"coordinator_agent '{info['coord']}' != '{expected_coord}'")
                    if mismatches:
                        checks.append(make_check(f"post_hub_delta_watcher_profile:{k}", "fail", f"Job '{info['job_name']}' disagrees with {rel_cfg}: {', '.join(mismatches)}."))
                    else:
                        checks.append(make_check(f"post_hub_delta_watcher_profile:{k}", "pass", f"Job '{info['job_name']}' matches {rel_cfg}."))
    if inspected and not any(c["status"] in ("fail", "warn") for c in checks):
        checks.append(make_check("post_hub_delta_watchers", "pass", f"Verified {len(inspected)} live delta_watchers Cloud Run Job(s)."))
    return checks


def _profile_has_dockerfile(profile: dict[str, Any]) -> bool:
    """Checks whether a factory profile builds custom container images in CI."""
    tc = profile.get("toolchain") if isinstance(profile.get("toolchain"), dict) else {}
    return bool(tc.get("dockerfile") or tc.get("tester_dockerfile") or profile.get("missing_binaries") or profile.get("heavy_test_binaries"))


def _detect_sibling_collisions(
    target_repo: pathlib.Path | None,
    new_profile: dict[str, Any],
    *,
    profile_path: pathlib.Path | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Checks sibling `.factory/*/factory.yaml` files for duplicate slugs or prefix collisions."""
    if not target_repo or not target_repo.is_dir():
        return [], [], []
    new_pack = str(new_profile.get("pack") or "generic")
    new_slug = str(new_profile.get("slug") or "")
    new_mono = new_profile.get("monorepo") if isinstance(new_profile.get("monorepo"), dict) else {}
    new_agent_prefix = str(new_mono.get("agent_prefix") or "") if new_mono.get("enabled") else ""
    new_intake = new_profile.get("intake") if isinstance(new_profile.get("intake"), dict) else {}
    new_intake_enabled = bool(new_intake.get("enabled"))
    new_scope_raw = str(new_intake.get("scope_label") or "")
    new_scope_norm = new_scope_raw.strip().lower()
    new_scope_ascii = all(0x20 <= ord(ch) <= 0x7E for ch in new_scope_raw)
    has_df = _profile_has_dockerfile(new_profile)
    origin_url = read_git_origin_url(target_repo.resolve())
    new_hc = compute_harness_config_prefix(new_pack, new_slug, new_mono, has_df, origin_url=origin_url)

    collisions: list[str] = []
    notes: list[str] = []
    parse_warnings: list[str] = []
    factory_root = target_repo / ".factory"
    if not factory_root.is_dir():
        return collisions, notes, parse_warnings

    resolved_self = profile_path.resolve() if (profile_path and profile_path.is_file()) else None
    expected_self_rel = f"{resolve_factory_dir_rel(new_profile)}/factory.yaml"
    candidates = [factory_root / "factory.yaml", *sorted(factory_root.glob("*/factory.yaml"))]
    for cfg_path in candidates:
        if not cfg_path.is_file():
            continue
        if resolved_self is not None and cfg_path.resolve() == resolved_self:
            continue
        rel_cfg = cfg_path.relative_to(target_repo)
        try:
            raw = load_yaml(cfg_path)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            parse_warnings.append(f"Unreadable sibling config {rel_cfg}: {exc}")
            continue
        sib_slug = str(raw.get("slug") or "")
        if rel_cfg.as_posix() == expected_self_rel and (not sib_slug or not new_slug or sib_slug == new_slug):
            continue
        if new_slug and sib_slug and sib_slug == new_slug:
            collisions.append(f"slug '{new_slug}' duplicates sibling {rel_cfg}.")
        sib_mono = raw.get("monorepo") if isinstance(raw.get("monorepo"), dict) else {}
        sib_prefix = str(sib_mono.get("agent_prefix") or "") if sib_mono.get("enabled") else ""
        if new_agent_prefix and sib_prefix and new_agent_prefix == sib_prefix:
            collisions.append(f"monorepo.agent_prefix '{new_agent_prefix}' collides with {rel_cfg}.")
        sib_df = _profile_has_dockerfile(raw)
        sib_hc = compute_harness_config_prefix(str(raw.get("pack") or "generic"), sib_slug, sib_mono, sib_df, origin_url=origin_url)
        if has_df and sib_df and new_hc == sib_hc:
            collisions.append(f"harness_config_prefix '{new_hc}' collides with {rel_cfg}.")
        sib_intake = raw.get("intake") if isinstance(raw.get("intake"), dict) else {}
        sib_intake_enabled = bool(sib_intake.get("enabled"))
        if new_intake_enabled and sib_intake_enabled:
            sib_scope_raw = str(sib_intake.get("scope_label") or "")
            sib_scope_norm = sib_scope_raw.strip().lower()
            sib_scope_ascii = all(0x20 <= ord(ch) <= 0x7E for ch in sib_scope_raw)
            if not new_scope_norm or not sib_scope_norm or not new_scope_ascii or not sib_scope_ascii or new_scope_norm == sib_scope_norm:
                collisions.append(
                    f"intake.enabled=true collides with sibling {rel_cfg} "
                    "(2+ intake-enabled factories in one repo require distinct non-empty ASCII intake.scope_label values and Stage 02 var.delta_watchers)."
                )
            else:
                notes.append(f"sibling_intake={sib_slug or cfg_path.parent.name}({sib_scope_norm})")
        notes.append(f"sibling={sib_slug or cfg_path.parent.name}")
    return collisions, notes, parse_warnings


def compute_shared_hub_delta(
    repo_root: pathlib.Path,
    landing_zone: dict[str, Any],
    new_profile: dict[str, Any],
    *,
    target_repo: pathlib.Path | None = None,
    profile_path: pathlib.Path | None = None,
    github_repo: str = "",
    enable_github_wif: bool | None = None,
    enable_scheduled_janitor: bool | None = None,
    runtime: str | None = None,
) -> dict[str, Any]:
    """Computes incremental Terraform tfvars and SecOps deltas when onboarding onto an existing Hub."""
    hub_p = lz_val(landing_zone, "hub_project_id")
    inf_p = lz_val(landing_zone, "inference_project_id")
    sbx_p = lz_val(landing_zone, "sandbox_project_id")
    plan = generate_prereqs_plan(
        repo_root,
        new_profile,
        hub_project_id=hub_p,
        inference_project_id=inf_p,
        sandbox_project_id=sbx_p,
        github_repo=github_repo,
        target_repo=target_repo,
        runtime=runtime,
        enable_scheduled_janitor=enable_scheduled_janitor,
        enable_github_wif=enable_github_wif,
        landing_zone=landing_zone,
        strict_project_ids=False,
    )
    req = plan["stage01_toggles"]
    ident = plan["identity"]
    ci_gate_delta = resolve_effective_ci_gate(target_repo, new_profile)

    has_sandbox = bool(sbx_p)
    has_adk = bool(lz_val(landing_zone, "adk_runtime_sa_email"))
    has_sandbox_ar = bool(lz_val(landing_zone, "sandbox_artifact_registry_url"))
    gecx_en = lz_bool(landing_zone, "gecx_sandbox_roles_enabled")
    adk_en = lz_bool(landing_zone, "adk_sandbox_roles_enabled")
    gen_en = lz_bool(landing_zone, "generic_sandbox_roles_enabled")
    has_wif = bool(lz_val(landing_zone, "github_wif_provider_name"))
    has_dw = bool(lz_val(landing_zone, "delta_watcher_sa_email"))
    has_janitor = bool(lz_bool(landing_zone, "scheduled_janitor_enabled"))

    checks: list[dict[str, Any]] = []
    missing_caps: list[str] = []
    tfvars_lines: list[str] = []
    secops_items: list[str] = []

    if req["enable_sandbox_project"] and not has_sandbox:
        missing_caps.append("sandbox_project")
        tfvars_lines.extend(["enable_sandbox_project = true", 'sandbox_project_id     = "<NEW_SANDBOX_PROJECT_ID>"'])
        secops_items.append("Provision a disposable Sandbox project and run Stage 01 with enable_sandbox_project = true.")
        checks.append(make_check("delta_sandbox_project", "warn", "Shared Hub has no Sandbox project, but the new factory requires sandbox-direct."))

    if req["enable_gecx_sandbox_roles"]:
        if gecx_en is False or (gecx_en is None and not has_sandbox):
            missing_caps.append("gecx_sandbox_roles")
            tfvars_lines.append('# Add "gecx" to Stage 01 packs = [...]')
            secops_items.append("Enable CES/TTS APIs and provision gecxSandbox* custom roles on Sandbox.")
            checks.append(make_check("delta_gecx_sandbox_roles", "warn", "Landing Zone lacks GECX Sandbox roles (`gecx_sandbox_roles_enabled=false`)."))
        elif gecx_en is None and has_sandbox:
            checks.append(make_check("delta_gecx_sandbox_roles", "warn", 'Confirm "gecx" is included in Stage 01 packs on this shared Hub (legacy outputs lack `gecx_sandbox_roles_enabled`).'))

    if req["enable_adk_sandbox_roles"] and (adk_en is False or (adk_en is None and not has_adk)):
        missing_caps.append("adk_sandbox_roles")
        tfvars_lines.append('# Add "adk" to Stage 01 packs = [...]')
        secops_items.append("Enable ADK/Gemini Enterprise APIs and provision adk_runtime + adkSandboxDeployer and predefined ADK roles on Sandbox.")
        checks.append(make_check("delta_adk_sandbox_roles", "warn", "Landing Zone lacks ADK Sandbox roles."))

    if req["enable_generic_sandbox_roles"]:
        if gen_en is False or (gen_en is None and not has_sandbox_ar and not has_adk):
            missing_caps.append("generic_sandbox_roles")
            tfvars_lines.append('# Add "generic" to Stage 01 packs = [...]')
            secops_items.append("Provision Generic Cloud Run predefined roles and sandbox_builder SA on Sandbox.")
            checks.append(make_check("delta_generic_sandbox_roles", "warn", "Landing Zone lacks Generic Cloud Run Sandbox roles."))
        elif gen_en is None and has_adk:
            checks.append(make_check("delta_generic_sandbox_roles", "warn", 'Confirm "generic" is included in Stage 01 packs if this shared ADK Hub omitted Generic Cloud Run Sandbox roles.'))

    if req["enable_github_wif"] and not ident.get("wif_pool_preserved_only"):
        repo_slug = github_repo
        if not repo_slug and target_repo and target_repo.is_dir():
            repo_slug = parse_github_slug(read_git_origin_url(target_repo.resolve()))
        if not has_wif:
            missing_caps.append("github_wif")
            tfvars_lines.extend(["enable_github_wif = true", f'github_repositories = ["{repo_slug or "<OWNER/REPO>"}"]'])
            secops_items.append(f"Enable GitHub Actions WIF for repository `{repo_slug or '<OWNER/REPO>'}`.")
            checks.append(make_check("delta_github_wif", "warn", "Shared Hub has no WIF pool because enable_github_wif = true was not applied."))
        elif repo_slug:
            tfvars_lines.append(f'# Ensure "{repo_slug}" is appended to github_repositories in Stage 01 tfvars')
            checks.append(make_check("delta_github_wif_repo", "warn", f"Verify '{repo_slug}' is included in Stage 01 var.github_repositories on the shared Hub WIF pool."))
    if ci_gate_delta.get("inv07_manual_wiring_required"):
        src_gate = str(ci_gate_delta.get("manual_verdict_gate_source") or "")
        checks.append(
            make_check(
                "delta_inv07_manual_wiring",
                "warn",
                f"INV-07 Verdict Gate is inactive on this brownfield '{ident['pack']}' repository. "
                f"Copy '{src_gate}' into .github/workflows/ or set git_flow.ci_gate=verdict-gate.",
            )
        )
    checks.extend(
        check_github_control_plane(
            target_repo=target_repo,
            profile=new_profile,
            ci_gate_plan=ci_gate_delta,
            github_repo=github_repo,
        )
    )

    if req["enable_delta_watcher"] and not has_dw:
        missing_caps.append("delta_watcher")
        tfvars_lines.append("enable_delta_watcher = true")
        secops_items.append("Enable External Delta Watcher SAs/bucket (Stage 01) and Cloud Run v2 Job + Scheduler (Stage 02).")
        checks.append(make_check("delta_external_watcher", "warn", "Factory enables intake, but Landing Zone lacks Delta Watcher outputs."))
    elif req["enable_delta_watcher"] and has_dw:
        secops_items.append(
            "Shared Hub already has a Stage 01 External Delta Watcher SA and bucket. "
            "If running 2+ intake factories on this Hub, use Stage 02 var.delta_watchers (for_each) with per-project cursors and distinct non-empty ASCII scope_label values for same-repo siblings (keep enable_delta_watcher = true in Stage 01)."
        )
        checks.append(
            make_check(
                "delta_external_watcher_singleton",
                "warn",
                "Shared Hub already has Stage 01 External Delta Watcher infrastructure. "
                "If Stage 02 still uses singleton enable_delta_watcher = true, migrate to var.delta_watchers (for_each) with isolated state_object paths instead of overwriting the existing target.",
            )
        )

    if req["enable_scheduled_janitor"] and not has_janitor:
        missing_caps.append("scheduled_janitor")
        tfvars_lines.append("enable_scheduled_janitor = true")
        secops_items.append("Enable Scheduled Out-of-Band Sandbox Janitor Cloud Run Job + Scheduler (ADR-021).")
        checks.append(make_check("delta_scheduled_janitor", "warn", "Landing Zone lacks scheduled janitor invoker SA."))

    if (plan.get("finops_and_licensing") or {}).get("model_garden_partner_opt_in"):
        secops_items.append(f"Verify partner models and constraints/vertexai.allowedModels on inference project `{inf_p}`.")
        checks.append(make_check("delta_cross_vendor", "warn", f"New factory requests cross-vendor Claude on `{inf_p}`. Verify Model Garden opt-in and vertexai.allowedModels."))

    collisions, _, parse_warns = _detect_sibling_collisions(target_repo, new_profile, profile_path=profile_path)
    for warn_msg in parse_warns:
        checks.append(make_check("delta_sibling_config", "warn", warn_msg))
    if collisions:
        checks.append(make_check("delta_prefix_collision", "fail", "; ".join(collisions)))
    else:
        checks.append(make_check("delta_prefix_collision", "pass", "No slug, agent_prefix, or harness_config_prefix collision detected."))

    secops_md = "\n".join([
        f"# Shared-Hub Capability Delta ({ident['slug']})",
        "",
        f"- **Missing Capabilities:** {', '.join(missing_caps) if missing_caps else 'none (Stage 01 IAM already sufficient)'}",
        *(f"- {item}" for item in secops_items),
        "",
        "## Incremental Stage 01 `tfvars` Diff",
        "```hcl",
        *(tfvars_lines or ["# No Stage 01 variable changes required."]),
        "```",
    ]) + "\n"

    return {
        "has_delta": bool(missing_caps or collisions),
        "missing_capabilities": missing_caps,
        "collisions": collisions,
        "checks": checks,
        "incremental_tfvars": "\n".join(tfvars_lines) + ("\n" if tfvars_lines else ""),
        "secops_delta_markdown": secops_md,
    }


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
                    detail = "Remote Hub is healthy. Local workstation Docker is unavailable because remote broker runs containers."
                    # Surface paused schedules or other platformHealth warnings instead of hiding them (Q10-F11).
                    plat_warns = platform_health_warnings(parsed)
                    if plat_warns:
                        detail = f"{detail} Platform warnings: {' | '.join(plat_warns[:5])}"
                    checks.append(make_check("scion_native_doctor", "warn", detail))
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
    runtime: str | None = None, create_custom_vpc: bool = True,
    existing_inference_predict_role_id: str = "",
    enable_delta_watcher: bool | None = None,
    enable_scheduled_janitor: bool | None = None,
    enable_github_wif: bool | None = None, enable_iap_proxy: bool | None = None,
    github_repo: str = "", gcloud_config: str = "", scion_bin: str = "",
    run_fn: RunFn = default_run, http_post_fn: HttpPostFn | None = None, http_get_fn: HttpGetFn | None = None,
    sign_fn: SignFn | None = None, github_get_fn: GithubGetFn | None = None, github_token: str | None = None,
) -> dict[str, Any]:
    """Executes customer factory diagnostics in `pre-hub`, `post-hub`, `delta`, or `local` mode."""
    checks: list[dict[str, Any]] = []
    profile, eff_prof_path, prof_errs = _load_profile_safely(profile_path, target_repo, config_name)
    checks.extend(prof_errs)

    landing_zone, lz_errs = _load_json_input(landing_zone_path, "landing_zone_input", "Landing Zone")
    checks.extend(lz_errs)
    stage02_outputs, s02_errs = _load_json_input(stage02_outputs_path, "stage02_outputs_input", "Stage 02 outputs")
    checks.extend(s02_errs)

    # Derive project IDs from --landing-zone in pre-hub mode when explicit project flags are omitted (Q08-F1).
    eff_hub = hub_project or gcp_project or (lz_val(landing_zone, "hub_project_id") if landing_zone is not None else "")
    eff_inf = inference_project or (gcp_project if (gcp_project and not hub_project) else "") or (lz_val(landing_zone, "inference_project_id") if landing_zone is not None else "")
    eff_sbx = sandbox_project or (gcp_project if (gcp_project and not hub_project) else "") or (lz_val(landing_zone, "sandbox_project_id") if landing_zone is not None else "")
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
    s02_hub_public_url = lz_val(stage02_outputs, "hub_public_url") if stage02_outputs is not None else ""
    s02_hub_admin = lz_val(stage02_outputs, "hub_admin_sa_email") if stage02_outputs is not None else ""
    eff_hub_url = hub_url or ((s02_hub_public_url or s02_iap_uri) if (auth_mode == "iap-sa" and s02_iap_uri) else "")
    eff_hub_admin_sa = hub_admin_sa or s02_hub_admin or (lz_val(landing_zone, "hub_admin_sa_email") if landing_zone is not None else "")

    cli_hub_url = eff_hub_url
    iap_auth_failed = False
    scion_run_fn = run_fn

    if auth_mode not in ("token", "iap-sa"):
        checks.append(make_check("post_hub_auth_mode", "fail", f"Invalid --auth-mode '{auth_mode}'. Expected 'token' or 'iap-sa'."))
        iap_auth_failed = True
    elif auth_mode == "iap-sa" and eff_hub_url:
        try:
            clean_hub = validate_https_hub_url(eff_hub_url)
            clean_sa = validate_service_account_email(eff_hub_admin_sa)
            cli_hub_url = clean_hub
            scion_run_fn = _make_iap_scion_run_fn(run_fn, clean_hub, clean_sa, gcloud_config)
            if resolved_mode != "post-hub" and run_fn is default_run and sign_fn is None and http_get_fn is None:
                checks.append(make_check("post_hub_iap_sa_auth", "pass", f"Configured SCION_TRANSPORT_TOKEN_CMD IAP auth for {clean_sa} targeting {clean_hub}."))
        except (ValueError, RuntimeError) as exc:
            checks.append(make_check("post_hub_iap_sa_auth", "fail", redact_secrets(str(exc))))
            iap_auth_failed = True

    skip_native = (resolved_mode in ("pre-hub", "post-hub", "delta") and not eff_hub_url) or iap_auth_failed
    skip_reason = "Skipped native scion doctor because --auth-mode iap-sa preflight failed." if iap_auth_failed else ""
    scion_checks, native_doctor = _check_scion_cli(repo_root, scion_bin, cli_hub_url, scion_run_fn, skip_native_doctor=skip_native, skip_reason=skip_reason)
    checks.extend(scion_checks)
    if auth_mode == "iap-sa" and eff_hub_url and not iap_auth_failed:
        src_chk = _iap_cli_auth_source_check(native_doctor, cli_hub_url)
        if src_chk is not None:
            checks.append(src_chk)

    tfvars_adjustments: list[str] = []
    shared_hub_delta: dict[str, Any] | None = None

    if resolved_mode == "pre-hub":
        if not has_projects:
            checks.append(make_check("mode_input", "fail", "pre-hub mode requires --hub-project, --inference-project, or --sandbox-project."))
        else:
            try:
                plan = generate_prereqs_plan(
                    repo_root,
                    profile,
                    runtime=runtime,
                    hub_project_id=eff_hub,
                    inference_project_id=eff_inf,
                    sandbox_project_id=eff_sbx,
                    create_custom_vpc=create_custom_vpc,
                    existing_inference_predict_role_id=existing_inference_predict_role_id,
                    enable_delta_watcher=enable_delta_watcher,
                    enable_scheduled_janitor=enable_scheduled_janitor,
                    github_repo=github_repo,
                    target_repo=target_repo,
                    enable_github_wif=enable_github_wif,
                    enable_iap_proxy=enable_iap_proxy,
                    strict_project_ids=False,
                ) if profile else None
                post_kw = {"http_post_fn": http_post_fn} if http_post_fn is not None else {}
                gcp_checks, tfvars_adjustments = check_pre_hub_readiness(
                    eff_hub,
                    eff_inf,
                    eff_sbx,
                    plan=plan,
                    create_custom_vpc=create_custom_vpc,
                    enable_delta_watcher=enable_delta_watcher,
                    existing_inference_predict_role_id=existing_inference_predict_role_id,
                    runtime=runtime,
                    gcloud_config=gcloud_config,
                    run_fn=run_fn,
                    **post_kw,
                )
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
                # Preserve legacy Stage 01 outputs lacking scheduled_janitor_enabled by passing False when omitted.
                lz_jan = lz_bool(landing_zone, "scheduled_janitor_enabled")
                eff_jan = bool(lz_jan) if lz_jan is not None else False
                eff_iap = enable_iap_proxy if enable_iap_proxy is not None else bool(s02_iap_uri)
                plan = generate_prereqs_plan(repo_root, profile, runtime=eff_rt, hub_project_id=lz_val(landing_zone, "hub_project_id"), inference_project_id=lz_val(landing_zone, "inference_project_id"), sandbox_project_id=lz_val(landing_zone, "sandbox_project_id"), enable_scheduled_janitor=eff_jan, enable_github_wif=enable_github_wif, enable_iap_proxy=eff_iap, github_repo=github_repo, target_repo=target_repo, strict_project_ids=False)
                ci_gate_post = resolve_effective_ci_gate(target_repo, profile)
                if ci_gate_post.get("inv07_manual_wiring_required"):
                    src_gate = str(ci_gate_post.get("manual_verdict_gate_source") or "")
                    checks.append(
                        make_check(
                            "post_hub_inv07_manual_wiring",
                            "warn",
                            f"INV-07 Verdict Gate is inactive on this brownfield '{profile.get('pack', '')}' repository. "
                            f"Copy '{src_gate}' into .github/workflows/ or set git_flow.ci_gate=verdict-gate.",
                        )
                    )
                checks.extend(
                    check_github_control_plane(
                        target_repo=target_repo,
                        profile=profile,
                        ci_gate_plan=ci_gate_post,
                        github_repo=github_repo,
                        github_token=github_token,
                        github_get_fn=github_get_fn,
                    )
                )
                http_kw: dict[str, Any] = {}
                if http_get_fn is not None:
                    http_kw["http_get_fn"] = http_get_fn
                if http_post_fn is not None:
                    http_kw["http_post_fn"] = http_post_fn
                checks.extend(
                    check_post_hub_readiness(
                        landing_zone,
                        plan,
                        gcloud_config=gcloud_config,
                        run_fn=run_fn,
                        explicit_github_wif=(enable_github_wif is True),
                        **http_kw,
                    )
                )
                checks.extend(
                    check_post_hub_delta_watchers(
                        stage02_outputs,
                        landing_zone,
                        profile=profile,
                        profile_path=eff_prof_path,
                        target_repo=target_repo,
                        gcloud_config=gcloud_config,
                        run_fn=run_fn,
                    )
                )
                if eff_hub_url and not iap_auth_failed:
                    resolved_scion = _resolve_scion_bin(scion_bin)
                    checks.extend(
                        check_hub_token_budgets_readiness(
                            resolved_scion,
                            eff_hub_url,
                            profile=profile,
                            target_repo=target_repo,
                            run_fn=scion_run_fn,
                            http_get_fn=http_get_fn,
                            auth_mode=auth_mode,
                            hub_admin_sa=eff_hub_admin_sa,
                            gcloud_config=gcloud_config,
                            sign_fn=sign_fn,
                            cli_hub_url=cli_hub_url,
                            native_doctor=native_doctor,
                            check_cli_auth_source=False,
                        )
                    )
                    checks.extend(
                        check_shared_hub_project_limit_clamps(
                            resolved_scion,
                            eff_hub_url,
                            profile=profile,
                            target_repo=target_repo,
                            run_fn=scion_run_fn,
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
                shared_hub_delta = compute_shared_hub_delta(
                    repo_root, landing_zone, profile or {"pack": "generic", "existing_hub": True},
                    target_repo=target_repo, profile_path=eff_prof_path, github_repo=github_repo,
                    enable_github_wif=enable_github_wif, enable_scheduled_janitor=enable_scheduled_janitor,
                    runtime=runtime,
                )
                checks.extend(shared_hub_delta["checks"])
            except ValueError as exc:
                checks.append(make_check("delta_input", "fail", str(exc)))

    statuses = {c["status"] for c in checks}
    overall = "fail" if "fail" in statuses else ("warn" if "warn" in statuses else "pass")
    result: dict[str, Any] = {
        "ok": overall != "fail",
        "status": overall,
        "mode": resolved_mode,
        "checks": _redact_nested_secrets(checks),
        "scion_doctor": _redact_nested_secrets(native_doctor),
    }
    if tfvars_adjustments:
        result["tfvars_adjustments"] = tfvars_adjustments
    if shared_hub_delta is not None:
        result["shared_hub_delta"] = shared_hub_delta
    return result


def _redact_nested_secrets(value: Any) -> Any:
    """Recursively scrubs bearer tokens, JWTs, and legacy loopback session prefixes from doctor JSON payloads (Q09-F1)."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redact_nested_secrets(item) for item in value]
    if isinstance(value, dict):
        return {k: _redact_nested_secrets(v) for k, v in value.items()}
    return value
