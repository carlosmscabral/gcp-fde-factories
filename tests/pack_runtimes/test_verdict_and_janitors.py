"""Tests for Verdict anti-forgery, workflow provenance, cross-pack Janitor SSRF defenses, and Zero-Silent-403 audit."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import pathlib
import re
import subprocess
import sys
from typing import Any

import pytest

from packs.adk.scripts import sandbox_janitor as adk_janitor
from packs.adk.scripts.adk_sandbox_gate import _validate_reasoning_engine_project
from packs.adk.scripts.lib.ge_payload import delete_ge_agent, patch_ge_agent
from packs.gecx.scripts import sandbox_janitor as gecx_janitor
from packs.gecx.scripts.gecx_sandbox_gate import evaluate_rest_runs
from packs.gecx.scripts.sandbox_janitor import select_expired_ci_apps
from packs.generic.scripts import sandbox_janitor as generic_janitor
from scripts.lib.io_utils import sha256_tree
from scripts.lib.verdict_checker import verify_verdict
from scripts.lib.verdict_checker import is_safe_resource_path, matches_pr_tag, verify_ces_runs, verify_generic_live
from tests.helpers.paths import REPO_ROOT

VERDICT_SCHEMA = REPO_ROOT / "schemas/verdict.schema.json"


def _load_script(name: str, rel_path: str) -> Any:
    """Loads a standalone script module by repository-relative path for unit testing."""
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_verdict(tmp_path: pathlib.Path, evals_dir: pathlib.Path, overrides: dict, name: str = "verdict.json") -> pathlib.Path:
    """Writes a baseline Verdict JSON for unit tests."""
    base = {
        "schema_version": "1",
        "pack": "gecx",
        "pr_number": 42,
        "commit_sha": "a" * 40,
        "diversity_profile": "cross-vendor",
        "ephemeral_app_name": "projects/sbx/locations/us/apps/app-123",
        "evaluation_run_ids": ["projects/sbx/locations/us/apps/app-123/evaluationRuns/run-1"],
        "expected_evaluator_sa": "gecx-eval@sbx.iam.gserviceaccount.com",
        "evals_tree_sha256": sha256_tree(evals_dir),
        "gates_executed": ["l1:cxas-lint", "l2:evaluator-run"],
        "gates_skipped": [],
        "not_verifiable_surfaces": [],
        "verdict": "live-gcp-verified",
        "created_at_utc": "2026-11-22T20:00:00Z",
    }
    base.update(overrides)
    out = tmp_path / name
    out.write_text(json.dumps(base), encoding="utf-8")
    return out


def test_forged_verdict_rejected_when_ces_run_missing_or_failed(tmp_path: pathlib.Path) -> None:
    """Negative test: forged live-gcp-verified Verdict fails when CES API reports missing or failed run."""
    evals = tmp_path / "evals"
    evals.mkdir()
    (evals / "g.yaml").write_text("name: g1\n", encoding="utf-8")
    verdict_path = _make_verdict(tmp_path, evals, {})

    def fake_fetch_pass(url: str, token: str, proj: str) -> tuple[int, dict]:
        if url.endswith("/evaluationRuns"):
            return 200, {
                "evaluationRuns": [{
                    "name": "projects/sbx/locations/us/apps/app-123/evaluationRuns/run-1",
                    "state": "SUCCEEDED", "progress": {"totalCount": 2, "failedCount": 0, "completedCount": 2},
                    "initiatedBy": "gecx-eval@sbx.iam.gserviceaccount.com",
                }]
            }
        return 200, {"name": "projects/sbx/locations/us/apps/app-123", "displayName": f"[CI] PR-42-{'a' * 40} DemoApp"}

    def fake_fetch_cross_pr_reuse(url: str, token: str, proj: str) -> tuple[int, dict]:
        if url.endswith("/evaluationRuns"):
            return fake_fetch_pass(url, token, proj)
        return 200, {"name": "projects/sbx/locations/us/apps/app-123", "displayName": "[CI] PR-99-fffffff OtherApp"}

    def fake_fetch_forged(url: str, token: str, proj: str) -> tuple[int, dict]:
        if url.endswith("/evaluationRuns"):
            return 200, {"evaluationRuns": []}
        return 200, {"name": "projects/sbx/locations/us/apps/app-123", "displayName": f"[CI] PR-42-{'a' * 40} DemoApp"}

    assert verify_verdict(verdict_path, VERDICT_SCHEMA, "a" * 40, evals, "sbx", "gecx-eval@sbx.iam.gserviceaccount.com", "tok", fake_fetch_pass) == []
    errs = verify_verdict(verdict_path, VERDICT_SCHEMA, "a" * 40, evals, "sbx", "gecx-eval@sbx.iam.gserviceaccount.com", "tok", fake_fetch_forged)
    assert any("does not exist in CES Sandbox" in e for e in errs)
    errs_reuse = verify_verdict(verdict_path, VERDICT_SCHEMA, "a" * 40, evals, "sbx", "gecx-eval@sbx.iam.gserviceaccount.com", "tok", fake_fetch_cross_pr_reuse)
    assert any("not bound to PR-42" in e for e in errs_reuse)


def test_gecx_cross_pack_downgrade_and_adk_forgery_vectors_blocked(tmp_path: pathlib.Path) -> None:
    """Negative tests (ADK-04/ADK-06/ADK-07): blocks GECX run-less downgrade, ADK missing eval/SA/PR binding, and unauthorized surfaces."""
    evals = tmp_path / "evals"
    evals.mkdir()
    (evals / "g.yaml").write_text("name: g1\n", encoding="utf-8")

    gecx_downgrade = _make_verdict(tmp_path, evals, {"pack": "gecx", "evaluation_run_ids": []}, "gecx-down.json")
    assert verify_verdict(gecx_downgrade, VERDICT_SCHEMA, "a" * 40, evals) != []

    adk_no_eval = _make_verdict(
        tmp_path, evals,
        {"pack": "adk", "ephemeral_app_name": "projects/sbx/locations/us-central1/reasoningEngines/re-1", "evaluation_run_ids": [], "gates_executed": ["l1:ge-export-bundle"]},
        "adk-noeval.json",
    )
    assert verify_verdict(adk_no_eval, VERDICT_SCHEMA, "a" * 40, evals) != []

    adk_wrong_proj = _make_verdict(
        tmp_path, evals,
        {"pack": "adk", "ephemeral_app_name": "projects/other-proj/locations/us-central1/reasoningEngines/re-1", "evaluation_run_ids": [], "expected_evaluator_sa": "adk-eval@sbx.iam.gserviceaccount.com", "gates_executed": ["l1:ge-export-bundle", "l2:agent-engine-remote-smoke", "l2:adk-eval"]},
        "adk-wrong-proj.json",
    )
    errs_proj = verify_verdict(
        adk_wrong_proj, VERDICT_SCHEMA, "a" * 40, evals, sandbox_project="sbx",
        expected_evaluator_sa="adk-eval@sbx.iam.gserviceaccount.com", access_token="tok",
        fetch_fn=lambda url, t, p: (200, {"name": "projects/other-proj/locations/us-central1/reasoningEngines/re-1", "displayName": "unrelated"}),
    )
    assert any("sandbox_project" in e for e in errs_proj)

    adk_unbound = _make_verdict(
        tmp_path, evals,
        {"pack": "adk", "ephemeral_app_name": "projects/sbx/locations/us-central1/reasoningEngines/re-1", "evaluation_run_ids": [], "expected_evaluator_sa": "adk-eval@sbx.iam.gserviceaccount.com", "gates_executed": ["l1:ge-export-bundle", "l2:agent-engine-remote-smoke", "l2:adk-eval"]},
        "adk-unbound.json",
    )
    errs_unbound = verify_verdict(
        adk_unbound, VERDICT_SCHEMA, "a" * 40, evals, sandbox_project="sbx",
        expected_evaluator_sa="adk-eval@sbx.iam.gserviceaccount.com", access_token="tok",
        fetch_fn=lambda url, t, p: (200, {"name": "projects/sbx/locations/us-central1/reasoningEngines/re-1", "displayName": "unrelated"}),
    )
    assert any("not bound to PR-42" in e for e in errs_unbound)

    unauth = _make_verdict(
        tmp_path, evals,
        {"verdict": "not-verifiable-in-sandbox", "ephemeral_app_name": None, "evaluation_run_ids": [], "not_verifiable_surfaces": ["made-up-excuse"]},
        "unauth.json",
    )
    errs_surf = verify_verdict(unauth, VERDICT_SCHEMA, "a" * 40, evals, allowed_surfaces={"sip-trunk-routing"}, require_live=False)
    assert any("Unauthorized not_verifiable_surfaces" in e for e in errs_surf)
    errs_req_live = verify_verdict(unauth, VERDICT_SCHEMA, "a" * 40, evals, allowed_surfaces={"sip-trunk-routing"}, require_live=True)
    assert any("live-gcp-verified" in e for e in errs_req_live)


def test_evals_tree_tampering_detected(tmp_path: pathlib.Path) -> None:
    """Negative test: changing evals/ after Verdict generation breaks evals_tree_sha256 verification."""
    evals = tmp_path / "evals"
    evals.mkdir()
    (evals / "g.yaml").write_text("name: original\n", encoding="utf-8")
    verdict_path = _make_verdict(tmp_path, evals, {"verdict": "unit-test-verified", "ephemeral_app_name": None, "evaluation_run_ids": []})
    (evals / "g.yaml").write_text("name: tampered\n", encoding="utf-8")

    errs = verify_verdict(verdict_path, VERDICT_SCHEMA, "a" * 40, evals)
    assert any("evals/ tree SHA-256 mismatch" in e for e in errs)


def test_rest_gate_fails_closed_on_zero_runs_and_janitor_selects_only_expired_ci() -> None:
    """Confirms REST gate rejects empty runs and Janitor deletes only [CI] apps older than 4h."""
    ok, _, reasons = evaluate_rest_runs([])
    assert not ok and any("0 runs" in r for r in reasons)

    now = dt.datetime(2026, 11, 22, 20, 0, tzinfo=dt.timezone.utc)
    apps = [
        {"name": "apps/old-ci", "displayName": "[CI] PR-1", "createTime": "2026-11-22T15:00:00Z"},
        {"name": "apps/fresh-ci", "displayName": "[CI] PR-2", "createTime": "2026-11-22T18:30:00Z"},
        {"name": "apps/human-app", "displayName": "DevApp", "createTime": "2026-11-20T10:00:00Z"},
    ]
    expired = select_expired_ci_apps(apps, now, max_age_hours=4.0)
    assert [a["name"] for a in expired] == ["apps/old-ci"]


def test_adk_ge_only_cross_pr_reuse_is_blocked(tmp_path: pathlib.Path) -> None:
    """Negative test (B-01): ADK GE-only Verdict cannot reuse another PR's [CI] Discovery Engine agent."""
    evals = tmp_path / "evals"
    evals.mkdir()
    (evals / "c.json").write_text("{}\n", encoding="utf-8")
    ge_res = "projects/sbx/locations/global/collections/default_collection/engines/e1/assistants/default_assistant/agents/a1"
    vp = _make_verdict(
        tmp_path, evals,
        {"pack": "adk", "ephemeral_app_name": None, "ge_agent_resource": ge_res, "evaluation_run_ids": [], "expected_evaluator_sa": "adk-eval@sbx.iam.gserviceaccount.com", "gates_executed": ["l1:ge-export-bundle", "l2:adk-eval"]},
        "ge-only.json",
    )
    errs = verify_verdict(
        vp, VERDICT_SCHEMA, "a" * 40, evals, sandbox_project="sbx",
        expected_evaluator_sa="adk-eval@sbx.iam.gserviceaccount.com", access_token="tok",
        fetch_fn=lambda url, t, p: (200, {"name": ge_res, "displayName": "[CI] PR-99-bbbbbbb StaleAgent"}),
    )
    assert any("not bound to [CI], PR-42" in e for e in errs)


