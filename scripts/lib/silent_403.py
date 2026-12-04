"""Zero-Silent-403 Cloud Logging detection core for INV-18 qualification audits.

Fetches candidate denial entries from Cloud Logging and classifies them into unexpected
denials and intentional negative-probe denials. The classifier treats the gRPC status code 7
(PERMISSION_DENIED) as a denial even when the service message omits the literal enum text,
because BigQuery writes "Access Denied: ... Permission bigquery.tables.delete denied" (Q03-F3).
GKE-managed control-plane identities (kubelet bootstrap, kube-system, gmp-system) raise status code 7
RBAC denials while a new cluster bootstraps. The CLI counts them separately (Q04-A-F4).
"""
from __future__ import annotations

import json
import re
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

# GKE-managed control-plane identities retry RBAC calls while a new cluster bootstraps (Q04-A-F4).
# Workload namespaces such as scion stay outside this pattern, so their RBAC denials remain unexpected.
_GKE_MANAGED_PRINCIPAL_RE = re.compile(
    r"^(?:kubelet-nodepool-bootstrap|system:node:\S+|system:kube-[a-z-]+|"
    r"system:serviceaccount:(?:kube-system|kube-node-lease|gmp-system|gke-[a-z0-9-]+):\S+)$"
)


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
        # The CLI counts GKE bootstrap denials separately, so they never hide inside findings.
        if is_gke_platform_denial(entry):
            continue
        proto = entry.get("protoPayload") or {}
        status = proto.get("status") if isinstance(proto.get("status"), dict) else {}
        matched = [pat.pattern for pat in SILENT_DENIAL_PATTERNS if pat.search(blob)]
        # Audit entries carry the canonical gRPC code even when the message text varies by service.
        if status.get("code") == _STATUS_PERMISSION_DENIED:
            matched.append("protoPayload.status.code=7")
        if not matched:
            continue
        text = str(entry.get("textPayload") or "")
        jp = entry.get("jsonPayload") or {}
        msg = text or str(jp.get("message") or status.get("message") or blob[:240])
        findings.append(
            {
                "timestamp": entry.get("timestamp"),
                "severity": entry.get("severity"),
                "logName": entry.get("logName"),
                "resource": (entry.get("resource") or {}).get("type"),
                "principal": (proto.get("authenticationInfo") or {}).get("principalEmail"),
                "method": proto.get("methodName"),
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
    """Separates denials belonging to the target factory SAs on a shared persistent project.

    When `principal_filters` is empty, every finding stays in scope. Denials without a
    principal (for example workload container stderr) stay in scope so no silent error hides.
    """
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
