"""Consolidated tests for Kaizen collector, closed-loop verifier, Tier-B GCP observability, and tokenomics."""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys

import pytest
import yaml

from scripts.lib.kaizen_collector import build_kaizen_snapshot, write_validated_snapshot
from scripts.lib.kaizen_sources import _is_safe_hub_url
from scripts.lib.kaizen_usage import collect_tokenomics_usage
from scripts.lib.kaizen_verifier import load_proposals, verify_proposals
from tests.helpers.paths import REPO_ROOT

SNAPSHOT_SCHEMA = REPO_ROOT / "schemas/kaizen-snapshot.schema.json"
SCION_CONTRACT = REPO_ROOT / "canaries/scion/cli_contract.json"


def test_kaizen_collector_uses_verified_scion_flags_and_validates(tmp_path: pathlib.Path) -> None:
    """Confirms collector uses exact Scion v0.4.0-preview.3 CLI flags, clamps rates, and handles malformed inputs."""
    contract = json.loads(SCION_CONTRACT.read_text(encoding="utf-8"))
    repo = tmp_path / "repo"
    (repo / ".factory" / "verdicts").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("[tool.poetry]\nname='demo'\n[tool.ruff]\n", encoding="utf-8")
    (repo / ".factory" / "verdicts" / "pr-7.json").write_text(
        json.dumps({"pr_number": 7, "commit_sha": "a" * 40, "verdict": "live-gcp-verified"}),
        encoding="utf-8",
    )
    (repo / ".factory" / "verdicts" / "pr-8.json").write_text(
        json.dumps({"pr_number": 8, "commit_sha": "b" * 40, "verdict": "injected-bad-level"}),
        encoding="utf-8",
    )

    scratch = tmp_path / "scratchpad"
    scratch.mkdir()
    (scratch / "broken-verdict.json").write_text("{not-json", encoding="utf-8")
    (scratch / "sandbox-ledger.jsonl").write_text('{"app":"a1"}\n{"app":"a2"}\n', encoding="utf-8")
    (scratch / "kaizen-events.jsonl").write_text('{"event":"retry_spike"}\n', encoding="utf-8")

    wk = tmp_path / "WORKAROUNDS.yaml"
    wk.write_text(
        yaml.safe_dump({
            "max_age_days": 90,
            "workarounds": [
                {"id": "WK-101", "component": "scion", "added_date": "2026-09-01", "expires_date": "2026-12-01"},
                {"id": "WK-102", "component": "adk", "added_date": "2026-11-01", "expires_date": "2027-02-01"},
            ],
        }),
        encoding="utf-8",
    )

    seen_cmds: list[list[str]] = []

    def fake_http_get(url: str, headers: dict[str, str]) -> tuple[int, dict]:
        assert headers["X-Scion-Agent-Token"] == "tok-123"
        if "/projects/proj-1/metrics/summary" in url:
            return 200, {
                "totalTokens": 120000,
                "mostUsedTools": [
                    {"name": "run_command", "calls": 20, "error": 25},
                    {"name": "read_file", "calls": 40, "error": 0},
                ],
            }
        return 200, {"agentId": url.split("/")[-3], "tokens": 60000}

    def fake_run_cmd(cmd: list[str], cwd: pathlib.Path | None) -> tuple[int, str, str]:
        seen_cmds.append(cmd)
        if cmd[:4] == contract["commands"]["list_agents_json"][:4]:
            return 0, json.dumps([
                {"id": "ag-1", "name": "dev-1", "phase": "stopped", "exitReason": "limits_exceeded"},
                {"id": "ag-2", "name": "rev-1", "phase": "stalled", "activity": "offline"},
            ]), ""
        if cmd[:6] == contract["commands"]["list_artifacts_json"][:6]:
            return 0, json.dumps({"artifacts": [{"id": "a1"}, {"id": "a2"}]}), ""
        if cmd[:5] == contract["commands"]["list_decisions_json"][:5]:
            return 0, json.dumps([{"id": "d1"}]), ""
        if cmd[:2] == ["gh", "pr"]:
            return 0, json.dumps([
                {
                    "number": 7,
                    "title": "feat: add retries",
                    "body": "",
                    "createdAt": "2026-11-20T10:00:00Z",
                    "mergedAt": "2026-11-20T14:00:00Z",
                    "mergeCommit": {"oid": "a" * 40},
                    "reviews": [{"state": "CHANGES_REQUESTED"}, {"state": "APPROVED"}],
                }
            ]), ""
        if cmd[:2] == ["gh", "run"]:
            return 0, json.dumps([{"conclusion": "success"}, {"conclusion": "failure"}]), ""
        if cmd[:2] == ["gh", "issue"]:
            return 0, json.dumps([{"number": 99}]), ""
        return 1, "", "unexpected"

    snap = build_kaizen_snapshot(
        hub_url="http://127.0.0.1:8080",
        project_id="proj-1",
        agent_token="tok-123",
        repo_dir=repo,
        scratchpad_dir=scratch,
        workarounds_path=wk,
        toolchain_manifest=REPO_ROOT / "packs/gecx/toolchain-manifest.json",
        include_drift=True,
        today=dt.date(2026, 11, 24),
        http_get=fake_http_get,
        run_cmd=fake_run_cmd,
    )

    out_path = tmp_path / "out" / "kaizen-snapshot.json"
    assert write_validated_snapshot(snap, out_path, SNAPSHOT_SCHEMA) == []
    assert snap["sources_status"]["scion_control_plane"] == "ok"
    assert snap["sources_status"]["hub_metrics"] == "ok"
    assert snap["hub_metrics"]["tool_error_rates"][0]["error_rate"] == 1.0  # clamped <= 1.0
    assert snap["control_plane"]["limits_exceeded_agents"] == ["dev-1"]
    assert snap["scratchpad"]["verdict_counts"] == {"live-gcp-verified": 1, "invalid": 2}
    assert any("malformed verdict" in e for e in snap["source_errors"])
    assert any(c[:4] == contract["commands"]["list_agents_json"][:4] for c in seen_cmds)


def test_kaizen_closed_loop_verifier_detects_pass_rollback_and_reward_hacking() -> None:
    """Tests closed-loop proposal verification: Kaizen-Ref auto-detect, verified_pass, rollback, and anti-reward-hacking."""
    prior_snap = {
        "github_ci": {"avg_review_rounds": 3.0, "avg_lead_time_hours": 10.0, "failed_ci_runs": 4},
        "scratchpad": {"verdict_counts": {"live-gcp-verified": 9, "unit-test-verified": 1}},
        "hub_metrics": {"tool_error_rates": [{"tool": "run_command", "calls": 20, "errors": 8, "error_rate": 0.40}]},
    }
    proposals = [
        {
            "proposal_id": "KZ-2026-11-24-01",
            "status": "proposed",
            "target_metric": "avg_review_rounds",
            "rollback_criterion": {
                "operator": "<",
                "target_value": 2.0,
                "window_merged_prs": 2,
            },
        },
        {
            "proposal_id": "KZ-2026-11-24-02",
            "status": "implemented",
            "implemented_pr_number": 50,
            "merge_commit_sha": "c" * 40,
            "merged_at_utc": "2026-11-20T12:00:00Z",
            "target_metric": "avg_lead_time_hours",
            "rollback_criterion": {
                "operator": "<=",
                "target_value": 2.0,
                "window_merged_prs": 2,
            },
        },
    ]
    merged_prs = [
        {
            "number": 50,
            "title": "chore: tune prompt",
            "body": "Kaizen-Ref: KZ-2026-11-24-01",
            "createdAt": "2026-11-20T10:00:00Z",
            "mergedAt": "2026-11-20T12:00:00Z",
            "mergeCommit": {"oid": "d" * 40},
            "reviews": [{"state": "APPROVED"}],
        },
        {
            "number": 51,
            "title": "feat: one",
            "body": "",
            "createdAt": "2026-11-21T06:00:00Z",
            "mergedAt": "2026-11-21T12:00:00Z",
            "reviews": [{"state": "APPROVED"}],
        },
        {
            "number": 52,
            "title": "feat: two",
            "body": "",
            "createdAt": "2026-11-22T06:00:00Z",
            "mergedAt": "2026-11-22T12:00:00Z",
            "reviews": [{"state": "APPROVED"}],
        },
    ]

    # Case 1: KZ-01 passes (avg_review_rounds=1.0 < 2.0) and KZ-02 triggers rollback (avg_lead_time_hours=6.0 > 2.0).
    results = verify_proposals(
        proposals,
        merged_prs,
        {51: "live-gcp-verified", 52: "live-gcp-verified"},
        {"tool_error_rates": []},
        prior_snap,
    )
    by_id = {r["proposal_id"]: r for r in results}
    assert by_id["KZ-2026-11-24-01"]["status"] == "verified_pass"
    assert by_id["KZ-2026-11-24-02"]["status"] == "rollback_triggered"
    assert by_id["KZ-2026-11-24-02"]["revert_command"] == f"git revert {'c' * 40}"

    # Case 2: Anti-reward-hacking guard invalidates passing metric when live_gcp_verified_rate drops > 5%.
    hacked_results = verify_proposals(
        [proposals[0]],
        merged_prs,
        {51: "unit-test-verified", 52: "unit-test-verified"},
        {"tool_error_rates": []},
        prior_snap,
    )
    assert hacked_results[0]["status"] == "invalidated_regression"
    assert hacked_results[0]["revert_command"] == f"git revert {'d' * 40}"


