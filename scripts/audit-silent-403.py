#!/usr/bin/env python3
"""Zero-Silent-403 Cloud Logging and Audit Log scanner for Hillclimbing qualification gates (INV-18).

Scans Cloud Logging across Hub, Inference, and Sandbox projects for silent background
PERMISSION_DENIED, HTTP 403, gRPC status code 7, SERVICE_DISABLED, Scion Hub request-log
HTTP 403 entries (Q10-F8), or OTLP exporter errors. Treats gRPC status code 7 as a denial
even when service messages omit literal enum text (Q03-F3), counts GKE-managed bootstrap
RBAC denials separately (Q04-A-F4), reports declared negative-probe denials without hiding
them, and exits 0 only when zero unexpected audit-visible denials remain. Note: GCP
DATA_READ denials (for example ces.conversations.list or secretmanager.versions.access)
emit no Cloud Audit Log entry when Data Access audit logs are disabled.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import urllib.error
import urllib.request
from typing import Any

SILENT_DENIAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bPERMISSION_DENIED\b", re.IGNORECASE),
    re.compile(r"\bSERVICE_DISABLED\b", re.IGNORECASE),
    re.compile(r"\b403\s+Forbidden\b", re.IGNORECASE),
    re.compile(r"Failed to export (?:spans|batch|logs|metrics)", re.IGNORECASE),
    re.compile(r"status\s*[:=]\s*403\b", re.IGNORECASE),
    re.compile(r"User not authorized to perform", re.IGNORECASE),
    re.compile(r"Access Denied:", re.IGNORECASE),
    re.compile(r"\bPermission ['\"]?[A-Za-z0-9_.]+['\"]? denied\b", re.IGNORECASE),
)

DEFAULT_INTENTIONAL_PROBE_EXCLUSIONS: tuple[str, ...] = (
    "userStores/default_user_store/userLicenses",
    "hc12-deployer-probes",
    "negative-probe",
)

_STATUS_PERMISSION_DENIED = 7

# GKE-managed control-plane identities retry RBAC calls while a new cluster bootstraps (Q04-A-F4, Q09-F2).
# Workload namespaces such as scion stay outside this pattern so their RBAC denials remain unexpected.
_GKE_MANAGED_PRINCIPAL_RE = re.compile(
    r"^(?:kubelet-nodepool-bootstrap|system:node:\S+|system:kube-[a-z-]+|system:cluster-autoscaler|"
    r"system:serviceaccount:(?:kube-system|kube-node-lease|gmp-system|gke-[a-z0-9-]+):\S+)$"
)

__all__ = [
    "DEFAULT_INTENTIONAL_PROBE_EXCLUSIONS",
    "SILENT_DENIAL_PATTERNS",
    "classify_log_entries",
    "fetch_project_denial_entries",
    "is_gke_platform_denial",
    "main",
    "split_probe_findings",
    "split_scoped_principals",
]


def is_gke_platform_denial(entry: dict[str, Any]) -> bool:
    """Returns True for a k8s_cluster audit denial that a GKE-managed identity raised (Q04-A-F4)."""
    if (entry.get("resource") or {}).get("type") != "k8s_cluster":
        return False
    proto = entry.get("protoPayload") or {}
    principal = str((proto.get("authenticationInfo") or {}).get("principalEmail") or "")
    return bool(_GKE_MANAGED_PRINCIPAL_RE.match(principal))


def classify_log_entries(
    entries: list[dict[str, Any]],
    allowlist_substrings: tuple[str, ...] = DEFAULT_INTENTIONAL_PROBE_EXCLUSIONS,
) -> list[dict[str, Any]]:
    """Filters raw Cloud Logging entries and returns silent 403, status code 7, or exporter failures."""
    findings: list[dict[str, Any]] = []
    for entry in entries:
        blob = json.dumps(entry, sort_keys=True)
        if any(marker and marker in blob for marker in allowlist_substrings):
            continue
        if is_gke_platform_denial(entry):
            continue
        proto = entry.get("protoPayload") or {}
        status = proto.get("status") if isinstance(proto.get("status"), dict) else {}
        http_req = entry.get("httpRequest") if isinstance(entry.get("httpRequest"), dict) else {}
        log_name = str(entry.get("logName") or "")
        matched = [pat.pattern for pat in SILENT_DENIAL_PATTERNS if pat.search(blob)]
        if status.get("code") == _STATUS_PERMISSION_DENIED:
            matched.append("protoPayload.status.code=7")
        # Scion Hub writes API 403 outcomes into httpRequest.status instead of protoPayload (Q10-F8).
        is_hub_req_403 = "scion_request_log" in log_name and str(http_req.get("status") or "") == "403"
        if is_hub_req_403:
            matched.append("httpRequest.status=403")
        if not matched:
            continue
        text = str(entry.get("textPayload") or "")
        jp = entry.get("jsonPayload") or {}
        req_url = str(http_req.get("requestUrl") or "").split("?", 1)[0].split("#", 1)[0]
        req_desc = " ".join(part for part in (str(http_req.get("requestMethod") or ""), req_url) if part)
        req_ua = str(http_req.get("userAgent") or "").strip()
        req_msg = f"{req_desc} (ua={req_ua})" if req_desc and req_ua else req_desc
        # For scion_request_log 403 entries, emit only the stripped method and path so payloads or headers cannot echo params (C6).
        if is_hub_req_403:
            msg = req_desc or "scion_request_log HTTP 403"
        else:
            msg = text or str(jp.get("message") or status.get("message") or req_msg or blob[:240])
        findings.append(
            {
                "timestamp": entry.get("timestamp"),
                "severity": entry.get("severity"),
                "logName": entry.get("logName"),
                "resource": (entry.get("resource") or {}).get("type"),
                # Keep principal strictly from protoPayload so scoped project filters stay fail-closed (Q05-N2, Q10-F8).
                "principal": (proto.get("authenticationInfo") or {}).get("principalEmail"),
                "method": proto.get("methodName") or (req_desc or None),
                "matched_patterns": matched,
                "message": msg[:320],
            }
        )
    return findings


def split_probe_findings(
    findings: list[dict[str, Any]],
    probe_principals: tuple[str, ...],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Separates denials from declared negative-probe principals so the audit reports them instead of hiding them."""
    probes = [f for f in findings if any(pp and pp in str(f.get("principal") or "") for pp in probe_principals)]
    unexpected = [f for f in findings if f not in probes]
    return unexpected, probes


