"""Regression tests for stateless Cloud Run IAP SA auth (Issue #53, WK-009).

Verifies strict HTTPS/port/query/SA validation, single-quote and control-character rejection,
`SCION_TRANSPORT_TOKEN_CMD` handling for paths with spaces, diskless `signJwt` execution,
optional `x-goog-user-project` forwarding, `600s` TTL and `120s` refresh margin, inherited
`SCION_*` env stripping parity, unexported `IAP_JWT_TOKEN` parent-shell cache reuse and
pre-subshell refresh, `curl -q -K -` piping against a real local HTTPS server, HTTP `3xx`
rejection in both `hub_api_request` and `doctor.py`, Day-2 `admin_emails` reconciliation,
`scion admin promote` / `hubPublicUrl` checks, and Stage 01/02 Terraform invariants.
"""
from __future__ import annotations

import http.server
import io
import json
import os
import pathlib
import re
import shlex
import shutil
import ssl
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any

import pytest
import yaml

from scripts.lib import iap_sa_auth
from scripts.lib.doctor import (
    _build_iap_scion_env,
    _default_hub_get,
    _redact_nested_secrets,
    check_hub_token_budgets_readiness,
    run_doctor,
)
from scripts.lib.iap_sa_auth import (
    DEFAULT_TTL_SECONDS,
    INHERITED_SCION_AUTH_ENV_VARS,
    REFRESH_MARGIN_SECONDS,
    SIGN_TIMEOUT_SECONDS,
    build_transport_token_cmd,
    format_hub_admin_promote_hint,
    iap_jwt_audience,
    mint_iap_sa_jwt,
    validate_https_hub_url,
    validate_service_account_email,
)
from scripts.lib.io_utils import redact_secrets
from tests.helpers.fake_cli import create_fake_scion
from tests.helpers.hcl import iter_blocks, load_tf_tree, strip_hcl_comments
from tests.helpers.paths import REPO_ROOT

SYNTH_JWT_1 = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0ZXN0LTEifQ.c2lnbmF0dXJlLW9uZQ"
SYNTH_JWT_2 = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0ZXN0LTIifQ.c2lnbmF0dXJlLXR3bw"
SAMPLE_SA = "fac-01-hub-admin@ephem-hub-01.iam.gserviceaccount.com"
SAMPLE_HUB = "https://fac-01-iap-proxy-123456789.us-central1.run.app"


def _write_exec(path: pathlib.Path, content: str) -> None:
    """Writes an executable script file owned by the current user."""
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.mark.regression("ISSUE-53")
@pytest.mark.regression("ADV-L11")
@pytest.mark.regression("WK-009")
def test_iap_sa_validators_claims_cmd_builder_and_secret_redaction(tmp_path: pathlib.Path) -> None:
    """Locks strict URL/SA validation, 600s/120s TTL bounds, single-quoted token command, and shared redaction."""
    assert DEFAULT_TTL_SECONDS == 600
    assert REFRESH_MARGIN_SECONDS == 120
    assert REFRESH_MARGIN_SECONDS < DEFAULT_TTL_SECONDS / 2
    assert SIGN_TIMEOUT_SECONDS <= 12
    assert not hasattr(iap_sa_auth, "IAPLoopbackProxy")
    assert not hasattr(iap_sa_auth, "redact_auth_secrets")

    assert validate_https_hub_url(f" {SAMPLE_HUB}/ ") == SAMPLE_HUB
    assert validate_https_hub_url(f"{SAMPLE_HUB}:443/") == SAMPLE_HUB
    assert iap_jwt_audience(f"{SAMPLE_HUB}:443/api/v1") == f"{SAMPLE_HUB}/*"
    assert validate_service_account_email(f" {SAMPLE_SA} ") == SAMPLE_SA

    for bad_url in (
        "http://127.0.0.1:8080",
        "http://hub.example.run.app",
        "https://",
        "https://@hub.example.run.app",
        f"{SAMPLE_HUB}\nX-Evil: 1",
        f"{SAMPLE_HUB}\x1b[2K",
        "https://user:pass@hub.example.run.app",
        "https://hub.example.run.app with space",
        f"{SAMPLE_HUB}/?x=1",
        f"{SAMPLE_HUB}/#frag",
        f"{SAMPLE_HUB}?",
        f"{SAMPLE_HUB}?///",
        f"{SAMPLE_HUB}#",
        f"{SAMPLE_HUB}#///",
        f"{SAMPLE_HUB}/tenant",
        f"{SAMPLE_HUB}:0",
        f"{SAMPLE_HUB}:0443",
        f"{SAMPLE_HUB}:65536",
        f"{SAMPLE_HUB}:",
        "https://[malformed",
        "https://[::1%25eth0]",
        "https://hub.example.run.app/$(id)",
        f"{SAMPLE_HUB}/o'brien",
    ):
        with pytest.raises(ValueError):
            build_transport_token_cmd(sys.executable, "/opt/iap_sa_auth.py", bad_url, SAMPLE_SA)

    for bad_sa in ("admin@example.com", f"{SAMPLE_SA}\r\n", "bad sa@proj.iam.gserviceaccount.com", ""):
        with pytest.raises(ValueError):
            validate_service_account_email(bad_sa)

    for bad_part in ("/tmp/o'brien/iap_sa_auth.py", "/tmp/bad\npath/iap_sa_auth.py", "/tmp/bad\x7f/iap_sa_auth.py", ""):
        with pytest.raises(ValueError):
            build_transport_token_cmd(sys.executable, bad_part, SAMPLE_HUB, SAMPLE_SA)
    with pytest.raises(ValueError):
        build_transport_token_cmd("/usr/bin/py'3", "/opt/iap_sa_auth.py", SAMPLE_HUB, SAMPLE_SA)
    with pytest.raises(ValueError):
        build_transport_token_cmd(sys.executable, "/opt/iap_sa_auth.py", SAMPLE_HUB, SAMPLE_SA, gcloud_config="bad'cfg")

    # Release Kit in a directory containing spaces splits cleanly under shell-free single-quote parsing.
    spaced_script = tmp_path / "my release kit" / "scripts" / "lib" / "iap_sa_auth.py"
    spaced_script.parent.mkdir(parents=True)
    cmd_str = build_transport_token_cmd(
        "/tmp/py bin/python3", str(spaced_script), SAMPLE_HUB, SAMPLE_SA, gcloud_config="corp-cfg"
    )
    assert shlex.split(cmd_str) == [
        "/tmp/py bin/python3",
        str(spaced_script),
        "mint",
        "--hub",
        SAMPLE_HUB,
        "--sa",
        SAMPLE_SA,
        "--ttl",
        "600",
        "--gcloud-config",
        "corp-cfg",
    ]

    captured_claims: list[dict[str, object]] = []

    def _fake_sign(sa: str, claims: dict[str, object], cfg: str) -> str:
        assert sa == SAMPLE_SA and cfg == "corp-cfg"
        captured_claims.append(dict(claims))
        return f"  {SYNTH_JWT_1}\n"

    tok, exp = mint_iap_sa_jwt(SAMPLE_HUB, SAMPLE_SA, gcloud_config="corp-cfg", sign_fn=_fake_sign, now_fn=lambda: 1700000000.0)
    assert tok == SYNTH_JWT_1 and exp == 1700000600
    assert captured_claims[0] == {
        "iss": SAMPLE_SA,
        "sub": SAMPLE_SA,
        "aud": f"{SAMPLE_HUB}/*",
        "iat": 1700000000,
        "exp": 1700000600,
    }
    with pytest.raises(ValueError, match="CR/LF"):
        mint_iap_sa_jwt(SAMPLE_HUB, SAMPLE_SA, sign_fn=lambda *_a: f"{SYNTH_JWT_1}\nEvil")

    # Q05-F2: Shared io_utils.redact_secrets strips Bearer, compact JWTs, and OAuth tokens without literal prefixes.
    oauth_sample = "y" + "a29.synthetic_redaction_probe_token"
    redacted = redact_secrets(f"Proxy-Authorization: Bearer {SYNTH_JWT_1} token={oauth_sample} raw={SYNTH_JWT_2}")
    assert SYNTH_JWT_1 not in redacted and SYNTH_JWT_2 not in redacted and oauth_sample not in redacted
    assert "[REDACTED]" in redacted