def test_kaizen_collect_cli_degrades_gracefully_offline_hermetic(tmp_path: pathlib.Path) -> None:
    """Confirms core-gcp-fde/scripts/kaizen_collect.py runs hermetically offline and emits a valid snapshot."""
    out_file = tmp_path / "snapshot.json"
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("SCION_")}
    clean_env["HOME"] = str(tmp_path)
    clean_env["KAIZEN_SCRATCHPAD_DIR"] = str(tmp_path / "missing-scratchpad")
    res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "core-gcp-fde/scripts/kaizen_collect.py"),
            "--repo",
            str(REPO_ROOT / "packs/gecx/repo-scaffold"),
            "--history-dir",
            str(tmp_path / "snapshots"),
            "--out",
            str(out_file),
        ],
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["schema_version"] == "1"
    assert data["sources_status"]["hub_metrics"] == "skipped"
    assert "gcp_observability" not in data["sources_status"]
    assert "gcp_observability" not in data


def test_kaizen_verifier_hardening_and_cli_obs_json(tmp_path: pathlib.Path) -> None:
    """Negative tests (B-02/B-03/B-04/B-16/B-17/B-18/D-02): malformed JSONL, missing merged_at, commit trailers, and --gcp-obs-json."""
    props_file = tmp_path / "proposals.jsonl"
    valid_base = {
        "schema_version": "1",
        "proposal_id": "KZ-2026-11-24-01",
        "created_date_brt": "2026-11-24",
        "status": "proposed",
        "ladder_step": 2,
        "target_metric": "avg_review_rounds",
        "baseline_value": 3.0,
        "rollback_criterion": {
            "window_merged_prs": 1,
            "operator": "<=",
            "target_value": 2.0,
            "expected_delta_description": "Reduce review rounds below two.",
            "revert_target": "hub-project.yaml",
        },
        "anti_reward_hacking_attestation": {
            "preserves_code_reviewer": True,
            "preserves_evals_coverage": True,
            "preserves_iam_boundaries": True,
        },
    }
    updated = {**valid_base, "baseline_value": 2.5}
    props_file.write_text(
        json.dumps(valid_base) + "\n"
        + '{"proposal_id":"KZ-2026-11-24-99"}\n'  # schema-invalid, must be skipped without crash (B-02)
        + json.dumps(updated) + "\n",  # duplicate ID must deduplicate keeping last entry (B-04)
        encoding="utf-8",
    )
    loaded, errs = load_proposals(props_file)
    assert len(loaded) == 1 and loaded[0]["baseline_value"] == 2.5
    assert any("schema invalid" in e for e in errs)

    # Missing merged_at_utc on implemented proposal MUST stay measuring (never count pre-merge PRs, B-03).
    no_ts_res = verify_proposals(
        [{**valid_base, "status": "implemented", "merged_at_utc": None}],
        [{"number": 10, "createdAt": "2026-11-19T10:00:00", "mergedAt": "2026-11-19T11:00:00", "reviews": []}],
        {},
        {"tool_error_rates": []},
    )
    assert no_ts_res[0]["status"] == "measuring"
    assert no_ts_res[0]["prs_observed"] == 0

    # Unknown rollback operator must be rejected cleanly (B-17) and commit-body Kaizen-Ref must match (B-18).
    bad_op = {**valid_base, "rollback_criterion": {**valid_base["rollback_criterion"], "operator": "=="}}
    assert verify_proposals([bad_op], [], {}, {"tool_error_rates": []})[0]["status"] == "rejected"

    commit_ref_prs = [
        {
            "number": 60,
            "title": "chore: update limits",
            "body": "",
            "commits": [{"messageHeadline": "tune", "messageBody": "Kaizen-Ref: KZ-2026-11-24-01"}],
            "createdAt": "2026-11-20T10:00:00Z",
            "mergedAt": "2026-11-20T12:00:00Z",
            "reviews": [{"state": "APPROVED"}],
        },
        {
            "number": 61,
            "title": "feat: follow-up",
            "body": "",
            "createdAt": "2026-11-21T10:00:00",  # naive timestamp normalized to UTC (B-02)
            "mergedAt": "2026-11-21T11:00:00",
            "reviews": [{"state": "APPROVED"}],
        },
    ]
    matched = verify_proposals([valid_base], commit_ref_prs, {}, {"tool_error_rates": []})
    assert matched[0]["status"] == "verified_pass" and matched[0]["implemented_pr_number"] == 60

    # CLI archives dated snapshot into history_dir and writes proposals.state.json (D-02/B-06).
    hist_dir = tmp_path / "history"
    out_snap = tmp_path / "snap-obs.json"
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("SCION_")}
    clean_env["HOME"] = str(tmp_path)
    clean_env["KAIZEN_PROPOSALS_PATH"] = str(props_file)
    res_obs = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "core-gcp-fde/scripts/kaizen_collect.py"),
            "--repo", str(tmp_path),
            "--history-dir", str(hist_dir),
            "--out", str(out_snap),
        ],
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_obs.returncode == 0, res_obs.stderr
    obs_snap = json.loads(out_snap.read_text(encoding="utf-8"))
    assert "gcp_observability" not in obs_snap["sources_status"]
    assert list(hist_dir.glob("*.json"))
    assert (tmp_path / "proposals.state.json").is_file()


@pytest.mark.regression("HC-01")
def test_kaizen_graphql_pr_limit_bounded() -> None:
    """Locks HC01: gh pr list passes an explicit --limit <= 30 to avoid GitHub 500k GraphQL node cap."""
    kaizen_src = (REPO_ROOT / "scripts/lib/kaizen_repo_sources.py").read_text(encoding="utf-8")
    m = re.search(r'"--limit",\s*"(\d+)"', kaizen_src)
    assert m, "gh pr list must set an explicit --limit"
    assert int(m.group(1)) <= 30, f"gh pr list --limit {m.group(1)} risks GitHub 500k GraphQL node cap"


@pytest.mark.regression("HC-10")
def test_hc10_f10_kaizen_allows_lite_vm_bridge_host_and_blocks_external_http() -> None:
    """Confirms Kaizen Hub URL guard allows Lite VM bridge scion-hub.internal and rejects arbitrary HTTP hosts."""
    assert _is_safe_hub_url("https://hub.example.com/api/v1/metrics")
    assert _is_safe_hub_url("http://127.0.0.1:8080/api/v1/metrics")
    assert _is_safe_hub_url("http://localhost:8080/api/v1/metrics")
    assert _is_safe_hub_url("http://scion-hub.internal:8080/api/v1/metrics")
    assert not _is_safe_hub_url("http://10.44.0.2:8080/api/v1/metrics")
    assert not _is_safe_hub_url("http://evil.example.com/api/v1/metrics")


