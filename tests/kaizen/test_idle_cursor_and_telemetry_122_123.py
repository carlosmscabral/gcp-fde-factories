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
            return 0, json.dumps({"data": {"repository": {"p10": {"timelineItems": {"totalCount": 20, "filteredCount": 2}}, "p11": {"timelineItems": {"totalCount": 15, "filteredCount": 1}}}}}), ""
        if cmd[:2] == ["gh", "api"] and "/actions/runs/501/jobs" in cmd[2]:
            return 0, json.dumps({"jobs": [
                {"name": "unit", "status": "completed", "conclusion": "success", "created_at": "2026-12-30T00:00:00Z", "started_at": "2026-12-30T00:02:00Z", "completed_at": "2026-12-30T00:12:00Z"},
                {"name": "deploy", "status": "completed", "conclusion": "skipped", "created_at": "2026-12-30T00:00:00Z", "started_at": "2026-12-30T00:00:00Z", "completed_at": "2026-12-30T00:00:00Z"},
                {"name": "pr-hygiene", "status": "completed", "conclusion": "success", "created_at": "2026-12-30T00:00:00Z", "started_at": "2026-12-30T00:00:00Z", "completed_at": "2026-12-30T00:00:30Z"},
                {"name": "queued", "status": "queued", "conclusion": None, "created_at": "2026-12-30T00:00:00Z", "started_at": None, "completed_at": None},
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


@pytest.mark.regression("C4-R1")
def test_c4_r1_work_item_schema_and_template_non_contamination() -> None:
    """Locks C4-3 (no template contamination) and G9 (no LF/CR or truncation bypass across regex and schema)."""
    from scripts.lib.kaizen_collector import _is_kaizen_self_agent
    from scripts.lib.pr_cost_estimate import validate_unit_economics_payload
    from scripts.lib.schema_validator import validate_against_schema

    # G9: LF/CR and >64-char labels are rejected before normalization/truncation in all validators.
    long_deploy = "v" + "1" * 52 + "-rc2-deploy-junk"
    assert len(long_deploy) > 64
    for bad in ("v1-rc2-deploy\n", "v1-rc2-deploy\r", long_deploy, "v\u0661-rc2-deploy"):
        assert not WORK_ITEM_RE.fullmatch(bad), repr(bad)
        ue = build_unit_economics({"rows": [{"agent_id": "a", "calls": 2, "model": "other", "tokens": None}]}, [{"id": "a", "slug": "w", "labels": {"work_item": bad}}])
        assert ue is not None and ue["by_work_item"] == []
        # Inject raw invalid value directly to confirm Draft 2020-12 schema also rejects it.
        valid_ue = build_unit_economics({"rows": [{"agent_id": "a", "calls": 2, "model": "other", "tokens": None}]}, [{"id": "a", "slug": "w", "labels": {"work_item": "v1-rc2-deploy"}}])
        assert valid_ue is not None
        valid_ue["by_work_item"][0]["work_item"] = bad
        assert validate_against_schema(_base_snapshot(ue=valid_ue), SCHEMA_PATH), repr(bad)
        assert validate_unit_economics_payload(valid_ue, SCHEMA_PATH), repr(bad)

    # C4-3: a developer named kaizen-fix-docs does not mark sibling sw-developer workers as standing.
    agents = [
        {"id": "c1", "slug": "sw-coordinator", "template": "sw-coordinator", "labels": {}},
        {"id": "k1", "slug": "kaizen-fix-docs", "template": "sw-developer", "labels": {}},
        {"id": "d1", "slug": "dev-1", "template": "sw-developer", "labels": {}},
    ]
    base_standing = {"sw-coordinator"}
    standing_ids: set[str] = set()
    standing_slugs = set(base_standing)
    for ag in agents:
        tmpl = str(ag.get("template") or "").strip()
        id_vals = [str(ag.get(k) or "").strip() for k in ("slug", "name") if str(ag.get(k) or "").strip()]
        if (tmpl and _is_kaizen_self_agent(tmpl, base_standing)) or any(_is_kaizen_self_agent(v, base_standing) for v in id_vals):
            standing_ids.add(str(ag["id"]).lower())
            standing_slugs.update(v.lower() for v in id_vals)
    assert "sw-developer" not in standing_slugs
    ue = build_unit_economics(
        {"rows": [
            {"agent_id": "c1", "calls": 9, "model": "m", "tokens": None},
            {"agent_id": "k1", "calls": 1, "model": "m", "tokens": None},
            {"agent_id": "d1", "calls": 505, "model": "m", "tokens": None},
        ]},
        agents,
        standing_agent_ids=standing_ids,
        standing_agent_slugs=standing_slugs,
    )
    assert ue is not None
    assert ue["standing_coordinator_overhead"]["model_calls"] == 10
    assert ue["unattributed_worker_overhead"]["model_calls"] == 505


@pytest.mark.regression("C4-R1")
def test_c4_r1_lagging_cap_rotation_legacy_aging_and_ops_error(tmp_path: pathlib.Path) -> None:
    """Locks C4-2/G1, G2, G3, G4, G5, G6, G7/C4-9, C4-5/G10, C4-7, and C4-8."""
    from scripts.lib.kaizen_collector import (
        _load_configured_operator_senders,
        _unlink_acked_snapshot,
        infer_trusted_private_root,
        validate_private_kaizen_path,
    )
    from scripts.lib.kaizen_feedback import _select_active_conversations

    # C4-2/G1: lagging cursor (< global) survives 100-entry prune even when not in protected_ids.
    cursors = {f"c-{i:03d}": "2026-12-29T12:00:00Z" for i in range(100)}
    cursors["old-lagging"] = "2026-12-25T12:00:00Z"
    pruned = _prune_conversation_cursors(cursors, cap=100, global_cursor_utc="2026-12-29T12:00:00Z")
    assert len(pruned) == 100 and "old-lagging" in pruned

    # G2: 20 recently scanned DMs do not starve an older-scanned group conversation.
    t_old = dt.datetime(2026, 12, 20, 0, 0, tzinfo=dt.timezone.utc)
    raw_convs = [{"id": f"dm-{i}", "kind": "direct", "lastActivityAt": "2026-12-30T00:00:00Z"} for i in range(20)]
    raw_convs.append({"id": "grp-z", "kind": "group", "lastActivityAt": "2026-12-30T00:00:00Z"})
    cur_map = {f"dm-{i}": "2026-12-29T00:00:00Z" for i in range(20)}
    cur_map["grp-z"] = "2026-12-21T00:00:00Z"
    selected, _, _ = _select_active_conversations(raw_convs, "", cur_map, t_old, {}, [])
    assert selected[0][0] == "grp-z"

    # G3 + C4-8: real dir inside symlinked ancestor under /tmp rejected; most specific root wins.
    real_dir = tmp_path / "real" / "sub"
    real_dir.mkdir(parents=True)
    link_dir = tmp_path / "link"
    link_dir.symlink_to(tmp_path / "real")
    with pytest.raises(ValueError, match="symlink"):
        validate_private_kaizen_path(link_dir / "sub" / "proposals.state.json")
    home_like = pathlib.Path.home()
    repo_like = home_like / "nested-repo-check"
    assert infer_trusted_private_root(repo_like / ".factory" / "kaizen" / "s.json", repo_dir=repo_like) == repo_like

    # G4 aging: active run with undelivered pending_directive_ids wakes at >5d; run_id=None after partial ack stays quiet.
    snap = _base_snapshot("2026-12-30T12:00:00Z")
    d_age = compute_activity_delta(
        snap, snap,
        pending_run_id="abc",
        pending_created_at_utc="2026-12-24T00:00:00Z",
        pending_directive_ids=["dec:old"],
        pending_delivered_ids=[],
        window_end_utc="2026-12-30T12:00:00Z",
    )
    assert "aging_operator_feedback" in d_age["reasons"]
    d_no_run = compute_activity_delta(
        snap, snap,
        pending_run_id=None,
        pending_created_at_utc="2026-12-24T00:00:00Z",
        pending_directive_ids=["dec:old"],
        pending_delivered_ids=[],
        window_end_utc="2026-12-30T12:00:00Z",
    )
    assert "aging_operator_feedback" not in d_no_run["reasons"]

    # G5: non-list operator_senders fails closed with error.
    bad_repo = tmp_path / "bad_ops"
    (bad_repo / ".factory").mkdir(parents=True)
    (bad_repo / ".factory" / "factory.yaml").write_text("kaizen:\n  operator_senders: alice\n", encoding="utf-8")
    ops, enforce, errs = _load_configured_operator_senders(bad_repo)
    assert ops == [] and enforce is True and errs

    # G6: legacy state without pending_delivered_ids normalizes to pending_directive_ids on load.
    st_file = tmp_path / "legacy.json"
    st_file.write_text(json.dumps({"pending_run_id": "abc", "pending_directive_ids": ["msg:legacy"]}), encoding="utf-8")
    loaded = load_kaizen_state(st_file, strict=True)
    assert loaded["pending_delivered_ids"] == ["msg:legacy"]

    # G7/C4-9: _unlink_acked_snapshot refuses paths outside scratchpad_dir or through symlinked parents.
    sp = tmp_path / "sp"
    outside = tmp_path / "outside"
    sp.mkdir()
    outside.mkdir()
    victim = outside / "kaizen-snapshot.0123456789abcdef.json"
    victim.write_text("keep", encoding="utf-8")
    _unlink_acked_snapshot(str(victim), "0123456789abcdef", sp)
    assert victim.exists()
    (sp / "sub").symlink_to(outside)
    _unlink_acked_snapshot(str(sp / "sub" / victim.name), "0123456789abcdef", sp)
    assert victim.exists()

    # C4-5/G10: skipped github_ci reports rework_reason=None (not zeros).
    st_skip, data_skip, _, _ = collect_github_ci(None, lambda _c, _d: (0, "", ""))
    assert st_skip == "skipped" and data_skip["rework_reason"] is None

    # G5 active ops_err: downgraded passive feedback is not acked and cursors do not advance.
    from scripts.lib.kaizen_collector import ack_pending_feedback, write_validated_snapshot

    ops_state = tmp_path / "ops_state.json"
    ops_hist = tmp_path / "ops_hist"
    ops_scr = tmp_path / "ops_scr"
    ops_scr.mkdir()
    ops_out = ops_scr / "snap.json"
    ops_fb = _empty_fb("2026-12-23T12:00:00Z", "2026-12-30T12:00:00Z")
    ops_fb["human_chat_signals"] = [
        {
            "id": "msg:sig",
            "channel": "hub_conversation",
            "ts_utc": "2026-12-30T11:00:00Z",
            "author_ref": "user:1234abcd",
            "conversation_ref": "c1",
            "excerpt": "kaizen: add rollback table",
            "already_proposed": False,
        }
    ]
    ops_snap = _base_snapshot("2026-12-30T12:00:00Z", fb=ops_fb)
    ops_res: dict[str, Any] = {}
    errs_ops = write_validated_snapshot(
        ops_snap, ops_out, SCHEMA_PATH, history_dir=ops_hist, proposal_state_path=ops_state,
        cursor_plan={"window_end_utc": "2026-12-30T11:58:00Z", "pending_feedback_cursor_utc": "2026-12-30T11:58:00Z", "pending_conversation_cursors": {"c1": "2026-12-30T11:58:00Z"}},
        has_operator_senders_error=True, scratchpad_dir=ops_scr,
        now_utc=dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.timezone.utc), write_result_out=ops_res,
    )
    assert errs_ops == []
    assert ops_res.get("pending_run_id") is None
    if ops_res.get("pending_run_id"):
        ack_pending_feedback(ops_state, run_id=ops_res["pending_run_id"])
    loaded_ops = load_kaizen_state(ops_state, strict=True) if ops_state.exists() else {}
    assert loaded_ops.get("feedback_cursor_utc") is None
    assert "msg:sig" not in (loaded_ops.get("acked_directive_ids") or [])


@pytest.mark.regression("C4-R2")
def test_c4_r2_eviction_payload_ops_err_loop_yaml_redaction_schema_and_cap(tmp_path: pathlib.Path) -> None:
    """Locks R2-1/R2.2 (no ops_err wake loop), R2.1 (evicted payload purge), R2.3 (redaction), R2.4 (schema), and R2.5 (strict cap)."""
    from scripts.lib.kaizen_collector import (
        _load_configured_operator_senders,
        ack_pending_feedback,
        write_validated_snapshot,
    )
    from scripts.lib.kaizen_verifier import write_proposal_state

    # R2.3: YAML parse error omits raw config line text; R2.4: null/invalid/oversized fail closed, omitted and [] allowed.
    repo = tmp_path / "sel"
    f = repo / ".factory" / "factory.yaml"
    f.parent.mkdir(parents=True)
    f.write_text("kaizen:\n  operator_senders: [alice]\n  note: [SAMPLE_SECRET_LINE\n", encoding="utf-8")
    ops, enf, errs = _load_configured_operator_senders(repo)
    assert ops == [] and enf is True and errs and "SAMPLE_SECRET_LINE" not in " ".join(errs)
    for bad_yaml in (
        "kaizen: null\n",
        "kaizen:\n  operator_senders: null\n",
        "kaizen:\n  operator_senders: ['bad value']\n",
        "kaizen:\n  operator_senders: [" + ", ".join(f"u{i:02d}" for i in range(51)) + "]\n",
    ):
        f.write_text(bad_yaml, encoding="utf-8")
        ops, enf, errs = _load_configured_operator_senders(repo)
        assert ops == [] and enf is True and errs, bad_yaml
    for ok_yaml in ("kaizen: {}\n", "kaizen:\n  operator_senders: []\n"):
        f.write_text(ok_yaml, encoding="utf-8")
        ops, enf, errs = _load_configured_operator_senders(repo)
        assert ops == [] and enf is False and errs == [], ok_yaml

    # R2-1/R2.2: ops_err omits floor_gap and fresh aging wakes; recovers once cleared.
    stale_fb = _empty_fb("2026-12-20T00:00:00Z", "2026-12-30T00:00:00Z")
    stale_fb["human_chat_signals"] = [
        {"id": "msg:old", "channel": "hub_conversation", "ts_utc": "2026-12-21T00:00:00Z", "author_ref": "user:1234abcd", "conversation_ref": "c1", "excerpt": "passive", "already_proposed": False}
    ]
    snap_err = _base_snapshot("2026-12-30T00:00:00Z", fb=stale_fb)
    plan_ok = {"pending_feedback_cursor_utc": "2026-12-29T23:58:00Z", "pending_decisions_cursor_utc": "2026-12-29T23:58:00Z"}
    for day in range(3):
        ts = f"2026-12-{28 + day}T00:00:00Z"
        d_err = compute_activity_delta(
            snap_err, snap_err, floored_streams=["default"], cursor_plan={**plan_ok, "operator_senders_error": True},
            window_end_utc=ts, has_operator_senders_error=True,
        )
        assert d_err["reasons"] == [] and d_err["has_new_activity"] is False
    d_fixed = compute_activity_delta(
        snap_err, snap_err, floored_streams=["default"], cursor_plan=plan_ok,
        window_end_utc="2026-12-30T00:00:00Z", has_operator_senders_error=False,
    )
    assert "operator_feedback_floor_gap" in d_fixed["reasons"] and "aging_operator_feedback" in d_fixed["reasons"]

    # R2.1: age-evicted ID purges its stored pending_explicit_directives payload across active/idle and ack.
    st_path = tmp_path / "evict.json"
    scr = tmp_path / "scr"
    scr.mkdir()
    item = {"id": "msg:old-exp", "channel": "hub_conversation", "ts_utc": "2026-12-01T00:00:00Z", "author_ref": "user:1234abcd", "conversation_ref": "c1", "excerpt": "keep", "already_proposed": False}
    write_proposal_state(
        st_path, [], pending_run_id=None, pending_directive_ids=["msg:old-exp"],
        pending_delivered_ids=None, pending_directive_first_seen={"msg:old-exp": "2026-12-01T00:00:00Z"},
        pending_explicit_directives=[item], pending_created_at_utc="2026-12-01T00:00:00Z",
    )
    res_ev: dict[str, Any] = {}
    write_validated_snapshot(
        _base_snapshot("2026-12-12T00:00:00Z", fb=None), scr / "out.json", SCHEMA_PATH,
        proposal_state_path=st_path, idle=False, scratchpad_dir=scr,
        now_utc=dt.datetime(2026, 12, 12, 0, 0, tzinfo=dt.timezone.utc), write_result_out=res_ev,
    )
    st_after = load_kaizen_state(st_path, strict=True)
    assert st_after["pending_directive_ids"] == [] and st_after["pending_explicit_directives"] == []
    assert res_ev.get("pending_run_id") is None

    # R2.1 ack: orphaned pending_explicit_directives without ID is dropped on ack.
    st_ack = tmp_path / "ack.json"
    write_proposal_state(st_ack, [], pending_run_id="0123456789abcdef", pending_directive_ids=[], pending_delivered_ids=[], pending_explicit_directives=[item])
    ack_pending_feedback(st_ack, run_id="0123456789abcdef", scratchpad_dir=scr)
    assert load_kaizen_state(st_ack, strict=True)["pending_explicit_directives"] == []

    # R2.5 + R2-2: cap stays strictly at 100, preserves 100 lagging anchors, drops 101st with deduplicated warning.
    cursors = {f"lag-{i:03d}": "2026-12-17T00:00:00Z" for i in range(100)}
    cursors["new-at-global"] = "2026-12-19T00:00:00Z"
    warns: list[str] = []
    dropped: list[str] = []
    pruned = _prune_conversation_cursors(
        cursors, cap=100, protected_ids=["new-at-global"], global_cursor_utc="2026-12-19T00:00:00Z",
        warnings_out=warns, dropped_out=dropped,
    )
    _prune_conversation_cursors(
        cursors, cap=100, protected_ids=["new-at-global"], global_cursor_utc="2026-12-19T00:00:00Z",
        warnings_out=warns,
    )
    assert len(pruned) == 100 and "new-at-global" not in pruned and dropped == ["new-at-global"]
    assert len(warns) == 1 and "1 dropped" in warns[0]


@pytest.mark.regression("C4-R3")
def test_c4_r3_stale_read_cursors_do_not_starve_quarantined_anchor(tmp_path: pathlib.Path) -> None:
    """Locks R3-1: 100 fully read unlisted cursors evict so a failing/quarantined anchor does not stall global cursor."""
    from scripts.lib.kaizen_collector import write_validated_snapshot
    from scripts.lib.kaizen_verifier import write_proposal_state

    st_path = tmp_path / "state.json"
    scr = tmp_path / "scr"
    scr.mkdir()
    stale = {f"read-{i:03d}": "2026-01-10T00:00:00Z" for i in range(100)}
    # Explicit empty unread_conversation_ids marks all 100 stale entries as fully read.
    write_proposal_state(
        st_path, [], feedback_cursor_utc="2026-05-01T00:00:00Z", decisions_cursor_utc="2026-05-01T00:00:00Z",
        conversation_cursors=stale, unread_conversation_ids=[],
    )
    snap = _base_snapshot("2026-05-02T03:00:00Z", fb=_empty_fb("2026-05-01T00:00:01Z", "2026-05-02T03:00:00Z"))
    plan = {
        "window_end_utc": "2026-05-02T03:00:00Z",
        "anchor_conversation_cursors": {"dead": "2026-05-01T00:00:00Z"},
        "pending_feedback_cursor_utc": "2026-05-02T03:00:00Z",
        "pending_decisions_cursor_utc": "2026-05-02T03:00:00Z",
        "required_anchored_conversations": ["dead"],
        "quarantined_conversations": ["dead"],
        "stream_outcomes": {"conversations_list": "scanned", "decisions": "ok"},
    }
    errs = write_validated_snapshot(
        snap, scr / "out.json", SCHEMA_PATH, proposal_state_path=st_path, idle=True,
        cursor_plan=plan, scratchpad_dir=scr, now_utc=dt.datetime(2026, 5, 2, 3, 0, tzinfo=dt.timezone.utc),
    )
    assert errs == []
    after = load_kaizen_state(st_path, strict=True)
    assert len(after["conversation_cursors"]) == 100
    assert after["conversation_cursors"]["dead"] == "2026-05-01T00:00:00Z"
    assert after["unread_conversation_ids"] == ["dead"]
    assert after["feedback_cursor_utc"] == "2026-05-02T02:58:00Z"

    # Legacy file without unread_conversation_ids key fails safe by normalizing lagging cursors as unread.
    legacy_path = tmp_path / "legacy_lag.json"
    legacy_path.write_text(
        json.dumps({"schema_version": "1", "proposals": [], "feedback_cursor_utc": "2026-05-01T00:00:00Z", "conversation_cursors": {"old": "2026-04-20T00:00:00Z", "fresh": "2026-05-01T00:00:00Z"}}),
        encoding="utf-8",
    )
    assert load_kaizen_state(legacy_path, strict=True)["unread_conversation_ids"] == ["old"]


@pytest.mark.regression("C4-R4")
def test_c4_r4_unlisted_unread_equal_to_global_survives_simultaneous_new(tmp_path: pathlib.Path) -> None:
    """Locks G-R4.1: an unread anchor equal to prior global stays protected when unlisted alongside a new conversation."""
    from scripts.lib.kaizen_collector import ack_pending_feedback, write_validated_snapshot
    from scripts.lib.kaizen_verifier import write_proposal_state

    for active in (False, True):
        st_path = tmp_path / f"st_{active}.json"
        scr = tmp_path / f"scr_{active}"
        scr.mkdir()
        cursors = {f"read-{i:02d}": "2026-12-19T12:00:00Z" for i in range(99)}
        cursors["error"] = "2026-12-19T12:00:00Z"
        write_proposal_state(
            st_path, [], feedback_cursor_utc="2026-12-19T12:00:00Z", decisions_cursor_utc="2026-12-19T12:00:00Z",
            conversation_cursors=cursors, unread_conversation_ids=["error"],
        )
        # T+1d: 'error' is unlisted while 'new' enters simultaneously; 'error' must keep its unread mark and anchor.
        snap = _base_snapshot("2026-12-21T12:00:00Z", fb=_empty_fb("2026-12-19T12:00:01Z", "2026-12-21T12:00:00Z"))
        plan = {
            "window_end_utc": "2026-12-21T12:00:00Z",
            "anchor_conversation_cursors": {"new": "2026-12-19T12:00:00Z"},
            "pending_feedback_cursor_utc": "2026-12-21T12:00:00Z",
            "pending_conversation_cursors": {"new": "2026-12-21T12:00:00Z"},
            "pending_decisions_cursor_utc": "2026-12-21T12:00:00Z",
            "required_anchored_conversations": [],
            "stream_outcomes": {"conversations_list": "scanned", "decisions": "ok"},
        }
        res: dict[str, Any] = {}
        errs = write_validated_snapshot(
            snap, scr / "out.json", SCHEMA_PATH, proposal_state_path=st_path, idle=not active,
            cursor_plan=plan, scratchpad_dir=scr,
            now_utc=dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc), write_result_out=res,
        )
        assert errs == []
        if active and res.get("pending_run_id"):
            ack_pending_feedback(st_path, run_id=res["pending_run_id"], scratchpad_dir=scr)
        after = load_kaizen_state(st_path, strict=True)
        assert len(after["conversation_cursors"]) == 100
        assert after["conversation_cursors"].get("error") == "2026-12-19T12:00:00Z"
        assert "error" in after["unread_conversation_ids"]
        assert after["feedback_cursor_utc"] != "2026-12-19T12:00:00Z"


@pytest.mark.regression("C4-R5")
def test_c4_r5_listed_returning_unread_past_8d_survives_until_ack(tmp_path: pathlib.Path) -> None:
    """Locks G-R5.1: a listed unread conversation at 9d stays protected after an unacked active run, even if bucket-truncated, until ack."""
    from scripts.lib.kaizen_collector import ack_pending_feedback, write_validated_snapshot
    from scripts.lib.kaizen_verifier import write_proposal_state

    st_path = tmp_path / "ret.json"
    scr = tmp_path / "scr"
    scr.mkdir()
    cursors = {f"read-{i:02d}": "2026-12-19T12:00:00Z" for i in range(99)}
    cursors["returning"] = "2026-12-11T12:00:00Z"
    write_proposal_state(
        st_path, [], feedback_cursor_utc="2026-12-19T12:00:00Z", decisions_cursor_utc="2026-12-19T12:00:00Z",
        conversation_cursors=cursors, unread_conversation_ids=["returning"],
    )
    snap = _base_snapshot("2026-12-20T12:00:00Z", fb=_empty_fb("2026-12-11T12:00:01Z", "2026-12-20T12:00:00Z"))
    # Even when bucket truncation leaves pending_conversation_cursors empty, listed_conversation_ids prevents premature expiry.
    plan_trunc = {
        "window_end_utc": "2026-12-20T12:00:00Z",
        "anchor_conversation_cursors": {"new": "2026-12-19T12:00:00Z"},
        "pending_conversation_cursors": {},
        "required_anchored_conversations": [],
        "conversations_list_ok": True,
        "listed_conversation_ids": ["returning", "new"],
        "stream_outcomes": {"conversations_list": "incomplete", "decisions": "ok"},
    }
    res1: dict[str, Any] = {}
    assert write_validated_snapshot(
        snap, scr / "out.json", SCHEMA_PATH, proposal_state_path=st_path, idle=False,
        cursor_plan=plan_trunc, scratchpad_dir=scr,
        now_utc=dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc), write_result_out=res1,
    ) == []
    mid = load_kaizen_state(st_path, strict=True)
    assert len(mid["conversation_cursors"]) == 100
    assert mid["conversation_cursors"].get("returning") == "2026-12-11T12:00:00Z"
    assert "returning" in mid["unread_conversation_ids"]

    # Second run completes and promotes 'returning'; ack clears unread protection.
    plan_ok = {**plan_trunc, "pending_conversation_cursors": {"returning": "2026-12-21T12:00:00Z"}, "stream_outcomes": {"conversations_list": "scanned", "decisions": "ok"}}
    res2: dict[str, Any] = {}
    assert write_validated_snapshot(
        snap, scr / "out.json", SCHEMA_PATH, proposal_state_path=st_path, idle=False,
        cursor_plan=plan_ok, scratchpad_dir=scr,
        now_utc=dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc), write_result_out=res2,
    ) == []
    assert res2.get("pending_run_id")
    ack_pending_feedback(st_path, run_id=res2["pending_run_id"], scratchpad_dir=scr)
    after = load_kaizen_state(st_path, strict=True)
    assert "returning" not in after["unread_conversation_ids"]
