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
            "max_wip": 3,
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
    """Creates a minimal offline Release Kit fixture for bootstrap-hub-project.sh tests."""
    (kit_dir / "templates" / "sw-coordinator").mkdir(parents=True, exist_ok=True)
    (kit_dir / "templates" / "sw-developer").mkdir(parents=True, exist_ok=True)
    (kit_dir / "skills").mkdir(parents=True, exist_ok=True)
    manifest = {
        "pack": "generic",
        "pack_prefix": "sw",
        "pack_version": "0.6.0",
        "scion_tested": ["v0.4.0-preview.4"],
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
) -> None:
    """Writes a deterministic scion CLI stub simulating experiment payloads and project settings behavior."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "scion"
    exp_file = bin_dir / "experiments.json"
    exp_file.write_text(experiments_json, encoding="utf-8")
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
  *"project settings set"*)
    if [[ "{str(fail_project_settings).lower()}" == "true" ]]; then
      echo "Error: unsupported project setting" >&2
      exit 1
    fi
    exit 0
    ;;
  *"hub status"*)
    echo "Hub Status: healthy"
    exit 0
    ;;
  *"--format json list"*|*"--format json project skills list"*|*"--format json schedule list"*)
    echo "[]"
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
        _write_scion_stub(
            bin_dir, log_path,
            experiments_json='[{"name":"lifecycle.never_suspend","enabled":false}]',
            allow_enable=True,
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
    assert f"project settings set --project={project_uuid} default_max_duration 15m" in scion_calls
    assert f"project settings set --project={project_uuid} default_max_turns 12" in scion_calls
    assert f"project settings set --project={project_uuid} default_max_model_calls 20" in scion_calls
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
        assert "Could not set project limit" in res_lim_fail.stderr

        res_lim_override = subprocess.run(
            [str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", f"http://127.0.0.1:{port}", "--repo", str(repo_http), "--project", "demo-app", "--broker", "b-2", "--allow-missing-project-limits", "--allow-unpushed-factory", "--no-start-coordinator"],
            capture_output=True, text=True, env=env_fail_lim,
        )
        assert res_lim_override.returncode == 0, res_lim_override.stdout + res_lim_override.stderr
    finally:
        server.shutdown()
        server.server_close()


def test_delta_watcher_tf_least_privilege_openid_token_creator_and_modular_hub_api() -> None:
    """Confirms Stage 01 delta_watcher.tf uses OpenIdTokenCreator (L6) and Stage 03 modularizes Hub API (M7)."""
    text = DELTA_WATCHER_TF.read_text(encoding="utf-8")
    assert 'resource "google_project_service_identity" "delta_watcher_scheduler_agent"' in text
    assert 'service = "cloudscheduler.googleapis.com"' in text
    assert 'resource "google_service_account_iam_member" "delta_watcher_scheduler_token_creator"' in text
    assert re.search(r'role\s+=\s+"roles/iam\.serviceAccountOpenIdTokenCreator"', text)
    assert "roles/iam.serviceAccountTokenCreator" not in text
    assert "google_service_account.delta_watcher_invoker[0].name" in text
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
