"""Direct Bash unit tests for deploy/03-hub-bootstrap/lib/hub_api.sh helper functions.

Sources hub_api.sh directly in isolated Bash subshells to test validate_uuid_or_fail,
validate_hub_url_for_api, hub_api_request, fetch_all_hub_projects pagination, and
check_never_suspend_experiment across all supported Scion Hub JSON response shapes.
"""
from __future__ import annotations

import os
import pathlib
import subprocess

from tests.helpers.fake_cli import write_executable

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HUB_API_SH = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"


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
