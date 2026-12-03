"""Zero-PII row normalizers for Kaizen snapshots, PR Verdicts, and proposal lifecycles (ADR-024).

Converts local factory JSON artifacts into strict allowlisted rows matching `bq_schema.py`,
preserving timezone-aware BRT snapshot dates (M5, L4), caller-supplied pack defaults (M4),
and strict boolean/integer coercion (L5).
"""
from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from scripts.lib.bq_eval_parsers import (
    classify_failure_category,
    normalize_utc_timestamp,
    parse_eval_report,
    parse_junit_xml,
)
from scripts.lib.bq_pii import strict_bool, strict_opt_int
from scripts.lib.bq_schema import (
    TABLE_KAIZEN_PROPOSALS,
    TABLE_PR_VERDICTS,
    TABLE_UNIT_ECONOMICS,
    sanitize_bq_row,
)

PASSING_VERDICTS = frozenset({
    "live-gcp-verified", "unit-test-verified", "static-check-only", "not-verifiable-in-sandbox",
})

__all__ = [
    "classify_failure_category",
    "normalize_kaizen_proposal_rows",
    "normalize_pr_verdict_row",
    "normalize_unit_economics_rows",
    "parse_eval_report",
    "parse_junit_xml",
]


def _local_snapshot_date(collected_utc: str, time_zone: str) -> str:
    """Converts collected_at_utc into the configured factory operational date (M5)."""
    parsed = dt.datetime.fromisoformat(collected_utc.replace("Z", "+00:00"))
    try:
        tz = ZoneInfo(time_zone or "America/Sao_Paulo")
    except ZoneInfoNotFoundError:
        tz = dt.timezone.utc
    return parsed.astimezone(tz).date().isoformat()


