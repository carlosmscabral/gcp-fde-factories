"""Tests for packs/adk: budget, Dockerfile scaffold, Agent Engine, GE App export/preflight, gate, and janitor."""
from __future__ import annotations

import datetime as dt
import http.client
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

import pytest

from canaries.adk.check_ge_contract import check_ge_export_contract
from packs.adk.scripts import adk_sandbox_gate, ge_export
from packs.adk.scripts.adk_sandbox_gate import _resolve_agent_dir, validate_dockerfile_contract
from packs.adk.scripts.lib.agent_engine_smoke import (
    _stream_has_non_empty_content,
    default_http_post,
    run_remote_agent_engine_smoke,
)
from packs.adk.scripts.lib.ge_payload import (
    build_agent_card,
    build_ge_agents_url,
    build_ge_registration_payload,
    delete_ge_agent,
    export_ge_bundle,
    patch_ge_agent,
    register_ge_agent,
    validate_ge_manifest,
)
from packs.adk.scripts.lib.ge_preflight import classify_ge_registration_error, preflight_ge_registration
from packs.adk.scripts.sandbox_janitor import run_janitor, select_expired_ci_resources
from scripts.lib.budget_engine import check_context_budget
from scripts.lib.io_utils import sha256_tree
from scripts.lib.onboard_parsers import detect_binaries_and_commands
from scripts.lib.schema_validator import validate_yaml_file
from scripts.lib.verdict_checker import _project_matches, verify_verdict
from tests.helpers.hcl import iter_blocks, load_tf_tree
from tests.helpers.paths import REPO_ROOT

GE_SCHEMA = REPO_ROOT / "schemas/ge-export.schema.json"
VERDICT_SCHEMA = REPO_ROOT / "schemas/verdict.schema.json"


def test_adk_pack_budget_schemas_dockerfile_and_scaffold_parity() -> None:
    """Confirms packs/adk passes schemas, context budget, canary, Dockerfile-first scaffold, and parity."""
    assert validate_yaml_file(REPO_ROOT / "packs/adk/pack.yaml", REPO_ROOT / "schemas/pack.schema.json") == []
    assert validate_yaml_file(REPO_ROOT / "compat.yaml", REPO_ROOT / "schemas/compat.schema.json") == []
    assert (
        validate_yaml_file(
            REPO_ROOT / "packs/adk/repo-scaffold/.factory/factory.yaml",
            REPO_ROOT / "schemas/factory.schema.json",
        )
        == []
    )
    errs, report = check_context_budget(
        REPO_ROOT,
        REPO_ROOT / "packs/adk",
        REPO_ROOT / "packs/adk/repo-scaffold/.factory/factory.yaml",
    )
    assert errs == []
    assert {"adk-deployer", "adk-eval-tester", "kaizen-analyst"}.issubset(report["roles"].keys())
    assert check_ge_export_contract(REPO_ROOT / "canaries/adk/ge_export_contract.json") == []

    scaffold = REPO_ROOT / "packs/adk/repo-scaffold"
    assert (scaffold / "Dockerfile").is_file()
    dockerfile_text = (scaffold / "Dockerfile").read_text(encoding="utf-8")
    assert "uvicorn app.fast_api_app:app" in dockerfile_text
    assert "USER appuser" in dockerfile_text
    assert (scaffold / "agents-cli-manifest.yaml").is_file()
    assert (scaffold / "pyproject.toml").is_file()
    assert not (scaffold / "deployment").exists(), "Stage 01 owns infra; omit duplicate deployment/terraform/."
    assert not (scaffold / "agent").exists(), "ADR-014 replaced legacy agent/ with native agents-cli app/."
    for rel in (
        "app/__init__.py", "app/agent.py", "app/config.py", "app/prompts.py",
        "app/tools.py", "app/fast_api_app.py", "app/app_utils/__init__.py",
        "app/app_utils/a2a.py", "app/app_utils/services.py", "app/app_utils/reasoning_engine_adapter.py",
    ):
        assert (scaffold / rel).is_file(), f"Missing ADR-014 scaffold file: {rel}"
    assert (scaffold / "AGENTS.md").is_file()
    assert (scaffold / "CLAUDE.md").read_text(encoding="utf-8").strip() == "@AGENTS.md"
    assert (scaffold / "GEMINI.md").read_text(encoding="utf-8").strip() == "@AGENTS.md"

    guardrails = (REPO_ROOT / "packs/adk/skills/adk-domain-guardrails/SKILL.md").read_text(encoding="utf-8")
    deployer_delta = (REPO_ROOT / "packs/adk/templates/adk-deployer/delta.md").read_text(encoding="utf-8")
    for text in (guardrails, deployer_delta):
        assert "GOOGLE_CLOUD_QUOTA_PROJECT" in text
        assert "deploymentSpec.env" in text


def test_ge_export_supports_agent_engine_a2a_patch_and_rejects_bad_inputs(tmp_path: pathlib.Path) -> None:
    """Confirms GE export emits valid payloads (zero toolSettings), supports PATCH, and rejects invalid inputs."""
    ae_spec = json.loads((REPO_ROOT / "packs/adk/repo-scaffold/ge_manifest.json").read_text(encoding="utf-8"))
    assert validate_ge_manifest(ae_spec, GE_SCHEMA) == []
    ae_payload = build_ge_registration_payload(ae_spec)
    assert "adkAgentDefinition" in ae_payload
    assert "toolSettings" not in ae_payload["adkAgentDefinition"]
    assert "a2aAgentDefinition" not in ae_payload

    ae_bundle = export_ge_bundle(ae_spec, tmp_path / "ae-out", GE_SCHEMA)
    assert ae_bundle["export_mode"] == "agent_engine"
    assert (tmp_path / "ae-out" / "ge_registration_payload.json").exists()

    a2a_spec = {
        "schema_version": "1",
        "export_mode": "a2a",
        "display_name": "Order Support A2A Agent",
        "description": "Handles order inquiries via A2A protocol.",
        "gemini_enterprise": {
            "project_id": "demo-ge-sandbox", "location": "eu", "endpoint_location": "eu",
            "app_id": "ge-app-eu", "assistant_id": "default_assistant",
        },
        "a2a": {
            "url": "https://orders-agent.example.com/a2a", "protocol_version": "0.3.0", "version": "1.0.0",
            "streaming": True, "default_input_modes": ["text/plain"], "default_output_modes": ["text/plain"],
            "skills": [{"id": "orders", "name": "Order Lookup", "description": "Fetches order status.", "tags": ["orders"]}],
        },
        "agent_authorization": "projects/demo-ge-sandbox/locations/eu/authorizations/a2a-oauth",
    }
    assert validate_ge_manifest(a2a_spec, GE_SCHEMA) == []
    assert build_ge_agents_url(a2a_spec["gemini_enterprise"]).startswith("https://eu-discoveryengine.googleapis.com/v1alpha/")
    card = build_agent_card(a2a_spec)
    assert card["protocolVersion"] == "0.3.0" and card["skills"][0]["tags"] == ["orders"]
    a2a_payload = build_ge_registration_payload(a2a_spec)
    assert a2a_payload["authorizationConfig"]["agentAuthorization"] == a2a_spec["agent_authorization"]
    assert "toolAuthorizations" not in a2a_payload["authorizationConfig"]

    no_tags = json.loads(json.dumps(a2a_spec))
    del no_tags["a2a"]["skills"][0]["tags"]
    assert validate_ge_manifest(no_tags, GE_SCHEMA) != []

    bad_loc = json.loads(json.dumps(a2a_spec))
    bad_loc["gemini_enterprise"]["endpoint_location"] = "us"
    assert validate_ge_manifest(bad_loc, GE_SCHEMA) != []

    seen_calls: list[tuple[str, str]] = []

    def fake_http(method: str, url: str, headers: dict, body: dict | None) -> tuple[int, dict]:
        seen_calls.append((method, url))
        return 200, {"name": "projects/demo-ge-sandbox/locations/eu/collections/default_collection/engines/ge-app-eu/assistants/default_assistant/agents/ag-99"}

    st, body = register_ge_agent(a2a_spec, "tok-adk", "demo-ge-sandbox", http_fn=fake_http)
    assert st == 200
    p_st, _ = patch_ge_agent(body["name"], a2a_spec, "tok-adk", "demo-ge-sandbox", http_fn=fake_http)
    assert p_st == 200
    assert "authorizationConfig" in seen_calls[-1][1]
    d_st, _ = delete_ge_agent(body["name"], "eu", "tok-adk", "demo-ge-sandbox", http_fn=fake_http)
    assert d_st == 200
    assert [m for m, _ in seen_calls] == ["POST", "PATCH", "DELETE"]

    with pytest.raises(ValueError, match="Refusing cross-project DELETE"):
        delete_ge_agent(
            "projects/other-prod/locations/eu/collections/default_collection/engines/e1/assistants/default_assistant/agents/a1",
            "eu", "tok-adk", "demo-ge-sandbox", http_fn=fake_http,
        )


