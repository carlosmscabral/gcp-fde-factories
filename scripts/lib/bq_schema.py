"""BigQuery Analytical Plane table schemas, strict allowlists, and idempotent MERGE SQL (ADR-024).

Mirrors `deploy/01-landing-zone/bigquery_analytics.tf` 1:1 so Python batch load jobs and
Terraform schemas stay locked. Enforces per-column allowlist regexes, Zero-PII scanning via
`bq_pii.py`, partition-bounded MERGE predicates, and first-verified timestamp preservation.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
import re
from typing import Any

from scripts.lib.bq_pii import INT64_MAX, INT64_MIN, scan_for_pii_or_secrets

TABLE_UNIT_ECONOMICS = "unit_economics_work_items"
TABLE_PR_VERDICTS = "pr_verdicts"
TABLE_EVAL_CASES = "eval_and_test_cases"
TABLE_KAIZEN_PROPOSALS = "kaizen_proposals_lifecycle"

_PROJECT_RE = re.compile(r"^(?:[a-z0-9.-]+:)?[a-z][a-z0-9-]{4,28}[a-z0-9]$")
_BQ_IDENT_RE = re.compile(r"^[A-Za-z0-9_]{1,1024}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")

_COLUMN_REGEXES: dict[str, re.Pattern[str]] = {
    "commit_sha": re.compile(r"^[0-9a-f]{40}$"),
    "evals_tree_sha256": re.compile(r"^[0-9a-f]{64}$"),
    "repo_slug": re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)?$"),
    "pack": re.compile(r"^(?:gecx|adk|generic)$"),
    "work_item": re.compile(r"^(?:issue|pr)-[1-9]\d{0,9}$|^wave-\d{1,4}-[a-z0-9]{1,16}$"),
    "proposal_id": re.compile(r"^KZ-\d{4}-\d{2}-\d{2}-\d{2,}$"),
    "model_id": re.compile(r"^[A-Za-z0-9._/@:-]{1,120}$"),
    "models": re.compile(r"^[A-Za-z0-9._/@:-]{1,120}$"),
    "suite_name": re.compile(r"^[A-Za-z0-9_.:/\[\]-]{1,160}$"),
    "case_id": re.compile(r"^[A-Za-z0-9_.:/\[\]-]{1,160}$"),
    "window_label": re.compile(r"^[A-Za-z0-9_-]{1,32}$"),
}

VALID_FAILURE_CATEGORIES = frozenset({
    "assertion_error", "timeout", "runtime_error", "schema_error",
    "eval_threshold", "tool_error", "auth_or_iam", "infra_error",
    "setup_error", "unknown_failure",
})

_ENUM_ALLOWLISTS: dict[str, frozenset[str]] = {
    "record_type": frozenset({"work_item", "unattributed_overhead"}),
    "measurement_status": frozenset({"measured", "partial", "calls_only", "unmeasured", "stale"}),
    "tokenomics_measurement_status": frozenset({"measured", "partial", "calls_only", "unmeasured", "stale"}),
    "pricing_basis": frozenset({"public_list_estimate_not_invoice"}),
    "pricing_completeness": frozenset({"complete", "partial", "unmeasured"}),
    "verdict": frozenset({"live-gcp-verified", "unit-test-verified", "static-check-only", "not-verifiable-in-sandbox", "verifier-blocked", "verifier-failed"}),
    "diversity_profile": frozenset({"cross-vendor", "cross-model", "single-family"}),
    "gate_layer": frozenset({"L0", "L1", "L2"}),
    "test_kind": frozenset({"unit", "integration", "adk_eval", "ces_eval", "golden", "smoke"}),
    "failure_category": VALID_FAILURE_CATEGORIES,
    "status": frozenset({"proposed", "implemented", "measuring", "verified_pass", "rollback_triggered", "invalidated_regression", "rolled_back", "rejected"}),
}


def _fields(*specs: tuple[str, str, str]) -> list[dict[str, str]]:
    """Expands compact (name, type, mode) tuples into BigQuery REST schema field dicts."""
    return [{"name": n, "type": t, "mode": m} for n, t, m in specs]


TABLE_SCHEMAS: dict[str, list[dict[str, str]]] = {
    TABLE_UNIT_ECONOMICS: _fields(
        ("snapshot_date", "DATE", "REQUIRED"), ("collected_at_utc", "TIMESTAMP", "REQUIRED"), ("window_label", "STRING", "NULLABLE"),
        ("hub_project_id", "STRING", "REQUIRED"), ("inference_project_id", "STRING", "NULLABLE"), ("repo_slug", "STRING", "REQUIRED"),
        ("pack", "STRING", "REQUIRED"), ("record_type", "STRING", "REQUIRED"), ("work_item", "STRING", "NULLABLE"),
        ("issue_number", "INTEGER", "NULLABLE"), ("pr_numbers", "INTEGER", "REPEATED"), ("measurement_status", "STRING", "REQUIRED"),
        ("tokens_complete", "BOOLEAN", "REQUIRED"), ("build_tokens", "INTEGER", "NULLABLE"), ("review_tokens", "INTEGER", "NULLABLE"),
        ("rework_tokens", "INTEGER", "NULLABLE"), ("eval_deploy_tokens", "INTEGER", "NULLABLE"), ("other_phase_tokens", "INTEGER", "NULLABLE"),
        ("total_tokens", "INTEGER", "NULLABLE"), ("model_calls", "INTEGER", "REQUIRED"), ("error_calls", "INTEGER", "REQUIRED"),
        ("phase_calls_build", "INTEGER", "REQUIRED"), ("phase_calls_review", "INTEGER", "REQUIRED"), ("phase_calls_rework", "INTEGER", "REQUIRED"),
        ("phase_calls_eval_deploy", "INTEGER", "REQUIRED"), ("review_rounds", "INTEGER", "NULLABLE"), ("rework_ratio", "FLOAT", "NULLABLE"),
        ("rework_call_ratio", "FLOAT", "NULLABLE"), ("pricing_basis", "STRING", "REQUIRED"), ("pricing_completeness", "STRING", "REQUIRED"),
        ("pricing_effective_date", "DATE", "NULLABLE"), ("estimated_cost_usd", "NUMERIC", "NULLABLE"),
        ("agent_count", "INTEGER", "REQUIRED"), ("models", "STRING", "REPEATED"),
    ),
    TABLE_PR_VERDICTS: _fields(
        ("created_at_utc", "TIMESTAMP", "REQUIRED"), ("repo_slug", "STRING", "REQUIRED"), ("pack", "STRING", "REQUIRED"),
        ("pr_number", "INTEGER", "REQUIRED"), ("issue_number", "INTEGER", "NULLABLE"), ("commit_sha", "STRING", "REQUIRED"),
        ("verdict", "STRING", "REQUIRED"), ("diversity_profile", "STRING", "REQUIRED"), ("evals_tree_sha256", "STRING", "REQUIRED"),
        ("gates_executed", "STRING", "REPEATED"), ("gates_skipped", "STRING", "REPEATED"), ("evaluation_run_count", "INTEGER", "REQUIRED"),
        ("wall_clock_sec", "INTEGER", "NULLABLE"), ("first_pass", "BOOLEAN", "NULLABLE"), ("work_item", "STRING", "NULLABLE"),
        ("tokenomics_measurement_status", "STRING", "NULLABLE"), ("tokenomics_total_tokens", "INTEGER", "NULLABLE"),
        ("tokenomics_model_calls", "INTEGER", "NULLABLE"), ("tokenomics_estimated_cost_usd", "NUMERIC", "NULLABLE"),
    ),
    TABLE_EVAL_CASES: _fields(
        ("executed_at_utc", "TIMESTAMP", "REQUIRED"), ("repo_slug", "STRING", "REQUIRED"), ("pack", "STRING", "REQUIRED"),
        ("pr_number", "INTEGER", "REQUIRED"), ("commit_sha", "STRING", "REQUIRED"), ("evals_tree_sha256", "STRING", "NULLABLE"),
        ("gate_layer", "STRING", "REQUIRED"), ("test_kind", "STRING", "REQUIRED"), ("suite_name", "STRING", "REQUIRED"),
        ("case_id", "STRING", "REQUIRED"), ("run_attempt", "INTEGER", "REQUIRED"), ("passed", "BOOLEAN", "REQUIRED"),
        ("skipped", "BOOLEAN", "REQUIRED"), ("duration_ms", "INTEGER", "NULLABLE"), ("judge_score", "FLOAT", "NULLABLE"),
        ("model_id", "STRING", "NULLABLE"), ("failure_category", "STRING", "NULLABLE"),
    ),
    TABLE_KAIZEN_PROPOSALS: _fields(
        ("repo_slug", "STRING", "REQUIRED"), ("proposal_id", "STRING", "REQUIRED"), ("proposed_at_utc", "TIMESTAMP", "REQUIRED"),
        ("ladder_step", "INTEGER", "REQUIRED"), ("upstream_candidate", "BOOLEAN", "REQUIRED"), ("target_metric", "STRING", "REQUIRED"),
        ("baseline_value", "FLOAT", "NULLABLE"), ("target_value", "FLOAT", "NULLABLE"), ("measured_value", "FLOAT", "NULLABLE"),
        ("status", "STRING", "REQUIRED"), ("implemented_pr_number", "INTEGER", "NULLABLE"),
        ("merged_at_utc", "TIMESTAMP", "NULLABLE"), ("verified_at_utc", "TIMESTAMP", "NULLABLE"),
    ),
}

MERGE_PREDICATES: dict[str, str] = {
    TABLE_UNIT_ECONOMICS: (
        "T.snapshot_date = S.snapshot_date AND T.hub_project_id = S.hub_project_id "
        "AND T.repo_slug = S.repo_slug AND T.record_type = S.record_type "
        "AND COALESCE(T.work_item, '__unattributed__') = COALESCE(S.work_item, '__unattributed__')"
    ),
    TABLE_PR_VERDICTS: "T.repo_slug = S.repo_slug AND T.pr_number = S.pr_number AND T.commit_sha = S.commit_sha",
    TABLE_EVAL_CASES: (
        "T.repo_slug = S.repo_slug AND T.pr_number = S.pr_number AND T.commit_sha = S.commit_sha "
        "AND T.gate_layer = S.gate_layer AND T.test_kind = S.test_kind "
        "AND T.suite_name = S.suite_name AND T.case_id = S.case_id AND T.run_attempt = S.run_attempt"
    ),
    TABLE_KAIZEN_PROPOSALS: "T.repo_slug = S.repo_slug AND T.proposal_id = S.proposal_id",
}


def validate_bq_identifiers(project_id: str, dataset_id: str, table_id: str) -> None:
    """Validates BigQuery project, dataset, and table identifiers before interpolating SQL."""
    if not _PROJECT_RE.fullmatch(project_id or ""):
        raise ValueError(f"Invalid BigQuery project_id: {project_id!r}")
    if not _BQ_IDENT_RE.fullmatch(dataset_id or ""):
        raise ValueError(f"Invalid BigQuery dataset_id: {dataset_id!r}")
    if not _BQ_IDENT_RE.fullmatch(table_id or ""):
        raise ValueError(f"Invalid BigQuery table_id: {table_id!r}")


def _check_clean_string(col: str, raw: Any, *, max_len: int = 160) -> str:
    """Validates a single-line Zero-PII string against column allowlist regexes and enums."""
    if not isinstance(raw, str):
        raise ValueError(f"Column '{col}' expects string, got {type(raw).__name__}.")
    clean = raw.strip()
    if "\n" in clean or "\r" in clean or "\x00" in clean or len(clean) > max_len:
        raise ValueError(f"Column '{col}' exceeds max length {max_len} or contains control chars.")
    hit = scan_for_pii_or_secrets(clean)
    if hit:
        raise ValueError(f"Column '{col}' rejected by Zero-PII filter ({hit}).")
    if col in _ENUM_ALLOWLISTS and clean not in _ENUM_ALLOWLISTS[col]:
        raise ValueError(f"Column '{col}' value {clean!r} is outside allowed enum.")
    if col in _COLUMN_REGEXES and not _COLUMN_REGEXES[col].fullmatch(clean):
        raise ValueError(f"Column '{col}' failed strict allowlist format check.")
    return clean


def _coerce_scalar(col: str, col_type: str, val: Any) -> Any:
    """Validates and normalizes one non-null BigQuery scalar value."""
    if col_type == "STRING":
        return _check_clean_string(col, val)
    if col_type in ("DATE", "TIMESTAMP"):
        s = _check_clean_string(col, val, max_len=16 if col_type == "DATE" else 40)
        if not (_DATE_RE if col_type == "DATE" else _TS_RE).fullmatch(s):
            raise ValueError(f"Column '{col}' requires valid {col_type}.")
        return s
    if col_type == "BOOLEAN":
        if not isinstance(val, bool):
            raise ValueError(f"Column '{col}' requires boolean.")
        return val
    if col_type == "INTEGER":
        if isinstance(val, bool) or not isinstance(val, int) or not (INT64_MIN <= val <= INT64_MAX):
            raise ValueError(f"Column '{col}' requires valid INT64.")
        return val
    if col_type == "FLOAT":
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"Column '{col}' requires finite float.")
        return float(val)
    if col_type == "NUMERIC":
        if isinstance(val, bool) or not isinstance(val, (int, float, str, Decimal)):
            raise ValueError(f"Column '{col}' requires numeric value.")
        try:
            dec = Decimal(str(val))
            if not dec.is_finite():
                raise ValueError(f"Column '{col}' requires finite NUMERIC value.")
            return f"{dec.quantize(Decimal('0.000001'))}"
        except (InvalidOperation, ArithmeticError) as exc:
            raise ValueError(f"Column '{col}' invalid NUMERIC value.") from exc
    raise ValueError(f"Unsupported BigQuery column type: {col_type}")


def sanitize_bq_row(table: str, row: dict[str, Any]) -> dict[str, Any]:
    """Validates a candidate BigQuery row against table schema allowlists and Zero-PII rules."""
    if table not in TABLE_SCHEMAS or not isinstance(row, dict):
        raise ValueError(f"Invalid BigQuery table or row payload for {table!r}.")
    schema = TABLE_SCHEMAS[table]
    unexpected = sorted(set(row.keys()) - {f["name"] for f in schema})
    if unexpected:
        raise ValueError(f"Unexpected columns rejected for '{table}': {unexpected}")
    cleaned: dict[str, Any] = {}
    for field in schema:
        name, ftype, mode = field["name"], field["type"], field["mode"]
        raw = row.get(name)
        if mode == "REPEATED":
            items = [] if raw is None else raw
            if not isinstance(items, list):
                raise ValueError(f"Repeated column '{name}' requires list.")
            cleaned[name] = [_coerce_scalar(name, ftype, item) for item in items[:64]]
        elif raw is None:
            if mode == "REQUIRED":
                raise ValueError(f"Required column '{name}' is missing or null for '{table}'.")
            cleaned[name] = None
        else:
            cleaned[name] = _coerce_scalar(name, ftype, raw)
    return cleaned


def merge_key_tuple(table: str, row: dict[str, Any]) -> tuple[Any, ...]:
    """Returns the canonical idempotent MERGE key tuple for local batch deduplication."""
    if table == TABLE_UNIT_ECONOMICS:
        return (row["snapshot_date"], row["hub_project_id"], row["repo_slug"], row["record_type"], row.get("work_item") or "__unattributed__")
    if table == TABLE_PR_VERDICTS:
        return (row["repo_slug"], row["pr_number"], row["commit_sha"])
    if table == TABLE_EVAL_CASES:
        return (row["repo_slug"], row["pr_number"], row["commit_sha"], row["gate_layer"], row["test_kind"], row["suite_name"], row["case_id"], row["run_attempt"])
    if table == TABLE_KAIZEN_PROPOSALS:
        return (row["repo_slug"], row["proposal_id"])
    raise ValueError(f"Unknown BigQuery target table: {table!r}")

def build_merge_sql(
    project_id: str, dataset_id: str, table: str, staging_table: str, *, staging_dataset_id: str = "", min_partition_date: str = "",
) -> str:
    """Builds a partition-bounded idempotent BigQuery Standard SQL MERGE statement (H1, L2, L4)."""
    if table not in TABLE_SCHEMAS:
        raise ValueError(f"Unknown BigQuery target table: {table!r}")
    stg_ds = staging_dataset_id.strip() or dataset_id
    validate_bq_identifiers(project_id, dataset_id, table)
    validate_bq_identifiers(project_id, stg_ds, staging_table)
    cols = [f["name"] for f in TABLE_SCHEMAS[table]]
    updates = ", ".join("T.verified_at_utc = COALESCE(T.verified_at_utc, S.verified_at_utc)" if (table == TABLE_KAIZEN_PROPOSALS and c == "verified_at_utc") else f"T.{c} = S.{c}" for c in cols)
    predicate = MERGE_PREDICATES[table]
    if min_partition_date and _DATE_RE.fullmatch(min_partition_date):
        part_clause = {TABLE_UNIT_ECONOMICS: f"T.snapshot_date >= DATE '{min_partition_date}'", TABLE_PR_VERDICTS: f"T.created_at_utc >= TIMESTAMP '{min_partition_date}T00:00:00Z'", TABLE_EVAL_CASES: f"T.executed_at_utc >= TIMESTAMP '{min_partition_date}T00:00:00Z'"}.get(table)
        if part_clause:
            predicate = f"{part_clause} AND {predicate}"
    col_list, val_list = ", ".join(cols), ", ".join(f"S.{c}" for c in cols)
    return f"MERGE `{project_id}.{dataset_id}.{table}` AS T\nUSING `{project_id}.{stg_ds}.{staging_table}` AS S\nON {predicate}\nWHEN MATCHED THEN UPDATE SET {updates}\nWHEN NOT MATCHED THEN INSERT ({col_list}) VALUES ({val_list})"
