"""Orchestrator for 0-token Kaizen telemetry collection, closed-loop proposal verification, and snapshot history.

Combines Tier A sources, Day-2 repo drift detection, dated snapshot history deltas, and
deterministic proposal verification (`verified_pass` / `rollback_triggered` / `invalidated_regression`).
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import uuid
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from scripts.lib.io_utils import atomic_write_bytes, safe_write_text_no_symlink
from scripts.lib.kaizen_feedback import (
    MAX_DEFERRED_DIRECTIVES,
    _prune_conversation_cursors,
    collect_operator_feedback,
    extract_feedback_ids,
    filter_active_deferred_directives,
    merge_seen_directive_ids,
)
from scripts.lib.kaizen_sources import (
    HttpGetFn,
    RunCmdFn,
    collect_control_plane,
    collect_github_ci,
    collect_hub_metrics,
    collect_scratchpad,
    default_http_get,
    default_run_cmd,
)
from scripts.lib.kaizen_usage import (
    collect_agent_model_usage,
    collect_agents_with_deleted,
    collect_github_prs_for_attribution,
    collect_tokenomics_usage,
)
from scripts.lib.kaizen_verifier import (
    KAIZEN_REF_RE,
    _parse_iso,
    load_kaizen_state,
    load_latest_prior_snapshot,
    load_proposals,
    verify_proposals,
    write_proposal_state,
)
from scripts.lib.pr_cost_estimate import build_unit_economics
from scripts.lib.schema_validator import validate_against_schema

EXIT_CODE_IDLE = 3
_URGENT_PROPOSAL_STATUSES = frozenset({"rollback_triggered", "invalidated_regression", "regressed_standing"})
_TERMINAL_PRUNE_STATUSES = frozenset({"retired", "superseded", "reverted", "rejected"})
_DIRECTIVE_REF_LINE_RE = re.compile(r"(?im)^\s*(?:[-*]\s+)?Directive-Refs?\s*:\s*(.+)$")
_DIRECTIVE_REF_TOKEN_RE = re.compile(r"(?:msg|dec):[A-Za-z0-9_.:/@-]{1,116}", re.I)


def _extract_merged_pr_directive_refs(merged_prs: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Extracts `Directive-Ref(s):` IDs strictly from human-reviewed PR bodies carrying a `Kaizen-Ref:` trailer."""
    refs: dict[str, int] = {}
    for pr in merged_prs:
        if not isinstance(pr, dict):
            continue
        pr_num = pr.get("number")
        if not isinstance(pr_num, int) or isinstance(pr_num, bool) or pr_num < 1:
            continue
        # Ignore titles and commit messages so a worker cannot bury a suppression trailer inside a routine PR.
        body = str(pr.get("body") or "")
        if not KAIZEN_REF_RE.search(body):
            continue
        for rhs in _DIRECTIVE_REF_LINE_RE.findall(body):
            for match in _DIRECTIVE_REF_TOKEN_RE.findall(rhs.replace("`", "")):
                cleaned = match.rstrip(".:,;)").strip()
                if cleaned:
                    prefix, _, rest = cleaned.partition(":")
                    refs.setdefault(f"{prefix.lower()}:{rest}", pr_num)
    return refs


def _safe_nonneg_int(value: Any) -> int:
    """Converts a numeric value into a non-negative integer while ignoring booleans."""
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _is_kaizen_self_agent(slug: str, extra_excluded: set[str] | None = None) -> bool:
    """Returns True for ephemeral Kaizen analysts and Coordinators so self-wakes never loop."""
    norm = slug.strip().lower()
    if not norm:
        return False
    if extra_excluded and norm in extra_excluded:
        return True
    return (
        norm == "coordinator"
        or norm.endswith("-coordinator")
        or norm.startswith("kaizen-")
        or "kaizen-analyst" in norm
    )


def _load_configured_coordinator_slugs(repo_dir: pathlib.Path | None) -> set[str]:
    """Reads optional custom kaizen.coordinator_agent slugs from .factory/[*/]factory.yaml."""
    slugs: set[str] = set()
    if not (repo_dir and repo_dir.is_dir()):
        return slugs
    factory_dir = repo_dir / ".factory"
    if not factory_dir.is_dir():
        return slugs
    candidates = [factory_dir / "factory.yaml", *sorted(factory_dir.glob("*/factory.yaml"))]
    try:
        import yaml
    except ImportError:
        return slugs
    for path in candidates:
        if not path.is_file() or path.is_symlink():
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if isinstance(data, dict):
            kz = data.get("kaizen")
            if isinstance(kz, dict) and isinstance(kz.get("coordinator_agent"), str) and kz["coordinator_agent"].strip():
                slugs.add(kz["coordinator_agent"].strip().lower())
    return slugs


def _load_configured_operator_senders(
    repo_dir: pathlib.Path | None,
    coordinator_slug: str | None = None,
) -> tuple[list[str], bool, list[str]]:
    """Reads optional `kaizen.operator_senders` allowlist and fails closed in unresolved monorepos."""
    if not (repo_dir and repo_dir.is_dir()):
        return [], False, []
    factory_dir = repo_dir / ".factory"
    if not factory_dir.is_dir():
        return [], False, []
    candidates = [factory_dir / "factory.yaml", *sorted(factory_dir.glob("*/factory.yaml"))]
    valid_paths = [p for p in candidates if p.is_file() and not p.is_symlink()]
    if not valid_paths:
        return [], False, []
    try:
        import yaml
    except ImportError:
        return [], False, []
    target_slug = (coordinator_slug or "").strip().lower()
    entries: list[tuple[str, list[str]]] = []
    for path in valid_paths:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("kaizen"), dict):
            continue
        kz = data["kaizen"]
        # Match schemas/factory.schema.json default `coordinator` when coordinator_agent is omitted.
        coord = str(kz.get("coordinator_agent") or "").strip().lower() or "coordinator"
        raw_ops = kz.get("operator_senders")
        ops = [str(s).strip() for s in raw_ops if isinstance(s, str) and s.strip()] if isinstance(raw_ops, list) else []
        entries.append((coord, ops))
    if not entries:
        return [], False, []
    any_ops = any(bool(ops) for _, ops in entries)
    if target_slug:
        matches = [ops for coord, ops in entries if coord == target_slug]
        if len(matches) == 1:
            return matches[0], bool(matches[0]), []
        if len(matches) > 1:
            if any_ops:
                return [], True, [
                    f"operator_feedback: ambiguous coordinator_agent '{target_slug}' in monorepo, failing closed on operator_senders"
                ]
            return [], False, []
    if len(entries) == 1:
        return entries[0][1], bool(entries[0][1]), []
    if any_ops:
        label = target_slug or "<unset>"
        return [], True, [
            f"operator_feedback: unresolved monorepo coordinator_agent '{label}' with kaizen.operator_senders configured, failing closed"
        ]
    return [], False, []