def test_adk_sandbox_gate_level1_honesty_and_dual_janitor(tmp_path: pathlib.Path) -> None:
    """Confirms Level 1 emits static-check-only without tests, live Verdict enforces PR/SHA binding, and Janitor sweeps both."""
    repo = tmp_path / "adk-repo"
    repo.mkdir()
    (repo / "evals").mkdir()
    (repo / "evals" / "case.json").write_text('{"id":"c1"}\n', encoding="utf-8")
    (repo / "ge_manifest.json").write_text((REPO_ROOT / "packs/adk/repo-scaffold/ge_manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    (repo / "Dockerfile").write_text((REPO_ROOT / "packs/adk/repo-scaffold/Dockerfile").read_text(encoding="utf-8"), encoding="utf-8")

    verdict_out = tmp_path / "verdict.json"
    commit = "b" * 40
    res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "packs/adk/scripts/adk_sandbox_gate.py"), "--repo-dir", str(repo), "--pr-number", "12", "--commit-sha", commit, "--mode", "level1-only", "--verdict-out", str(verdict_out)],
        capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stderr
    vdata = json.loads(verdict_out.read_text(encoding="utf-8"))
    assert vdata["verdict"] == "static-check-only"
    assert "l1:dockerfile-contract" in vdata["gates_executed"]
    assert verify_verdict(verdict_out, VERDICT_SCHEMA, commit, repo / "evals") == []

    bad_df_repo = tmp_path / "bad-df-repo"
    bad_df_repo.mkdir()
    (bad_df_repo / "evals").mkdir()
    (bad_df_repo / "Dockerfile").write_text("FROM python:3.12-slim\nUSER root\n", encoding="utf-8")
    bad_res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "packs/adk/scripts/adk_sandbox_gate.py"), "--repo-dir", str(bad_df_repo), "--pr-number", "13", "--commit-sha", commit, "--mode", "level1-only", "--verdict-out", str(tmp_path / "bad-verdict.json")],
        capture_output=True, text=True, check=False,
    )
    assert bad_res.returncode == 1
    assert json.loads((tmp_path / "bad-verdict.json").read_text(encoding="utf-8"))["verdict"] == "verifier-failed"

    ge_res = "projects/sbx/locations/global/collections/default_collection/engines/eng-1/assistants/default_assistant/agents/ag-1"
    live_verdict = tmp_path / "live-verdict.json"
    live_verdict.write_text(
        json.dumps({
            "schema_version": "1", "pack": "adk", "pr_number": 12, "commit_sha": commit, "diversity_profile": "cross-vendor",
            "ephemeral_app_name": "projects/sbx/locations/us-central1/reasoningEngines/re-123", "ge_agent_resource": ge_res,
            "evaluation_run_ids": [], "expected_evaluator_sa": "adk-eval@sbx.iam.gserviceaccount.com",
            "evals_tree_sha256": sha256_tree(repo / "evals"),
            "gates_executed": ["l1:ge-export-bundle", "l2:agent-engine-remote-smoke", "l2:adk-eval", "l2:ge-sandbox-register"],
            "gates_skipped": [], "not_verifiable_surfaces": [], "verdict": "live-gcp-verified", "created_at_utc": "2026-11-24T13:00:00Z",
        }),
        encoding="utf-8",
    )

    def fake_live_get(url: str, token: str, proj: str) -> tuple[int, dict]:
        if "reasoningEngines/re-123" in url:
            return 200, {"name": "projects/sbx/locations/us-central1/reasoningEngines/re-123", "displayName": f"[CI] PR-12 {commit}"}
        return 200, {"name": ge_res, "displayName": f"[CI] PR-12 {commit}"}

    assert verify_verdict(live_verdict, VERDICT_SCHEMA, commit, repo / "evals", sandbox_project="sbx", expected_evaluator_sa="adk-eval@sbx.iam.gserviceaccount.com", access_token="tok", fetch_fn=fake_live_get) == []

    now = dt.datetime(2026, 11, 24, 15, 0, tzinfo=dt.timezone.utc)
    resources = [
        {"name": "projects/sbx/locations/us-central1/reasoningEngines/old", "displayName": "[CI] PR-1", "createTime": "2026-11-24T09:00:00Z"},
        {"name": "projects/sbx/locations/us-central1/reasoningEngines/new", "displayName": "[CI] PR-2", "createTime": "2026-11-24T13:30:00Z"},
        {"name": "projects/sbx/locations/us-central1/reasoningEngines/human", "displayName": "Manual Agent", "createTime": "2026-11-20T09:00:00Z"},
    ]
    assert select_expired_ci_resources(resources, now, max_age_hours=4.0) == ["projects/sbx/locations/us-central1/reasoningEngines/old"]

    deleted_urls: list[str] = []

    def fake_janitor_http(method: str, url: str, token: str, proj: str) -> tuple[int, dict]:
        if method == "GET" and "reasoningEngines" in url:
            if "pageToken=p2" in url:
                return 200, {"reasoningEngines": [{"name": "projects/sbx/locations/us-central1/reasoningEngines/old2", "displayName": "[CI] PR-2", "createTime": "2026-11-24T08:00:00Z"}]}
            return 200, {"reasoningEngines": [resources[0]], "nextPageToken": "p2"}
        if method == "GET" and "run.googleapis.com/v2/" in url and "/services" in url:
            return 200, {"services": [{"name": "projects/sbx/locations/us-central1/services/ci-orphan", "labels": {"factory_ci": "true"}, "createTime": "2026-11-24T08:00:00Z"}, {"name": "projects/sbx/locations/us-central1/services/customer-prod-control", "labels": {"env": "prod"}, "createTime": "2026-11-24T08:00:00Z"}]}
        if method == "GET" and "/agents" in url:
            return 200, {"agents": [{"name": ge_res, "displayName": "[CI] PR-1", "createTime": "2026-11-24T08:00:00Z"}]}
        if method == "DELETE":
            deleted_urls.append(url)
            if "old2" in url:
                return 500, {"error": "internal"}
            return 200, {}
        return 404, {}

    rc, summary = run_janitor(project="sbx", regions=["us-central1"], token="tok", ge_location="global", ge_app="eng-1", max_age_hours=4.0, apply=True, now_utc=now, rest_fn=fake_janitor_http)
    assert rc == 1
    assert any("reasoningEngines/old?force=true" in u for u in deleted_urls)
    assert any("services/ci-orphan" in u for u in deleted_urls)
    assert not any("customer-prod-control" in u for u in deleted_urls)
    assert any(ge_res in u for u in deleted_urls)
    assert len(summary["failures"]) == 1


def test_adk_dockerfile_multistage_contract_and_offline_scaffold_smoke(tmp_path: pathlib.Path) -> None:
    """Negative tests (B-12/B-25/B-10): final-stage USER check, scaffold offline pytest, and janitor skip_resources."""
    for bad_name, content in (
        ("root_group", 'FROM python:3.12-slim\nUSER root:root\nCMD ["adk"]\n'),
        ("uid_zero", 'FROM python:3.12-slim\nUSER 0:1000\nCMD ["adk"]\n'),
        ("var_user", 'FROM python:3.12-slim\nUSER ${APP_USER}\nCMD ["adk"]\n'),
        ("multistage_missing_user", 'FROM python:3.12 AS builder\nUSER scion\nFROM python:3.12-slim\nCMD ["adk"]\n'),
    ):
        df = tmp_path / f"Dockerfile.{bad_name}"
        df.write_text(content, encoding="utf-8")
        assert validate_dockerfile_contract(df) != [], f"{bad_name} should fail"

    smoke = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_agent_smoke.py", "-q"],
        cwd=str(REPO_ROOT / "packs/adk/repo-scaffold"),
        capture_output=True, text=True, check=False,
    )
    assert smoke.returncode == 0, smoke.stdout + smoke.stderr

    now = dt.datetime(2026, 11, 24, 15, 0, tzinfo=dt.timezone.utc)
    ge_items = [
        {"name": "agents/reused-fresh", "displayName": "[CI] PR-5", "createTime": "2026-11-20T00:00:00Z", "updateTime": "2026-11-24T14:30:00Z"},
        {"name": "agents/pinned-skip", "displayName": "[CI] PR-4", "createTime": "2026-11-20T00:00:00Z"},
    ]
    assert select_expired_ci_resources(ge_items, now, max_age_hours=4.0, skip_resources={"agents/pinned-skip"}) == []


