"""Tests for packs/generic: Release Kit composition, generic_sandbox_gate, 3-tier deploy_target, and live verdict."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

import pytest
import yaml

from packs.generic.scripts import generic_sandbox_gate
from scripts.lib.doctor import run_doctor
from scripts.lib.io_utils import sha256_tree
from scripts.lib.kaizen_usage import collect_tokenomics_usage
from scripts.lib.onboard_scanner import scan_repository_facts
from scripts.lib.release_kit import build_release_kit
from scripts.lib.schema_validator import validate_against_schema
from scripts.lib.verdict_checker import verify_verdict
from scripts.lib.verdict_checker import verify_adk_live
from tests.helpers.paths import REPO_ROOT

GENERIC_GATE = REPO_ROOT / "packs/generic/scripts/generic_sandbox_gate.py"
VERDICT_SCHEMA = REPO_ROOT / "schemas/verdict.schema.json"
FACTORY_SCHEMA = REPO_ROOT / "schemas/factory.schema.json"


def _load_module(name: str, rel_path: str):
    """Loads a standalone script module by repository-relative path for direct unit testing."""
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_generic_pack_release_kit_and_template_composition(tmp_path: pathlib.Path) -> None:
    """Confirms packs/generic builds a 15-template sw-* offline Release Kit with grill-questions and gate."""
    out_dir = tmp_path / "generic-kit"
    manifest = build_release_kit(REPO_ROOT, REPO_ROOT / "packs/generic", out_dir)

    from scripts.lib.onboard_roles import default_pack_version

    assert manifest["pack"] == "generic"
    assert manifest["pack_prefix"] == "sw"
    assert manifest["pack_version"] == default_pack_version("generic")
    assert manifest["external_uris_remaining"] == 0
    assert "generic-runtime" in manifest["images"]
    assert set(manifest["harness_configs"]) == {"sw-claude-vertex", "sw-antigravity-vertex"}
    assert len(manifest["templates"]) == 15
    assert len(manifest["skills"]) == 13
    assert "spec-driven-development" not in {s["name"] for s in manifest["skills"]}
    assert (out_dir / "core-gcp-fde" / "data" / "grill-questions.yaml").is_file()
    assert (out_dir / "packs" / "generic" / "scripts" / "generic_sandbox_gate.py").is_file()

    coord_agents = (out_dir / "templates" / "sw-coordinator" / "agents.md").read_text(encoding="utf-8")
    assert "`sw-*`" in coord_agents
    assert "wave-1.yaml" in coord_agents
    assert "factory_onboard.py validate" in coord_agents


def test_generic_sandbox_gate_l1_and_l2_honesty(tmp_path: pathlib.Path) -> None:
    """Confirms generic_sandbox_gate.py executes L1 commands, skips L2 on deploy_target=none, and blocks placeholder lint."""
    repo = tmp_path / "gate-repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_smoke.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump({
            "slug": "gate-repo", "pack": "generic", "deploy_target": "none",
            "commands": {"build": "", "lint": f"{sys.executable} -m py_compile tests/test_smoke.py", "test": f"{sys.executable} -m pytest -q", "e2e": ""},
            "not_verifiable_in_sandbox": ["private-erp"],
        }),
        encoding="utf-8",
    )

    l1 = subprocess.run([sys.executable, str(GENERIC_GATE), "--repo", str(repo), "--level", "1"], capture_output=True, text=True, check=False)
    assert l1.returncode == 0, l1.stdout + l1.stderr
    assert json.loads(l1.stdout)["status"] == "passed"

    l2 = subprocess.run([sys.executable, str(GENERIC_GATE), "--repo", str(repo), "--level", "2"], capture_output=True, text=True, check=False)
    assert l2.returncode == 0, l2.stdout + l2.stderr
    assert json.loads(l2.stdout)["status"] == "skipped"

    (repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump({"slug": "gate-repo", "deploy_target": "none", "commands": {"lint": "echo 'configure lint command'", "test": "pytest -q"}}),
        encoding="utf-8",
    )
    bad = subprocess.run([sys.executable, str(GENERIC_GATE), "--repo", str(repo), "--level", "1"], capture_output=True, text=True, check=False)
    assert bad.returncode == 1


@pytest.mark.regression("ADV-v0.6.0-M4")
def test_m4_m5_h6_generic_gate_env_allowlist_l2_fail_closed_and_janitor(tmp_path: pathlib.Path) -> None:
    """Locks in M4 (L1 env scrub), M5 (L2 fail-closed), and H6 (Cloud Run CI janitor)."""
    gate = _load_module("generic_sandbox_gate_p", "packs/generic/scripts/generic_sandbox_gate.py")
    janitor = _load_module("generic_janitor_p", "packs/generic/scripts/sandbox_janitor.py")

    env = gate.build_l1_offline_env(
        {
            "PATH": "/usr/bin",
            "GOOGLE_OAUTH_ACCESS_TOKEN": "dummy-oauth-token-fixture",
            "CLOUDSDK_AUTH_ACCESS_TOKEN_FILE": "/tmp/tok",
            "GOOGLE_CLOUD_PROJECT": "secret-proj",
            "CLOUDSDK_CONFIG": "/home/user/.config/gcloud",
        },
        tmp_path / "empty-gcloud",
    )
    assert "GOOGLE_OAUTH_ACCESS_TOKEN" not in env
    assert "CLOUDSDK_AUTH_ACCESS_TOKEN_FILE" not in env
    assert "GOOGLE_CLOUD_PROJECT" not in env
    assert env["GCE_METADATA_HOST"] == "127.0.0.1:1"
    assert env["CLOUDSDK_CONFIG"] == str(tmp_path / "empty-gcloud")

    repo = tmp_path / "l2-repo"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump({"slug": "l2-repo", "deploy_target": "cloud-run", "commands": {"lint": "true", "test": "true", "e2e": ""}}),
        encoding="utf-8",
    )
    l2 = gate.run_generic_gate(repo, level=2)
    assert l2["ok"] is False and "commands.e2e is empty" in l2["error"]

    now = dt.datetime(2026, 11, 25, 20, 0, tzinfo=dt.timezone.utc)
    services = [
        {"metadata": {"name": "ci-pr-12-abc", "labels": {"factory_ci": "true"}, "creationTimestamp": "2026-11-25T14:00:00Z"}},
        {"metadata": {"name": "ci-pr-13-fresh", "labels": {"factory_ci": "true"}, "creationTimestamp": "2026-11-25T19:00:00Z"}},
        {"metadata": {"name": "prod-billing-api", "labels": {}, "creationTimestamp": "2026-10-01T00:00:00Z"}},
    ]
    expired = janitor.select_expired_ci_services(services, ttl_hours=4.0, now_utc=now)
    assert [e["name"] for e in expired] == ["ci-pr-12-abc"]


@pytest.mark.regression("HC14-F2")
def test_hc14_f2_generic_gate_prepends_core_venv_when_present(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Locks HC14-F2: build_l1_offline_env keeps /opt/gcp-fde/.venv/bin ahead of system PATH."""
    gate = _load_module("generic_sandbox_gate_hc14_p", "packs/generic/scripts/generic_sandbox_gate.py")
    orig_is_dir = pathlib.Path.is_dir

    def fake_is_dir(self: pathlib.Path) -> bool:
        if str(self) == "/opt/gcp-fde/.venv/bin":
            return True
        return orig_is_dir(self)

    monkeypatch.setattr(pathlib.Path, "is_dir", fake_is_dir)
    env = gate.build_l1_offline_env({"PATH": "/usr/bin:/bin"}, tmp_path)
    assert env["PATH"].startswith("/opt/gcp-fde/.venv/bin:")