def _is_path_inside(candidate: pathlib.Path | None, root: pathlib.Path | None) -> bool:
    """Returns True when candidate resolves inside root (used to untrust shared scratchpad files)."""
    if candidate is None or root is None:
        return False
    try:
        candidate.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except (OSError, ValueError):
        return False


def _advance_iso(existing: str | None, pending: str | None) -> str | None:
    """Returns pending when it is a valid UTC timestamp at or after existing, else existing."""
    if not pending:
        return existing
    p_dt = _parse_iso(pending)
    if p_dt is None:
        return existing
    e_dt = _parse_iso(existing) if existing else None
    if e_dt is None or p_dt >= e_dt:
        return pending
    return existing


def ack_pending_feedback(state_path: pathlib.Path, *, run_id: str) -> tuple[str | None, int, bool]:
    """Promotes pending operator feedback cursors, IDs, and deferred directives matching `run_id`.

    Returns `(cursor_utc, acked_count, applied)`. Skips as a no-op when no pending run exists,
    raises ValueError on `run_id` mismatch or symlinked state path, and preserves proposals untouched.
    """
    if state_path.is_symlink():
        raise ValueError(f"Refusing to read or write through symlink: {state_path}")
    state = load_kaizen_state(state_path)
    expected_run_id = state["pending_run_id"]
    if not expected_run_id:
        return state["feedback_cursor_utc"] or state["decisions_cursor_utc"], 0, False
    clean_run_id = (run_id or "").strip()
    if clean_run_id != expected_run_id:
        raise ValueError(f"Pending feedback run_id mismatch: expected '{expected_run_id}', got '{clean_run_id or '<empty>'}'.")

    next_fb_cursor = _advance_iso(state["feedback_cursor_utc"], state["pending_feedback_cursor_utc"])
    next_dec_cursor = _advance_iso(state["decisions_cursor_utc"], state["pending_decisions_cursor_utc"])
    merged_conv_cursors = dict(state["conversation_cursors"])
    for cid, pending_ts in state["pending_conversation_cursors"].items():
        advanced = _advance_iso(merged_conv_cursors.get(cid), pending_ts)
        if advanced:
            merged_conv_cursors[cid] = advanced
    next_conv_cursors = _prune_conversation_cursors(merged_conv_cursors)

    pending_ids = state["pending_directive_ids"]
    next_acked = merge_seen_directive_ids(state["acked_directive_ids"], pending_ids)

    # Retain unproposed explicit directives strictly in Coordinator-private state for tier (2b) carry-over.
    deferred_by_id: dict[str, dict[str, Any]] = {}
    for item in (*state["deferred_directives"], *state["pending_explicit_directives"]):
        if not isinstance(item, dict) or item.get("already_proposed") is True:
            continue
        iid = str(item.get("id") or "").strip()
        if iid:
            deferred_by_id[iid] = {**item, "already_proposed": False}
    # Retain up to 2x cap across ack so the next collector run evicts resolved items before logging true cap overflows.
    next_deferred = sorted(
        deferred_by_id.values(),
        key=lambda it: (str(it.get("ts_utc") or ""), str(it.get("id") or "")),
        reverse=True,
    )[: MAX_DEFERRED_DIRECTIVES * 2]

    proposals_list = list(state["proposals"].values())
    write_proposal_state(
        state_path,
        proposals_list,
        feedback_cursor_utc=next_fb_cursor,
        conversation_cursors=next_conv_cursors or None,
        conversation_failures=state["conversation_failures"] or None,
        decisions_cursor_utc=next_dec_cursor,
        acked_directive_ids=next_acked or None,
        deferred_directives=next_deferred or None,
        pending_run_id=None,
        pending_feedback_cursor_utc=None,
        pending_conversation_cursors=None,
        pending_decisions_cursor_utc=None,
        pending_directive_ids=None,
        pending_explicit_directives=None,
    )
    return next_fb_cursor or next_dec_cursor, len(pending_ids), True


def _extract_work_item_calls(snapshot: dict[str, Any], excluded: set[str] | None = None) -> dict[str, int]:
    """Extracts per-work-item model_calls for non-self delivery agents (WK-008 safe)."""
    ue = snapshot.get("unit_economics")
    if not isinstance(ue, dict):
        return {}
    by_wi: dict[str, int] = {}
    for item in ue.get("by_work_item") or []:
        if not isinstance(item, dict):
            continue
        wi = str(item.get("work_item") or "").strip()
        if not wi:
            continue
        agents = [str(s).strip() for s in (item.get("agents") or []) if isinstance(s, str) and s.strip()]
        if agents and all(_is_kaizen_self_agent(a, excluded) for a in agents):
            continue
        by_wi[wi] = by_wi.get(wi, 0) + _safe_nonneg_int(item.get("model_calls"))
    return by_wi