@pytest.mark.regression("HC02-F13")
def test_hc02_f13_numeric_project_number_validation_still_blocks_cross_project() -> None:
    """Locks in HC02-F13: accepts real GCP numeric project numbers when matched, rejects mismatched projects."""
    numeric_re = "projects/111111111111/locations/us-central1/reasoningEngines/1000000000000000002"
    assert _validate_reasoning_engine_project(numeric_re, "demo-sbx", "111111111111") is None
    assert _validate_reasoning_engine_project(numeric_re, "demo-sbx", "999999999999") is not None
    assert _validate_reasoning_engine_project(numeric_re, "demo-sbx", "") is not None

    numeric_ge = "projects/111111111111/locations/global/collections/default_collection/engines/sbx-ge-app/assistants/default_assistant/agents/12345"
    spec = {
        "schema_version": "1", "export_mode": "agent_engine", "display_name": "Smoke Agent", "description": "Smoke description",
        "gemini_enterprise": {"project_id": "demo-sbx", "location": "global", "app_id": "sbx-ge-app"},
        "agent_engine": {"reasoning_engine_resource": numeric_re},
    }
    calls: list[tuple[str, str]] = []

    def fake_http(method: str, url: str, headers: dict[str, str], body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        calls.append((method, url))
        return 200, {"name": numeric_ge}

    st_p, _ = patch_ge_agent(numeric_ge, spec, "tok", "demo-sbx", http_fn=fake_http, quota_project_number="111111111111")
    assert st_p == 200
    st_d, _ = delete_ge_agent(numeric_ge, "global", "tok", "demo-sbx", http_fn=fake_http, quota_project_number="111111111111")
    assert st_d == 200
    assert [m for m, _ in calls] == ["PATCH", "DELETE"]

    with pytest.raises(ValueError, match="Refusing cross-project PATCH"):
        patch_ge_agent(numeric_ge, spec, "tok", "demo-sbx", http_fn=fake_http, quota_project_number="999999999999")

    with pytest.raises(ValueError, match="Refusing cross-project DELETE"):
        delete_ge_agent(numeric_ge, "global", "tok", "demo-sbx", http_fn=fake_http, quota_project_number="999999999999")


@pytest.mark.regression("HC03-F5")
def test_verdict_checker_supports_live_cloud_run_a2a_service_provenance(tmp_path: pathlib.Path) -> None:
    """Verifies HC03-F5: verdict.schema.json and verdict_checker verify Cloud Run /services/ with PR/commit labels."""
    commit_sha = "2b451191b44e88d4466b1ba7190fafe27509308d"
    svc_res = "projects/test-sbx/locations/us-central1/services/hc03-adk-pr-1"
    evals_dir = tmp_path / "evals"
    evals_dir.mkdir()
    (evals_dir / "smoke.json").write_text("{}\n", encoding="utf-8")
    verdict_path = tmp_path / "pr-1.json"
    verdict_path.write_text(
        json.dumps({
            "schema_version": "1", "pack": "adk", "pr_number": 1, "commit_sha": commit_sha, "diversity_profile": "cross-model",
            "ephemeral_app_name": svc_res, "expected_evaluator_sa": "eval@test-sbx.iam.gserviceaccount.com",
            "evals_tree_sha256": sha256_tree(evals_dir), "gates_executed": ["l1:pytest", "l2:adk-eval"], "gates_skipped": [],
            "verdict": "live-gcp-verified", "created_at_utc": "2026-11-24T21:00:00Z",
        }),
        encoding="utf-8",
    )

    def fake_ok_fetch(url: str, token: str, qp: str) -> tuple[int, dict]:
        assert url == f"https://run.googleapis.com/v2/{svc_res}"
        assert qp == "test-sbx"
        return 200, {
            "name": svc_res, "uri": "https://hc03-adk-pr-1-abc.a.run.app",
            "terminalCondition": {"state": "CONDITION_SUCCEEDED"},
            "latestReadyRevision": f"{svc_res}/revisions/hc03-adk-pr-1-00001",
            "latestCreatedRevision": f"{svc_res}/revisions/hc03-adk-pr-1-00001",
            "template": {"containers": [{"image": "us-central1-docker.pkg.dev/test-sbx/sandbox-images/adk@sha256:" + "a" * 64}]},
            "labels": {"factory_ci": "true", "pr": "pr-1", "commit": commit_sha},
        }

    assert verify_verdict(
        verdict_path=verdict_path, schema_path=VERDICT_SCHEMA, expected_commit=commit_sha, evals_dir=evals_dir,
        sandbox_project="test-sbx", expected_evaluator_sa="eval@test-sbx.iam.gserviceaccount.com",
        access_token="tok", fetch_fn=fake_ok_fetch, expected_pack="adk", expected_pr_number=1, require_live=True,
    ) == []

    bad_errors = verify_verdict(
        verdict_path=verdict_path, schema_path=VERDICT_SCHEMA, expected_commit=commit_sha, evals_dir=evals_dir,
        sandbox_project="test-sbx", expected_evaluator_sa="eval@test-sbx.iam.gserviceaccount.com",
        access_token="tok", fetch_fn=lambda u, t, qp: (200, {"name": svc_res, "labels": {"pr": "pr-99", "commit": "0000000"}}),
        expected_pack="adk", expected_pr_number=1, require_live=True,
    )
    assert any("Cloud Run service labels" in e for e in bad_errors)


@pytest.mark.regression("HC03-F6")
def test_verdict_gate_workflows_fix_commit_sha_entrypoint_janitor_and_evals_guard() -> None:
    """Verifies HC03-F5/F6/F7/F8 across ADK and GECX GitHub Actions Verdict Gate workflows."""
    adk_wf = (REPO_ROOT / "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml").read_text(encoding="utf-8")
    gecx_wf = (REPO_ROOT / "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml").read_text(encoding="utf-8")

    for wf in (adk_wf, gecx_wf):
        assert "export EXPECTED_CODE_SHA=" in wf
        assert ":(exclude).factory/verdicts/" in wf
        assert '--expected-commit "$EXPECTED_CODE_SHA"' in wf
        assert '--entrypoint ""' in wf

    assert "sandbox_janitor.py" in adk_wf
    assert "curl -fsS -X DELETE" not in adk_wf
    janitor_py = (REPO_ROOT / "packs/adk/scripts/sandbox_janitor.py").read_text(encoding="utf-8")
    assert "https://run.googleapis.com/v2/" in janitor_py
    assert "grep -Eq '(^|.*/)evals/" in adk_wf
    assert "grep -Eq '^(evals|tests)/'" not in adk_wf


@pytest.mark.regression("HC10-F8")
def test_hc10_f8_verdict_checker_supports_numeric_project_number_and_workflow_wires_it(tmp_path: pathlib.Path) -> None:
    """Confirms Verdict verification accepts matching numeric GCP project numbers and rejects foreign ones."""
    evals_dir = tmp_path / "evals"
    evals_dir.mkdir()
    (evals_dir / "smoke.json").write_text('{"id":"c1"}\n', encoding="utf-8")
    commit = "a" * 40

    def write_verdict(re_resource: str, ge_resource: str | None = None) -> pathlib.Path:
        out = tmp_path / "verdict.json"
        out.write_text(
            json.dumps({
                "schema_version": "1", "pack": "adk", "pr_number": 1, "commit_sha": commit, "diversity_profile": "cross-model",
                "ephemeral_app_name": re_resource, "ge_agent_resource": ge_resource, "evaluation_run_ids": [],
                "expected_evaluator_sa": "hc10-eval@sbx-proj.iam.gserviceaccount.com", "evals_tree_sha256": sha256_tree(evals_dir),
                "gates_executed": ["l1:pytest", "l2:agent-engine-remote-smoke", "l2:adk-eval"], "gates_skipped": [],
                "not_verifiable_surfaces": [], "verdict": "live-gcp-verified", "created_at_utc": "2026-11-26T21:15:00Z",
            }),
            encoding="utf-8",
        )
        return out

    numeric_re = "projects/111111111111/locations/us-central1/reasoningEngines/1000000000000000003"
    id_re = "projects/sbx-proj/locations/us-central1/reasoningEngines/1000000000000000003"
    numeric_ge = "projects/111111111111/locations/global/collections/default_collection/engines/ge-app/assistants/default_assistant/agents/ag-1"

    def fake_live_get(url: str, token: str, proj: str) -> tuple[int, dict[str, str]]:
        if "reasoningEngines" in url:
            return 200, {"name": numeric_re, "displayName": f"[CI] PR-1-{commit} Starter"}
        return 200, {"name": numeric_ge, "displayName": f"[CI] PR-1-{commit} Starter"}

    assert verify_verdict(write_verdict(numeric_re, numeric_ge), VERDICT_SCHEMA, commit, evals_dir, sandbox_project="sbx-proj", sandbox_project_number="111111111111", expected_evaluator_sa="hc10-eval@sbx-proj.iam.gserviceaccount.com", access_token="tok", fetch_fn=fake_live_get, require_live=True) == []
    assert verify_verdict(write_verdict(id_re, numeric_ge), VERDICT_SCHEMA, commit, evals_dir, sandbox_project="sbx-proj", sandbox_project_number="111111111111", expected_evaluator_sa="hc10-eval@sbx-proj.iam.gserviceaccount.com", access_token="tok", fetch_fn=fake_live_get, require_live=True) == []
    foreign_re = "projects/999999999999/locations/us-central1/reasoningEngines/1000000000000000003"
    assert verify_verdict(write_verdict(foreign_re), VERDICT_SCHEMA, commit, evals_dir, sandbox_project="sbx-proj", sandbox_project_number="111111111111", expected_evaluator_sa="hc10-eval@sbx-proj.iam.gserviceaccount.com", access_token="tok", fetch_fn=fake_live_get, require_live=True) != []

    wf = (REPO_ROOT / "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml").read_text(encoding="utf-8")
    assert "SANDBOX_PROJECT_NUMBER" in wf and "--sandbox-project-number" in wf


def test_adk_verdict_gate_matches_both_root_and_monorepo_subagent_paths(tmp_path: pathlib.Path) -> None:
    """Confirms adk-verdict-gate.yml protects evals/ + tests/eval/ + extensions (PR3-01), parses bash cleanly, extracts non-ASCII rubrics (PR3-07), and matches EVALS_DIR (PR3-11)."""
    import yaml
    from packs.adk.scripts.adk_sandbox_gate import _resolve_eval_layouts

    wf_path = REPO_ROOT / "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml"
    wf = wf_path.read_text(encoding="utf-8")
    assert "(^|.*/)evals/" in wf
    assert "(^|.*/)tests/eval/" in wf
    assert r"(^|.*/)tests/eval/(.*/)?([^/]*config[^/]*\.(ya?ml|json)|[^/]+\.py)$" in wf
    assert r"(^|.*/)(\.?agents-cli-extensions?\.ya?ml$|\.agents-cli/extensions/)" in wf
    assert "-e AGENTS_CLI_DISABLE_OVERRIDES=1" in wf
    assert "default_eval_config.yaml" in wf
    assert "--legacy-eval-config" in wf
    assert "git diff --no-renames --name-only" in wf
    assert r'grep -Ev "^(README\.md|CHANGELOG\.md|LICENSE|NOTICE|knowledge-plane/.*|AGENTS\.md|CLAUDE\.md|GEMINI\.md|\.factory/verdicts/.*${EXTRA_NON_RT})$"' in wf

    # Every run: step in adk-verdict-gate.yml must parse cleanly under bash -n.
    wf_doc = yaml.safe_load(wf)
    for job_name, job in wf_doc["jobs"].items():
        for step in job["steps"]:
            if "run" in step:
                chk = subprocess.run(["bash", "-n"], input=step["run"], text=True, capture_output=True, check=False)
                assert chk.returncode == 0, f"bash -n failed in {job_name}/{step.get('name')}: {chk.stderr}"

    eval_pat = re.compile(r"(^|.*/)evals/")
    native_eval_pat = re.compile(r"(^|.*/)tests/eval/")
    native_cfg_py_pat = re.compile(r"(^|.*/)tests/eval/(.*/)?([^/]*config[^/]*\.(ya?ml|json)|[^/]+\.py)$")
    ext_pat = re.compile(r"(^|.*/)(\.?agents-cli-extensions?\.ya?ml$|\.agents-cli/extensions/)")
    live_pat = re.compile(r"(^|.*/)(app/|agent/|Dockerfile$)")
    assert eval_pat.search("evals/synthetic/smoke.evalset.json")
    assert eval_pat.search("agents/ciudadano-documentos/evals/synthetic/smoke.evalset.json")
    assert native_eval_pat.search("tests/eval/datasets/basic-dataset.json")
    assert native_cfg_py_pat.search("tests/eval/eval_config.yaml")
    assert native_cfg_py_pat.search("tests/eval/response_quality.py")
    assert not native_cfg_py_pat.search("tests/eval/datasets/new-case.json")
    for ext_candidate in (
        "agents-cli-extension.yaml",
        "agents-cli-extensions.yml",
        ".agents-cli-extension.yaml",
        "sub/agents-cli-extension.yaml",
        ".agents-cli/extensions/override.yaml",
    ):
        assert ext_pat.search(ext_candidate), f"PR3-01 guard missed {ext_candidate}"
    assert not ext_pat.search("app/extensions/retry_plugin.py"), "R2-03: ordinary app/extensions/ must not require approval"
    assert live_pat.search("app/agent.py") and live_pat.search("Dockerfile")
    assert live_pat.search("agents/ciudadano-documentos/app/agent.py") and live_pat.search("agents/ciudadano-documentos/Dockerfile")
    assert not live_pat.search("README.md")

    # PR3-07: Execute the real python3 -I blob extractor from adk-verdict-gate.yml on rubrics, spaces, non-ASCII, datasets, and symlinks.
    repo = tmp_path / "git-eval"
    (repo / "tests" / "eval" / "metrics" / "prompts").mkdir(parents=True)
    (repo / "tests" / "eval" / "datasets").mkdir(parents=True)
    (repo / "tests" / "eval" / "eval_config.yaml").write_text("metrics_to_run: [multi_turn_task_success]\n", encoding="utf-8")
    (repo / "tests" / "eval" / "metrics" / "judge.py").write_text("def evaluate(i): return {'score': 1.0}\n", encoding="utf-8")
    (repo / "tests" / "eval" / "metrics" / "rubric.txt").write_text("score strictly\n", encoding="utf-8")
    (repo / "tests" / "eval" / "metrics" / "my helper.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "tests" / "eval" / "metrics" / "métrica.py").write_text("Y = 2\n", encoding="utf-8")
    (repo / "tests" / "eval" / "metrics" / "prompts" / "judge_prompt.md").write_text("# Rubric\n", encoding="utf-8")
    (repo / "tests" / "eval" / "datasets" / "base.json").write_text('{"eval_cases": []}\n', encoding="utf-8")
    (repo / "tests" / "eval" / "evil_link.py").symlink_to("/etc/passwd")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)
    base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, text=True, check=True, capture_output=True).stdout.strip()

    l2_step = [s["run"] for s in wf_doc["jobs"]["l2-adk-eval"]["steps"] if "Classify runtime changes" in s.get("name", "")][0]
    m_py = re.search(r"python3 -I -c '\n(.*?)\n' \"\$BASE_SHA\" /tmp/trusted-eval/native", l2_step, re.S)
    assert m_py is not None, "Could not locate python3 -I blob extractor in adk-verdict-gate.yml"
    out_dir = tmp_path / "trusted-eval-native"
    out_dir.mkdir()
    proc = subprocess.run(
        [sys.executable, "-I", "-c", m_py.group(1), base_sha, str(out_dir)],
        cwd=repo, text=True, capture_output=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for expected_rel in (
        "eval_config.yaml",
        "metrics/judge.py",
        "metrics/rubric.txt",
        "metrics/my helper.py",
        "metrics/métrica.py",
        "metrics/prompts/judge_prompt.md",
    ):
        assert (out_dir / expected_rel).is_file(), f"PR3-07 missing extracted file: {expected_rel}"
    assert not (out_dir / "datasets" / "base.json").exists()
    assert not (out_dir / "evil_link.py").exists()

    # PR3-11: Verify EVALS_DIR selection in adk-verdict-gate.yml matches adk_sandbox_gate._resolve_eval_layouts across all 6 layouts.
    evals_dir_step = [s["run"] for s in wf_doc["jobs"]["l2-adk-eval"]["steps"] if "Validate optional PR Verdict" in s.get("name", "")][0]
    m_dir = re.search(r'(export EVALS_DIR="evals".*?^fi)', evals_dir_step, re.S | re.M)
    assert m_dir is not None
    layouts = [
        ("both", True, True),
        ("native_only", True, False),
        ("legacy_only_with_empty_native", False, True),
        ("both_empty", False, False),
        ("native_empty_only", False, False),
        ("neither", False, False),
    ]
    for idx, (label, has_nat_ds, has_leg_es) in enumerate(layouts):
        lay = tmp_path / f"layout-{idx}-{label}"
        lay.mkdir()
        if label in ("both", "native_only", "legacy_only_with_empty_native", "both_empty", "native_empty_only"):
            (lay / "tests" / "eval").mkdir(parents=True)
        if has_nat_ds:
            (lay / "tests" / "eval" / "datasets").mkdir(parents=True)
            (lay / "tests" / "eval" / "datasets" / "a.json").write_text("{}\n", encoding="utf-8")
        if label in ("both", "legacy_only_with_empty_native", "both_empty"):
            (lay / "evals").mkdir(parents=True)
        if has_leg_es:
            (lay / "evals" / "synthetic").mkdir(parents=True)
            (lay / "evals" / "synthetic" / "s.evalset.json").write_text("{}\n", encoding="utf-8")
        wf_dir = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", f"{m_dir.group(1)}\nprintf '%s' \"$EVALS_DIR\""],
            cwd=lay, text=True, capture_output=True, check=True,
        ).stdout.strip()
        gate_dir, _, _ = _resolve_eval_layouts(lay)
        assert wf_dir == gate_dir.relative_to(lay).as_posix(), f"Layout {label}: workflow={wf_dir} != gate={gate_dir}"