def normalize_unit_economics_rows(
    snapshot: dict[str, Any],
    *,
    hub_project_id: str,
    inference_project_id: str = "",
    repo_slug: str,
    pack: str,
) -> list[dict[str, Any]]:
    """Extracts sanitized `unit_economics_work_items` rows from a Kaizen snapshot dict."""
    ue = snapshot.get("unit_economics")
    if not isinstance(ue, dict):
        return []
    collected = normalize_utc_timestamp(snapshot.get("collected_at_utc"))
    snap_date = _local_snapshot_date(collected, str(snapshot.get("time_zone") or "America/Sao_Paulo"))
    window_label = str(ue.get("window") or "").strip()[:32] or None
    pricing_basis = str(ue.get("pricing_basis") or "public_list_estimate_not_invoice")
    pricing_date = str(ue.get("pricing_effective_date") or "").strip() or None
    inf_proj = inference_project_id.strip() or str(
        ((snapshot.get("gcp_observability") or {}).get("inference_monitoring") or {}).get("project_id") or ""
    ).strip() or None
    rows: list[dict[str, Any]] = []

    for item in ue.get("by_work_item") or []:
        if not isinstance(item, dict):
            continue
        pcalls = item.get("phase_calls") if isinstance(item.get("phase_calls"), dict) else {}
        rows.append(sanitize_bq_row(TABLE_UNIT_ECONOMICS, {
            "snapshot_date": snap_date, "collected_at_utc": collected, "window_label": window_label,
            "hub_project_id": hub_project_id, "inference_project_id": inf_proj,
            "repo_slug": repo_slug, "pack": pack, "record_type": "work_item",
            "work_item": item.get("work_item"), "issue_number": strict_opt_int(item.get("issue_number"), "issue_number"),
            "pr_numbers": [strict_opt_int(p, "pr_numbers") for p in (item.get("pr_numbers") or []) if p is not None],
            "measurement_status": item.get("measurement_status") or "unmeasured",
            "tokens_complete": strict_bool(item.get("tokens_complete"), "tokens_complete", default=False),
            "build_tokens": strict_opt_int(item.get("build_tokens"), "build_tokens"),
            "review_tokens": strict_opt_int(item.get("review_tokens"), "review_tokens"),
            "rework_tokens": strict_opt_int(item.get("rework_tokens"), "rework_tokens"),
            "eval_deploy_tokens": strict_opt_int(item.get("eval_deploy_tokens"), "eval_deploy_tokens"),
            "other_phase_tokens": strict_opt_int(item.get("other_phase_tokens"), "other_phase_tokens"),
            "total_tokens": strict_opt_int(item.get("total_tokens"), "total_tokens"),
            "model_calls": strict_opt_int(item.get("model_calls"), "model_calls") or 0,
            "error_calls": strict_opt_int(item.get("error_calls"), "error_calls") or 0,
            "phase_calls_build": strict_opt_int(pcalls.get("build"), "phase_calls_build") or 0,
            "phase_calls_review": strict_opt_int(pcalls.get("review"), "phase_calls_review") or 0,
            "phase_calls_rework": strict_opt_int(pcalls.get("rework"), "phase_calls_rework") or 0,
            "phase_calls_eval_deploy": strict_opt_int(pcalls.get("eval_deploy"), "phase_calls_eval_deploy") or 0,
            "review_rounds": strict_opt_int(item.get("review_rounds"), "review_rounds"),
            "rework_ratio": item.get("rework_ratio"), "rework_call_ratio": item.get("rework_call_ratio"),
            "pricing_basis": pricing_basis, "pricing_completeness": item.get("pricing_completeness") or "unmeasured",
            "pricing_effective_date": pricing_date, "estimated_cost_usd": item.get("estimated_cost_usd"),
            "agent_count": len(item.get("agents") or []), "models": list(item.get("models") or []),
        }))

    ov = ue.get("unattributed_overhead")
    if isinstance(ov, dict) and ((strict_opt_int(ov.get("model_calls"), "model_calls") or 0) > 0 or ov.get("summable_tokens") is not None):
        ov_tok, ov_cost = strict_opt_int(ov.get("summable_tokens"), "total_tokens"), ov.get("estimated_cost_usd")
        rows.append(sanitize_bq_row(TABLE_UNIT_ECONOMICS, {
            "snapshot_date": snap_date, "collected_at_utc": collected, "window_label": window_label,
            "hub_project_id": hub_project_id, "inference_project_id": inf_proj,
            "repo_slug": repo_slug, "pack": pack, "record_type": "unattributed_overhead",
            "work_item": None, "issue_number": None, "pr_numbers": [],
            "measurement_status": str(ue.get("measurement_status") or ("measured" if ov_tok is not None else "calls_only")),
            "tokens_complete": strict_bool((ue.get("totals") or {}).get("tokens_complete"), "tokens_complete", default=False),
            "build_tokens": None, "review_tokens": None, "rework_tokens": None,
            "eval_deploy_tokens": None, "other_phase_tokens": ov_tok, "total_tokens": ov_tok,
            "model_calls": strict_opt_int(ov.get("model_calls"), "model_calls") or 0,
            "error_calls": strict_opt_int(ov.get("error_calls"), "error_calls") or 0,
            "phase_calls_build": 0, "phase_calls_review": 0, "phase_calls_rework": 0, "phase_calls_eval_deploy": 0,
            "review_rounds": None, "rework_ratio": None, "rework_call_ratio": None,
            "pricing_basis": pricing_basis, "pricing_completeness": "complete" if ov_cost is not None else "unmeasured",
            "pricing_effective_date": pricing_date, "estimated_cost_usd": ov_cost,
            "agent_count": strict_opt_int(ov.get("agent_count"), "agent_count") or len(ov.get("agent_slugs") or []), "models": [],
        }))
    return rows