def _extract_fallback_model_calls(snapshot: dict[str, Any]) -> int:
    """Extracts fallback API call totals when unit_economics is unavailable (WK-008 safe)."""
    hm = snapshot.get("hub_metrics")
    if isinstance(hm, dict):
        tu = hm.get("tokenomics_usage")
        if isinstance(tu, dict):
            totals = tu.get("totals")
            if isinstance(totals, dict):
                return _safe_nonneg_int(totals.get("apiCalls") or totals.get("model_calls"))
    return 0


def _extract_tool_call_map(snapshot: dict[str, Any]) -> dict[str, int]:
    """Maps tool names to call counts from hub_metrics.tool_error_rates."""
    hm = snapshot.get("hub_metrics")
    if not isinstance(hm, dict):
        return {}
    rates = hm.get("tool_error_rates")
    if not isinstance(rates, list):
        return {}
    result: dict[str, int] = {}
    for row in rates:
        if isinstance(row, dict) and isinstance(row.get("tool"), str) and row["tool"].strip():
            tool = row["tool"].strip()
            result[tool] = result.get(tool, 0) + _safe_nonneg_int(row.get("calls"))
    return result


def _extract_agent_ids(snapshot: dict[str, Any], excluded: set[str] | None = None) -> set[str]:
    """Collects non-self agent slugs and IDs across unit_economics, hub_metrics, and control_plane."""
    ids: set[str] = set()
    ue = snapshot.get("unit_economics")
    if isinstance(ue, dict):
        for item in ue.get("by_work_item") or []:
            if isinstance(item, dict):
                for slug in item.get("agents") or []:
                    if isinstance(slug, str) and slug.strip() and not _is_kaizen_self_agent(slug, excluded):
                        ids.add(slug.strip())
        unattr = ue.get("unattributed_overhead")
        if isinstance(unattr, dict):
            for slug in unattr.get("agent_slugs") or []:
                if isinstance(slug, str) and slug.strip() and not _is_kaizen_self_agent(slug, excluded):
                    ids.add(slug.strip())
    hm = snapshot.get("hub_metrics")
    if isinstance(hm, dict):
        for row in hm.get("agents") or []:
            if isinstance(row, dict):
                candidates = [
                    str(row.get(k)).strip()
                    for k in ("slug", "name", "template", "agentId")
                    if isinstance(row.get(k), str) and str(row.get(k)).strip()
                ]
                if not candidates or any(_is_kaizen_self_agent(c, excluded) for c in candidates):
                    continue
                ident = row.get("slug") or row.get("name") or row.get("agentId")
                if isinstance(ident, str) and ident.strip():
                    ids.add(ident.strip())
    cp = snapshot.get("control_plane")
    if isinstance(cp, dict):
        for key in ("stalled_agents", "limits_exceeded_agents"):
            for slug in cp.get(key) or []:
                if isinstance(slug, str) and slug.strip() and not _is_kaizen_self_agent(slug, excluded):
                    ids.add(slug.strip())
    return ids


def _extract_ue_non_self_agent_total(snapshot: dict[str, Any], excluded: set[str] | None = None) -> int:
    """Counts non-self delivery agents in unit_economics so Kaizen self-runs do not trigger wakes."""
    ue = snapshot.get("unit_economics")
    if not isinstance(ue, dict):
        return 0
    slugs: set[str] = set()
    has_explicit_wi_agents = False
    for item in ue.get("by_work_item") or []:
        if isinstance(item, dict):
            raw_agents = item.get("agents")
            if isinstance(raw_agents, list) and raw_agents:
                has_explicit_wi_agents = True
            for slug in raw_agents or []:
                if isinstance(slug, str) and slug.strip() and not _is_kaizen_self_agent(slug, excluded):
                    slugs.add(slug.strip())
    unattr = ue.get("unattributed_overhead")
    if isinstance(unattr, dict):
        for slug in unattr.get("agent_slugs") or []:
            if isinstance(slug, str) and slug.strip() and not _is_kaizen_self_agent(slug, excluded):
                slugs.add(slug.strip())
    if has_explicit_wi_agents:
        return len(slugs)
    totals = ue.get("totals")
    attributed = _safe_nonneg_int(totals.get("attributed_agents")) if isinstance(totals, dict) else 0
    return max(attributed, len(slugs))


def _verdict_total(snapshot: dict[str, Any]) -> int:
    """Sums all recorded Verdict counts from snapshot scratchpad metrics."""
    sp = snapshot.get("scratchpad")
    if not isinstance(sp, dict):
        return 0
    vc = sp.get("verdict_counts")
    if not isinstance(vc, dict):
        return 0
    return sum(_safe_nonneg_int(v) for v in vc.values())


def _compute_tool_calls_delta(curr_tools: dict[str, int], prev_tools: dict[str, int]) -> int:
    """Computes non-negative per-tool call increases without treating sample decreases as resets (N5)."""
    return sum(max(0, curr_calls - prev_tools.get(tool, 0)) for tool, curr_calls in curr_tools.items())


def _count_new_operator_directives(snapshot: dict[str, Any]) -> int:
    """Counts unproposed explicit operator directives so tagged directives wake idle Kaizen cycles."""
    feedback = snapshot.get("operator_feedback")
    if not isinstance(feedback, dict):
        return 0
    explicit = feedback.get("explicit_directives")
    if not isinstance(explicit, list):
        return 0
    return sum(
        1
        for item in explicit
        if isinstance(item, dict) and item.get("already_proposed") is False
    )