def test_generic_gate_process_group_timeout_env_passthrough_and_two_job_verdict_ci(tmp_path: pathlib.Path) -> None:
    """Locks in L1 (killpg timeout), L6 (proxies opt-in), C1-C3/M7 (2-job isolated generic-verdict-gate.yml), and H5 parity."""
    gate = _load_module("generic_gate_wave1_p", "packs/generic/scripts/generic_sandbox_gate.py")

    env = gate.build_l1_offline_env(
        {
            "PATH": "/usr/bin", "HUSKY": "0", "PLAYWRIGHT_BROWSERS_PATH": "/opt/playwright-browsers",
            "HTTP_PROXY": "http://proxy.internal:3128", "SSL_CERT_FILE": "/etc/ssl/corp.pem",
            "JAVA_HOME": "/usr/lib/jvm/java-21", "GITHUB_TOKEN": "ghp_secret", "GOOGLE_CLOUD_PROJECT": "secret-proj",
        },
        tmp_path / "empty-gcloud",
        extra_passthrough=["HTTP_PROXY", "GITHUB_TOKEN", "GOOGLE_CLOUD_PROJECT"],
    )
    assert env["HUSKY"] == "0"
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == "/opt/playwright-browsers"
    assert env["HTTP_PROXY"] == "http://proxy.internal:3128"
    assert env["SSL_CERT_FILE"] == "/etc/ssl/corp.pem"
    assert env["JAVA_HOME"] == "/usr/lib/jvm/java-21"
    assert "GITHUB_TOKEN" not in env and "GOOGLE_CLOUD_PROJECT" not in env

    default_env = gate.build_l1_offline_env({"PATH": "/usr/bin", "HTTP_PROXY": "http://proxy:3128"}, tmp_path / "g2")
    assert "HTTP_PROXY" not in default_env

    repo = tmp_path / "hang-repo"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory/factory.yaml").write_text(
        yaml.safe_dump({
            "slug": "hang-repo", "deploy_target": "none",
            "commands": {"lint": "true", "test": "python3 -c 'import time; print(\"started\", flush=True); time.sleep(5)'"},
            "verification": {"timeout_seconds": 1},
        }),
        encoding="utf-8",
    )
    res = gate.run_generic_gate(repo, level=1)
    assert res["ok"] is False
    test_step = next(s for s in res["steps"] if s["step"] == "test")
    assert test_step["timed_out"] is True and test_step["returncode"] == 124

    dev_repo = tmp_path / "devcontainer-only"
    (dev_repo / ".devcontainer").mkdir(parents=True)
    (dev_repo / ".devcontainer/Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")
    (dev_repo / "docker-compose.yml").write_text("services: {db: {image: postgres:16}}\n", encoding="utf-8")
    assert scan_repository_facts(dev_repo, pack="generic")["suggested_deploy_target"] == "none"

    wf = (REPO_ROOT / "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml").read_text(encoding="utf-8")
    for token in (
        "l1-ci:", "verify-verdict:", "needs: l1-ci", "create_credentials_file: false",
        "--network none", "--base-ref", "--evals-dir evals", "-e EVAL_ACCESS_TOKEN",
        'verify-review --head-sha "$PR_HEAD_SHA"', 'git show "${PR_HEAD_SHA}:${VERDICT_FILE}"', "sandbox_janitor.py",
    ):
        assert token in wf, f"Missing expected C1-C3/M7 guard token: {token}"

    for wf_rel in (
        "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml",
        "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml",
    ):
        assert "/opt/gcp-fde/ci_verdict_checks.py check-ai-bridge" in (REPO_ROOT / wf_rel).read_text(encoding="utf-8")