@pytest.mark.regression("WK-009")
def test_iap_sa_diskless_sign_jwt_quota_project_timeout_and_sanitized_stderr(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verifies diskless signJwt omits x-goog-user-project unless configured, enforces <=12s timeout, and prints raw JWT."""
    fake_tok = "y" + "a29.synthetic_access_token_xyz"
    seen_gcloud: list[list[str]] = []
    seen_http: list[tuple[str, dict[str, str], dict[str, Any], float]] = []
    quota_val = "(unset)"

    def _fake_run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        seen_gcloud.append(cmd)
        if cmd[:3] == ["gcloud", "auth", "print-access-token"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{fake_tok}\n", stderr="")
        if cmd[:4] == ["gcloud", "config", "get-value", "billing/quota_project"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{quota_val}\n", stderr="Your active configuration is: [corp]\n")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unexpected")

    class _Resp:
        status = 200

        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    class _Opener:
        def open(self, req: urllib.request.Request, timeout: float = 0) -> _Resp:
            hdrs = {k.lower(): v for k, v in req.header_items()}
            seen_http.append((req.full_url, hdrs, json.loads((req.data or b"{}").decode("utf-8")), timeout))
            return _Resp(json.dumps({"signedJwt": SYNTH_JWT_1}).encode("utf-8"))

    monkeypatch.setattr(iap_sa_auth.subprocess, "run", _fake_run)
    monkeypatch.setattr(iap_sa_auth.urllib.request, "build_opener", lambda *_a: _Opener())

    # 1. billing/quota_project=(unset) -> omit x-goog-user-project header and keep CLOUDSDK_CONFIG/--configuration intact.
    rc = iap_sa_auth.main(["mint", "--hub", SAMPLE_HUB, "--sa", SAMPLE_SA, "--gcloud-config", "corp-cfg"])
    captured = capsys.readouterr()
    assert rc == 0 and captured.err == ""
    assert captured.out == SYNTH_JWT_1 and "\n" not in captured.out and "\r" not in captured.out
    assert "--configuration=corp-cfg" in seen_gcloud[0]
    assert "--configuration=corp-cfg" in seen_gcloud[1]
    assert seen_http[0][1]["authorization"] == f"Bearer {fake_tok}"
    assert "x-goog-user-project" not in seen_http[0][1]
    assert 0 < seen_http[0][3] <= SIGN_TIMEOUT_SECONDS
    payload_claims = json.loads(seen_http[0][2]["payload"])
    assert payload_claims["aud"] == f"{SAMPLE_HUB}/*" and payload_claims["exp"] - payload_claims["iat"] == 600

    # 2. billing/quota_project set -> send x-goog-user-project.
    quota_val = "billing-proj-01"
    tok2, _ = mint_iap_sa_jwt(SAMPLE_HUB, SAMPLE_SA)
    assert tok2 == SYNTH_JWT_1
    assert seen_http[1][1]["x-goog-user-project"] == "billing-proj-01"

    # 3. HTTP error / timeout redacts Bearer and OAuth tokens on stderr.
    class _FailOpener:
        def open(self, req: urllib.request.Request, timeout: float = 0) -> _Resp:  # noqa: ARG002
            raise urllib.error.HTTPError(
                req.full_url, 403, "Forbidden", {}, io.BytesIO(f"denied Bearer {fake_tok}".encode("utf-8"))  # type: ignore[arg-type]
            )

    monkeypatch.setattr(iap_sa_auth.urllib.request, "build_opener", lambda *_a: _FailOpener())
    rc_err = iap_sa_auth.main(["mint", "--hub", SAMPLE_HUB, "--sa", SAMPLE_SA])
    err_out = capsys.readouterr().err
    assert rc_err == 1 and fake_tok not in err_out and "[REDACTED]" in err_out

    def _timeout_run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, SIGN_TIMEOUT_SECONDS)

    monkeypatch.setattr(iap_sa_auth.subprocess, "run", _timeout_run)
    rc_to = iap_sa_auth.main(["mint", "--hub", SAMPLE_HUB, "--sa", SAMPLE_SA])
    assert rc_to == 1 and "timed out" in capsys.readouterr().err.lower()

    # 4. proxy subcommand is retired.
    with pytest.raises(SystemExit):
        iap_sa_auth.main(["proxy", "--hub", SAMPLE_HUB, "--sa", SAMPLE_SA])


@pytest.mark.regression("WK-009")
def test_inherited_scion_auth_env_stripping_parity_and_doctor_subprocess_env() -> None:
    """Locks parity between iap_sa_auth.INHERITED_SCION_AUTH_ENV_VARS, hub_api.sh unset, and doctor.py subprocess env."""
    hub_api_text = (REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh").read_text(encoding="utf-8")
    unset_match = re.search(r"^\s*unset\s+(SCION_HUB_TOKEN[^\n]+)$", hub_api_text, re.MULTILINE)
    assert unset_match is not None
    assert set(unset_match.group(1).split()) == set(INHERITED_SCION_AUTH_ENV_VARS)
    assert "export IAP_JWT_TOKEN" not in hub_api_text
    assert "\nscion() {" not in hub_api_text

    dirty = {name: f"stale-{name}" for name in INHERITED_SCION_AUTH_ENV_VARS}
    dirty["PATH"] = "/usr/bin"
    dirty["CLOUDSDK_CONFIG"] = "/tmp/isolated-gcloud"
    clean_env = _build_iap_scion_env(SAMPLE_HUB, SAMPLE_SA, gcloud_config="corp-cfg", base_env=dirty)
    for name in INHERITED_SCION_AUTH_ENV_VARS:
        assert name not in clean_env
    assert clean_env["SCION_TRANSPORT_MODE"] == "iap"
    assert clean_env["CLOUDSDK_CONFIG"] == "/tmp/isolated-gcloud"
    parsed_cmd = shlex.split(clean_env["SCION_TRANSPORT_TOKEN_CMD"])
    assert parsed_cmd[2] == "mint" and "--gcloud-config" in parsed_cmd


@pytest.mark.regression("ISSUE-53")
@pytest.mark.regression("WK-009")
@pytest.mark.regression("ADV-M2")
@pytest.mark.regression("ADV-L7")
def test_stage03_iap_sa_bash_token_cmd_cache_refresh_3xx_and_day2_admin_emails(tmp_path: pathlib.Path) -> None:
    """Locks Stage 03 SCION_TRANSPORT_TOKEN_CMD, spaces in path, quote rejection, 1-mint/2-calls, pre-subshell refresh, and Day-2 admin_emails."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_exec(bin_dir / "python3", f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
    mint_count_file = tmp_path / "mint.count"
    mint_count_file.write_text("0", encoding="utf-8")

    # Stage a Release Kit copy inside a directory with spaces and verify no disk JWT files are created.
    kit_dir = tmp_path / "my release kit"
    (kit_dir / "scripts" / "lib").mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "deploy" / "03-hub-bootstrap" / "bootstrap-hub-project.sh", kit_dir / "bootstrap-hub-project.sh")
    fake_auth_py = kit_dir / "scripts" / "lib" / "iap_sa_auth.py"
    _write_exec(
        fake_auth_py,
        f"""#!/usr/bin/env python3
import pathlib, subprocess, sys
if len(sys.argv) > 1 and sys.argv[1] in ("promote-hint", "normalize-url"):
    raise SystemExit(subprocess.call([sys.executable, {str(REPO_ROOT / "scripts" / "lib" / "iap_sa_auth.py")!r}, *sys.argv[1:]]))
cfile = pathlib.Path({str(mint_count_file)!r})
n = int(cfile.read_text()) + 1
cfile.write_text(str(n))
sys.stdout.write({SYNTH_JWT_1!r} if n == 1 else {SYNTH_JWT_2!r})
""",
    )

    hub_api = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
    hub_reconcile = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh"
    boot = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "bootstrap-hub-project.sh"
    script_dir = REPO_ROOT / "deploy" / "03-hub-bootstrap"
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")

    # 1. Invalid --auth-mode, plaintext http://, uninitialized session, and single quote in path fail closed.
    r_bad_mode = subprocess.run(["bash", str(boot), "preflight", "--kit", str(kit_dir), "--hub", SAMPLE_HUB, "--auth-mode", "magic"], env=env, capture_output=True, text=True, timeout=15)
    assert r_bad_mode.returncode == 2 and "Invalid --auth-mode" in r_bad_mode.stderr

    r_http = subprocess.run(["bash", str(boot), "preflight", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080", "--auth-mode", "iap-sa", "--hub-admin-sa", SAMPLE_SA], env=env, capture_output=True, text=True, timeout=15)
    assert r_http.returncode != 0 and "requires an https:// Hub URL" in r_http.stderr

    r_uninit = subprocess.run(
        ["bash", "-c", f'set -euo pipefail; SCRIPT_DIR="{script_dir}"; AUTH_MODE="iap-sa"; CANONICAL_HUB_URL="{SAMPLE_HUB}"; TMP_CLEANUP_FILES=(); source "{hub_api}"; hub_api_request GET /api/v1/projects'],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert r_uninit.returncode != 0 and "not initialized" in r_uninit.stderr

    r_quote = subprocess.run(
        ["bash", "-c", f'set -euo pipefail; SCRIPT_DIR="/tmp/no-such"; KIT_DIR="{tmp_path}/bad\'kit"; mkdir -p "$KIT_DIR/scripts/lib"; touch "$KIT_DIR/scripts/lib/iap_sa_auth.py"; AUTH_MODE="iap-sa"; CANONICAL_HUB_URL="{SAMPLE_HUB}"; HUB_ADMIN_SA="{SAMPLE_SA}"; source "{hub_api}"; init_iap_sa_auth_session'],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert r_quote.returncode != 0 and "single quote" in r_quote.stderr

    # 2. init_iap_sa_auth_session clears inherited SCION_* vars, keeps IAP_JWT_TOKEN unexported, reuses 1 mint for 2 calls,
    #    refreshes before $() subshell, passes curl -q first and -K - via stdin, rejects 302, and runs Day-2 admin_emails.
    curl_argv_log = tmp_path / "curl.argv"
    curl_stdin_log = tmp_path / "curl.stdin"
    curl_mode_file = tmp_path / "curl.mode"
    curl_mode_file.write_text("ok", encoding="utf-8")
    _write_exec(
        bin_dir / "curl",
        f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{curl_argv_log}"
out="" method="GET" url=""
first="$1"
[[ "$first" == "-q" ]] || {{ echo "missing leading -q" >&2; exit 9; }}
while [[ $# -gt 0 ]]; do
  case "$1" in
    -K)
      [[ "$2" == "-" ]] && cat >> "{curl_stdin_log}" || cat "$2" >> "{curl_stdin_log}"
      shift 2 ;;
    -o) out="$2"; shift 2 ;;
    -X) method="$2"; shift 2 ;;
    -w|--max-time|--connect-timeout|--retry|--retry-delay|-H|--data-binary) shift 2 ;;
    -q|-sS) shift ;;
    -L) echo "forbidden -L" >&2; exit 8 ;;
    *) url="$1"; shift ;;
  esac