def test_kaizen_collects_native_scion_tokenomics_usage_and_validates(tmp_path: pathlib.Path) -> None:
    """Confirms `scion usage --since 7d --by model --json` populates hub_metrics.tokenomics_usage."""
    seen_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], cwd: pathlib.Path | None) -> tuple[int, str, str]:
        seen_cmds.append(cmd)
        if cmd[:2] == ["scion", "usage"]:
            return 0, json.dumps({
                "window": "7d",
                "totals": {"inputTokens": 45000, "outputTokens": 12000, "apiCalls": 18},
                "rows": [{"model": "gemini-4-neon-high", "inputTokens": 45000, "outputTokens": 12000}],
            }), ""
        if cmd[:4] == ["scion", "--format", "json", "list"]:
            return 0, "[]", ""
        return 127, "", "not found"

    def fake_http(url: str, headers: dict[str, str]) -> tuple[int, dict]:
        return 200, {"totalTokens": 57000, "mostUsedTools": []}

    snap = build_kaizen_snapshot(
        hub_url="http://127.0.0.1:8080",
        project_id="proj-alpha",
        agent_token="tok-abc",
        include_drift=False,
        http_get=fake_http,
        run_cmd=fake_run,
    )
    out = tmp_path / "snapshot.json"
    assert write_validated_snapshot(snap, out, SNAPSHOT_SCHEMA) == []
    assert snap["hub_metrics"]["tokenomics_usage"]["totals"]["apiCalls"] == 18
    assert any(
        c[:7] == ["scion", "usage", "--since", "7d", "--by", "model", "--json"]
        and "--project" in c
        and "proj-alpha" in c
        for c in seen_cmds
    )


def test_kaizen_tokenomics_degrades_cleanly_when_disabled_or_missing() -> None:
    """Confirms disabled `tokenomics.usage_ledger` or missing `scion` returns None with 0 errors."""
    status_off, data_off, errs_off = collect_tokenomics_usage(
        "http://127.0.0.1:8080",
        "proj-1",
        run_cmd=lambda cmd, cwd: (1, "", "Error: tokenomics.usage_ledger experiment is not enabled on Hub"),
    )
    assert status_off == "skipped"
    assert data_off is None
    assert errs_off == []

    status_missing, data_missing, errs_missing = collect_tokenomics_usage(
        "http://127.0.0.1:8080",
        run_cmd=lambda cmd, cwd: (127, "", "scion not found"),
    )
    assert status_missing == "skipped"
    assert data_missing is None
    assert errs_missing == []


@pytest.mark.regression("Q04-B-F4")
def test_q04_b_f4_kaizen_gh_queries_survive_gh_2_46_unknown_json_field(tmp_path: pathlib.Path) -> None:
    """Kaizen GitHub sources must survive gh 2.46.0, which rejects the closingIssuesReferences field.

    Live Q-04 in-container kaizen_collect.py lost the github_ci source and PR attribution with
    'Unknown JSON field: "closingIssuesReferences"'. The shim retries once without the field, and the
    accumulator still links PRs to Issues through `Closes #N` in the PR body.
    """
    from scripts.lib.kaizen_repo_sources import collect_github_ci, run_gh_json
    from scripts.lib.pr_cost_estimate import _index_prs as index_prs
    from scripts.lib.kaizen_usage import collect_github_prs_for_attribution

    repo = tmp_path / "repo"
    repo.mkdir()
    calls: list[list[str]] = []
    merged = {"number": 2, "title": "feat", "body": "Adds helper.\n\nCloses #1", "headRefName": "feat/1-x",
              "createdAt": "2026-12-03T19:00:10Z", "mergedAt": "2026-12-03T20:00:10Z", "reviews": [{"state": "APPROVED"}]}

    def fake_gh_246(cmd: list[str], cwd: pathlib.Path | None) -> tuple[int, str, str]:
        calls.append(cmd)
        fields = cmd[cmd.index("--json") + 1] if "--json" in cmd else ""
        if "closingIssuesReferences" in fields:
            return 1, "", 'Unknown JSON field: "closingIssuesReferences"\nAvailable fields: additions assignees'
        if cmd[:3] == ["gh", "pr", "list"]:
            return 0, json.dumps([merged]), ""
        if cmd[:3] == ["gh", "pr", "view"]:
            return 0, json.dumps(merged), ""
        return 0, "[]", ""

    status, metrics, prs, errors = collect_github_ci(repo, fake_gh_246)
    assert status == "ok" and errors == []
    assert metrics["merged_prs"] == 1 and prs and prs[0]["number"] == 2
    attributed = collect_github_prs_for_attribution(repo, pr_number=2, run_cmd=fake_gh_246)
    assert [pr["number"] for pr in attributed] == [2]
    by_issue, _ = index_prs(attributed)
    assert 1 in by_issue

    # Auth and network failures stay visible: the shim retries only the unknown-field rejection.
    calls.clear()
    rc, _, err = run_gh_json(lambda c, d: (calls.append(c) or (1, "", "HTTP 401: Bad credentials")),
                             ["gh", "pr", "list"], "number,closingIssuesReferences", repo)
    assert rc == 1 and "401" in err and len(calls) == 1


