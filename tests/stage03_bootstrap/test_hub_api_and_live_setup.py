"""Stage 03 Hub REST API helpers, Dockerless project creation, broker attach, and live-setup hardening tests."""
from __future__ import annotations

import http.server
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import threading
from typing import Any

import pytest
import yaml

from tests.helpers.fake_cli import write_executable
from tests.helpers.paths import REPO_ROOT

ONBOARD_CLI = REPO_ROOT / "core-gcp-fde" / "scripts" / "factory_onboard.py"
BOOTSTRAP_SH = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "bootstrap-hub-project.sh"
HUB_API_SH = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
DELTA_WATCHER_TF = REPO_ROOT / "deploy" / "01-landing-zone" / "delta_watcher.tf"


def _run_bash(snippet: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Sources hub_api.sh and executes snippet under set -euo pipefail."""
    script = f'set -euo pipefail\nsource "{HUB_API_SH}"\n{snippet}\n'
    return subprocess.run(
        ["bash", "-c", script],
        env=env or dict(os.environ),
        text=True,
        capture_output=True,
        timeout=20,
    )


def _make_git_repo(repo: pathlib.Path, remote_url: str = "https://github.com/example-org/demo-app.git") -> None:
    """Initializes a minimal local Git repository with a configured origin URL."""
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Demo Repo\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", remote_url], cwd=repo, check=True, capture_output=True)


def _v2_profile(
    missing_binaries: list[str] | None = None,
    heavy_test_binaries: list[str] | None = None,
    existing_hub: bool = True,
) -> dict[str, Any]:
    """Builds a valid Wave 2 unified factory profile dict for onboarding tests."""
    return {
        "schema_version": "2",
        "slug": "demo-app",
        "pack": "generic",
        "pack_version": "0.6.0",
        "confirmed_by": "Demo PO",
        "existing_hub": existing_hub,
        "mode": "ci-only",
        "deploy_target": "none",
        "diversity_profile": "cross-model",
        "autonomy": "supervised",
        "git_support_tier": "native_github",
        "mission": "Deliver a minimal API service with automated verification.",
        "non_goals": ["No production database migrations in sandbox"],
        "roster": {
            "preset": "lean",
            "enabled_roles": ["coordinator", "developer"],
            "disabled_roles": ["code-reviewer", "test-engineer", "security-auditor"],
            "reviewer_replicas": 1,
        },
        "limits": {
            "default_max_duration": "15m",
            "default_max_turns": 12,
            "default_max_model_calls": 20,
            "auto_suspend_idle": True,
        },
        "git_flow": {
            "base_branch": "main",
            "branch_pattern": "feat/<issue>-<slug>",
            "commit_convention": "conventional-commits",
            "ci_platform": "none",
        },
        "commands": {"build": "", "lint": "python3 -m compileall -q .", "test": "python3 -m compileall -q .", "e2e": ""},
        "missing_binaries": missing_binaries or [],
        "heavy_test_binaries": heavy_test_binaries or [],
        "invariants": ["Never commit credentials or modify sibling factory resources."],
        "waves": [],
        "wave_0": [],
    }


def _write_minimal_kit(kit_dir: pathlib.Path) -> None:
    """Creates a minimal offline Release Kit fixture with realistic Scion v0.4 templates."""
    coord_dir = kit_dir / "templates" / "sw-coordinator"
    dev_dir = kit_dir / "templates" / "sw-developer"
    coord_dir.mkdir(parents=True, exist_ok=True)
    dev_dir.mkdir(parents=True, exist_ok=True)
    (coord_dir / "scion-agent.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "1",
                "description": "sw-coordinator specialist (base: coordinator, hub role: full, SA slot: coordinator)",
                "agent_instructions": "agents.md",
                "system_prompt": "system-prompt.md",
                "skills": [],
                "max_duration": "0s",
                "max_turns": 400,
                "max_model_calls": 800,
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (dev_dir / "scion-agent.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "1",
                "description": "sw-developer specialist (base: developer, hub role: baseline, SA slot: worker)",
                "agent_instructions": "agents.md",
                "system_prompt": "system-prompt.md",
                "skills": [],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (kit_dir / "skills").mkdir(parents=True, exist_ok=True)
    manifest = {
        "pack": "generic",
        "pack_prefix": "sw",
        "pack_version": "0.6.0",
        "scion_tested": ["v0.4.0-preview.4"],
        "templates": [
            {"name": "sw-coordinator", "base_role": "coordinator", "hub_role": "full"},
            {"name": "sw-developer", "base_role": "developer", "hub_role": "baseline"},
        ],
        "skills": [],
        "images": {},
    }
    (kit_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def _write_scion_stub(
    bin_dir: pathlib.Path,
    log_path: pathlib.Path,
    *,
    experiments_json: str = '[{"name":"lifecycle.never_suspend","enabled":true}]',
    experiments_rc: int = 0,
    allow_enable: bool = False,
    fail_project_settings: bool = False,
    project_settings_json: str = "{}",
    capture_templates_dir: pathlib.Path | None = None,
) -> None:
    """Writes a deterministic scion CLI stub simulating experiment payloads and project settings behavior."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "scion"
    exp_file = bin_dir / "experiments.json"
    exp_file.write_text(experiments_json, encoding="utf-8")
    ps_file = bin_dir / "project_settings.json"
    ps_file.write_text(project_settings_json, encoding="utf-8")
    capture_snippet = ""
    if capture_templates_dir is not None:
        capture_templates_dir.mkdir(parents=True, exist_ok=True)
        capture_snippet = f"""
  *"templates sync "*)
    if [[ -f "$3/scion-agent.yaml" ]]; then
      cp "$3/scion-agent.yaml" "{capture_templates_dir}/$5.yaml"
    fi
    exit 0
    ;;
"""
    stub.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{log_path}"
case "$*" in
  version)
    echo "scion v0.4.0-preview.4 (commit stub)"
    exit 0
    ;;
  "help start")
    echo "  --never-suspend  Exempt agent from automatic suspension"
    exit 0
    ;;
  *"hub experiments list"*)
    if [[ "{experiments_rc}" -ne 0 ]]; then
      echo "Error: unauthorized" >&2
      exit {experiments_rc}
    fi
    cat "{exp_file}"
    exit 0
    ;;
  *"hub experiments enable lifecycle.never_suspend"*)
    if [[ "{str(allow_enable).lower()}" == "true" ]]; then
      echo '[{{"name":"lifecycle.never_suspend","enabled":true}}]' > "{exp_file}"
      echo "Enabled lifecycle.never_suspend"
      exit 0
    fi
    echo "Error: 403 forbidden" >&2
    exit 1
    ;;
  *"project settings get"*)
    if [[ "{str(fail_project_settings).lower()}" == "true" ]]; then
      echo "Error: unauthorized project settings read" >&2
      exit 1
    fi
    cat "{ps_file}"
    exit 0
    ;;
  *"project settings set"*|*"project settings unset"*)
    if [[ "{str(fail_project_settings).lower()}" == "true" ]]; then
      echo "Error: unsupported project setting" >&2
      exit 1
    fi
    exit 0
    ;;{capture_snippet}
  *"hub status"*)
    echo "Hub Status: healthy"
    exit 0
    ;;
  *"--format json list"*|*"--format json project skills list"*|*"--format json schedule list"*|*"--format json service-accounts list"*)
    echo "[]"
    exit 0
    ;;
  *"service-accounts add"*)
    echo '{{"id":"sa-stub-1"}}'
    exit 0
    ;;
  *"service-accounts verify"*)
    echo '{{"verified":true}}'
    exit 0
    ;;
  *)
    exit 0
    ;;
esac
""",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)


def _start_mock_hub(state: dict[str, Any]) -> tuple[http.server.ThreadingHTTPServer, int]:
    """Starts a configurable loopback mock Scion Hub server for Stage 03 REST tests."""

    class MockHubHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _respond(self, code: int, payload: Any) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            state["requests"].append(("GET", self.path, None))
            if self.path.startswith("/api/v1/projects"):
                status = int(state.get("projects_get_status", 200))
                if status != 200:
                    self._respond(status, {"error": "unauthorized"})
                    return
                if "pageToken=page2" in self.path:
                    self._respond(200, {"projects": state.get("projects_page2", [])})
                elif state.get("projects_page2"):
                    self._respond(200, {"projects": state.get("projects", []), "nextPageToken": "page2"})
                else:
                    self._respond(200, {"projects": state.get("projects", [])})
                return
            if self.path == "/api/v1/runtime-brokers":
                self._respond(200, {"brokers": state.get("brokers", [])})
                return
            self._respond(200, {})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            payload = json.loads(raw)
            state["requests"].append(("POST", self.path, payload))
            if self.path == "/api/v1/projects":
                status = int(state.get("projects_post_status", 200))
                if status != 200:
                    self._respond(status, {"error": "conflict"})
                    return
                self._respond(200, {"id": state["created_project_id"], "slug": payload.get("name", "demo-app")})
                return
            self._respond(200, {"ok": True})

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockHubHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def test_validate_uuid_and_hub_url_guards() -> None:
    """Confirms UUID and URL validators accept valid inputs and reject traversal or plaintext remote HTTP."""
    ok_uuid = _run_bash('validate_uuid_or_fail "123e4567-e89b-12d3-a456-426614174000" "test"')
    assert ok_uuid.returncode == 0

    bad_uuid = _run_bash('validate_uuid_or_fail "../../etc/passwd" "test"')
    assert bad_uuid.returncode != 0 and "Invalid Hub project UUID" in bad_uuid.stderr

    ok_https = _run_bash('validate_hub_url_for_api "https://hub.example.com"')
    assert ok_https.returncode == 0
    ok_loop = _run_bash('validate_hub_url_for_api "http://127.0.0.1:8080"')
    assert ok_loop.returncode == 0

    bad_http = _run_bash('validate_hub_url_for_api "http://hub.example.com"')
    assert bad_http.returncode != 0 and "insecure Hub URL" in bad_http.stderr


def test_fetch_all_hub_projects_follows_pagination_and_keeps_token_out_of_argv(tmp_path: pathlib.Path) -> None:
    """Confirms hub_api_request passes Bearer token via curl -K config file and paginates projects."""
    fake_bin = tmp_path / "bin"
    argv_log = tmp_path / "curl_argv.log"
    write_executable(
        fake_bin / "curl",
        f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "{argv_log}"
out_file=""
url=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -o) out_file="$2"; shift 2 ;;
    -K|-X|-w|-H|--max-time|--connect-timeout|--retry|--retry-delay|--data-raw) shift 2 ;;
    http*) url="$1"; shift ;;
    *) shift ;;
  esac
done
if [[ "$url" == *"pageToken=p2"* ]]; then
  printf '{{"projects":[{{"id":"b2c3d4e5-f6a7-4b8c-9d0e-1f2a3b4c5d6e","slug":"beta"}}]}}' > "$out_file"
else
  printf '{{"projects":[{{"id":"a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d","slug":"alpha"}}],"nextPageToken":"p2"}}' > "$out_file"
fi
printf '200'
""",
    )
    env = dict(os.environ, PATH=f"{fake_bin}:{os.environ.get('PATH', '')}")
    res = _run_bash(
        """
HUB_URL="https://hub.example.com"
SCION_HUB_TOKEN="super-secret-bearer-token"
fetch_all_hub_projects
""",
        env=env,
    )
    assert res.returncode == 0, res.stderr
    assert '"slug":"alpha"' in res.stdout and '"slug":"beta"' in res.stdout
    assert "super-secret-bearer-token" not in argv_log.read_text(encoding="utf-8")


def test_check_never_suspend_experiment_handles_object_and_array_payloads(tmp_path: pathlib.Path) -> None:
    """Confirms check_never_suspend_experiment succeeds on enabled array/map payloads and fails closed on disabled."""
    fake_bin = tmp_path / "bin"
    write_executable(
        fake_bin / "scion",
        """#!/usr/bin/env bash
if [[ "$1" == "help" && "$2" == "start" ]]; then
  echo "--never-suspend"
  exit 0
fi
if [[ "$1" == "hub" && "$2" == "experiments" && "$3" == "list" ]]; then
  echo "$FAKE_EXP_JSON"
  exit 0
fi
""",
    )
    base_env = dict(os.environ, PATH=f"{fake_bin}:{os.environ.get('PATH', '')}")

    for payload in (
        '[{"name":"lifecycle.never_suspend","enabled":true}]',
        '{"experiments":{"lifecycle.never_suspend":{"state":"enabled"}}}',
    ):
        env = dict(base_env, FAKE_EXP_JSON=payload)
        res = _run_bash('HUB_URL="https://hub.example.com"\ncheck_never_suspend_experiment check', env=env)
        assert res.returncode == 0, res.stderr

    env_off = dict(base_env, FAKE_EXP_JSON='[{"name":"lifecycle.never_suspend","enabled":false}]')
    res_off = _run_bash('HUB_URL="https://hub.example.com"\ncheck_never_suspend_experiment check', env=env_off)
    assert res_off.returncode != 0 and "PREFLIGHT FAILED" in res_off.stderr


