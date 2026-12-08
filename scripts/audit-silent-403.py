#!/usr/bin/env python3
"""Zero-Silent-403 Cloud Logging and Audit Log scanner for Hillclimbing qualification gates (INV-18).

Scans Cloud Logging across Hub, Inference, and Sandbox projects for silent background
PERMISSION_DENIED, HTTP 403, gRPC status code 7, SERVICE_DISABLED, or OTLP exporter errors.
Detection lives in scripts/lib/silent_403.py. This thin CLI reports declared negative-probe
denials and GKE-managed bootstrap denials separately and exits 0 only when zero unexpected denials remain.
"""
from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import subprocess
import sys
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.lib.silent_403 import (  # noqa: E402
    DEFAULT_INTENTIONAL_PROBE_EXCLUSIONS,
    SILENT_DENIAL_PATTERNS,
    classify_log_entries,
    fetch_project_denial_entries,
    is_gke_platform_denial,
    split_probe_findings,
    split_scoped_principals,
)

__all__ = ["DEFAULT_INTENTIONAL_PROBE_EXCLUSIONS", "SILENT_DENIAL_PATTERNS", "classify_log_entries", "fetch_project_denial_entries", "main"]


def _resolve_token(gcloud_config: str) -> str:
    """Reads an access token from gcloud using the requested configuration."""
    cmd = ["gcloud"]
    if gcloud_config:
        cmd.append(f"--configuration={gcloud_config}")
    cmd.extend(["auth", "print-access-token"])
    return subprocess.check_output(cmd, text=True, timeout=20).strip()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses CLI flags for the Zero-Silent-403 Cloud Logging scanner."""
    parser = argparse.ArgumentParser(description="Scan GCP projects for silent background 403 / PERMISSION_DENIED log entries.")
    parser.add_argument("--projects", nargs="+", required=True, help="GCP project IDs to scan (e.g. hub inf sbx).")
    parser.add_argument("--since-minutes", type=int, default=60, help="Lookback window in minutes (default: 60).")
    parser.add_argument("--gcloud-config", default="", help="Optional gcloud configuration name (e.g. factory-sandbox).")
    parser.add_argument("--allowlist", action="append", default=[], help="Additional substring marker for intentional negative security probes.")
    parser.add_argument(
        "--probe-principal",
        action="append",
        default=[],
        help="Principal email substring of a declared negative probe. Its denials are reported separately, never hidden.",
    )
    parser.add_argument(
        "--principal-filter",
        action="append",
        default=[],
        help="Optional principal substring scoping a shared persistent project (for example q05-). Unmatched principals are reported under other_principal_denials.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output (default behavior).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Runs the Zero-Silent-403 audit across target projects and prints a JSON report."""
    args = parse_args(argv)
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=args.since_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    token = _resolve_token(args.gcloud_config)
    allowlist = DEFAULT_INTENTIONAL_PROBE_EXCLUSIONS + tuple(args.allowlist)
    report: dict[str, Any] = {
        "since_utc": since, "projects": {}, "total_unexpected_denials": 0,
        "total_intentional_probe_denials": 0, "total_gke_platform_denials": 0, "total_other_principal_denials": 0,
    }
    for proj in args.projects:
        raw = fetch_project_denial_entries(proj, since, token)
        unexpected_all, probes = split_probe_findings(classify_log_entries(raw, allowlist_substrings=allowlist), tuple(args.probe_principal))
        unexpected, other = split_scoped_principals(unexpected_all, tuple(args.principal_filter))
        # GKE-managed bootstrap RBAC denials are counted, never hidden, and never block INV-18 (Q04-A-F4).
        platform = sum(1 for entry in raw if is_gke_platform_denial(entry))
        report["projects"][proj] = {
            "raw_candidate_entries": len(raw),
            "unexpected_denials": len(unexpected),
            "intentional_probe_denials": len(probes),
            "gke_platform_denials": platform,
            "other_principal_denials": len(other),
            "findings": unexpected,
            "probe_findings": probes,
        }
        report["total_unexpected_denials"] += len(unexpected)
        report["total_intentional_probe_denials"] += len(probes)
        report["total_gke_platform_denials"] += platform
        report["total_other_principal_denials"] += len(other)
    print(json.dumps(report, indent=2))
    return 0 if report["total_unexpected_denials"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