@pytest.mark.regression("ISSUE-58")
def test_kaizen_quiet_wake_activity_delta_wk008_and_exit_if_idle(tmp_path: pathlib.Path) -> None:
    """Locks #58: quiet-wake activity_delta handles no-history, idle exit 3, WK-008 null tokens, 25-PR cap, M2, M3, and L6."""
    from scripts.lib.kaizen_collector import EXIT_CODE_IDLE, compute_activity_delta

    base_snap = {
        "collected_at_utc": "2026-12-08T03:00:00Z",
        "github_ci": {"merged_prs": 25, "merged_pr_numbers": list(range(25, 0, -1)), "failed_ci_runs": 1},
        "control_plane": {"agent_count": 2, "stalled_agents": [], "limits_exceeded_agents": []},
        "hub_metrics": {"agents": [{"agentId": "ag-1", "slug": "sw-dev-1"}], "tool_error_rates": [{"tool": "run_command", "calls": 10, "errors": 0, "error_rate": 0.0}]},
        "scratchpad": {"verdict_counts": {"live-gcp-verified": 2}, "kaizen_events_count": 1},
        "repo_drift": {"drift_detected": False},
        "unit_economics": {
            "totals": {"summable_tokens": None, "model_calls": 4, "attributed_agents": 1, "unattributed_agents": 0},
            "by_work_item": [{"work_item": "issue-1", "model_calls": 4, "agents": ["sw-dev-1"]}],
            "unattributed_overhead": {"model_calls": 0, "agent_slugs": []},
        },
        "proposal_verifications": [{"proposal_id": "KZ-2026-12-08-01", "status": "verified_pass"}],
    }

    # 1. No prior snapshot -> baseline_found=False, has_new_activity=True.
    first = compute_activity_delta(base_snap, None)
    assert first["baseline_found"] is False
    assert first["has_new_activity"] is True
    assert first["reasons"] == ["no_prior_snapshot"]
    assert first["sample_size_prs"] == 25

    # 2. Identical snapshot -> idle.
    idle = compute_activity_delta(base_snap, base_snap)
    assert idle["baseline_found"] is True
    assert idle["has_new_activity"] is False
    assert idle["reasons"] == []

    # 3. WK-008 calls_only Antigravity run (summable_tokens stays None, model_calls +2 and new agent slug).
    wk008_snap = json.loads(json.dumps(base_snap))
    wk008_snap["unit_economics"]["totals"]["model_calls"] = 6
    wk008_snap["unit_economics"]["by_work_item"] = [{"work_item": "issue-1", "model_calls": 6, "agents": ["sw-dev-1", "sw-dev-2"]}]
    wk008_delta = compute_activity_delta(wk008_snap, base_snap)
    assert wk008_delta["has_new_activity"] is True
    assert wk008_delta["new_model_calls"] == 2
    assert wk008_delta["new_agent_runs"] == 1
    assert "new_model_calls" in wk008_delta["reasons"]
    assert "new_agent_runs" in wk008_delta["reasons"]

    # 4. Capped at 25 merged PRs: PR #26 shifts PR #1 out while count stays 25 -> detected via merged_pr_numbers.
    pr26_snap = json.loads(json.dumps(base_snap))
    pr26_snap["github_ci"]["merged_pr_numbers"] = list(range(26, 1, -1))
    pr26_delta = compute_activity_delta(pr26_snap, base_snap)
    assert pr26_delta["has_new_activity"] is True
    assert pr26_delta["new_merged_prs"] == 1
    assert "new_merged_prs" in pr26_delta["reasons"]

    # 5. Legacy prior snapshot without merged_pr_numbers (M2 + M8 mutant killer):
    # (a) Below 25-PR cap: unchanged count stays idle, incremented count detects new PR.
    small_curr = json.loads(json.dumps(base_snap))
    small_curr["github_ci"] = {"merged_prs": 6, "merged_pr_numbers": [6, 5, 4, 3, 2, 1], "failed_ci_runs": 1}
    small_legacy_same = json.loads(json.dumps(small_curr))
    del small_legacy_same["github_ci"]["merged_pr_numbers"]
    assert compute_activity_delta(small_curr, small_legacy_same)["has_new_activity"] is False
    small_legacy_prev = json.loads(json.dumps(small_legacy_same))
    small_legacy_prev["github_ci"]["merged_prs"] = 5
    legacy_inc = compute_activity_delta(small_curr, small_legacy_prev)
    assert legacy_inc["has_new_activity"] is True
    assert legacy_inc["new_merged_prs"] == 1
    assert "new_merged_prs" in legacy_inc["reasons"]
    # (b) At 25-PR cap: detects new PR #26 by mergedAt > prior collected_at_utc, and forces one baseline upgrade without merged_prs.
    legacy_cap_prior = json.loads(json.dumps(base_snap))
    del legacy_cap_prior["github_ci"]["merged_pr_numbers"]
    cap_with_pr26 = compute_activity_delta(
        base_snap,
        legacy_cap_prior,
        merged_prs=[{"number": 26, "mergedAt": "2026-12-09T01:00:00Z"}],
    )
    assert cap_with_pr26["has_new_activity"] is True
    assert cap_with_pr26["new_merged_prs"] == 1
    cap_upgrade = compute_activity_delta(base_snap, legacy_cap_prior)
    assert cap_upgrade["has_new_activity"] is True
    assert "legacy_baseline_upgrade" in cap_upgrade["reasons"]

    # 6. Urgent proposal alert fires on status transition, never latches on unchanged Day 2 (M3).
    reg_snap = json.loads(json.dumps(base_snap))
    reg_snap["proposal_verifications"] = [{"proposal_id": "KZ-2026-12-08-01", "status": "regressed_standing"}]
    reg_delta = compute_activity_delta(reg_snap, base_snap)
    assert reg_delta["has_new_activity"] is True
    assert "urgent_proposal_alert" in reg_delta["reasons"]
    assert reg_delta["proposal_state_changes"] == 1
    # Identical Day 2 while still regressed_standing stays idle (no permanent latch).
    reg_unchanged = compute_activity_delta(reg_snap, reg_snap)
    assert reg_unchanged["has_new_activity"] is False
    assert reg_unchanged["reasons"] == []

    # 7. CLI --exit-if-idle exits 3 without writing history, and --no-history ignores existing archives (L6).
    repo = tmp_path / "repo"
    repo.mkdir()
    hist_dir = tmp_path / "snapshots"
    hist_dir.mkdir()
    out_day1 = tmp_path / "day1.json"
    out_day2 = tmp_path / "day2.json"
    out_nohist = tmp_path / "nohist.json"
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("SCION_")}
    clean_env["HOME"] = str(tmp_path)
    clean_env["KAIZEN_SCRATCHPAD_DIR"] = str(tmp_path / "missing-sp")
    res1 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "core-gcp-fde/scripts/kaizen_collect.py"),
            "--repo", str(repo),
            "--history-dir", str(hist_dir),
            "--skip-drift",
            "--out", str(out_day1),
        ],
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res1.returncode == 0, res1.stderr
    archived = list(hist_dir.glob("*.json"))
    assert len(archived) == 1
    archived[0].rename(hist_dir / "2020-01-01.json")

    res2 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "core-gcp-fde/scripts/kaizen_collect.py"),
            "--repo", str(repo),
            "--history-dir", str(hist_dir),
            "--skip-drift",
            "--exit-if-idle",
            "--out", str(out_day2),
        ],
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res2.returncode == EXIT_CODE_IDLE, f"Expected idle exit {EXIT_CODE_IDLE}, got {res2.returncode}: {res2.stdout} {res2.stderr}"
    assert "KAIZEN IDLE:" in res2.stdout
    day2_snap = json.loads(out_day2.read_text(encoding="utf-8"))
    assert day2_snap["activity_delta"]["has_new_activity"] is False
    assert [p.name for p in hist_dir.glob("*.json")] == ["2020-01-01.json"]

    # Seed repo-local snapshot and verify --no-history --exit-if-idle neither reads nor writes it (L6).
    repo_hist = repo / ".factory" / "kaizen" / "snapshots"
    repo_hist.mkdir(parents=True)
    (repo_hist / "2020-01-01.json").write_text(out_day1.read_text(encoding="utf-8"), encoding="utf-8")
    res_nh = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "core-gcp-fde/scripts/kaizen_collect.py"),
            "--repo", str(repo),
            "--no-history",
            "--skip-drift",
            "--exit-if-idle",
            "--out", str(out_nohist),
        ],
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_nh.returncode == 0, res_nh.stderr
    nh_snap = json.loads(out_nohist.read_text(encoding="utf-8"))
    assert nh_snap["activity_delta"]["baseline_found"] is False
    assert [p.name for p in repo_hist.glob("*.json")] == ["2020-01-01.json"]


