"""Post-Hub Scion native token budget diagnostics for `fde-factory doctor` (ADR-026, INV-25).

Verifies that `tokenomics.usage_ledger` and `tokenomics.token_budgets` experiments are enabled
on the target Hub and probes `/api/v1/admin/limits` for system-seeded project token limits
without leaking bearer tokens or hiding HTTP 403 denials (`INV-18`).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from scripts.lib.doctor_gcp import HttpGetFn, RunFn, make_check

REQUIRED_EXPERIMENTS = ("tokenomics.usage_ledger", "tokenomics.token_budgets")
REQUIRED_SEEDED_LIMITS = ("llm_tokens_per_project_day", "llm_tokens_per_project_month")


def _default_hub_get(url: str, token: str) -> tuple[int, dict[str, Any]]:
    """Sends a bounded GET request with a Hub bearer token and returns (status, body_dict)."""
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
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
        return 0, {"error": str(exc)}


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
) -> list[dict[str, Any]]:
    """Checks Hub tokenomics experiments and system-seeded token budget limits when --hub is set."""
    if not hub_url:
        return []
    checks: list[dict[str, Any]] = []
    if _uses_antigravity_with_deny(profile):
        checks.append(
            make_check(
                "post_hub_wk008_agy_unmeasured_policy",
                "warn",
                "WK-008: Antigravity on Scion v0.4.0 degrades Track 1 usage to calls_only until upstream agydecode accepts agy 1.5.20+. Set unmeasured_harness_policy to allow to avoid blocking Antigravity runs.",
            )
        )
    caps_active = _has_active_caps(profile)
    if scion_bin:
        rc, out, err = run_fn([scion_bin, "hub", "experiments", "list", "--format", "json", "--hub", hub_url])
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
            checks.append(make_check("post_hub_token_budget_experiments", "warn", f"Could not inspect Hub experiments (rc={rc}): {(err or out).strip()[:140]}"))

    token = os.environ.get("SCION_HUB_TOKEN", "").strip() if hub_token is None else hub_token.strip()
    if "\r" in token or "\n" in token:
        checks.append(make_check("post_hub_token_budget_limits", "fail", "SCION_HUB_TOKEN contains embedded CR/LF characters. Export a single-line token."))
        return checks
    if not token:
        checks.append(make_check("post_hub_token_budget_limits", "warn", "SCION_HUB_TOKEN unset. Export a token with quota:read scope to verify system-seeded token budget limits."))
        return checks

    getter = http_get_fn or _default_hub_get
    code, body = getter(f"{hub_url.rstrip('/')}/api/v1/admin/limits", token)
    if code == 200:
        raw_items = body.get("items") or body.get("limits") or []
        names = {str(it.get("name") or "") for it in raw_items if isinstance(it, dict)}
        missing = [n for n in REQUIRED_SEEDED_LIMITS if n not in names]
        if not missing:
            checks.append(make_check("post_hub_token_budget_limits", "pass", "System-seeded Hub limits llm_tokens_per_project_day and llm_tokens_per_project_month are present."))
        else:
            checks.append(make_check("post_hub_token_budget_limits", "fail" if caps_active else "warn", f"Missing system-seeded Hub token limit(s): {missing}. Verify tokenomics.token_budgets is enabled."))
    elif code == 403:
        checks.append(make_check("post_hub_token_budget_limits", "fail" if caps_active else "warn", "Hub returned HTTP 403 on GET /api/v1/admin/limits (caller requires quota:read scope, INV-18)."))
    elif code in (404, 501):
        checks.append(make_check("post_hub_token_budget_limits", "warn", f"Hub returned HTTP {code} on /api/v1/admin/limits. Upgrade Hub to Scion v0.4.0-preview.5+."))
    else:
        checks.append(make_check("post_hub_token_budget_limits", "warn", f"Could not probe /api/v1/admin/limits (HTTP {code})."))
    return checks


__all__ = ["REQUIRED_EXPERIMENTS", "REQUIRED_SEEDED_LIMITS", "check_hub_token_budgets_readiness"]
