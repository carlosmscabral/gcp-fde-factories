"""Post-Hub Scion native token budget diagnostics for `fde-factory doctor` (ADR-026, INV-25, Issue #53).

Verifies that `tokenomics.usage_ledger` and `tokenomics.token_budgets` experiments are enabled
on the target Hub and probes `/api/v1/admin/limits` for system-seeded project token limits
over either bearer token auth (`token`) or headless Cloud Run IAP SA auth (`iap-sa`)
without leaking tokens or hiding HTTP 403 denials (`INV-18`).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from scripts.lib.doctor_gcp import HttpGetFn, RunFn, make_check
from scripts.lib.iap_sa_auth import (
    IAPLoopbackProxy,
    SignFn,
    mint_iap_sa_jwt,
    redact_auth_secrets,
    validate_https_hub_url,
    validate_service_account_email,
)

REQUIRED_EXPERIMENTS = ("tokenomics.usage_ledger", "tokenomics.token_budgets")
REQUIRED_SEEDED_LIMITS = ("llm_tokens_per_project_day", "llm_tokens_per_project_month")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuses HTTP 3xx redirects so Authorization and Proxy-Authorization headers never leak cross-host (ADV-L5)."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> Any:
        return None


def _default_hub_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
    """Sends a bounded no-redirect GET request with explicit auth headers and returns (status, body_dict)."""
    opener = urllib.request.build_opener(_NoRedirectHandler)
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
        return 0, {"error": redact_auth_secrets(str(exc))}


def _has_active_caps(profile: dict[str, Any] | None) -> bool:
    """Returns True when the factory profile declares positive project token budget caps."""
    if not isinstance(profile, dict):
        return False
    tb = (profile.get("limits") or {}).get("token_budgets")
    if not isinstance(tb, dict):
        return False
    return int(tb.get("project_daily_tokens") or 0) > 0 or int(tb.get("project_monthly_tokens") or 0) > 0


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


def check_hub_token_budgets_readiness(
    scion_bin: str,
    hub_url: str,
    *,
    profile: dict[str, Any] | None = None,
    run_fn: RunFn,
    http_get_fn: HttpGetFn | None = None,
    hub_token: str | None = None,
    auth_mode: str = "token",
    hub_admin_sa: str = "",
    gcloud_config: str = "",
    sign_fn: SignFn | None = None,
    cli_hub_url: str = "",
) -> list[dict[str, Any]]:
    """Checks Hub tokenomics experiments and system-seeded token budget limits when --hub is set."""
    if not hub_url:
        return []
    checks: list[dict[str, Any]] = []
    if auth_mode not in ("token", "iap-sa"):
        checks.append(make_check("post_hub_auth_mode", "fail", f"Invalid --auth-mode '{auth_mode}'. Expected 'token' or 'iap-sa'."))
        return checks

    if _uses_antigravity_with_deny(profile):
        checks.append(
            make_check(
                "post_hub_wk008_agy_unmeasured_policy",
                "warn",
                "WK-008: Antigravity on Scion v0.4.0 degrades Track 1 usage to calls_only until upstream agydecode accepts agy 1.5.20+. Set unmeasured_harness_policy to allow to avoid blocking Antigravity runs.",
            )
        )

    caps_active = _has_active_caps(profile)
    iap_jwt = ""
    effective_cli_hub = cli_hub_url or hub_url
    use_loopback_rest = bool(
        auth_mode == "iap-sa"
        and http_get_fn is None
        and cli_hub_url.startswith("http://127.0.0.1:")
    )
    proxy: IAPLoopbackProxy | None = None

    if auth_mode == "iap-sa" and not use_loopback_rest:
        try:
            clean_hub = validate_https_hub_url(hub_url)
            clean_sa = validate_service_account_email(hub_admin_sa)
            iap_jwt, _ = mint_iap_sa_jwt(clean_hub, clean_sa, gcloud_config=gcloud_config, sign_fn=sign_fn)
        except (ValueError, RuntimeError) as exc:
            checks.append(make_check("post_hub_iap_sa_auth", "fail", redact_auth_secrets(str(exc))))
            return checks
        checks.append(make_check("post_hub_iap_sa_auth", "pass", f"Minted short-lived IAP JWT for {clean_sa} targeting {clean_hub}."))
        # Start a loopback forwarder only when invoking real scion CLI without an already-bound cli_hub_url.
        if scion_bin and not cli_hub_url and sign_fn is None and http_get_fn is None:
            proxy = IAPLoopbackProxy(clean_hub, clean_sa, gcloud_config=gcloud_config)
            effective_cli_hub = proxy.start()
            use_loopback_rest = True

    try:
        if scion_bin:
            rc, out, err = run_fn([scion_bin, "hub", "experiments", "list", "--format", "json", "--hub", effective_cli_hub])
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
                checks.append(make_check("post_hub_token_budget_experiments", "warn", f"Could not inspect Hub experiments (rc={rc}): {redact_auth_secrets((err or out).strip())[:140]}"))

        rest_base = effective_cli_hub.rstrip("/") if use_loopback_rest else hub_url.rstrip("/")
        limits_url = f"{rest_base}/api/v1/admin/limits"
        getter = http_get_fn or _default_hub_get
        if auth_mode == "iap-sa":
            iap_headers = {"Accept": "application/json"} if use_loopback_rest else {"Proxy-Authorization": f"Bearer {iap_jwt}", "Accept": "application/json"}
            # Verify hub_admin_sa holds Hub admin role (catches Day-2 upgraded VMs missing admin_emails, ADV-M2 / Q07-F3).
            me_url = f"{rest_base}/api/v1/auth/me"
            me_code, me_body = getter(me_url, iap_headers)
            if me_code == 200:
                user_obj = me_body.get("user") if isinstance(me_body.get("user"), dict) else me_body
                role = str((user_obj or {}).get("role") or "").strip().lower()
                if role == "admin":
                    checks.append(make_check("post_hub_iap_admin_role", "pass", "Headless IAP SA authenticated with Hub role='admin' via /api/v1/auth/me."))
                elif role:
                    checks.append(make_check("post_hub_iap_admin_role", "fail", f"Headless IAP SA authenticated as role='{role}', expected 'admin'. If enable_iap_proxy changed Day-2, back up the Hub and let Stage 02 terraform apply replace the VM (B-11), then re-run Stage 03 apply; if only admin_emails drifted, run platform-init --stage02-outputs (ADV-M2)."))
                else:
                    checks.append(make_check("post_hub_iap_admin_role", "warn", "GET /api/v1/auth/me returned HTTP 200 without a role field (ADV-R2)."))
            elif me_code in (401, 403):
                checks.append(make_check("post_hub_iap_admin_role", "fail", f"Hub rejected headless IAP SA on GET /api/v1/auth/me (HTTP {me_code}). Verify roles/iap.httpsResourceAccessor and server.hub.admin_emails."))
            elif 300 <= me_code < 400:
                checks.append(make_check("post_hub_iap_admin_role", "fail", f"Refused HTTP {me_code} redirect on GET /api/v1/auth/me (credential redirect blocked, ADV-L5)."))
            else:
                checks.append(make_check("post_hub_iap_admin_role", "warn", f"Could not confirm headless IAP SA admin role via GET /api/v1/auth/me (HTTP {me_code}, ADV-R2)."))
            code, body = getter(limits_url, iap_headers)
        else:
            token = os.environ.get("SCION_HUB_TOKEN", "").strip() if hub_token is None else hub_token.strip()
            if "\r" in token or "\n" in token:
                checks.append(make_check("post_hub_token_budget_limits", "fail", "SCION_HUB_TOKEN contains embedded CR/LF characters. Export a single-line token."))
                return checks
            if not token:
                checks.append(make_check("post_hub_token_budget_limits", "warn", "SCION_HUB_TOKEN unset. Export a token with quota:read scope or pass --auth-mode iap-sa to verify system-seeded token budget limits."))
                return checks
            code, body = getter(limits_url, {"Authorization": f"Bearer {token}", "Accept": "application/json"})

        if code == 200:
            raw_items = body.get("items") or body.get("limits") or []
            names = {str(it.get("name") or "") for it in raw_items if isinstance(it, dict)}
            missing = [n for n in REQUIRED_SEEDED_LIMITS if n not in names]
            if not missing:
                checks.append(make_check("post_hub_token_budget_limits", "pass", "System-seeded Hub limits llm_tokens_per_project_day and llm_tokens_per_project_month are present."))
            else:
                checks.append(make_check("post_hub_token_budget_limits", "fail" if caps_active else "warn", f"Missing system-seeded Hub token limit(s): {missing}. Verify tokenomics.token_budgets is enabled."))
        elif 300 <= code < 400:
            checks.append(make_check("post_hub_token_budget_limits", "warn", f"Refused HTTP {code} redirect on /api/v1/admin/limits so auth credentials are never sent cross-host (ADV-L5)."))
        elif code == 403:
            checks.append(make_check("post_hub_token_budget_limits", "fail" if caps_active else "warn", "Hub returned HTTP 403 on GET /api/v1/admin/limits (caller requires quota:read scope, INV-18)."))
        elif code in (404, 501):
            checks.append(make_check("post_hub_token_budget_limits", "warn", f"Hub returned HTTP {code} on /api/v1/admin/limits. Upgrade Hub to Scion v0.4.0+."))
        else:
            checks.append(make_check("post_hub_token_budget_limits", "warn", f"Could not probe /api/v1/admin/limits (HTTP {code})."))
        return checks
    finally:
        if proxy is not None:
            proxy.stop()


__all__ = ["REQUIRED_EXPERIMENTS", "REQUIRED_SEEDED_LIMITS", "check_hub_token_budgets_readiness"]