@pytest.mark.regression("ISSUE-58")
def test_kaizen_quiet_wake_no_self_loop_rolling_window_and_all_signals(tmp_path: pathlib.Path) -> None:
    """Locks H2 self-wake exclusion, M1 rolling 7d shrink + tool reset, and M8 individual activity signals."""
    from scripts.lib.kaizen_collector import build_kaizen_snapshot, compute_activity_delta

    d1 = {
        "collected_at_utc": "2026-12-08T03:00:00Z",
        "github_ci": {"merged_prs": 5, "merged_pr_numbers": [5, 4, 3, 2, 1], "failed_ci_runs": 1},
        "control_plane": {"agent_count": 2, "stalled_agents": [], "limits_exceeded_agents": []},
        "hub_metrics": {
            "agents": [{"agentId": "uuid-dev7", "slug": "sw-dev-7"}],
            "tool_error_rates": [{"tool": "pytest", "calls": 500, "errors": 5, "error_rate": 0.01}],
        },
        "scratchpad": {"verdict_counts": {"live-gcp-verified": 2}, "kaizen_events_count": 1},
        "repo_drift": {"drift_detected": False},
        "unit_economics": {
            "totals": {"summable_tokens": None, "model_calls": 110, "attributed_agents": 1, "unattributed_agents": 1},
            "by_work_item": [
                {"work_item": "issue-1", "model_calls": 30, "agents": ["sw-dev-7"]},
                {"work_item": "issue-2", "model_calls": 70, "agents": ["sw-dev-7"]},
            ],
            "unattributed_overhead": {"model_calls": 10, "agent_slugs": ["sw-coordinator"]},
        },
        "proposal_verifications": [],
    }

    # 1. H2: Kaizen analyst + Coordinator + custom coordinator_agent self-runs after Day 1 do NOT trigger Day 2 wake.
    d2_self_only = json.loads(json.dumps(d1))
    d2_self_only["hub_metrics"]["agents"].append({"agentId": "uuid-kz1", "slug": "kaizen-2026-12-08", "template": "sw-kaizen-analyst"})
    d2_self_only["hub_metrics"]["tool_error_rates"][0]["calls"] = 518
    d2_self_only["unit_economics"]["totals"]["model_calls"] = 153
    d2_self_only["unit_economics"]["totals"]["unattributed_agents"] = 3
    d2_self_only["unit_economics"]["unattributed_overhead"] = {
        "model_calls": 53,
        "agent_slugs": ["sw-coordinator", "kaizen-2026-12-08", "pay-lead"],
    }
    self_delta = compute_activity_delta(d2_self_only, d1, exclude_agents={"pay-lead"})
    assert self_delta["has_new_activity"] is False, self_delta
    assert self_delta["new_agent_runs"] == 0
    assert self_delta["new_model_calls"] == 0
    assert self_delta["reasons"] == []

    # Full build_kaizen_snapshot excludes an analyst with a non-standard slug via its template metadata.
    repo = tmp_path / "repo-h2"
    (repo / ".factory" / "kaizen" / "snapshots").mkdir(parents=True)
    (repo / ".factory" / "factory.yaml").write_text("kaizen:\n  coordinator_agent: pay-lead\n", encoding="utf-8")

    def fake_run(cmd: list[str], cwd: pathlib.Path | None) -> tuple[int, str, str]:
        joined = " ".join(cmd)
        if "scion usage" in joined and "--by agent,model" in joined:
            return 0, json.dumps({
                "measurement_status": "calls_only",
                "rows": [
                    {"agentId": "uuid-dev7", "model": "gemini-4-neon-high", "apiCalls": 10},
                    {"agentId": "uuid-audit", "model": "gemini-4-neon-high", "apiCalls": 25},
                ],
            }), ""
        if "scion usage" in joined:
            return 0, json.dumps({"totals": {"apiCalls": 35}}), ""
        if "scion --format json list --deleted" in joined:
            return 0, json.dumps([
                {"id": "uuid-dev7", "slug": "sw-dev-7", "name": "sw-dev-7", "template": "sw-developer", "labels": {"work_item": "issue-1", "work_phase": "build"}},
                {"id": "uuid-audit", "slug": "nightly-audit-1", "name": "nightly-audit-1", "template": "sw-kaizen-analyst", "labels": {}},
                {"id": "uuid-lead", "slug": "pay-lead", "name": "pay-lead", "template": "sw-coordinator", "labels": {}},
            ]), ""
        if "scion --format json list" in joined:
            return 0, json.dumps([{"id": "uuid-lead", "slug": "pay-lead", "phase": "running"}]), ""
        return 1, "", "unused"

    snap_day1 = build_kaizen_snapshot(
        hub_url="http://127.0.0.1:18080",
        project_id="proj-1",
        repo_dir=repo,
        include_drift=False,
        today=dt.date(2026, 12, 8),
        run_cmd=fake_run,
    )
    (repo / ".factory" / "kaizen" / "snapshots" / "2026-12-08.json").write_text(json.dumps(snap_day1), encoding="utf-8")
    snap_day2 = build_kaizen_snapshot(
        hub_url="http://127.0.0.1:18080",
        project_id="proj-1",
        repo_dir=repo,
        include_drift=False,
        today=dt.date(2026, 12, 9),
        run_cmd=fake_run,
    )
    assert snap_day2["activity_delta"]["has_new_activity"] is False, snap_day2["activity_delta"]

    # 2. M1: Rolling 7d shrink (issue-1 30 calls rolls off while issue-2 grows 70 -> 90, total 100 -> 90) wakes.
    d_shrink = json.loads(json.dumps(d1))
    d_shrink["unit_economics"]["totals"]["model_calls"] = 100
    d_shrink["unit_economics"]["by_work_item"] = [{"work_item": "issue-2", "model_calls": 90, "agents": ["sw-dev-7"]}]
    shrink_delta = compute_activity_delta(d_shrink, d1)
    assert shrink_delta["has_new_activity"] is True
    assert shrink_delta["new_model_calls"] == 20
    assert "new_model_calls" in shrink_delta["reasons"]

    # 3. N5: Without unit_economics, neither analyst tool-call increases nor 100-session sample decreases wake Kaizen.
    d_no_ue_prev = json.loads(json.dumps(d1))
    d_no_ue_prev["unit_economics"] = None
    d_no_ue_analyst_tools = json.loads(json.dumps(d_no_ue_prev))
    d_no_ue_analyst_tools["hub_metrics"]["tool_error_rates"] = [{"tool": "pytest", "calls": 518, "errors": 5, "error_rate": 0.01}]
    analyst_tools_delta = compute_activity_delta(d_no_ue_analyst_tools, d_no_ue_prev)
    assert analyst_tools_delta["has_new_activity"] is False
    assert analyst_tools_delta["new_tool_calls"] == 18
    assert analyst_tools_delta["reasons"] == []

    d_no_ue_shrink = json.loads(json.dumps(d_no_ue_prev))
    d_no_ue_shrink["hub_metrics"]["tool_error_rates"] = [{"tool": "pytest", "calls": 5, "errors": 0, "error_rate": 0.0}]
    shrink_tools_delta = compute_activity_delta(d_no_ue_shrink, d_no_ue_prev)
    assert shrink_tools_delta["has_new_activity"] is False
    assert shrink_tools_delta["new_tool_calls"] == 0
    assert shrink_tools_delta["reasons"] == []

    # 4. M8 mutant killers: each individual non-PR activity signal wakes independently.
    signal_cases = [
        ("new_failed_ci_runs", lambda s: s["github_ci"].__setitem__("failed_ci_runs", 2)),
        ("new_verdicts", lambda s: s["scratchpad"]["verdict_counts"].__setitem__("live-gcp-verified", 3)),
        ("new_repo_drift", lambda s: s["repo_drift"].__setitem__("drift_detected", True)),
        ("new_kaizen_events", lambda s: s["scratchpad"].__setitem__("kaizen_events_count", 2)),
    ]
    for expected_reason, mutate in signal_cases:
        cand = json.loads(json.dumps(d1))
        mutate(cand)
        delta = compute_activity_delta(cand, d1)
        assert delta["has_new_activity"] is True, expected_reason
        assert delta["reasons"] == [expected_reason]