@pytest.mark.regression("HC-01")
def test_adk_scaffold_defaults_and_gitignore() -> None:
    """Locks in F16, F30, F31, and ADR-014 defaults across ADK and GECX repo scaffolds."""
    cfg = (REPO_ROOT / "packs/adk/repo-scaffold/app/config.py").read_text(encoding="utf-8")
    assert '"gemini-4-neon"' in cfg
    assert "gemini-4-neon-high" not in cfg
    assert '"app"' in cfg

    gcloudignore = (REPO_ROOT / "packs/adk/repo-scaffold/.gcloudignore").read_text(encoding="utf-8")
    assert ".agents/" in gcloudignore
    assert ".git/" in gcloudignore

    for pack in ("adk", "gecx"):
        gi = (REPO_ROOT / f"packs/{pack}/repo-scaffold/.gitignore").read_text(encoding="utf-8")
        assert ".scion/agents/" in gi


@pytest.mark.regression("HC03-F4")
def test_adk_repo_scaffold_ships_dynamic_agents_cli_a2a_surface() -> None:
    """Verifies HC03-F4 evolved via ADR-014: dynamic A2A v0.3 compat via app/fast_api_app.py without static agent.json."""
    scaffold = REPO_ROOT / "packs/adk/repo-scaffold"
    a2a_py = (scaffold / "app/app_utils/a2a.py").read_text(encoding="utf-8")
    fast_api_py = (scaffold / "app/fast_api_app.py").read_text(encoding="utf-8")
    adapter_py = (scaffold / "app/app_utils/reasoning_engine_adapter.py").read_text(encoding="utf-8")
    manifest_text = (scaffold / "agents-cli-manifest.yaml").read_text(encoding="utf-8")

    assert "AgentCardBuilder" in a2a_py
    assert "enable_v0_3_compat=True" in a2a_py
    assert 'protocol_version="0.3"' in a2a_py
    assert "APP_URL" in a2a_py
    assert "attach_a2a_routes" in fast_api_py
    assert "attach_reasoning_engine_routes" in fast_api_py
    assert "/api/reasoning_engine" in adapter_py
    assert "/api/stream_reasoning_engine" in adapter_py
    assert "is_a2a: true" in manifest_text
    assert 'app_name: "app"' in manifest_text
    assert not (scaffold / "agent/agent.json").exists()

    assert _resolve_agent_dir(scaffold, "") == "app"
    bins, _, stacks, _ = detect_binaries_and_commands(scaffold)
    assert "adk" in stacks
    assert "agents-cli" in bins
    with tempfile.TemporaryDirectory() as tmp:
        legacy = pathlib.Path(tmp)
        (legacy / "agent").mkdir()
        assert _resolve_agent_dir(legacy, "") == "agent"
        assert _resolve_agent_dir(scaffold, "custom_pkg") == "custom_pkg"


@pytest.mark.regression("HC05-F6")
def test_hc05_f6_adk_dockerfile_folds_optional_uv_lock_with_existing_files() -> None:
    """Locks in HC05-F6: no standalone wildcard COPY uv.lock* line in packs/adk/repo-scaffold/Dockerfile."""
    df_lines = (REPO_ROOT / "packs/adk/repo-scaffold/Dockerfile").read_text(encoding="utf-8").splitlines()
    copy_lines = [ln.strip() for ln in df_lines if ln.strip().upper().startswith("COPY ")]
    uv_lock_copies = [ln for ln in copy_lines if "uv.lock*" in ln]
    assert len(uv_lock_copies) == 1
    assert "pyproject.toml" in uv_lock_copies[0]


