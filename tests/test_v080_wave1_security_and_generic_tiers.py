"""Regression tests locking all v0.8.0 Wave 1 P0 security, reliability, and 3-tier generic fixes.

Covers SSRF/arbitrary-delete defense on all three pack janitors and workflows, packs/generic live
verdict verification, relative --config traversal defense and L2 env scrubbing, 3-tier deploy_target
(none / cloud-run / custom + teardown), immutable container paths, cloud-init fail-closed SHA-256,
and delta-watcher concurrency/retry/fail-closed hardening.
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import os
import pathlib
import re
import sys
import threading
import urllib.error
from typing import Any

import pytest

from scripts.lib.io_utils import sha256_tree
from scripts.lib.sanitizer import scan_repository
from scripts.lib.schema_validator import validate_against_schema
from scripts.lib.verdict_checker import verify_verdict
from scripts.lib.verdict_live import verify_adk_live

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
VERDICT_SCHEMA = REPO_ROOT / "schemas" / "verdict.schema.json"
FACTORY_SCHEMA = REPO_ROOT / "schemas" / "factory.schema.json"


def _load_module(name: str, rel_path: str) -> Any:
    """Loads a standalone script module by repository-relative path for direct unit testing."""
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_pack_janitors_reject_ssrf_cross_project_and_non_ci_resources() -> None:
    """Confirms ADK, GECX, and Generic janitors reject traversal, cross-project, and non-[CI] targets."""
    adk_j = _load_module("adk_sandbox_janitor_v080", "packs/adk/scripts/sandbox_janitor.py")
    gecx_j = _load_module("gecx_sandbox_janitor_v080", "packs/gecx/scripts/sandbox_janitor.py")
    gen_j = _load_module("gen_sandbox_janitor_v080", "packs/generic/scripts/sandbox_janitor.py")

    called: list[str] = []

    def fail_if_called(method: str, url: str, token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
        called.append(f"{method} {url}")
        return 200, {}

    # SSRF / path traversal / cross-project inputs must fail BEFORE any HTTP call is made.
    bad_paths = [
        "projects/sbx/locations/us-central1/services/foo?x=1",
        "projects/sbx/locations/us-central1/services/../../other",
        "projects/other-prod/locations/us-central1/services/prod-svc",
        "projects/sbx/locations/us-central1/services/foo@evil.com",
    ]
    for bad in bad_paths:
        res_gen = gen_j.delete_verified_ci_service(bad, "sbx", "tok", apply=True, rest_fn=fail_if_called)
        assert res_gen["ok"] is False
        rc_gecx, res_gecx = gecx_j.delete_verified_ci_app(bad, "sbx", "tok", apply=True, rest_fn=fail_if_called)
        assert rc_gecx != 0 and res_gecx["ok"] is False
        rc_adk, res_adk = adk_j.delete_verified_ci_resource(bad, "sbx", "tok", apply=True, rest_fn=fail_if_called)
        assert rc_adk != 0 and res_adk["ok"] is False
    assert called == [], f"SSRF or cross-project input triggered network call: {called}"

    # Non-[CI] / non-factory_ci resources must be read-checked and REFUSED before DELETE.
    delete_calls: list[str] = []

    def non_ci_http(method: str, url: str, token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
        if method == "DELETE":
            delete_calls.append(url)
            return 200, {}
        return 200, {"name": url.split("/v2/")[-1], "displayName": "Customer Prod App", "labels": {"env": "prod"}}

    res_gen = gen_j.delete_verified_ci_service(
        "projects/sbx/locations/us-central1/services/prod-api", "sbx", "tok", apply=True, rest_fn=non_ci_http
    )
    assert res_gen["ok"] is False
    rc_gecx, res_gecx = gecx_j.delete_verified_ci_app(
        "projects/sbx/locations/us-central1/apps/prod-app", "sbx", "tok", apply=True, rest_fn=non_ci_http
    )
    assert rc_gecx != 0 and "[CI]" in res_gecx["error"]
    rc_adk, res_adk = adk_j.delete_verified_ci_resource(
        "projects/sbx/locations/us-central1/reasoningEngines/999", "sbx", "tok", apply=True, rest_fn=non_ci_http
    )
    assert rc_adk != 0 and "[CI]" in res_adk["error"]
    assert delete_calls == [], f"Non-CI resource was deleted: {delete_calls}"

    # Verified [CI] / factory_ci=true resources delete cleanly under apply=True.
    def ci_http(method: str, url: str, token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
        if method == "DELETE":
            delete_calls.append(url)
            return 200, {}
        return 200, {
            "name": "projects/sbx/locations/us-central1/services/ci-pr-4",
            "displayName": "[CI] PR-4 deadbee",
            "labels": {"factory_ci": "true"},
        }

    res_gen_ok = gen_j.delete_verified_ci_service(
        "projects/sbx/locations/us-central1/services/ci-pr-4", "sbx", "tok", apply=True, rest_fn=ci_http
    )
    assert res_gen_ok["ok"] is True and len(delete_calls) == 1
    rc_gecx_ok, _ = gecx_j.delete_verified_ci_app(
        "projects/sbx/locations/us-central1/apps/ci-app-1", "sbx", "tok", apply=True, rest_fn=ci_http
    )
    assert rc_gecx_ok == 0 and len(delete_calls) == 2
    rc_adk_ok, _ = adk_j.delete_verified_ci_resource(
        "projects/sbx/locations/us-central1/reasoningEngines/123", "sbx", "tok", apply=True, rest_fn=ci_http
    )
    assert rc_adk_ok == 0 and len(delete_calls) == 3


def test_generic_live_verdict_and_malformed_paths(tmp_path: pathlib.Path) -> None:
    """Confirms verify_verdict supports pack=generic live Cloud Run checks and rejects malformed paths."""
    evals_dir = tmp_path / "evals"
    evals_dir.mkdir()
    (evals_dir / "smoke.json").write_text('{"ok": true}\n', encoding="utf-8")
    tree_hash = sha256_tree(evals_dir)

    verdict_path = tmp_path / "verdict.json"
    svc = "projects/123456789/locations/us-central1/services/ci-pr-7-abc1234"
    payload = {
        "schema_version": "1",
        "pack": "generic",
        "pr_number": 7,
        "commit_sha": "abc1234567890abcdef1234567890abcdef12345",
        "diversity_profile": "cross-model",
        "verdict": "live-gcp-verified",
        "evals_tree_sha256": tree_hash,
        "evaluation_run_ids": [],
        "ephemeral_app_name": svc,
        "expected_evaluator_sa": "eval@my-sbx.iam.gserviceaccount.com",
        "gates_executed": ["l1:build", "l2:live-smoke"],
        "gates_skipped": [],
        "not_verifiable_surfaces": [],
        "created_at_utc": "2026-12-01T12:00:00Z",
    }
    verdict_path.write_text(json.dumps(payload), encoding="utf-8")

    def ok_fetch(url: str, token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
        assert url == f"https://run.googleapis.com/v2/{svc}"
        return 200, {
            "name": svc,
            "uri": "https://ci-pr-7-abc1234.a.run.app",
            "terminalCondition": {"state": "CONDITION_SUCCEEDED"},
            "latestReadyRevision": f"{svc}/revisions/ci-pr-7-00001",
            "latestCreatedRevision": f"{svc}/revisions/ci-pr-7-00001",
            "template": {"containers": [{"image": "us-central1-docker.pkg.dev/my-sbx/sandbox-images/app@sha256:" + "b" * 64}]},
            "labels": {"factory_ci": "true", "pr": "pr-7", "commit": "abc1234"},
        }

    errs = verify_verdict(
        verdict_path,
        VERDICT_SCHEMA,
        payload["commit_sha"],
        evals_dir,
        sandbox_project="my-sbx",
        sandbox_project_number="123456789",
        expected_evaluator_sa="eval@my-sbx.iam.gserviceaccount.com",
        access_token="tok",
        fetch_fn=ok_fetch,
        expected_pack="generic",
        expected_pr_number=7,
        require_live=True,
    )
    assert errs == []

    # Missing factory_ci=true label must fail closed.
    def missing_label_fetch(url: str, token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
        return 200, {"name": svc, "labels": {"pr": "pr-7", "commit": "abc1234"}}

    errs_lbl = verify_verdict(
        verdict_path,
        VERDICT_SCHEMA,
        payload["commit_sha"],
        evals_dir,
        sandbox_project="my-sbx",
        sandbox_project_number="123456789",
        access_token="tok",
        fetch_fn=missing_label_fetch,
        expected_pack="generic",
        require_live=True,
    )
    assert any("factory_ci=true" in e for e in errs_lbl)

    # Direct call with malformed path ending in /locations must return a clean error instead of IndexError.
    malformed = dict(payload, pack="adk", gates_executed=["l2:adk-eval"], ephemeral_app_name="projects/my-sbx/locations")
    errs_mal = verify_adk_live(malformed, "my-sbx", "", "tok", ok_fetch)
    assert any("Malformed ADK runtime resource path" in e for e in errs_mal)


def test_generic_gate_containment_env_scrub_and_3tier_teardown(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Confirms generic_sandbox_gate blocks relative traversal, scrubs tokens, and runs custom teardown."""
    gate = _load_module("generic_gate_v080", "packs/generic/scripts/generic_sandbox_gate.py")

    # Relative path traversal outside repo must raise ValueError.
    with pytest.raises(ValueError, match="escapes repository root"):
        gate._load_profile(tmp_path, base_ref="", config_rel="../outside.yaml")

    # L2 env scrubbing must strip SCION_* and GitHub tokens while preserving PATH and custom vars.
    monkeypatch.setenv("SCION_HUB_TOKEN", "secret-hub-token")
    monkeypatch.setenv("GITHUB_TOKEN", "secret-gh-token")
    monkeypatch.setenv("GH_TOKEN", "secret-gh-token-2")
    monkeypatch.setenv("SAFE_TEST_VAR", "keep-me")
    env = gate.build_l2_sandbox_env(dict(os.environ))
    assert "SCION_HUB_TOKEN" not in env
    assert "GITHUB_TOKEN" not in env
    assert "GH_TOKEN" not in env
    assert env.get("SAFE_TEST_VAR") == "keep-me"

    # Schema accepts optional commands.teardown under deploy_target=custom.
    cfg = {
        "schema_version": "2",
        "slug": "demo-custom",
        "pack": "generic",
        "pack_version": "0.8.0",
        "confirmed_by": "test-po",
        "mode": "sandbox-direct",
        "diversity_profile": "cross-model",
        "autonomy": "supervised",
        "git_flow": {
            "base_branch": "main",
            "branch_pattern": "feat/<issue>-<slug>",
            "commit_convention": "conventional-commits",
            "ci_platform": "github-actions",
        },
        "deploy_target": "custom",
        "commands": {
            "build": "echo build",
            "lint": "echo lint",
            "test": "echo test",
            "e2e": "echo e2e",
            "teardown": "echo teardown > teardown_ran.txt",
        },
    }
    assert validate_against_schema(cfg, FACTORY_SCHEMA) == []

    # run_generic_teardown executes commands.teardown and writes proof file.
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text(json.dumps(cfg), encoding="utf-8")
    res = gate.run_generic_teardown(tmp_path, base_ref="", config_rel=".factory/factory.yaml")
    assert res["ok"] is True and res["mode"] == "teardown"
    assert (tmp_path / "teardown_ran.txt").read_text(encoding="utf-8").strip() == "teardown"


