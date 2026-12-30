"""Regression tests for PR C4: 7d idle cursor persistence, locking, proposal_state_changes, #122, and #123."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import pathlib
import re
import subprocess
import sys
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "schemas" / "kaizen-snapshot.schema.json"
CLI_PATH = REPO_ROOT / "core-gcp-fde" / "scripts" / "kaizen_collect.py"

from scripts.lib.io_utils import sha256_bytes  # noqa: E402
from scripts.lib.kaizen_collector import (  # noqa: E402
    KaizenStateConflictError,
    ack_pending_feedback,
    compute_activity_delta,
    write_validated_snapshot,
)
from scripts.lib.kaizen_feedback import _prune_conversation_cursors, collect_operator_feedback  # noqa: E402
from scripts.lib.kaizen_repo_sources import collect_github_ci  # noqa: E402
from scripts.lib.kaizen_verifier import compute_kaizen_state_hash, load_kaizen_state, write_proposal_state  # noqa: E402
from scripts.lib.pr_cost_estimate import WORK_ITEM_PATTERN, WORK_ITEM_RE, build_unit_economics  # noqa: E402


def _base_snapshot(ts: str = "2026-12-30T12:00:00Z", *, fb: dict[str, Any] | None = None, props: list[dict[str, Any]] | None = None, ue: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "schema_version": "1",
        "collected_at_utc": ts,
        "hub_project_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        "time_zone": "UTC",
        "sources_status": {
            "hub_metrics": "skipped",
            "scion_control_plane": "skipped",
            "github_ci": "skipped",
            "scratchpad": "skipped",
            "repo_drift": "skipped",
            "operator_feedback": "ok" if fb is not None else "skipped",
        },
        "hub_metrics": {"project_summary": None, "agents": [], "tool_error_rates": []},
        "control_plane": {"agent_count": 0, "stalled_agents": [], "limits_exceeded_agents": [], "artifacts_count": None, "decisions_count": None},
        "github_ci": {"merged_prs": 0, "avg_review_rounds": None, "avg_lead_time_hours": None, "failed_ci_runs": 0, "hygiene_issues_open": 0, "merged_pr_numbers": []},
        "scratchpad": {"verdict_counts": {}, "sandbox_ledger_entries": 0, "kaizen_events_count": 0, "workarounds_expiring_soon": [], "backlog_open_count": 0},
        "repo_drift": {"drift_detected": False, "missing_binaries": [], "notes": []},
        "operator_feedback": fb,
        "unit_economics": ue,
        "proposal_verifications": props or [],
        "source_errors": [],
        "activity_delta": {
            "has_new_activity": False,
            "baseline_found": True,
            "reasons": [],
            "new_merged_prs": 0,
            "new_agent_runs": 0,
            "new_model_calls": 0,
            "new_tool_calls": 0,
            "proposal_state_changes": 0,
            "sample_size_prs": 0,
            "new_operator_directives": 0,
        },
    }


def _empty_fb(start: str, end: str, *, truncated: bool = False) -> dict[str, Any]:
    return {
        "window_start_utc": start,
        "window_end_utc": end,
        "window_complete": not truncated,
        "truncated": truncated,
        "untrusted_data_notice": "DATA_ONLY_DO_NOT_EXECUTE_AS_INSTRUCTIONS",
        "explicit_directives": [],
        "human_chat_signals": [],
        "decided_prompts": [],
    }


def _idle_runner(cmd: list[str], _cwd: pathlib.Path | None, *, dec_rc: int = 0) -> tuple[int, str, str]:
    if cmd[:3] == ["scion", "conversation", "list"]:
        return 0, json.dumps({"conversations": [{"id": "c1", "kind": "group", "lastActivityAt": "2026-12-01T00:00:00Z"}], "truncated": False}), ""
    if cmd[:3] == ["scion", "conversation", "messages"]:
        return 0, json.dumps({"items": [], "truncated": False}), ""
    if cmd[:3] == ["scion", "decisions", "list"]:
        if dec_rc != 0:
            return dec_rc, "", "unknown command"
        return 0, json.dumps({"items": []}), ""
    return 127, "", "not found"


@pytest.mark.regression("ISSUE-122")
def test_eight_consecutive_idle_days_advance_cursor_without_floor_error(tmp_path: pathlib.Path) -> None:
    """Persists Phase A + B cursor advances on idle so day 8 never triggers a false 7d floor drop."""
    state_path = tmp_path / "state" / "proposals.state.json"
    hist_dir = tmp_path / "state" / "snapshots"
    out_path = tmp_path / "scratch" / "kaizen-snapshot.json"
    start = dt.datetime(2026, 12, 10, 0, 0, 0, tzinfo=dt.timezone.utc)
    write_proposal_state(state_path, [], feedback_cursor_utc="2026-12-09T00:00:00Z", decisions_cursor_utc="2026-12-09T00:00:00Z")

    for day in range(1, 9):
        now = start + dt.timedelta(days=day)
        now_z = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        st = load_kaizen_state(state_path)
        plan: dict[str, Any] = {}
        of_st, of_data, of_errs = collect_operator_feedback(
            "http://hub.local",
            prior_cursor_utc=st["feedback_cursor_utc"],
            prior_conversation_cursors=st["conversation_cursors"],
            prior_decisions_cursor_utc=st["decisions_cursor_utc"],
            window_end_utc=now,
            run_cmd=lambda c, d: _idle_runner(c, d),
            cursor_plan_out=plan,
        )
        assert of_st == "ok" and not of_errs, f"day {day}: {of_errs}"
        assert plan["floored_streams"] == []
        snap = _base_snapshot(now_z, fb=of_data)
        errs = write_validated_snapshot(snap, out_path, SCHEMA_PATH, history_dir=hist_dir, proposal_state_path=state_path, idle=True, cursor_plan=plan, now_utc=now)
        assert errs == []
        assert not hist_dir.exists()

    final_st = load_kaizen_state(state_path)
    # Skew margin holds cursor at window_end - 120s.
    assert final_st["feedback_cursor_utc"] == "2026-12-17T23:58:00Z"
    assert final_st["decisions_cursor_utc"] == "2026-12-17T23:58:00Z"


@pytest.mark.regression("ISSUE-122")
def test_single_pending_id_model_and_terminal_eviction_branches(tmp_path: pathlib.Path) -> None:
    """Ack moves only delivered IDs; unavailable decisions retains dec: <=8d; >8d evicts per-ID; full scan evicts absent."""
    state_path = tmp_path / "state" / "proposals.state.json"
    out_path = tmp_path / "scratch" / "snap.json"
    t0 = dt.datetime(2026, 12, 10, 0, 0, 0, tzinfo=dt.timezone.utc)
    t0_z = t0.strftime("%Y-%m-%dT%H:%M:%SZ")

    write_proposal_state(
        state_path,
        [],
        feedback_cursor_utc="2026-12-09T00:00:00Z",
        pending_run_id="run1a2b3c4d5e6f7",
        pending_created_at_utc=t0_z,
        pending_directive_ids=["dec:d-old", "msg:m-delivered"],
        pending_delivered_ids=["msg:m-delivered"],
        pending_directive_first_seen={"dec:d-old": t0_z, "msg:m-delivered": t0_z},
        pending_snapshot_path=str(tmp_path / "scratch" / "snap.run1a2b3c4d5e6f7.json"),
    )
    (tmp_path / "scratch").mkdir(parents=True)
    acked_file = tmp_path / "scratch" / "snap.run1a2b3c4d5e6f7.json"
    acked_file.write_text("{}", encoding="utf-8")

    _, cnt, applied = ack_pending_feedback(state_path, run_id="run1a2b3c4d5e6f7", scratchpad_dir=tmp_path / "scratch")
    assert applied is True and cnt == 1
    assert not acked_file.exists()
    st_after_ack = load_kaizen_state(state_path)
    assert st_after_ack["acked_directive_ids"] == ["msg:m-delivered"]
    assert st_after_ack["pending_directive_ids"] == ["dec:d-old"]
    assert st_after_ack["pending_run_id"] is None

    # Decisions skipped (rc=127) on day 2: dec:d-old and its first_seen stay intact.
    t2 = t0 + dt.timedelta(days=2)
    plan_skip: dict[str, Any] = {}
    _, fb_skip, _ = collect_operator_feedback(
        "http://hub.local",
        prior_cursor_utc=st_after_ack["feedback_cursor_utc"],
        window_end_utc=t2,
        run_cmd=lambda c, d: _idle_runner(c, d, dec_rc=127),
        cursor_plan_out=plan_skip,
    )
    snap_skip = _base_snapshot(t2.strftime("%Y-%m-%dT%H:%M:%SZ"), fb=fb_skip)
    write_validated_snapshot(snap_skip, out_path, SCHEMA_PATH, proposal_state_path=state_path, idle=True, cursor_plan=plan_skip, now_utc=t2)
    st_skip = load_kaizen_state(state_path)
    assert st_skip["pending_directive_ids"] == ["dec:d-old"]
    assert st_skip["pending_created_at_utc"] == t0_z
    # Anchor for skipped decisions committed in Phase A.
    assert st_skip["decisions_cursor_utc"] is not None

    # Add a younger 1-day-old dec:d-new and jump past 8 days for dec:d-old while decisions stays skipped.
    t8 = t0 + dt.timedelta(days=8)
    t9 = t0 + dt.timedelta(days=9)
    write_proposal_state(
        state_path,
        [],
        feedback_cursor_utc=st_skip["feedback_cursor_utc"],
        decisions_cursor_utc=st_skip["decisions_cursor_utc"],
        pending_created_at_utc=t0_z,
        pending_directive_ids=["dec:d-old", "dec:d-new"],
        pending_directive_first_seen={"dec:d-old": t0_z, "dec:d-new": t8.strftime("%Y-%m-%dT%H:%M:%SZ")},
    )
    plan_skip_t9 = {**plan_skip, "window_end_utc": t9.strftime("%Y-%m-%dT%H:%M:%SZ")}
    snap_age = _base_snapshot(t9.strftime("%Y-%m-%dT%H:%M:%SZ"), fb=fb_skip)
    write_validated_snapshot(snap_age, out_path, SCHEMA_PATH, proposal_state_path=state_path, idle=True, cursor_plan=plan_skip_t9, now_utc=t9)
    st_age = load_kaizen_state(state_path)
    assert st_age["pending_directive_ids"] == ["dec:d-new"]
    assert "dec:d-old" not in st_age["acked_directive_ids"]
    assert st_age["pending_created_at_utc"] == t8.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert any("dec:d-old evicted (age limit)" in e for e in snap_age["source_errors"])

    # Full-coverage scan with decisions=ok evicts absent dec:d-new without acking.
    plan_ok: dict[str, Any] = {}
    _, fb_ok, _ = collect_operator_feedback(
        "http://hub.local",
        prior_cursor_utc=st_age["feedback_cursor_utc"],
        window_end_utc=t9,
        run_cmd=lambda c, d: _idle_runner(c, d, dec_rc=0),
        cursor_plan_out=plan_ok,
    )
    snap_ok = _base_snapshot(t9.strftime("%Y-%m-%dT%H:%M:%SZ"), fb=fb_ok)
    write_validated_snapshot(snap_ok, out_path, SCHEMA_PATH, proposal_state_path=state_path, idle=True, cursor_plan=plan_ok, now_utc=t9)
    st_ok = load_kaizen_state(state_path)
    assert st_ok["pending_directive_ids"] == []
    assert "dec:d-new" not in st_ok["acked_directive_ids"]
    assert st_ok["pending_created_at_utc"] is None
    assert any("dec:d-new evicted (no longer collectable)" in e for e in snap_ok["source_errors"])


@pytest.mark.regression("ISSUE-122")
def test_locking_cas_corrupt_json_scratchpad_guard_and_orphan_cleanup(tmp_path: pathlib.Path) -> None:
    """Tests flock timeout, CAS conflict, corrupt JSON exit 1, scratchpad rejection, per-run sha256, and 2h orphan cleanup."""
    state_path = tmp_path / "state" / "proposals.state.json"
    out_path = tmp_path / "scratch" / "snap.json"
    state_path.parent.mkdir(parents=True)
    out_path.parent.mkdir(parents=True)

    # Corrupt JSON fails closed with ValueError (and CLI exit 1) without overwriting.
    state_path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError, match="Corrupt"):
        load_kaizen_state(state_path)
    r_bad = subprocess.run(
        [sys.executable, str(CLI_PATH), "--repo", str(tmp_path), "--history-dir", str(state_path.parent / "snapshots"), "--out", str(out_path)],
        capture_output=True, text=True, check=False,
    )
    assert r_bad.returncode == 1 and state_path.read_text(encoding="utf-8") == "{not-json"

    # KAIZEN_PROPOSALS_PATH inside scratchpad exits 1.
    r_sp = subprocess.run(
        [sys.executable, str(CLI_PATH), "--repo", str(tmp_path), "--out", str(out_path)],
        env={"PATH": "", "HOME": str(tmp_path), "KAIZEN_SCRATCHPAD_DIR": str(tmp_path / "scratch"), "KAIZEN_PROPOSALS_PATH": str(tmp_path / "scratch" / "p.jsonl")},
        capture_output=True, text=True, check=False,
    )
    assert r_sp.returncode == 1

    # Exclusive flock held -> KaizenStateConflictError (exit 4 in CLI).
    state_path.unlink()
    write_proposal_state(state_path, [], feedback_cursor_utc="2026-12-29T00:00:00Z")
    base_hash = compute_kaizen_state_hash(load_kaizen_state(state_path))
    lock_path = state_path.with_name(f"{state_path.name}.lock")
    with open(lock_path, "a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(KaizenStateConflictError):
            write_validated_snapshot(_base_snapshot(), out_path, SCHEMA_PATH, proposal_state_path=state_path, lock_timeout_seconds=0.1)
        fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)

    # CAS mismatch on active raises KaizenStateConflictError; on idle skips promotion cleanly.
    write_proposal_state(state_path, [], feedback_cursor_utc="2026-12-29T06:00:00Z")
    with pytest.raises(KaizenStateConflictError):
        write_validated_snapshot(_base_snapshot(), out_path, SCHEMA_PATH, proposal_state_path=state_path, idle=False, base_state_hash=base_hash)
    res_idle: dict[str, Any] = {}
    out_path.write_text("KEEP-ME", encoding="utf-8")
    write_validated_snapshot(
        _base_snapshot(), out_path, SCHEMA_PATH, proposal_state_path=state_path, idle=True, base_state_hash=base_hash, write_result_out=res_idle
    )
    assert res_idle["idle_conflict"] is True and out_path.read_text(encoding="utf-8") == "KEEP-ME"

    # Active run writes per-run file + matching sha256 + latest pointer without creating fake pending_run_id.
    res_act: dict[str, Any] = {}
    write_validated_snapshot(_base_snapshot(), out_path, SCHEMA_PATH, proposal_state_path=state_path, idle=False, write_result_out=res_act)
    per_run = pathlib.Path(res_act["path"])
    assert per_run != out_path and re.match(r"^snap\.[0-9a-f]{16}\.json$", per_run.name)
    assert res_act["pending_run_id"] is None
    assert sha256_bytes(per_run.read_bytes()) == res_act["sha256"]

    # Orphan empty pending_run_id >= 2h clears on idle and updates --out; < 2h skips --out.
    now = dt.datetime(2026, 12, 30, 12, 0, 0, tzinfo=dt.timezone.utc)
    write_proposal_state(
        state_path, [], feedback_cursor_utc="2026-12-29T00:00:00Z",
        pending_run_id="deadbeef11112222", pending_created_at_utc="2026-12-30T11:00:00Z",
        pending_feedback_cursor_utc="2026-12-30T11:00:00Z",
    )
    out_path.write_text("IN-FLIGHT", encoding="utf-8")
    plan = {"window_end_utc": "2026-12-30T12:00:00Z", "pending_feedback_cursor_utc": "2026-12-30T12:00:00Z", "pending_conversation_cursors": {}, "floored_streams": [], "decisions_needs_anchor": False, "required_anchored_conversations": [], "stream_outcomes": {"decisions": "scanned", "conversations_list": "scanned", "conversations": "scanned"}}
    write_validated_snapshot(_base_snapshot(fb=_empty_fb("2026-12-29T00:00:00Z", "2026-12-30T12:00:00Z")), out_path, SCHEMA_PATH, proposal_state_path=state_path, idle=True, cursor_plan=plan, now_utc=now)
    assert out_path.read_text(encoding="utf-8") == "IN-FLIGHT"

    later = now + dt.timedelta(hours=2)
    res_orph: dict[str, Any] = {}
    write_validated_snapshot(_base_snapshot(later.strftime("%Y-%m-%dT%H:%M:%SZ"), fb=_empty_fb("2026-12-29T00:00:00Z", "2026-12-30T12:00:00Z")), out_path, SCHEMA_PATH, proposal_state_path=state_path, idle=True, cursor_plan=plan, now_utc=later, write_result_out=res_orph)
    assert res_orph["orphan_cleared_id"] == "deadbeef11112222"
    assert load_kaizen_state(state_path)["pending_run_id"] is None
    assert out_path.read_text(encoding="utf-8") != "IN-FLIGHT"


@pytest.mark.regression("ISSUE-122")
def test_proposal_state_changes_heal_gate_and_post_prune_coverage() -> None:
    """New proposed entries do not wake; heal gate never suppresses other reasons; prune protects required anchors."""
    prior = _base_snapshot("2026-12-29T00:00:00Z", props=[])
    curr_new_prop = _base_snapshot("2026-12-30T00:00:00Z", props=[{"proposal_id": "KZ-1", "status": "proposed", "prs_observed": 0, "window_required": 5, "measured_value": None, "revert_command": None, "reason": "new"}])
    d1 = compute_activity_delta(curr_new_prop, prior)
    assert d1["proposal_state_changes"] == 0 and d1["has_new_activity"] is False

    curr_impl = _base_snapshot("2026-12-30T00:00:00Z", props=[{"proposal_id": "KZ-1", "status": "implemented", "prs_observed": 0, "window_required": 5, "measured_value": None, "revert_command": None, "reason": "merged"}])
    d2 = compute_activity_delta(curr_impl, curr_new_prop)
    assert d2["proposal_state_changes"] == 1 and "proposal_state_changes" in d2["reasons"]

    # Unhealable floored stream omits operator_feedback_floor_gap without suppressing proposal_state_changes.
    unhealable_plan = {"pending_feedback_cursor_utc": "2026-12-30T00:00:00Z", "pending_decisions_cursor_utc": None, "pending_conversation_cursors": {}, "decisions_needs_anchor": False, "required_anchored_conversations": [], "stream_outcomes": {"conversations_list": "scanned"}}
    d3 = compute_activity_delta(curr_impl, curr_new_prop, floored_streams=["decisions"], cursor_plan=unhealable_plan)
    assert "operator_feedback_floor_gap" not in d3["reasons"] and "proposal_state_changes" in d3["reasons"]

    d4 = compute_activity_delta(curr_new_prop, curr_new_prop, floored_streams=["decisions"], cursor_plan=unhealable_plan)
    assert d4["has_new_activity"] is False

    healable_plan = {**unhealable_plan, "pending_decisions_cursor_utc": "2026-12-30T00:00:00Z"}
    d5 = compute_activity_delta(curr_new_prop, curr_new_prop, floored_streams=["decisions"], cursor_plan=healable_plan)
    assert "operator_feedback_floor_gap" in d5["reasons"] and d5["has_new_activity"] is True

    # Prune keeps protected anchor older than 100 newer entries.
    cursors = {f"c-{i:03d}": f"2026-12-{10 + (i % 15):02d}T{i % 24:02d}:00:00Z" for i in range(105)}
    cursors["old-anchor"] = "2026-12-01T00:00:00Z"
    pruned = _prune_conversation_cursors(cursors, cap=100, protected_ids=["old-anchor"])
    assert len(pruned) == 100 and "old-anchor" in pruned


@pytest.mark.regression("ISSUE-122")
def test_github_ci_additive_cycle_metrics_and_null_handling(tmp_path: pathlib.Path) -> None:
    """Computes bounded #122 cycle/CI metrics and preserves null when timestamps or queries are unavailable."""
    def fake_gh(cmd: list[str], _cwd: pathlib.Path | None) -> tuple[int, str, str]:
        if cmd[:3] == ["gh", "pr", "list"]:
            return 0, json.dumps([
                {"number": 10, "createdAt": "2026-12-30T00:00:00Z", "mergedAt": "2026-12-30T01:30:00Z", "reviews": [{"state": "APPROVED", "submittedAt": "2026-12-30T01:00:00Z"}], "commits": []},
                {"number": 11, "createdAt": "2026-12-30T00:00:00Z", "mergedAt": "2026-12-30T02:00:00Z", "reviews": [{"state": "CHANGES_REQUESTED", "submittedAt": "2026-12-30T00:30:00Z"}], "commits": []},
            ]), ""
        if cmd[:3] == ["gh", "run", "list"]:
            return 0, json.dumps([{"databaseId": 501, "conclusion": "success"}]), ""
        if cmd[:3] == ["gh", "issue", "list"]:
            return 0, "[]", ""
        if cmd[:3] == ["gh", "repo", "view"]:
            return 0, "acme/repo\n", ""
        if cmd[:3] == ["gh", "api", "graphql"]:
            return 0, json.dumps({"data": {"repository": {"p10": {"timelineItems": {"totalCount": 2}}, "p11": {"timelineItems": {"totalCount": 1}}}}}), ""
        if cmd[:2] == ["gh", "api"] and "/actions/runs/501/jobs" in cmd[2]:
            return 0, json.dumps({"jobs": [
                {"created_at": "2026-12-30T00:00:00Z", "started_at": "2026-12-30T00:02:00Z", "completed_at": "2026-12-30T00:12:00Z"},
                {"created_at": "2026-12-30T00:00:00Z", "started_at": None, "completed_at": None},
            ]}), ""
        return 1, "", "err"

    st, data, _, errs = collect_github_ci(tmp_path, fake_gh)
    assert st == "ok" and errs == []
    assert data["open_to_first_approve_minutes"] == 60.0
    assert data["first_approve_to_merge_minutes"] == 30.0
    assert data["force_push_count_per_pr"] == 1.5
    assert data["ci_queue_wait_minutes"] == {"median": 2.0, "p90": 2.0, "max": 2.0}
    assert data["ci_exec_minutes"] == {"median": 10.0, "p90": 10.0, "max": 10.0}
    assert data["rework_reason"] == {"rebase": 1, "defect": 1}