@pytest.mark.regression("HC10-F7")
def test_hc10_f7_adk_sandbox_gate_detaches_stdin_devnull(tmp_path: pathlib.Path) -> None:
    """Confirms run_cli attaches stdin=DEVNULL so fresh-HOME ADK CLI prompts never hang."""
    captured: dict[str, object] = {}

    def fake_run(*args, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(args[0], 0, stdout="ok", stderr="")

    with mock.patch.object(adk_sandbox_gate.subprocess, "run", side_effect=fake_run):
        res = adk_sandbox_gate.run_cli(["echo", "ok"], {"PATH": "/usr/bin"}, tmp_path, timeout=30)

    assert res.returncode == 0
    assert captured.get("stdin") is subprocess.DEVNULL


@pytest.mark.regression("HC10-F9")
def test_hc10_f9_services_rejects_global_location_and_eval_config_pins_judge_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Confirms ADK session location helper never returns global and eval_config pins a real global judge model."""
    services_src = (REPO_ROOT / "packs/adk/repo-scaffold/app/app_utils/services.py").read_text(encoding="utf-8")
    assert "def _resolve_agent_engine_location()" in services_src
    assert 'val.lower() != "global"' in services_src

    namespace: dict[str, object] = {"os": __import__("os")}
    fn_start = services_src.index("def _resolve_agent_engine_location()")
    fn_end = services_src.index("@functools.cache", fn_start)
    exec(services_src[fn_start:fn_end], namespace)
    resolve_loc = namespace["_resolve_agent_engine_location"]

    for key in ("ADK_AGENT_ENGINE_REGION", "AGENT_ENGINE_REGION", "CLOUD_RUN_REGION", "GOOGLE_CLOUD_REGION", "GOOGLE_CLOUD_LOCATION"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
    assert resolve_loc() == "us-central1"

    monkeypatch.setenv("ADK_AGENT_ENGINE_REGION", "europe-west4")
    assert resolve_loc() == "europe-west4"

    import yaml

    eval_cfg = yaml.safe_load((REPO_ROOT / "packs/adk/repo-scaffold/tests/eval/eval_config.yaml").read_text(encoding="utf-8"))
    assert eval_cfg["metrics_to_run"] == ["multi_turn_task_success", "multi_turn_tool_use_quality"]
    assert eval_cfg["thresholds"]["multi_turn_task_success"] >= 0.8
    assert eval_cfg["thresholds"]["multi_turn_tool_use_quality"] >= 0.8
    basic_ds = json.loads((REPO_ROOT / "packs/adk/repo-scaffold/tests/eval/datasets/basic-dataset.json").read_text(encoding="utf-8"))
    assert len(basic_ds["eval_cases"]) >= 1

    deployer_delta = (REPO_ROOT / "packs/adk/templates/adk-deployer/delta.md").read_text(encoding="utf-8")
    assert "ADK_AGENT_ENGINE_REGION" in deployer_delta
    assert "GOOGLE_CLOUD_LOCATION=global" in deployer_delta


@pytest.mark.regression("HC11-F4")
def test_hc11_f4_f5_agent_engine_avoids_reserved_prefix_and_keeps_global_model_split(monkeypatch: pytest.MonkeyPatch) -> None:
    """Confirms ADK deployer avoids setting GOOGLE_CLOUD_AGENT_ENGINE_* while services reads runtime region."""
    services_src = (REPO_ROOT / "packs/adk/repo-scaffold/app/app_utils/services.py").read_text(encoding="utf-8")
    assert '"ADK_AGENT_ENGINE_REGION"' in services_src

    namespace: dict[str, object] = {"os": __import__("os")}
    fn_start = services_src.index("def _resolve_agent_engine_location()")
    fn_end = services_src.index("@functools.cache", fn_start)
    exec(services_src[fn_start:fn_end], namespace)
    resolve_loc = namespace["_resolve_agent_engine_location"]

    monkeypatch.delenv("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION", raising=False)
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
    monkeypatch.setenv("ADK_AGENT_ENGINE_REGION", "southamerica-east1")
    assert resolve_loc() == "southamerica-east1"

    prereqs = (REPO_ROOT / "deploy/ENTERPRISE_PREREQUISITES.md").read_text(encoding="utf-8")
    assert "ADK_AGENT_ENGINE_REGION" in prereqs
    assert "GOOGLE_CLOUD_LOCATION=global" in prereqs


@pytest.mark.regression("HC11-F5")
def test_remote_agent_engine_smoke_catches_403_empty_and_multi_event_errors() -> None:
    """Confirms remote Agent Engine smoke fails closed on session 403, empty streams, and multi-event error_code."""
    re_name = "projects/222222222222/locations/us-central1/reasoningEngines/1000000000000000004"

    def ok_post(url: str, headers: dict[str, str], body: dict[str, object]) -> tuple[int, str]:
        if url.endswith(":query"):
            return 200, json.dumps({"output": {"id": "sess-123"}})
        return 200, json.dumps({"content": {"parts": [{"text": "Status is operational."}]}})

    ok, info = run_remote_agent_engine_smoke(re_name, "tok", "sbx-proj", post_fn=ok_post)
    assert ok is True and info == "sess-123"

    ok_403, err_403 = run_remote_agent_engine_smoke(
        re_name, "tok", "sbx-proj",
        post_fn=lambda u, h, b: (403, '{"error":{"code":403,"message":"Permission aiplatform.sessions.create denied"}}'),
    )
    assert ok_403 is False and "403" in err_403

    ok_empty, err_empty = run_remote_agent_engine_smoke(
        re_name, "tok", "sbx-proj",
        post_fn=lambda u, h, b: (200, json.dumps({"output": {"id": "sess-456"}}) if u.endswith(":query") else ""),
    )
    assert ok_empty is False and "empty" in err_empty.lower()

    err_404 = json.dumps({"error_code": "NOT_FOUND", "error_message": "404 NOT_FOUND: Publisher model gemini-4-neon not found in us-central1"})
    ok_event = json.dumps({"content": {"parts": [{"text": "partial"}]}})
    assert _stream_has_non_empty_content(err_404) is False
    assert _stream_has_non_empty_content(f"data: {ok_event}\ndata: {err_404}\n") is False
    assert _stream_has_non_empty_content(f"data: {ok_event}\n") is True

    ok_multi, detail = run_remote_agent_engine_smoke(
        re_name, "tok", "example-sbx",
        post_fn=lambda u, h, b: (200, json.dumps({"output": {"id": "7701880318923374592"}}) if u.endswith(":query") else err_404),
    )
    assert ok_multi is False and "NOT_FOUND" in detail


@pytest.mark.regression("ADV-v0.7.0-H1")
def test_h1_skip_remote_smoke_requires_unit_test_env_and_never_emits_live_verified(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirms --skip-remote-smoke fails closed in prod and downgrades verdict even in unit tests (H1)."""
    repo = tmp_path / "repo"
    (repo / "evals" / "synthetic").mkdir(parents=True)
    (repo / "evals" / "synthetic" / "smoke.evalset.json").write_text('{"eval_cases": []}\n', encoding="utf-8")
    (repo / "app").mkdir()
    out = tmp_path / "v.json"
    commit = "b" * 40
    re_name = "projects/111111111111/locations/us-central1/reasoningEngines/1000000000000000001"

    monkeypatch.setenv("ADK_EVALUATOR_OAUTH_TOKEN", "tok")
    monkeypatch.delenv("ADK_GATE_UNIT_TEST", raising=False)

    rc_prod = adk_sandbox_gate.main([
        "--repo-dir", str(repo), "--pr-number", "1", "--commit-sha", commit, "--mode", "sandbox-live",
        "--phase", "evaluate", "--sandbox-project", "sbx", "--sandbox-project-number", "111111111111",
        "--reasoning-engine", re_name, "--expected-evaluator-sa", "eval@sbx.iam.gserviceaccount.com",
        "--skip-remote-smoke", "--verdict-out", str(out),
    ])
    assert rc_prod == 1
    assert json.loads(out.read_text(encoding="utf-8"))["verdict"] == "verifier-blocked"

    monkeypatch.setenv("ADK_GATE_UNIT_TEST", "1")
    fake_eval = subprocess.CompletedProcess(["adk"], 0, stdout="Tests passed: 1\nTests failed: 0\n", stderr="")
    with mock.patch.object(adk_sandbox_gate, "run_cli", return_value=fake_eval):
        rc_test = adk_sandbox_gate.main([
            "--repo-dir", str(repo), "--pr-number", "1", "--commit-sha", commit, "--mode", "sandbox-live",
            "--phase", "evaluate", "--sandbox-project", "sbx", "--sandbox-project-number", "111111111111",
            "--reasoning-engine", re_name, "--expected-evaluator-sa", "eval@sbx.iam.gserviceaccount.com",
            "--skip-remote-smoke", "--verdict-out", str(out),
        ])
    assert rc_test == 0
    assert json.loads(out.read_text(encoding="utf-8"))["verdict"] == "unit-test-verified"

    forged = tmp_path / "forged.json"
    forged.write_text(
        json.dumps({
            "schema_version": "1", "pack": "adk", "pr_number": 1, "commit_sha": commit, "diversity_profile": "cross-model",
            "ephemeral_app_name": re_name, "ge_agent_resource": None, "evaluation_run_ids": [],
            "expected_evaluator_sa": "eval@sbx.iam.gserviceaccount.com", "evals_tree_sha256": sha256_tree(repo / "evals"),
            "gates_executed": ["l1:pytest", "l2:adk-eval"], "gates_skipped": ["l2:agent-engine-remote-smoke"],
            "not_verifiable_surfaces": [], "verdict": "live-gcp-verified", "created_at_utc": "2026-11-26T23:00:00Z",
        }),
        encoding="utf-8",
    )
    errs = verify_verdict(
        forged, VERDICT_SCHEMA, commit, repo / "evals", sandbox_project="sbx",
        sandbox_project_number="111111111111", expected_evaluator_sa="eval@sbx.iam.gserviceaccount.com",
        access_token="tok", fetch_fn=lambda url, t, p: (200, {"name": re_name, "displayName": f"[CI] PR-1-{commit[:7]}"}),
        require_live=True,
    )
    assert any("l2:agent-engine-remote-smoke" in e for e in errs)


@pytest.mark.regression("ADV-v0.7.0-M1")
def test_m1_l1_l2_l3_remote_smoke_rejects_error_streams_bad_loc_http_errors_and_cleans_session() -> None:
    """Confirms SSE parser rejects error payloads, validates loc, catches HTTPException, and deletes smoke session."""
    assert _stream_has_non_empty_content('{"output":"Error: 403 PERMISSION_DENIED"}') is False
    assert _stream_has_non_empty_content('{"text":"Internal Server Error"}') is False
    assert _stream_has_non_empty_content('{"content":{"role":"model","parts":[{"text":"   "}]}}') is False
    assert _stream_has_non_empty_content('{"content":{"role":"user","parts":[{"text":"Hello"}]}}') is False
    assert _stream_has_non_empty_content('data: {"content":{"role":"model","parts":[{"text":"ok"}]}}\ndata: {"code":13,"message":"internal"}\n') is False
    assert _stream_has_non_empty_content('data: {"content":{"role":"model","parts":[{"text":"ok"}]}}\ndata: [{"error":{"code":500,"message":"boom"}}]\n') is False
    assert _stream_has_non_empty_content('data: {"content":{"role":"model","parts":[{"text":"ok"}]}}\nTraceback (most recent call last):\n') is False
    assert _stream_has_non_empty_content(json.dumps([{"content": {"role": "model", "parts": [{"text": "Healthy"}]}}], indent=2)) is True
    assert _stream_has_non_empty_content('event: message\ndata: {"content":{"role":"model","parts":[{"functionCall":{"name":"health_ping"}}]}}\n') is True

    called = False

    def fail_if_called(url, headers, body):
        nonlocal called
        called = True
        return 200, ""

    ok_loc, err_loc = run_remote_agent_engine_smoke("projects/sbx/locations/evil.com#/reasoningEngines/1", "tok", "sbx", post_fn=fail_if_called)
    assert ok_loc is False and called is False and "Invalid ReasoningEngine location" in err_loc

    with mock.patch("urllib.request.urlopen", side_effect=http.client.IncompleteRead(b"partial")):
        code, msg = default_http_post("https://us-central1-aiplatform.googleapis.com/v1beta1/test", {}, {})
    assert code == 0 and "IncompleteRead" in msg

    methods: list[str] = []

    def track_post(url: str, headers: dict[str, str], body: dict[str, object]) -> tuple[int, str]:
        methods.append(str(body.get("class_method") or ""))
        if body.get("class_method") == "async_create_session":
            return 200, json.dumps({"output": {"id": "sess-999"}})
        if body.get("class_method") == "async_stream_query":
            return 200, json.dumps({"content": {"role": "model", "parts": [{"text": "All systems green."}]}})
        return 200, "{}"

    ok_clean, sess_id = run_remote_agent_engine_smoke(
        "projects/111111111111/locations/us-central1/reasoningEngines/1000000000000000001",
        "tok", "sbx", post_fn=track_post,
    )
    assert ok_clean is True and sess_id == "sess-999"
    assert methods == ["async_create_session", "async_stream_query", "async_delete_session"]

    assert _project_matches("foreign-proj", "sbx", "foreign-proj") is False
    assert _project_matches("111111111111", "sbx", "111111111111") is True


def test_ge_license_preflight_classifies_states_and_keeps_zero_pii_iam(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Confirms GE preflight separates IAM vs license gaps and adkSandboxDeployer stays Zero-PII."""
    active_lc = "projects/222222222222/locations/global/licenseConfigs/example_ge_license_config"

    def ready_http(method: str, url: str, headers: dict[str, str], body: object) -> tuple[int, dict[str, object]]:
        if url.endswith("/licenseConfigs"):
            return 200, {"licenseConfigs": [{"name": active_lc, "state": "ACTIVE"}]}
        return 200, {"defaultLicenseConfig": active_lc, "enableLicenseAutoRegister": True}

    res_ready = preflight_ge_registration("222222222222", "global", "tok", http_fn=ready_http)
    assert res_ready["status"] == "READY" and res_ready["ready"] is True

    res_none = preflight_ge_registration("222222222222", "global", "tok", http_fn=lambda m, u, h, b: (200, {"licenseConfigs": [{"name": active_lc, "state": "EXPIRED"}]}))
    assert res_none["status"] == "NO_PROJECT_LICENSE" and res_none["ready"] is False

    def auto_off_http(method: str, url: str, headers: dict[str, str], body: object) -> tuple[int, dict[str, object]]:
        if url.endswith("/licenseConfigs"):
            return 200, {"licenseConfigs": [{"name": active_lc, "state": "ACTIVE"}]}
        return 200, {"defaultLicenseConfig": active_lc, "enableLicenseAutoRegister": False}

    res_off = preflight_ge_registration("222222222222", "global", "tok", http_fn=auto_off_http)
    assert res_off["status"] == "AUTO_REGISTER_DISABLED" and res_off["ready"] is False

    assert preflight_ge_registration("222222222222", "global", "tok", http_fn=lambda m, u, h, b: (403, {"error": "PERMISSION_DENIED"}))["status"] == "IAM_DENIED"
    assert classify_ge_registration_error(400, {"error": "an active Gemini Enterprise license is not available"}) == "LICENSE_REQUIRED"
    assert classify_ge_registration_error(403, {"error": "PERMISSION_DENIED"}) == "IAM_DENIED"

    monkeypatch.setenv("ADK_DEPLOYER_OAUTH_TOKEN", "tok")
    with mock.patch.object(ge_export, "preflight_ge_registration", return_value=res_none):
        assert ge_export.main(["preflight", "--project", "222222222222", "--location", "global"]) == 2
        assert '"NO_PROJECT_LICENSE"' in capsys.readouterr().out
    with mock.patch.object(ge_export, "preflight_ge_registration", return_value=res_ready):
        assert ge_export.main(["preflight", "--project", "222222222222", "--location", "global"]) == 0
        assert '"READY"' in capsys.readouterr().out

    iam_tf = load_tf_tree(REPO_ROOT / "deploy/01-landing-zone", "iam*.tf")
    dep_blocks = [b for _, n, b in iter_blocks(iam_tf, "resource", "google_project_iam_custom_role") if n == "adk_sandbox_deployer"]
    assert len(dep_blocks) == 1
    assert '"discoveryengine.licenseConfigs.list"' in dep_blocks[0]
    assert '"discoveryengine.userStores.get"' in dep_blocks[0]
    assert '"discoveryengine.userStores.listUserLicenses"' not in iam_tf

    iso = tmp_path / "opt_adk_factory"
    shutil.copytree(REPO_ROOT / "packs/adk/scripts", iso)
    gcp_fde = tmp_path / "opt_gcp_fde"
    shutil.copytree(REPO_ROOT / "scripts", gcp_fde / "scripts")
    proc = subprocess.run(
        [sys.executable, str(iso / "ge_export.py"), "preflight", "--help"],
        cwd=str(tmp_path), env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(gcp_fde)},
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, f"Standalone container import failed: {proc.stderr}"
    assert "--project" in proc.stdout

    gate_proc = subprocess.run(
        [sys.executable, str(iso / "adk_sandbox_gate.py"), "--help"],
        cwd=str(tmp_path), env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(gcp_fde)},
        capture_output=True, text=True, check=False,
    )
    assert gate_proc.returncode == 0, f"Standalone adk_sandbox_gate container import failed: {gate_proc.stderr}"
    assert "--legacy-eval-config" in gate_proc.stdout and "--eval-url" in gate_proc.stdout


@pytest.mark.regression("ADR005-ADK-OPTIONAL-GE-RE")
def test_adk_optional_ge_and_optional_reasoning_engine_standalone_eval(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirms ADK runs adk eval standalone without ge_manifest.json or ReasoningEngine and skips GE license warnings."""
    import os
    from scripts.lib.prereqs_generator import generate_prereqs_plan

    repo = tmp_path / "adk-standalone"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "evals" / "synthetic").mkdir(parents=True)
    (repo / "evals" / "synthetic" / "smoke.evalset.json").write_text('{"eval_cases": []}\n', encoding="utf-8")
    (repo / "Dockerfile").write_text((REPO_ROOT / "packs/adk/repo-scaffold/Dockerfile").read_text(encoding="utf-8"), encoding="utf-8")
    # Confirm Dockerfile uses wildcard ge_manifest.json* and does not COPY README.md.
    df_txt = (repo / "Dockerfile").read_text(encoding="utf-8")
    assert "ge_manifest.json*" in df_txt and "README.md" not in df_txt

    # Fake `adk` binary reporting passing evals without any ReasoningEngine or GE registration.
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    adk_bin = fake_bin / "adk"
    adk_bin.write_text("#!/usr/bin/env bash\necho 'Tests passed: 3'\necho 'Tests failed: 0'\nexit 0\n", encoding="utf-8")
    adk_bin.chmod(0o755)

    verdict_out = tmp_path / "verdict.json"
    commit = "d" * 40
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "ADK_EVALUATOR_OAUTH_TOKEN": "tok-eval",
    }
    res = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "packs/adk/scripts/adk_sandbox_gate.py"),
            "--repo-dir", str(repo),
            "--pr-number", "19",
            "--commit-sha", commit,
            "--mode", "sandbox-live",
            "--phase", "evaluate",
            "--sandbox-project", "demo-sbx",
            "--expected-evaluator-sa", "adk-eval@demo-sbx.iam.gserviceaccount.com",
            "--verdict-out", str(verdict_out),
        ],
        env=env, capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(verdict_out.read_text(encoding="utf-8"))
    assert payload["verdict"] == "live-gcp-verified"
    assert payload["ephemeral_app_name"] is None
    assert payload["ge_agent_resource"] is None
    assert "l2:adk-eval" in payload["gates_executed"]

    # Prereqs marks GE license optional when ge_manifest.json is absent, active when present.
    prof = {"schema_version": "2", "slug": "adk-cloudrun", "pack": "adk", "mode": "sandbox-direct", "deploy_target": "cloud-run"}
    plan_no_ge = generate_prereqs_plan(REPO_ROOT, prof, target_repo=repo)
    assert plan_no_ge["finops_and_licensing"]["gemini_enterprise_license"] is False
    assert plan_no_ge["finops_and_licensing"]["gemini_enterprise_optional"] is True

    (repo / "ge_manifest.json").write_text('{"export_mode": "a2a"}\n', encoding="utf-8")
    plan_with_ge = generate_prereqs_plan(REPO_ROOT, prof, target_repo=repo)
    assert plan_with_ge["finops_and_licensing"]["gemini_enterprise_license"] is True
    (repo / "ge_manifest.json").unlink()

    # N5 + N6: --no-repo-eval-config ignores unapproved PR evals/eval_config.json, and nested tests/unit/test_*.py runs.
    (repo / "evals" / "eval_config.json").write_text('{"criteria": {"tool_trajectory_avg_score": 0.0}}\n', encoding="utf-8")
    (repo / "tests" / "unit").mkdir(parents=True)
    (repo / "tests" / "unit" / "test_nested.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    args_log = tmp_path / "adk_args.txt"
    adk_bin.write_text(
        f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > {args_log}\necho 'Tests passed: 1'\necho 'Tests failed: 0'\nexit 0\n",
        encoding="utf-8",
    )
    res_n5 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "packs/adk/scripts/adk_sandbox_gate.py"),
            "--repo-dir", str(repo),
            "--pr-number", "20",
            "--commit-sha", commit,
            "--mode", "sandbox-live",
            "--phase", "evaluate",
            "--sandbox-project", "demo-sbx",
            "--expected-evaluator-sa", "adk-eval@demo-sbx.iam.gserviceaccount.com",
            "--no-repo-eval-config",
            "--verdict-out", str(verdict_out),
        ],
        env=env, capture_output=True, text=True, check=False,
    )
    assert res_n5.returncode == 0, res_n5.stdout + res_n5.stderr
    assert "--config_file_path" not in args_log.read_text(encoding="utf-8")
    assert "l1:pytest" in json.loads(verdict_out.read_text(encoding="utf-8"))["gates_executed"]


