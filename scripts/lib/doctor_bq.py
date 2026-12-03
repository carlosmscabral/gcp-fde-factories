"""BigQuery Analytical Plane diagnostic probes for `fde-factory doctor` (ADR-024, INV-23).

Audits dataset reachability, staging dataset TTL isolation (H1/L1), CMEK configuration,
exhaustive Split-SA write boundaries across dataset ACLs and project IAM (M8), BigQuery
query quota guardrails (H2), and optional Billing Export Authorized View readiness (H3).
"""
from __future__ import annotations

import urllib.parse
from typing import Any

from scripts.lib.doctor_probes import (
    HttpGetFn,
    HttpPostFn,
    default_http_get,
    default_http_post,
    make_check,
)

# Exhaustive non-writer factory Service Account suffixes forbidden from BigQuery dataset writes (M8).
BQ_FORBIDDEN_AGENT_SUFFIXES = (
    "-worker@", "-coordinator@", "-deployer@", "-eval@", "-janitor@",
    "-hub@", "-kaizen@", "-adk-runtime@", "-delta-watcher@", "-dw-invoker@",
    "-jan-invoker@", "-builder@", "-sbx-builder@", "-iap-proxy@", "-gke-node@",
)

BQ_WRITE_ROLES = frozenset({
    "WRITER", "OWNER", "roles/bigquery.dataEditor", "roles/bigquery.dataOwner", "roles/bigquery.admin", "roles/editor", "roles/owner",
})


def _extract_forbidden_writers(access_entries: list[Any]) -> tuple[list[str], bool]:
    """Scans all BigQuery dataset access entry shapes for forbidden agent SAs or projectWriters (M8)."""
    violators: list[str] = []
    has_project_writers = False
    for entry in access_entries:
        if not isinstance(entry, dict):
            continue
        role = str(entry.get("role") or "")
        if role.upper() not in BQ_WRITE_ROLES and role not in BQ_WRITE_ROLES:
            continue
        if str(entry.get("specialGroup") or "") == "projectWriters":
            has_project_writers = True
        for key in ("userByEmail", "groupByEmail", "iamMember"):
            principal = str(entry.get(key) or "").strip()
            if principal and any(sfx in principal for sfx in BQ_FORBIDDEN_AGENT_SUFFIXES):
                violators.append(principal)
    return sorted(set(violators)), has_project_writers


def _probe_project_iam_bq_writers(
    project_id: str,
    token: str,
    http_post_fn: HttpPostFn,
) -> tuple[list[str], bool]:
    """Returns (agent SAs with project-wide BigQuery write roles, whether project IAM was readable) (M8, Q03-F2)."""
    url = f"https://cloudresourcemanager.googleapis.com/v1/projects/{urllib.parse.quote(project_id, safe='')}:getIamPolicy"
    code, body = http_post_fn(url, {"Authorization": f"Bearer {token}"}, {"options": {"requestedPolicyVersion": 3}})
    if code != 200 or not isinstance(body.get("bindings"), list):
        return [], False
    violators: list[str] = []
    for binding in body["bindings"]:
        if not isinstance(binding, dict):
            continue
        if str(binding.get("role") or "") not in BQ_WRITE_ROLES:
            continue
        for member in binding.get("members") or []:
            principal = str(member or "").strip()
            if any(sfx in principal for sfx in BQ_FORBIDDEN_AGENT_SUFFIXES):
                violators.append(f"{principal} ({binding['role']})")
    return sorted(set(violators)), True