def compute_activity_delta(
    current_snapshot: dict[str, Any],
    prior_snapshot: dict[str, Any] | None,
    *,
    merged_prs: list[dict[str, Any]] | None = None,
    exclude_agents: set[str] | None = None,
) -> dict[str, Any]:
    """Computes a WK-008-safe, self-wake-free quiet-wake activity delta against prior_snapshot."""
    excluded = {s.strip().lower() for s in (exclude_agents or set()) if s.strip()}
    curr_gh = current_snapshot.get("github_ci") if isinstance(current_snapshot.get("github_ci"), dict) else {}
    sample_size_prs = _safe_nonneg_int(curr_gh.get("merged_prs"))
    curr_props = current_snapshot.get("proposal_verifications") or []
    curr_urgent_ids = {
        str(p.get("proposal_id"))
        for p in curr_props
        if isinstance(p, dict) and p.get("proposal_id") and str(p.get("status") or "") in _URGENT_PROPOSAL_STATUSES
    }
    curr_wi_calls = _extract_work_item_calls(current_snapshot, excluded)
    curr_ue = current_snapshot.get("unit_economics")
    curr_tool_map = _extract_tool_call_map(current_snapshot)
    new_operator_directives = _count_new_operator_directives(current_snapshot)

    if not isinstance(prior_snapshot, dict):
        reasons = ["no_prior_snapshot"]
        if curr_urgent_ids:
            reasons.append("urgent_proposal_alert")
        if new_operator_directives > 0:
            reasons.append("new_operator_directives")
        init_calls = sum(curr_wi_calls.values()) if isinstance(curr_ue, dict) else _extract_fallback_model_calls(current_snapshot)
        return {
            "has_new_activity": True,
            "baseline_found": False,
            "reasons": reasons,
            "new_merged_prs": sample_size_prs,
            "new_agent_runs": max(
                _extract_ue_non_self_agent_total(current_snapshot, excluded),
                len(_extract_agent_ids(current_snapshot, excluded)),
                0 if isinstance(curr_ue, dict) else _safe_nonneg_int((current_snapshot.get("control_plane") or {}).get("agent_count")),
            ),
            "new_model_calls": init_calls,
            "new_tool_calls": sum(curr_tool_map.values()),
            "proposal_state_changes": len(curr_props),
            "sample_size_prs": sample_size_prs,
            "new_operator_directives": new_operator_directives,
        }

    reasons: list[str] = []
    prev_gh = prior_snapshot.get("github_ci") if isinstance(prior_snapshot.get("github_ci"), dict) else {}
    curr_pr_nums = curr_gh.get("merged_pr_numbers")
    prev_pr_nums = prev_gh.get("merged_pr_numbers")
    if isinstance(curr_pr_nums, list) and isinstance(prev_pr_nums, list):
        new_merged_prs = len(set(curr_pr_nums) - set(prev_pr_nums))
    else:
        prior_ts = _parse_iso(prior_snapshot.get("collected_at_utc"))
        if prior_ts is not None and isinstance(merged_prs, list):
            new_merged_prs = sum(
                1
                for pr in merged_prs
                if isinstance(pr, dict) and (pr_dt := _parse_iso(pr.get("mergedAt"))) is not None and pr_dt > prior_ts
            )
        else:
            new_merged_prs = max(0, sample_size_prs - _safe_nonneg_int(prev_gh.get("merged_prs")))
        # Force a single baseline upgrade when a legacy snapshot sits at the 25-PR cap without merged_pr_numbers.
        if new_merged_prs == 0 and isinstance(curr_pr_nums, list) and not isinstance(prev_pr_nums, list) and sample_size_prs >= 25:
            reasons.append("legacy_baseline_upgrade")
    if new_merged_prs > 0:
        reasons.append("new_merged_prs")

    prev_ue = prior_snapshot.get("unit_economics")
    has_ue_both = isinstance(curr_ue, dict) and isinstance(prev_ue, dict)
    new_agent_ids = len(_extract_agent_ids(current_snapshot, excluded) - _extract_agent_ids(prior_snapshot, excluded))
    new_ue_agents = max(
        0,
        _extract_ue_non_self_agent_total(current_snapshot, excluded) - _extract_ue_non_self_agent_total(prior_snapshot, excluded),
    )
    if has_ue_both:
        new_agent_runs = max(new_ue_agents, new_agent_ids)
    else:
        curr_cp_agents = _safe_nonneg_int((current_snapshot.get("control_plane") or {}).get("agent_count"))
        prev_cp_agents = _safe_nonneg_int((prior_snapshot.get("control_plane") or {}).get("agent_count"))
        new_agent_runs = max(max(0, curr_cp_agents - prev_cp_agents), new_ue_agents, new_agent_ids)
    if new_agent_runs > 0:
        reasons.append("new_agent_runs")

    # Compare per-work-item calls when unit_economics is active so rolling 7d shrink never masks new calls
    # and Kaizen/Coordinator self-calls in unattributed_overhead never trigger a self-wake loop.
    if has_ue_both:
        prev_wi_calls = _extract_work_item_calls(prior_snapshot, excluded)
        new_model_calls = sum(max(0, calls - prev_wi_calls.get(wi, 0)) for wi, calls in curr_wi_calls.items())
        # Include unattributed_overhead calls only when no self-agent is mixed into that bucket.
        curr_unattr = curr_ue.get("unattributed_overhead") if isinstance(curr_ue.get("unattributed_overhead"), dict) else {}
        prev_unattr = prev_ue.get("unattributed_overhead") if isinstance(prev_ue.get("unattributed_overhead"), dict) else {}
        curr_u_slugs = [str(s) for s in (curr_unattr.get("agent_slugs") or []) if isinstance(s, str) and s.strip()]
        if curr_u_slugs and not any(_is_kaizen_self_agent(s, excluded) for s in curr_u_slugs):
            new_model_calls += max(
                0,
                _safe_nonneg_int(curr_unattr.get("model_calls")) - _safe_nonneg_int(prev_unattr.get("model_calls")),
            )
    else:
        curr_fb = sum(curr_wi_calls.values()) if isinstance(curr_ue, dict) else _extract_fallback_model_calls(current_snapshot)
        prev_fb = (
            sum(_extract_work_item_calls(prior_snapshot, excluded).values())
            if isinstance(prev_ue, dict)
            else _extract_fallback_model_calls(prior_snapshot)
        )
        new_model_calls = max(0, curr_fb - prev_fb)
    if new_model_calls > 0:
        reasons.append("new_model_calls")

    prev_tool_map = _extract_tool_call_map(prior_snapshot)
    # Hub tool_error_rates samples top-10 tools across the newest 100 sessions (including Kaizen self-runs)
    # and shrinks on session rolloff, so keep new_tool_calls informational and never wake on it (N5).
    new_tool_calls = _compute_tool_calls_delta(curr_tool_map, prev_tool_map)

    prev_prop_map = {
        str(p.get("proposal_id")): str(p.get("status") or "")
        for p in (prior_snapshot.get("proposal_verifications") or [])
        if isinstance(p, dict) and p.get("proposal_id")
    }
    proposal_state_changes = 0
    newly_urgent = False
    for p in curr_props:
        if not isinstance(p, dict) or not p.get("proposal_id"):
            continue
        pid = str(p["proposal_id"])
        curr_st = str(p.get("status") or "")
        if prev_prop_map.get(pid) != curr_st:
            proposal_state_changes += 1
            if curr_st in _URGENT_PROPOSAL_STATUSES:
                newly_urgent = True
    if proposal_state_changes > 0:
        reasons.append("proposal_state_changes")
    if newly_urgent:
        reasons.append("urgent_proposal_alert")

    if _verdict_total(current_snapshot) > _verdict_total(prior_snapshot):
        reasons.append("new_verdicts")
    curr_events = _safe_nonneg_int((current_snapshot.get("scratchpad") or {}).get("kaizen_events_count"))
    prev_events = _safe_nonneg_int((prior_snapshot.get("scratchpad") or {}).get("kaizen_events_count"))
    if curr_events > prev_events:
        reasons.append("new_kaizen_events")
    if _safe_nonneg_int(curr_gh.get("failed_ci_runs")) > _safe_nonneg_int(prev_gh.get("failed_ci_runs")):
        reasons.append("new_failed_ci_runs")
    curr_drift = bool((current_snapshot.get("repo_drift") or {}).get("drift_detected"))
    prev_drift = bool((prior_snapshot.get("repo_drift") or {}).get("drift_detected"))
    if curr_drift and not prev_drift:
        reasons.append("new_repo_drift")
    if new_operator_directives > 0:
        reasons.append("new_operator_directives")

    return {
        "has_new_activity": bool(reasons),
        "baseline_found": True,
        "reasons": reasons,
        "new_merged_prs": new_merged_prs,
        "new_agent_runs": new_agent_runs,
        "new_model_calls": new_model_calls,
        "new_tool_calls": new_tool_calls,
        "proposal_state_changes": proposal_state_changes,
        "sample_size_prs": sample_size_prs,
        "new_operator_directives": new_operator_directives,
    }


