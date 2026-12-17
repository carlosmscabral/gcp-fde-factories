#!/usr/bin/env python3
"""Hourly and CI teardown Sandbox Janitor for packs/gecx (Contract 4, INV-08, ADR-021).

Deletes expired or PR-verified '[CI]' CES apps via direct authenticated REST calls under the
7-permission gecxSandboxJanitor SA, sharing HTTP, metadata, and TTL guards via janitor_common.py.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import re
import sys
from typing import Any

_PARENTS = pathlib.Path(__file__).resolve().parents
for _cand in (
    pathlib.Path("/opt/gcp-fde"),
    *([_PARENTS[3] / "core-gcp-fde" / "scripts"] if len(_PARENTS) > 3 else []),
):
    if (_cand / "janitor_common.py").is_file() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))
        break

# Keep module alias exposed so unit tests can patch janitor_common helpers after dynamic import.
import janitor_common as _jc  # noqa: E402, F401
from janitor_common import (  # noqa: E402
    RestFn,
    default_rest_call,
    fetch_metadata_token,
    list_paginated,
    matches_pr_binding,
    parse_rfc3339,
    resolve_janitor_token,
    validate_ttl_for_apply,
)

SAFE_CES_APP_RE = re.compile(r"^projects/[A-Za-z0-9._-]+/locations/[a-z0-9-]+/apps/[A-Za-z0-9._-]+\Z")


def select_expired_ci_apps(
    apps: list[dict[str, Any]], now_utc: dt.datetime, max_age_hours: float = 4.0, prefix: str = "[CI]"
) -> list[dict[str, Any]]:
    """Selects ephemeral apps matching prefix whose createTime exceeds max_age_hours."""
    cutoff = now_utc - dt.timedelta(hours=max_age_hours)
    expired: list[dict[str, Any]] = []
    for app in apps:
        display_name = str(app.get("displayName", ""))
        create_time = str(app.get("createTime", ""))
        if not display_name.startswith(prefix) or not create_time:
            continue
        try:
            if parse_rfc3339(create_time) <= cutoff:
                expired.append(app)
        except ValueError:
            continue
    return expired


def delete_verified_ci_app(
    app_resource: str,
    sandbox_project: str,
    token: str,
    *,
    apply: bool = False,
    sandbox_project_number: str = "",
    expected_pr: int | None = None,
    expected_commit: str = "",
    prefix: str = "[CI]",
    rest_fn: RestFn = default_rest_call,
) -> tuple[int, dict[str, Any]]:
    """Deletes one CES app strictly after verifying path regex, project, [CI] prefix, and PR binding (ADV-M1)."""
    if not SAFE_CES_APP_RE.fullmatch(app_resource) or ".." in app_resource:
        return 1, {"ok": False, "error": f"Rejected unsafe CES app resource path: '{app_resource}'."}
    allowed = {p for p in (sandbox_project.strip(), sandbox_project_number.strip()) if p}
    if app_resource.split("/")[1] not in allowed:
        return 1, {"ok": False, "error": f"CES app project '{app_resource.split('/')[1]}' != Sandbox '{sandbox_project}'."}
    url = f"https://ces.googleapis.com/v1beta/{app_resource}"
    st, body = rest_fn("GET", url, token, sandbox_project)
    if st == 404:
        return 0, {"ok": True, "deleted": [], "note": "already_deleted"}
    if st != 200:
        return 1, {"ok": False, "error": f"GET {url} failed with HTTP {st}."}
    dn = str(body.get("displayName") or "")
    if not dn.startswith(prefix):
        return 1, {"ok": False, "error": f"Refused to delete non-[CI] CES app '{dn}' ({app_resource})."}
    ok_pr, pr_err = matches_pr_binding(display_name=dn, expected_pr=expected_pr, expected_commit=expected_commit)
    if not ok_pr:
        return 1, {"ok": False, "error": pr_err}
    if not apply:
        return 0, {"ok": True, "dry_run": True, "deleted": [app_resource]}
    del_st, _ = rest_fn("DELETE", f"{url}?force=true", token, sandbox_project)
    if 200 <= del_st < 300 or del_st == 404:
        return 0, {"ok": True, "deleted": [app_resource]}
    return 1, {"ok": False, "error": f"DELETE {url}?force=true failed with HTTP {del_st}."}


def run_janitor(
    sandbox_project: str,
    location: str,
    token: str,
    *,
    max_age_hours: float = 4.0,
    apply: bool = False,
    allow_zero_ttl: bool = False,
    now_utc: dt.datetime | None = None,
    rest_fn: RestFn = default_rest_call,
) -> tuple[int, dict[str, Any]]:
    """Paginates CES apps and deletes expired [CI] apps via REST, returning non-zero on any failure."""
    ttl_err = validate_ttl_for_apply(max_age_hours, apply=apply, allow_zero_ttl=allow_zero_ttl)
    if ttl_err:
        return 2, {"ok": False, "expired_found": [], "deleted": [], "failures": [ttl_err], "dry_run": not apply}
    base_url = f"https://ces.googleapis.com/v1beta/projects/{sandbox_project}/locations/{location}/apps"
    ok, apps, err = list_paginated(base_url, "apps", token, sandbox_project, rest_fn)
    if not ok:
        return 1, {"ok": False, "expired_found": [], "deleted": [], "failures": [err], "dry_run": not apply}
    expired = select_expired_ci_apps(apps, now_utc or dt.datetime.now(dt.timezone.utc), max_age_hours)
    found = [str(a.get("name") or "") for a in expired if a.get("name")]
    deleted: list[str] = []
    failures: list[str] = []
    if apply:
        for name in found:
            st, _ = rest_fn("DELETE", f"https://ces.googleapis.com/v1beta/{name}?force=true", token, sandbox_project)
            if 200 <= st < 300 or st == 404:
                deleted.append(name)
            else:
                failures.append(f"DELETE {name} failed with HTTP {st}")
    report = {"ok": not failures, "expired_found": sorted(found), "deleted": sorted(deleted), "failures": failures, "dry_run": not apply}
    return (0 if not failures else 1), report


def _resolve_token(*, use_metadata: bool = False) -> str:
    """Resolves the GECX Janitor OAuth2 token from env vars or opt-in Cloud Run metadata."""
    return resolve_janitor_token(("GECX_JANITOR_OAUTH_TOKEN", "JANITOR_TOKEN"), use_metadata=use_metadata, metadata_fn=fetch_metadata_token)


def main(argv: list[str] | None = None) -> int:
    """Lists CES apps in Sandbox and deletes expired or explicitly verified [CI] apps."""
    parser = argparse.ArgumentParser(description="Delete expired or verified [CI] ephemeral CES apps.")
    parser.add_argument("--sandbox-project", required=True)
    parser.add_argument("--sandbox-project-number", default="")
    parser.add_argument("--location", default="us")
    parser.add_argument("--max-age-hours", type=float, default=4.0)
    parser.add_argument("--allow-zero-ttl", action="store_true", help="Explicit override permitting --max-age-hours <= 0 with --apply.")
    parser.add_argument("--app-resource", default="", help="Optional single CES app resource path to verify and delete.")
    parser.add_argument("--expected-pr", type=int, default=None, help="Bind single-resource deletion strictly to PR-<N>.")
    parser.add_argument("--expected-commit", default="", help="Optional 7+ char commit SHA binding for single-resource deletion.")
    parser.add_argument("--use-metadata-token", action="store_true", help="Fetch ADC token from GCE/Cloud Run metadata server.")
    parser.add_argument("--apply", action="store_true", help="Execute DELETE calls (default is dry-run).")
    parser.add_argument("--dry-run", action="store_true", help="Force dry-run mode (overrides --apply).")
    args = parser.parse_args(argv)

    token = _resolve_token(use_metadata=args.use_metadata_token)
    if not token:
        print("GECX_JANITOR_OAUTH_TOKEN, JANITOR_TOKEN, or --use-metadata-token is required.", file=sys.stderr)
        return 2

    do_apply = bool(args.apply and not args.dry_run)
    if args.app_resource:
        rc, report = delete_verified_ci_app(
            args.app_resource,
            args.sandbox_project,
            token,
            apply=do_apply,
            sandbox_project_number=args.sandbox_project_number,
            expected_pr=args.expected_pr,
            expected_commit=args.expected_commit,
        )
    else:
        rc, report = run_janitor(
            args.sandbox_project,
            args.location,
            token,
            max_age_hours=args.max_age_hours,
            apply=do_apply,
            allow_zero_ttl=args.allow_zero_ttl,
        )
    print(json.dumps(report, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