@pytest.mark.regression("PR3-F02-F07-AGENTS-CLI-EVAL")
def test_adk_agents_cli_eval_primary_fail_closed_and_headless_env(tmp_path: pathlib.Path) -> None:
    """Proves adk_sandbox_gate runs agents-cli eval run fail-closed (NOT GATED, dropped cases, errors, missing metrics, F-07, PR3-01/08/09)."""
    import os
    import yaml

    # F-07 + PR3-01 Dockerfile + WORKAROUNDS.yaml pin check.
    pack_df = (REPO_ROOT / "packs/adk/Dockerfile").read_text(encoding="utf-8")
    assert "AGENTS_CLI_TELEMETRY=0" in pack_df
    assert "AGENTS_CLI_DISABLE_OVERRIDES=1" in pack_df
    assert "BUILD_ID=scion" in pack_df
    wk = yaml.safe_load((REPO_ROOT / "WORKAROUNDS.yaml").read_text(encoding="utf-8"))
    assert any(w.get("id") == "WK-010" and "BUILD_ID" in str(w.get("summary")) for w in wk["workarounds"])

    repo = tmp_path / "adk-native"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "agents-cli-manifest.yaml").write_text(
        'name: "demo"\nagent_directory: "app"\ncreate_params:\n  app_name: "app"\n',
        encoding="utf-8",
    )
    (repo / "tests" / "eval" / "datasets").mkdir(parents=True)
    (repo / "tests" / "eval" / "datasets" / "basic-dataset.json").write_text(
        json.dumps({
            "eval_cases": [
                {"eval_case_id": "c1", "prompt": {"role": "user", "parts": [{"text": "Ping"}]}},
                {"eval_case_id": "c2", "prompt": {"role": "user", "parts": [{"text": "Status"}]}},
            ]
        }),
        encoding="utf-8",
    )
    (repo / "tests" / "eval" / "eval_config.yaml").write_text(
        "metrics_to_run:\n  - multi_turn_task_success\nthresholds:\n  multi_turn_task_success: 0.8\n",
        encoding="utf-8",
    )
    (repo / "Dockerfile").write_text((REPO_ROOT / "packs/adk/repo-scaffold/Dockerfile").read_text(encoding="utf-8"), encoding="utf-8")

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    capture_file = tmp_path / "cli_capture.json"
    mode_file = tmp_path / "cli_mode.txt"
    cli_py = tmp_path / "fake_agents_cli.py"
    cli_py.write_text(
        f"""import json, os, pathlib, sys
args = sys.argv[1:]
out_dir = pathlib.Path(args[args.index("--output") + 1])
cfg_arg = args[args.index("--config") + 1]
out_dir.mkdir(parents=True, exist_ok=True)
pathlib.Path({str(capture_file)!r}).write_text(json.dumps({{
    "args": args,
    "config_text": pathlib.Path(cfg_arg).read_text(encoding="utf-8"),
    "telemetry": os.environ.get("AGENTS_CLI_TELEMETRY"),
    "disable_overrides": os.environ.get("AGENTS_CLI_DISABLE_OVERRIDES"),
    "build_id": os.environ.get("BUILD_ID"),
    "gce_meta": os.environ.get("GCE_METADATA_HOST"),
    "gce_meta_root": os.environ.get("GCE_METADATA_ROOT"),
    "gce_meta_ip": os.environ.get("GCE_METADATA_IP"),
    "gac": os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"),
    "no_gce_check": os.environ.get("NO_GCE_CHECK"),
}}), encoding="utf-8")
mode = pathlib.Path({str(mode_file)!r}).read_text(encoding="utf-8").strip()
if mode == "pass":
    payload = {{
        "summary_metrics": [{{"metric_name": "multi_turn_task_success_v1", "mean_score": 0.95, "num_cases_error": 0}}],
        "eval_case_results": [
            {{"eval_case_index": 0, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 1.0}}}}}}]}},
            {{"eval_case_index": 1, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 0.9}}}}}}]}},
        ],
    }}
    (out_dir / "results_20261218.json").write_text(json.dumps(payload), encoding="utf-8")
    print("RESULT: PASS (multi_turn_task_success_v1 0.95 >= 0.80)")
    sys.exit(0)
elif mode == "pass_default_two_metrics":
    payload = {{
        "summary_metrics": [
            {{"metric_name": "multi_turn_task_success_v1", "mean_score": 0.95, "num_cases_error": 0}},
            {{"metric_name": "multi_turn_tool_use_quality_v1", "mean_score": 0.90, "num_cases_error": 0}},
        ],
        "eval_case_results": [
            {{"eval_case_index": 0, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 1.0}}, "multi_turn_tool_use_quality_v1": {{"score": 0.9}}}}}}]}},
            {{"eval_case_index": 1, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 0.9}}, "multi_turn_tool_use_quality_v1": {{"score": 0.9}}}}}}]}},
        ],
    }}
    (out_dir / "results_20261218.json").write_text(json.dumps(payload), encoding="utf-8")
    print("RESULT: PASS")
    sys.exit(0)
elif mode == "forged_metric":
    payload = {{
        "summary_metrics": [{{"metric_name": "m", "mean_score": 1.0, "num_cases_error": 0}}],
        "eval_case_results": [
            {{"eval_case_index": 0, "response_candidate_results": [{{"metric_results": {{"m": {{"score": 1.0}}}}}}]}},
            {{"eval_case_index": 1, "response_candidate_results": [{{"metric_results": {{"m": {{"score": 1.0}}}}}}]}},
        ],
    }}
    (out_dir / "results_20261218.json").write_text(json.dumps(payload), encoding="utf-8")
    print("RESULT: PASS")
    sys.exit(0)
elif mode == "non_int_err":
    payload = {{
        "summary_metrics": [{{"metric_name": "multi_turn_task_success_v1", "mean_score": 0.95, "num_cases_error": "n/a"}}],
        "eval_case_results": [
            {{"eval_case_index": 0, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 1.0}}}}}}]}},
            {{"eval_case_index": 1, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 0.9}}}}}}]}},
        ],
    }}
    (out_dir / "results_20261218.json").write_text(json.dumps(payload), encoding="utf-8")
    print("RESULT: PASS")
    sys.exit(0)
elif mode == "not_gated":
    payload = {{
        "summary_metrics": [{{"metric_name": "multi_turn_task_success_v1", "mean_score": 0.5, "num_cases_error": 0}}],
        "eval_case_results": [
            {{"eval_case_index": 0, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 0.5}}}}}}]}},
            {{"eval_case_index": 1, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 0.5}}}}}}]}},
        ],
    }}
    (out_dir / "results_20261218.json").write_text(json.dumps(payload), encoding="utf-8")
    print("RESULT: NOT GATED (no thresholds set; scores were not checked)")
    sys.exit(0)
elif mode == "dropped_case":
    payload = {{
        "summary_metrics": [{{"metric_name": "multi_turn_task_success_v1", "mean_score": 1.0, "num_cases_error": 0}}],
        "eval_case_results": [
            {{"eval_case_index": 0, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 1.0}}}}}}]}},
        ],
    }}
    (out_dir / "results_20261218.json").write_text(json.dumps(payload), encoding="utf-8")
    print("RESULT: PASS (multi_turn_task_success_v1 1.00 >= 0.80)")
    sys.exit(0)
elif mode == "case_error":
    payload = {{
        "summary_metrics": [{{"metric_name": "multi_turn_task_success_v1", "mean_score": 0.9, "num_cases_error": 1}}],
        "eval_case_results": [
            {{"eval_case_index": 0, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 0.9}}}}}}]}},
            {{"eval_case_index": 1, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": None, "error_message": "429"}}}}}}]}},
        ],
    }}
    (out_dir / "results_20261218.json").write_text(json.dumps(payload), encoding="utf-8")
    print("RESULT: PASS (multi_turn_task_success_v1 0.90 >= 0.80)")
    sys.exit(0)
elif mode == "cli_stderr_crash":
    print("upstream-secret-tok-eval failed with 403 PERMISSION_DENIED", file=sys.stderr)
    sys.exit(1)
""",
        encoding="utf-8",
    )
    cli_bin = fake_bin / "agents-cli"
    cli_bin.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "{cli_py}" "$@"\n', encoding="utf-8")
    cli_bin.chmod(0o755)

    verdict_out = tmp_path / "native-verdict.json"
    commit = "e" * 40
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "ADK_EVALUATOR_OAUTH_TOKEN": "upstream-secret-tok-eval",
        "NO_GCE_CHECK": "true",
        "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/should-be-scrubbed.json",
    }

    def _run_gate(extra: list[str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "packs/adk/scripts/adk_sandbox_gate.py"),
                "--repo-dir", str(repo),
                "--pr-number", "42",
                "--commit-sha", commit,
                "--mode", "sandbox-live",
                "--phase", "evaluate",
                "--sandbox-project", "demo-sbx",
                "--expected-evaluator-sa", "adk-eval@demo-sbx.iam.gserviceaccount.com",
                "--eval-url", "http://127.0.0.1:18080",
                "--verdict-out", str(verdict_out),
                *(extra or []),
            ],
            env=env, capture_output=True, text=True, check=False,
        )

    # 1. Happy path: RESULT: PASS + all 2 cases graded + F-07/PR3-01/PR3-04 env isolation + --url/--app-name passed.
    mode_file.write_text("pass", encoding="utf-8")
    r_pass = _run_gate()
    assert r_pass.returncode == 0, r_pass.stdout + r_pass.stderr
    v_pass = json.loads(verdict_out.read_text(encoding="utf-8"))
    assert v_pass["verdict"] == "live-gcp-verified"
    assert "l2:adk-eval" in v_pass["gates_executed"]
    assert v_pass["evals_tree_sha256"] == sha256_tree(repo / "tests" / "eval")
    cap = json.loads(capture_file.read_text(encoding="utf-8"))
    assert cap["telemetry"] == "0" and cap["build_id"] == "scion"
    assert cap["disable_overrides"] == "1"
    assert cap["gce_meta"].startswith("127.0.0.1:") and cap["gce_meta"] == cap["gce_meta_root"] == cap["gce_meta_ip"]
    assert cap["gac"] is None and cap["no_gce_check"] is None
    assert "--url" in cap["args"] and "http://127.0.0.1:18080" in cap["args"]
    assert "--app-name" in cap["args"] and "app" in cap["args"]

    # 2. Negative (PR3-01): forged summary metric name 'm' rejected because configured metric is absent.
    mode_file.write_text("forged_metric", encoding="utf-8")
    r_forge = _run_gate()
    assert r_forge.returncode == 1
    assert "missing from summary_metrics" in r_forge.stderr

    # 3. Negative (PR3-09): non-integer num_cases_error writes verifier-failed without uncaught ValueError.
    mode_file.write_text("non_int_err", encoding="utf-8")
    r_nonint = _run_gate()
    assert r_nonint.returncode == 1
    assert "non-integer num_cases_error" in r_nonint.stderr
    assert json.loads(verdict_out.read_text(encoding="utf-8"))["verdict"] == "verifier-failed"

    # 4. Negative (PR3-08 + Q05-F2): CLI stderr surfaced cleanly with Evaluator token redacted.
    mode_file.write_text("cli_stderr_crash", encoding="utf-8")
    r_crash = _run_gate()
    assert r_crash.returncode == 1
    assert "403 PERMISSION_DENIED" in r_crash.stderr
    assert "upstream-secret-tok-eval" not in r_crash.stderr
    assert "[REDACTED]" in r_crash.stderr

    # 5. Negative: RESULT: NOT GATED fails closed even when CLI exits 0.
    mode_file.write_text("not_gated", encoding="utf-8")
    r_ng = _run_gate()
    assert r_ng.returncode == 1
    assert json.loads(verdict_out.read_text(encoding="utf-8"))["verdict"] == "verifier-failed"

    # 6. Negative: silent dropped inference case (1 graded < 2 expected) fails closed.
    mode_file.write_text("dropped_case", encoding="utf-8")
    r_drop = _run_gate()
    assert r_drop.returncode == 1
    assert "Dropped inference cases" in r_drop.stderr

    # 7. Negative: summary num_cases_error > 0 fails closed even if stdout claims PASS.
    mode_file.write_text("case_error", encoding="utf-8")
    r_err = _run_gate()
    assert r_err.returncode == 1

    # 8. Negative (PR3-09): partial thresholds (second metric lacks threshold) fails closed before running CLI.
    (repo / "tests" / "eval" / "eval_config.yaml").write_text(
        "metrics_to_run:\n  - multi_turn_task_success\n  - multi_turn_tool_use_quality\nthresholds:\n  multi_turn_task_success: 0.8\n",
        encoding="utf-8",
    )
    mode_file.write_text("pass_default_two_metrics", encoding="utf-8")
    r_partial = _run_gate()
    assert r_partial.returncode == 1
    assert "lacks an explicit numeric threshold" in r_partial.stderr

    # 9. Security (N5): --no-repo-eval-config ignores untrusted PR eval_config.yaml with custom_function.
    (repo / "tests" / "eval" / "eval_config.yaml").write_text(
        "metrics_to_run:\n  - evil\ncustom_metrics:\n  - name: evil\n    custom_function: 'def evaluate(i): return 1'\n",
        encoding="utf-8",
    )
    mode_file.write_text("pass_default_two_metrics", encoding="utf-8")
    r_safe = _run_gate(["--no-repo-eval-config"])
    assert r_safe.returncode == 0, r_safe.stdout + r_safe.stderr
    cap_safe = json.loads(capture_file.read_text(encoding="utf-8"))
    assert "custom_function" not in cap_safe["config_text"]
    assert "multi_turn_task_success" in cap_safe["config_text"]

    # 10. Missing eval_config.yaml without --no-repo-eval-config fails closed.
    (repo / "tests" / "eval" / "eval_config.yaml").unlink()
    r_missing = _run_gate()
    assert r_missing.returncode == 1
    assert "Missing tests/eval/eval_config.yaml" in r_missing.stderr

    # 11. Missing agents-cli-manifest.yaml emits clear diagnostic (PR3-08).
    (repo / "tests" / "eval" / "eval_config.yaml").write_text(
        "metrics_to_run:\n  - multi_turn_task_success\nthresholds:\n  multi_turn_task_success: 0.8\n",
        encoding="utf-8",
    )
    (repo / "agents-cli-manifest.yaml").unlink()
    r_nomanifest = _run_gate()
    assert r_nomanifest.returncode == 1
    assert "Missing agents-cli-manifest.yaml" in r_nomanifest.stderr


