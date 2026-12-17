#!/usr/bin/env python3
"""Ephemeral [CI] Cloud Run v2 REST Sandbox Janitor for packs/generic (INV-08, ADR-021).

Deletes only expired or PR-verified Cloud Run services carrying factory_ci=true (ADV-L4),
supports multi-region sweeps (--regions, ADV-L18), and shares REST/metadata/TTL helpers
via janitor_common.py (ADV-M1, ADV-M10, ADV-M13).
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

SAFE_RUN_SERVICE_RE = re.compile(r"^projects/[A-Za-z0-9._-]+/locations/[a-z0-9-]+/services/[a-z0-9-]+\Z")


def is_ci_service(svc: dict[str, Any]) -> bool:
    """Returns True strictly when a Cloud Run service carries the factory_ci=true label (ADV-L4)."""
    meta = svc.get("metadata") if isinstance(svc.get("metadata"), dict) else {}
    name = str(meta.get("name") or svc.get("name") or "").split("/")[-1]
    labels = meta.get("labels") if isinstance(meta.get("labels"), dict) else (svc.get("labels") or {})
    if not isinstance(labels, dict):
        labels = {}
    return bool(name and str(labels.get("factory_ci", "")).lower() == "true")


def select_expired_ci_services(
    services: list[dict[str, Any]], *, ttl_hours: float, now_utc: dt.datetime | None = None
) -> list[dict[str, str]]:
    """Selects only expired services labeled factory_ci=true using createTime first (ADV-L4)."""
    ref_now = now_utc or dt.datetime.now(dt.timezone.utc)
    cutoff = ref_now - dt.timedelta(hours=ttl_hours)
    expired: list[dict[str, str]] = []
    for svc in services:
        if not is_ci_service(svc):
            continue
        meta = svc.get("metadata") if isinstance(svc.get("metadata"), dict) else {}
        full_name = str(svc.get("name") or "")
        short_name = str(meta.get("name") or full_name).split("/")[-1]
        ts_raw = str(meta.get("creationTimestamp") or svc.get("createTime") or svc.get("updateTime") or "")
        if not ts_raw:
            continue
        try:
            if parse_rfc3339(ts_raw) <= cutoff:
                expired.append({"name": short_name, "resource_name": full_name, "created_at": ts_raw})
        except ValueError:
            continue
    return expired


def delete_verified_ci_service(
    resource_name: str,
    project: str,
    token: str,
    *,
    apply: bool = False,
    project_number: str = "",
    expected_pr: int | None = None,
    expected_commit: str = "",
    rest_fn: RestFn = default_rest_call,
) -> dict[str, Any]:
    """Deletes one Cloud Run v2 service strictly after validating path, project, factory_ci=true, and PR binding."""
    if not SAFE_RUN_SERVICE_RE.fullmatch(resource_name) or ".." in resource_name:
        return {"ok": False, "error": f"Rejected unsafe Cloud Run resource path: '{resource_name}'."}
    parts = resource_name.split("/")
    allowed_projects = {p for p in (project.strip(), project_number.strip()) if p}
    if parts[1] not in allowed_projects:
        return {"ok": False, "error": f"Cloud Run service project '{parts[1]}' != Sandbox '{project}'."}
    url = f"https://run.googleapis.com/v2/{resource_name}"
    st, body = rest_fn("GET", url, token, project)
    if st == 404:
        return {"ok": True, "deleted": [], "note": "already_deleted"}
    if st != 200:
        return {"ok": False, "error": f"GET {url} failed with HTTP {st}."}
    if not is_ci_service(body):
        return {"ok": False, "error": f"Refused to delete non-CI Cloud Run service '{resource_name}'."}
    labels = body.get("labels") if isinstance(body.get("labels"), dict) else {}
    ok_pr, pr_err = matches_pr_binding(labels=labels, expected_pr=expected_pr, expected_commit=expected_commit)
    if not ok_pr:
        return {"ok": False, "error": pr_err}
    if not apply:
        return {"ok": True, "dry_run": True, "deleted": [resource_name]}
    del_st, _ = rest_fn("DELETE", url, token, project)
    if 200 <= del_st < 300 or del_st == 404:
        return {"ok": True, "deleted": [resource_name]}
    return {"ok": False, "error": f"DELETE {url} failed with HTTP {del_st}."}


def sweep_cloud_run_sandbox(
    project: str,
    region: str = "us-central1",
    *,
    regions: list[str] | None = None,
    token: str = "",
    ttl_hours: float = 4.0,
    apply: bool = False,
    allow_zero_ttl: bool = False,
    now_utc: dt.datetime | None = None,
    rest_fn: RestFn = default_rest_call,
) -> dict[str, Any]:
    """Lists Cloud Run v2 services across one or more regions and deletes expired factory_ci=true services."""
    if not token:
        return {"ok": False, "error": "Missing GENERIC_JANITOR_OAUTH_TOKEN or JANITOR_TOKEN.", "deleted": [], "dry_run": not apply}
    ttl_err = validate_ttl_for_apply(ttl_hours, apply=apply, allow_zero_ttl=allow_zero_ttl)
    if ttl_err:
        return {"ok": False, "error": ttl_err, "deleted": [], "dry_run": not apply}
    target_regions = [r.strip() for r in (regions or [region]) if r.strip()]
    deleted: list[str] = []
    errors: list[str] = []
    for reg in target_regions:
        base_url = f"https://run.googleapis.com/v2/projects/{project}/locations/{reg}/services"
        ok, services, err = list_paginated(base_url, "services", token, project, rest_fn)
        if not ok:
            errors.append(err)
            continue
        for item in select_expired_ci_services(services, ttl_hours=ttl_hours, now_utc=now_utc):
            res_name = item["resource_name"] or f"projects/{project}/locations/{reg}/services/{item['name']}"
            if not apply:
                deleted.append(item["name"])
                continue
            st, _ = rest_fn("DELETE", f"https://run.googleapis.com/v2/{res_name}", token, project)
            if 200 <= st < 300 or st == 404:
                deleted.append(item["name"])
            else:
                errors.append(f"{item['name']}: DELETE failed with HTTP {st}")
    return {"ok": not errors, "project": project, "regions": target_regions, "dry_run": not apply, "deleted": deleted, "errors": errors}


def _resolve_token(*, use_metadata: bool = False) -> str:
    """Resolves the Janitor OAuth2 bearer token from env vars or opt-in Cloud Run metadata."""
    return resolve_janitor_token(("GENERIC_JANITOR_OAUTH_TOKEN", "JANITOR_TOKEN"), use_metadata=use_metadata, metadata_fn=fetch_metadata_token)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for sweeping or deleting verified [CI] Cloud Run v2 Sandbox services."""
    parser = argparse.ArgumentParser(description="Sweep or delete verified factory_ci=true Cloud Run v2 services.")
    parser.add_argument("--project", required=True)
    parser.add_argument("--project-number", default="")
    parser.add_argument("--region", default="us-central1")
    parser.add_argument("--regions", default="", help="Optional comma-separated Cloud Run regions to sweep (ADV-L18).")
    parser.add_argument("--ttl-hours", type=float, default=4.0)
    parser.add_argument("--allow-zero-ttl", action="store_true")
    parser.add_argument("--service-resource", default="")
    parser.add_argument("--expected-pr", type=int, default=None)
    parser.add_argument("--expected-commit", default="")
    parser.add_argument("--use-metadata-token", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    token = _resolve_token(use_metadata=args.use_metadata_token)
    do_apply = bool(args.apply and not args.dry_run)
    if args.service_resource:
        if not token:
            print("Missing GENERIC_JANITOR_OAUTH_TOKEN, JANITOR_TOKEN, or --use-metadata-token.", file=sys.stderr)
            return 1
        result = delete_verified_ci_service(
            args.service_resource,
            args.project,
            token,
            apply=do_apply,
            project_number=args.project_number,
            expected_pr=args.expected_pr,
            expected_commit=args.expected_commit,
        )
    else:
        regions = [r.strip() for r in args.regions.split(",") if r.strip()] if args.regions else [args.region]
        result = sweep_cloud_run_sandbox(
            args.project,
            args.region,
            regions=regions,
            token=token,
            ttl_hours=args.ttl_hours,
            apply=do_apply,
            allow_zero_ttl=args.allow_zero_ttl,
        )
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
