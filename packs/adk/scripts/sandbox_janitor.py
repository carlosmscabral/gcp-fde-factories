#!/usr/bin/env python3
"""Hourly and CI teardown Sandbox Janitor for packs/adk (ReasoningEngines, Cloud Run, and GE agents).

Runs exclusively under the dedicated Janitor SA (never registered on Scion Hub).
Normalizes project ID vs numeric aliases on --skip-ge-agent (ADV-M1), enforces PR binding on
single-resource deletion, and delegates HTTP/metadata/TTL guards to janitor_common.py (ADV-M10).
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
    normalize_project_resource,
    parse_rfc3339,
    resolve_janitor_token,
    validate_ttl_for_apply,
)

SAFE_RE_PATH_RE = re.compile(r"^projects/[A-Za-z0-9._-]+/locations/[a-z0-9-]+/reasoningEngines/[A-Za-z0-9._-]+\Z")
SAFE_RUN_PATH_RE = re.compile(r"^projects/[A-Za-z0-9._-]+/locations/[a-z0-9-]+/services/[a-z0-9-]+\Z")
SAFE_GE_PATH_RE = re.compile(
    r"^projects/[A-Za-z0-9._-]+/locations/(?:global|us|eu)/collections/default_collection/"
    r"engines/[A-Za-z0-9._-]+/assistants/[A-Za-z0-9._-]+/agents/[A-Za-z0-9._-]+\Z"
)


def _norm_skip_set(skip_resources: set[str] | None) -> set[str]:
    """Normalizes skip_resources across project ID and numeric project number forms (ADV-M1)."""
    return {normalize_project_resource(s) for s in (skip_resources or set()) if s.strip()}


def select_expired_ci_resources(
    resources: list[dict[str, Any]],
    now_utc: dt.datetime,
    max_age_hours: float = 4.0,
    skip_resources: set[str] | None = None,
) -> list[str]:
    """Filters `[CI]`-prefixed ReasoningEngines or GE agents older than max_age_hours."""
    expired: list[str] = []
    skipped = _norm_skip_set(skip_resources)
    cutoff = now_utc - dt.timedelta(hours=max_age_hours)
    for item in resources:
        display = str(item.get("displayName") or "")
        name = str(item.get("name") or "")
        ts_raw = str(item.get("updateTime") or item.get("createTime") or "")
        if not (display.startswith("[CI]") and name and ts_raw) or normalize_project_resource(name) in skipped:
            continue
        try:
            if parse_rfc3339(ts_raw) <= cutoff:
                expired.append(name)
        except ValueError:
            continue
    return sorted(expired)


def select_expired_ci_cloud_run_services(
    services: list[dict[str, Any]], now_utc: dt.datetime, max_age_hours: float = 4.0
) -> list[str]:
    """Filters Cloud Run v2 services labeled factory_ci=true older than max_age_hours (HC-06 F1)."""
    expired: list[str] = []
    cutoff = now_utc - dt.timedelta(hours=max_age_hours)
    for item in services:
        labels = item.get("labels") if isinstance(item.get("labels"), dict) else {}
        name = str(item.get("name") or "")
        ts_raw = str(item.get("createTime") or item.get("updateTime") or "")
        if not (str(labels.get("factory_ci", "")).lower() == "true" and name and ts_raw):
            continue
        try:
            if parse_rfc3339(ts_raw) <= cutoff:
                expired.append(name)
        except ValueError:
            continue
    return sorted(expired)


def run_janitor(
    project: str,
    regions: list[str],
    token: str,
    max_age_hours: float = 4.0,
    apply: bool = False,
    allow_zero_ttl: bool = False,
    ge_app: str = "",
    ge_location: str = "global",
    ge_assistant: str = "default_assistant",
    skip_resources: set[str] | None = None,
    now_utc: dt.datetime | None = None,
    rest_fn: RestFn = default_rest_call,
) -> tuple[int, dict[str, Any]]:
    """Sweeps expired [CI] ReasoningEngines, Cloud Run services, and optional Gemini Enterprise agents."""
    ttl_err = validate_ttl_for_apply(max_age_hours, apply=apply, allow_zero_ttl=allow_zero_ttl)
    if ttl_err:
        return 2, {"expired_found": [], "deleted": [], "failures": [ttl_err], "dry_run": not apply}
    ref_now = now_utc or dt.datetime.now(dt.timezone.utc)
    found: list[str] = []
    deleted: list[str] = []
    failures: list[str] = []

    for region in regions:
        base = f"https://{region}-aiplatform.googleapis.com/v1beta1"
        ok, engines, err = list_paginated(
            f"{base}/projects/{project}/locations/{region}/reasoningEngines", "reasoningEngines", token, project, rest_fn
        )
        if not ok:
            failures.append(err)
        else:
            expired = select_expired_ci_resources(engines, ref_now, max_age_hours)
            found.extend(expired)
            if apply:
                for name in expired:
                    st, _ = rest_fn("DELETE", f"{base}/{name}?force=true", token, project)
                    (deleted if 200 <= st < 300 or st == 404 else failures).append(
                        name if 200 <= st < 300 or st == 404 else f"DELETE {name} failed with HTTP {st}"
                    )

        cr_base = "https://run.googleapis.com/v2"
        ok_cr, cr_services, err_cr = list_paginated(
            f"{cr_base}/projects/{project}/locations/{region}/services", "services", token, project, rest_fn
        )
        if not ok_cr:
            failures.append(err_cr)
        else:
            expired_cr = select_expired_ci_cloud_run_services(cr_services, ref_now, max_age_hours)
            found.extend(expired_cr)
            if apply:
                for name in expired_cr:
                    st, _ = rest_fn("DELETE", f"{cr_base}/{name}", token, project)
                    (deleted if 200 <= st < 300 or st == 404 else failures).append(
                        name if 200 <= st < 300 or st == 404 else f"DELETE {name} failed with HTTP {st}"
                    )

    if ge_app:
        prefix = "" if ge_location == "global" else f"{ge_location}-"
        ge_base = f"https://{prefix}discoveryengine.googleapis.com/v1alpha"
        ge_url = f"{ge_base}/projects/{project}/locations/{ge_location}/collections/default_collection/engines/{ge_app}/assistants/{ge_assistant}/agents"
        ok, agents, err = list_paginated(ge_url, "agents", token, project, rest_fn)
        if not ok:
            failures.append(err)
        else:
            expired_ge = select_expired_ci_resources(agents, ref_now, max_age_hours, skip_resources=skip_resources)
            found.extend(expired_ge)
            if apply:
                for name in expired_ge:
                    st, _ = rest_fn("DELETE", f"{ge_base}/{name}", token, project)
                    (deleted if 200 <= st < 300 or st == 404 else failures).append(
                        name if 200 <= st < 300 or st == 404 else f"DELETE {name} failed with HTTP {st}"
                    )

    return (0 if not failures else 1), {
        "expired_found": sorted(found),
        "deleted": sorted(deleted),
        "failures": failures,
        "dry_run": not apply,
    }


def delete_verified_ci_resource(
    resource_name: str,
    project: str,
    token: str,
    *,
    apply: bool = False,
    project_number: str = "",
    expected_pr: int | None = None,
    expected_commit: str = "",
    skip_resources: set[str] | None = None,
    rest_fn: RestFn = default_rest_call,
) -> tuple[int, dict[str, Any]]:
    """Deletes one ADK ReasoningEngine, Cloud Run service, or GE agent after path, project, CI, and PR verification."""
    if not resource_name or ".." in resource_name:
        return 1, {"ok": False, "error": f"Rejected unsafe resource path: '{resource_name}'."}
    if normalize_project_resource(resource_name) in _norm_skip_set(skip_resources):
        return 0, {"ok": True, "deleted": [], "note": "skipped_reused_resource"}

    allowed_projects = {p for p in (project.strip(), project_number.strip()) if p}
    parts = resource_name.split("/")
    if len(parts) < 4 or parts[1] not in allowed_projects:
        return 1, {"ok": False, "error": f"Resource project '{parts[1] if len(parts) > 1 else ''}' != Sandbox '{project}'."}

    if SAFE_RE_PATH_RE.fullmatch(resource_name):
        get_url = f"https://{parts[3]}-aiplatform.googleapis.com/v1beta1/{resource_name}"
        del_url, kind = f"{get_url}?force=true", "reasoning_engine"
    elif SAFE_RUN_PATH_RE.fullmatch(resource_name):
        get_url = f"https://run.googleapis.com/v2/{resource_name}"
        del_url, kind = get_url, "cloud_run"
    elif SAFE_GE_PATH_RE.fullmatch(resource_name):
        prefix = "" if parts[3] == "global" else f"{parts[3]}-"
        get_url = f"https://{prefix}discoveryengine.googleapis.com/v1alpha/{resource_name}"
        del_url, kind = get_url, "ge_agent"
    else:
        return 1, {"ok": False, "error": f"Rejected unrecognized or unsafe ADK resource path: '{resource_name}'."}

    st, body = rest_fn("GET", get_url, token, project)
    if st == 404:
        return 0, {"ok": True, "deleted": [], "note": "already_deleted"}
    if st != 200:
        return 1, {"ok": False, "error": f"GET {get_url} failed with HTTP {st}."}

    if kind == "cloud_run":
        labels = body.get("labels") if isinstance(body.get("labels"), dict) else {}
        if str(labels.get("factory_ci", "")).lower() != "true":
            return 1, {"ok": False, "error": f"Refused to delete non-CI Cloud Run service '{resource_name}'."}
        ok_pr, pr_err = matches_pr_binding(labels=labels, expected_pr=expected_pr, expected_commit=expected_commit)
    else:
        disp = str(body.get("displayName") or "")
        if not disp.startswith("[CI]"):
            return 1, {"ok": False, "error": f"Refused to delete non-[CI] {kind} '{disp}' ({resource_name})."}
        ok_pr, pr_err = matches_pr_binding(display_name=disp, expected_pr=expected_pr, expected_commit=expected_commit)
    if not ok_pr:
        return 1, {"ok": False, "error": pr_err}

    if not apply:
        return 0, {"ok": True, "dry_run": True, "deleted": [resource_name]}
    del_st, _ = rest_fn("DELETE", del_url, token, project)
    if 200 <= del_st < 300 or del_st == 404:
        return 0, {"ok": True, "deleted": [resource_name]}
    return 1, {"ok": False, "error": f"DELETE {del_url} failed with HTTP {del_st}."}


def _resolve_token(*, use_metadata: bool = False) -> str:
    """Resolves the ADK Janitor OAuth2 token from env vars or opt-in Cloud Run metadata."""
    return resolve_janitor_token(("ADK_JANITOR_OAUTH_TOKEN", "JANITOR_TOKEN"), use_metadata=use_metadata, metadata_fn=fetch_metadata_token)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for sweeping or deleting verified [CI] ReasoningEngines, Cloud Run services, and GE agents."""
    parser = argparse.ArgumentParser(description="Clean up expired or verified [CI] ADK Sandbox resources.")
    parser.add_argument("--project", required=True)
    parser.add_argument("--project-number", default="")
    parser.add_argument("--regions", default="us-central1")
    parser.add_argument("--ge-app", default="")
    parser.add_argument("--ge-location", default="global", choices=["global", "us", "eu"])
    parser.add_argument("--assistant", default="default_assistant")
    parser.add_argument("--resource", action="append", default=[])
    parser.add_argument("--expected-pr", type=int, default=None)
    parser.add_argument("--expected-commit", default="")
    parser.add_argument("--skip-ge-agent", action="append", default=[])
    parser.add_argument("--max-age-hours", type=float, default=4.0)
    parser.add_argument("--allow-zero-ttl", action="store_true")
    parser.add_argument("--use-metadata-token", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    token = _resolve_token(use_metadata=args.use_metadata_token)
    if not token:
        print("Missing ADK_JANITOR_OAUTH_TOKEN, JANITOR_TOKEN, or --use-metadata-token.", file=sys.stderr)
        return 1

    if args.resource:
        skip = set(args.skip_ge_agent)
        deleted: list[str] = []
        failures: list[str] = []
        for res_path in args.resource:
            if not res_path.strip():
                continue
            rc_one, rep = delete_verified_ci_resource(
                res_path.strip(),
                args.project,
                token,
                apply=args.apply,
                project_number=args.project_number,
                expected_pr=args.expected_pr,
                expected_commit=args.expected_commit,
                skip_resources=skip,
            )
            deleted.extend(rep.get("deleted", []))
            if rc_one != 0:
                failures.append(str(rep.get("error") or f"Failed deleting {res_path}"))
        print(json.dumps({"ok": not failures, "deleted": deleted, "failures": failures, "dry_run": not args.apply}, indent=2))
        return 0 if not failures else 1

    regions = [r.strip() for r in args.regions.split(",") if r.strip()]
    rc, report = run_janitor(
        project=args.project,
        regions=regions,
        token=token,
        max_age_hours=args.max_age_hours,
        apply=args.apply,
        allow_zero_ttl=args.allow_zero_ttl,
        ge_app=args.ge_app,
        ge_location=args.ge_location,
        ge_assistant=args.assistant,
        skip_resources=set(args.skip_ge_agent),
    )
    print(json.dumps(report, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