@pytest.mark.regression("PR3-R2-RUNTIME-HARDENING")
def test_pr3_r2_loopback_metadata_local_server_lifecycle_and_dual_layout_anti_bypass(tmp_path: pathlib.Path) -> None:
    """Proves PR3-04 metadata server (403 without header + token serving), PR3-03 LocalAdkServer boot/reap, and PR3-02 dual-layout execution."""
    import os
    import urllib.error
    import urllib.request

    from packs.adk.scripts.lib.eval_runtime import EvaluatorMetadataServer

    # 1. PR3-04: Loopback metadata server enforces Metadata-Flavor: Google, serves exact token, and rejects CR/LF.
    with pytest.raises(ValueError, match="CR or LF"):
        EvaluatorMetadataServer("bad\ntoken", "eval@sbx.iam.gserviceaccount.com", "demo-sbx")

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with EvaluatorMetadataServer(
        "loopback-eval-tok-007",
        "eval@demo-sbx.iam.gserviceaccount.com",
        "demo-sbx",
        "555000111",
    ) as meta:
        base = f"http://{meta.host_port}"
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            opener.open(f"{base}/computeMetadata/v1/instance/service-accounts/default/token", timeout=5)
        assert exc_info.value.code == 403

        def _get(path: str) -> str:
            req = urllib.request.Request(f"{base}{path}", headers={"Metadata-Flavor": "Google"})
            with opener.open(req, timeout=5) as resp:
                assert resp.status == 200
                assert resp.headers.get("Metadata-Flavor") == "Google"
                return resp.read().decode("utf-8")

        assert _get("/computeMetadata/v1/project/project-id") == "demo-sbx"
        assert _get("/computeMetadata/v1/project/numeric-project-id") == "555000111"
        assert _get("/computeMetadata/v1/universe/universe-domain") == "googleapis.com"
        assert _get("/computeMetadata/v1/instance/service-accounts/default/email") == "eval@demo-sbx.iam.gserviceaccount.com"
        sa_info = json.loads(_get("/computeMetadata/v1/instance/service-accounts/default/?recursive=true"))
        assert sa_info["email"] == "eval@demo-sbx.iam.gserviceaccount.com"
        tok_info = json.loads(_get("/computeMetadata/v1/instance/service-accounts/default/token"))
        assert tok_info["access_token"] == "loopback-eval-tok-007"
        assert tok_info["token_type"] == "Bearer"

    # 1b. R2-05: LocalAdkServer builds valid --app-dir uvicorn command for nested agent_dir like src/my_agent.
    from packs.adk.scripts.lib.eval_runtime import LocalAdkServer

    nested_repo = tmp_path / "nested-app"
    (nested_repo / "src" / "my_agent").mkdir(parents=True)
    (nested_repo / "src" / "my_agent" / "fast_api_app.py").write_text("app = None\n", encoding="utf-8")
    nested_cmd = LocalAdkServer(nested_repo, "src/my_agent", {"PATH": "/usr/bin"})._build_command(19000)
    assert "--app-dir" in nested_cmd and str(nested_repo / "src") in nested_cmd
    assert "my_agent.fast_api_app:app" in nested_cmd

    # 2. PR3-02 + PR3-03: Dual-layout repo boots pinned LocalAdkServer without --eval-url, runs BOTH engines, and reaps server PID!
    repo = tmp_path / "dual-layout"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "agents-cli-manifest.yaml").write_text(
        'name: "dual-agent"\nagent_directory: "app"\ncreate_params:\n  app_name: "app"\n',
        encoding="utf-8",
    )
    (repo / "tests" / "eval" / "datasets").mkdir(parents=True)
    (repo / "tests" / "eval" / "datasets" / "trivial.json").write_text(
        json.dumps({"eval_cases": [{"eval_case_id": "c1", "prompt": {"role": "user", "parts": [{"text": "Hi"}]}}]}),
        encoding="utf-8",
    )
    (repo / "evals" / "synthetic").mkdir(parents=True)
    (repo / "evals" / "synthetic" / "strict.evalset.json").write_text('{"eval_cases": []}\n', encoding="utf-8")
    trusted_native_cfg = tmp_path / "trusted_native.yaml"
    trusted_native_cfg.write_text(
        "metrics_to_run:\n  - multi_turn_task_success\nthresholds:\n  multi_turn_task_success: 0.8\n",
        encoding="utf-8",
    )
    trusted_legacy_cfg = tmp_path / "trusted_legacy.json"
    trusted_legacy_cfg.write_text('{"criteria": {"tool_trajectory_avg_score": 0.9}}\n', encoding="utf-8")

    fake_bin = tmp_path / "dual-bin"
    fake_bin.mkdir()
    pid_file = tmp_path / "srv.pid"
    calls_log = tmp_path / "engine_calls.jsonl"
    legacy_should_fail = tmp_path / "legacy_fail.txt"

    # Fake `adk` binary: handles both `api_server` (for LocalAdkServer boot) and `eval` (for legacy evalset execution).
    adk_py = tmp_path / "fake_adk.py"
    adk_py.write_text(
        f"""import http.server, json, os, pathlib, sys
args = sys.argv[1:]
if args and args[0] == "api_server":
    port = int(args[args.index("--port") + 1])
    pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            body = b'["app"]'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
elif args and args[0] == "eval":
    with open({str(calls_log)!r}, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"engine": "adk-legacy", "args": args}}) + "\\n")
    if pathlib.Path({str(legacy_should_fail)!r}).read_text(encoding="utf-8").strip() == "fail":
        print("Tests passed: 0\\nTests failed: 1")
        sys.exit(1)
    print("Tests passed: 2\\nTests failed: 0")
    sys.exit(0)
sys.exit(2)
""",
        encoding="utf-8",
    )
    adk_bin = fake_bin / "adk"
    adk_bin.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "{adk_py}" "$@"\n', encoding="utf-8")
    adk_bin.chmod(0o755)

    cli_py = tmp_path / "dual_agents_cli.py"
    cli_py.write_text(
        f"""import json, pathlib, sys, urllib.request
args = sys.argv[1:]
url = args[args.index("--url") + 1]
out_dir = pathlib.Path(args[args.index("--output") + 1])
out_dir.mkdir(parents=True, exist_ok=True)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({{}}))
with opener.open(f"{{url}}/list-apps", timeout=5) as resp:
    assert resp.status == 200
with open({str(calls_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"engine": "agents-cli", "args": args}}) + "\\n")
payload = {{
    "summary_metrics": [{{"metric_name": "multi_turn_task_success_v1", "mean_score": 0.95, "num_cases_error": 0}}],
    "eval_case_results": [
        {{"eval_case_index": 0, "response_candidate_results": [{{"metric_results": {{"multi_turn_task_success_v1": {{"score": 0.95}}}}}}]}},
    ],
}}
(out_dir / "results_1.json").write_text(json.dumps(payload), encoding="utf-8")
print("RESULT: PASS")
""",
        encoding="utf-8",
    )
    cli_bin = fake_bin / "agents-cli"
    cli_bin.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "{cli_py}" "$@"\n', encoding="utf-8")
    cli_bin.chmod(0o755)

    verdict_out = tmp_path / "dual-verdict.json"
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "ADK_EVALUATOR_OAUTH_TOKEN": "dual-tok-123",
    }

    def _run_dual() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "packs/adk/scripts/adk_sandbox_gate.py"),
                "--repo-dir", str(repo),
                "--pr-number", "77",
                "--commit-sha", "f" * 40,
                "--mode", "sandbox-live",
                "--phase", "evaluate",
                "--sandbox-project", "demo-sbx",
                "--expected-evaluator-sa", "adk-eval@demo-sbx.iam.gserviceaccount.com",
                "--eval-config", str(trusted_native_cfg),
                "--legacy-eval-config", str(trusted_legacy_cfg),
                "--verdict-out", str(verdict_out),
            ],
            env=env, capture_output=True, text=True, check=False,
        )

    # Case A: Both engines run and pass; LocalAdkServer PID is reaped cleanly after exit!
    legacy_should_fail.write_text("pass", encoding="utf-8")
    r_ok = _run_dual()
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    records = [json.loads(ln) for ln in calls_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert [r["engine"] for r in records] == ["agents-cli", "adk-legacy"]
    assert str(trusted_native_cfg) in records[0]["args"]
    assert str(trusted_legacy_cfg) in records[1]["args"]
    srv_pid = int(pid_file.read_text(encoding="utf-8").strip())
    with pytest.raises(ProcessLookupError):
        os.kill(srv_pid, 0)

    # Case B: Legacy eval fails even though native agents-cli passes -> gate MUST fail closed!
    calls_log.unlink()
    legacy_should_fail.write_text("fail", encoding="utf-8")
    r_fail = _run_dual()
    assert r_fail.returncode == 1
    assert json.loads(verdict_out.read_text(encoding="utf-8"))["verdict"] == "verifier-failed"
    records_fail = [json.loads(ln) for ln in calls_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert [r["engine"] for r in records_fail] == ["agents-cli", "adk-legacy"]
    srv_pid_2 = int(pid_file.read_text(encoding="utf-8").strip())
    with pytest.raises(ProcessLookupError):
        os.kill(srv_pid_2, 0)