done
if [[ "$(cat "{curl_mode_file}")" == "302" ]]; then
  printf '302'
  exit 0
fi
if [[ "$url" == */api/v1/projects ]]; then
  if [[ "$method" == "POST" ]]; then
    printf '%s' '{{"id":"11111111-aaaa-4bbb-8ccc-555555555555","slug":"demo-iap"}}' > "$out"; printf '201'
  else
    printf '[]' > "$out"; printf '200'
  fi
elif [[ "$url" == */api/v1/runtime-brokers ]]; then
  printf '[{{"id":"brk-1","name":"colocated","colocated":true}}]' > "$out"; printf '200'
else
  printf '{{}}' > "$out"; printf '200'
fi
""",
    )
    scion_state = tmp_path / "admins.json"
    scion_state.write_text('["ops@example.com"]', encoding="utf-8")
    _write_exec(
        bin_dir / "scion",
        f"""#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == "hub" && "$2" == "settings" && "$3" == "get" && "$4" == "server.hub.admin_emails" ]]; then
  cat "{scion_state}"; exit 0
fi
if [[ "$1" == "hub" && "$2" == "settings" && "$3" == "set" && "$4" == "server.hub.admin_emails" ]]; then
  printf '%s' "$5" > "{scion_state}"; exit 0
fi
exit 0
""",
    )

    stage02_json = tmp_path / "stage02-outputs.json"
    stage02_json.write_text(json.dumps({"hub_admin_sa_email": {"value": SAMPLE_SA}, "iap_proxy_service_uri": {"value": SAMPLE_HUB}, "gcp_iam_deny_unknown_policy": {"value": "fail-open"}}), encoding="utf-8")
    lz_json = tmp_path / "lz-outputs.json"
    lz_json.write_text(json.dumps({"hub_admin_sa_email": {"value": SAMPLE_SA}, "hub_project_id": {"value": "ephem-hub-01"}}), encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()

    dirty_env = {**env, **{k: f"stale-{k}" for k in INHERITED_SCION_AUTH_ENV_VARS}, "CLOUDSDK_CONFIG": str(tmp_path / "gcloud-iso")}
    snippet = f"""