def _collect_optional_drift(
    repo_dir: pathlib.Path | None,
    toolchain_manifest: pathlib.Path | None,
) -> tuple[str, dict[str, Any], list[str]]:
    """Runs the static brownfield scanner in drift mode with safe error degradation."""
    empty = {"drift_detected": False, "missing_binaries": [], "notes": []}
    if not (repo_dir and repo_dir.exists()):
        return "skipped", empty, []
    try:
        from scripts.lib.onboard_scanner import detect_repo_drift

        return "ok", detect_repo_drift(repo_dir, toolchain_manifest), []
    except Exception as exc:
        return "error", empty, [f"repo_drift: scan failed: {exc}"]


def _resolve_proposals_path(
    explicit: pathlib.Path | None,
    repo_dir: pathlib.Path | None,
    scratchpad_dir: pathlib.Path | None,
) -> pathlib.Path | None:
    """Resolves the proposal registry from explicit path, .factory/kaizen/, or scratchpad."""
    candidates = [
        explicit,
        (repo_dir / ".factory" / "kaizen" / "proposals.jsonl") if repo_dir else None,
        (scratchpad_dir / "kaizen-proposals.jsonl") if scratchpad_dir else None,
    ]
    for cand in candidates:
        if cand and cand.is_file():
            return cand
    return None


