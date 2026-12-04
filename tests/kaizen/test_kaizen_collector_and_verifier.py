"""Consolidated tests for Kaizen collector, closed-loop verifier, Tier-B GCP observability, and tokenomics."""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys
from unittest.mock import patch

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
        enable_gcp_obs=False,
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


def test_kaizen_enable_gcp_obs_without_payload_reports_error(tmp_path: pathlib.Path) -> None:
    """Negative test (KZ-14): --enable-gcp-obs without --gcp-obs-json reports status='error'."""
    snap = build_kaizen_snapshot(
        hub_url="",
        project_id="",
        agent_token="",
        repo_dir=None,
        scratchpad_dir=None,
        workarounds_path=None,
        toolchain_manifest=None,
        include_drift=False,
        enable_gcp_obs=True,
        gcp_obs_payload=None,
        today=dt.date(2026, 11, 24),
    )
    assert snap["sources_status"]["gcp_observability"] == "error"
    assert any("gcp_observability" in e for e in snap["source_errors"])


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
    res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "core-gcp-fde/scripts/kaizen_collect.py"),
            "--repo",
            str(REPO_ROOT / "packs/gecx/repo-scaffold"),
            "--scratchpad",
            str(tmp_path / "missing-scratchpad"),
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
    assert data["sources_status"]["gcp_observability"] == "skipped"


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

    # CLI --gcp-obs-json loads Tier-B JSON cleanly and archives dated snapshot into history_dir (D-02/B-06).
    obs_file = tmp_path / "obs.json"
    obs_file.write_text(json.dumps({"window_days": 7, "tokens_total": 42000}), encoding="utf-8")
    hist_dir = tmp_path / "history"
    out_snap = tmp_path / "snap-obs.json"
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("SCION_")}
    clean_env["HOME"] = str(tmp_path)
    res_obs = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "core-gcp-fde/scripts/kaizen_collect.py"),
            "--repo", str(tmp_path),
            "--proposals", str(props_file),
            "--history-dir", str(hist_dir),
            "--gcp-obs-json", str(obs_file),
            "--out", str(out_snap),
        ],
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_obs.returncode == 0, res_obs.stderr
    obs_snap = json.loads(out_snap.read_text(encoding="utf-8"))
    assert obs_snap["sources_status"]["gcp_observability"] == "ok"
    assert obs_snap["gcp_observability"]["tokens_total"] == 42000
    assert list(hist_dir.glob("*.json"))
    assert (tmp_path / "proposals.state.json").is_file()


@pytest.mark.regression("HC-01")
def test_kaizen_graphql_pr_limit_bounded() -> None:
    """Locks HC01: gh pr list passes an explicit --limit <= 30 to avoid GitHub 500k GraphQL node cap."""
    kaizen_src = (REPO_ROOT / "scripts/lib/kaizen_repo_sources.py").read_text(encoding="utf-8")
    m = re.search(r'"--limit",\s*"(\d+)"', kaizen_src)
    assert m, "gh pr list must set an explicit --limit"
    assert int(m.group(1)) <= 30, f"gh pr list --limit {m.group(1)} risks GitHub 500k GraphQL node cap"


@pytest.mark.regression("HC-04")
def test_kaizen_viewer_iam_hub_registration_and_live_rest_adapter() -> None:
    """Verifies HC04-F5: kaizen_viewer has Service Usage + predict-only IAM, Hub registration, and built-in REST fetcher."""
    iam_tf = "\n".join(p.read_text(encoding="utf-8") for p in sorted((REPO_ROOT / "deploy/01-landing-zone").glob("iam*.tf")))
    assert 'resource "google_project_iam_member" "kaizen_inference_predict"' in iam_tf
    assert 'resource "google_project_iam_member" "kaizen_inference_usage"' in iam_tf
    assert 'resource "google_project_iam_member" "kaizen_sandbox_usage"' in iam_tf

    boot_sh = "\n".join(
        p.read_text(encoding="utf-8")
        for p in [REPO_ROOT / "deploy/03-hub-bootstrap/bootstrap-hub-project.sh", *sorted((REPO_ROOT / "deploy/03-hub-bootstrap/lib").glob("*.sh"))]
    )
    assert 'register_and_verify_sa "$kaizen_sa" "$inf_p" "kaizen-viewer"' in boot_sh

    seen_calls: list[tuple[str, str, str]] = []

    def fake_gcp_http(url: str, method: str, headers: dict, payload: dict | None):
        seen_calls.append((method, url, headers.get("x-goog-user-project", "")))
        if "monitoring.googleapis.com" in url:
            return 200, {
                "timeSeries": [
                    {
                        "resource": {"labels": {"model_user_id": "gemini-4-neon"}},
                        "points": [{"value": {"int64Value": "12"}}],
                    }
                ]
            }
        return 200, {
            "entries": [
                {"severity": "INFO", "resource": {"type": "cloud_run_revision"}},
                {"severity": "DEFAULT", "resource": {"type": "cloud_run_revision"}},
            ]
        }

    with patch("scripts.lib.kaizen_gcp_obs.resolve_gcp_access_token", return_value="fake-tok"):
        snap = build_kaizen_snapshot(
            enable_gcp_obs=True,
            inference_project="demo-inf",
            sandbox_project="demo-sbx",
            include_drift=False,
            gcp_http_fn=fake_gcp_http,
        )

    assert snap["sources_status"]["gcp_observability"] == "ok"
    assert snap["gcp_observability"]["inference_monitoring"]["total_model_invocations"] == 12
    assert snap["gcp_observability"]["sandbox_logging"]["cloud_run_entries"] == 2
    assert seen_calls[0][2] == "demo-inf"
    assert seen_calls[1][2] == "demo-sbx"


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
    from scripts.lib.kaizen_gh_compat import run_gh_json
    from scripts.lib.kaizen_repo_sources import collect_github_ci
    from scripts.lib.kaizen_unit_accumulator import index_prs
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