set -euo pipefail
SCRIPT_DIR="{script_dir}"
KIT_DIR="{kit_dir}"
AUTH_MODE="iap-sa"
CANONICAL_HUB_URL="{SAMPLE_HUB}"
HUB_URL="{SAMPLE_HUB}"
STAGE02_OUTPUTS_JSON="{stage02_json}"
LANDING_ZONE_JSON="{lz_json}"
HUB_ADMIN_SA=""
GCLOUD_CONFIG="corp-cfg"
PROJECT_SLUG=""
TARGET_REPO="{repo}"
BROKER_ID_OVERRIDE=""
TMP_CLEANUP_DIRS=()
TMP_CLEANUP_FILES=()
source "{hub_api}"
resolve_iap_sa_auth_py() {{ printf '%s\\n' "{fake_auth_py}"; }}
source "{hub_reconcile}"
init_iap_sa_auth_session
for v in {' '.join(INHERITED_SCION_AUTH_ENV_VARS)}; do
  [[ -z "${{!v:-}}" ]] || {{ echo "LEAKED_ENV=$v" >&2; exit 7; }}
done
if printenv IAP_JWT_TOKEN >/dev/null 2>&1; then
  echo "EXPORTED_IAP_JWT_TOKEN" >&2; exit 6
fi
[[ "$HUB_URL" == "$CANONICAL_HUB_URL" ]]
[[ "$SCION_TRANSPORT_MODE" == "iap" ]]
echo "TOKEN_CMD=$SCION_TRANSPORT_TOKEN_CMD"
# Two REST calls within TTL reuse the single minted JWT.
hub_api_request GET /api/v1/projects
hub_api_request GET /api/v1/runtime-brokers
echo "MINTS_AFTER_TWO=$(cat "{mint_count_file}")"
# Force expiry within refresh margin and verify ensure_fresh_iap_jwt refreshes before $() in resolve_project_id.
IAP_JWT_EXP=$(( $(date +%s) + 60 ))
ensure_remote_hub_project '{{"slug":"demo-iap","monorepo":{{"enabled":false}}}}'
echo "MINTS_AFTER_REFRESH=$(cat "{mint_count_file}")"
echo "PARENT_TOKEN_EQ_2=$( [[ "$IAP_JWT_TOKEN" == "{SYNTH_JWT_2}" ]] && echo yes || echo no )"
print_canonical_scion_cmd start sw-coordinator --hub "$HUB_URL"
apply_hub_global_governance "2h" "60" "150" "true"
echo "302" > "{curl_mode_file}"
if hub_api_request GET /api/v1/projects 2>"{tmp_path}/b2_302_err"; then
  echo "302_NOT_REJECTED" >&2; exit 5