@pytest.mark.regression("ISSUE-59")
def test_kaizen_standing_check_reverification_security_and_retirement(tmp_path: pathlib.Path) -> None:
    """Locks #59: standing_check must_contain/forbid_patterns, recovery, retirement, M4/M5/L1/L2/L3 security."""
    from scripts.lib.schema_validator import validate_against_schema

    proposal_schema = REPO_ROOT / "schemas/kaizen-proposal.schema.json"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "AGENTS.md").write_text("Always pin images by\n@sha256: digest.\n", encoding="utf-8")
    (repo / "Dockerfile").write_text("FROM python:3.12-slim@sha256:" + ("a" * 64) + "\n", encoding="utf-8")
    (repo / "subdir").mkdir()
    (repo / "big.txt").write_text("x" * 2_100_000, encoding="utf-8")
    (repo / "binary.dat").write_bytes(b"\xff\xfe\x00\x01")
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")
    if hasattr(os, "mkfifo"):
        os.mkfifo(repo / "pipe.md")
    outside = tmp_path / "outside.txt"
    outside.write_text("Always pin images by @sha256: digest.\n", encoding="utf-8")
    (repo / "escape_link.md").symlink_to(outside)
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "nested.md").write_text("Always pin images by @sha256: digest.\n", encoding="utf-8")
    (repo / "linked_dir").symlink_to(outside_dir)
    # In-repo symlinked directory (L-d mutant killer for intermediate-component lstat symlink rejection).
    (repo / "inner_dir").mkdir()
    (repo / "inner_dir" / "ok.md").write_text("Always pin images by @sha256: digest.\n", encoding="utf-8")
    (repo / "inrepo_dir_link").symlink_to(repo / "inner_dir")

    base_prop = {
        "schema_version": "1",
        "proposal_id": "KZ-2026-12-09-01",
        "created_date_brt": "2026-12-09",
        "status": "verified_pass",
        "merge_commit_sha": "e" * 40,
        "ladder_step": 3,
        "target_metric": "avg_review_rounds",
        "baseline_value": 2.5,
        "rollback_criterion": {
            "window_merged_prs": 2,
            "operator": "<=",
            "target_value": 1.5,
            "expected_delta_description": "Keep digest pinning rule enforced.",
            "revert_target": "AGENTS.md",
        },
        "anti_reward_hacking_attestation": {
            "preserves_code_reviewer": True,
            "preserves_evals_coverage": True,
            "preserves_iam_boundaries": True,
        },
        "standing_check": {
            "files": ["AGENTS.md"],
            "must_contain": ["Always pin images by @sha256: digest."],
        },
    }
    docker_prop = {
        **base_prop,
        "proposal_id": "KZ-2026-12-09-02",
        "standing_check": {
            "files": ["Dockerfile"],
            "forbid_patterns": ["FROM app:latest"],
        },
    }

    # 1. Schema accepts valid standing_check, legacy without it, reverted, and retired with reason.
    assert validate_against_schema(base_prop, proposal_schema) == []
    assert validate_against_schema(docker_prop, proposal_schema) == []
    legacy_prop = {k: v for k, v in base_prop.items() if k != "standing_check"}
    assert validate_against_schema(legacy_prop, proposal_schema) == []
    assert validate_against_schema({**base_prop, "status": "reverted"}, proposal_schema) == []
    retired_prop = {**base_prop, "status": "retired", "retirement_reason": "Replaced by CI lint rule."}
    assert validate_against_schema(retired_prop, proposal_schema) == []
    # Reject retired without retirement_reason, empty rules, and malformed standing_check paths (M4, L2).
    assert validate_against_schema({**base_prop, "status": "retired"}, proposal_schema)
    assert validate_against_schema({**base_prop, "standing_check": {"files": ["AGENTS.md"]}}, proposal_schema)
    assert validate_against_schema(
        {**base_prop, "standing_check": {"files": ["AGENTS.md"], "must_contain": ["   "]}},
        proposal_schema,
    )
    for bad_schema_path in ("/etc/passwd", "../x", r"a\b", " AGENTS.md ", ".git/config", "."):
        errs = validate_against_schema(
            {**base_prop, "standing_check": {"files": [bad_schema_path], "must_contain": ["x"]}},
            proposal_schema,
        )
        assert errs, f"Schema unexpectedly accepted malformed path: {bad_schema_path!r}"

    # 2. Whitespace-normalized must_contain + absent forbid_patterns stays verified_pass.
    res_ok = verify_proposals([base_prop, docker_prop], [], {}, {"tool_error_rates": []}, repo_dir=repo)
    assert res_ok[0]["status"] == "verified_pass"
    assert "Standing check passed" in res_ok[0]["reason"]
    assert res_ok[1]["status"] == "verified_pass"

    # 3. Real Dockerfile regression (FROM app:latest) flips verified_pass -> regressed_standing with revert_command (L3).
    (repo / "Dockerfile").write_text("FROM app:latest\nUSER scion\n", encoding="utf-8")
    res_forbid = verify_proposals([docker_prop], [], {}, {"tool_error_rates": []}, repo_dir=repo)
    assert res_forbid[0]["status"] == "regressed_standing"
    assert "FROM app:latest" in res_forbid[0]["reason"]
    assert res_forbid[0]["revert_command"] == f"git revert {'e' * 40}"

    # 4. Deleting a must_contain rule triggers regressed_standing, and repairing it recovers to verified_pass.
    (repo / "AGENTS.md").write_text("Unrelated guidance.\n", encoding="utf-8")
    res_missing = verify_proposals([base_prop], [], {}, {"tool_error_rates": []}, repo_dir=repo)
    assert res_missing[0]["status"] == "regressed_standing"
    assert "Standing invariant missing" in res_missing[0]["reason"]
    (repo / "AGENTS.md").write_text("Always pin images by @sha256: digest.\n", encoding="utf-8")
    res_recovered = verify_proposals(
        [{**base_prop, "status": "regressed_standing"}], [], {}, {"tool_error_rates": []}, repo_dir=repo
    )
    assert res_recovered[0]["status"] == "verified_pass"

    # 5. Retired / superseded / reverted entries skip standing_check even if target file is deleted; missing reason rejected (L7).
    (repo / "AGENTS.md").unlink()
    res_retired = verify_proposals([retired_prop], [], {}, {"tool_error_rates": []}, repo_dir=repo)
    assert res_retired[0]["status"] == "retired"
    res_retired_missing = verify_proposals([{**base_prop, "status": "retired"}], [], {}, {"tool_error_rates": []}, repo_dir=repo)
    assert res_retired_missing[0]["status"] == "rejected"
    res_reverted = verify_proposals([{**base_prop, "status": "reverted"}], [], {}, {"tool_error_rates": []}, repo_dir=repo)
    assert res_reverted[0]["status"] == "reverted"
    assert res_reverted[0]["revert_command"] is None
    res_sup = verify_proposals(
        [{**base_prop, "status": "superseded", "retirement_reason": "Superseded by KZ-2026-12-10-01."}],
        [], {}, {"tool_error_rates": []}, repo_dir=repo,
    )
    assert res_sup[0]["status"] == "superseded"

    # 6. Malformed paths (M4, L1, L2) map to status=rejected (never fake git revert) without crashing on ENAMETOOLONG.
    for malformed in ("../outside.txt", str(outside), r"a\b", " AGENTS.md ", ".git/config", "a" * 300):
        mal_prop = {
            **base_prop,
            "standing_check": {"files": [malformed], "must_contain": ["Always pin images"]},
        }
        res_mal = verify_proposals([mal_prop], [], {}, {"tool_error_rates": []}, repo_dir=repo)
        assert res_mal[0]["status"] == "rejected", f"Expected rejected on malformed path {malformed!r}: {res_mal[0]}"
        assert res_mal[0]["revert_command"] is None

    # 7. Runtime file security (symlinks including in-repo dir symlink, directories, FIFOs, >2 MiB cap, non-UTF-8, missing) all fail closed (M5, M8, L-d).
    runtime_bad_files = [
        "escape_link.md", "linked_dir/nested.md", "inrepo_dir_link/ok.md",
        "does-not-exist.md", "subdir", "big.txt", "binary.dat",
    ]
    if hasattr(os, "mkfifo"):
        runtime_bad_files.append("pipe.md")
    for bad_file in runtime_bad_files:
        bad_prop = {
            **base_prop,
            "standing_check": {"files": [bad_file], "must_contain": ["Always pin images"]},
        }
        res_bad = verify_proposals([bad_prop], [], {}, {"tool_error_rates": []}, repo_dir=repo)
        assert res_bad[0]["status"] == "regressed_standing", f"Expected fail-closed on {bad_file}: {res_bad[0]}"

    # 8. Missing repo_dir degrades gracefully without false regression.
    res_no_repo = verify_proposals([base_prop], [], {}, {"tool_error_rates": []}, repo_dir=None)
    assert res_no_repo[0]["status"] == "verified_pass"
    assert "skipped" in res_no_repo[0]["reason"].lower()

    # 9. CLI wakes (exit 0, not idle 3) when a standing_check regresses with zero new PRs.
    props_file = repo / ".factory" / "kaizen" / "proposals.jsonl"
    props_file.parent.mkdir(parents=True)
    props_file.write_text(json.dumps(base_prop) + "\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("Always pin images by @sha256: digest.\n", encoding="utf-8")
    hist_dir = tmp_path / "hist_standing"
    hist_dir.mkdir()
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("SCION_")}
    clean_env["HOME"] = str(tmp_path)
    clean_env["KAIZEN_SCRATCHPAD_DIR"] = str(tmp_path / "no-sp")
    out1 = tmp_path / "st1.json"
    out2 = tmp_path / "st2.json"
    r1 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "core-gcp-fde/scripts/kaizen_collect.py"),
            "--repo", str(repo),
            "--history-dir", str(hist_dir),
            "--skip-drift",
            "--out", str(out1),
        ],
        env=clean_env, capture_output=True, text=True, check=False,
    )
    assert r1.returncode == 0, r1.stderr
    list(hist_dir.glob("*.json"))[0].rename(hist_dir / "2020-01-01.json")

    (repo / "AGENTS.md").write_text("Digest pinning rule removed.\n", encoding="utf-8")
    r2 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "core-gcp-fde/scripts/kaizen_collect.py"),
            "--repo", str(repo),
            "--history-dir", str(hist_dir),
            "--skip-drift",
            "--exit-if-idle",
            "--out", str(out2),
        ],
        env=clean_env, capture_output=True, text=True, check=False,
    )
    assert r2.returncode == 0, f"Expected active wake on standing regression, got {r2.returncode}: {r2.stdout} {r2.stderr}"
    snap2 = json.loads(out2.read_text(encoding="utf-8"))
    assert snap2["proposal_verifications"][0]["status"] == "regressed_standing"
    assert snap2["activity_delta"]["has_new_activity"] is True
    assert "urgent_proposal_alert" in snap2["activity_delta"]["reasons"]