def probe_bigquery_dataset(
    project_id: str,
    dataset_id: str,
    token: str,
    *,
    staging_dataset_id: str = "",
    expect_cmek: bool = False,
    billing_export_fqn: str = "",
    http_get_fn: HttpGetFn = default_http_get,
    http_post_fn: HttpPostFn = default_http_post,
) -> list[dict[str, Any]]:
    """Probes BigQuery core/staging datasets, CMEK, exhaustive Split-SA boundaries, quotas, and billing view."""
    if not token:
        return [make_check("post_hub_bq_dataset", "warn", f"No access token available to inspect BigQuery dataset {project_id}.{dataset_id}.")]
    headers = {"Authorization": f"Bearer {token}", "x-goog-user-project": project_id}
    p_q, d_q = urllib.parse.quote(project_id, safe=""), urllib.parse.quote(dataset_id, safe="")
    url = f"https://bigquery.googleapis.com/bigquery/v2/projects/{p_q}/datasets/{d_q}"
    code, body = http_get_fn(url, headers)
    if code != 200:
        return [make_check("post_hub_bq_dataset", "fail" if code == 404 else "warn", f"BigQuery dataset {project_id}.{dataset_id} returned HTTP {code}.")]

    loc = str(body.get("location") or "unknown")
    kms = str((body.get("defaultEncryptionConfiguration") or {}).get("kmsKeyName") or "").strip()
    ds_violators, has_proj_writers = _extract_forbidden_writers(body.get("access") or [])
    proj_violators, iam_probed = _probe_project_iam_bq_writers(project_id, token, http_post_fn)
    all_violators = sorted(set(ds_violators + proj_violators))

    checks = [make_check("post_hub_bq_dataset", "pass", f"BigQuery dataset {project_id}.{dataset_id} reachable in {loc}.")]
    if kms:
        checks.append(make_check("post_hub_bq_cmek", "pass", f"Dataset uses CMEK key {kms}."))
    elif expect_cmek:
        checks.append(make_check("post_hub_bq_cmek", "warn", f"Dataset {project_id}.{dataset_id} lacks CMEK defaultEncryptionConfiguration."))
    else:
        checks.append(make_check("post_hub_bq_cmek", "pass", "Dataset uses Google-managed encryption (bigquery_kms_key_name unset)."))

    # BigQuery adds a default specialGroup=projectWriters ACL when Terraform omits access{} blocks (INV-02).
    # projectWriters maps to project Editors, so a readable project IAM policy with zero agent Editors closes it (Q03-F2).
    if all_violators:
        checks.append(make_check("post_hub_bq_split_sa", "fail", f"Forbidden factory SA holds BigQuery write access: {all_violators}"))
    elif has_proj_writers and not iam_probed:
        checks.append(make_check("post_hub_bq_split_sa", "warn", "Dataset retains default specialGroup=projectWriters ACL and project IAM could not be read to confirm zero agent Editors."))
    elif has_proj_writers:
        checks.append(make_check("post_hub_bq_split_sa", "pass", "Zero factory SAs hold BigQuery writes. Default projectWriters ACL maps to project Editors, and zero factory SAs hold roles/editor or roles/owner (INV-23)."))
    else:
        checks.append(make_check("post_hub_bq_split_sa", "pass", "Zero autonomous factory SAs hold BigQuery write access across dataset and project IAM (INV-23)."))

    stg_ds = staging_dataset_id.strip() or f"{dataset_id}_staging"
    stg_url = f"https://bigquery.googleapis.com/bigquery/v2/projects/{p_q}/datasets/{urllib.parse.quote(stg_ds, safe='')}"
    s_code, s_body = http_get_fn(stg_url, headers)
    if s_code == 200:
        ttl_ms = int(s_body.get("defaultTableExpirationMs") or 0)
        checks.append(make_check(
            "post_hub_bq_staging_dataset",
            "pass" if ttl_ms > 0 else "warn",
            f"Staging dataset {project_id}.{stg_ds} active with defaultTableExpirationMs={ttl_ms}." if ttl_ms > 0 else f"Staging dataset {project_id}.{stg_ds} lacks defaultTableExpirationMs TTL.",
        ))
    else:
        checks.append(make_check("post_hub_bq_staging_dataset", "warn", f"Staging dataset {project_id}.{stg_ds} returned HTTP {s_code}."))

    checks.append(make_check(
        "post_hub_bq_quota_advisory",
        "pass",
        "Bound jobUser scans with maximumBytesBilled (bq_sink.py) plus Stage 01 bigquery_query_quota_mib_per_user_per_day and bigquery_query_quota_mib_per_project_per_day (H2).",
    ))
    if billing_export_fqn.strip():
        v_url = f"https://bigquery.googleapis.com/bigquery/v2/projects/{p_q}/datasets/{d_q}/tables/v_billing_reconciled_pr_cost"
        v_code, _ = http_get_fn(v_url, headers)
        checks.append(make_check(
            "post_hub_bq_billing_view",
            "pass" if v_code == 200 else "warn",
            f"Reconciliation view v_billing_reconciled_pr_cost reachable for {billing_export_fqn} (verify Authorized View on billing dataset, H3)."
            if v_code == 200 else f"Reconciliation view v_billing_reconciled_pr_cost returned HTTP {v_code} for {billing_export_fqn}.",
        ))
    return checks