fi
cat "{tmp_path}/b2_302_err" >&2
rm -f "{tmp_path}/b2_302_err"
"""
    r_ok = subprocess.run(["bash", "-c", snippet], env=dirty_env, capture_output=True, text=True, timeout=20)
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert "MINTS_AFTER_TWO=1" in r_ok.stdout
    assert "MINTS_AFTER_REFRESH=2" in r_ok.stdout
    assert "PARENT_TOKEN_EQ_2=yes" in r_ok.stdout
    assert f"'{fake_auth_py}'" in r_ok.stdout
    assert SYNTH_JWT_1 not in curl_argv_log.read_text(encoding="utf-8")
    assert SYNTH_JWT_2 not in curl_argv_log.read_text(encoding="utf-8")
    stdin_text = curl_stdin_log.read_text(encoding="utf-8")
    assert f'header = "Proxy-Authorization: Bearer {SYNTH_JWT_1}"' in stdin_text
    assert f'header = "Proxy-Authorization: Bearer {SYNTH_JWT_2}"' in stdin_text
    assert "HTTP 302 redirect" in r_ok.stderr
    assert yaml.safe_load((repo / ".scion" / "settings.yaml").read_text(encoding="utf-8"))["hub"]["endpoint"] == SAMPLE_HUB
    assert json.loads(scion_state.read_text(encoding="utf-8")) == ["ops@example.com", SAMPLE_SA]
    assert f'scion admin promote --email "{SAMPLE_SA}"' in r_ok.stdout

    # 3. Day-2 true -> false downgrade removes SA and warns about manual admin-api revocation.
    stage02_json.write_text(json.dumps({"hub_admin_sa_email": {"value": ""}, "gcp_iam_deny_unknown_policy": {"value": "fail-open"}}), encoding="utf-8")
    snippet_down = f'set -euo pipefail; SCRIPT_DIR="{script_dir}"; HUB_URL="{SAMPLE_HUB}"; CANONICAL_HUB_URL="{SAMPLE_HUB}"; STAGE02_OUTPUTS_JSON="{stage02_json}"; LANDING_ZONE_JSON="{lz_json}"; source "{hub_api}"; source "{hub_reconcile}"; apply_hub_global_governance "2h" "60" "150" "true"'
    r_down = subprocess.run(["bash", "-c", snippet_down], env=env, capture_output=True, text=True, timeout=20)
    assert r_down.returncode == 0, r_down.stderr
    assert json.loads(scion_state.read_text(encoding="utf-8")) == ["ops@example.com"]
    assert "PATCH /api/v1/users/{id}" in r_down.stderr
    assert "interactive session" in r_down.stderr

    # PR-B1B G2: Opt-out reminder still prints when admin_emails is already clean or empty (no SET executed).
    for fixture_admins in (["ops@example.com"], []):
        scion_state.write_text(json.dumps(fixture_admins), encoding="utf-8")
        r_repeat = subprocess.run(["bash", "-c", snippet_down], env=env, capture_output=True, text=True, timeout=20)
        assert r_repeat.returncode == 0, r_repeat.stderr
        assert "PATCH /api/v1/users/{id}" in r_repeat.stderr
        assert SAMPLE_SA in r_repeat.stderr

    # 4. Token mode must remain untouched (SCION_HUB_TOKEN preserved).
    curl_mode_file.write_text("ok", encoding="utf-8")
    r_tok = subprocess.run(
        ["bash", "-c", f'set -euo pipefail; SCRIPT_DIR="{script_dir}"; AUTH_MODE="token"; HUB_URL="{SAMPLE_HUB}"; CANONICAL_HUB_URL="{SAMPLE_HUB}"; SCION_HUB_TOKEN="tok-keep"; TMP_CLEANUP_FILES=(); source "{hub_api}"; hub_api_request GET /api/v1/projects; echo "TOK=$SCION_HUB_TOKEN"'],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert r_tok.returncode == 0 and "TOK=tok-keep" in r_tok.stdout


@pytest.mark.regression("WK-009")
def test_hub_api_request_real_curl_over_local_https_with_stdin_config_and_302(tmp_path: pathlib.Path) -> None:
    """Exercises real `curl -q -K -` piping against a local TLS server (including 302 rejection and POST body file)."""
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    gen = subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", str(key), "-out", str(cert), "-days", "1", "-nodes", "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
        capture_output=True, text=True, check=False,
    )
    if gen.returncode != 0 or shutil.which("curl") is None:
        pytest.skip("openssl or curl unavailable")

    seen: list[tuple[str, str, str | None, str]] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a: Any) -> None:
            return

        def _handle(self) -> None:
            n = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(n).decode("utf-8") if n else ""
            seen.append((self.command, self.path, self.headers.get("Proxy-Authorization"), body))
            if self.path == "/api/v1/redir":
                self.send_response(302)
                self.send_header("Location", "https://127.0.0.1:1/steal")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            out = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = _handle
        do_POST = _handle

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    hub_api = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
    try:
        env = {**os.environ, "CURL_CA_BUNDLE": str(cert)}
        url = f"https://127.0.0.1:{port}"
        res = subprocess.run(
            [
                "bash", "-c",
                f'set -euo pipefail; AUTH_MODE="iap-sa"; CANONICAL_HUB_URL="{url}"; HUB_URL="{url}"; '
                f'IAP_AUTH_SA="{SAMPLE_SA}"; IAP_AUTH_PY="/dev/null"; IAP_JWT_TOKEN="{SYNTH_JWT_1}"; '
                f'IAP_JWT_EXP={int(time.time()) + 500}; TMP_CLEANUP_FILES=(); source "{hub_api}"; '
                f'hub_api_request POST /api/v1/echo \'{{"k":"v"}}\'; echo "POST=$HUB_HTTP_STATUS:$HUB_HTTP_BODY"; '
                f'if hub_api_request GET /api/v1/redir 2>/dev/null; then exit 9; fi; echo "REDIR_BLOCKED=yes"',
            ],
            env=env, capture_output=True, text=True, timeout=20,
        )
        assert res.returncode == 0, res.stdout + res.stderr
        assert 'POST=200:{"ok":true}' in res.stdout and "REDIR_BLOCKED=yes" in res.stdout
        assert seen[0] == ("POST", "/api/v1/echo", f"Bearer {SYNTH_JWT_1}", '{"k":"v"}')
        assert seen[1][0:2] == ("GET", "/api/v1/redir")
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.regression("ISSUE-53")
@pytest.mark.regression("ADV-L5")
@pytest.mark.regression("ADV-L6")
@pytest.mark.regression("B-11")
@pytest.mark.regression("Q09-F1")
@pytest.mark.regression("WK-009")
def test_doctor_iap_sa_checks_redirects_s02_autodetect_and_terraform_invariants(tmp_path: pathlib.Path) -> None:
    """Locks doctor --auth-mode iap-sa 1-mint/2-calls, promote/hubPublicUrl checks, 302 fail, redaction, and Terraform invariants."""
    fake_scion = create_fake_scion(tmp_path / "bin")

    def _run_ok(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[1:4] == ["hub", "experiments", "list"]:
            return 0, json.dumps({"items": [{"key": "tokenomics.usage_ledger", "enabled": True}, {"key": "tokenomics.token_budgets", "enabled": True}]}), ""
        if cmd[1:2] == ["version"]:
            return 0, "scion v0.5.0", ""
        if cmd[1:2] == ["doctor"]:
            return 0, json.dumps({"status": "pass"}), ""
        return 0, "{}", ""

    mint_calls = 0

    def _sign_once(*_a: object) -> str:
        nonlocal mint_calls
        mint_calls += 1
        return SYNTH_JWT_1

    seen_urls: list[str] = []

    def _http_get_admin(url: str, hdrs: dict[str, str]) -> tuple[int, dict[str, Any]]:
        seen_urls.append(url)
        assert hdrs.get("Proxy-Authorization") == f"Bearer {SYNTH_JWT_1}"
        if url.endswith("/api/v1/auth/me"):
            return 200, {"role": "admin", "hubPublicUrl": f"{SAMPLE_HUB.replace('https://', 'HTTPS://')}:443/"}
        return 200, {"items": [{"name": "llm_tokens_per_project_day"}, {"name": "llm_tokens_per_project_month"}]}

    checks = check_hub_token_budgets_readiness(
        str(fake_scion), f"{SAMPLE_HUB}/",
        profile={"limits": {"token_budgets": {"project_daily_tokens": 25_000_000}}},
        run_fn=_run_ok, http_get_fn=_http_get_admin, auth_mode="iap-sa", hub_admin_sa=SAMPLE_SA, sign_fn=_sign_once,
    )
    by_name = {c["name"]: c for c in checks}
    assert mint_calls == 1
    assert by_name["post_hub_iap_sa_auth"]["status"] == "pass"
    assert by_name["post_hub_iap_admin_role"]["status"] == "pass"
    assert by_name["post_hub_public_url"]["status"] == "pass"
    assert by_name["post_hub_token_budget_limits"]["status"] == "pass"
    assert seen_urls == [f"{SAMPLE_HUB}/api/v1/auth/me", f"{SAMPLE_HUB}/api/v1/admin/limits"]

    # Non-admin role prints scion admin promote. Mismatched hubPublicUrl fails with remediation. HTTP 302 on limits fails.
    checks_non_admin = check_hub_token_budgets_readiness(
        str(fake_scion), SAMPLE_HUB, run_fn=_run_ok,
        http_get_fn=lambda u, _h: (200, {"role": "viewer", "hubPublicUrl": "https://other-hub.run.app"}) if u.endswith("/auth/me") else (302, {}),
        auth_mode="iap-sa", hub_admin_sa=SAMPLE_SA, sign_fn=lambda *_a: SYNTH_JWT_1,
    )
    na = {c["name"]: c for c in checks_non_admin}
    assert na["post_hub_iap_admin_role"]["status"] == "fail"
    assert "admin_emails" in na["post_hub_iap_admin_role"]["detail"]
    assert f'scion admin promote --email "{SAMPLE_SA}"' in na["post_hub_iap_admin_role"]["detail"]
    assert na["post_hub_public_url"]["status"] == "fail"
    assert "SCION_SERVER_BASE_URL" in na["post_hub_public_url"]["detail"]
    assert na["post_hub_token_budget_limits"]["status"] == "fail"

    for probe_status, probe_body in ((404, {}), (500, {}), (0, {"error": "down"}), (200, {})):
        cw = check_hub_token_budgets_readiness(
            str(fake_scion), SAMPLE_HUB, run_fn=_run_ok,
            http_get_fn=lambda u, _h, st=probe_status, bd=probe_body: (st, bd) if u.endswith("/auth/me") else (200, {"items": []}),
            auth_mode="iap-sa", hub_admin_sa=SAMPLE_SA, sign_fn=lambda *_a: SYNTH_JWT_1,
        )
        assert {c["name"]: c for c in cw}["post_hub_iap_admin_role"]["status"] == "warn"

    # ADV-L5: _default_hub_get refuses 302 redirects without forwarding headers.
    stolen: list[str] = []

    class _Target(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a: Any) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            stolen.append(self.headers.get("Proxy-Authorization") or "")
            self.send_response(200)
            self.end_headers()

    class _Redir(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a: Any) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{t_srv.server_address[1]}/steal")
            self.end_headers()

    t_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Target)
    r_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Redir)
    threading.Thread(target=t_srv.serve_forever, daemon=True).start()
    threading.Thread(target=r_srv.serve_forever, daemon=True).start()
    try:
        code, _ = _default_hub_get(f"http://127.0.0.1:{r_srv.server_address[1]}/api/v1/admin/limits", {"Proxy-Authorization": f"Bearer {SYNTH_JWT_1}"})
        assert code == 302 and stolen == []
    finally:
        r_srv.shutdown()
        r_srv.server_close()
        t_srv.shutdown()
        t_srv.server_close()

    # ADV-L6 & H3/M-04: invalid URL skip reason + Stage 02 auto-detect + Q09-F1 redaction.
    rep_bad = run_doctor(REPO_ROOT, mode="auto", hub_url="http://127.0.0.1:8080", auth_mode="iap-sa", hub_admin_sa=SAMPLE_SA, scion_bin=str(fake_scion), run_fn=_run_ok, sign_fn=lambda *_a: SYNTH_JWT_1)
    assert rep_bad["ok"] is False
    bad_by = {c["name"]: c for c in rep_bad["checks"]}
    assert bad_by["post_hub_iap_sa_auth"]["status"] == "fail"
    assert "--auth-mode iap-sa preflight failed" in bad_by["scion_native_doctor"]["detail"]

    s02_file = tmp_path / "s02.json"
    s02_file.write_text(json.dumps({"iap_proxy_service_uri": {"value": SAMPLE_HUB}, "hub_admin_sa_email": {"value": SAMPLE_SA}}), encoding="utf-8")
    lz_file = tmp_path / "lz.json"
    lz_file.write_text(json.dumps({"hub_project_id": {"value": "ephem-hub-01"}, "inference_project_id": {"value": "ephem-hub-01"}, "sandbox_project_id": {"value": "ephem-hub-01"}, "name_prefix": {"value": "fac-01"}, "iap_proxy_sa_email": {"value": "fac-01-iap@ephem-hub-01.iam.gserviceaccount.com"}, "hub_admin_sa_email": {"value": SAMPLE_SA}}), encoding="utf-8")
    prof_file = tmp_path / "factory.yaml"
    prof_file.write_text("schema_version: '2'\nslug: demo-s02\npack: generic\nmode: ci-only\ndeploy_target: none\n", encoding="utf-8")
    rep_s02 = run_doctor(REPO_ROOT, mode="post-hub", landing_zone_path=lz_file, stage02_outputs_path=s02_file, profile_path=prof_file, auth_mode="iap-sa", scion_bin=str(fake_scion), run_fn=_run_ok, http_get_fn=_http_get_admin, sign_fn=lambda *_a: SYNTH_JWT_1)
    s02_by = {c["name"]: c for c in rep_s02["checks"]}
    assert s02_by["post_hub_iap_proxy_sa"]["status"] == "pass" and s02_by["post_hub_iap_admin_role"]["status"] == "pass"

    secret_prefix = "a6e7d19338109dfaa2adf8bac1d15147"
    redacted = _redact_nested_secrets({"hub": {"endpoint": f"http://127.0.0.1:39633/{secret_prefix}", "jwt": SYNTH_JWT_1}})
    assert secret_prefix not in json.dumps(redacted) and SYNTH_JWT_1 not in json.dumps(redacted)

    # Stage 01 & Stage 02 Terraform structural invariants (B-11, Q07-F7, ADV-L8).
    lz_tf = strip_hcl_comments(load_tf_tree(REPO_ROOT / "deploy" / "01-landing-zone", "*.tf"))
    assert 'resource "google_service_account" "hub_admin"' in lz_tf
    assert 'resource "google_project_iam_custom_role" "hub_admin_jwt_signer"' in lz_tf
    assert "hub_admin_self_sign_jwt" not in lz_tf
    for _, res_name, body in iter_blocks(lz_tf, "resource", "google_project_iam_member"):
        assert "google_service_account.hub_admin" not in body, f"hub_admin must hold zero project roles ({res_name})"
    s02_tf = strip_hcl_comments(load_tf_tree(REPO_ROOT / "deploy" / "02-factory-runtime" / "lite-vm", "*.tf"))
    for res_type in ("google_cloud_run_v2_service_iam_member", "google_iap_web_cloud_run_service_iam_member"):
        for _, res_name, body in iter_blocks(s02_tf, "resource", res_type):
            assert "allUsers" not in body, f"allUsers forbidden in {res_type}.{res_name}"
    assert "replace_triggered_by = [terraform_data.iap_mode]" in s02_tf


@pytest.mark.regression("PR-B1B-C01")
@pytest.mark.regression("PR-B1B-C02")
@pytest.mark.regression("Q07-F5")
def test_pr_b1b_ensure_iap_sa_admin_role_hosted_broker_and_empty_post_length(tmp_path: pathlib.Path) -> None:
    """Locks Stage 03 pre-dispatch /auth/me promote hint, hostedByThisServer selection, and Content-Length: 0."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    py_wrap = bin_dir / "python3"
    py_wrap.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    py_wrap.chmod(0o755)
    resp_file = tmp_path / "mock_resp.json"
    code_file = tmp_path / "mock_code.txt"
    post_log = tmp_path / "post.log"
    hdr_log = tmp_path / "hdr.log"
    fake_curl = bin_dir / "curl"
    fake_curl.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