def test_workflows_dockerfiles_cloud_init_and_oss_disclaimer_hardening() -> None:
    """Locks pinned Actions SHAs, root-owned container paths, cloud-init set -eu, and Google disclaimer."""
    workflow_paths = [
        REPO_ROOT / ".github/workflows/ci.yml",
        REPO_ROOT / ".github/workflows/docs.yml",
        REPO_ROOT / "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml",
        REPO_ROOT / "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml",
        REPO_ROOT / "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml",
    ]
    uses_re = re.compile(r"uses:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)@([A-Za-z0-9_.-]+)")
    sha40_re = re.compile(r"^[0-9a-f]{40}$")
    for wf_path in workflow_paths:
        text = wf_path.read_text(encoding="utf-8")
        for action, ref in uses_re.findall(text):
            assert sha40_re.match(ref), f"{wf_path.name} uses unpinned action {action}@{ref}"

    for pack_wf in workflow_paths[2:]:
        text = pack_wf.read_text(encoding="utf-8")
        assert "curl -fsS -X DELETE" not in text
        assert "create_credentials_file: false" in text
        assert ":/workspace:ro" in text

    gen_wf = workflow_paths[4].read_text(encoding="utf-8")
    assert "DEPLOY_TARGET=" in gen_wf
    assert '"custom"' in gen_wf
    assert "--teardown" in gen_wf

    # ADK, GECX, and delta-watcher Dockerfiles must keep app/factory dirs root-owned and non-writable by runtime user.
    for df_rel in ("packs/adk/Dockerfile", "packs/gecx/Dockerfile", "scripts/delta-watcher/Dockerfile"):
        df = (REPO_ROOT / df_rel).read_text(encoding="utf-8")
        assert "chown -R scion" not in df
        assert "chown -R root:root" in df or "--chown=root:root" in df
        assert "go-w" in df

    # Base and delta-watcher Dockerfiles must pin upstream images by @sha256 digest.
    for df_rel in ("core-gcp-fde/images/base.Dockerfile", "scripts/delta-watcher/Dockerfile"):
        df = (REPO_ROOT / df_rel).read_text(encoding="utf-8")
        assert "python:3.12-slim-bookworm@sha256:" in df

    # Cloud-init must enforce set -eu before sha256sum verification (P0-4).
    ci_tpl = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl").read_text(encoding="utf-8")
    assert "set -eu" in ci_tpl
    assert "mktemp -d" in ci_tpl

    # Delta watcher Cloud Run must enforce max_instance_request_concurrency = 1 (P0-5).
    dw_tf = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/delta_watcher.tf").read_text(encoding="utf-8")
    assert "max_instance_request_concurrency = 1" in dw_tf

    # Root LICENSE and official Google unofficial-product disclaimer.
    assert (REPO_ROOT / "LICENSE").is_file()
    assert "Apache License" in (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "not an officially supported Google product" in readme
    assert "Vulnerability Rewards Program" in readme


def test_delta_watcher_p0_concurrency_retry_and_fail_closed_association() -> None:
    """Confirms delta-watcher rejects overlapping /tick with 409, retries 429/502, and fails closed on empty association."""
    watcher_dir = str(REPO_ROOT / "scripts" / "delta-watcher")
    if watcher_dir not in sys.path:
        sys.path.insert(0, watcher_dir)

    import http_retry  # type: ignore[import-not-found]
    import intake_filter  # type: ignore[import-not-found]
    import server  # type: ignore[import-not-found]
    from adapters.base import CommentEvent, PullRequestEvent, WorkItem  # type: ignore[import-not-found]
    from intake_models import IntakePolicy, WatcherState  # type: ignore[import-not-found]

    # 1. Fail-closed on empty author_association for comments and PRs when allowlist is configured.
    policy = IntakePolicy(allowed_author_associations=("OWNER", "MEMBER"))
    active_issue = WorkItem(
        id="i1", number=1, title="t", body="b", state="OPEN",
        labels=("factory:ready",), author="maintainer", url="u", updated_at="2026-12-01T00:00:00Z",
        author_association="MEMBER",
    )
    empty_assoc_comment = CommentEvent(
        id="c1", item_number=1, target_kind="issue", author="stranger", body="please run",
        url="u#c1", created_at="2026-12-01T00:01:00Z", author_association="",
    )
    empty_assoc_pr = PullRequestEvent(
        number=10, title="fix", state="OPEN", author="stranger", url="u/pr/10",
        updated_at="2026-12-01T00:02:00Z", linked_issue_numbers=(1,),
        checks_state="FAILURE", review_decision="", author_association="",
    )
    state = WatcherState(dispatched_issues={"1": {"title": "t", "url": "u", "updated_at": "2026-12-01T00:00:00Z"}})
    decision = intake_filter.evaluate_tick(
        policy=policy,
        state=state,
        open_items=[active_issue],
        comments=[empty_assoc_comment],
        open_prs=[empty_assoc_pr],
        closed_dependency_numbers=set(),
    )
    assert decision.events == []
    assert decision.metrics["skipped_reasons"].get("untrusted_author_association") == 1
    assert decision.metrics["skipped_reasons"].get("untrusted_pr_author") == 1

    # 2. HTTP retry recovers after transient 429 and 502 responses.
    attempts = {"n": 0}

    class FakeResp:
        def __init__(self, status: int, body: bytes) -> None:
            self.status = status
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def flaky_opener(req: Any, timeout: float = 20.0) -> Any:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "rate limited", {"Retry-After": "0"}, None)
        if attempts["n"] == 2:
            raise urllib.error.HTTPError(req.full_url, 502, "bad gateway", {}, None)
        return FakeResp(200, b'{"ok":true}')

    status, body = http_retry.urlopen_with_retry(
        http_retry.urllib.request.Request("https://example.invalid/api"),
        opener=flaky_opener,
        sleep_fn=lambda _: None,
    )
    assert status == 200 and body == b'{"ok":true}' and attempts["n"] == 3

    # 3. Overlapping POST /tick returns HTTP 409 tick_in_progress.
    import http.server as http_server
    import tempfile
    from state_store import LocalFileStateStore  # type: ignore[import-not-found]

    entered = threading.Event()
    release = threading.Event()

    class SlowAdapter:
        def list_open_items(self) -> list[Any]:
            entered.set()
            release.wait(timeout=5.0)
            return []

        def list_open_prs(self) -> list[Any]:
            return []

        def list_comments(self, item_numbers: set[int]) -> list[Any]:
            return []

        def get_open_items_by_numbers(self, numbers: set[int]) -> list[Any]:
            return []

        def get_closed_item_numbers(self, numbers: set[int]) -> set[int]:
            return set()

    with tempfile.TemporaryDirectory() as td:
        rt = server.WatcherRuntime(
            repo_slug="org/repo",
            policy=IntakePolicy(),
            adapter=SlowAdapter(),
            state_store=LocalFileStateStore(pathlib.Path(td) / "state.json"),
            notifier=None,
        )
        httpd = http_server.ThreadingHTTPServer(("127.0.0.1", 0), server.create_handler(rt))
        port = httpd.server_address[1]
        srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        srv_thread.start()
        try:
            res1: dict[str, int] = {}

            def first_req() -> None:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("POST", "/tick")
                resp = conn.getresponse()
                resp.read()
                res1["status"] = resp.status
                conn.close()

            t1 = threading.Thread(target=first_req)
            t1.start()
            assert entered.wait(timeout=2.0)

            conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn2.request("POST", "/tick")
            resp2 = conn2.getresponse()
            body2 = json.loads(resp2.read().decode("utf-8"))
            conn2.close()
            assert resp2.status == 409
            assert body2["error"] == "tick_in_progress"

            release.set()
            t1.join(timeout=5.0)
            assert res1["status"] == 200
        finally:
            release.set()
            httpd.shutdown()
            httpd.server_close()


def test_sanitizer_does_not_skip_arbitrary_files_named_sanitizer_py(tmp_path: pathlib.Path) -> None:
    """Confirms sanitizer only skips scripts/lib/sanitizer.py, not decoy files named sanitizer.py."""
    decoy = tmp_path / "packs" / "evil" / "sanitizer.py"
    decoy.parent.mkdir(parents=True)
    decoy.write_text('LEAK = "alice@google.com"\n', encoding="utf-8")  # sanitizer: allow-negative-test
    findings = scan_repository(tmp_path)
    assert any("google_email" in f for f in findings)
