"""Shared stdlib REST, metadata token, TTL guard, and PR-binding helpers for Sandbox Janitors.

Packaged into /opt/gcp-fde/janitor_common.py by core-gcp-fde/images/base.Dockerfile so all
pack Janitor scripts share one audited implementation without duplication (ADV-M1, ADV-M10, ADV-M13).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

RestFn = Callable[[str, str, str, str], tuple[int, dict[str, Any]]]
METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)


def parse_rfc3339(ts: str) -> dt.datetime:
    """Parses an RFC-3339 timestamp returned by Google Cloud APIs into an aware UTC datetime."""
    parsed = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def default_rest_call(method: str, url: str, token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
    """Executes an authenticated Google Cloud REST call without exposing bearer tokens in argv."""
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "x-goog-user-project": quota_project},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        return exc.code, {"error": exc.read().decode("utf-8", errors="replace")}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError, OSError) as exc:
        return 0, {"error": str(exc)}


def fetch_metadata_token(metadata_url: str = METADATA_TOKEN_URL) -> str:
    """Fetches a short-lived OAuth2 access token from the GCE/Cloud Run Metadata Server."""
    req = urllib.request.Request(metadata_url, headers={"Metadata-Flavor": "Google"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return str(payload.get("access_token") or "").strip()
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError, OSError):
        return ""


def resolve_janitor_token(
    env_keys: tuple[str, ...],
    *,
    use_metadata: bool = False,
    metadata_fn: Callable[[], str] = fetch_metadata_token,
) -> str:
    """Resolves a Janitor OAuth2 token from explicit env vars or opt-in Cloud Run metadata."""
    for env_key in env_keys:
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    if use_metadata or os.environ.get("CLOUD_RUN_JOB", "").strip():
        return metadata_fn()
    return ""


def list_paginated(
    base_url: str,
    items_key: str,
    token: str,
    quota_project: str,
    rest_fn: RestFn,
    max_pages: int = 50,
) -> tuple[bool, list[dict[str, Any]], str]:
    """Lists all pages of a Google Cloud REST collection using nextPageToken."""
    all_items: list[dict[str, Any]] = []
    page_token = ""
    for _ in range(max_pages):
        sep = "&" if "?" in base_url else "?"
        url = f"{base_url}{sep}pageToken={urllib.parse.quote(page_token)}" if page_token else base_url
        st, body = rest_fn("GET", url, token, quota_project)
        if st != 200:
            return False, all_items, f"GET {url} failed with HTTP {st}"
        all_items.extend(body.get(items_key, []) or [])
        page_token = str(body.get("nextPageToken") or "")
        if not page_token:
            return True, all_items, ""
    return True, all_items, ""


def normalize_project_resource(resource_name: str) -> str:
    """Normalizes projects/<id_or_number>/<tail> to <tail> so numeric aliases never bypass skip sets (ADV-M1)."""
    parts = resource_name.strip().split("/", 2)
    if len(parts) == 3 and parts[0] == "projects":
        return parts[2]
    return resource_name.strip()


def matches_pr_binding(
    *,
    display_name: str = "",
    labels: dict[str, Any] | None = None,
    expected_pr: int | None = None,
    expected_commit: str = "",
) -> tuple[bool, str]:
    """Verifies that a single-resource teardown target belongs to expected_pr and full expected_commit (ADV-M1, M1)."""
    if expected_pr is None:
        return True, ""
    lbls = labels if isinstance(labels, dict) else {}
    # Require the full commit SHA passed by the caller instead of a grindable 7-char prefix (M1).
    expected_sha = expected_commit.strip().lower()
    if lbls:
        pr_lbl = str(lbls.get("pr") or "").strip().lower()
        if pr_lbl != f"pr-{expected_pr}":
            return False, f"Resource label pr='{pr_lbl}' does not match expected pr-{expected_pr}."
        if expected_sha:
            c_lbl = str(lbls.get("commit") or "").strip().lower()
            if c_lbl != expected_sha:
                return False, f"Resource label commit='{c_lbl}' does not match expected {expected_sha}."
        return True, ""
    if not re.search(rf"\bPR-{expected_pr}(?!\d)", display_name):
        return False, f"Resource displayName '{display_name}' is not bound to PR-{expected_pr}."
    if expected_sha and expected_sha not in display_name.lower():
        return False, f"Resource displayName '{display_name}' is not bound to commit {expected_sha}."
    return True, ""


def validate_ttl_for_apply(ttl_hours: float, *, apply: bool, allow_zero_ttl: bool = False) -> str | None:
    """Rejects zero or negative TTL sweeps with --apply unless --allow-zero-ttl is explicitly set (ADV-M13)."""
    if apply and ttl_hours <= 0 and not allow_zero_ttl:
        return "Refusing --apply sweep with max_age_hours/ttl_hours <= 0 (pass --allow-zero-ttl explicitly to override)."
    return None