out="" method="GET" data_file="" cfg="" headers=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -X) method="$2"; shift 2 ;;
    -H) headers+="$2"$'\\n'; shift 2 ;;
    --data-binary) data_file="${{2#@}}"; shift 2 ;;
    -K) cfg="$2"; shift 2 ;;
    *) shift ;;
  esac
done
if [[ "$cfg" == "-" ]]; then
  cat >/dev/null
fi
printf '%s' "$headers" > "{hdr_log}"
if [[ "$method" == "POST" ]]; then
  if [[ -n "$data_file" ]]; then
    cat "$data_file" >> "{post_log}"
  fi
  printf '{{}}' > "$out"
  printf '200'
  exit 0
fi
cat "{resp_file}" > "$out"
cat "{code_file}"
""",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    hub_api = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
    script_dir = REPO_ROOT / "deploy" / "03-hub-bootstrap"
    auth_py = REPO_ROOT / "scripts" / "lib" / "iap_sa_auth.py"
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}", FDE_PYTHON=str(py_wrap))
    expected_viewer = format_hub_admin_promote_hint(SAMPLE_SA, role="viewer")
    init_vars = (
        f'set -euo pipefail; SCRIPT_DIR="{script_dir}"; AUTH_MODE="iap-sa"; '
        f'CANONICAL_HUB_URL="{SAMPLE_HUB}"; HUB_URL="{SAMPLE_HUB}"; '
        f'HUB_ADMIN_SA="{SAMPLE_SA}"; IAP_AUTH_SA="{SAMPLE_SA}"; IAP_AUTH_PY="{auth_py}"; '
        f'IAP_JWT_TOKEN="{SYNTH_JWT_1}"; IAP_JWT_EXP="$(( $(date +%s) + 600 ))"; '
        f'TMP_CLEANUP_FILES=(); source "{hub_api}"; '
    )

    for status_code, payload, want_rc, want_err in (
        ("200", json.dumps({"role": "admin"}), 0, ""),
        ("200", json.dumps({"role": "viewer"}), 1, expected_viewer),
        ("200", json.dumps({"user": {"role": "member"}}), 1, 'scion admin promote --email "' + SAMPLE_SA + '"'),
        ("403", "{}", 1, "HTTP 403"),
        ("302", "", 1, "Refused HTTP 302 redirect"),
        ("500", "{}", 0, "WARNING: Could not confirm"),
    ):
        resp_file.write_text(payload, encoding="utf-8")
        code_file.write_text(status_code, encoding="utf-8")
        res = subprocess.run(["bash", "-c", init_vars + "ensure_iap_sa_admin_role"], env=env, capture_output=True, text=True, timeout=15)
        assert res.returncode == want_rc, f"code={status_code} payload={payload} stderr={res.stderr}"
        if want_err:
            assert want_err in res.stderr, f"missing {want_err!r} in {res.stderr!r}"

    # Q07-F5: empty mutating requests send Content-Length: 0 for Cloud Run GFE without a loopback proxy.
    res_empty = subprocess.run(["bash", "-c", init_vars + 'hub_api_request POST /api/v1/noop ""'], env=env, capture_output=True, text=True, timeout=15)
    assert res_empty.returncode == 0, res_empty.stderr
    assert "Content-Length: 0" in hdr_log.read_text(encoding="utf-8")

    # C01: 2-broker fixture (flat hostedByThisServer=true + legacy Hosted Broker null) picks the flat instance.
    proj_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    for brokers, expected_broker in (
        (
            [
                {"id": "broker-flat-01", "name": "Local Docker", "hostedByThisServer": True, "status": "online"},
                {"id": "broker-legacy-01", "name": "Hosted Broker", "hostedByThisServer": None, "status": "online"},
            ],
            "broker-flat-01",
        ),
        (
            [
                {"id": "broker-off-01", "name": "Old Local", "hostedByThisServer": True, "status": "offline"},
                {"id": "broker-on-02", "name": "New Local", "hostedByThisServer": True, "status": "online"},
            ],
            "broker-on-02",
        ),
    ):
        repo = tmp_path / f"repo_{expected_broker}"
        repo.mkdir()
        post_log.unlink(missing_ok=True)
        resp_file.write_text(json.dumps({"brokers": brokers}), encoding="utf-8")
        code_file.write_text("200", encoding="utf-8")
        res_b = subprocess.run(
            [
                "bash", "-c",
                init_vars
                + f'PROJECT_SLUG="{proj_uuid}"; TARGET_REPO="{repo}"; BROKER_ID_OVERRIDE=""; '
                + f'fetch_all_hub_projects() {{ printf \'[{{"id":"{proj_uuid}","slug":"demo-b1b"}}]\'; }}; '
                + 'ensure_remote_hub_project \'{"slug":"demo-b1b","monorepo":{"enabled":false}}\'',
            ],
            env=env, capture_output=True, text=True, timeout=15,
        )
        assert res_b.returncode == 0, res_b.stderr
        assert expected_broker in post_log.read_text(encoding="utf-8")


@pytest.mark.regression("PR-B1B-G4")
def test_pr_b1b_doctor_post_hub_public_url_edge_cases() -> None:
    """Locks strict origin-only post_hub_public_url validation, missing warning, and zero raw remote echo."""
    from unittest.mock import patch

    with patch("scripts.lib.doctor._default_hub_get") as mock_get:
        for body, want_status, forbidden in (
            ({"role": "admin", "hubPublicUrl": f"{SAMPLE_HUB.replace('https://', 'HTTPS://')}:443///"}, "pass", ""),
            ({"role": "admin"}, "warn", ""),
            ({"role": "admin", "hubPublicUrl": None}, "warn", ""),
            ({"role": "admin", "hubPublicUrl": ""}, "warn", ""),
            ({"role": "admin", "hubPublicUrl": 42}, "fail", "42"),
            ({"role": "admin", "hubPublicUrl": ["https://x"]}, "fail", "https://x"),
            ({"role": "admin", "hubPublicUrl": f"{SAMPLE_HUB}?test=EXAMPLE"}, "fail", "EXAMPLE"),
            ({"role": "admin", "hubPublicUrl": "https://[malformed"}, "fail", "malformed"),
            ({"role": "admin", "hubPublicUrl": "https://admin:secret-val-99@evil.example/\x1b[2K\rFAKE"}, "fail", "secret-val-99"),
            ({"user": {"role": "admin", "hubPublicUrl": "https://other.run.app"}}, "fail", "--hub https://other.run.app"),
        ):
            mock_get.return_value = (200, body)
            checks = {
                c["name"]: c
                for c in check_hub_token_budgets_readiness(
                    "", f"{SAMPLE_HUB}:443/", run_fn=lambda _c: (0, "", ""),
                    auth_mode="iap-sa", hub_admin_sa=SAMPLE_SA, sign_fn=lambda *_a: SYNTH_JWT_1,
                )
            }
            chk = checks["post_hub_public_url"]
            assert chk["status"] == want_status, f"body={body} got={chk}"
            assert "\x1b" not in chk["detail"]
            if forbidden:
                assert forbidden not in chk["detail"]


@pytest.mark.regression("PR-B2-F1")
@pytest.mark.regression("PR-B2-F2")
@pytest.mark.regression("PR-B2-G1")
@pytest.mark.regression("PR-B2-G2")
def test_pr_b2_r1_url_norm_stored_login_export_newline_xtrace_and_deadline(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Locks PR B2 R1 fixes: URL normalization, stored_login fail-closed, export/xtrace hygiene, LF rejection, and total deadline."""
    from unittest.mock import patch
    from scripts.lib import iap_sa_auth

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    py_wrap = bin_dir / "python3"
    _write_exec(py_wrap, f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
    fake_auth = tmp_path / "fake_auth.py"
    real_auth = REPO_ROOT / "scripts" / "lib" / "iap_sa_auth.py"
    _write_exec(
        fake_auth,
        f"""#!/usr/bin/env python3
import subprocess, sys
if len(sys.argv) > 1 and sys.argv[1] in ("promote-hint", "normalize-url"):
    raise SystemExit(subprocess.call([sys.executable, {str(real_auth)!r}, *sys.argv[1:]]))
sys.stdout.write({SYNTH_JWT_1!r})
""",
    )
    scion_mode = tmp_path / "scion.mode"
    scion_mode.write_text("transport", encoding="utf-8")
    fake_scion = bin_dir / "scion"
    _write_exec(
        fake_scion,
        f"""#!/usr/bin/env bash
if [[ "${{1:-}}" == "doctor" ]]; then
  printf '{{"hub":{{"auth":{{"source":"%s"}}}}}}\\n' "$(cat "{scion_mode}")"
  exit 0
fi
printf '{{"experiments":[]}}\\n'
""",
    )
    hub_api = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
    script_dir = REPO_ROOT / "deploy" / "03-hub-bootstrap"
    base_env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "FDE_PYTHON": str(py_wrap)}

    # G-F1 + C-F3 + C-F4 + C-F5: normalize URL, block LF, clear inherited export + allexport, and hide JWT from bash -x.
    env_dirty = {**base_env, "IAP_JWT_TOKEN": "stale-exported", "SHELLOPTS": "allexport"}
    r_ok = subprocess.run(
        [
            "bash", "-xc",
            f'set -euo pipefail; SCRIPT_DIR="{script_dir}"; AUTH_MODE="iap-sa"; '
            f'CANONICAL_HUB_URL="HTTPS://Example.INVALID:443///"; HUB_ADMIN_SA="{SAMPLE_SA}"; '
            f'source "{hub_api}"; resolve_iap_sa_auth_py() {{ printf "%s\\n" "{fake_auth}"; }}; '
            f'if _validate_token_cmd_part $\'/tmp/a\\nb/x\' path 2>/dev/null; then echo LF_ACCEPTED; exit 9; fi; '
            f'init_iap_sa_auth_session; '
            f'ensure_fresh_iap_jwt; '
            f'if [[ $- != *x* ]]; then echo XTRACE_LOST; exit 7; fi; '
            f'echo "NORM=$CANONICAL_HUB_URL"; echo "CMD=$SCION_TRANSPORT_TOKEN_CMD"; '
            f'if printenv IAP_JWT_TOKEN >/dev/null 2>&1; then echo LEAKED_EXPORT; exit 8; fi',
        ],
        env=env_dirty, capture_output=True, text=True, timeout=15,
    )
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr
    assert "NORM=https://example.invalid" in r_ok.stdout
    assert "'https://example.invalid'" in r_ok.stdout
    assert SYNTH_JWT_1 not in r_ok.stdout and SYNTH_JWT_1 not in r_ok.stderr

    # C-F1 (Bash): stored_login overrides transport auth and must fail closed with logout hint.
    scion_mode.write_text("stored_login", encoding="utf-8")
    r_stored = subprocess.run(
        [
            "bash", "-c",
            f'set -euo pipefail; SCRIPT_DIR="{script_dir}"; AUTH_MODE="iap-sa"; '
            f'CANONICAL_HUB_URL="{SAMPLE_HUB}"; HUB_ADMIN_SA="{SAMPLE_SA}"; '
            f'source "{hub_api}"; resolve_iap_sa_auth_py() {{ printf "%s\\n" "{fake_auth}"; }}; '
            f'init_iap_sa_auth_session',
        ],
        env=base_env, capture_output=True, text=True, timeout=15,
    )
    assert r_stored.returncode == 1
    assert "stored_login" in r_stored.stderr and "scion hub auth logout" in r_stored.stderr

    # C-F1 (doctor): fails closed on stored_login and agent_token_file, passes on transport.
    for src, want in (("stored_login", "fail"), ("agent_token_file", "fail"), ("transport", "pass")):
        doc_res = {
            c["name"]: c
            for c in check_hub_token_budgets_readiness(
                str(fake_scion), SAMPLE_HUB,
                run_fn=lambda cmd, s=src: (0, json.dumps({"hub": {"auth": {"source": s}}}), "") if "doctor" in cmd else (0, '{"experiments":[]}', ""),
                http_get_fn=lambda u, _h: (200, {"role": "admin", "hubPublicUrl": SAMPLE_HUB}) if u.endswith("/auth/me") else (200, {"items": []}),
                auth_mode="iap-sa", hub_admin_sa=SAMPLE_SA, sign_fn=lambda *_a: SYNTH_JWT_1,
            )
        }
        assert doc_res["post_hub_iap_cli_auth_source"]["status"] == want

    # G-F2: cumulative wall-clock deadline rejects slow headers + slow body across subprocesses and HTTP read.
    monkeypatch.setattr(iap_sa_auth, "SIGN_TIMEOUT_SECONDS", 0.35)

    class _SlowResp:
        status = 200
        def __enter__(self) -> "_SlowResp": return self
        def __exit__(self, *_a: object) -> None: pass
        def close(self) -> None: pass
        def read(self, _n: int = -1) -> bytes:
            time.sleep(0.25)
            return b'{"signedJwt":"' + SYNTH_JWT_1.encode() + b'"}'

    class _SlowOpener:
        def open(self, _req: object, timeout: float = 0) -> _SlowResp:
            time.sleep(0.2)
            return _SlowResp()

    class _Proc:
        returncode = 0
        def __init__(self, out: str) -> None:
            self.stdout = out
            self.stderr = ""

    def _fake_sub(cmd: list[str], **_kw: object) -> _Proc:
        time.sleep(0.05)
        return _Proc("access-tok-123" if "print-access-token" in cmd else "(unset)")

    t0 = time.monotonic()
    with patch.object(iap_sa_auth.subprocess, "run", side_effect=_fake_sub), patch.object(
        iap_sa_auth.urllib.request, "build_opener", return_value=_SlowOpener()
    ):
        with pytest.raises(RuntimeError, match="Timed out"):
            iap_sa_auth._gcloud_sign_jwt(SAMPLE_SA, {"sub": SAMPLE_SA}, "")
    assert time.monotonic() - t0 < 0.65

    # G-F2 R2 / C-R2-2: real socketpair HTTPResponse with trickling Content-Length body returns before the last byte arrives.
    import socket

    for status_line in (b"200 OK", b"503 Service Unavailable"):
        s_cli, s_srv = socket.socketpair()
        def _trickle(sock: socket.socket, line: bytes = status_line) -> None:
            try:
                sock.sendall(b"HTTP/1.1 " + line + b"\r\nContent-Length: 10\r\n\r\n")
                for _ in range(10):
                    time.sleep(0.09)
                    try:
                        sock.sendall(b"x")
                    except OSError:
                        break
            finally:
                sock.close()
        threading.Thread(target=_trickle, args=(s_srv,), daemon=True).start()
        resp = http.client.HTTPResponse(s_cli)
        resp.begin()
        class _BoundOpener:
            def __init__(self, r: http.client.HTTPResponse, is_err: bool) -> None:
                self._r = r
                self._is_err = is_err

            def open(self, _req: object, timeout: float = 0) -> object:
                if self._is_err:
                    raise urllib.error.HTTPError("https://example.invalid", 503, "err", self._r.headers, self._r)
                return self._r

        opener = _BoundOpener(resp, status_line.startswith(b"503"))
        req = urllib.request.Request("https://example.invalid")
        t_start = time.monotonic()
        with pytest.raises(TimeoutError):
            iap_sa_auth._open_and_read_with_deadline(opener, req, t_start + 0.25)  # type: ignore[arg-type]
        elapsed = time.monotonic() - t_start
        assert elapsed < 0.55, f"status={status_line!r} elapsed={elapsed:.3f}s waited for trickle"
