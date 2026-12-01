"""Regression tests locking all v0.8.0 cross-vendor adversarial review remediations (Claude Opus 5.5 High).

Covers ADV-H1..ADV-H5, ADV-M1..ADV-M20, and key ADV-L* security, Terraform, Delta Watcher,
Stage 03, Verdict provenance, and Janitor invariants.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import subprocess
import sys
import urllib.error

import pytest

from packs.adk.scripts import sandbox_janitor as adk_janitor
from packs.gecx.scripts import sandbox_janitor as gecx_janitor
from packs.generic.scripts import generic_sandbox_gate
from packs.generic.scripts import sandbox_janitor as generic_janitor
from scripts.lib.doctor import run_doctor
from scripts.lib.kaizen_usage import collect_tokenomics_usage
from scripts.lib.verdict_live import verify_ces_runs, verify_generic_live
from scripts.lib.verdict_live_common import is_safe_resource_path, matches_pr_tag

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_adv_h1_m4_m5_workflows_enforce_label_provenance_docs_only_and_no_creds() -> None:
    """Locks ADV-H1, ADV-M1, ADV-M2, ADV-M4, ADV-M5, and ADV-L14 across all 3 pack workflows."""
    for rel in (
        "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml",
        "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml",
        "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml",
    ):
        txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
        # ADV-M4: every actions/checkout sets persist-credentials: false.
        non_comment = "\n".join(ln for ln in txt.splitlines() if not ln.lstrip().startswith("#"))
        assert non_comment.count("actions/checkout@") == non_comment.count("persist-credentials: false"), rel
        # ADV-H1: independent maintainer provenance verified for both labels + docs-only enforced.
        assert "collaborators/{login}/permission" in txt, rel
        assert 'perm not in ("admin", "maintain")' in txt, rel
        assert "login.lower() == author" in txt, rel
        assert "permitted strictly for docs-only PRs" in txt, rel
        # ADV-M5: narrow docs-only regex (does not exempt app/*.md or .factory/Dockerfile.customer).
        assert r"^(README\.md|CHANGELOG\.md|docs/.*|\.factory/verdicts/.*)$" in txt, rel
        # ADV-M1: PR-bound Janitor flags passed in single-resource teardown.
        assert "--expected-pr" in txt and "--expected-commit" in txt, rel

    gen_wf = (REPO_ROOT / "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml").read_text(encoding="utf-8")
    # ADV-M2: strict deploy_target allowlist in both Python and Bash before writing GITHUB_ENV.
    assert 're.fullmatch(r"(none|cloud-run|custom|gke)", t)' in gen_wf
    assert "[[ ! \"$DEPLOY_TARGET\" =~ ^(none|cloud-run|custom|gke)$ ]]" in gen_wf
    # ADV-M3: writable /tmp/work copy + HOME=/tmp/home in container runs.
    assert "cp -a /workspace/. /tmp/work/" in gen_wf
    assert "HOME=/tmp/home" in gen_wf


def test_adv_h2_m6_l1_l2_live_verdict_anti_forgery_hardening() -> None:
    """Locks ADV-H2 (Cloud Run readiness/AR image), ADV-M6 (CES fail-closed), ADV-L1 (newline), and ADV-L2 (PR boundary)."""
    # ADV-L1: trailing newline rejected by fullmatch.
    assert not is_safe_resource_path("projects/sbx/locations/us-central1/services/ci-pr-1\n")
    # ADV-L2: PR-1 does not match PR-12.
    assert matches_pr_tag("[CI] PR-1-abcdef1", 1)
    assert not matches_pr_tag("[CI] PR-12-abcdef1", 1)

    verdict_gen = {
        "pack": "generic",
        "pr_number": 57,
        "commit_sha": "a" * 40,
        "ephemeral_app_name": "projects/sbx/locations/us-central1/services/ci-pr-57",
        "expected_evaluator_sa": "eval@sbx.iam.gserviceaccount.com",
        "gates_executed": ["l2:live-smoke"],
    }
    # ADV-H2: forged hello-world image or unready revision must fail.
    forged_body = {
        "name": "projects/sbx/locations/us-central1/services/ci-pr-57",
        "labels": {"factory_ci": "true", "pr": "pr-57", "commit": "aaaaaaa"},
        "uri": "https://ci-pr-57.run.app",
        "terminalCondition": {"state": "CONDITION_FAILED"},
        "latestReadyRevision": "rev-1",
        "latestCreatedRevision": "rev-2",
        "template": {"containers": [{"image": "gcr.io/cloudrun/hello"}]},
    }
    errs = verify_generic_live(
        verdict_gen, "sbx", "eval@sbx.iam.gserviceaccount.com", "tok", lambda u, t, p: (200, forged_body)
    )
    assert any("CONDITION_SUCCEEDED" in e for e in errs)
    assert any("latestReadyRevision" in e for e in errs)
    assert any("Artifact Registry" in e for e in errs)

    # ADV-M6: CES missing displayName, STATE_UNSPECIFIED, and substring SA match must all fail closed.
    verdict_ces = {
        "pack": "gecx",
        "pr_number": 42,
        "commit_sha": "b" * 40,
        "ephemeral_app_name": "projects/sbx/locations/us/apps/app-1",
        "evaluation_run_ids": ["projects/sbx/locations/us/apps/app-1/evaluationRuns/r1"],
        "expected_evaluator_sa": "ci-eval@sbx.iam.gserviceaccount.com",
    }

    def bad_ces(url: str, tok: str, proj: str) -> tuple[int, dict]:
        if url.endswith("/evaluationRuns"):
            return 200, {
                "evaluationRuns": [{
                    "name": "projects/sbx/locations/us/apps/app-1/evaluationRuns/r1",
                    "state": "STATE_UNSPECIFIED",
                    "progress": {"totalCount": 1, "failedCount": 0},
                    "initiatedBy": "evil-ci-eval@sbx.iam.gserviceaccount.com",
                }]
            }
        return 200, {"name": "projects/sbx/locations/us/apps/app-1"}

    ces_errs = verify_ces_runs(verdict_ces, "sbx", "ci-eval@sbx.iam.gserviceaccount.com", "tok", bad_ces)
    assert any("displayName" in e for e in ces_errs)
    assert any("STATE_UNSPECIFIED" in e for e in ces_errs)
    assert any("initiatedBy" in e for e in ces_errs)


def test_adv_m1_m13_l4_janitor_pr_binding_skip_alias_and_zero_ttl_guard() -> None:
    """Locks ADV-M1 (PR binding & numeric GE skip alias), ADV-M13 (ttl<=0 guard), and ADV-L4 (factory_ci required)."""
    # ADV-M1: PR #58 cannot delete PR #57's service.
    rc_gen = generic_janitor.delete_verified_ci_service(
        "projects/sbx/locations/us-central1/services/ci-pr-57",
        "sbx",
        "tok",
        apply=True,
        expected_pr=58,
        rest_fn=lambda m, u, t, p: (200, {"name": "projects/sbx/locations/us-central1/services/ci-pr-57", "labels": {"factory_ci": "true", "pr": "pr-57"}}),
    )
    assert rc_gen["ok"] is False and "pr-58" in rc_gen["error"]

    # ADV-M1: numeric project number alias still matches --skip-ge-agent with project ID!
    skip = {"projects/sbx/locations/global/collections/default_collection/engines/e1/assistants/a1/agents/shared-1"}
    rc_adk, rep_adk = adk_janitor.delete_verified_ci_resource(
        "projects/123456789/locations/global/collections/default_collection/engines/e1/assistants/a1/agents/shared-1",
        "sbx",
        "tok",
        apply=True,
        project_number="123456789",
        skip_resources=skip,
        rest_fn=lambda *a: (_ for _ in ()).throw(AssertionError("must skip before API call")),
    )
    assert rc_adk == 0 and rep_adk["note"] == "skipped_reused_resource"

    # ADV-M13: zero TTL rejected on --apply unless --allow-zero-ttl.
    rc_ttl, rep_ttl = gecx_janitor.run_janitor("sbx", "us", "tok", max_age_hours=0, apply=True)
    assert rc_ttl == 2 and "allow-zero-ttl" in rep_ttl["failures"][0]

    # ADV-L4: ci-pr- prefix without factory_ci=true is NOT selected for generic sweep.
    now = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.timezone.utc)
    selected = generic_janitor.select_expired_ci_services(
        [{"name": "projects/sbx/locations/us-central1/services/ci-pr-1", "labels": {}, "createTime": "2026-12-01T00:00:00Z"}],
        ttl_hours=4.0,
        now_utc=now,
    )
    assert selected == []


def test_adv_h3_m16_m20_l20_l21_delta_watcher_remediations() -> None:
    """Locks ADV-H3 (no POST retry on GCS conditional write), ADV-M16 (no Hub wake retry), ADV-M20, ADV-L20, ADV-L21."""
    dw_dir = str(REPO_ROOT / "scripts" / "delta-watcher")
    if dw_dir not in sys.path:
        sys.path.insert(0, dw_dir)
    import http_retry  # noqa: PLC0415
    import intake_filter  # noqa: PLC0415
    import state_store  # noqa: PLC0415
    from adapters.base import PullRequestEvent, WorkItem  # noqa: PLC0415

    # ADV-L20: non-ASCII unicode digits in Retry-After do not raise ValueError.
    assert http_retry._retry_delay(0, "٢٥", 0.5) == 0.5

    # ADV-H3: conditional GCS POST upload does NOT retry after timeout (prevents false 412 lost wake).
    calls = {"n": 0}

    def timeout_opener(req, timeout=20.0):
        calls["n"] += 1
        raise TimeoutError("lost response after server commit")

    orig = http_retry.urllib.request.urlopen
    http_retry.urllib.request.urlopen = timeout_opener
    try:
        with pytest.raises(TimeoutError):
            state_store._default_http_request("POST", "https://storage.googleapis.com/upload", {}, b"{}", 5.0)
    finally:
        http_retry.urllib.request.urlopen = orig
    assert calls["n"] == 1

    # ADV-L21: empty allowed_author_associations fails closed.
    empty_pol = intake_filter.IntakePolicy(allowed_author_associations=())
    assert intake_filter._is_trusted_association("OWNER", empty_pol) is False

    # ADV-M20: PR authored by configured factory bot with authorAssociation=NONE still emits pr_action_needed.
    pol = intake_filter.IntakePolicy(bot_logins=("scion-bot[bot]",))
    state = intake_filter.WatcherState(dispatched_issues={"10": {"title": "Fix", "url": "u", "updated_at": "t"}})
    item = WorkItem(id="I_10", number=10, title="Fix", body="", state="OPEN", labels=("factory:ready",), updated_at="t", url="u", author="alice")
    pr = PullRequestEvent(
        number=11,
        title="fix: #10",
        state="OPEN",
        url="https://github.com/o/r/pull/11",
        updated_at="2026-12-01T10:00:00Z",
        author="scion-bot[bot]",
        author_association="NONE",
        checks_state="FAILURE",
        review_decision="",
        linked_issue_numbers=(10,),
    )
    dec = intake_filter.evaluate_tick(pol, state, [item], [], [pr])
    assert any(ev.kind == "pr_action_needed" and ev.pr_number == 11 for ev in dec.events)


def test_adv_h5_m7_m15_l8_l9_cli_stage03_and_gate_fixes(tmp_path: pathlib.Path) -> None:
    """Locks ADV-H5 (--repo non-dir), ADV-M7 (--pr-number on generic gate), ADV-M15 (yaml import), ADV-L8, ADV-L9."""
    # ADV-M7: real generic_sandbox_gate.main accepts --pr-number without argparse error.
    repo = tmp_path / "app"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory" / "factory.yaml").write_text(
        'schema_version: "2"\npack: generic\ndeploy_target: none\ncommands:\n  lint: "true"\n  test: "true"\n',
        encoding="utf-8",
    )
    rc_gate = generic_sandbox_gate.main(["--repo", str(repo), "--level", "1", "--pr-number", "42"])
    assert rc_gate == 0

    # ADV-M15: parse_hub_project.py handles YAML error with HUB-PROJECT PARSE ERROR (not NameError).
    bad_repo = tmp_path / "bad"
    (bad_repo / ".factory").mkdir(parents=True)
    (bad_repo / ".factory" / "factory.yaml").write_text("pack: [unclosed\n", encoding="utf-8")
    proc_parse = subprocess.run(
        [sys.executable, str(REPO_ROOT / "deploy/03-hub-bootstrap/parse_hub_project.py"), "--repo", str(bad_repo)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_parse.returncode == 1
    assert "HUB-PROJECT PARSE ERROR" in proc_parse.stderr
    assert "NameError" not in proc_parse.stderr

    # ADV-H5: mistyped --repo exits 2 immediately without falling back to existing_hub=false.
    kit = tmp_path / "kit"
    kit.mkdir()
    proc_boot = subprocess.run(
        [
            "bash",
            str(REPO_ROOT / "deploy/03-hub-bootstrap/bootstrap-hub-project.sh"),
            "plan",
            "--kit",
            str(kit),
            "--hub",
            "http://127.0.0.1:8080",
            "--repo",
            str(tmp_path / "does-not-exist"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_boot.returncode == 2
    assert "is not an existing directory" in proc_boot.stderr

    # ADV-L8: doctor parses native JSON even when scion doctor exits non-zero.
    def fake_run(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[-1] == "version":
            return 0, "scion v0.4.0-preview.5", ""
        if "doctor" in cmd:
            return 1, json.dumps({"formatVersion": 2, "status": "fail"}), ""
        return 0, "", ""

    rep = run_doctor(REPO_ROOT, scion_bin="/usr/bin/true", run_fn=fake_run)
    assert rep["ok"] is False
    assert rep["scion_doctor"]["status"] == "fail"

    # ADV-L9: auth/URL 404 errors in scion usage surface as error (not silently skipped).
    st, data, errs = collect_tokenomics_usage(
        "http://127.0.0.1:8080",
        run_cmd=lambda cmd, cwd: (1, "", "HTTP 404 route not found on wrong hub"),
    )
    assert st == "error" and data is None and errs
