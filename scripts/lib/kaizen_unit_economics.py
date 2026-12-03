"""Deterministic per-Issue and per-PR Unit Economics rollup engine (ADR-023).

Joins Scion Track 1 `usage --by agent,model --json` rows against `scion list --deleted --format json`
agent labels strictly by agent_id (zero transcript regex scraping), enforces strict canonical
work_item patterns (H6/M2), detects missing/truncated agent metadata and window clipping (H3/M1),
and preserves nullable Track 1 semantics across build, review, rework, verification, and overhead.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import re
from typing import Any

from scripts.lib.kaizen_pricing import (
    PRICING_BASIS,
    estimate_row_cost_usd,
    load_pricing_card,
    normalize_model_name,
    opt_nonneg_int,
)
from scripts.lib.kaizen_repo_sources import clean_token_str
from scripts.lib.kaizen_unit_accumulator import WorkItemAccumulator, index_prs, pr_review_rounds

PHASE_TO_BUCKET: dict[str, str] = {
    "build": "build", "review": "review", "rework": "rework",
    "security": "eval_deploy", "qa": "eval_deploy", "eval": "eval_deploy", "deploy": "eval_deploy",
}
WORK_ITEM_PATTERN = r"^(?:issue|pr)-[1-9]\d{0,9}$|^wave-\d{1,4}-[a-z0-9]{1,16}$"
WORK_ITEM_RE = re.compile(WORK_ITEM_PATTERN)
_ASCII_POS_INT_RE = re.compile(r"^[1-9]\d{0,9}$")
_ISSUE_ANCHOR_RE = re.compile(r"^issue-([1-9]\d{0,9})$")
_PR_ANCHOR_RE = re.compile(r"^pr-([1-9]\d{0,9})$")
_STATUS_SEVERITY = {"unmeasured": 0, "calls_only": 1, "partial": 2, "stale": 3, "measured": 4}


def _safe_int(value: Any) -> int:
    """Converts a call counter safely to a non-negative integer."""
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _parse_iso_utc(raw: Any) -> dt.datetime | None:
    """Parses an ISO-8601 timestamp to UTC for window-clipping comparisons (M1)."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed.astimezone(dt.timezone.utc)


def _extract_summable_tokens(tokens: dict[str, Any] | None) -> tuple[int | None, bool]:
    """Returns (summable_tokens_or_None, row_has_null_bucket) preserving core-bucket nullity (H1)."""
    if not isinstance(tokens, dict):
        return None, True
    in_tok, out_tok = opt_nonneg_int(tokens.get("input")), opt_nonneg_int(tokens.get("output"))
    cr_tok, cw_tok = opt_nonneg_int(tokens.get("cache_read")), opt_nonneg_int(tokens.get("cache_write"))
    unknown_ev = tokens.get("unknown_events")
    has_unknown_map = isinstance(unknown_ev, dict) and any(unknown_ev.values())
    direct = opt_nonneg_int(tokens.get("summable_tokens"))
    known = [v for v in (in_tok, out_tok, cr_tok, cw_tok) if v is not None]
    summable = direct if direct is not None else (sum(known) if known else None)
    # Mark row partial whenever either core bucket (input/output) is null or unknown_events is set.
    row_has_null = (summable is None) or (in_tok is None) or (out_tok is None) or has_unknown_map
    return summable, row_has_null