def test_generic_live_verdict_and_malformed_paths(tmp_path: pathlib.Path) -> None:
    """Confirms verify_verdict supports pack=generic live Cloud Run checks and rejects malformed paths."""
    evals_dir = tmp_path / "evals"
    evals_dir.mkdir()
    (evals_dir / "smoke.json").write_text('{"ok": true}\n', encoding="utf-8")
    tree_hash = sha256_tree(evals_dir)

    verdict_path = tmp_path / "verdict.json"
    svc = "projects/123456789/locations/us-central1/services/ci-pr-7-abc1234"
    payload = {
        "schema_version": "1", "pack": "generic", "pr_number": 7,
        "commit_sha": "abc1234567890abcdef1234567890abcdef12345", "diversity_profile": "cross-model",
        "verdict": "live-gcp-verified", "evals_tree_sha256": tree_hash, "evaluation_run_ids": [],
        "ephemeral_app_name": svc, "expected_evaluator_sa": "eval@my-sbx.iam.gserviceaccount.com",
        "gates_executed": ["l1:build", "l2:live-smoke"], "gates_skipped": [], "not_verifiable_surfaces": [],
        "created_at_utc": "2026-12-01T12:00:00Z",
    }
    verdict_path.write_text(json.dumps(payload), encoding="utf-8")

    def ok_fetch(url: str, token: str, quota_project: str):
        assert url == f"https://run.googleapis.com/v2/{svc}"
        return 200, {
            "name": svc, "uri": "https://ci-pr-7-abc1234.a.run.app",
            "terminalCondition": {"state": "CONDITION_SUCCEEDED"},
            "latestReadyRevision": f"{svc}/revisions/ci-pr-7-00001",
            "latestCreatedRevision": f"{svc}/revisions/ci-pr-7-00001",
            "template": {"containers": [{"image": "us-central1-docker.pkg.dev/my-sbx/sandbox-images/app@sha256:" + "b" * 64}]},
            "labels": {"factory_ci": "true", "pr": "pr-7", "commit": payload["commit_sha"]},
        }

    errs = verify_verdict(
        verdict_path, VERDICT_SCHEMA, payload["commit_sha"], evals_dir,
        sandbox_project="my-sbx", sandbox_project_number="123456789",
        expected_evaluator_sa="eval@my-sbx.iam.gserviceaccount.com", access_token="tok",
        fetch_fn=ok_fetch, expected_pack="generic", expected_pr_number=7, require_live=True,
    )
    assert errs == []

    errs_lbl = verify_verdict(
        verdict_path, VERDICT_SCHEMA, payload["commit_sha"], evals_dir,
        sandbox_project="my-sbx", sandbox_project_number="123456789", access_token="tok",
        fetch_fn=lambda u, t, qp: (200, {"name": svc, "labels": {"pr": "pr-7", "commit": "abc1234"}}),
        expected_pack="generic", require_live=True,
    )
    assert any("factory_ci=true" in e for e in errs_lbl)

    malformed = dict(payload, pack="adk", gates_executed=["l2:adk-eval"], ephemeral_app_name="projects/my-sbx/locations")
    errs_mal = verify_adk_live(malformed, "my-sbx", "", "tok", ok_fetch)
    assert any("Malformed ADK runtime resource path" in e for e in errs_mal)


