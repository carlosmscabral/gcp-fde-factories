"""Orchestrator for 0-token Kaizen telemetry collection, closed-loop proposal verification, and snapshot history.

Combines Tier A sources, Day-2 repo drift detection, dated snapshot history deltas, and
deterministic proposal verification (`verified_pass` / `rollback_triggered` / `invalidated_regression`).
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
from typing import Any
from zoneinfo import ZoneInfo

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
    _parse_iso,
    load_latest_prior_snapshot,
    load_proposal_state,
    load_proposals,
    verify_proposals,
    write_proposal_state,
)
from scripts.lib.pr_cost_estimate import build_unit_economics
from scripts.lib.schema_validator import validate_against_schema

EXIT_CODE_IDLE = 3
_URGENT_PROPOSAL_STATUSES = frozenset({"rollback_triggered", "invalidated_regression", "regressed_standing"})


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
    """Computes per-tool call delta while detecting Hub counter resets (0 < curr < prev)."""
    delta = 0
    for tool, curr_calls in curr_tools.items():
        prev_calls = prev_tools.get(tool, 0)
        if curr_calls > prev_calls:
            delta += curr_calls - prev_calls
        elif 0 < curr_calls < prev_calls:
            delta += curr_calls
    return delta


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

    if not isinstance(prior_snapshot, dict):
        reasons = ["no_prior_snapshot"]
        if curr_urgent_ids:
            reasons.append("urgent_proposal_alert")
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
    new_tool_calls = _compute_tool_calls_delta(curr_tool_map, prev_tool_map)
    # When unit_economics already tracks delivery work, Hub project tool_error_rates includes Kaizen analyst tool calls
    # and must not self-wake on idle days. Trigger on new_tool_calls only when unit_economics is absent.
    if new_tool_calls > 0 and not has_ue_both:
        reasons.append("new_tool_calls")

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
    time_zone: str = "America/Sao_Paulo",
    usage_since: str = "7d",
    pricing_path: pathlib.Path | None = None,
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

    # Read persisted proposal state (falling back to prior snapshot) so verified standing checks survive past 25 PRs.
    state_candidates = [
        proposal_state_path,
        (prop_file.parent / "proposals.state.json") if prop_file else None,
        (resolved_history.parent / "proposals.state.json") if resolved_history else None,
        (repo_dir / ".factory" / "kaizen" / "proposals.state.json") if repo_dir else None,
    ]
    prior_state: dict[str, dict[str, Any]] = {}
    if isinstance(prior_snap, dict):
        for entry in prior_snap.get("proposal_verifications") or []:
            if isinstance(entry, dict) and isinstance(entry.get("proposal_id"), str) and entry["proposal_id"].strip():
                prior_state[entry["proposal_id"].strip()] = entry
    for cand in state_candidates:
        loaded_state = load_proposal_state(cand)
        if loaded_state:
            prior_state.update(loaded_state)
            break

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

    snapshot: dict[str, Any] = {
        "schema_version": "1",
        "collected_at_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "hub_project_id": project_id or None,
        "time_zone": time_zone,
        "sources_status": {
            "hub_metrics": hm_status,
            "scion_control_plane": cp_status,
            "github_ci": gh_status,
            "scratchpad": sp_status,
            "repo_drift": dr_status,
            "gcp_observability": "skipped",
        },
        "hub_metrics": hm_data,
        "control_plane": cp_data,
        "github_ci": gh_data,
        "scratchpad": sp_data,
        "repo_drift": dr_data,
        "gcp_observability": None,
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


def write_validated_snapshot(
    snapshot: dict[str, Any],
    out_path: pathlib.Path,
    schema_path: pathlib.Path,
    history_dir: pathlib.Path | None = None,
    today: dt.date | None = None,
    proposal_state_path: pathlib.Path | None = None,
) -> list[str]:
    """Validates snapshot against schema, writes out_path, archives dated history, and persists proposal state."""
    errors = validate_against_schema(snapshot, schema_path)
    if errors:
        return errors
    rendered = json.dumps(snapshot, indent=2) + "\n"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rendered, encoding="utf-8")
    if history_dir is not None:
        tz = str(snapshot.get("time_zone") or "America/Sao_Paulo")
        date_slug = (today or dt.datetime.now(ZoneInfo(tz)).date()).isoformat()
        history_dir.mkdir(parents=True, exist_ok=True)
        (history_dir / f"{date_slug}.json").write_text(rendered, encoding="utf-8")
    if proposal_state_path is not None and snapshot.get("proposal_verifications"):
        write_proposal_state(proposal_state_path, snapshot["proposal_verifications"])
    return []