@pytest.mark.regression("ISSUE-123")
def test_work_item_pattern_parity_and_mixed_bucket_overhead_split() -> None:
    """Checks WORK_ITEM_PATTERN schema parity, non-double-counted overhead split, and mixed-bucket wake isolation."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    schema_pat = schema["properties"]["unit_economics"]["properties"]["by_work_item"]["items"]["properties"]["work_item"]["pattern"]
    assert schema_pat == WORK_ITEM_PATTERN
    for ok_wi in ("issue-1", "pr-42", "wave-1-auth", "daily-kaizen-20261230", "kaizen-2026-12-30", "v1-rc2-deploy"):
        assert WORK_ITEM_RE.fullmatch(ok_wi), ok_wi
    for bad_wi in ("daily-kaizen-202612", "v1-rc2-deploy-extra", "kaizen-foo", "issue-0"):
        assert not WORK_ITEM_RE.fullmatch(bad_wi), bad_wi

    agents = [
        {"id": "ag-coord", "slug": "sw-coordinator", "template": "sw-coordinator", "labels": {"work_item": "not-valid"}},
        {"id": "ag-worker", "slug": "adhoc-dev", "template": "developer", "labels": {}},
    ]
    usage_1 = {"rows": [
        {"agent_id": "ag-coord", "model": "unknown-m", "calls": 10, "tokens": None},
        {"agent_id": "ag-worker", "model": "unknown-m", "calls": 5, "tokens": None},
    ]}
    ue_1 = build_unit_economics(usage_1, agents)
    assert ue_1 is not None
    # Zero double-counting in totals and null preserved.
    assert ue_1["totals"]["model_calls"] == 15
    assert ue_1["totals"]["summable_tokens"] is None
    assert ue_1["unattributed_overhead"]["model_calls"] == 15
    assert ue_1["standing_coordinator_overhead"]["model_calls"] == 10
    assert ue_1["standing_coordinator_overhead"]["summable_tokens"] is None
    assert ue_1["unattributed_worker_overhead"]["model_calls"] == 5

    # Coordinator increase alone does NOT wake.
    usage_coord_up = {"rows": [
        {"agent_id": "ag-coord", "model": "unknown-m", "calls": 25, "tokens": None},
        {"agent_id": "ag-worker", "model": "unknown-m", "calls": 5, "tokens": None},
    ]}
    ue_coord_up = build_unit_economics(usage_coord_up, agents)
    d_quiet = compute_activity_delta(_base_snapshot(ue=ue_coord_up), _base_snapshot(ue=ue_1))
    assert d_quiet["new_model_calls"] == 0 and d_quiet["has_new_activity"] is False

    # Worker increase DOES wake even while coordinator is also in unattributed_overhead.
    usage_worker_up = {"rows": [
        {"agent_id": "ag-coord", "model": "unknown-m", "calls": 25, "tokens": None},
        {"agent_id": "ag-worker", "model": "unknown-m", "calls": 8, "tokens": None},
    ]}
    ue_worker_up = build_unit_economics(usage_worker_up, agents)
    d_wake = compute_activity_delta(_base_snapshot(ue=ue_worker_up), _base_snapshot(ue=ue_coord_up))
    assert d_wake["new_model_calls"] == 3 and "new_model_calls" in d_wake["reasons"]