def test_generic_gate_containment_env_scrub_and_3tier_teardown(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Confirms generic_sandbox_gate blocks relative traversal, scrubs tokens, and runs custom teardown."""
    gate = _load_module("generic_gate_v080_p", "packs/generic/scripts/generic_sandbox_gate.py")

    with pytest.raises(ValueError, match="escapes repository root"):
        gate.load_profile(tmp_path, base_ref="", config_rel="../outside.yaml")

    monkeypatch.setenv("SCION_HUB_TOKEN", "secret-hub-token")
    monkeypatch.setenv("GITHUB_TOKEN", "secret-gh-token")
    monkeypatch.setenv("GH_TOKEN", "secret-gh-token-2")
    monkeypatch.setenv("SAFE_TEST_VAR", "keep-me")
    env = gate.build_l2_sandbox_env(dict(os.environ))
    assert "SCION_HUB_TOKEN" not in env and "GITHUB_TOKEN" not in env and "GH_TOKEN" not in env
    assert env.get("SAFE_TEST_VAR") == "keep-me"

    cfg = {
        "schema_version": "2", "slug": "demo-custom", "pack": "generic", "pack_version": "0.8.0",
        "confirmed_by": "test-po", "mode": "sandbox-direct", "diversity_profile": "cross-model", "autonomy": "supervised",
        "git_flow": {"base_branch": "main", "branch_pattern": "feat/<issue>-<slug>", "commit_convention": "conventional-commits", "ci_platform": "github-actions"},
        "deploy_target": "custom",
        "commands": {"build": "echo build", "lint": "echo lint", "test": "echo test", "e2e": "echo e2e", "teardown": "echo teardown > teardown_ran.txt"},
    }
    assert validate_against_schema(cfg, FACTORY_SCHEMA) == []

    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text(json.dumps(cfg), encoding="utf-8")
    res = gate.run_generic_teardown(tmp_path, base_ref="", config_rel=".factory/factory.yaml")
    assert res["ok"] is True and res["mode"] == "teardown"
    assert (tmp_path / "teardown_ran.txt").read_text(encoding="utf-8").strip() == "teardown"


@pytest.mark.regression("ADV-v0.8.0-H5")
def test_adv_h5_m7_m15_l8_l9_cli_stage03_and_gate_fixes(tmp_path: pathlib.Path) -> None:
    """Locks ADV-H5 (--repo non-dir), ADV-M7 (--pr-number on generic gate), ADV-M15 (yaml import), ADV-L8, ADV-L9."""
    repo = tmp_path / "app"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory" / "factory.yaml").write_text(
        'schema_version: "2"\npack: generic\ndeploy_target: none\ncommands:\n  lint: "true"\n  test: "true"\n',
        encoding="utf-8",
    )
    rc_gate = generic_sandbox_gate.main(["--repo", str(repo), "--level", "1", "--pr-number", "42"])
    assert rc_gate == 0

    bad_repo = tmp_path / "bad"
    (bad_repo / ".factory").mkdir(parents=True)
    (bad_repo / ".factory" / "factory.yaml").write_text("pack: [unclosed\n", encoding="utf-8")
    proc_parse = subprocess.run(
        [sys.executable, str(REPO_ROOT / "deploy/03-hub-bootstrap/parse_hub_project.py"), "--repo", str(bad_repo)],
        capture_output=True, text=True, check=False,
    )
    assert proc_parse.returncode == 1
    assert "HUB-PROJECT PARSE ERROR" in proc_parse.stderr
    assert "NameError" not in proc_parse.stderr

    kit = tmp_path / "kit"
    kit.mkdir()
    proc_boot = subprocess.run(
        ["bash", str(REPO_ROOT / "deploy/03-hub-bootstrap/bootstrap-hub-project.sh"), "plan", "--kit", str(kit), "--hub", "http://127.0.0.1:8080", "--repo", str(tmp_path / "does-not-exist")],
        capture_output=True, text=True, check=False,
    )
    assert proc_boot.returncode == 2
    assert "is not an existing directory" in proc_boot.stderr

    def fake_run(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[-1] == "version":
            return 0, "scion v0.4.0", ""
        if "doctor" in cmd:
            return 1, json.dumps({"formatVersion": 2, "status": "fail"}), ""
        return 0, "", ""

    rep = run_doctor(REPO_ROOT, scion_bin="/usr/bin/true", run_fn=fake_run)
    assert rep["ok"] is False
    assert rep["scion_doctor"]["status"] == "fail"

    st, data, errs = collect_tokenomics_usage(
        "http://127.0.0.1:8080",
        run_cmd=lambda cmd, cwd: (1, "", "HTTP 404 route not found on wrong hub"),
    )
    assert st == "error" and data is None and errs