def _index_agents(agents: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Builds primary agent_id index and secondary slug/name index for deterministic lookups."""
    by_id: dict[str, dict[str, Any]] = {}
    by_slug: dict[str, dict[str, Any]] = {}
    for ag in agents:
        if not isinstance(ag, dict):
            continue
        if aid := str(ag.get("id") or "").strip():
            by_id[aid] = ag
        for alt in (str(ag.get("slug") or "").strip(), str(ag.get("name") or "").strip()):
            if alt and alt not in by_slug:
                by_slug[alt] = ag
    return by_id, by_slug


def _worse_status(first: str, second: str) -> str:
    """Returns the more conservative measurement_status so upstream 'measured' cannot hide local gaps (L4)."""
    if first not in _STATUS_SEVERITY:
        return second if second in _STATUS_SEVERITY else "unmeasured"
    if second not in _STATUS_SEVERITY:
        return first
    return first if _STATUS_SEVERITY[first] <= _STATUS_SEVERITY[second] else second


def _build_work_item_entry(
    wi_key: str, acc: WorkItemAccumulator,
    prs_by_issue: dict[int, list[dict[str, Any]]], prs_by_num: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    """Finalizes one attributed work_item rollup dictionary matching kaizen-snapshot.schema.json."""
    m_iss, m_pr = _ISSUE_ANCHOR_RE.match(wi_key), _PR_ANCHOR_RE.match(wi_key)
    issue_num = int(m_iss.group(1)) if m_iss else None
    pr_nums: set[int] = set(acc.labeled_prs) | ({int(m_pr.group(1))} if m_pr else set())
    linked_prs = list(prs_by_issue.get(issue_num, [])) if issue_num is not None else []
    pr_nums.update(int(p["number"]) for p in linked_prs)
    for pn in sorted(pr_nums):
        if pn in prs_by_num and prs_by_num[pn] not in linked_prs:
            linked_prs.append(prs_by_num[pn])
    # Take max of GitHub reviews and executed review-phase agents so PAT self-PR comments count accurately (Q02-F4).
    pr_rounds = sum(pr_review_rounds(p) for p in linked_prs) if linked_prs else None
    rev_agents = len(acc.review_agents)
    review_rounds = max(pr_rounds or 0, rev_agents) if (pr_rounds is not None or rev_agents > 0) else None
    est_cost, comp = acc.cost_summary()
    return {
        "work_item": wi_key, "issue_number": issue_num, "pr_numbers": sorted(pr_nums),
        "measurement_status": acc.status(), "tokens_complete": acc.tokens_complete(),
        "pricing_basis": PRICING_BASIS, "pricing_completeness": comp,
        "build_tokens": acc.bucket_val("build"), "review_tokens": acc.bucket_val("review"),
        "rework_tokens": acc.bucket_val("rework"), "eval_deploy_tokens": acc.bucket_val("eval_deploy"),
        "other_phase_tokens": acc.bucket_val("other"), "total_tokens": acc.total_tokens(),
        "model_calls": acc.model_calls, "error_calls": acc.error_calls,
        "phase_calls": dict(acc.calls_by_bucket), "review_rounds": review_rounds,
        "rework_ratio": acc.rework_ratio(), "rework_call_ratio": acc.rework_call_ratio(),
        "estimated_cost_usd": est_cost, "agents": sorted(acc.agents)[:40], "models": sorted(acc.models)[:20],
    }


def build_unit_economics(
    usage_payload: dict[str, Any] | None,
    agents: list[dict[str, Any]],
    prs: list[dict[str, Any]] | None = None,
    *,
    since: str = "7d",
    pricing_path: pathlib.Path | None = None,
    agents_status: str = "ok",
    usage_limit: int = 500,
    agents_count_limit: int = 500,
) -> dict[str, Any] | None:
    """Joins agent-model usage rows with agent labels and PR metadata into a schema-valid rollup."""
    if not isinstance(usage_payload, dict):
        return None
    card = load_pricing_card(pricing_path)
    raw_rows = usage_payload.get("groups") if isinstance(usage_payload.get("groups"), list) else (
        usage_payload.get("rows") if isinstance(usage_payload.get("rows"), list) else []
    )
    by_id, by_slug = _index_agents(agents)
    prs_by_issue, prs_by_num = index_prs(prs or [])
    win_since = _parse_iso_utc((usage_payload.get("window") or {}).get("since") if isinstance(usage_payload.get("window"), dict) else None)

    items: dict[str, WorkItemAccumulator] = {}
    overhead = WorkItemAccumulator()
    unpriced, attr_agents, unattr_agents = set(), set(), set()
    notes: list[str] = []
    unresolved_rows = invalid_wi_rows = clipped_agents = 0

    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        aid, model_raw = str(row.get("agent_id") or "").strip(), str(row.get("model") or "").strip()
        calls, err_calls, null_ev = _safe_int(row.get("calls")), _safe_int(row.get("error_calls")), _safe_int(row.get("null_token_events"))
        tokens = row.get("tokens") if isinstance(row.get("tokens"), dict) else None
        summable, row_has_null = _extract_summable_tokens(tokens)
        row_cost, priced, cost_partial, row_note = estimate_row_cost_usd(model_raw, tokens, card)
        if model_raw and not priced:
            unpriced.add(normalize_model_name(model_raw) or model_raw)
        if row_note and row_note not in notes:
            notes.append(row_note)

        ag = by_id.get(aid) or by_slug.get(aid)
        if ag is None and (calls > 0 or summable is not None):
            unresolved_rows += 1
        created_utc = _parse_iso_utc((ag or {}).get("created"))
        clipped = bool(win_since and created_utc and created_utc < win_since)
        if clipped:
            clipped_agents += 1

        labels = ag.get("labels", {}) if isinstance(ag, dict) and isinstance(ag.get("labels"), dict) else {}
        slug = clean_token_str((ag or {}).get("slug") or (ag or {}).get("name") or aid, 80)
        wi_raw = clean_token_str(labels.get("work_item") or "", 64).lower()
        phase = str(labels.get("work_phase") or "").strip().lower()
        pr_raw = str(labels.get("pr_number") or "").strip()
        pr_lbl = int(pr_raw) if _ASCII_POS_INT_RE.fullmatch(pr_raw) else None

        if wi_raw and WORK_ITEM_RE.fullmatch(wi_raw):
            attr_agents.add(slug or aid)
            items.setdefault(wi_raw, WorkItemAccumulator()).add(
                PHASE_TO_BUCKET.get(phase, "other"), slug, model_raw, calls, err_calls, null_ev,
                summable, row_has_null, row_cost, cost_partial, pr_lbl, clipped,
            )
        else:
            if wi_raw:
                invalid_wi_rows += 1
            unattr_agents.add(slug or aid or "unknown")
            overhead.add("other", slug, model_raw, calls, err_calls, null_ev, summable, row_has_null, row_cost, cost_partial, None, clipped)

    by_wi = [_build_work_item_entry(k, items[k], prs_by_issue, prs_by_num) for k in sorted(items)]
    ov_cost, all_accs = overhead.cost_summary()[0], [*items.values(), overhead]
    known_tok = [t for a in all_accs if (t := a.total_tokens()) is not None]
    known_usd = [c for a in all_accs if (c := a.cost_summary()[0]) is not None]
    truncated = bool(usage_payload.get("truncated", False)) or (len(raw_rows) >= usage_limit) or (len(agents) >= agents_count_limit)
    meta_incomplete = (agents_status != "ok") or truncated or (unresolved_rows > 0)

    local_st = (
        "partial" if (known_tok and (meta_incomplete or any(not a.tokens_complete() for a in all_accs if a.model_calls > 0 or a.total_tokens() is not None)))
        else ("measured" if known_tok else ("calls_only" if sum(a.model_calls for a in all_accs) > 0 else "unmeasured"))
    )
    up_st = str(usage_payload.get("measurement_status") or "").strip().lower()
    overall_st = _worse_status(up_st, local_st) if up_st in _STATUS_SEVERITY else local_st
    if _safe_int(usage_payload.get("stale_agents", 0)) > 0:
        overall_st = _worse_status(overall_st, "stale")
        notes.append("Upstream Scion reported stale_agents > 0 in this window.")
    if agents_status != "ok":
        notes.append(f"Agent label metadata was unavailable (status={agents_status}). Attribution is incomplete.")
    if truncated:
        notes.append("Usage or agent listing reached query limit. Narrow the time window or split queries.")
    if unresolved_rows > 0:
        notes.append(f"{unresolved_rows} usage row(s) had no matching agent metadata and fell into unattributed_overhead.")
    if invalid_wi_rows > 0:
        notes.append(f"{invalid_wi_rows} row(s) carried non-canonical work_item labels and routed to unattributed_overhead.")
    if clipped_agents > 0:
        notes.append(f"{clipped_agents} usage row(s) belong to agents created before the query window (window-clipped).")
    if unpriced:
        notes.append(f"Unpriced models left as null USD: {', '.join(sorted(unpriced)[:8])}.")

    tokens_complete = bool(known_tok) and (not meta_incomplete) and all(
        a.tokens_complete() for a in all_accs if (a.model_calls > 0 or a.total_tokens() is not None)
    )
    return {
        "window": clean_token_str(since, 32), "pricing_basis": PRICING_BASIS,
        "pricing_effective_date": card["effective_date"], "measurement_status": overall_st,
        "truncated": truncated,
        "totals": {
            "summable_tokens": sum(known_tok) if known_tok else None, "tokens_complete": tokens_complete,
            "model_calls": sum(a.model_calls for a in all_accs), "error_calls": sum(a.error_calls for a in all_accs),
            "estimated_cost_usd": round(sum(known_usd), 6) if known_usd else None,
            "attributed_work_items": len(by_wi), "attributed_agents": len(attr_agents), "unattributed_agents": len(unattr_agents),
        },
        "unattributed_overhead": {
            "summable_tokens": overhead.total_tokens(), "model_calls": overhead.model_calls,
            "error_calls": overhead.error_calls, "estimated_cost_usd": ov_cost,
            "agent_count": len(unattr_agents), "agent_slugs": sorted(overhead.agents)[:40],
        },
        "by_work_item": by_wi, "unpriced_models": sorted(unpriced)[:20], "source_notes": [n[:240] for n in notes[:12]],
    }