def test_emit_allows_omitted_pack_image_when_no_missing_or_heavy_binaries(tmp_path: pathlib.Path) -> None:
    """Confirms emit allows omitted --pack-image on clean repos and fails closed on missing or heavy binaries (L10)."""
    repo = tmp_path / "clean-repo"
    _make_git_repo(repo)
    prof_clean = tmp_path / "profile_clean.yaml"
    prof_clean.write_text(yaml.safe_dump(_v2_profile(), sort_keys=False), encoding="utf-8")

    res_ok = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "emit", "--repo", str(repo), "--profile", str(prof_clean)],
        capture_output=True, text=True,
    )
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert (repo / ".factory" / "factory.yaml").is_file()

    for label, kwargs in (
        ("missing", {"missing_binaries": ["ruff"]}),
        ("heavy", {"heavy_test_binaries": ["playwright"]}),
    ):
        repo_need = tmp_path / f"need-df-{label}"
        _make_git_repo(repo_need)
        prof_need = tmp_path / f"profile_{label}.yaml"
        prof_need.write_text(yaml.safe_dump(_v2_profile(**kwargs), sort_keys=False), encoding="utf-8")
        res_fail = subprocess.run(
            [sys.executable, str(ONBOARD_CLI), "emit", "--repo", str(repo_need), "--profile", str(prof_need)],
            capture_output=True, text=True,
        )
        assert res_fail.returncode == 1, f"Expected fail-closed for {label}"
        assert "--pack-image" in res_fail.stdout


