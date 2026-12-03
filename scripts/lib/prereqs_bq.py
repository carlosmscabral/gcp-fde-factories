"""BigQuery Analytical Plane prerequisite helpers shared across prereqs, tfvars, and delta (ADR-024).

Centralizes strict BigQuery variable validation, Stage 01 flag/plan derivation, and additive
HCL `tfvars` rendering so greenfield prereqs and `doctor --mode delta` never diverge (M8, L6).
"""
from __future__ import annotations

import re
from typing import Any

_PLACEHOLDER_RE = re.compile(r"^<[A-Z0-9_]+>$")
_BQ_DATASET_RE = re.compile(r"^[A-Za-z0-9_]{1,1024}$")
_BQ_LOC_RE = re.compile(r"^[A-Za-z0-9-]{1,32}$")
_KMS_KEY_RE = re.compile(r"^projects/(?:[a-z0-9.-]+:)?[a-z0-9-]+/locations/[a-z0-9-]+/keyRings/[^/\s\"']+/cryptoKeys/[^/\s\"']+$")
_BILLING_FQN_RE = re.compile(r"^(?:[a-z0-9.-]+:)?[a-z][a-z0-9-]{4,28}[a-z0-9]\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+$")


def validate_bq_settings(dataset_id: str, location: str, kms_key: str, billing_fqn: str) -> tuple[str, str, str, str]:
    """Validates optional BigQuery analytical variables against HCL injection and Terraform regexes (L6)."""
    ds = str(dataset_id or "factory_analytics").strip() or "factory_analytics"
    if not _BQ_DATASET_RE.fullmatch(ds):
        raise ValueError(f"Invalid bigquery_dataset_id {dataset_id!r}.")
    loc = str(location or "").strip()
    if loc and not _BQ_LOC_RE.fullmatch(loc):
        raise ValueError(f"Invalid bigquery_location {location!r}.")
    kms = str(kms_key or "").strip()
    if kms and not (_PLACEHOLDER_RE.fullmatch(kms) or _KMS_KEY_RE.fullmatch(kms)):
        raise ValueError(f"Invalid bigquery_kms_key_name {kms_key!r}.")
    fqn = str(billing_fqn or "").strip()
    if fqn and not _BILLING_FQN_RE.fullmatch(fqn):
        raise ValueError(f"Invalid billing_export_table_fqn {billing_fqn!r}.")
    return ds, loc, kms, fqn


def build_bq_prereqs_context(
    analytics_cfg: dict[str, Any],
    *,
    enable_override: bool | None,
    clean_region: str,
    eff_prefix: str,
    kaizen_obs_enabled: bool,
    probe: dict[str, bool],
) -> tuple[dict[str, Any], dict[str, Any] | None, set[str], list[str]]:
    """Computes BigQuery Stage 01 flags, prereqs plan summary, Org Policy triggers, and GitHub optional vars."""
    bq_enabled = enable_override if enable_override is not None else bool(analytics_cfg.get("enabled", False))
    bq_dataset, bq_location, bq_kms, bq_billing_fqn = validate_bq_settings(
        str(analytics_cfg.get("dataset_id") or "factory_analytics"),
        str(analytics_cfg.get("location") or (clean_region if probe.get("locations_enforced") else "")),
        str(analytics_cfg.get("kms_key_name") or ("<KMS_KEY_NAME>" if (bq_enabled and probe.get("cmek_enforced")) else "")),
        str(analytics_cfg.get("billing_export_table_fqn") or ""),
    )
    bq_ttl = int(analytics_cfg.get("partition_expiration_days", 365))
    bq_flags = {
        "enable_bigquery_analytics": bq_enabled,
        "bigquery_dataset_id": bq_dataset,
        "bigquery_location": bq_location,
        "bigquery_partition_expiration_days": bq_ttl,
        "bigquery_kms_key_name": bq_kms,
        "billing_export_table_fqn": bq_billing_fqn,
    }
    if not bq_enabled:
        return bq_flags, None, set(), []

    triggers = {"bigquery_analytics"}
    if bq_kms or probe.get("cmek_enforced"):
        triggers.add("bigquery_cmek")
    opt_vars = ["FACTORY_BQ_PROJECT", "FACTORY_BQ_DATASET", "FACTORY_BQ_WRITER_SA_EMAIL"]
    plan_block = {
        "dataset_id": bq_dataset,
        "staging_dataset_id": f"{bq_dataset}_staging",
        "location": bq_location or clean_region,
        "writer_sa_account_id": f"{eff_prefix}-bq-writer",
        "writer_custom_role_id": "factoryAnalyticsWriter",
        "cmek_service_agent_role": "roles/cloudkms.cryptoKeyEncrypterDecrypter",
        "kaizen_viewer_enabled": bool(kaizen_obs_enabled),
        "billing_reconciliation_enabled": bool(bq_billing_fqn),
        "vpc_sc_guidance": "Add bigquery.googleapis.com to the VPC-SC perimeter and allow ingress for CI WIF runners and Looker Studio.",
    }
    return bq_flags, plan_block, triggers, opt_vars


def render_bq_stage01_tfvars_lines(flags: dict[str, Any], *, delta: bool = False) -> list[str]:
    """Renders Stage 01 BigQuery HCL lines identically across greenfield and shared-hub deltas (M8)."""
    if not flags.get("enable_bigquery_analytics"):
        return []
    ds = flags.get("bigquery_dataset_id") or "factory_analytics"
    if delta:
        lines = [
            "enable_bigquery_analytics = true",
            f'bigquery_dataset_id = "{ds}"',
        ]
        if flags.get("bigquery_location"):
            lines.append(f'bigquery_location = "{flags["bigquery_location"]}"')
        if flags.get("bigquery_kms_key_name"):
            lines.append(f'bigquery_kms_key_name = "{flags["bigquery_kms_key_name"]}"')
        if flags.get("billing_export_table_fqn"):
            lines.append(f'billing_export_table_fqn = "{flags["billing_export_table_fqn"]}"')
        return lines

    lines = [
        "enable_bigquery_analytics          = true",
        f'bigquery_dataset_id                = "{ds}"',
        *([f'bigquery_location                  = "{flags["bigquery_location"]}"'] if flags.get("bigquery_location") else []),
        f'bigquery_partition_expiration_days = {int(flags.get("bigquery_partition_expiration_days", 365))}',
        *([f'bigquery_kms_key_name              = "{flags["bigquery_kms_key_name"]}"'] if flags.get("bigquery_kms_key_name") else []),
        "# Add PO or analyst groups/users before apply (empty list avoids invalid placeholder IAM errors):",
        "analytics_viewer_members           = []",
        *([f'billing_export_table_fqn           = "{flags["billing_export_table_fqn"]}"'] if flags.get("billing_export_table_fqn") else []),
    ]
    return lines