def split_scoped_principals(
    findings: list[dict[str, Any]],
    principal_filters: tuple[str, ...],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Separates denials belonging to the target factory SAs on a shared persistent project."""
    active = tuple(pf for pf in principal_filters if pf)
    if not active:
        return findings, []
    in_scope: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    for item in findings:
        principal = str(item.get("principal") or "")
        if not principal or any(pf in principal for pf in active):
            in_scope.append(item)
        else:
            other.append(item)
    return in_scope, other


def fetch_project_denial_entries(
    project_id: str,
    since_rfc3339: str,
    token: str,
    page_size: int = 200,
    max_pages: int = 20,
    opener: Any = None,
) -> list[dict[str, Any]]:
    """Queries Cloud Logging v2 entries:list with nextPageToken pagination for silent 403/denial events."""
    filter_expr = (
        f'timestamp >= "{since_rfc3339}" AND ('
        'protoPayload.status.code = 7 OR '
        '(logName : "scion_request_log" AND httpRequest.status = 403) OR '
        'textPayload =~ "(PERMISSION_DENIED|SERVICE_DISABLED|403 Forbidden|Failed to export)" OR '
        'jsonPayload.message =~ "(PERMISSION_DENIED|SERVICE_DISABLED|403 Forbidden|Failed to export)"'
        ")"
    )
    open_fn = opener or urllib.request.urlopen
    entries: list[dict[str, Any]] = []
    page_token = ""
    for _ in range(max(1, max_pages)):
        payload: dict[str, Any] = {
            "resourceNames": [f"projects/{project_id}"],
            "filter": filter_expr,
            "orderBy": "timestamp desc",
            "pageSize": page_size,
        }
        if page_token:
            payload["pageToken"] = page_token
        req = urllib.request.Request(
            "https://logging.googleapis.com/v2/entries:list",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "x-goog-user-project": project_id},
            method="POST",
        )
        try:
            with open_fn(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"Cloud Logging query failed on {project_id}: HTTP {exc.code} {detail}") from exc
        entries.extend(list(data.get("entries") or []))
        page_token = str(data.get("nextPageToken") or "")
        if not page_token:
            break
    return entries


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