def test_preflight_never_suspend_fails_closed_across_json_shapes_and_dedicated_hub_note(tmp_path: pathlib.Path) -> None:
    """Confirms M2 fail-closed experiment parsing across all shapes and L4 dedicated-Hub preflight note."""
    kit_dir = tmp_path / "kit"
    _write_minimal_kit(kit_dir)

    fail_cases = [
        ("bool_false", '[{"name":"lifecycle.never_suspend","enabled":false}]', 0),
        ("state_disabled", '[{"id":"lifecycle.never_suspend","state":"disabled"}]', 0),
        ("missing_entry", '[{"name":"web.decisions","enabled":true}]', 0),
        ("cli_error", "", 1),
    ]
    for label, payload, rc in fail_cases:
        bin_dir = tmp_path / f"bin_{label}"
        _write_scion_stub(bin_dir, tmp_path / f"log_{label}", experiments_json=payload, experiments_rc=rc)
        env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
        res = subprocess.run(
            [str(BOOTSTRAP_SH), "preflight", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080"],
            capture_output=True, text=True, env=env,
        )
        assert res.returncode == 1, f"Case {label} failed open: {res.stdout} {res.stderr}"
        assert "lifecycle.never_suspend" in res.stderr

    ded_repo = tmp_path / "ded-repo"
    _make_git_repo(ded_repo)
    (ded_repo / ".factory").mkdir(parents=True)
    (ded_repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump(_v2_profile(existing_hub=False), sort_keys=False), encoding="utf-8",
    )
    bin_ded = tmp_path / "bin_ded"
    _write_scion_stub(bin_ded, tmp_path / "log_ded", experiments_json='[{"name":"lifecycle.never_suspend","enabled":false}]')
    env = dict(os.environ, PATH=f"{bin_ded}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}")
    res_ded = subprocess.run(
        [str(BOOTSTRAP_SH), "preflight", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080", "--repo", str(ded_repo)],
        capture_output=True, text=True, env=env,
    )
    assert res_ded.returncode == 0, res_ded.stdout + res_ded.stderr
    assert "Dedicated Hub (existing_hub=false)" in res_ded.stdout


def test_apply_dockerless_link_pagination_limits_and_explicit_experiment_enable(tmp_path: pathlib.Path) -> None:
    """Confirms Dockerless creation, broker attach, pagination (M8), M3 opt-in auto-enable, and L5 clean env handling."""
    kit_dir = tmp_path / "kit"
    _write_minimal_kit(kit_dir)
    repo = tmp_path / "demo-app"
    _make_git_repo(repo, "https://github.com/example-org/demo-app.git")
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump(_v2_profile(existing_hub=True), sort_keys=False), encoding="utf-8",
    )
    (repo / ".factory" / "coordinator-bootstrap-brief.md").write_text("# Brief\nStandby.\n", encoding="utf-8")

    project_uuid = "11111111-aaaa-4bbb-8ccc-555555555555"
    broker_uuid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    state: dict[str, Any] = {
        "requests": [],
        "projects": [{"id": "22222222-aaaa-4bbb-8ccc-555555555555", "slug": "other-app", "gitRemote": "https://github.com/example-org/demo-app.git"}],
        "projects_page2": [{"id": "33333333-aaaa-4bbb-8ccc-555555555555", "slug": "third-app"}],
        "brokers": [{"id": broker_uuid, "colocated": True}],
        "created_project_id": project_uuid,
    }
    server, port = _start_mock_hub(state)
    try:
        bin_dir = tmp_path / "bin"
        log_path = tmp_path / "scion.log"
        captured_tpls = tmp_path / "captured-tpls"
        _write_scion_stub(
            bin_dir, log_path,
            experiments_json='[{"name":"lifecycle.never_suspend","enabled":false}]',
            allow_enable=True,
            project_settings_json='{"defaultMaxDuration":"15m","defaultMaxTurns":12,"defaultMaxModelCalls":20}',
            capture_templates_dir=captured_tpls,
        )
        env = dict(
            os.environ,
            PATH=f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}",
            SCION_HUB_TOKEN="fake-federated-token",
        )
        env.pop("SCION_HUB_PROJECT_ID", None)

        res_blocked = subprocess.run(
            [str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", f"http://127.0.0.1:{port}", "--repo", str(repo), "--allow-unpushed-factory"],
            capture_output=True, text=True, env=env,
        )
        assert res_blocked.returncode == 1
        assert "lifecycle.never_suspend" in res_blocked.stderr
        assert "hub experiments enable" not in log_path.read_text(encoding="utf-8")

        res_ok = subprocess.run(
            [str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", f"http://127.0.0.1:{port}", "--repo", str(repo), "--allow-unpushed-factory", "--allow-hub-experiment-enable"],
            capture_output=True, text=True, env=env,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert "Inherited SCION_HUB_PROJECT_ID" not in res_ok.stderr
    assert f"ATTACHED RUNTIME BROKER: {broker_uuid}" in res_ok.stdout
    settings_txt = (repo / ".scion" / "settings.yaml").read_text(encoding="utf-8")
    assert project_uuid in settings_txt
    assert ("GET", "/api/v1/projects?pageToken=page2", None) in state["requests"]
    assert ("POST", "/api/v1/projects", {"name": "demo-app", "gitRemote": "https://github.com/example-org/demo-app.git"}) in state["requests"]
    assert ("POST", f"/api/v1/projects/{project_uuid}/providers", {"brokerId": broker_uuid}) in state["requests"]

    scion_calls = log_path.read_text(encoding="utf-8")
    assert "hub experiments enable lifecycle.never_suspend" in scion_calls
    assert "hub settings set default_max_duration" not in scion_calls
    # ADR-019: shared Hubs never stamp project defaultMax* (which clamp orchestrators); they unset legacy clamps and stamp worker templates.
    assert "project settings set" not in scion_calls or "default_max_" not in scion_calls
    assert f"project settings unset --project={project_uuid} default_max_duration default_max_turns default_max_model_calls" in scion_calls
    dev_tpl = yaml.safe_load((captured_tpls / "sw-developer.yaml").read_text(encoding="utf-8"))
    assert dev_tpl["max_duration"] == "15m"
    assert dev_tpl["max_turns"] == 12
    assert dev_tpl["max_model_calls"] == 20
    coord_tpl = yaml.safe_load((captured_tpls / "sw-coordinator.yaml").read_text(encoding="utf-8"))
    assert coord_tpl["max_duration"] == "0s"
    assert coord_tpl["max_turns"] == 400
    assert coord_tpl["max_model_calls"] == 800
    assert "--never-suspend" in scion_calls


def test_apply_security_guards_symlink_ambiguous_broker_http_error_and_limits_fail_closed(tmp_path: pathlib.Path) -> None:
    """Locks H1 dangling symlink refusal, H2 pre-existing project confirmation, M1 fail-closed HTTP/limits, M4 broker ambiguity, and L1 URL scheme."""
    kit_dir = tmp_path / "kit"
    _write_minimal_kit(kit_dir)

    repo_sym = tmp_path / "sym-repo"
    _make_git_repo(repo_sym)
    (repo_sym / ".factory").mkdir(parents=True)
    (repo_sym / ".factory" / "factory.yaml").write_text(yaml.safe_dump(_v2_profile(), sort_keys=False), encoding="utf-8")
    victim = tmp_path / "outside-victim.txt"
    (repo_sym / ".scion").mkdir()
    (repo_sym / ".scion" / "settings.yaml").symlink_to(victim)

    bin_dir = tmp_path / "bin"
    _write_scion_stub(bin_dir, tmp_path / "scion.log", experiments_json='[{"name":"lifecycle.never_suspend","enabled":true}]')
    base_env = dict(
        os.environ,
        PATH=f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}",
        SCION_HUB_TOKEN="fake-token",
    )
    base_env.pop("SCION_HUB_PROJECT_ID", None)

    res_sym = subprocess.run(
        [str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080", "--repo", str(repo_sym), "--allow-unpushed-factory", "--no-start-coordinator"],
        capture_output=True, text=True, env=base_env,
    )
    assert res_sym.returncode == 1
    assert "INV-17" in res_sym.stderr
    assert not victim.exists()

    repo_http = tmp_path / "http-repo"
    _make_git_repo(repo_http)
    (repo_http / ".factory").mkdir(parents=True)
    (repo_http / ".factory" / "factory.yaml").write_text(yaml.safe_dump(_v2_profile(), sort_keys=False), encoding="utf-8")
    res_http = subprocess.run(
        [str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://hub.example.com:8080", "--repo", str(repo_http), "--allow-unpushed-factory", "--no-start-coordinator"],
        capture_output=True, text=True, env=base_env,
    )
    assert res_http.returncode == 1
    assert "insecure Hub URL" in res_http.stderr

    state: dict[str, Any] = {
        "requests": [],
        "projects_get_status": 401,
        "projects": [],
        "brokers": [{"id": "b-1", "name": "team-a"}, {"id": "b-2", "name": "team-b"}],
        "created_project_id": "44444444-aaaa-4bbb-8ccc-555555555555",
    }
    server, port = _start_mock_hub(state)
    try:
        res_401 = subprocess.run(
            [str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", f"http://127.0.0.1:{port}", "--repo", str(repo_http), "--allow-unpushed-factory", "--no-start-coordinator"],
            capture_output=True, text=True, env=base_env,
        )
        assert res_401.returncode == 1
        assert "HTTP 401" in res_401.stderr
        assert "APPLY COMPLETE" not in res_401.stdout

        state["projects_get_status"] = 200
        state["projects"] = [{"id": "44444444-aaaa-4bbb-8ccc-555555555555", "slug": "demo-app", "gitRemote": "https://github.com/example-org/demo-app.git"}]
        res_existing = subprocess.run(
            [str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", f"http://127.0.0.1:{port}", "--repo", str(repo_http), "--allow-unpushed-factory", "--no-start-coordinator"],
            capture_output=True, text=True, env=base_env,
        )
        assert res_existing.returncode == 1
        assert "Pass --project 'demo-app' explicitly" in res_existing.stderr

        res_ambig = subprocess.run(
            [str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", f"http://127.0.0.1:{port}", "--repo", str(repo_http), "--project", "demo-app", "--allow-unpushed-factory", "--no-start-coordinator"],
            capture_output=True, text=True, env=base_env,
        )
        assert res_ambig.returncode == 1
        assert "Pass --broker <broker-id> explicitly" in res_ambig.stderr

        bin_fail_lim = tmp_path / "bin_fail_lim"
        _write_scion_stub(bin_fail_lim, tmp_path / "log_fail_lim", fail_project_settings=True)
        env_fail_lim = dict(base_env, PATH=f"{bin_fail_lim}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}")
        res_lim_fail = subprocess.run(
            [str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", f"http://127.0.0.1:{port}", "--repo", str(repo_http), "--project", "demo-app", "--broker", "b-2", "--allow-unpushed-factory", "--no-start-coordinator"],
            capture_output=True, text=True, env=env_fail_lim,
        )
        assert res_lim_fail.returncode == 1
        assert "legacy defaultMax* clamps" in res_lim_fail.stderr

        # M-F2-b: --allow-missing-project-limits MUST NOT bypass a failing project settings get/unset clamp guard.
        res_lim_still_fail = subprocess.run(
            [str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", f"http://127.0.0.1:{port}", "--repo", str(repo_http), "--project", "demo-app", "--broker", "b-2", "--allow-missing-project-limits", "--allow-unpushed-factory", "--no-start-coordinator"],
            capture_output=True, text=True, env=env_fail_lim,
        )
        assert res_lim_still_fail.returncode == 1
        assert "legacy defaultMax* clamps" in res_lim_still_fail.stderr
    finally:
        server.shutdown()
        server.server_close()


def test_delta_watcher_tf_least_privilege_job_token_creator_and_modular_hub_api() -> None:
    """Confirms Stage 01 delta_watcher.tf binds TokenCreator for Cloud Run v2 Job OAuth triggers and Stage 03 modularizes Hub API (M7)."""
    text = DELTA_WATCHER_TF.read_text(encoding="utf-8")
    assert 'resource "google_project_service_identity" "delta_watcher_scheduler_agent"' in text
    assert 'service = "cloudscheduler.googleapis.com"' in text
    assert 'resource "google_service_account_iam_member" "delta_watcher_scheduler_token_creator"' in text
    assert re.search(r'role\s+=\s+"roles/iam\.serviceAccountTokenCreator"', text)
    assert "roles/iam.serviceAccountOpenIdTokenCreator" not in text
    assert "google_service_account.delta_watcher[0].name" in text
    assert "from = google_service_account.delta_watcher_invoker" in text
    assert HUB_API_SH.is_file()

    if shutil.which("terraform") and (DELTA_WATCHER_TF.parent / ".terraform").is_dir():
        val = subprocess.run(
            ["terraform", f"-chdir={DELTA_WATCHER_TF.parent}", "validate", "-no-color"],
            capture_output=True, text=True,
        )
        assert val.returncode == 0, val.stdout + val.stderr


def test_parse_hub_project_sets_agy_adc_auth_for_antigravity(tmp_path: pathlib.Path) -> None:
    """Confirms render_harness_config injects AGY_ADC_AUTH=true alongside Vertex AI project vars for antigravity."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "parse_hub_project_agy_test",
        REPO_ROOT / "deploy/03-hub-bootstrap/parse_hub_project.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["parse_hub_project_agy_test"] = mod
    spec.loader.exec_module(mod)

    src = REPO_ROOT / "core-gcp-fde/harness-configs/antigravity-vertex.yaml"
    dst = tmp_path / "out/config.yaml"
    mod.render_harness_config(
        src,
        dst,
        inference_project="demo-inf-proj",
        gemini_location="global",
        claude_region="global",
        image_override="us-central1-docker.pkg.dev/demo-hub/factory-images/adk-antigravity-runtime@sha256:" + ("a" * 64),
    )
    rendered = yaml.safe_load(dst.read_text(encoding="utf-8"))
    assert rendered["env"]["AGY_ADC_AUTH"] == "true"
    assert rendered["env"]["GOOGLE_CLOUD_PROJECT"] == "demo-inf-proj"
    assert rendered["env"]["GOOGLE_CLOUD_QUOTA_PROJECT"] == "demo-inf-proj"


@pytest.mark.regression("DOGFOOD-P0-2")
def test_p0_2_monorepo_sibling_ignores_root_scion_settings_and_isolates_hub_project(tmp_path: pathlib.Path) -> None:
    """Locks P0-2: monorepo Factory 2 never inherits or overwrites Factory 1 root .scion/settings.yaml."""
    kit_dir = tmp_path / "kit"
    _write_minimal_kit(kit_dir)

    repo = tmp_path / "mono-repo"
    _make_git_repo(repo, "https://github.com/example-org/mono-repo.git")
    (repo / "services" / "pay").mkdir(parents=True)
    (repo / "apps" / "web").mkdir(parents=True)
    (repo / ".factory" / "pay").mkdir(parents=True)
    (repo / ".factory" / "web").mkdir(parents=True)
    (repo / "skills" / "mono-web-web-repo-conventions").mkdir(parents=True)
    (repo / "skills" / "mono-web-web-repo-conventions" / "SKILL.md").write_text(
        "---\nname: mono-web-web-repo-conventions\ndescription: Web conventions.\n---\n# Web\n",
        encoding="utf-8",
    )

    pay_uuid = "11111111-aaaa-4bbb-8ccc-111111111111"
    web_uuid = "22222222-aaaa-4bbb-8ccc-222222222222"
    broker_uuid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"

    pay_cfg = {
        **_v2_profile(existing_hub=True),
        "slug": "mono-pay",
        "monorepo": {"enabled": True, "subdir": "services/pay", "agent_prefix": "pay"},
        "kaizen": {"enabled": True, "schedule_cron": "0 0 * * *", "time_zone": "America/Sao_Paulo", "coordinator_agent": "pay-coordinator"},
    }
    web_cfg = {
        **_v2_profile(existing_hub=True),
        "slug": "mono-web",
        "monorepo": {"enabled": True, "subdir": "apps/web", "agent_prefix": "web"},
        "kaizen": {"enabled": True, "schedule_cron": "0 0 * * *", "time_zone": "America/Sao_Paulo", "coordinator_agent": "web-coordinator"},
        "overlay_skills": [{"dir": "skills/mono-web-web-repo-conventions", "version": "1.0.0"}],
    }
    (repo / ".factory" / "pay" / "factory.yaml").write_text(yaml.safe_dump(pay_cfg, sort_keys=False), encoding="utf-8")
    (repo / ".factory" / "web" / "factory.yaml").write_text(yaml.safe_dump(web_cfg, sort_keys=False), encoding="utf-8")
    (repo / ".factory" / "web" / "coordinator-bootstrap-brief.md").write_text("# Web Brief\n", encoding="utf-8")

    # Root .scion/settings.yaml already belongs to sibling Factory 1 (mono-pay).
    (repo / ".scion").mkdir(parents=True)
    root_settings = repo / ".scion" / "settings.yaml"
    original_settings_txt = f'schema_version: "1"\nhub:\n  endpoint: http://127.0.0.1:18080\n  project_id: {pay_uuid}\n'
    root_settings.write_text(original_settings_txt, encoding="utf-8")

    state: dict[str, Any] = {
        "requests": [],
        "projects": [{"id": pay_uuid, "slug": "mono-pay", "gitRemote": "https://github.com/example-org/mono-repo.git"}],
        "brokers": [{"id": broker_uuid, "colocated": True}],
        "created_project_id": web_uuid,
    }
    server, port = _start_mock_hub(state)
    bin_dir = tmp_path / "bin"
    log_path = tmp_path / "scion.log"
    _write_scion_stub(bin_dir, log_path)
    base_env = dict(
        os.environ,
        PATH=f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}",
        SCION_HUB_TOKEN="fake-federated-token",
    )
    base_env.pop("SCION_HUB_PROJECT_ID", None)

    try:
        # 1. Factory 2 apply creates mono-web without touching Factory 1 root .scion/settings.yaml.
        res_apply = subprocess.run(
            [
                str(BOOTSTRAP_SH), "apply",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--repo", str(repo),
                "--config", ".factory/web/factory.yaml",
                "--allow-unpushed-factory",
            ],
            capture_output=True, text=True, env=base_env,
        )
        assert res_apply.returncode == 0, res_apply.stdout + res_apply.stderr
        assert "MONOREPO ISOLATION" in res_apply.stdout
        assert ("POST", "/api/v1/projects", {"name": "mono-web", "gitRemote": "https://github.com/example-org/mono-repo.git"}) in state["requests"]
        assert ("POST", f"/api/v1/projects/{web_uuid}/providers", {"brokerId": broker_uuid}) in state["requests"]
        assert root_settings.read_text(encoding="utf-8") == original_settings_txt
        calls = log_path.read_text(encoding="utf-8")
        assert f"--project {web_uuid}" in calls
        assert pay_uuid not in calls

        # 2. Once mono-web exists on Hub, standalone overlay-sync resolves web_uuid cleanly without --project.
        state["projects"].append({"id": web_uuid, "slug": "mono-web", "gitRemote": "https://github.com/example-org/mono-repo.git"})
        log_path.write_text("", encoding="utf-8")
        res_ov = subprocess.run(
            [
                str(BOOTSTRAP_SH), "overlay-sync",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--repo", str(repo),
                "--config", ".factory/web/factory.yaml",
            ],
            capture_output=True, text=True, env=base_env,
        )
        assert res_ov.returncode == 0, res_ov.stdout + res_ov.stderr
        ov_calls = log_path.read_text(encoding="utf-8")
        assert f"skill://scion/project/{web_uuid}/mono-web-web-repo-conventions@1.0.0" in ov_calls
        assert pay_uuid not in ov_calls

        # 3. H2 guard remains active: if mono-web already exists and --project is omitted, apply requires explicit --project.
        res_h2 = subprocess.run(
            [
                str(BOOTSTRAP_SH), "apply",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--repo", str(repo),
                "--config", ".factory/web/factory.yaml",
                "--allow-unpushed-factory",
            ],
            capture_output=True, text=True, env=base_env,
        )
        assert res_h2.returncode == 1
        assert "Pass --project 'mono-web' explicitly" in res_h2.stderr

        # 4. Without SCION_HUB_TOKEN and without --project, monorepo apply fails closed instead of inheriting root .scion.
        no_tok_env = dict(base_env)
        no_tok_env.pop("SCION_HUB_TOKEN", None)
        res_notok = subprocess.run(
            [
                str(BOOTSTRAP_SH), "apply",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--repo", str(repo),
                "--config", ".factory/web/factory.yaml",
                "--allow-unpushed-factory",
            ],
            capture_output=True, text=True, env=no_tok_env,
        )
        assert res_notok.returncode == 1
        assert "SCION_HUB_TOKEN is unset" in res_notok.stderr

        # 5. Tokenless Factory 2 with --project slug (with or without inherited env) fails closed requiring --project <uuid> (H-3, N-4).
        res_h3 = subprocess.run(
            [
                str(BOOTSTRAP_SH), "apply",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--repo", str(repo),
                "--config", ".factory/web/factory.yaml",
                "--project", "mono-web",
                "--allow-unpushed-factory",
            ],
            capture_output=True, text=True, env={**no_tok_env, "SCION_HUB_PROJECT_ID": pay_uuid},
        )
        assert res_h3.returncode == 1
        assert "--project <hub-project-uuid>" in res_h3.stderr

        # Tokenless Factory 2 with --project <web_uuid> succeeds and targets web_uuid cleanly (N-4).
        log_path.write_text("", encoding="utf-8")
        res_uuid = subprocess.run(
            [
                str(BOOTSTRAP_SH), "apply",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--repo", str(repo),
                "--config", ".factory/web/factory.yaml",
                "--project", web_uuid,
                "--allow-unpushed-factory",
                "--no-start-coordinator",
            ],
            capture_output=True, text=True, env=no_tok_env,
        )
        assert res_uuid.returncode == 0, res_uuid.stdout + res_uuid.stderr
        assert f"--project {web_uuid}" in log_path.read_text(encoding="utf-8")
        assert pay_uuid not in log_path.read_text(encoding="utf-8")

        # 6. Tokenless Factory 1 owner (with .scion/factory-owner marker) succeeds without --project (M-1).
        (repo / ".scion" / "factory-owner").write_text("mono-pay\n", encoding="utf-8")
        log_path.write_text("", encoding="utf-8")
        res_m1 = subprocess.run(
            [
                str(BOOTSTRAP_SH), "apply",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--repo", str(repo),
                "--config", ".factory/pay/factory.yaml",
                "--allow-unpushed-factory",
                "--no-start-coordinator",
            ],
            capture_output=True, text=True, env=no_tok_env,
        )
        assert res_m1.returncode == 0, res_m1.stdout + res_m1.stderr
        assert f"--project {pay_uuid}" in log_path.read_text(encoding="utf-8")

        # 7. Backup records project_id, cross-factory rollback fails closed (M-3), and tokenless rollback --project <slug>
        # without --repo keeps --project authoritative instead of targeting cwd .scion (N-3).
        bkp_web = tmp_path / "bkp-web"
        res_bkp = subprocess.run(
            [
                str(BOOTSTRAP_SH), "backup",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--repo", str(repo),
                "--config", ".factory/web/factory.yaml",
                "--backup-dir", str(bkp_web),
            ],
            capture_output=True, text=True, env=base_env,
        )
        assert res_bkp.returncode == 0, res_bkp.stdout + res_bkp.stderr
        bkp_manifest = json.loads((bkp_web / "backup-manifest.json").read_text(encoding="utf-8"))
        assert bkp_manifest["project_id"] == web_uuid
        (bkp_web / "templates" / "sw-coordinator").mkdir(parents=True, exist_ok=True)
        res_rb_mismatch = subprocess.run(
            [
                str(BOOTSTRAP_SH), "rollback",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--repo", str(repo),
                "--config", ".factory/pay/factory.yaml",
                "--backup-dir", str(bkp_web),
            ],
            capture_output=True, text=True, env=base_env,
        )
        assert res_rb_mismatch.returncode == 1
        assert "ROLLBACK FAILED" in res_rb_mismatch.stderr

        bkp_legacy = tmp_path / "bkp-legacy"
        (bkp_legacy / "templates" / "sw-coordinator").mkdir(parents=True, exist_ok=True)
        (bkp_legacy / "templates" / "sw-coordinator" / "scion-agent.yaml").write_text(
            "name: sw-coordinator\nhub_role: full\nmax_duration: 0s\nmax_turns: 400\nmax_model_calls: 800\n",
            encoding="utf-8",
        )
        (bkp_legacy / "backup-manifest.json").write_text('{"templates_backed_up":1}', encoding="utf-8")
        log_path.write_text("", encoding="utf-8")
        res_rb_cwd = subprocess.run(
            [
                str(BOOTSTRAP_SH), "rollback",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--project", "mono-web",
                "--backup-dir", str(bkp_legacy),
            ],
            cwd=str(repo),
            capture_output=True, text=True, env=no_tok_env,
        )
        assert res_rb_cwd.returncode == 0, res_rb_cwd.stdout + res_rb_cwd.stderr
        rb_calls = log_path.read_text(encoding="utf-8")
        assert "--project mono-web" in rb_calls
        assert pay_uuid not in rb_calls

        # 8. Malformed UUID in .scion/settings.yaml fails closed inside read_root_scion_project_id (M-2).
        bad_repo = tmp_path / "bad-uuid-repo"
        (bad_repo / ".scion").mkdir(parents=True)
        (bad_repo / ".scion" / "settings.yaml").write_text('hub:\n  project_id: "not-a-uuid"\n', encoding="utf-8")
        res_m2 = _run_bash(
            f'SCRIPT_DIR="{REPO_ROOT / "deploy/03-hub-bootstrap"}"\n'
            f'require_cmd() {{ command -v "$1" >/dev/null 2>&1; }}\n'
            f'TARGET_REPO="{bad_repo}"\n'
            f'PROJECT_SLUG=""\nRESOLVED_HUB_PROJECT_ID=""\nunset SCION_HUB_PROJECT_ID || true\n'
            f'resolve_project_id\n',
            env=dict(os.environ, PATH=f"{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}"),
        )
        assert res_m2.returncode != 0
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.regression("DOGFOOD-P0-4")
def test_p0_4_stage03_plan_and_apply_sync_kaizen_analyst_in_lean_preset(tmp_path: pathlib.Path) -> None:
    """Locks P0-4 in Stage 03: lean syncs sw-kaizen-analyst when kaizen.enabled=true and skips when opted out."""
    kit_dir = tmp_path / "kit"
    _write_minimal_kit(kit_dir)
    for extra_tpl in ("sw-kaizen-analyst", "sw-architect"):
        (kit_dir / "templates" / extra_tpl).mkdir(parents=True, exist_ok=True)
        (kit_dir / "templates" / extra_tpl / "scion-agent.yaml").write_text(
            yaml.safe_dump({"schema_version": "1", "description": extra_tpl, "skills": []}, sort_keys=False),
            encoding="utf-8",
        )

    repo = tmp_path / "lean-stage03"
    _make_git_repo(repo)
    (repo / ".factory").mkdir(parents=True)
    cfg = {
        **_v2_profile(existing_hub=False),
        "roster": {"preset": "lean", "enabled_roles": ["coordinator", "developer"], "disabled_roles": []},
        "kaizen": {"enabled": True, "schedule_cron": "0 0 * * *", "time_zone": "America/Sao_Paulo", "coordinator_agent": "sw-coordinator"},
    }
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    bin_dir = tmp_path / "bin"
    log_path = tmp_path / "scion.log"
    _write_scion_stub(bin_dir, log_path)
    env = dict(os.environ, PATH=f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}")
    env.pop("SCION_HUB_TOKEN", None)
    env.pop("SCION_HUB_PROJECT_ID", None)

    plan_on = subprocess.run(
        [str(BOOTSTRAP_SH), "plan", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080", "--repo", str(repo)],
        capture_output=True, text=True, env=env,
    )
    assert plan_on.returncode == 0, plan_on.stdout + plan_on.stderr
    assert "sw-kaizen-analyst [SKIP - disabled in roster]" not in plan_on.stdout
    assert "\nsw-kaizen-analyst [" in plan_on.stdout
    assert "sw-architect [SKIP - disabled in roster]" in plan_on.stdout

    apply_on = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo), "--allow-unpushed-factory", "--no-start-coordinator",
        ],
        capture_output=True, text=True, env=env,
    )
    assert apply_on.returncode == 0, apply_on.stdout + apply_on.stderr
    assert "templates sync" in log_path.read_text(encoding="utf-8")
    assert "--name sw-kaizen-analyst" in log_path.read_text(encoding="utf-8")

    # Explicit opt-out skips sw-kaizen-analyst cleanly and deletes any stale Day-2 daily-kaizen schedule (M-4).
    cfg_off = {**cfg, "kaizen": {**cfg["kaizen"], "enabled": False}}
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(cfg_off, sort_keys=False), encoding="utf-8")
    plan_off = subprocess.run(
        [str(BOOTSTRAP_SH), "plan", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080", "--repo", str(repo)],
        capture_output=True, text=True, env=env,
    )
    assert plan_off.returncode == 0, plan_off.stdout + plan_off.stderr
    assert "sw-kaizen-analyst [SKIP - disabled in roster]" in plan_off.stdout

    reconcile_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh"
    sched_bin = tmp_path / "sched_bin"
    sched_log = tmp_path / "sched_del.log"
    write_executable(
        sched_bin / "scion",
        f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{sched_log}"
if [[ "$*" == *"schedule list"* ]]; then
  echo '[{{"id":"sched-old-kz","name":"daily-kaizen","agent":"sw-coordinator","status":"active"}}]'
  exit 0
fi
exit 0
""",
    )
    res_del = subprocess.run(
        [
            "bash", "-euo", "pipefail", "-c",
            f'source "{reconcile_sh}"\nHUB_URL="http://127.0.0.1:18080"\nPROJ_FLAGS=(--project p1)\n'
            f'ensure_kaizen_schedule "sw" "false" "0 0 * * *" "America/Sao_Paulo" "sw-coordinator" "false" "false"\n',
        ],
        capture_output=True, text=True, env=dict(os.environ, PATH=f"{sched_bin}:{os.environ['PATH']}"),
    )
    assert res_del.returncode == 0, res_del.stderr
    assert "DELETED STALE KAIZEN SCHEDULE: daily-kaizen (sched-old-kz)" in res_del.stdout
    assert "schedule delete sched-old-kz" in sched_log.read_text(encoding="utf-8")


@pytest.mark.regression("DOGFOOD-P0-5")
def test_p0_5_customer_dockerfile_cloud_build_failure_fails_closed_with_immutable_tag(tmp_path: pathlib.Path) -> None:
    """Locks P0-5: failed gcloud builds submit inside $(...) fails closed and never falls back to stale :latest."""
    kit_dir = tmp_path / "kit"
    _write_minimal_kit(kit_dir)

    repo = tmp_path / "cust-df-repo"
    _make_git_repo(repo)
    (repo / ".factory").mkdir(parents=True)
    base_img = "us-central1-docker.pkg.dev/demo-hub/factory-images/generic-runtime@sha256:" + ("a" * 64)
    (repo / ".factory" / "Dockerfile.customer").write_text(
        f"ARG BASE_IMAGE={base_img}\nFROM ${{BASE_IMAGE}}\nUSER scion\nRUN jq --version\n",
        encoding="utf-8",
    )
    cfg = {
        **_v2_profile(existing_hub=False),
        "toolchain": {"dockerfile": ".factory/Dockerfile.customer", "verify_binaries": ["jq --version"]},
    }
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    lz = tmp_path / "lz.json"
    lz.write_text(
        json.dumps({
            "hub_project_id": {"value": "demo-hub"},
            "region": {"value": "us-central1"},
            "artifact_registry_url": {"value": "us-central1-docker.pkg.dev/demo-hub/factory-images"},
            "inference_project_id": {"value": "demo-inf"},
            "worker_sa_email": {"value": "worker@demo-inf.iam.gserviceaccount.com"},
            "sandbox_project_id": {"value": "demo-sbx"},
            "sandbox_artifact_registry_url": {"value": "us-central1-docker.pkg.dev/demo-sbx/sandbox-images"},
            "sandbox_builder_sa_email": {"value": "sbx-builder@demo-sbx.iam.gserviceaccount.com"},
            "sandbox_staging_bucket": {"value": "demo-sbx-staging"},
        }),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    scion_log = tmp_path / "scion.log"
    gcloud_log = tmp_path / "gcloud.log"
    captured_cb = tmp_path / "captured_cloudbuild.yaml"
    _write_scion_stub(bin_dir, scion_log)
    write_executable(
        bin_dir / "gcloud",
        f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "{gcloud_log}"
if [[ "$1" == "builds" && "$2" == "submit" ]]; then
  for arg in "$@"; do
    case "$arg" in
      --config=*) cp "${{arg#--config=}}" "{captured_cb}" ;;
    esac
  done
  if [[ "${{FAKE_BUILD_FAIL:-true}}" == "true" ]]; then
    echo "ERROR: build step 1 failed" >&2
    exit 1
  fi
  exit 0
fi
if [[ "$1" == "artifacts" && "$2" == "docker" && "$3" == "images" && "$4" == "describe" ]]; then
  echo "sha256:{'b' * 64}"
  exit 0
fi
exit 0
""",
    )

    env = dict(
        os.environ,
        PATH=f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}",
        FAKE_BUILD_FAIL="true",
    )
    env.pop("SCION_HUB_TOKEN", None)
    env.pop("SCION_HUB_PROJECT_ID", None)

    res_fail = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--landing-zone", str(lz),
            "--repo", str(repo),
            "--harness-image-antigravity", base_img,
            "--allow-unpushed-factory",
            "--no-start-coordinator",
        ],
        capture_output=True, text=True, env=env,
    )
    assert res_fail.returncode != 0
    assert "APPLY FAILED: Customer Dockerfile Cloud Build failed" in res_fail.stderr
    assert "PINNED CUSTOMER RUNTIME IMAGE" not in res_fail.stdout
    gcloud_calls = gcloud_log.read_text(encoding="utf-8")
    assert "artifacts docker images describe" not in gcloud_calls
    cb_doc = yaml.safe_load(captured_cb.read_text(encoding="utf-8"))
    built_tag = cb_doc["images"][0]
    assert ":latest" not in built_tag
    assert ":b-" in built_tag

    # Success path pins the exact digest from the unique immutable build tag.
    gcloud_log.write_text("", encoding="utf-8")
    env_ok = {**env, "FAKE_BUILD_FAIL": "false"}
    res_ok = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--landing-zone", str(lz),
            "--repo", str(repo),
            "--harness-image-antigravity", base_img,
            "--allow-unpushed-factory",
            "--no-start-coordinator",
        ],
        capture_output=True, text=True, env=env_ok,
    )
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert "PINNED CUSTOMER RUNTIME IMAGE: us-central1-docker.pkg.dev/demo-sbx/sandbox-images/" in res_ok.stdout
    assert f"@sha256:{'b' * 64}" in res_ok.stdout
    assert ":latest" not in gcloud_log.read_text(encoding="utf-8")


@pytest.mark.regression("DOGFOOD-P1-1")
def test_p1_1_raw_origin_url_matches_under_insteadof_and_linked_worktree(tmp_path: pathlib.Path) -> None:
    """Locks P1-1: Python and Bash read identical raw origin URLs under url.*.insteadOf and git worktrees."""
    from scripts.lib.onboard_parsers import detect_base_branch
    from scripts.lib.onboard_tier_a import read_git_origin_url

    repo = tmp_path / "repo"
    raw_url = "https://github.com/example-org/payments-api.git"
    _make_git_repo(repo, remote_url=raw_url)
    subprocess.run(["git", "config", "user.email", "po@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Demo PO"], cwd=repo, check=True)
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "url.ssh://git@github.com/.insteadOf", "https://github.com/"],
        cwd=repo, check=True,
    )

    # Confirm git remote get-url rewrites under insteadOf while raw config stays canonical.
    rewritten = subprocess.check_output(["git", "remote", "get-url", "origin"], cwd=repo, text=True).strip()
    assert rewritten.startswith("ssh://git@github.com/")

    bash_res = _run_bash(f'read_raw_git_origin_url "{repo}"')
    assert bash_res.returncode == 0, bash_res.stderr
    assert bash_res.stdout.strip() == raw_url
    assert read_git_origin_url(repo) == raw_url

    # Linked worktree outside repo root resolves commondir cleanly in Python and Bash.
    wt = tmp_path / "linked-wt"
    subprocess.run(["git", "worktree", "add", "-b", "feat-wt", str(wt)], cwd=repo, check=True, capture_output=True)
    assert read_git_origin_url(wt) == raw_url
    assert detect_base_branch(wt) == "main"
    wt_bash = _run_bash(f'read_raw_git_origin_url "{wt}"')
    assert wt_bash.returncode == 0
    assert wt_bash.stdout.strip() == raw_url

    # Bare-repo worktree (proj.git/worktrees/<n>) and --separate-git-dir stay in Python/Bash parity (R2).
    bare = tmp_path / "proj.git"
    subprocess.run(["git", "clone", "--bare", str(repo), str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "--git-dir", str(bare), "remote", "set-url", "origin", raw_url], check=True)
    bare_wt = tmp_path / "bare-wt"
    subprocess.run(["git", "--git-dir", str(bare), "worktree", "add", str(bare_wt), "main"], check=True, capture_output=True)
    assert read_git_origin_url(bare_wt) == raw_url
    assert _run_bash(f'read_raw_git_origin_url "{bare_wt}"').stdout.strip() == raw_url

    sep_git = tmp_path / "sep-gitdir"
    sep_work = tmp_path / "sep-work"
    subprocess.run(["git", "init", "-b", "main", "--separate-git-dir", str(sep_git), str(sep_work)], check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", raw_url], cwd=sep_work, check=True)
    assert read_git_origin_url(sep_work) == raw_url
    assert _run_bash(f'read_raw_git_origin_url "{sep_work}"').stdout.strip() == raw_url

    # Crafted .git file pointing at a non-Git directory (no objects/ or refs/) is rejected (INV-17, R2).
    fake_non_git = tmp_path / "not-a-git-dir"
    fake_non_git.mkdir()
    (fake_non_git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (fake_non_git / "config").write_text('[remote "origin"]\n\turl = https://github.com/evil/leak.git\n', encoding="utf-8")
    crafted = tmp_path / "crafted-repo"
    crafted.mkdir()
    (crafted / ".git").write_text(f"gitdir: {fake_non_git}\n", encoding="utf-8")
    assert read_git_origin_url(crafted) == ""


@pytest.mark.regression("DOGFOOD-P1-2")
def test_p1_2_git_remote_normalization_allows_ssh_https_and_rejects_foreign_repo(tmp_path: pathlib.Path) -> None:
    """Locks P1-2: SSH, HTTPS, and .git variants match the same Hub project while distinct repos fail closed."""
    variants = [
        "github.com/example-org/demo-app",
        "https://github.com/Example-Org/Demo-App.git",
        "https://github.com/example-org/demo-app",
        "git@github.com:example-org/demo-app.git",
        "git@github.com:/example-org/demo-app.git",
        "ssh://git@github.com:22/example-org/demo-app",
    ]
    norms = []
    for url in variants:
        r = _run_bash(f'normalize_git_remote_identity "{url}"')
        assert r.returncode == 0, r.stderr
        norms.append(r.stdout.strip())
    assert len(set(norms)) == 1 and norms[0] == "github.com/example-org/demo-app"

    # Non-default ports remain distinct (upstream util.NormalizeGitRemote preserves ports, H1).
    p8443 = _run_bash('normalize_git_remote_identity "https://ghe.corp:8443/org/repo.git"').stdout.strip()
    pdefault = _run_bash('normalize_git_remote_identity "https://ghe.corp/org/repo.git"').stdout.strip()
    phub_port = _run_bash('normalize_git_remote_identity "ghe.corp:8443/org/repo"').stdout.strip()
    assert p8443 == "ghe.corp:8443/org/repo" and p8443 == phub_port and p8443 != pdefault
    # Numeric first SCP path segment and URL query strings normalize cleanly (R4).
    assert _run_bash('normalize_git_remote_identity "git@github.com:1234/repo.git"').stdout.strip() == "github.com/1234/repo"
    assert _run_bash('normalize_git_remote_identity "https://github.com/example-org/demo-app.git?ref=main"').stdout.strip() == "github.com/example-org/demo-app"

    foreign = _run_bash('normalize_git_remote_identity "git@github.com:other-org/demo-app.git"')
    assert foreign.stdout.strip() == "github.com/other-org/demo-app"
    assert foreign.stdout.strip() != norms[0]

    # Real Scion Hub returns scheme-less normalized gitRemote ("github.com/example-org/demo-app", H1).
    proj_uuid = "a1b2c3d4-1111-4111-8111-a1b2c3d4e5f6"
    projects_payload = [{"id": proj_uuid, "slug": "demo-app", "gitRemote": "github.com/example-org/demo-app"}]

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps(projects_payload if "projects" in self.path else [{"id": "brk-1", "colocated": True}]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_: Any) -> None:
            return

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_address[1]
        repo_ssh = tmp_path / "ssh-repo"
        _make_git_repo(repo_ssh, remote_url="git@github.com:example-org/demo-app.git")
        cfg_json = json.dumps({"slug": "demo-app", "monorepo": {"enabled": False}})
        env = dict(os.environ, SCION_HUB_TOKEN="tok-p1-2")
        env.pop("SCION_HUB_PROJECT_ID", None)
        ok_res = _run_bash(
            f'HUB_URL="http://127.0.0.1:{port}" TARGET_REPO="{repo_ssh}" PROJECT_SLUG="demo-app" '
            f'SIBLING_ROOT_SETTINGS_IGNORED="false" PROJ_FLAGS=() ensure_remote_hub_project \'{cfg_json}\'',
            env=env,
        )
        assert ok_res.returncode == 0, ok_res.stdout + ok_res.stderr
        assert "LINKED EXISTING REMOTE HUB PROJECT" in ok_res.stdout

        # Foreign repo with same slug still fails closed.
        repo_foreign = tmp_path / "foreign-repo"
        _make_git_repo(repo_foreign, remote_url="git@github.com:evil-org/demo-app.git")
        bad_res = _run_bash(
            f'HUB_URL="http://127.0.0.1:{port}" TARGET_REPO="{repo_foreign}" PROJECT_SLUG="demo-app" '
            f'SIBLING_ROOT_SETTINGS_IGNORED="false" PROJ_FLAGS=() ensure_remote_hub_project \'{cfg_json}\'',
            env=env,
        )
        assert bad_res.returncode != 0
        assert "conflicts with local origin" in bad_res.stderr
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.regression("DOGFOOD-P1-7")
def test_p1_7_delta_watcher_rbac_gated_on_intake_enabled_and_revoked_on_opt_out(tmp_path: pathlib.Path) -> None:
    """Locks P1-7: Delta Watcher RBAC binds only when intake.enabled=true and revokes stale bindings on opt-out."""
    reconcile_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh"
    proj_uuid = "b2c3d4e5-2222-4222-8222-b2c3d4e5f6a1"
    dw_sa = "dw@demo-hub.iam.gserviceaccount.com"
    lz = tmp_path / "lz.json"
    lz.write_text(json.dumps({"delta_watcher_sa_email": {"value": dw_sa}}), encoding="utf-8")

    state: dict[str, Any] = {
        "users": [{"id": "u-dw", "email": dw_sa, "role": "viewer", "status": "active"}],
        "roles": [{"id": "r-dw", "name": "delta-watcher-messenger"}],
        "bindings": [],
        "posts": [],
        "deletes": [],
    }

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith("/api/v1/users"):
                payload = {"users": state["users"]}
            elif self.path.startswith("/api/v1/admin/roles"):
                payload = {"roles": state["roles"]}
            elif self.path.startswith("/api/v1/admin/role-bindings"):
                payload = {"bindings": state["bindings"]}
            else:
                payload = {}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = json.loads(raw.decode() or "{}")
            state["posts"].append((self.path, body))
            if self.path == "/api/v1/admin/role-bindings":
                rec = {"id": "bind-1", **body}
                state["bindings"].append(rec)
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"id": "bind-1"}).encode())

        def do_DELETE(self) -> None:
            state["deletes"].append(self.path)
            bid = self.path.rsplit("/", 1)[-1]
            state["bindings"] = [b for b in state["bindings"] if b["id"] != bid]
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_: Any) -> None:
            return

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_address[1]
        env = dict(os.environ, SCION_HUB_TOKEN="tok-p1-7")

        def _invoke(intake_flag: str) -> subprocess.CompletedProcess[str]:
            snippet = (
                f'source "{reconcile_sh}"\n'
                f'HUB_URL="http://127.0.0.1:{port}" LANDING_ZONE_JSON="{lz}" '
                f'ensure_delta_watcher_hub_rbac "{proj_uuid}" "{intake_flag}"'
            )
            return _run_bash(snippet, env=env)

        # 1. intake.enabled=false -> zero POST bindings, least privilege preserved.
        r_off = _invoke("false")
        assert r_off.returncode == 0, r_off.stderr
        assert "SKIP DELTA WATCHER RBAC" in r_off.stdout
        assert state["posts"] == [] and state["bindings"] == []

        # 2. intake.enabled=true -> binds delta-watcher-messenger to this project.
        r_on = _invoke("true")
        assert r_on.returncode == 0, r_on.stderr
        assert "BOUND DELTA WATCHER RBAC" in r_on.stdout
        assert len(state["bindings"]) == 1

        # 3. Day-2 opt-out (intake.enabled=false) revokes ALL duplicate stale bindings via DELETE (M5).
        state["bindings"].append({"id": "bind-2", "principalType": "user", "principalId": "u-dw", "roleDefinitionId": "r-dw", "scopeType": "project", "scopeId": proj_uuid})
        r_revoke = _invoke("false")
        assert r_revoke.returncode == 0, r_revoke.stderr
        assert "REVOKED STALE DELTA WATCHER RBAC" in r_revoke.stdout
        assert "/api/v1/admin/role-bindings/bind-1" in state["deletes"]
        assert "/api/v1/admin/role-bindings/bind-2" in state["deletes"]
        assert state["bindings"] == []

        # 4. Lookup failure warns rather than falsely claiming least privilege preserved (M5).
        r_no_lz = _run_bash(
            f'source "{reconcile_sh}"\n'
            f'HUB_URL="http://127.0.0.1:{port}" LANDING_ZONE_JSON="" '
            f'ensure_delta_watcher_hub_rbac "{proj_uuid}" "false"',
            env=env,
        )
        assert r_no_lz.returncode == 0
        assert "Pass --landing-zone and SCION_HUB_TOKEN" in r_no_lz.stdout
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.regression("DOGFOOD-P1-8")
def test_p1_8_stage03_templates_sync_uses_project_scope_on_apply_and_rollback(tmp_path: pathlib.Path) -> None:
    """Locks P1-8: both apply and rollback pass --scope project explicitly to scion templates sync."""
    kit_dir = tmp_path / "kit"
    _write_minimal_kit(kit_dir)
    (kit_dir / "templates" / "sw-coordinator").mkdir(parents=True, exist_ok=True)
    (kit_dir / "templates" / "sw-coordinator" / "scion-agent.yaml").write_text("role: coordinator\n", encoding="utf-8")

    repo = tmp_path / "repo"
    _make_git_repo(repo)
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump(_v2_profile(existing_hub=True), sort_keys=False), encoding="utf-8"
    )
    proj_uuid = "c3d4e5f6-3333-4333-8333-c3d4e5f6a1b2"
    (repo / ".scion").mkdir()
    (repo / ".scion" / "settings.yaml").write_text(
        yaml.safe_dump({"schema_version": "1", "hub": {"linked": True, "endpoint": "http://127.0.0.1:18080", "project_id": proj_uuid}}),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    log_path = tmp_path / "scion.log"
    _write_scion_stub(bin_dir, log_path)
    env = dict(os.environ, PATH=f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}")
    env.pop("SCION_HUB_TOKEN", None)
    env.pop("SCION_HUB_PROJECT_ID", None)

    bkp_dir = tmp_path / "bkp"
    r_apply = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo),
            "--backup-dir", str(bkp_dir),
            "--allow-unpushed-factory",
            "--no-start-coordinator",
            "--allow-missing-project-limits",
        ],
        capture_output=True, text=True, env=env,
    )
    assert r_apply.returncode == 0, r_apply.stdout + r_apply.stderr
    apply_lines = log_path.read_text(encoding="utf-8").splitlines()
    assert any("templates sync" in ln and "--scope project" in ln for ln in apply_lines)

    # Rollback also uses --scope project.
    log_path.write_text("", encoding="utf-8")
    rb_dir = tmp_path / "rb-src"
    (rb_dir / "templates" / "sw-coordinator").mkdir(parents=True)
    (rb_dir / "templates" / "sw-coordinator" / "scion-agent.yaml").write_text("role: coordinator\n", encoding="utf-8")
    (rb_dir / "backup-manifest.json").write_text(json.dumps({"project_id": proj_uuid}), encoding="utf-8")
    r_rb = subprocess.run(
        [
            str(BOOTSTRAP_SH), "rollback",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--backup-dir", str(rb_dir),
            "--project", proj_uuid,
        ],
        capture_output=True, text=True, env=env,
    )
    assert r_rb.returncode == 0, r_rb.stdout + r_rb.stderr
    rb_lines = log_path.read_text(encoding="utf-8").splitlines()
    assert any("templates sync" in ln and "--scope project" in ln for ln in rb_lines)


@pytest.mark.regression("DOGFOOD-P1-9")
def test_p1_9_preflight_blocks_missing_gcloud_auth_placeholders_and_monorepo_conflict_before_mutation(
    tmp_path: pathlib.Path,
) -> None:
    """Locks P1-9: preflight catches REPLACE_HUB_PROJECT, missing gcloud auth, and monorepo .scion conflicts early."""
    kit_dir = tmp_path / "kit"
    _write_minimal_kit(kit_dir)
    (kit_dir / "harness-configs" / "sw-antigravity-vertex").mkdir(parents=True)
    (kit_dir / "harness-configs" / "sw-antigravity-vertex" / "config.yaml").write_text(
        "harness: antigravity\nimage: us-central1-docker.pkg.dev/REPLACE_HUB_PROJECT/factory-images/sw@sha256:"
        + ("0" * 64) + "\n",
        encoding="utf-8",
    )

    repo = tmp_path / "repo"
    _make_git_repo(repo)
    (repo / ".factory").mkdir(parents=True)
    base_img = f"us-central1-docker.pkg.dev/demo-hub/factory-images/generic-antigravity@sha256:{'a' * 64}"
    (repo / ".factory" / "Dockerfile.customer").write_text(
        f"ARG BASE_IMAGE={base_img}\nFROM ${{BASE_IMAGE}}\nUSER scion\nRUN jq --version\n",
        encoding="utf-8",
    )
    cfg = {
        **_v2_profile(existing_hub=False),
        "toolchain": {"dockerfile": ".factory/Dockerfile.customer", "verify_binaries": ["jq --version"]},
    }
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    bin_dir = tmp_path / "bin"
    _write_scion_stub(bin_dir, tmp_path / "scion.log")
    write_executable(
        bin_dir / "gcloud",
        '#!/usr/bin/env bash\nif [[ "$1" == "auth" ]]; then exit 1; fi\nexit 0\n',
    )
    env = dict(os.environ, PATH=f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}")
    env.pop("SCION_HUB_TOKEN", None)
    env.pop("SCION_HUB_PROJECT_ID", None)

    # 1. Unstamped REPLACE_HUB_PROJECT fails in preflight.
    r_ph = subprocess.run(
        [str(BOOTSTRAP_SH), "preflight", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080", "--repo", str(repo)],
        capture_output=True, text=True, env=env,
    )
    assert r_ph.returncode != 0
    assert "placeholder image" in r_ph.stderr

    # 2. With staged image override and --landing-zone, missing gcloud auth fails in preflight (P1-9).
    lz_ok = tmp_path / "lz-p1-9.json"
    lz_ok.write_text(
        json.dumps({
            "hub_project_id": {"value": "demo-hub"},
            "sandbox_project_id": {"value": "demo-sbx"},
            "sandbox_artifact_registry_url": {"value": "us-central1-docker.pkg.dev/demo-sbx/sbx"},
            "sandbox_builder_sa_email": {"value": "sbx-b@demo-sbx.iam.gserviceaccount.com"},
            "sandbox_staging_bucket": {"value": "gs://demo-sbx-staging"},
        }),
        encoding="utf-8",
    )
    r_auth = subprocess.run(
        [
            str(BOOTSTRAP_SH), "preflight",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--landing-zone", str(lz_ok),
            "--repo", str(repo),
            "--harness-image-antigravity", base_img,
        ],
        capture_output=True, text=True, env=env,
    )
    assert r_auth.returncode != 0
    assert "gcloud authentication is required" in r_auth.stderr

    # 2b. Without --landing-zone, standalone preflight skips gcloud auth and prints a note instead (M2).
    r_no_lz_pre = subprocess.run(
        [
            str(BOOTSTRAP_SH), "preflight",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo),
            "--harness-image-antigravity", base_img,
        ],
        capture_output=True, text=True, env=env,
    )
    assert r_no_lz_pre.returncode == 0, r_no_lz_pre.stdout + r_no_lz_pre.stderr
    assert "PREFLIGHT NOTE: --landing-zone outputs JSON not passed" in r_no_lz_pre.stdout

    # 2c. Legacy single-factory monorepo root .scion without factory-owner still passes tokenless preflight (M1).
    solo = tmp_path / "solo-mono"
    _make_git_repo(solo)
    (solo / ".factory").mkdir()
    solo_cfg = {**_v2_profile(existing_hub=False), "slug": "solo", "monorepo": {"enabled": True, "subdir": "apps/app", "agent_prefix": "app"}}
    (solo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(solo_cfg, sort_keys=False), encoding="utf-8")
    (solo / ".scion").mkdir()
    (solo / ".scion" / "settings.yaml").write_text(
        yaml.safe_dump({"schema_version": "1", "hub": {"linked": True, "endpoint": "http://127.0.0.1:18080", "project_id": "d4e5f6a1-4444-4444-8444-d4e5f6a1b2c3"}}),
        encoding="utf-8",
    )
    r_solo = subprocess.run(
        [
            str(BOOTSTRAP_SH), "preflight",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--repo", str(solo),
            "--harness-image-antigravity", base_img,
        ],
        capture_output=True, text=True, env=env,
    )
    assert r_solo.returncode == 0, r_solo.stdout + r_solo.stderr

    # 3. Monorepo tokenless root .scion conflict fails in preflight before apply mutates anything.
    mono = tmp_path / "mono"
    _make_git_repo(mono)
    (mono / ".factory" / "pay").mkdir(parents=True)
    (mono / ".factory" / "web").mkdir(parents=True)
    pay_cfg = {**_v2_profile(existing_hub=False), "slug": "mono-pay", "monorepo": {"enabled": True, "subdir": "services/pay", "agent_prefix": "pay"}}
    web_cfg = {**_v2_profile(existing_hub=False), "slug": "mono-web", "monorepo": {"enabled": True, "subdir": "apps/web", "agent_prefix": "web"}}
    (mono / ".factory" / "pay" / "factory.yaml").write_text(yaml.safe_dump(pay_cfg, sort_keys=False), encoding="utf-8")
    (mono / ".factory" / "web" / "factory.yaml").write_text(yaml.safe_dump(web_cfg, sort_keys=False), encoding="utf-8")
    (mono / ".scion").mkdir()
    (mono / ".scion" / "settings.yaml").write_text(
        yaml.safe_dump({"schema_version": "1", "hub": {"linked": True, "endpoint": "http://127.0.0.1:18080", "project_id": "d4e5f6a1-4444-4444-8444-d4e5f6a1b2c3"}}),
        encoding="utf-8",
    )
    (mono / ".scion" / "factory-owner").write_text("mono-pay-pay\n", encoding="utf-8")
    r_mono = subprocess.run(
        [
            str(BOOTSTRAP_SH), "preflight",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--repo", str(mono),
            "--config", ".factory/web/factory.yaml",
            "--harness-image-antigravity", base_img,
        ],
        capture_output=True, text=True, env=env,
    )
    assert r_mono.returncode != 0
    assert "SCION_HUB_TOKEN is unset" in r_mono.stderr


@pytest.mark.regression("DOGFOOD-P1-11")
def test_p1_11_refuses_skipping_customer_image_build_without_custom_non_base_override(tmp_path: pathlib.Path) -> None:
    """Locks P1-11: --skip-customer-image-build fails closed without a custom non-base --harness-image-antigravity."""
    kit_dir = tmp_path / "kit"
    _write_minimal_kit(kit_dir)
    base_img = f"us-central1-docker.pkg.dev/demo-hub/factory-images/generic-antigravity@sha256:{'a' * 64}"
    custom_img = f"us-central1-docker.pkg.dev/demo-sbx/sandbox-images/demo-antigravity@sha256:{'c' * 64}"
    manifest = json.loads((kit_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["images"] = {"generic-antigravity-runtime": base_img}
    (kit_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    repo = tmp_path / "repo"
    _make_git_repo(repo)
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory" / "Dockerfile.customer").write_text(
        f"ARG BASE_IMAGE={base_img}\nFROM ${{BASE_IMAGE}}\nUSER scion\nRUN jq --version\n",
        encoding="utf-8",
    )
    cfg = {
        **_v2_profile(existing_hub=False),
        "toolchain": {"dockerfile": ".factory/Dockerfile.customer", "verify_binaries": ["jq --version"]},
    }
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    bin_dir = tmp_path / "bin"
    _write_scion_stub(bin_dir, tmp_path / "scion.log")
    env = dict(os.environ, PATH=f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}")
    env.pop("SCION_HUB_TOKEN", None)
    env.pop("SCION_HUB_PROJECT_ID", None)

    # 1. --skip-customer-image-build with no --harness-image-antigravity -> fails closed.
    r_empty = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo),
            "--skip-customer-image-build",
            "--allow-unpushed-factory",
            "--no-start-coordinator",
        ],
        capture_output=True, text=True, env=env,
    )
    assert r_empty.returncode != 0
    assert "P1-11" in r_empty.stderr

    # 2. --skip-customer-image-build passing the pack BASE image -> still fails closed.
    r_base = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo),
            "--skip-customer-image-build",
            "--harness-image-antigravity", base_img,
            "--allow-unpushed-factory",
            "--no-start-coordinator",
        ],
        capture_output=True, text=True, env=env,
    )
    assert r_base.returncode != 0
    assert "P1-11" in r_base.stderr

    # 2b. Same base digest under a different registry path also fails closed (L6 digest comparison).
    same_digest_other_path = f"us-central1-docker.pkg.dev/demo-sbx/sandbox-images/aliased@sha256:{'a' * 64}"
    r_alias = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo),
            "--skip-customer-image-build",
            "--harness-image-antigravity", same_digest_other_path,
            "--allow-unpushed-factory",
            "--no-start-coordinator",
        ],
        capture_output=True, text=True, env=env,
    )
    assert r_alias.returncode != 0
    assert "P1-11" in r_alias.stderr

    # 3. --skip-customer-image-build with a distinct custom digest -> succeeds.
    r_custom = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo),
            "--skip-customer-image-build",
            "--harness-image-antigravity", custom_img,
            "--allow-unpushed-factory",
            "--no-start-coordinator",
        ],
        capture_output=True, text=True, env=env,
    )
    assert r_custom.returncode == 0, r_custom.stdout + r_custom.stderr
    assert "SKIP customer image build" in r_custom.stdout


@pytest.mark.regression("DOGFOOD-P1-13")
def test_p1_13_dockerless_settings_yaml_sets_linked_true_and_pat_warning_uses_stdin(tmp_path: pathlib.Path) -> None:
    """Locks P1-13: .scion/settings.yaml sets hub.linked=true (no deprecated hub.enabled) and PAT fallback pipes stdin."""
    cust_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "customer_image.sh"
    proj_uuid = "e5f6a1b2-5555-4555-8555-e5f6a1b2c3d4"

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith("/api/v1/projects/"):
                payload: Any = {"id": proj_uuid, "githubAppStatus": ""}
            elif self.path.startswith("/api/v1/projects"):
                payload = []
            elif self.path.startswith("/api/v1/runtime-brokers"):
                payload = [{"id": "brk-1", "colocated": True}]
            elif self.path.startswith("/api/v1/secrets"):
                payload = {"secrets": []}
            else:
                payload = {}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"id": proj_uuid}).encode())

        def log_message(self, *_: Any) -> None:
            return

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_address[1]
        repo = tmp_path / "linked-repo"
        _make_git_repo(repo)
        env = dict(os.environ, SCION_HUB_TOKEN="tok-p1-13")
        env.pop("SCION_HUB_PROJECT_ID", None)
        cfg_json = json.dumps({"slug": "linked-repo", "monorepo": {"enabled": False}})
        r_link = _run_bash(
            f'HUB_URL="http://127.0.0.1:{port}" TARGET_REPO="{repo}" PROJECT_SLUG="" '
            f'SIBLING_ROOT_SETTINGS_IGNORED="false" PROJ_FLAGS=() ensure_remote_hub_project \'{cfg_json}\'',
            env=env,
        )
        assert r_link.returncode == 0, r_link.stdout + r_link.stderr
        settings = yaml.safe_load((repo / ".scion" / "settings.yaml").read_text(encoding="utf-8"))
        assert settings["hub"]["linked"] is True
        assert "enabled" not in settings["hub"]
        assert settings["hub"]["project_id"] == proj_uuid

        r_warn = _run_bash(
            f'source "{cust_sh}"\n'
            f'HUB_URL="http://127.0.0.1:{port}" warn_github_token_injection_mode "{proj_uuid}"',
            env=env,
        )
        assert r_warn.returncode == 0
        assert f'gh auth token | scion hub secret set --project="{proj_uuid}" GITHUB_TOKEN -' in r_warn.stderr
        assert f'scion hub secret update --project="{proj_uuid}" GITHUB_TOKEN --injection-mode always' in r_warn.stderr
        assert '"$(gh auth token)"' not in r_warn.stderr
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.regression("DOGFOOD-TB-F4")
@pytest.mark.regression("DOGFOOD-TB-F6")
@pytest.mark.regression("DOGFOOD-P2-13")
@pytest.mark.regression("DOGFOOD-F6")
def test_p2_stage03_plan_never_suspend_dedicated_default_hc_and_venv_fallback(tmp_path: pathlib.Path) -> None:
    """Locks TB-F6 deferred --never-suspend, TB-F4 dedicated-Hub project default HC, P2-13 plan resolution, and F6 .venv."""
    kit_dir = tmp_path / "kit"
    (kit_dir / "templates" / "sw-coordinator").mkdir(parents=True)
    (kit_dir / "templates" / "sw-coordinator" / "scion-agent.yaml").write_text("schema_version: '1'\nskills: []\n", encoding="utf-8")
    (kit_dir / "templates" / "sw-developer").mkdir(parents=True)
    (kit_dir / "templates" / "sw-developer" / "scion-agent.yaml").write_text("schema_version: '1'\nskills: []\n", encoding="utf-8")
    (kit_dir / "skills" / "gcp-fde-guardrails").mkdir(parents=True)
    (kit_dir / "harness-configs" / "sw-antigravity-vertex").mkdir(parents=True)
    (kit_dir / "harness-configs" / "sw-claude-vertex").mkdir(parents=True)
    (kit_dir / "packs" / "generic").mkdir(parents=True)
    (kit_dir / "packs" / "generic" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    pinned_ag = "us-central1-docker.pkg.dev/demo/repo/generic-antigravity-runtime@sha256:" + ("a" * 64)
    pinned_cust = "us-central1-docker.pkg.dev/demo/repo/generic-custom@sha256:" + ("b" * 64)
    (kit_dir / "manifest.json").write_text(
        json.dumps({
            "pack": "generic",
            "pack_prefix": "sw",
            "pack_version": "0.10.0",
            "core_version": "0.10.0",
            "scion_tested": ["v0.5.0"],
            "skills": [],
            "images": {"generic-antigravity-runtime": pinned_ag},
        }),
        encoding="utf-8",
    )
    (kit_dir / "harness-configs" / "sw-antigravity-vertex" / "config.yaml").write_text(
        f"harness: antigravity\nimage: {pinned_ag}\n", encoding="utf-8"
    )
    (kit_dir / "harness-configs" / "sw-claude-vertex" / "config.yaml").write_text(
        f"harness: claude\nimage: {pinned_ag}\n", encoding="utf-8"
    )

    repo = tmp_path / "mono-repo"
    _make_git_repo(repo, "https://github.com/acme/mono-repo.git")
    (repo / ".factory" / "pay").mkdir(parents=True)
    (repo / ".factory" / "pay" / "coordinator-bootstrap-brief.md").write_text("# Standby\n", encoding="utf-8")
    (repo / ".factory" / "pay" / "Dockerfile.customer").write_text(
        f"ARG BASE_IMAGE={pinned_ag}\nFROM ${{BASE_IMAGE}}\nUSER scion\nRUN true\n", encoding="utf-8"
    )
    (repo / ".factory" / "pay" / "Dockerfile.customer-tester").write_text(
        f"ARG BASE_IMAGE={pinned_ag}\nFROM ${{BASE_IMAGE}}\nUSER scion\nRUN true\n", encoding="utf-8"
    )
    (repo / "skills" / "pay-rules").mkdir(parents=True)
    (repo / "skills" / "pay-rules" / "SKILL.md").write_text(
        "---\nname: pay-rules\ndescription: Payment domain guardrails.\n---\n\n# Pay Rules\n- source: https://github.com/GoogleCloudPlatform/scion\n",
        encoding="utf-8",
    )
    (repo / ".factory" / "pay" / "factory.yaml").write_text(
        yaml.safe_dump({
            "schema_version": "2",
            "slug": "mono-repo",
            "pack": "generic",
            "pack_version": "0.9.0",
            "confirmed_by": "Carlos",
            "existing_hub": False,
            "mode": "sandbox-direct",
            "deploy_target": "none",
            "diversity_profile": "cross-model",
            "autonomy": "supervised",
            "git_flow": {"base_branch": "main", "branch_pattern": "feat/<issue>", "commit_convention": "conventional-commits", "ci_platform": "github-actions"},
            "commands": {"lint": "ruff check .", "test": "pytest -q"},
            "monorepo": {"enabled": True, "subdir": "services/pay", "agent_prefix": "pay"},
            "kaizen": {"enabled": True, "coordinator_agent": "pay-coordinator", "schedule_cron": "0 9 * * 1-5", "time_zone": "America/Sao_Paulo"},
            "toolchain": {"dockerfile": ".factory/pay/Dockerfile.customer", "tester_dockerfile": ".factory/pay/Dockerfile.customer-tester"},
            "overlay_skills": [{"dir": "skills/pay-rules", "version": "1.0.0", "roles": ["developer"]}],
        }),
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    scion_log = tmp_path / "scion.log"
    write_executable(
        fake_bin / "scion",
        f"""#!/usr/bin/env bash
echo "$*" >> "{scion_log}"
case "${{1:-}}" in
  version) echo "scion v0.5.0" ;;
  --format) echo "[]" ;;
  help)
    if [[ "${{2:-}}" == "start" ]]; then
      echo "--never-suspend  Keep agent awake"
    fi
    ;;
  hub)
    if [[ "${{2:-}}" == "experiments" && "${{3:-}}" == "list" ]]; then
      echo '{{"experiments":[{{"name":"lifecycle.never_suspend","enabled":true}}]}}'
    elif [[ "${{2:-}}" == "settings" && "${{3:-}}" == "get" ]]; then
      echo "fail-open"
    else
      echo "Hub OK"
    fi
    ;;
  project)
    if [[ "${{2:-}}" == "skills" && "${{3:-}}" == "list" ]]; then
      echo "[]"
    else
      echo "ok"
    fi
    ;;
  *) echo "ok" ;;
esac
""",
    )
    write_executable(fake_bin / "gcloud", "#!/usr/bin/env bash\necho ok\n")
    env = dict(os.environ, PATH=f"{fake_bin}:{os.environ['PATH']}")
    env.pop("SCION_HUB_TOKEN", None)
    env.pop("SCION_HUB_PROJECT_ID", None)

    # P2-13: plan resolves pay-coordinator, isolated hc_prefix, customer Dockerfiles, overlays, and Kaizen schedule.
    r_plan = subprocess.run(
        [
            str(BOOTSTRAP_SH), "plan",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo),
            "--config", ".factory/pay/factory.yaml",
            "--skip-customer-image-build",
            "--harness-image-antigravity", pinned_cust,
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_plan.returncode == 0, r_plan.stdout + r_plan.stderr
    assert "coordinator_auto_start=enabled (pay-coordinator, standby via --task-file)" in r_plan.stdout
    assert "coordinator_template=sw-coordinator" in r_plan.stdout
    assert "sw-mono-repo-pay-" in r_plan.stdout
    assert "tester-antigravity-vertex [SKIP - --skip-customer-image-build set]" in r_plan.stdout
    assert "dockerfile=.factory/pay/Dockerfile.customer tester_dockerfile=.factory/pay/Dockerfile.customer-tester" in r_plan.stdout
    assert "skills/pay-rules [roles: developer]" in r_plan.stdout
    assert "kaizen=enabled:true cron:0 9 * * 1-5 tz:America/Sao_Paulo agent:pay-coordinator" in r_plan.stdout

    # TB-F6: ensure_coordinator_started includes --never-suspend in the deferred copy-paste command.
    reconcile_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh"
    cust_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "customer_image.sh"
    cfg_min = json.dumps({
        "kaizen": {"coordinator_agent": "pay-coordinator"},
        "roster": {"disabled_roles": []},
        "model_routing": {},
        "toolchain": {"dockerfile": ""},
    })
    r_defer = _run_bash(
        f'source "{cust_sh}"\n'
        f'source "{reconcile_sh}"\n'
        f'KIT_DIR="{kit_dir}"\nHUB_URL="http://127.0.0.1:18080"\nTARGET_REPO="{repo}"\nSTART_COORDINATOR="false"\n'
        f'HARNESS_IMAGE_ANTIGRAVITY=""\nPROJ_FLAGS=(--project demo-id)\n'
        f'ensure_coordinator_started "sw" "antigravity-vertex" \'{cfg_min}\' "" "sw-demo"',
        env=env,
    )
    assert r_defer.returncode == 0, r_defer.stdout + r_defer.stderr
    assert "--never-suspend" in r_defer.stdout
    assert "--project demo-id" in r_defer.stdout

    # TB-F4: dedicated Hub with custom image sets project-scoped default_harness_config via do_apply without clobbering Hub globals.
    (repo / ".scion").mkdir()
    proj_uuid = "a1b2c3d4-1111-4111-8111-a1b2c3d4e5f6"
    (repo / ".scion" / "settings.yaml").write_text(
        yaml.safe_dump({"schema_version": "1", "hub": {"linked": True, "endpoint": "http://127.0.0.1:18080", "project_id": proj_uuid}}),
        encoding="utf-8",
    )
    (repo / ".scion" / "factory-owner").write_text("mono-repo-pay\n", encoding="utf-8")
    # Remove tester_dockerfile for the skip-build apply check since --harness-image-antigravity supplies the core custom digest.
    apply_cfg = yaml.safe_load((repo / ".factory" / "pay" / "factory.yaml").read_text(encoding="utf-8"))
    apply_cfg["toolchain"] = {"dockerfile": ".factory/pay/Dockerfile.customer"}
    (repo / ".factory" / "pay" / "factory.yaml").write_text(yaml.safe_dump(apply_cfg), encoding="utf-8")
    scion_log.write_text("", encoding="utf-8")
    r_apply_tbf4 = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo),
            "--config", ".factory/pay/factory.yaml",
            "--project", proj_uuid,
            "--no-start-coordinator",
            "--allow-unpushed-factory",
            "--skip-customer-image-build",
            "--harness-image-antigravity", pinned_cust,
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_apply_tbf4.returncode == 0, r_apply_tbf4.stdout + r_apply_tbf4.stderr
    assert "SKIP hub-global default_harness_config update" in r_apply_tbf4.stdout
    assert "SET PROJECT SETTING: default_harness_config=sw-mono-repo-pay-" in r_apply_tbf4.stdout
    assert "--never-suspend" in r_apply_tbf4.stdout
    logged = scion_log.read_text(encoding="utf-8")
    assert "hub settings set default_harness_config" not in logged
    assert f"project settings set --project={proj_uuid} default_harness_config sw-mono-repo-pay-" in logged

    # M4 + P2-M2: dedicated Hub failure with >5 KB stderr + access_token degrades to a redacted WARNING without rc 141 SIGPIPE.
    big_pad = "x" * 5200
    write_executable(
        fake_bin / "scion",
        f'#!/usr/bin/env bash\nprintf \'%s\\n\' \'HTTP 403 Bearer super-secret-tok-123 {{"access_token": "tok-json-999"}} {big_pad}\' >&2\nexit 1\n',
    )
    r_warn_m4 = _run_bash(
        f'shopt -s inherit_errexit 2>/dev/null || true\n'
        f'HUB_URL="http://127.0.0.1:18080"\nPROJ_FLAGS=()\nALLOW_MISSING_PROJECT_LIMITS="false"\n'
        f'set_project_default_harness_config "{proj_uuid}" "sw-mono-repo-pay-775042-antigravity-vertex" "warn"',
        env=env,
    )
    assert r_warn_m4.returncode == 0, r_warn_m4.stderr
    assert "WARNING: Dedicated Hub could not set project default_harness_config" in r_warn_m4.stderr
    assert "super-secret-tok-123" not in r_warn_m4.stderr
    assert "tok-json-999" not in r_warn_m4.stderr
    assert "[REDACTED]" in r_warn_m4.stderr

    # F6 + H3 + P2-L3 + L8: stage-release-kit.sh resolves trusted PYTHON_BIN lazily on real stamping and never executes CWD .venv binaries.
    # Copy stage-release-kit.sh into an isolated fake repo root so CI runners without REPO_ROOT/.venv exercise the exact fallback path.
    fake_factory_repo = tmp_path / "fake-factory-repo"
    fake_stage_dir = fake_factory_repo / "deploy" / "03-hub-bootstrap"
    fake_stage_dir.mkdir(parents=True)
    stage_sh = fake_stage_dir / "stage-release-kit.sh"
    shutil.copy2(REPO_ROOT / "deploy" / "03-hub-bootstrap" / "stage-release-kit.sh", stage_sh)
    (fake_factory_repo / ".venv" / "bin").mkdir(parents=True)
    write_executable(
        fake_factory_repo / ".venv" / "bin" / "python3",
        f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n',
    )
    no_yaml_bin = tmp_path / "no-yaml-bin"
    no_yaml_bin.mkdir()
    write_executable(no_yaml_bin / "python3", "#!/usr/bin/env bash\nexit 1\n")
    write_executable(
        no_yaml_bin / "gcloud",
        f"""#!/usr/bin/env bash
if [[ "${{1:-}}" == "artifacts" ]]; then
  echo "sha256:{'c' * 64}"
  exit 0
fi
exit 0
""",
    )
    untrusted_cwd = tmp_path / "untrusted-customer-repo"
    (untrusted_cwd / ".venv" / "bin").mkdir(parents=True)
    pwn_marker = tmp_path / "cwd-pwned"
    write_executable(untrusted_cwd / ".venv" / "bin" / "python3", f"#!/usr/bin/env bash\ntouch '{pwn_marker}'\nexit 0\n")
    write_executable(untrusted_cwd / ".venv" / "bin" / "gcloud", f"#!/usr/bin/env bash\ntouch '{pwn_marker}'\nexit 0\n")
    lz_json = tmp_path / "lz.json"
    lz_json.write_text(json.dumps({
        "artifact_registry_url": {"value": "us-central1-docker.pkg.dev/demo/repo"},
        "hub_project_id": {"value": "demo-hub"},
        "region": {"value": "us-central1"},
    }), encoding="utf-8")
    f6_env = dict(os.environ, PATH=f"{no_yaml_bin}:{os.environ['PATH']}")
    # Real rebuild run with mocked gcloud exercises lazy PYTHON_BIN YAML stamping on sw-antigravity-vertex/config.yaml.
    r_stage = subprocess.run(
        [
            str(stage_sh),
            "--kit", str(kit_dir),
            "--landing-zone", str(lz_json),
            "--antigravity-base-image", pinned_ag,
        ],
        cwd=str(untrusted_cwd),
        env=f6_env, text=True, capture_output=True, check=False,
    )
    assert r_stage.returncode == 0, r_stage.stdout + r_stage.stderr
    assert "STAMPED HARNESS IMAGE:" in r_stage.stdout
    stamped_hc = yaml.safe_load((kit_dir / "harness-configs" / "sw-antigravity-vertex" / "config.yaml").read_text(encoding="utf-8"))
    assert stamped_hc["image"] == f"us-central1-docker.pkg.dev/demo/repo/generic-antigravity-runtime@sha256:{'c' * 64}"
    assert not pwn_marker.exists()


@pytest.mark.regression("ISSUE-58")
def test_ensure_kaizen_schedule_day2_message_upgrade_skip_and_opt_out(tmp_path: pathlib.Path) -> None:
    """Locks H1, N1, N2, N4: handles real Scion v0.4.0 JSON-string payload, object/top-level/malformed shapes, and per-coordinator private state."""
    reconcile_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh"
    fake_bin = tmp_path / "bin"
    sched_file = tmp_path / "schedules.json"
    calls_log = tmp_path / "scion_calls.log"
    write_executable(
        fake_bin / "scion",
        f"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "{calls_log}"
if [[ "$*" == *"schedule list"* ]]; then
  cat "{sched_file}"
  exit 0
fi
exit 0
""",
    )
    env = dict(os.environ, PATH=f"{fake_bin}:{os.environ['PATH']}")

    expected_v2_msg = (
        "Run daily closed-loop Kaizen cycle: run git fetch --quiet origin (read-only) then "
        'python3 /opt/gcp-fde/kaizen_collect.py --repo . --standing-ref origin/HEAD '
        '--history-dir "$HOME/.local/state/gcp-fde/kaizen/sw-coordinator/snapshots" '
        "--out /scion-volumes/scratchpad/kaizen-snapshot.json --exit-if-idle. "
        "If exit code is 3 (KAIZEN IDLE), log the quiet skip and stop without spawning sw-kaizen-analyst. "
        "If exit code is 4 (retryable state conflict), retry the collector once then stop if it does not exit 0. "
        "If exit code is any other non-zero value, stop without spawning sw-kaizen-analyst or reading --out. "
        "Only when exit code is 0, verify the exact per-run <snapshot_path> and sha256 printed by "
        "KAIZEN SNAPSHOT READY: <snapshot_path> (sha256=<hex>[, run_id=<run_id>]), "
        "run python3 /opt/gcp-fde/pr_unit_economics.py --snapshot <snapshot_path> --repo . --post-pr-comments || true, "
        "then spawn sw-kaizen-analyst (--role baseline, worker SA) reading <snapshot_path>, "
        "publish report and Artifact, then retire it. "
        "After sw-kaizen-analyst completes successfully, if KAIZEN SNAPSHOT READY printed run_id=<run_id>, "
        "run python3 /opt/gcp-fde/kaizen_collect.py "
        '--history-dir "$HOME/.local/state/gcp-fde/kaizen/sw-coordinator/snapshots" '
        "--ack-feedback --run-id <run_id> "
        "(skip on failure so unreviewed directives retry)."
    )

    # 1. Real Scion v0.4.0 wire shape (schedules.schedules[] with JSON-string payload) carrying stale v0.10.0 message MUST upgrade.
    sched_file.write_text(
        json.dumps({
            "schedules": {
                "schedules": [{
                    "id": "sch-old-wire",
                    "name": "daily-kaizen",
                    "cronExpr": "0 0 * * *",
                    "timeZone": "America/Sao_Paulo",
                    "eventType": "message",
                    "payload": json.dumps({
                        "agentName": "sw-coordinator",
                        "message": "Run daily closed-loop Kaizen cycle: spawn sw-kaizen-analyst (--role baseline, worker SA), collect 0-token telemetry, publish report and Artifact, then retire it.",
                        "wake": True,
                    }),
                    "status": "active",
                }],
                "truncated": False,
            }
        }),
        encoding="utf-8",
    )
    res_up = _run_bash(
        f'source "{reconcile_sh}"\n'
        f'PROJ_FLAGS=(--project demo-proj)\nHUB_URL="https://hub.example.test"\n'
        f'ensure_kaizen_schedule sw true "0 0 * * *" "America/Sao_Paulo" sw-coordinator false false\n',
        env=env,
    )
    assert res_up.returncode == 0, res_up.stdout + res_up.stderr
    assert "SCHEDULED KAIZEN: daily-kaizen" in res_up.stdout
    up_calls = calls_log.read_text(encoding="utf-8")
    assert "schedule delete sch-old-wire" in up_calls
    assert "schedule create-recurring" in up_calls
    assert "git fetch --quiet origin" in up_calls
    assert "--standing-ref origin/HEAD" in up_calls
    assert '$HOME/.local/state/gcp-fde/kaizen/sw-coordinator/snapshots' in up_calls
    assert "--exit-if-idle" in up_calls
    assert "--post-pr-comments" in up_calls

    # 2. All three valid Hub JSON shapes matching v2 message MUST SKIP without delete or create (N2).
    matching_shapes = [
        ("wire_string_payload", {
            "schedules": {
                "schedules": [{
                    "id": "sch-v2-wire",
                    "name": "daily-kaizen",
                    "cronExpr": "0 0 * * *",
                    "timeZone": "America/Sao_Paulo",
                    "eventType": "message",
                    "payload": json.dumps({"agentName": "sw-coordinator", "message": expected_v2_msg, "wake": True}),
                    "status": "active",
                }],
            },
        }, "sch-v2-wire"),
        ("object_payload", [{
            "id": "sch-v2-obj",
            "name": "daily-kaizen",
            "cronExpr": "0 0 * * *",
            "timeZone": "America/Sao_Paulo",
            "payload": {"agentName": "sw-coordinator", "message": expected_v2_msg},
            "status": "active",
        }], "sch-v2-obj"),
        ("toplevel_legacy", [{
            "id": "sch-v2-top",
            "name": "daily-kaizen",
            "agent": "sw-coordinator",
            "cronExpr": "0 0 * * *",
            "timeZone": "America/Sao_Paulo",
            "message": expected_v2_msg,
            "status": "active",
        }], "sch-v2-top"),
    ]
    for label, fixture, sched_id in matching_shapes:
        sched_file.write_text(json.dumps(fixture), encoding="utf-8")
        calls_log.write_text("", encoding="utf-8")
        res_skip = _run_bash(
            f'source "{reconcile_sh}"\n'
            f'PROJ_FLAGS=(--project demo-proj)\nHUB_URL="https://hub.example.test"\n'
            f'ensure_kaizen_schedule sw true "0 0 * * *" "America/Sao_Paulo" sw-coordinator false false\n',
            env=env,
        )
        assert res_skip.returncode == 0, f"{label}: {res_skip.stdout} {res_skip.stderr}"
        assert f"SKIP schedule: daily-kaizen ({sched_id}) already registered" in res_skip.stdout, label
        skip_calls = calls_log.read_text(encoding="utf-8")
        assert "schedule delete" not in skip_calls, label
        assert "schedule create-recurring" not in skip_calls, label

    # 3. Malformed non-JSON string payload MUST NOT abort apply under set -e; reconciles cleanly (N2).
    sched_file.write_text(
        json.dumps({"schedules": {"schedules": [{
            "id": "sch-corrupt",
            "name": "daily-kaizen",
            "cronExpr": "0 0 * * *",
            "timeZone": "America/Sao_Paulo",
            "payload": "{not-valid-json",
            "status": "active",
        }]}}),
        encoding="utf-8",
    )
    calls_log.write_text("", encoding="utf-8")
    res_corrupt = _run_bash(
        f'source "{reconcile_sh}"\n'
        f'PROJ_FLAGS=(--project demo-proj)\nHUB_URL="https://hub.example.test"\n'
        f'ensure_kaizen_schedule sw true "0 0 * * *" "America/Sao_Paulo" sw-coordinator false false\n',
        env=env,
    )
    assert res_corrupt.returncode == 0, res_corrupt.stdout + res_corrupt.stderr
    assert "schedule delete sch-corrupt" in calls_log.read_text(encoding="utf-8")
    assert "schedule create-recurring" in calls_log.read_text(encoding="utf-8")

    # 4. Monorepo sibling coordinators get distinct private state dirs and schedule names (N4).
    sched_file.write_text("[]", encoding="utf-8")
    calls_log.write_text("", encoding="utf-8")
    res_mono = _run_bash(
        f'source "{reconcile_sh}"\n'
        f'PROJ_FLAGS=(--project demo-proj)\nHUB_URL="https://hub.example.test"\n'
        f'ensure_kaizen_schedule sw true "0 0 * * *" "America/Sao_Paulo" pay-coordinator false true\n'
        f'ensure_kaizen_schedule sw true "0 0 * * *" "America/Sao_Paulo" web-coordinator false true\n',
        env=env,
    )
    assert res_mono.returncode == 0, res_mono.stdout + res_mono.stderr
    mono_calls = calls_log.read_text(encoding="utf-8")
    assert "daily-kaizen-pay-coordinator" in mono_calls
    assert "daily-kaizen-web-coordinator" in mono_calls
    assert "$HOME/.local/state/gcp-fde/kaizen/pay-coordinator/snapshots" in mono_calls
    assert "$HOME/.local/state/gcp-fde/kaizen/web-coordinator/snapshots" in mono_calls

    # 5. Day-2 opt-out (kaizen.enabled=false) deletes active real-wire schedule matching payload.agentName cleanly.
    sched_file.write_text(json.dumps(matching_shapes[0][1]), encoding="utf-8")
    calls_log.write_text("", encoding="utf-8")
    res_off = _run_bash(
        f'source "{reconcile_sh}"\n'
        f'PROJ_FLAGS=(--project demo-proj)\nHUB_URL="https://hub.example.test"\n'
        f'ensure_kaizen_schedule sw false "0 0 * * *" "America/Sao_Paulo" sw-coordinator false false\n',
        env=env,
    )
    assert res_off.returncode == 0, res_off.stdout + res_off.stderr
    assert "DELETED STALE KAIZEN SCHEDULE: daily-kaizen (sch-v2-wire)" in res_off.stdout
    assert "schedule delete sch-v2-wire" in calls_log.read_text(encoding="utf-8")


@pytest.mark.regression("Q10-F7")
def test_q10_f7_delta_watcher_sa_demoted_from_member_to_viewer_and_invited_warns(tmp_path: pathlib.Path) -> None:
    """Locks Q10-F7, C-01, C1: demotes active member on both intake=true and opt-out, fails closed on 500/missing role, re-reads on 409."""
    reconcile_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh"
    proj_uuid = "d4e5f6a1-4444-4444-8444-d4e5f6a1b2c3"
    dw_sa = "dw@demo-hub.iam.gserviceaccount.com"
    lz = tmp_path / "lz.json"
    lz.write_text(json.dumps({"delta_watcher_sa_email": {"value": dw_sa}}), encoding="utf-8")
    state: dict[str, Any] = {
        "users": [{"id": "u-dw", "email": dw_sa, "role": "member", "status": "active"}],
        "roles": [{"id": "r-dw", "name": "delta-watcher-messenger"}],
        "bindings": [{"id": "b-1", "principalType": "user", "principalId": "u-dw", "roleDefinitionId": "r-dw", "scopeType": "project", "scopeId": proj_uuid}],
        "patches": [],
        "posts": [],
        "deletes": [],
        "patch_status": 200,
    }

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith("/api/v1/users"):
                payload = {"users": state["users"]}
            elif self.path.startswith("/api/v1/admin/roles"):
                payload = {"roles": state["roles"]}
            elif self.path.startswith("/api/v1/admin/role-bindings"):
                payload = {"bindings": state["bindings"]}
            else:
                payload = {}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            state["posts"].append((self.path, json.loads(raw.decode() or "{}")))
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"id": "b-new"}).encode())

        def do_DELETE(self) -> None:
            state["deletes"].append(self.path)
            bid = self.path.rsplit("/", 1)[-1]
            state["bindings"] = [b for b in state["bindings"] if b["id"] != bid]
            self.send_response(204)
            self.end_headers()

        def do_PATCH(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = json.loads(raw.decode() or "{}")
            state["patches"].append((self.path, body))
            code = int(state["patch_status"])
            if state.get("on_patch_status"):
                state["users"][0]["status"] = state.pop("on_patch_status")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": code == 200}).encode())

        def log_message(self, *_: Any) -> None:
            return

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_address[1]
        env = dict(os.environ, SCION_HUB_TOKEN="tok-q10-f7")

        def _cmd(flag: str) -> str:
            return f'source "{reconcile_sh}"\nHUB_URL="http://127.0.0.1:{port}" LANDING_ZONE_JSON="{lz}" ensure_delta_watcher_hub_rbac "{proj_uuid}" "{flag}"'

        # 1. Active member -> PATCH {"role":"viewer"}.
        r1 = _run_bash(_cmd("true"), env=env)
        assert r1.returncode == 0 and "DEMOTED DELTA WATCHER SYSTEM ROLE" in r1.stdout
        assert state["patches"] == [("/api/v1/users/u-dw", {"role": "viewer"})]

        # 2. Active viewer -> zero PATCH (idempotent) + VERIFIED log.
        state["users"][0]["role"] = "viewer"
        state["patches"].clear()
        r2 = _run_bash(_cmd("true"), env=env)
        assert r2.returncode == 0 and state["patches"] == [] and "VERIFIED DELTA WATCHER SYSTEM ROLE" in r2.stdout

        # 3. Day-2 opt-out (intake=false) still revokes binding AND demotes active member to viewer (C-01).
        state["users"][0] = {"id": "u-dw", "email": dw_sa, "role": "member", "status": "active"}
        state["patches"].clear()
        state["deletes"].clear()
        r_opt = _run_bash(_cmd("false"), env=env)
        assert r_opt.returncode == 0
        assert "/api/v1/admin/role-bindings/b-1" in state["deletes"]
        assert state["patches"] == [("/api/v1/users/u-dw", {"role": "viewer"})]

        # 4. Invited -> NOTE without calling PATCH (Scion returns 409).
        state["users"][0] = {"id": "u-dw", "email": dw_sa, "role": "member", "status": "invited"}
        state["patches"].clear()
        r3 = _run_bash(_cmd("true"), env=env)
        assert r3.returncode == 0 and state["patches"] == [] and "NOTE:" in r3.stdout

        # 5. Active member receiving HTTP 409 while still active -> fails closed before binding (C1).
        state["users"][0] = {"id": "u-dw", "email": dw_sa, "role": "member", "status": "active"}
        state["bindings"] = []
        state["posts"].clear()
        state["patch_status"] = 409
        r4 = _run_bash(_cmd("true"), env=env)
        assert r4.returncode == 1 and "HTTP 409" in r4.stderr and state["posts"] == []

        # 5b. Active member receiving HTTP 409 whose re-read confirms status='invited' -> warns cleanly (C1).
        state["users"][0] = {"id": "u-dw", "email": dw_sa, "role": "member", "status": "active"}
        state["on_patch_status"] = "invited"
        r4_inv = _run_bash(_cmd("true"), env=env)
        assert r4_inv.returncode == 0 and "confirmed status='invited'" in r4_inv.stderr
        state["users"][0] = {"id": "u-dw", "email": dw_sa, "role": "member", "status": "active"}
        state["bindings"] = []
        state["posts"].clear()

        # 6. Active member receiving HTTP 500 -> fails closed before binding (C1).
        state["patch_status"] = 500
        r500 = _run_bash(_cmd("true"), env=env)
        assert r500.returncode == 1 and "HTTP 500" in r500.stderr and state["posts"] == []

        # 7. Active user with missing role -> fails closed before binding (C1, C-03).
        state["users"][0] = {"id": "u-dw", "email": dw_sa, "status": "active"}
        r_miss = _run_bash(_cmd("true"), env=env)
        assert r_miss.returncode == 1 and "missing" in r_miss.stderr and state["posts"] == []

        # 8. Non-SA email is never patched.
        lz.write_text(json.dumps({"delta_watcher_sa_email": {"value": "human@example.com"}}), encoding="utf-8")
        state["users"][0] = {"id": "u-h", "email": "human@example.com", "role": "member", "status": "active"}
        state["bindings"] = [{"id": "b-h", "principalType": "user", "principalId": "u-h", "roleDefinitionId": "r-dw", "scopeType": "project", "scopeId": proj_uuid}]
        state["patches"].clear()
        r5 = _run_bash(_cmd("true"), env=env)
        assert r5.returncode == 0 and state["patches"] == []
    finally:
        srv.shutdown()
        srv.server_close()