@pytest.mark.regression("ADV-v0.7.0-H2")
def test_h2_m5_l7_workflow_blocks_eval_rename_inverted_live_and_exact_labels() -> None:
    """Confirms adk-verdict-gate.yml uses --no-renames, SHA-bound review guard, and packaging-derived NON_RUNTIME (H2/M5/L7)."""
    wf = (REPO_ROOT / "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml").read_text(encoding="utf-8")
    assert "git diff --no-renames --name-only" in wf
    assert 'verify-review --head-sha "$PR_HEAD_SHA"' in wf
    assert "grep -qx 'eval-change-approved'" in wf
    assert "grep -qw 'eval-change-approved'" not in wf
    assert r'grep -Ev "^(README\.md|CHANGELOG\.md|LICENSE|NOTICE|knowledge-plane/.*|AGENTS\.md|CLAUDE\.md|GEMINI\.md|\.factory/verdicts/.*${EXTRA_NON_RT})$"' in wf
    assert "=~ ^[0-9]+$" in wf


@pytest.mark.regression("INV-18")
def test_audit_silent_403_scanner_classification_pagination_and_exit_codes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Confirms Zero-Silent-403 scanner catches background OTLP 403, follows pagination, and exits 0/1."""
    mod = _load_script("audit_silent_403_v", "scripts/audit-silent-403.py")
    entries = [
        {"timestamp": "2026-11-27T00:01:00Z", "severity": "ERROR", "textPayload": "Failed to export spans: 403 Forbidden PERMISSION_DENIED telemetry.traces.write"},
        {"timestamp": "2026-11-27T00:02:00Z", "severity": "WARNING", "textPayload": "Intentional negative-probe HTTP 403 on userStores/default_user_store/userLicenses"},
        {"timestamp": "2026-11-27T00:03:00Z", "severity": "INFO", "textPayload": "Healthy request processed HTTP 200"},
    ]
    findings = mod.classify_log_entries(entries)
    assert len(findings) == 1 and "telemetry.traces.write" in findings[0]["message"]

    seen_tokens: list[str] = []

    class FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def fake_urlopen(req: Any, timeout: float = 30) -> FakeResp:
        tok = json.loads(req.data.decode("utf-8")).get("pageToken", "")
        seen_tokens.append(tok)
        if not tok:
            return FakeResp({"entries": [{"timestamp": "2026-12-01T10:00:00Z", "textPayload": "negative-probe expected 403 Forbidden"}], "nextPageToken": "PAGE-2"})
        return FakeResp({"entries": [{"timestamp": "2026-12-01T10:01:00Z", "severity": "ERROR", "textPayload": "Failed to export spans: PERMISSION_DENIED"}]})

    raw = mod.fetch_project_denial_entries("demo-hub", "2026-12-01T09:00:00Z", "tok", opener=fake_urlopen)
    assert len(raw) == 2 and seen_tokens == ["", "PAGE-2"]
    findings = mod.classify_log_entries(raw)
    assert len(findings) == 1
    assert "Failed to export spans" in findings[0]["message"]

    monkeypatch.setattr(mod, "_resolve_token", lambda _: "tok")
    monkeypatch.setattr(mod, "fetch_project_denial_entries", lambda proj, since, tok: raw)
    assert mod.main(["--projects", "demo-hub"]) == 1
    assert json.loads(capsys.readouterr().out)["total_unexpected_denials"] == 1

    monkeypatch.setattr(mod, "fetch_project_denial_entries", lambda proj, since, tok: [])
    assert mod.main(["--projects", "demo-hub"]) == 0
    assert json.loads(capsys.readouterr().out)["total_unexpected_denials"] == 0


@pytest.mark.regression("Q03-F3")
def test_audit_silent_403_catches_bigquery_status_code_7_and_reports_declared_probes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Locks Q03-F3: BigQuery audit entries say 'Access Denied' with status code 7 and never the literal PERMISSION_DENIED."""
    mod = _load_script("audit_silent_403_q03", "scripts/audit-silent-403.py")
    bq_denial = {
        "timestamp": "2026-12-03T17:55:30Z", "severity": "ERROR",
        "logName": "projects/demo-hub/logs/cloudaudit.googleapis.com%2Factivity",
        "protoPayload": {
            "serviceName": "bigquery.googleapis.com", "methodName": "google.cloud.bigquery.v2.TableService.DeleteTable",
            "authenticationInfo": {"principalEmail": "fac-bq-writer@demo-hub.iam.gserviceaccount.com"},
            "status": {"code": 7, "message": "Access Denied: Table demo-hub:factory_analytics.pr_verdicts: Permission bigquery.tables.delete denied on table"},
        },
    }
    worker_denial = {**bq_denial, "protoPayload": {**bq_denial["protoPayload"], "authenticationInfo": {"principalEmail": "fac-worker@demo-inf.iam.gserviceaccount.com"}, "status": {"code": 7, "message": "Request denied"}}}
    findings = mod.classify_log_entries([bq_denial, worker_denial])
    assert len(findings) == 2
    assert "protoPayload.status.code=7" in findings[1]["matched_patterns"]

    monkeypatch.setattr(mod, "_resolve_token", lambda _: "tok")
    monkeypatch.setattr(mod, "fetch_project_denial_entries", lambda proj, since, tok: [bq_denial, worker_denial])
    assert mod.main(["--projects", "demo-hub", "--probe-principal", "fac-bq-writer@"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["total_intentional_probe_denials"] == 1 and report["total_unexpected_denials"] == 1
    assert report["projects"]["demo-hub"]["findings"][0]["principal"].startswith("fac-worker@")
    assert mod.main(["--projects", "demo-hub", "--probe-principal", "fac-bq-writer@", "--probe-principal", "fac-worker@"]) == 0
    capsys.readouterr()


def test_pack_janitors_reject_ssrf_cross_project_and_non_ci_resources() -> None:
    """Confirms ADK, GECX, and Generic janitors reject traversal, cross-project, and non-[CI] targets."""
    called: list[str] = []

    def fail_if_called(method: str, url: str, token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
        called.append(f"{method} {url}")
        return 200, {}

    bad_paths = [
        "projects/sbx/locations/us-central1/services/foo?x=1",
        "projects/sbx/locations/us-central1/services/../../other",
        "projects/other-prod/locations/us-central1/services/prod-svc",
        "projects/sbx/locations/us-central1/services/foo@evil.com",
    ]
    for bad in bad_paths:
        assert generic_janitor.delete_verified_ci_service(bad, "sbx", "tok", apply=True, rest_fn=fail_if_called)["ok"] is False
        rc_gecx, res_gecx = gecx_janitor.delete_verified_ci_app(bad, "sbx", "tok", apply=True, rest_fn=fail_if_called)
        assert rc_gecx != 0 and res_gecx["ok"] is False
        rc_adk, res_adk = adk_janitor.delete_verified_ci_resource(bad, "sbx", "tok", apply=True, rest_fn=fail_if_called)
        assert rc_adk != 0 and res_adk["ok"] is False
    assert called == [], f"SSRF or cross-project input triggered network call: {called}"

    delete_calls: list[str] = []

    def non_ci_http(method: str, url: str, token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
        if method == "DELETE":
            delete_calls.append(url)
            return 200, {}
        return 200, {"name": url.split("/v2/")[-1], "displayName": "Customer Prod App", "labels": {"env": "prod"}}

    assert generic_janitor.delete_verified_ci_service("projects/sbx/locations/us-central1/services/prod-api", "sbx", "tok", apply=True, rest_fn=non_ci_http)["ok"] is False
    rc_gecx, res_gecx = gecx_janitor.delete_verified_ci_app("projects/sbx/locations/us-central1/apps/prod-app", "sbx", "tok", apply=True, rest_fn=non_ci_http)
    assert rc_gecx != 0 and "[CI]" in res_gecx["error"]
    rc_adk, res_adk = adk_janitor.delete_verified_ci_resource("projects/sbx/locations/us-central1/reasoningEngines/999", "sbx", "tok", apply=True, rest_fn=non_ci_http)
    assert rc_adk != 0 and "[CI]" in res_adk["error"]
    assert delete_calls == []

    def ci_http(method: str, url: str, token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
        if method == "DELETE":
            delete_calls.append(url)
            return 200, {}
        return 200, {"name": "projects/sbx/locations/us-central1/services/ci-pr-4", "displayName": "[CI] PR-4 deadbee", "labels": {"factory_ci": "true"}}

    assert generic_janitor.delete_verified_ci_service("projects/sbx/locations/us-central1/services/ci-pr-4", "sbx", "tok", apply=True, rest_fn=ci_http)["ok"] is True
    assert len(delete_calls) == 1
    assert gecx_janitor.delete_verified_ci_app("projects/sbx/locations/us-central1/apps/ci-app-1", "sbx", "tok", apply=True, rest_fn=ci_http)[0] == 0
    assert len(delete_calls) == 2
    assert adk_janitor.delete_verified_ci_resource("projects/sbx/locations/us-central1/reasoningEngines/123", "sbx", "tok", apply=True, rest_fn=ci_http)[0] == 0
    assert len(delete_calls) == 3


@pytest.mark.regression("ADV-v0.8.0-H1")
def test_adv_h1_m4_m5_workflows_enforce_label_provenance_docs_only_and_no_creds(tmp_path: pathlib.Path) -> None:
    """Locks ADV-H1, ADV-M1, ADV-M2, ADV-M4, ADV-M5, and container-packaged ci_verdict_checks.py (W1-5b)."""
    import shutil
    import subprocess

    for rel in (
        "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml",
        "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml",
        "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml",
    ):
        txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
        non_comment = "\n".join(ln for ln in txt.splitlines() if not ln.lstrip().startswith("#"))
        assert non_comment.count("actions/checkout@") == non_comment.count("persist-credentials: false"), rel
        assert '/opt/gcp-fde/ci_verdict_checks.py verify-review --head-sha "$PR_HEAD_SHA"' in txt, rel
        assert "/opt/gcp-fde/ci_verdict_checks.py verify-label" in txt and "--label eval-change-approved" in txt, rel
        assert "bq_export.py" not in txt and "FACTORY_BQ_" not in txt, rel
        if rel.endswith("adk-verdict-gate.yml"):
            assert r'^(README\.md|CHANGELOG\.md|LICENSE|NOTICE|knowledge-plane/.*|AGENTS\.md|CLAUDE\.md|GEMINI\.md|\.factory/verdicts/.*${EXTRA_NON_RT})$' in txt, rel
        else:
            assert r"^(README\.md|CHANGELOG\.md|LICENSE|NOTICE|docs/.*|skills/.*|knowledge-plane/.*|AGENTS\.md|CLAUDE\.md|GEMINI\.md|\.factory/verdicts/.*)$" in txt, rel
        assert "--expected-pr" in txt and "--expected-commit" in txt, rel

    gen_wf = (REPO_ROOT / "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml").read_text(encoding="utf-8")
    assert "/opt/gcp-fde/ci_verdict_checks.py read-deploy-target" in gen_wf
    assert '[[ ! "$DEPLOY_TARGET" =~ ^(none|cloud-run|custom|gke)$ ]]' in gen_wf
    assert "cp -a /workspace/. /tmp/work/" in gen_wf
    assert "HOME=/tmp/home" in gen_wf

    # Direct unit tests + shallow-dir --help check (AGENTS.md Security Rule 4) for ci_verdict_checks.py.
    mod = _load_script("ci_verdict_checks_mod", "core-gcp-fde/scripts/ci_verdict_checks.py")

    def fake_gh_ok(url: str, tok: str) -> Any:
        if "/events" in url:
            return [{"event": "labeled", "label": {"name": "eval-change-approved"}, "actor": {"login": "lead-eng", "type": "User"}}]
        if "/collaborators/lead-eng/permission" in url:
            return {"permission": "maintain"}
        return {}

    assert mod.verify_label_provenance(label="eval-change-approved", repo="acme/app", pr_num="7", pr_author="dev-a", token="ghs_tok", fetch_fn=fake_gh_ok)[0] is True
    assert mod.verify_label_provenance(label="eval-change-approved", repo="acme/app", pr_num="7", pr_author="lead-eng", token="ghs_tok", fetch_fn=fake_gh_ok)[0] is False
    assert mod.verify_label_provenance(label="eval-change-approved", repo="acme/app", pr_num="7", pr_author="dev-a", token="bad\ntok", fetch_fn=fake_gh_ok)[0] is False
    assert mod.verify_label_provenance(
        label="eval-change-approved", repo="acme/app", pr_num="7", pr_author="dev-a", token="ghs_tok",
        fetch_fn=lambda u, t: [{"event": "labeled", "label": {"name": "eval-change-approved"}, "actor": {"login": "bot[bot]", "type": "Bot"}}] if "/events" in u else {"permission": "admin"},
    )[0] is False
    assert mod.verify_label_provenance(
        label="eval-change-approved", repo="acme/app", pr_num="7", pr_author="dev-a", token="ghs_tok",
        fetch_fn=lambda u, t: [{"event": "labeled", "label": {"name": "eval-change-approved"}, "actor": {"login": "contrib", "type": "User"}}] if "/events" in u else {"permission": "write"},
    )[0] is False

    assert mod.read_deploy_target("deploy_target: cloud-run\n") == "cloud-run"
    with pytest.raises(ValueError, match="Invalid deploy_target"):
        mod.read_deploy_target("deploy_target: evil\n")

    eval_dir = tmp_path / "evals"
    eval_dir.mkdir()
    (eval_dir / "clean.yaml").write_text("prompt: hello\n", encoding="utf-8")
    assert mod.scan_pii([eval_dir]) == []
    (eval_dir / "leak.yaml").write_text("cpf: 123.456.789-00\n", encoding="utf-8")  # sanitizer: allow-negative-test
    assert len(mod.scan_pii([eval_dir])) == 1

    shallow = tmp_path / "opt-fde"
    shallow.mkdir()
    shutil.copy2(REPO_ROOT / "core-gcp-fde/scripts/ci_verdict_checks.py", shallow / "ci_verdict_checks.py")
    proc = subprocess.run([sys.executable, str(shallow / "ci_verdict_checks.py"), "--help"], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.regression("DOGFOOD-VERDICT-SOLO-EVALS")
def test_verdict_gate_allows_new_evals_and_opt_in_solo_admin_label(tmp_path: pathlib.Path) -> None:
    """Locks two dogfood fixes: adding new evals/ files never blocks W1 demos, and solo PAT opt-in stays fail-closed by default."""
    import os
    import subprocess

    for rel in (
        "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml",
        "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml",
        "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml",
    ):
        txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert '--no-renames --diff-filter=MDT --name-only "$MERGE_BASE" "$PR_HEAD_SHA"' in txt, rel
        assert '--no-renames --name-only "$MERGE_BASE" "$PR_HEAD_SHA"' in txt, rel
        assert 'git diff --no-renames --name-only "$BASE_SHA" "$PR_HEAD_SHA"' not in txt, rel
        assert 'git diff --no-renames --diff-filter=MDT --name-only "$BASE_SHA" "$PR_HEAD_SHA"' not in txt, rel
        assert 'VERDICT_ALLOW_SELF_LABEL: "${{ vars.VERDICT_ALLOW_SELF_LABEL }}"' in txt, rel
        assert '--head-sha "$PR_HEAD_SHA" --allow-same-author-admin' in txt, rel
        assert 'verify-review --head-sha "$PR_HEAD_SHA"' in txt, rel

    # Trusted policy loading in generic-verdict-gate.yml still uses BASE_SHA (never stale MERGE_BASE).
    gen_txt = (REPO_ROOT / "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml").read_text(encoding="utf-8")
    assert 'git show "${BASE_SHA}:${CFG_PATH}"' in gen_txt
    assert 'PROFILE_REF="$BASE_SHA"' in gen_txt

    mod = _load_script("ci_verdict_checks_solo_mod", "core-gcp-fde/scripts/ci_verdict_checks.py")

    def fake_gh_actor(login: str, actor_type: str, perm: str):
        def _fetch(url: str, _tok: str) -> Any:
            if "/events" in url:
                return [{"event": "labeled", "label": {"name": "eval-change-approved"}, "actor": {"login": login, "type": actor_type}}]
            return {"permission": perm}
        return _fetch

    # Default remains fail-closed when PR author applies the label.
    ok_def, _ = mod.verify_label_provenance(
        label="eval-change-approved", repo="acme/app", pr_num="5", pr_author="solo-owner", token="ghs_tok",
        fetch_fn=fake_gh_actor("solo-owner", "User", "admin"),
    )
    assert ok_def is False

    # Explicit opt-in allows a human admin or maintain owner on their own PR with an audit message.
    ok_opt, msg_opt = mod.verify_label_provenance(
        label="eval-change-approved", repo="acme/app", pr_num="5", pr_author="solo-owner", token="ghs_tok",
        allow_same_author_admin=True,
        fetch_fn=fake_gh_actor("solo-owner", "User", "admin"),
    )
    assert ok_opt is True
    assert "solo/PAT opt-in" in msg_opt

    # Even with opt-in enabled, bots and write-only contributors remain rejected.
    ok_bot, _ = mod.verify_label_provenance(
        label="eval-change-approved", repo="acme/app", pr_num="5", pr_author="factory[bot]", token="ghs_tok",
        allow_same_author_admin=True,
        fetch_fn=fake_gh_actor("factory[bot]", "Bot", "admin"),
    )
    assert ok_bot is False

    ok_write, _ = mod.verify_label_provenance(
        label="eval-change-approved", repo="acme/app", pr_num="5", pr_author="dev-a", token="ghs_tok",
        allow_same_author_admin=True,
        fetch_fn=fake_gh_actor("dev-a", "User", "write"),
    )
    assert ok_write is False

    # Empirical git diff --no-renames --diff-filter=MDT check covering Add vs Modify, Delete, and Rename.
    repo = tmp_path / "eval-diff-probe"
    repo.mkdir()
    git_env = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com", "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"}
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    (repo / "evals").mkdir()
    (repo / "evals" / "base.evalset.json").write_text('{"cases": []}\n', encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True, env=git_env)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    # Adding a new demo eval file does NOT appear in --diff-filter=MDT.
    (repo / "demos" / "retail" / "evals").mkdir(parents=True)
    (repo / "demos" / "retail" / "evals" / "smoke.evalset.json").write_text('{"cases": []}\n', encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add new demo eval"], cwd=repo, check=True, capture_output=True, env=git_env)
    add_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    mdt_add = subprocess.check_output(["git", "diff", "--no-renames", "--diff-filter=MDT", "--name-only", base_sha, add_sha], cwd=repo, text=True)
    assert mdt_add.strip() == ""

    # Renaming an existing eval file DOES appear in --no-renames --diff-filter=MDT (as deleted old path).
    subprocess.run(["git", "mv", "evals/base.evalset.json", "evals/renamed.evalset.json"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "rename existing eval"], cwd=repo, check=True, capture_output=True, env=git_env)
    ren_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    mdt_ren = subprocess.check_output(["git", "diff", "--no-renames", "--diff-filter=MDT", "--name-only", base_sha, ren_sha], cwd=repo, text=True)
    assert "evals/base.evalset.json" in mdt_ren.splitlines()

    # Modifying an existing eval file DOES appear in --diff-filter=MDT.
    (repo / "evals" / "renamed.evalset.json").write_text('{"cases": ["mutated"]}\n', encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "modify existing eval"], cwd=repo, check=True, capture_output=True, env=git_env)
    mod_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    mdt_mod = subprocess.check_output(["git", "diff", "--no-renames", "--diff-filter=MDT", "--name-only", ren_sha, mod_sha], cwd=repo, text=True)
    assert "evals/renamed.evalset.json" in mdt_mod.splitlines()

    # check_ai_bridge passes on greenfield repos with AGENTS.md + @AGENTS.md CLAUDE.md (no GEMINI.md),
    # and still fails when a present sibling drifts without @AGENTS.md.
    bridge_repo = tmp_path / "greenfield-bridge"
    bridge_repo.mkdir()
    (bridge_repo / "AGENTS.md").write_text("# Factory\n", encoding="utf-8")
    (bridge_repo / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    assert mod.check_ai_bridge(bridge_repo) == []
    (bridge_repo / "GEMINI.md").write_text("# Diverged\n", encoding="utf-8")
    assert len(mod.check_ai_bridge(bridge_repo)) == 1
    assert "if [[ -f ge_manifest.json ]]; then" in (REPO_ROOT / "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml").read_text(encoding="utf-8")

    # Empirical stale-branch merge-base probe: unrelated .factory/factory.yaml commit on main must not poison PR diff.
    stale_repo = tmp_path / "stale-branch-probe"
    stale_repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=stale_repo, check=True, capture_output=True)
    (stale_repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=stale_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=stale_repo, check=True, capture_output=True, env=git_env)
    subprocess.run(["git", "checkout", "-b", "feat/docs-only"], cwd=stale_repo, check=True, capture_output=True)
    (stale_repo / "docs").mkdir()
    (stale_repo / "docs" / "note.md").write_text("docs change\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=stale_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "docs change"], cwd=stale_repo, check=True, capture_output=True, env=git_env)
    pr_head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=stale_repo, text=True).strip()

    subprocess.run(["git", "checkout", "main"], cwd=stale_repo, check=True, capture_output=True)
    (stale_repo / ".factory").mkdir()
    (stale_repo / ".factory" / "factory.yaml").write_text("schema_version: '2'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=stale_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "main edits factory.yaml"], cwd=stale_repo, check=True, capture_output=True, env=git_env)
    new_base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=stale_repo, text=True).strip()

    # Two-dot diff falsely pulls .factory/factory.yaml from main; merge-base diff isolates docs/note.md strictly.
    two_dot = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", new_base_sha, pr_head_sha], cwd=stale_repo, text=True).splitlines()
    assert ".factory/factory.yaml" in two_dot
    merge_base = subprocess.check_output(["git", "merge-base", new_base_sha, pr_head_sha], cwd=stale_repo, text=True).strip()
    three_dot_equiv = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", merge_base, pr_head_sha], cwd=stale_repo, text=True).splitlines()
    assert three_dot_equiv == ["docs/note.md"]


@pytest.mark.regression("ADV-v0.8.0-H2")
def test_adv_h2_m6_l1_l2_live_verdict_anti_forgery_hardening() -> None:
    """Locks ADV-H2 (Cloud Run readiness/AR image), ADV-M6 (CES fail-closed), ADV-L1 (newline), and ADV-L2 (PR boundary)."""
    assert not is_safe_resource_path("projects/sbx/locations/us-central1/services/ci-pr-1\n")
    assert matches_pr_tag("[CI] PR-1-abcdef1", 1)
    assert not matches_pr_tag("[CI] PR-12-abcdef1", 1)

    verdict_gen = {
        "pack": "generic", "pr_number": 57, "commit_sha": "a" * 40,
        "ephemeral_app_name": "projects/sbx/locations/us-central1/services/ci-pr-57",
        "expected_evaluator_sa": "eval@sbx.iam.gserviceaccount.com", "gates_executed": ["l2:live-smoke"],
    }
    forged_body = {
        "name": "projects/sbx/locations/us-central1/services/ci-pr-57",
        "labels": {"factory_ci": "true", "pr": "pr-57", "commit": "aaaaaaa"},
        "uri": "https://ci-pr-57.run.app", "terminalCondition": {"state": "CONDITION_FAILED"},
        "latestReadyRevision": "rev-1", "latestCreatedRevision": "rev-2",
        "template": {"containers": [{"image": "gcr.io/cloudrun/hello"}]},
    }
    errs = verify_generic_live(verdict_gen, "sbx", "eval@sbx.iam.gserviceaccount.com", "tok", lambda u, t, p: (200, forged_body))
    assert any("CONDITION_SUCCEEDED" in e for e in errs)
    assert any("latestReadyRevision" in e for e in errs)
    assert any("Artifact Registry" in e for e in errs)

    verdict_ces = {
        "pack": "gecx", "pr_number": 42, "commit_sha": "b" * 40,
        "ephemeral_app_name": "projects/sbx/locations/us/apps/app-1",
        "evaluation_run_ids": ["projects/sbx/locations/us/apps/app-1/evaluationRuns/r1"],
        "expected_evaluator_sa": "ci-eval@sbx.iam.gserviceaccount.com",
    }

    def bad_ces(url: str, tok: str, proj: str) -> tuple[int, dict]:
        if url.endswith("/evaluationRuns"):
            return 200, {"evaluationRuns": [{"name": "projects/sbx/locations/us/apps/app-1/evaluationRuns/r1", "state": "STATE_UNSPECIFIED", "progress": {"totalCount": 1, "failedCount": 0}, "initiatedBy": "evil-ci-eval@sbx.iam.gserviceaccount.com"}]}
        return 200, {"name": "projects/sbx/locations/us/apps/app-1"}

    ces_errs = verify_ces_runs(verdict_ces, "sbx", "ci-eval@sbx.iam.gserviceaccount.com", "tok", bad_ces)
    assert any("displayName" in e for e in ces_errs)
    assert any("STATE_UNSPECIFIED" in e for e in ces_errs)
    assert any("initiatedBy" in e for e in ces_errs)


@pytest.mark.regression("ADV-v0.8.0-M1")
def test_adv_m1_m13_l4_janitor_pr_binding_skip_alias_and_zero_ttl_guard() -> None:
    """Locks ADV-M1 (PR binding & numeric GE skip alias), ADV-M13 (ttl<=0 guard), and ADV-L4 (factory_ci required)."""
    rc_gen = generic_janitor.delete_verified_ci_service(
        "projects/sbx/locations/us-central1/services/ci-pr-57", "sbx", "tok", apply=True, expected_pr=58,
        rest_fn=lambda m, u, t, p: (200, {"name": "projects/sbx/locations/us-central1/services/ci-pr-57", "labels": {"factory_ci": "true", "pr": "pr-57"}}),
    )
    assert rc_gen["ok"] is False and "pr-58" in rc_gen["error"]

    skip = {"projects/sbx/locations/global/collections/default_collection/engines/e1/assistants/a1/agents/shared-1"}
    rc_adk, rep_adk = adk_janitor.delete_verified_ci_resource(
        "projects/123456789/locations/global/collections/default_collection/engines/e1/assistants/a1/agents/shared-1",
        "sbx", "tok", apply=True, project_number="123456789", skip_resources=skip,
        rest_fn=lambda *a: (_ for _ in ()).throw(AssertionError("must skip before API call")),
    )
    assert rc_adk == 0 and rep_adk["note"] == "skipped_reused_resource"

    rc_ttl, rep_ttl = gecx_janitor.run_janitor("sbx", "us", "tok", max_age_hours=0, apply=True)
    assert rc_ttl == 2 and "allow-zero-ttl" in rep_ttl["failures"][0]

    now = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.timezone.utc)
    selected = generic_janitor.select_expired_ci_services(
        [{"name": "projects/sbx/locations/us-central1/services/ci-pr-1", "labels": {}, "createTime": "2026-12-01T00:00:00Z"}],
        ttl_hours=4.0, now_utc=now,
    )
    assert selected == []


@pytest.mark.regression("ISSUE-22")
def test_verdict_optional_issue_number_non_blocking(tmp_path: pathlib.Path) -> None:
    """Confirms Verdict schema accepts optional issue_number and generic_sandbox_gate ignores invalid issue_number without failing."""
    evals = tmp_path / "evals"
    evals.mkdir()
    (evals / "g.yaml").write_text("name: g1\n", encoding="utf-8")

    with_issue = _make_verdict(
        tmp_path,
        evals,
        {
            "pack": "generic",
            "verdict": "unit-test-verified",
            "ephemeral_app_name": None,
            "evaluation_run_ids": [],
            "expected_evaluator_sa": None,
            "gates_executed": ["l1:pytest"],
            "issue_number": 42,
        },
        name="verdict-issue22.json",
    )
    assert verify_verdict(with_issue, VERDICT_SCHEMA, "a" * 40, evals, expected_pack="generic", expected_pr_number=42) == []

    import subprocess
    repo = tmp_path / "gen-repo"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory/factory.yaml").write_text(
        'schema_version: "2"\nslug: gen-repo\npack: generic\npack_version: "0.8.0"\nconfirmed_by: "Ana Silva"\n'
        'deploy_target: none\ncommands:\n  lint: "true"\n  test: "true"\n',
        encoding="utf-8",
    )
    out_json = tmp_path / "gen-out.json"
    res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "packs/generic/scripts/generic_sandbox_gate.py"),
            "--repo", str(repo),
            "--level", "1",
            "--pr-number", "12",
            "--issue-number", "0",
            "--out", str(out_json),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    gen_data = json.loads(out_json.read_text(encoding="utf-8"))
    assert gen_data["ok"] is True and "issue_number" not in gen_data
    assert "WARNING:" in res.stderr


@pytest.mark.regression("Q04-A-F1")
def test_q04_a_f1_ces_errored_golden_run_fails_closed_in_gate_and_verifier() -> None:
    """Locks Q04-A-F1: a COMPLETED CES run whose only case errored must not pass the gate or the CI verifier.

    The live Q-04 S3 attempt 1 returned progress {"totalCount": 1, "errorCount": 1} with no failedCount and
    no passedCount, because CES v1beta omits zero-valued counters. Both checks accepted it before the fix.
    """
    errored_run = {
        "name": "projects/sbx/locations/us/apps/app-1/evaluationRuns/r1", "state": "COMPLETED",
        "progress": {"totalCount": 1, "errorCount": 1}, "initiatedBy": "ci-eval@sbx.iam.gserviceaccount.com",
    }
    passed_run = dict(errored_run, progress={"totalCount": 1, "completedCount": 1, "passedCount": 1})
    partial_run = dict(errored_run, progress={"totalCount": 2, "completedCount": 2, "passedCount": 1})

    ok, _, reasons = evaluate_rest_runs([errored_run], "ci-eval@sbx.iam.gserviceaccount.com")
    assert ok is False and any("errored case" in r for r in reasons)
    ok_pass, names, reasons_pass = evaluate_rest_runs([passed_run], "ci-eval@sbx.iam.gserviceaccount.com")
    assert ok_pass is True and names == [errored_run["name"]] and reasons_pass == []

    verdict_ces = {
        "pack": "gecx", "pr_number": 3, "commit_sha": "c" * 40,
        "ephemeral_app_name": "projects/sbx/locations/us/apps/app-1",
        "evaluation_run_ids": [errored_run["name"]],
        "expected_evaluator_sa": "ci-eval@sbx.iam.gserviceaccount.com",
    }

    def fetch_for(run: dict) -> Any:
        def _fetch(url: str, tok: str, proj: str) -> tuple[int, dict]:
            if url.endswith("/evaluationRuns"):
                return 200, {"evaluationRuns": [run]}
            return 200, {"name": "projects/sbx/locations/us/apps/app-1", "displayName": f"[CI] PR-3-{'c' * 40}-gecx-eval-tester"}
        return _fetch

    errs = verify_ces_runs(verdict_ces, "sbx", "ci-eval@sbx.iam.gserviceaccount.com", "tok", fetch_for(errored_run))
    assert any("errored case" in e for e in errs)
    assert verify_ces_runs(verdict_ces, "sbx", "ci-eval@sbx.iam.gserviceaccount.com", "tok", fetch_for(passed_run)) == []
    errs_partial = verify_ces_runs(verdict_ces, "sbx", "ci-eval@sbx.iam.gserviceaccount.com", "tok", fetch_for(partial_run))
    assert any("passed 1 of 2" in e for e in errs_partial)


@pytest.mark.regression("Q04-A-F4")
def test_q04_a_f4_gke_bootstrap_rbac_denials_counted_separately_but_scion_namespace_flagged(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Locks Q04-A-F4: GKE-managed bootstrap RBAC denials (status code 7) never block INV-18 and never hide.

    Live Q-04 Agent A S4 cluster creation produced 207 k8s_cluster audit denials from kubelet-nodepool-bootstrap,
    kube-system controllers, and gmp-system. A denial for a scion workload KSA must stay unexpected.
    """
    mod = _load_script("audit_silent_403_q04", "scripts/audit-silent-403.py")

    def k8s_denial(principal: str, method: str) -> dict[str, Any]:
        return {
            "timestamp": "2026-12-03T18:49:43Z", "severity": "WARNING", "resource": {"type": "k8s_cluster"},
            "protoPayload": {"methodName": method, "authenticationInfo": {"principalEmail": principal},
                             "status": {"code": 7, "message": "forbidden"}},
        }

    platform = [
        k8s_denial("kubelet-nodepool-bootstrap", "io.k8s.certificates.v1.certificatesigningrequests.create"),
        k8s_denial("system:serviceaccount:kube-system:replicaset-controller", "io.k8s.core.v1.pods.create"),
        k8s_denial("system:serviceaccount:gmp-system:operator", "io.k8s.admissionregistration.v1.validatingwebhookconfigurations.delete"),
        k8s_denial("system:cluster-autoscaler", "io.k8s.core.v1.pods.create"),
    ]
    workload = k8s_denial("system:serviceaccount:scion:scion-hub", "io.k8s.core.v1.serviceaccounts.list")
    assert all(mod.is_gke_platform_denial(e) for e in platform)
    assert not mod.is_gke_platform_denial(workload)
    assert not mod.is_gke_platform_denial({**platform[0], "resource": {"type": "audited_resource"}})
    findings = mod.classify_log_entries([*platform, workload])
    assert [f["principal"] for f in findings] == ["system:serviceaccount:scion:scion-hub"]

    monkeypatch.setattr(mod, "_resolve_token", lambda _: "tok")
    monkeypatch.setattr(mod, "fetch_project_denial_entries", lambda proj, since, tok: platform)
    assert mod.main(["--projects", "demo-hub"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total_gke_platform_denials"] == 4 and report["projects"]["demo-hub"]["gke_platform_denials"] == 4
    monkeypatch.setattr(mod, "fetch_project_denial_entries", lambda proj, since, tok: [*platform, workload])
    assert mod.main(["--projects", "demo-hub"]) == 1
    assert json.loads(capsys.readouterr().out)["total_unexpected_denials"] == 1


@pytest.mark.regression("Q09-F2")
def test_q09_f2_gke_cluster_autoscaler_bootstrap_denial_classified_as_gke_platform() -> None:
    """Locks Q09-F2: GKE 1.36+ system:cluster-autoscaler bootstrap denials classify as gke_platform_denials, not unexpected."""
    mod = _load_script("audit_silent_403_q09", "scripts/audit-silent-403.py")
    entry = {
        "timestamp": "2026-12-14T14:26:57Z",
        "resource": {"type": "k8s_cluster"},
        "protoPayload": {
            "methodName": "io.k8s.core.v1.pods.create",
            "authenticationInfo": {"principalEmail": "system:cluster-autoscaler"},
            "status": {"code": 7, "message": "serviceaccount container-watcher-pod-reader not found"},
        },
    }
    assert mod.is_gke_platform_denial(entry)
    assert mod.classify_log_entries([entry]) == []


@pytest.mark.regression("ADR005-REDESIGN")
def test_adr005_redesign_probes_p1_p2_p4_h4_m6_l1_l2_and_h5_packaging_parity(tmp_path: pathlib.Path) -> None:
    """Locks Opus adversarial probes P1/P2/P4 plus H4, M6, L1, L2, and H5 packaging-derived NON_RUNTIME parity."""
    mod = _load_script("ci_verdict_checks_adr005", "core-gcp-fde/scripts/ci_verdict_checks.py")
    sha_a = "1" * 40
    sha_b = "2" * 40

    # P1: approve-then-swap blocked when APPROVED review commit_id != head_sha.
    def fake_gh_p1(url: str, _tok: str) -> Any:
        if "/events" in url:
            return [{"event": "labeled", "label": {"name": "eval-change-approved"}, "actor": {"login": "lead-eng", "type": "User"}}]
        if "/reviews" in url:
            return [{"state": "APPROVED", "commit_id": sha_a, "user": {"login": "lead-eng", "type": "User"}}]
        if "/collaborators/lead-eng/permission" in url:
            return {"permission": "maintain"}
        return {}

    ok_a, _ = mod.verify_label_provenance(
        label="eval-change-approved", repo="acme/app", pr_num="9", pr_author="dev-a", token="ghs_tok", head_sha=sha_a, fetch_fn=fake_gh_p1
    )
    ok_b, msg_b = mod.verify_label_provenance(
        label="eval-change-approved", repo="acme/app", pr_num="9", pr_author="dev-a", token="ghs_tok", head_sha=sha_b, fetch_fn=fake_gh_p1
    )
    assert ok_a is True
    assert ok_b is False and "SHA-bound" in msg_b

    # verify-review directly binds to head_sha and rejects stale or self-authored approvals.
    assert mod.verify_sha_approval(repo="acme/app", pr_num="9", head_sha=sha_a, pr_author="dev-a", token="ghs_tok", fetch_fn=fake_gh_p1)[0] is True
    assert mod.verify_sha_approval(repo="acme/app", pr_num="9", head_sha=sha_b, pr_author="dev-a", token="ghs_tok", fetch_fn=fake_gh_p1)[0] is False

    # P2: break-glass label unconditionally refuses --allow-same-author-admin.
    ok_bg, msg_bg = mod.verify_label_provenance(
        label="no-verdict-approved", repo="acme/app", pr_num="9", pr_author="solo-admin", token="ghs_tok",
        allow_same_author_admin=True, fetch_fn=fake_gh_p1,
    )
    assert ok_bg is False and "refuses --allow-same-author-admin" in msg_bg

    # L1: >30 pages (3,000 events) fails closed instead of silently trusting truncated history.
    def fake_gh_huge(url: str, _tok: str) -> Any:
        if "/events" in url:
            return [{"event": "commented", "actor": {"login": "bot[bot]", "type": "Bot"}}] * 100
        return {}

    ok_trunc, msg_trunc = mod.verify_label_provenance(
        label="eval-change-approved", repo="acme/app", pr_num="9", pr_author="dev-a", token="ghs_tok", fetch_fn=fake_gh_huge
    )
    assert ok_trunc is False and "exceeded 3000 events" in msg_trunc

    # L2: scan_pii allows RFC 2606 synthetic domains while still catching real emails.
    pii_dir = tmp_path / "pii-evals"
    pii_dir.mkdir()
    (pii_dir / "synthetic.json").write_text('{"email": "user@example.com", "alt": "qa@tenant.test"}\n', encoding="utf-8")
    assert mod.scan_pii([pii_dir]) == []
    (pii_dir / "real.json").write_text('{"email": "real.person@acme-corp.io"}\n', encoding="utf-8")  # sanitizer: allow-negative-test
    assert len(mod.scan_pii([pii_dir])) == 1

    # M6: check_duplicate_eval_names rejects duplicate displayName shadowing and hidden app_dir/evaluations/.
    m6_evals = tmp_path / "m6-evals"
    (m6_evals / "goldens").mkdir(parents=True)
    (m6_evals / "goldens" / "base.yaml").write_text("displayName: Checkout Flow\n", encoding="utf-8")
    (m6_evals / "goldens" / "shadow.yaml").write_text("displayName: checkout flow\n", encoding="utf-8")
    m6_app = tmp_path / "cxas_app" / "Demo"
    (m6_app / "evaluations").mkdir(parents=True)
    (m6_app / "evaluations" / "hidden.yaml").write_text("displayName: Hidden\n", encoding="utf-8")
    m6_errs = mod.check_duplicate_eval_names(m6_evals, app_dir=m6_app)
    assert any("Duplicate evaluation name" in e for e in m6_errs)
    assert any("Disallowed hidden evaluations directory" in e for e in m6_errs)

    # P4 + H4: short sha7 prefix rejected (40-char required) and CES cherry-picking unclaimed failed runs rejected.
    verdict_ces = {
        "pack": "gecx", "pr_number": 7, "commit_sha": sha_a,
        "ephemeral_app_name": "projects/sbx/locations/us/apps/app-7",
        "evaluation_run_ids": ["projects/sbx/locations/us/apps/app-7/evaluationRuns/r-pass"],
        "expected_evaluator_sa": "eval@sbx.iam.gserviceaccount.com",
    }

    def fake_ces_cherrypick(url: str, _tok: str, _proj: str) -> tuple[int, dict[str, Any]]:
        if url.endswith("/evaluationRuns"):
            return 200, {
                "evaluationRuns": [
                    {"name": "projects/sbx/locations/us/apps/app-7/evaluationRuns/r-pass", "state": "SUCCEEDED", "progress": {"totalCount": 1, "failedCount": 0, "passedCount": 1}, "initiatedBy": "eval@sbx.iam.gserviceaccount.com"},
                    {"name": "projects/sbx/locations/us/apps/app-7/evaluationRuns/r-fail", "state": "SUCCEEDED", "progress": {"totalCount": 1, "failedCount": 1, "passedCount": 0}, "initiatedBy": "eval@sbx.iam.gserviceaccount.com"},
                ]
            }
        return 200, {"name": "projects/sbx/locations/us/apps/app-7", "displayName": f"[CI] PR-7-{sha_a}-ci"}

    cp_errs = verify_ces_runs(verdict_ces, "sbx", "eval@sbx.iam.gserviceaccount.com", "tok", fake_ces_cherrypick)
    assert any("unclaimed evaluationRun" in e for e in cp_errs)
    assert any("failed case" in e for e in cp_errs)

    # H5 + N9: Packaging-derived NON_RUNTIME parity — every excluded ADK path is anchored top-level in .gcloudignore and absent from Dockerfile.
    gcloudignore_lines = {
        ln.strip() for ln in (REPO_ROOT / "packs/adk/repo-scaffold/.gcloudignore").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    }
    adk_df = (REPO_ROOT / "packs/adk/repo-scaffold/Dockerfile").read_text(encoding="utf-8")
    for non_rt_entry in ("README.md", "CHANGELOG.md", "LICENSE", "NOTICE", "docs/", "skills/", "knowledge-plane/", "AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        assert f"/{non_rt_entry}" in gcloudignore_lines, f"Missing anchored /{non_rt_entry} in packs/adk/.gcloudignore"
        assert non_rt_entry not in gcloudignore_lines, f"Unanchored {non_rt_entry} in packs/adk/.gcloudignore risks excluding app/{non_rt_entry} (N9)"
        assert non_rt_entry.rstrip("/") not in adk_df, f"NON_RUNTIME entry {non_rt_entry} must not be COPY'd in ADK Dockerfile"
    for wf_rel in (
        "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml",
        "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml",
        "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml",
    ):
        wf_txt = (REPO_ROOT / wf_rel).read_text(encoding="utf-8")
        non_rt_line = next(ln for ln in wf_txt.splitlines() if "NON_RUNTIME=" in ln)
        for must_trigger_ci in ("CODEOWNERS", ".gitignore", ".gcloudignore", "factory.yaml"):
            assert must_trigger_ci not in non_rt_line, (wf_rel, must_trigger_ci)


@pytest.mark.regression("ADR005-R2-HARDENING")
def test_adr005_r2_host_python_isolation_wif_triggers_role_name_and_workflow_guards(tmp_path: pathlib.Path) -> None:
    """Locks Round 2 fixes N1, N2/N11, N5, N6, N9, N12, N13, N14, N15, and N17."""
    import re
    mod = _load_script("ci_verdict_checks_r2", "core-gcp-fde/scripts/ci_verdict_checks.py")

    # N1: read-e2e-flag parses commands.e2e safely and zero host-side python3 calls omit -I across all 3 pack workflows.
    assert mod.read_e2e_flag("commands:\n  e2e: pytest e2e/\n") == "true"
    assert mod.read_e2e_flag("commands:\n  test: pytest\n") == "false"
    with pytest.raises(ValueError, match="CR or LF"):
        mod.read_allowed_surfaces("not_verifiable_in_sandbox:\n  - \"ok\\nBASH_ENV=evil\"\n")

    for wf_rel in (
        "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml",
        "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml",
        "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml",
    ):
        wf_txt = (REPO_ROOT / wf_rel).read_text(encoding="utf-8")
        # N2/N11: pull_request_review and unlabeled must stay absent so Stage 01 WIF event_name=='pull_request' never fails.
        assert "pull_request_review" not in wf_txt, wf_rel
        assert "unlabeled" not in wf_txt, wf_rel
        # N1: every host-side python3 command invocation (excluding container /opt/... and quoted string literals) must pass -I.
        for lineno, line in enumerate(wf_txt.splitlines(), 1):
            if "/opt/" in line or line.lstrip().startswith("#"):
                continue
            if not re.search(r'(?<!["\'])\bpython3\b(?!["\'])', line):
                continue
            assert re.search(r"python3\s+-I\b", line), f"Unisolated host python3 without -I at {wf_rel}:{lineno}: {line.strip()}"

    # N5 + N6 + N9 + PR3-05: ADK workflow protects added evals/*config*.json, passes read-only host default_eval_config.yaml + --no-repo-legacy-eval-config, finds nested tests, gates docs/skills on BASE .gcloudignore.
    adk_wf = (REPO_ROOT / "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml").read_text(encoding="utf-8")
    assert "[^/]*config[^/]*\\.json$" in adk_wf
    assert "--eval-config /trusted-eval/native/default_eval_config.yaml" in adk_wf
    assert "--no-repo-legacy-eval-config" in adk_wf
    assert "find tests -type f -name 'test_*.py'" in adk_wf
    assert "PR removed all unit tests under tests/" in adk_wf
    assert 'BASE_GI="$(git show "${BASE_SHA}:.gcloudignore"' in adk_wf

    # N14 + N15 + N17: GECX workflow validates CR/LF, copies added evals via git show after mode check, and warns on fallback.
    gecx_wf = (REPO_ROOT / "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml").read_text(encoding="utf-8")
    assert 'cp "$added_file"' not in gecx_wf
    assert 'git show "${PR_HEAD_SHA}:${added_file}"' in gecx_wf
    assert "Refusing non-regular git object" in gecx_wf
    assert "Disallowed CR/LF characters in gecx-config.json" in gecx_wf
    assert "::warning::vars.GECX_DEPLOYER_SA_EMAIL is unset" in gecx_wf

    # N12: GitHub collaborator API returns legacy permission='write' + role_name='maintain' for maintainers.
    sha = "a" * 40
    def fake_maintain_gh(url: str, _tok: str) -> Any:
        if "/reviews" in url:
            return [{"state": "APPROVED", "commit_id": sha, "user": {"login": "repo-maint", "type": "User"}}]
        if "/events" in url:
            return [{"event": "labeled", "label": {"name": "eval-change-approved"}, "actor": {"login": "repo-maint", "type": "User"}}]
        if "/collaborators/repo-maint/permission" in url:
            return {"permission": "write", "role_name": "maintain"}
        return {}

    assert mod.verify_sha_approval(repo="acme/app", pr_num="3", head_sha=sha, pr_author="dev-a", token="tok", fetch_fn=fake_maintain_gh)[0] is True
    assert mod.verify_label_provenance(
        label="eval-change-approved", repo="acme/app", pr_num="3", pr_author="dev-a", token="tok", head_sha=sha, fetch_fn=fake_maintain_gh
    )[0] is True

    # N13: check_duplicate_eval_names catches duplicate evaluationName keys.
    n13_dir = tmp_path / "n13-evals"
    (n13_dir / "goldens").mkdir(parents=True)
    (n13_dir / "goldens" / "a.yaml").write_text("evaluationName: Refund Flow\n", encoding="utf-8")
    (n13_dir / "goldens" / "b.yaml").write_text("evaluation_name: refund flow\n", encoding="utf-8")
    n13_errs = mod.check_duplicate_eval_names(n13_dir)
    assert any("Duplicate evaluation name" in e for e in n13_errs)


@pytest.mark.regression("Q10-F01")
def test_normative_skills_and_templates_forbid_sha7_binding() -> None:
    """Rejects legacy sha7 references in normative skills and templates so Janitor and Verdict full-SHA checks agree."""
    roots = [
        REPO_ROOT / "core-gcp-fde" / "skills",
        *(REPO_ROOT / "packs").glob("*/skills"),
        *(REPO_ROOT / "packs").glob("*/templates"),
    ]
    hits: list[str] = []
    for root in roots:
        if not root.is_dir():
            continue
        for md in sorted(root.rglob("*.md")):
            if "sha7" in md.read_text(encoding="utf-8"):
                hits.append(str(md.relative_to(REPO_ROOT)))
    assert hits == [], f"Found legacy sha7 reference in normative instruction files: {hits}"


@pytest.mark.regression("Q10-GA8")
def test_gecx_gate_evaluate_rest_runs_matches_verdict_checker_strictness() -> None:
    """Rejects zero-pass, missing/mismatched initiatedBy, STATE_UNSPECIFIED, and empty-case CES runs."""
    sa = "ci-eval@sbx.iam.gserviceaccount.com"
    base = {
        "name": "projects/sbx/locations/us/apps/a1/evaluationRuns/r1",
        "state": "COMPLETED",
        "progress": {"totalCount": 1, "completedCount": 1, "passedCount": 1},
        "initiatedBy": f"serviceAccount:{sa}",
    }
    ok, names, reasons = evaluate_rest_runs([base], sa)
    assert ok is True and names == [base["name"]] and reasons == []

    zero_pass = {**base, "progress": {"totalCount": 1, "completedCount": 1, "passedCount": 0}}
    ok_zp, _, r_zp = evaluate_rest_runs([zero_pass], sa)
    assert ok_zp is False and any("passed 0 of 1" in r for r in r_zp)

    no_init = {k: v for k, v in base.items() if k != "initiatedBy"}
    ok_ni, _, r_ni = evaluate_rest_runs([no_init], sa)
    assert ok_ni is False and any("MISSING" in r for r in r_ni)

    bad_init = {**base, "initiatedBy": f"evil-{sa}"}
    ok_bi, _, r_bi = evaluate_rest_runs([bad_init], sa)
    assert ok_bi is False and any("does not match" in r for r in r_bi)

    unspec = {**base, "state": "STATE_UNSPECIFIED"}
    ok_us, _, r_us = evaluate_rest_runs([unspec], sa)
    assert ok_us is False and any("non-passing state" in r for r in r_us)

    # Second run with 0 cases must fail even when first run had 1 passing case.
    empty_second = {**base, "name": "projects/sbx/locations/us/apps/a1/evaluationRuns/r2", "progress": {"totalCount": 0}}
    ok_es, _, r_es = evaluate_rest_runs([base, empty_second], sa)
    assert ok_es is False and any("r2" in r and "0 total test cases" in r for r in r_es)

    # Confirm workflows print canonical verdict key (never verdict_level) and gate --keep-app-for-ci on JANITOR_SA.
    gw = (REPO_ROOT / "packs" / "gecx" / "repo-scaffold" / ".github" / "workflows" / "gecx-verdict-gate.yml").read_text(encoding="utf-8")
    aw = (REPO_ROOT / "packs" / "adk" / "repo-scaffold" / ".github" / "workflows" / "adk-verdict-gate.yml").read_text(encoding="utf-8")
    assert 'if [[ -n "${JANITOR_SA:-}" ]]' in gw and "--keep-app-for-ci" in gw
    assert "GECX_CI_VERDICT_SUMMARY=" in gw and "verdict_level" not in gw
    assert "ADK_CI_VERDICT_SUMMARY=" in aw and "L2_GOOGLE_ADK_VERSION=" in aw and "verdict_level" not in aw


@pytest.mark.regression("Q10-GA8")
def test_gecx_gate_main_excludes_stale_apps_propagates_run_rc_and_runs_shallow(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Proves gecx_sandbox_gate excludes pre-existing apps on re-run, fails on cxas run rc!=0, reads .yml, and passes shallow --help."""
    import os
    import shutil
    import tempfile
    import types

    from packs.gecx.scripts import gecx_sandbox_gate as gate

    # Shallow-directory probe matching /opt/gecx-factory/scripts/gecx_sandbox_gate.py (len(parents) <= 3, AGENTS.md).
    shallow = pathlib.Path(tempfile.mkdtemp(prefix="gxg-", dir="/tmp"))
    try:
        script_copy = shallow / "gecx_sandbox_gate.py"
        shutil.copy2(REPO_ROOT / "packs" / "gecx" / "scripts" / "gecx_sandbox_gate.py", script_copy)
        env_min = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": str(REPO_ROOT)}
        help_proc = subprocess.run([sys.executable, str(script_copy), "--help"], env=env_min, capture_output=True, text=True, check=False)
        assert help_proc.returncode == 0, help_proc.stderr
    finally:
        shutil.rmtree(shallow, ignore_errors=True)

    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "evals" / "goldens").mkdir(parents=True)
    (repo / "evals" / "goldens" / "smoke.yml").write_text("name: smoke\n", encoding="utf-8")
    out_ok = tmp_path / "verdict_ok.json"
    sha = "a" * 40
    sa = "fac-eval@sbx.iam.gserviceaccount.com"
    monkeypatch.setattr(gate, "_new_run_tag", lambda: "11223344")
    dn = f"[CI] PR-4-{sha}-ci-11223344"
    stale_app = "projects/sbx/locations/us/apps/stale"
    fresh_app = "projects/sbx/locations/us/apps/fresh"
    run_name = f"{fresh_app}/evaluationRuns/r1"

    monkeypatch.setenv("GECX_DEPLOYER_OAUTH_TOKEN", "tok-dep")
    monkeypatch.setenv("GECX_EVALUATOR_OAUTH_TOKEN", "tok-eval")

    def _run_case(run_rc: int, out_path: pathlib.Path) -> tuple[int, list[list[str]], str]:
        calls: list[list[str]] = []
        list_idx = {"apps": 0}

        def fake_run(cmd: list[str], env: dict[str, str], cwd: pathlib.Path) -> types.SimpleNamespace:
            calls.append(list(cmd))
            if "run" in cmd and "--eval-type" in cmd:
                return types.SimpleNamespace(returncode=run_rc, stdout="", stderr="")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        def fake_list(base_url: str, key: str, token: str, quota_project: str) -> tuple[bool, list[dict[str, object]]]:
            if key == "apps":
                list_idx["apps"] += 1
                if list_idx["apps"] == 1:
                    return True, [{"name": stale_app, "displayName": dn, "createTime": "2026-12-19T00:00:00Z"}]
                return True, [
                    {"name": stale_app, "displayName": dn, "createTime": "2026-12-19T00:00:00Z"},
                    {"name": fresh_app, "displayName": dn, "createTime": "2026-12-19T00:05:00Z"},
                ]
            return True, [{
                "name": run_name,
                "state": "COMPLETED",
                "progress": {"totalCount": 1, "completedCount": 1, "passedCount": 1},
                "initiatedBy": f"serviceAccount:{sa}",
            }]

        monkeypatch.setattr(gate, "run_cli", fake_run)
        monkeypatch.setattr(gate, "_ces_list_paginated", fake_list)
        rc = gate.main([
            "--repo-dir", str(repo), "--app-rel-dir", "app", "--evals-dir", str(repo / "evals"),
            "--pr-number", "4", "--commit-sha", sha, "--sandbox-project", "sbx", "--location", "us",
            "--agent-name", "ci", "--mode", "sandbox-live", "--keep-app-for-ci",
            "--expected-evaluator-sa", sa, "--verdict-out", str(out_path),
        ])
        captured = capsys.readouterr()
        return rc, calls, captured.out + captured.err

    rc_ok, calls_ok, out_txt = _run_case(0, out_ok)
    assert rc_ok == 0, out_txt
    payload_ok = json.loads(out_ok.read_text(encoding="utf-8"))
    assert payload_ok["ephemeral_app_name"] == fresh_app
    assert payload_ok["verdict"] == "live-gcp-verified"
    assert any(any(arg.endswith("smoke.yml") for arg in c) and fresh_app in c for c in calls_ok)
    assert not any("delete" in c for c in calls_ok)
    assert "GECX_EVAL_SUMMARY=" in out_txt

    out_fail = tmp_path / "verdict_fail.json"
    rc_fail, calls_fail, fail_txt = _run_case(2, out_fail)
    assert rc_fail == 1
    assert "non-zero status 2" in fail_txt
    assert json.loads(out_fail.read_text(encoding="utf-8"))["verdict"] == "verifier-failed"
    assert any("delete" in c and fresh_app in c for c in calls_fail)


@pytest.mark.regression("Q10-F2")
@pytest.mark.regression("Q10-F3")
@pytest.mark.regression("Q10-F4")
def test_q10_f2_f3_f4_gecx_gate_redacted_tail_partial_cleanup_and_running_poll(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Locks Q10-F2 (redacted tail), Q10-F3 (partial push cleanup), and Q10-F4 (bounded RUNNING poll)."""
    import types

    from packs.gecx.scripts import gecx_sandbox_gate as gate

    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "evals").mkdir(parents=True)
    sha = "b" * 40
    sa = "eval@sbx.iam.gserviceaccount.com"
    monkeypatch.setattr(gate, "_new_run_tag", lambda: "deadbeef")
    dn = f"[CI] PR-7-{sha}-ci-deadbeef"
    secret_dep = "ya" + "29.synthetic-deployer-secret-token"
    secret_eval = "ya" + "29.synthetic-evaluator-secret-token"
    monkeypatch.setenv("GECX_DEPLOYER_OAUTH_TOKEN", secret_dep)
    monkeypatch.setenv("GECX_EVALUATOR_OAUTH_TOKEN", secret_eval)
    monkeypatch.setattr(gate.time, "sleep", lambda _s: None)

    # C-07: wrapped secret across newline, duplicate/mixed unwrapped+wrapped secret, and combined stderr + stdout.
    wrapped = secret_dep[:16] + "\n" + secret_dep[16:]
    assert gate._cli_diagnostic_tail("real stdout failure", f"warn: {wrapped}", secrets=(secret_dep,)) == "[REDACTED_WRAPPED_SECRET]"
    assert gate._cli_diagnostic_tail(f"first {secret_dep}", f"second {wrapped}", secrets=(secret_dep,)) == "[REDACTED_WRAPPED_SECRET]"
    assert "[REDACTED]" in gate._cli_diagnostic_tail("", f"ok detail {secret_dep}", secrets=(secret_dep, secret_dep))
    combo = gate._cli_diagnostic_tail("real stdout failure", "DeprecationWarning: minor", secrets=(secret_dep,))
    assert "real stdout failure" in combo and "DeprecationWarning" in combo

    # C3: pagination capped at 20 pages with nextPageToken remaining returns False (incomplete).
    monkeypatch.setattr(gate, "ces_rest_get", lambda _u, _t, _q: (200, {"apps": [], "nextPageToken": "more"}))
    assert gate._ces_list_paginated("https://ces.example/apps", "apps", "tok", "sbx") == (False, [])

    # Case 1 (Q10-F2 + Q10-F3 + C3): cxas push fails; deletes ONLY exact unique run app, leaving concurrent run intact.
    partial_app = "projects/sbx/locations/us/apps/partial-1"
    concurrent_app = "projects/sbx/locations/us/apps/other-run"
    pre_app = "projects/sbx/locations/us/apps/pre-1"
    calls_p: list[list[str]] = []
    app_list_calls = {"n": 0}

    def fake_run_fail(cmd: list[str], env: dict[str, str], cwd: pathlib.Path) -> types.SimpleNamespace:
        calls_p.append(list(cmd))
        if "push" in cmd:
            return types.SimpleNamespace(returncode=1, stdout="", stderr=f"system tool rejected with token {secret_dep}")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def fake_list_partial(base_url: str, key: str, token: str, quota_project: str) -> tuple[bool, list[dict[str, object]]]:
        app_list_calls["n"] += 1
        if app_list_calls["n"] == 1:
            return True, [{"name": pre_app, "displayName": dn, "createTime": "2026-12-19T00:00:00Z"}]
        return True, [
            {"name": pre_app, "displayName": dn, "createTime": "2026-12-19T00:00:00Z"},
            {"name": partial_app, "displayName": dn, "createTime": "2026-12-19T00:01:00Z"},
            {"name": concurrent_app, "displayName": f"[CI] PR-7-{sha}-ci-cafebabe", "createTime": "2026-12-19T00:01:01Z"},
        ]

    monkeypatch.setattr(gate, "run_cli", fake_run_fail)
    monkeypatch.setattr(gate, "_ces_list_paginated", fake_list_partial)
    rc1 = gate.main([
        "--repo-dir", str(repo), "--app-rel-dir", "app", "--pr-number", "7", "--commit-sha", sha,
        "--sandbox-project", "sbx", "--agent-name", "ci", "--mode", "sandbox-live",
        "--expected-evaluator-sa", sa, "--verdict-out", str(tmp_path / "v1.json"),
    ])
    err1 = capsys.readouterr().err
    assert rc1 == 1
    assert "system tool rejected" in err1
    assert secret_dep not in err1 and "[REDACTED]" in err1
    assert any("delete" in c and partial_app in c for c in calls_p)
    assert not any("delete" in c and pre_app in c for c in calls_p)
    assert not any("delete" in c and concurrent_app in c for c in calls_p)

    # Case 1b (C3 + C-08): TimeoutExpired on push still triggers exact cleanup; ambiguous 2-app exact match skips deletion.
    calls_t: list[list[str]] = []
    app_list_calls["n"] = 0

    def fake_run_timeout(cmd: list[str], env: dict[str, str], cwd: pathlib.Path) -> types.SimpleNamespace:
        calls_t.append(list(cmd))
        if "push" in cmd:
            raise subprocess.TimeoutExpired(cmd, timeout=300, output="", stderr="timed out")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def fake_list_ambiguous(base_url: str, key: str, token: str, quota_project: str) -> tuple[bool, list[dict[str, object]]]:
        app_list_calls["n"] += 1
        if app_list_calls["n"] == 1:
            return True, []
        return True, [{"name": "apps/a1", "displayName": dn}, {"name": "apps/a2", "displayName": dn}]

    monkeypatch.setattr(gate, "run_cli", fake_run_timeout)
    monkeypatch.setattr(gate, "_ces_list_paginated", fake_list_ambiguous)
    rc_t = gate.main([
        "--repo-dir", str(repo), "--app-rel-dir", "app", "--pr-number", "7", "--commit-sha", sha,
        "--sandbox-project", "sbx", "--agent-name", "ci", "--mode", "sandbox-live",
        "--expected-evaluator-sa", sa, "--verdict-out", str(tmp_path / "vt.json"),
    ])
    err_t = capsys.readouterr().err
    assert rc_t == 1 and "skipping ambiguous cleanup" in err_t
    assert not any("delete" in c for c in calls_t)

    # Case 2 (Q10-F4): evaluationRuns reports RUNNING first, then COMPLETED on the next poll.
    ok_app = "projects/sbx/locations/us/apps/ok-1"
    poll_state = {"apps": 0, "runs": 0}
    monkeypatch.setattr(gate, "run_cli", lambda cmd, env, cwd: types.SimpleNamespace(returncode=0, stdout="", stderr=""))

    def fake_list_poll(base_url: str, key: str, token: str, quota_project: str) -> tuple[bool, list[dict[str, object]]]:
        if key == "apps":
            poll_state["apps"] += 1
            return (True, []) if poll_state["apps"] == 1 else (True, [{"name": ok_app, "displayName": dn}])
        poll_state["runs"] += 1
        st = "RUNNING" if poll_state["runs"] == 1 else "COMPLETED"
        return True, [{
            "name": f"{ok_app}/evaluationRuns/r1",
            "state": st,
            "progress": {"totalCount": 1, "completedCount": 1 if st == "COMPLETED" else 0, "passedCount": 1 if st == "COMPLETED" else 0},
            "initiatedBy": f"serviceAccount:{sa}",
        }]

    monkeypatch.setattr(gate, "_ces_list_paginated", fake_list_poll)
    rc2 = gate.main([
        "--repo-dir", str(repo), "--app-rel-dir", "app", "--pr-number", "7", "--commit-sha", sha,
        "--sandbox-project", "sbx", "--agent-name", "ci", "--mode", "sandbox-live",
        "--expected-evaluator-sa", sa, "--verdict-out", str(tmp_path / "v2.json"),
    ])
    capsys.readouterr()
    assert rc2 == 0 and poll_state["runs"] == 2
    assert json.loads((tmp_path / "v2.json").read_text(encoding="utf-8"))["verdict"] == "live-gcp-verified"


@pytest.mark.regression("Q10-F8")
def test_q10_f8_audit_silent_403_captures_scion_request_log_403_and_stays_fail_closed() -> None:
    """Locks Q10-F8: audit-silent-403 queries and classifies scion_request_log HTTP 403 entries without dropping query strings or scope."""
    import io

    mod = _load_script("audit_silent_403_q10", "scripts/audit-silent-403.py")
    captured_filter: list[str] = []

    def fake_open(req: Any, timeout: int = 30) -> Any:
        body = json.loads(req.data.decode("utf-8"))
        captured_filter.append(body["filter"])
        return io.BytesIO(b'{"entries": []}')

    mod.fetch_project_denial_entries("demo-hub", "2026-12-19T00:00:00Z", "tok", opener=fake_open)
    assert 'scion_request_log' in captured_filter[0] and 'httpRequest.status = 403' in captured_filter[0]

    entry_403 = {
        "timestamp": "2026-12-19T17:51:19Z",
        "severity": "WARNING",
        "logName": "projects/demo-hub/logs/scion_request_log",
        "resource": {"type": "gce_instance"},
        "httpRequest": {
            "requestMethod": "POST",
            "requestUrl": "/api/v1/projects/p1/agents?token=should-strip",
            "status": 403,
            "userAgent": "scion-client/1.0",
        },
    }
    entry_text = {**entry_403, "textPayload": "POST /api/v1/projects/p1/agents?view=fixture 403"}
    entry_json = {**entry_403, "jsonPayload": {"message": "POST /api/v1/projects/p1/agents?view=fixture"}}
    entry_ua = {**entry_403, "httpRequest": {**entry_403["httpRequest"], "requestUrl": "/api/v1/projects/p1/agents#frag-secret", "userAgent": "curl?leak=1"}}
    entry_200 = {**entry_403, "httpRequest": {**entry_403["httpRequest"], "status": 200}}
    findings = mod.classify_log_entries([entry_403, entry_text, entry_json, entry_ua, entry_200])
    assert len(findings) == 4
    for item in findings:
        assert "httpRequest.status=403" in item["matched_patterns"]
        assert "should-strip" not in item["message"] and "view=fixture" not in item["message"]
        assert "frag-secret" not in item["message"] and "leak=1" not in item["message"]
        assert item["principal"] is None
    in_scope, other = mod.split_scoped_principals(findings, ("fac-",))
    assert len(in_scope) == 4 and other == []