def build_kaizen_snapshot(
    hub_url: str = "",
    project_id: str = "",
    agent_token: str = "",
    auth_headers: dict[str, str] | None = None,
    repo_dir: pathlib.Path | None = None,
    scratchpad_dir: pathlib.Path | None = None,
    verdicts_dir: pathlib.Path | None = None,
    workarounds_path: pathlib.Path | None = None,
    proposals_path: pathlib.Path | None = None,
    proposal_state_path: pathlib.Path | None = None,
    standing_ref: str | None = None,
    history_dir: pathlib.Path | None = None,
    use_history: bool = True,
    toolchain_manifest: pathlib.Path | None = None,
    include_drift: bool = True,
    today: dt.date | None = None,
    now_utc: dt.datetime | None = None,
    coordinator_slug: str | None = None,
    operator_senders: list[str] | None = None,
    time_zone: str = "America/Sao_Paulo",
    usage_since: str = "7d",
    pricing_path: pathlib.Path | None = None,
    cursor_plan_out: dict[str, Any] | None = None,
    meta_out: dict[str, Any] | None = None,
    http_get: HttpGetFn = default_http_get,
    run_cmd: RunCmdFn = default_run_cmd,
) -> dict[str, Any]:
    """Collects telemetry, evaluates open Kaizen proposals, and returns a snapshot dict."""
    resolved_auth = dict(auth_headers or {})
    if not resolved_auth and agent_token:
        resolved_auth = {"X-Scion-Agent-Token": agent_token}

    all_errors: list[str] = []
    cp_status, cp_data, agent_ids, cp_errs = collect_control_plane(
        hub_url, run_cmd=run_cmd, project_id=project_id
    )
    all_errors.extend(cp_errs)

    hm_status, hm_data, hm_errs = collect_hub_metrics(
        hub_url, project_id, resolved_auth, agent_ids, http_get=http_get
    )
    all_errors.extend(hm_errs)

    _, usage_data, usage_errs = collect_tokenomics_usage(hub_url, project_id, since=usage_since, run_cmd=run_cmd)
    hm_data["tokenomics_usage"] = usage_data
    all_errors.extend(usage_errs)

    gh_status, gh_data, merged_prs, gh_errs = collect_github_ci(repo_dir, run_cmd=run_cmd)
    all_errors.extend(gh_errs)

    ue_status, ue_usage, ue_errs = collect_agent_model_usage(hub_url, project_id, since=usage_since, run_cmd=run_cmd)
    all_errors.extend(ue_errs)
    unit_economics: dict[str, Any] | None = None
    deleted_agents: list[dict[str, Any]] = []
    if ue_status == "ok" and ue_usage is not None:
        del_status, deleted_agents, del_errs = collect_agents_with_deleted(hub_url, project_id, run_cmd=run_cmd)
        all_errors.extend(del_errs)
        attr_prs = collect_github_prs_for_attribution(repo_dir, merged_prs=merged_prs, run_cmd=run_cmd)
        try:
            unit_economics = build_unit_economics(
                ue_usage,
                deleted_agents,
                attr_prs,
                since=usage_since,
                pricing_path=pricing_path,
                agents_status=del_status,
            )
        except (OSError, ValueError) as exc:
            all_errors.append(f"unit_economics: failed to build rollup: {exc}")

    resolved_verdicts = verdicts_dir or (repo_dir / ".factory" / "verdicts" if repo_dir else None)
    backlog_path = (repo_dir / ".factory" / "modernization-backlog.yaml") if repo_dir else None
    sp_status, sp_data, verdicts_by_pr, sp_errs = collect_scratchpad(
        scratchpad_dir,
        resolved_verdicts,
        workarounds_path,
        backlog_path=backlog_path,
        today=today,
        time_zone=time_zone,
    )
    all_errors.extend(sp_errs)

    if include_drift:
        dr_status, dr_data, dr_errs = _collect_optional_drift(repo_dir, toolchain_manifest)
        all_errors.extend(dr_errs)
    else:
        dr_status, dr_data = "skipped", {"drift_detected": False, "missing_binaries": [], "notes": []}

    ref_date_str = (today or dt.datetime.now(ZoneInfo(time_zone)).date()).isoformat()
    resolved_history = (
        (history_dir or ((repo_dir / ".factory" / "kaizen" / "snapshots") if repo_dir else None))
        if use_history
        else None
    )
    prior_snap = load_latest_prior_snapshot(resolved_history, ref_date_str)
    prop_file = _resolve_proposals_path(proposals_path, repo_dir, scratchpad_dir)
    proposals, prop_errs = load_proposals(prop_file)
    all_errors.extend(prop_errs)

    # Read durable proposal state strictly from trusted Coordinator-private or repo-local paths,
    # never falling back to the shared writable scratchpad volume (N1).
    if proposal_state_path is not None:
        state_candidates: list[pathlib.Path | None] = [proposal_state_path]
    else:
        state_candidates = [
            (resolved_history.parent / "proposals.state.json") if resolved_history else None,
            (repo_dir / ".factory" / "kaizen" / "proposals.state.json") if repo_dir else None,
        ]
    prior_state: dict[str, dict[str, Any]] = {}
    prior_cursor_utc: str | None = None
    prior_conv_cursors: dict[str, str] = {}
    prior_dec_cursor_utc: str | None = None
    prior_conv_failures: dict[str, dict[str, Any]] = {}
    acked_ids: list[str] = []
    deferred_directives: list[dict[str, Any]] = []
    if isinstance(prior_snap, dict):
        for entry in prior_snap.get("proposal_verifications") or []:
            if isinstance(entry, dict) and isinstance(entry.get("proposal_id"), str) and entry["proposal_id"].strip():
                prior_state[entry["proposal_id"].strip()] = entry
    for cand in state_candidates:
        if cand and cand.is_file() and not cand.is_symlink():
            loaded_full = load_kaizen_state(cand)
            if loaded_full["proposals"]:
                prior_state.update(loaded_full["proposals"])
            prior_cursor_utc = loaded_full["feedback_cursor_utc"]
            prior_conv_cursors = loaded_full["conversation_cursors"]
            prior_dec_cursor_utc = loaded_full["decisions_cursor_utc"]
            prior_conv_failures = loaded_full["conversation_failures"]
            acked_ids = loaded_full["acked_directive_ids"]
            deferred_directives = loaded_full["deferred_directives"]
            if (
                loaded_full["proposals"]
                or prior_cursor_utc
                or prior_conv_cursors
                or prior_dec_cursor_utc
                or prior_conv_failures
                or acked_ids
                or deferred_directives
                or loaded_full["pending_run_id"]
            ):
                break

    # Trust directive_refs for fresh `already_proposed` strictly from non-rejected proposals outside scratchpad (N1).
    # Keep merged Kaizen-PR `Directive-Ref:` trailers separate so they only evict already-deferred items.
    merged_pr_eviction_prs = _extract_merged_pr_directive_refs(merged_prs)
    trusted_proposal_refs: set[str] = set()
    if prop_file is not None and not _is_path_inside(prop_file, scratchpad_dir):
        for prop in proposals:
            if str(prop.get("status") or "").strip().lower() == "rejected":
                continue
            refs = prop.get("directive_refs")
            if isinstance(refs, list):
                for ref in refs:
                    if isinstance(ref, str) and ref.strip():
                        trusted_proposal_refs.add(ref.strip())

    # Capture the feedback upper bound BEFORE calling Hub CLIs so messages arriving mid-run stay in the next window.
    feedback_window_end = now_utc or dt.datetime.now(dt.timezone.utc)
    if feedback_window_end.tzinfo is None:
        feedback_window_end = feedback_window_end.replace(tzinfo=dt.timezone.utc)
    else:
        feedback_window_end = feedback_window_end.astimezone(dt.timezone.utc)
    feedback_window_end = feedback_window_end.replace(microsecond=0)

    if operator_senders is not None:
        resolved_ops = list(operator_senders)
        enforce_allowlist = bool(resolved_ops)
        ops_errs: list[str] = []
    else:
        resolved_ops, enforce_allowlist, ops_errs = _load_configured_operator_senders(repo_dir, coordinator_slug)
    all_errors.extend(ops_errs)

    of_status, of_data, of_errs = collect_operator_feedback(
        hub_url,
        project_id,
        prior_snapshot=prior_snap,
        prior_cursor_utc=prior_cursor_utc,
        prior_conversation_cursors=prior_conv_cursors,
        prior_decisions_cursor_utc=prior_dec_cursor_utc,
        prior_conversation_failures=prior_conv_failures,
        deferred_directives=deferred_directives,
        trusted_proposal_refs=trusted_proposal_refs,
        deferred_eviction_prs=merged_pr_eviction_prs,
        acked_directive_ids=acked_ids,
        operator_senders=resolved_ops,
        enforce_allowlist=enforce_allowlist,
        window_end_utc=feedback_window_end,
        run_cmd=run_cmd,
        cursor_plan_out=cursor_plan_out,
    )
    all_errors.extend(of_errs)

    verifications = verify_proposals(
        proposals,
        merged_prs,
        verdicts_by_pr,
        hm_data,
        prior_snapshot=prior_snap,
        repo_dir=repo_dir,
        prior_state=prior_state,
        standing_ref=standing_ref,
    )
    if meta_out is not None:
        meta_out["proposals_loaded_cleanly"] = bool(
            prop_file is not None and not prop_errs and len(proposals) > 0 and len(verifications) > 0
        )
        meta_out["trusted_proposal_refs"] = sorted(trusted_proposal_refs)
        meta_out["deferred_eviction_refs"] = sorted(trusted_proposal_refs | set(merged_pr_eviction_prs))
        meta_out["window_end_utc"] = feedback_window_end.isoformat().replace("+00:00", "Z")

    resolved_now = now_utc or dt.datetime.now(dt.timezone.utc)
    if resolved_now.tzinfo is None:
        resolved_now = resolved_now.replace(tzinfo=dt.timezone.utc)
    else:
        resolved_now = resolved_now.astimezone(dt.timezone.utc)

    snapshot: dict[str, Any] = {
        "schema_version": "1",
        "collected_at_utc": resolved_now.isoformat().replace("+00:00", "Z"),
        "hub_project_id": project_id or None,
        "time_zone": time_zone,
        "sources_status": {
            "hub_metrics": hm_status,
            "scion_control_plane": cp_status,
            "github_ci": gh_status,
            "scratchpad": sp_status,
            "repo_drift": dr_status,
            "gcp_observability": "skipped",
            "operator_feedback": of_status,
        },
        "hub_metrics": hm_data,
        "control_plane": cp_data,
        "github_ci": gh_data,
        "scratchpad": sp_data,
        "repo_drift": dr_data,
        "gcp_observability": None,
        "operator_feedback": of_data,
        "unit_economics": unit_economics,
        "proposal_verifications": verifications,
        "source_errors": [e[:240] for e in all_errors],
    }
    self_agents = _load_configured_coordinator_slugs(repo_dir)
    # Exclude any agent whose template identifies it as a Kaizen analyst or Coordinator regardless of custom slug.
    for agent in deleted_agents:
        if not isinstance(agent, dict):
            continue
        fields = [
            str(agent.get(k) or "").strip()
            for k in ("template", "slug", "name", "id")
            if str(agent.get(k) or "").strip()
        ]
        if any(_is_kaizen_self_agent(val, self_agents) for val in fields):
            self_agents.update(val.lower() for val in fields)
    snapshot["activity_delta"] = compute_activity_delta(
        snapshot,
        prior_snap,
        merged_prs=merged_prs,
        exclude_agents=self_agents,
    )
    return snapshot