def normalize_pr_verdict_row(
    verdict: dict[str, Any],
    *,
    repo_slug: str,
    default_pack: str = "generic",
    wall_clock_sec: int | None = None,
    first_pass: bool | None = None,
) -> dict[str, Any]:
    """Transforms a validated Contract 5 Verdict dict into a sanitized `pr_verdicts` row (M4)."""
    tok = verdict.get("tokenomics_summary") if isinstance(verdict.get("tokenomics_summary"), dict) else {}
    issue_num = strict_opt_int(verdict.get("issue_number"), "issue_number")
    work_item = tok.get("work_item") or (f"issue-{issue_num}" if issue_num is not None else None)
    verdict_val = str(verdict["verdict"])
    eff_first_pass = first_pass
    if eff_first_pass is None and tok.get("review_rounds") is not None:
        rounds = strict_opt_int(tok.get("review_rounds"), "review_rounds")
        if rounds is not None:
            eff_first_pass = (verdict_val in PASSING_VERDICTS) and (rounds <= 1)
    return sanitize_bq_row(TABLE_PR_VERDICTS, {
        "created_at_utc": normalize_utc_timestamp(verdict.get("created_at_utc")),
        "repo_slug": repo_slug,
        "pack": str(verdict.get("pack") or default_pack),
        "pr_number": strict_opt_int(verdict["pr_number"], "pr_number") or 0,
        "issue_number": issue_num,
        "commit_sha": str(verdict["commit_sha"]).lower(),
        "verdict": verdict_val,
        "diversity_profile": str(verdict["diversity_profile"]),
        "evals_tree_sha256": str(verdict["evals_tree_sha256"]).lower(),
        "gates_executed": list(verdict.get("gates_executed") or []),
        "gates_skipped": list(verdict.get("gates_skipped") or []),
        "evaluation_run_count": len(verdict.get("evaluation_run_ids") or []),
        "wall_clock_sec": wall_clock_sec,
        "first_pass": eff_first_pass,
        "work_item": work_item,
        "tokenomics_measurement_status": tok.get("measurement_status"),
        "tokenomics_total_tokens": strict_opt_int(tok.get("total_tokens"), "tokenomics_total_tokens"),
        "tokenomics_model_calls": strict_opt_int(tok.get("model_calls"), "tokenomics_model_calls"),
        "tokenomics_estimated_cost_usd": tok.get("estimated_cost_usd"),
    })


def normalize_kaizen_proposal_rows(
    proposals: list[dict[str, Any]],
    verifications: list[dict[str, Any]] | None,
    *,
    repo_slug: str,
    verified_at_utc: str | None = None,
) -> list[dict[str, Any]]:
    """Merges Kaizen proposal records with latest verification outcomes, converting BRT dates to UTC (L4)."""
    ver_by_id = {str(v["proposal_id"]): v for v in (verifications or []) if isinstance(v, dict) and v.get("proposal_id")}
    rows: list[dict[str, Any]] = []
    for prop in proposals:
        if not isinstance(prop, dict) or not prop.get("proposal_id"):
            continue
        pid = str(prop["proposal_id"])
        ver = ver_by_id.get(pid, {})
        rb = prop.get("rollback_criterion") if isinstance(prop.get("rollback_criterion"), dict) else {}
        status = str(ver.get("status") or prop.get("status") or "proposed")
        is_terminal = status in ("verified_pass", "rollback_triggered", "invalidated_regression", "rolled_back")
        merged_raw = prop.get("merged_at_utc")
        impl_pr = strict_opt_int(ver.get("implemented_pr_number") if ver.get("implemented_pr_number") is not None else prop.get("implemented_pr_number"), "implemented_pr_number")
        rows.append(sanitize_bq_row(TABLE_KAIZEN_PROPOSALS, {
            "repo_slug": repo_slug, "proposal_id": pid,
            "proposed_at_utc": normalize_utc_timestamp(prop.get("created_date_brt"), date_tz="America/Sao_Paulo"),
            "ladder_step": strict_opt_int(prop.get("ladder_step"), "ladder_step") or 1,
            "upstream_candidate": strict_bool(prop.get("upstream_candidate"), "upstream_candidate", default=False),
            "target_metric": str(prop.get("target_metric") or "avg_review_rounds"),
            "baseline_value": float(prop["baseline_value"]) if prop.get("baseline_value") is not None else None,
            "target_value": float(rb["target_value"]) if rb.get("target_value") is not None else None,
            "measured_value": float(ver["measured_value"]) if ver.get("measured_value") is not None else None,
            "status": status, "implemented_pr_number": impl_pr,
            "merged_at_utc": normalize_utc_timestamp(merged_raw) if merged_raw else None,
            "verified_at_utc": normalize_utc_timestamp(verified_at_utc) if (is_terminal and verified_at_utc) else None,
        }))
    return rows