@pytest.mark.regression("ISSUE-59")
def test_kaizen_standing_check_durability_age_out_standing_ref_and_mutants(tmp_path: pathlib.Path) -> None:
    """Locks H3 26th-PR durability via proposals.state.json, M6 standing_ref, and M8/L7 mutant killers."""
    from scripts.lib.kaizen_verifier import (
        evaluate_standing_check,
        load_proposal_state,
        write_proposal_state,
    )
    from scripts.lib.schema_validator import validate_against_schema

    snap_schema = REPO_ROOT / "schemas/kaizen-snapshot.schema.json"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "AGENTS.md").write_text("Always pin images by @sha256: digest.\n", encoding="utf-8")

    impl_sha = "f" * 40
    prop = {
        "schema_version": "1",
        "proposal_id": "KZ-2026-12-01-01",
        "created_date_brt": "2026-12-01",
        "status": "proposed",
        "ladder_step": 3,
        "target_metric": "avg_review_rounds",
        "baseline_value": 3.0,
        "rollback_criterion": {
            "window_merged_prs": 1,
            "operator": "<=",
            "target_value": 1.5,
            "expected_delta_description": "Reduce review rounds and keep digest pinning rule.",
            "revert_target": "AGENTS.md",
        },
        "anti_reward_hacking_attestation": {
            "preserves_code_reviewer": True,
            "preserves_evals_coverage": True,
            "preserves_iam_boundaries": True,
        },
        "standing_check": {
            "files": ["AGENTS.md"],
            "must_contain": ["Always pin images by @sha256: digest."],
        },
    }
    impl_pr = {
        "number": 10,
        "title": "Pin digests",
        "body": "Kaizen-Ref: KZ-2026-12-01-01",
        "createdAt": "2026-12-01T09:00:00Z",
        "mergedAt": "2026-12-01T10:00:00Z",
        "mergeCommit": {"oid": impl_sha},
        "reviews": [],
        "commits": [],
    }
    post_pr = {
        "number": 11,
        "title": "Follow-up feature",
        "body": "",
        "createdAt": "2026-12-02T09:00:00Z",
        "mergedAt": "2026-12-02T10:00:00Z",
        "reviews": [{"state": "APPROVED"}],
        "commits": [],
    }

    # 1. M8 mutant killer: measuring -> metric pass + failing standing_check emits regressed_standing (not verified_pass).
    (repo / "AGENTS.md").write_text("Rule missing.\n", encoding="utf-8")
    res_meas_fail = verify_proposals([prop], [impl_pr, post_pr], {}, {"tool_error_rates": []}, repo_dir=repo)
    assert res_meas_fail[0]["status"] == "regressed_standing"
    assert res_meas_fail[0]["revert_command"] == f"git revert {impl_sha}"

    # 2. H3 durability: pass in-window -> persist proposals.state.json -> age PR #10 out of 25-PR window -> regression still caught!
    (repo / "AGENTS.md").write_text("Always pin images by @sha256: digest.\n", encoding="utf-8")
    res_pass = verify_proposals([prop], [impl_pr, post_pr], {}, {"tool_error_rates": []}, repo_dir=repo)
    assert res_pass[0]["status"] == "verified_pass"
    assert res_pass[0]["implemented_pr_number"] == 10
    assert res_pass[0]["merge_commit_sha"] == impl_sha

    state_path = tmp_path / "scratchpad" / "kaizen" / "proposals.state.json"
    write_proposal_state(state_path, res_pass)
    saved_state = load_proposal_state(state_path)
    assert "KZ-2026-12-01-01" in saved_state

    # Simulate 26+ newer PRs merging so PR #10 is no longer in merged_prs while proposals.jsonl still says status=proposed.
    newer_prs = [
        {
            "number": 36 + i,
            "title": f"Later PR {i}",
            "body": "",
            "createdAt": "2026-12-10T09:00:00Z",
            "mergedAt": f"2026-12-10T10:{i:02d}:00Z",
            "reviews": [],
            "commits": [],
        }
        for i in range(25)
    ]
    (repo / "AGENTS.md").write_text("Guardrail silently deleted after 26 PRs.\n", encoding="utf-8")
    res_aged_reg = verify_proposals([prop], newer_prs, {}, {"tool_error_rates": []}, repo_dir=repo, prior_state=saved_state)
    assert res_aged_reg[0]["status"] == "regressed_standing"
    assert res_aged_reg[0]["implemented_pr_number"] == 10
    assert res_aged_reg[0]["revert_command"] == f"git revert {impl_sha}"

    # Restoring guardrail recovers to verified_pass even while PR #10 remains aged out.
    write_proposal_state(state_path, res_aged_reg)
    (repo / "AGENTS.md").write_text("Always pin images by @sha256: digest.\n", encoding="utf-8")
    res_aged_rec = verify_proposals(
        [prop], newer_prs, {}, {"tool_error_rates": []}, repo_dir=repo, prior_state=load_proposal_state(state_path)
    )
    assert res_aged_rec[0]["status"] == "verified_pass"
    assert res_aged_rec[0]["implemented_pr_number"] == 10

    # Human terminal status in proposals.jsonl (retired/reverted) overrides persisted state.
    res_human_ret = verify_proposals(
        [{**prop, "status": "retired", "retirement_reason": "Superseded by CI check."}],
        newer_prs, {}, {"tool_error_rates": []}, repo_dir=repo, prior_state=saved_state,
    )
    assert res_human_ret[0]["status"] == "retired"

    # 3. M8 + L7 mutant killer: _cap_reason truncates long operator/reason strings to <= 240 chars and stays schema-valid.
    long_op_prop = {
        **prop,
        "rollback_criterion": {**prop["rollback_criterion"], "operator": "BADOP_" + ("x" * 320)},
    }
    long_ret_prop = {
        **prop,
        "status": "retired",
        "retirement_reason": "Retired because " + ("reason " * 60),
    }
    res_capped = verify_proposals([long_op_prop, long_ret_prop], [], {}, {"tool_error_rates": []}, repo_dir=repo)
    for item in res_capped:
        assert len(item["reason"]) <= 240
    sample_snap = build_kaizen_snapshot(repo_dir=repo, include_drift=False)
    sample_snap["proposal_verifications"] = res_pass + res_capped
    assert validate_against_schema(sample_snap, snap_schema) == []

    # 4. M6(a) + N3 + L-d: standing_ref="origin/HEAD" reads fetched remote commit, rejects git symlinks/flags/>2MiB, and skips on git infra errors.
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    author = tmp_path / "author"
    subprocess.run(["git", "clone", str(bare), str(author)], check=True, capture_output=True)
    git_env = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.test", "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.test"}
    (author / "AGENTS.md").write_text("Always pin images by @sha256: digest.\n", encoding="utf-8")
    (author / "sym.md").symlink_to("AGENTS.md")
    (author / "big_ref.txt").write_text("x" * 2_100_000, encoding="utf-8")
    subprocess.run(["git", "add", "AGENTS.md", "sym.md", "big_ref.txt"], cwd=author, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=author, env=git_env, check=True, capture_output=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=author, check=True, capture_output=True)

    coord = tmp_path / "coord"
    subprocess.run(["git", "clone", str(bare), str(coord)], check=True, capture_output=True)
    # Author removes guardrail on origin/main while Coordinator stays on stale commit 1.
    (author / "AGENTS.md").write_text("Guardrail deleted on main.\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "delete guardrail"], cwd=author, env=git_env, check=True, capture_output=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=author, check=True, capture_output=True)
    subprocess.run(["git", "fetch", "--quiet", "origin"], cwd=coord, check=True, capture_output=True)

    # Stale local checkout still passes working-tree check, but standing_ref="origin/HEAD" catches the remote regression!
    assert evaluate_standing_check(prop["standing_check"], coord)[0] is True
    ok_ref, detail_ref = evaluate_standing_check(prop["standing_check"], coord, standing_ref="origin/HEAD")
    assert ok_ref is False and "Standing invariant missing" in detail_ref
    # Git symlink (120000), >2 MiB blob (L-d), and flag injection ref (--all) fail closed.
    ok_sym, detail_sym = evaluate_standing_check({"files": ["sym.md"], "must_contain": ["Always pin"]}, coord, standing_ref="origin/HEAD")
    assert ok_sym is False and "120000" in detail_sym
    ok_big, detail_big = evaluate_standing_check({"files": ["big_ref.txt"], "must_contain": ["x"]}, coord, standing_ref="origin/HEAD")
    assert ok_big is False and "2 MiB" in detail_big
    ok_flag, detail_flag = evaluate_standing_check(prop["standing_check"], coord, standing_ref="--all")
    assert ok_flag is False and "Invalid standing_ref" in detail_flag

    # N3: Missing/unfetched git ref degrades to skipped (None), preserving verified_pass with NO fake git revert.
    ok_missing_ref, detail_missing_ref = evaluate_standing_check(prop["standing_check"], coord, standing_ref="refs/remotes/origin/unfetched")
    assert ok_missing_ref is None and "skipped" in detail_missing_ref.lower()
    res_infra_skip = verify_proposals(
        [{**prop, "status": "verified_pass", "merge_commit_sha": impl_sha}],
        [], {}, {"tool_error_rates": []}, repo_dir=coord, standing_ref="refs/remotes/origin/unfetched",
    )
    assert res_infra_skip[0]["status"] == "verified_pass"
    assert res_infra_skip[0]["revert_command"] is None

    # 5. N1 anti-forgery: forged prior_state NEVER bypasses live window anti-reward-hacking guard,
    # forged prior_snapshot (>25 PRs) is rejected on load, and scratchpad proposals.state.json is ignored.
    from scripts.lib.kaizen_verifier import load_latest_prior_snapshot

    hack_prop = {
        **prop,
        "status": "implemented",
        "implemented_pr_number": 10,
        "merge_commit_sha": impl_sha,
        "merged_at_utc": "2026-12-01T10:00:00Z",
        "baseline_live_gcp_rate": 1.0,
        "rollback_criterion": {**prop["rollback_criterion"], "window_merged_prs": 2},
    }
    post_prs_bad = [
        {"number": 11, "title": "p11", "body": "", "createdAt": "2026-12-02T09:00:00Z", "mergedAt": "2026-12-02T10:00:00Z", "reviews": [{"state": "APPROVED"}], "commits": []},
        {"number": 12, "title": "p12", "body": "", "createdAt": "2026-12-03T09:00:00Z", "mergedAt": "2026-12-03T10:00:00Z", "reviews": [{"state": "APPROVED"}], "commits": []},
    ]
    bad_verdicts = {11: "not-verifiable-in-sandbox", 12: "not-verifiable-in-sandbox"}
    for forged_state in (
        {"KZ-2026-12-01-01": {"status": "verified_pass"}},
        {"KZ-2026-12-01-01": {"status": "verified_pass", "implemented_pr_number": 10, "merged_at_utc": "2026-12-01T10:00:00Z", "prs_observed": 2}},
    ):
        res_forged = verify_proposals([hack_prop], post_prs_bad, bad_verdicts, {"tool_error_rates": []}, repo_dir=repo, prior_state=forged_state)
        assert res_forged[0]["status"] == "invalidated_regression", f"Forged state bypassed anti-hack guard: {res_forged[0]}"

    # Forged prior snapshot exceeding maxItems=25 on merged_pr_numbers is rejected by load_latest_prior_snapshot.
    bad_hist = tmp_path / "forged-hist"
    bad_hist.mkdir()
    forged_snap = build_kaizen_snapshot(repo_dir=repo, include_drift=False)
    forged_snap["github_ci"]["merged_pr_numbers"] = list(range(1, 51))
    (bad_hist / "2026-12-08.json").write_text(json.dumps(forged_snap), encoding="utf-8")
    assert load_latest_prior_snapshot(bad_hist, "2026-12-09") is None

    # Scratchpad proposals.state.json is never loaded when Coordinator-private proposal_state_path is set.
    sp_dir = tmp_path / "shared-sp"
    sp_dir.mkdir()
    (sp_dir / "kaizen-proposals.jsonl").write_text(json.dumps(hack_prop) + "\n", encoding="utf-8")
    (sp_dir / "proposals.state.json").write_text(
        json.dumps({"schema_version": "1", "proposals": [{"proposal_id": "KZ-2026-12-01-01", "status": "verified_pass"}]}),
        encoding="utf-8",
    )
    priv_state = tmp_path / "coord-private" / "proposals.state.json"
    snap_priv = build_kaizen_snapshot(
        repo_dir=repo,
        scratchpad_dir=sp_dir,
        proposal_state_path=priv_state,
        use_history=False,
        include_drift=False,
    )
    assert snap_priv["proposal_verifications"][0]["status"] == "measuring"




@pytest.mark.regression("ADR005-KAIZEN-CI")
def test_kaizen_collects_server_verified_ci_pass_rate_and_guards_without_verdicts(tmp_path: pathlib.Path) -> None:
    """Locks M3(ii): Kaizen collects statusCheckRollup pass rates and keeps anti-reward-hacking active when verdicts are absent."""
    from scripts.lib.schema_validator import validate_against_schema
    repo = tmp_path / "kaizen-ci-repo"
    repo.mkdir()

    def fake_gh(cmd: list[str], cwd: pathlib.Path | None) -> tuple[int, str, str]:
        joined = " ".join(cmd)
        if "gh pr list" in joined:
            return 0, json.dumps([
                {
                    "number": 21, "title": "feat: a", "body": "", "headRefName": "feat/a",
                    "createdAt": "2026-12-10T09:00:00Z", "mergedAt": "2026-12-10T10:00:00Z",
                    "mergeCommit": {"oid": "a" * 40}, "reviews": [{"state": "APPROVED"}], "commits": [],
                    "statusCheckRollup": [{"conclusion": "SUCCESS"}],
                },
                {
                    "number": 22, "title": "feat: b", "body": "", "headRefName": "feat/b",
                    "createdAt": "2026-12-11T09:00:00Z", "mergedAt": "2026-12-11T10:00:00Z",
                    "mergeCommit": {"oid": "b" * 40}, "reviews": [{"state": "APPROVED"}], "commits": [],
                    "statusCheckRollup": [{"conclusion": "FAILURE"}],
                },
            ]), ""
        if "gh run list" in joined:
            return 0, json.dumps([{"conclusion": "success"}, {"conclusion": "success"}, {"conclusion": "failure"}]), ""
        if "gh issue list" in joined:
            return 0, "[]", ""
        return 1, "", "unused"

    snap = build_kaizen_snapshot(repo_dir=repo, include_drift=False, use_history=False, run_cmd=fake_gh)
    assert snap["sources_status"]["github_ci"] == "ok"
    assert snap["github_ci"]["passed_ci_runs"] == 2
    assert snap["github_ci"]["failed_ci_runs"] == 1
    assert snap["github_ci"]["ci_verified_prs"] == 1
    assert snap["github_ci"]["pr_ci_pass_rate"] == 0.5
    assert validate_against_schema(snap, REPO_ROOT / "schemas/kaizen-snapshot.schema.json") == []

    # Anti-reward-hacking guard falls back to server-verified statusCheckRollup when verdicts_by_pr is empty.
    prop = {
        "proposal_id": "KZ-2026-12-09-01",
        "status": "implemented",
        "implemented_pr_number": 20,
        "merge_commit_sha": "c" * 40,
        "merged_at_utc": "2026-12-09T10:00:00Z",
        "target_metric": "avg_review_rounds",
        "baseline_live_gcp_rate": 1.0,
        "rollback_criterion": {"operator": "<=", "target_value": 2.0, "window_merged_prs": 2},
    }
    post_prs = [
        {"number": 21, "createdAt": "2026-12-10T09:00:00Z", "mergedAt": "2026-12-10T10:00:00Z", "reviews": [{"state": "APPROVED"}], "statusCheckRollup": [{"conclusion": "FAILURE"}]},
        {"number": 22, "createdAt": "2026-12-11T09:00:00Z", "mergedAt": "2026-12-11T10:00:00Z", "reviews": [{"state": "APPROVED"}], "statusCheckRollup": [{"conclusion": "FAILURE"}]},
    ]
    res = verify_proposals([prop], post_prs, {}, {"tool_error_rates": []}, repo_dir=repo)
    assert res[0]["status"] == "invalidated_regression"

    # N10: SKIPPED/NEUTRAL checks do NOT pass CI, and committing fake live-gcp-verified verdicts cannot mask CI failures.
    post_prs_skipped = [
        {"number": 21, "createdAt": "2026-12-10T09:00:00Z", "mergedAt": "2026-12-10T10:00:00Z", "reviews": [{"state": "APPROVED"}], "statusCheckRollup": [{"conclusion": "SKIPPED"}]},
        {"number": 22, "createdAt": "2026-12-11T09:00:00Z", "mergedAt": "2026-12-11T10:00:00Z", "reviews": [{"state": "APPROVED"}], "statusCheckRollup": [{"conclusion": "NEUTRAL"}]},
    ]
    fake_verdicts = {21: "live-gcp-verified", 22: "live-gcp-verified"}
    res_n10 = verify_proposals([prop], post_prs_skipped, fake_verdicts, {"tool_error_rates": []}, repo_dir=repo)
    assert res_n10[0]["status"] == "invalidated_regression"
    assert "pr_ci_pass_rate" in res_n10[0]["reason"]

    # R3-3: Conditional SKIPPED/NEUTRAL jobs alongside >=1 SUCCESS still pass without false regression.
    post_prs_mixed = [
        {"number": 21, "createdAt": "2026-12-10T09:00:00Z", "mergedAt": "2026-12-10T10:00:00Z", "reviews": [{"state": "APPROVED"}], "statusCheckRollup": [{"conclusion": "SUCCESS"}, {"conclusion": "SKIPPED"}]},
        {"number": 22, "createdAt": "2026-12-11T09:00:00Z", "mergedAt": "2026-12-11T10:00:00Z", "reviews": [{"state": "APPROVED"}], "statusCheckRollup": [{"conclusion": "SUCCESS"}, {"conclusion": "NEUTRAL"}]},
    ]
    res_r3 = verify_proposals([prop], post_prs_mixed, {}, {"tool_error_rates": []}, repo_dir=repo)
    assert res_r3[0]["status"] == "verified_pass"