def _assert_parent_not_symlink(path: pathlib.Path) -> None:
    """Refuses symlinked parent directories up to the first existing ancestor."""
    for anc in path.parents:
        if anc.is_symlink():
            raise ValueError(f"Refusing to write through symlink: {anc}")
        if anc == anc.parent or anc.exists():
            break


def write_validated_snapshot(
    snapshot: dict[str, Any],
    out_path: pathlib.Path,
    schema_path: pathlib.Path,
    history_dir: pathlib.Path | None = None,
    today: dt.date | None = None,
    proposal_state_path: pathlib.Path | None = None,
    *,
    cursor_plan: dict[str, Any] | None = None,
    trusted_proposal_refs: Iterable[str] = (),
    prune_terminal_missing: bool = False,
    actual_out_path_out: list[pathlib.Path] | None = None,
) -> list[str]:
    """Validates snapshot, persists private history and state first, then atomically writes shared out_path."""
    errors = validate_against_schema(snapshot, schema_path)
    if errors:
        return errors
    rendered = json.dumps(snapshot, indent=2) + "\n"
    # Write Coordinator-private history and state BEFORE the shared scratchpad file so a worker-side
    # filesystem hazard on out_path cannot abort durable state updates.
    if history_dir is not None:
        tz = str(snapshot.get("time_zone") or "America/Sao_Paulo")
        date_slug = (today or dt.datetime.now(ZoneInfo(tz)).date()).isoformat()
        safe_write_text_no_symlink(history_dir / f"{date_slug}.json", rendered)
    pending_run_id: str | None = None
    if proposal_state_path is not None:
        # Merge verifications into existing durable state so a missing or unreadable proposals.jsonl
        # never wipes previously persisted verified_pass or standing_check records.
        existing = load_kaizen_state(proposal_state_path)
        merged_proposals = dict(existing["proposals"])
        current_ids: set[str] = set()
        for entry in snapshot.get("proposal_verifications") or []:
            if isinstance(entry, dict) and isinstance(entry.get("proposal_id"), str) and entry["proposal_id"].strip():
                pid = entry["proposal_id"].strip()
                current_ids.add(pid)
                merged_proposals[pid] = entry
        # Prune deleted terminal proposals only after a clean, non-empty registry load.
        if prune_terminal_missing and current_ids:
            for pid, old_entry in list(merged_proposals.items()):
                if pid not in current_ids and str(old_entry.get("status") or "").strip().lower() in _TERMINAL_PRUNE_STATUSES:
                    del merged_proposals[pid]

        fb = snapshot.get("operator_feedback")
        ref_now = (
            _parse_iso(fb.get("window_end_utc")) if isinstance(fb, dict) else None
        ) or _parse_iso(snapshot.get("collected_at_utc")) or dt.datetime.now(dt.timezone.utc)
        next_deferred = filter_active_deferred_directives(existing["deferred_directives"], trusted_proposal_refs, ref_now)
        next_failures = (
            dict(cursor_plan["conversation_failures"])
            if (cursor_plan is not None and isinstance(cursor_plan.get("conversation_failures"), dict))
            else dict(existing["conversation_failures"])
        )

        # Commit lower-bound anchors immediately without waiting for ack so repeated failures during bootstrap
        # cannot slide the default 48 h window past unseen directives.
        committed_fb_cursor = existing["feedback_cursor_utc"]
        committed_conv_cursors = dict(existing["conversation_cursors"])
        if cursor_plan is not None:
            anchor_fb = cursor_plan.get("anchor_feedback_cursor_utc")
            if committed_fb_cursor is None and isinstance(anchor_fb, str) and _parse_iso(anchor_fb) is not None:
                committed_fb_cursor = anchor_fb
            raw_anchors = cursor_plan.get("anchor_conversation_cursors")
            if isinstance(raw_anchors, dict):
                for cid, ats in raw_anchors.items():
                    if cid not in committed_conv_cursors and isinstance(ats, str) and _parse_iso(ats) is not None:
                        committed_conv_cursors[cid] = ats
                committed_conv_cursors = _prune_conversation_cursors(committed_conv_cursors)
        elif committed_fb_cursor is None and isinstance(fb, dict) and isinstance(fb.get("window_start_utc"), str):
            ws_dt = _parse_iso(fb["window_start_utc"])
            if ws_dt is not None:
                committed_fb_cursor = (ws_dt - dt.timedelta(seconds=1)).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

        pending_fb_cursor: str | None = None
        pending_conv_cursors: dict[str, str] = {}
        pending_dec_cursor: str | None = None
        pending_ids: list[str] = []
        pending_explicit: list[dict[str, Any]] = []
        if isinstance(fb, dict):
            pending_ids = extract_feedback_ids(fb)
            pending_explicit = [
                dict(item)
                for item in (fb.get("explicit_directives") or [])
                if isinstance(item, dict) and item.get("already_proposed") is False
            ]
            if cursor_plan is not None:
                pending_fb_cursor = cursor_plan.get("pending_feedback_cursor_utc")
                pending_conv_cursors = dict(cursor_plan.get("pending_conversation_cursors") or {})
                pending_dec_cursor = cursor_plan.get("pending_decisions_cursor_utc")
            elif fb.get("window_complete") is True and isinstance(fb.get("window_end_utc"), str):
                pending_fb_cursor = fb["window_end_utc"]

        has_pending = bool(pending_fb_cursor or pending_conv_cursors or pending_dec_cursor or pending_ids or pending_explicit)
        pending_run_id = uuid.uuid4().hex[:16] if has_pending else None
        verifs_list = list(merged_proposals.values())
        should_write = bool(
            verifs_list
            or existing["proposals"]
            or existing["feedback_cursor_utc"]
            or committed_fb_cursor
            or existing["conversation_cursors"]
            or committed_conv_cursors
            or existing["decisions_cursor_utc"]
            or existing["conversation_failures"]
            or next_failures
            or existing["acked_directive_ids"]
            or existing["deferred_directives"]
            or next_deferred
            or existing["pending_run_id"]
            or has_pending
        )
        if should_write:
            write_proposal_state(
                proposal_state_path,
                verifs_list,
                feedback_cursor_utc=committed_fb_cursor,
                conversation_cursors=committed_conv_cursors or None,
                conversation_failures=next_failures or None,
                decisions_cursor_utc=existing["decisions_cursor_utc"],
                acked_directive_ids=existing["acked_directive_ids"] or None,
                deferred_directives=next_deferred or None,
                pending_run_id=pending_run_id,
                pending_feedback_cursor_utc=pending_fb_cursor,
                pending_conversation_cursors=pending_conv_cursors or None,
                pending_decisions_cursor_utc=pending_dec_cursor,
                pending_directive_ids=pending_ids or None,
                pending_explicit_directives=pending_explicit or None,
            )

    # Replace any symlink at shared out_path atomically without following it, fall back to a per-run filename
    # if a worker planted a directory or unwritable entry at out_path, and keep mode 0644 for cross-UID readers.
    target_out = out_path
    if target_out.is_dir() and not target_out.is_symlink():
        suffix = pending_run_id or uuid.uuid4().hex[:12]
        target_out = out_path.with_name(f"{out_path.stem}-{suffix}{out_path.suffix}")
    _assert_parent_not_symlink(target_out)
    try:
        atomic_write_bytes(target_out, rendered.encode("utf-8"), mode=0o644)
    except (IsADirectoryError, PermissionError):
        target_out = out_path.with_name(f"{out_path.stem}-{uuid.uuid4().hex[:12]}{out_path.suffix}")
        _assert_parent_not_symlink(target_out)
        atomic_write_bytes(target_out, rendered.encode("utf-8"), mode=0o644)
    if actual_out_path_out is not None:
        actual_out_path_out.append(target_out)
    return []
