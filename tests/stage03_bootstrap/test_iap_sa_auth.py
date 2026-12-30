"""Regression tests for headless Stage 03 and doctor Cloud Run IAP SA auth (Issue #53, ADV-H1..L11).

Verifies strict HTTPS/port/query validation, CR/LF rejection, secret redaction (Q05-F2),
deterministic `signJwt` claims (`aud: https://<host>/*`), hardened ephemeral loopback forwarder
(session path secret, Host/Origin/Sec-Fetch CSRF/DNS-rebinding guards, header stripping,
repeated headers, strict Content-Length/body-cap, 204/HEAD framing, max lifetime, parent-PID
exit), no-redirect credential safety (ADV-L5), Day-2 `admin_emails` reconciliation and role
verification (ADV-M2), Stage 03 bash hygiene (ADV-L7/L10), and Stage 01/02 Terraform invariants.
"""
from __future__ import annotations

import http.client
import http.server
import json
import os
import pathlib
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import pytest
import yaml

from scripts.lib.doctor import run_doctor
from scripts.lib.doctor import _default_hub_get, check_hub_token_budgets_readiness
from scripts.lib.iap_sa_auth import (
    IAPLoopbackProxy,
    format_hub_admin_promote_hint,
    iap_jwt_audience,
    mint_iap_sa_jwt,
    redact_auth_secrets,
    validate_https_hub_url,
    validate_service_account_email,
)
from tests.helpers.fake_cli import create_fake_scion
from tests.helpers.hcl import iter_blocks, load_tf_tree, strip_hcl_comments
from tests.helpers.paths import REPO_ROOT

SYNTH_JWT_1 = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0ZXN0LTEifQ.c2lnbmF0dXJlLW9uZQ"
SYNTH_JWT_2 = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ0ZXN0LTIifQ.c2lnbmF0dXJlLXR3bw"
SAMPLE_SA = "fac-01-hub-admin@ephem-hub-01.iam.gserviceaccount.com"
SAMPLE_HUB = "https://fac-01-iap-proxy-abc-uc.a.run.app"


def _raw_http_exchange(host: str, port: int, raw_request: bytes) -> tuple[int, str, list[tuple[str, str]], bytes]:
    """Sends raw HTTP/1.1 bytes over TCP to test exact framing, duplicate headers, and CSRF probes."""
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(raw_request)
        chunks: list[bytes] = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
    raw = b"".join(chunks)
    head_bytes, _, body = raw.partition(b"\r\n\r\n")
    lines = head_bytes.decode("iso-8859-1").split("\r\n")
    status_line = lines[0]
    status_code = int(status_line.split(" ", 2)[1])
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers.append((k.strip(), v.strip()))
    return status_code, status_line, headers, body


@pytest.mark.regression("ISSUE-53")
@pytest.mark.regression("ADV-L11")
def test_iap_sa_validators_claims_and_secret_redaction() -> None:
    """Locks strict HTTPS/port/query/SA validation, CR/LF rejection, `https://<host>/*` aud, and Q05-F2 redaction."""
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
    ):
        with pytest.raises(ValueError):
            validate_https_hub_url(bad_url)

    for bad_sa in (
        "admin@example.com",
        f"{SAMPLE_SA}\r\n",
        "bad sa@proj.iam.gserviceaccount.com",
        "",
    ):
        with pytest.raises(ValueError):
            validate_service_account_email(bad_sa)

    captured_claims: list[dict[str, object]] = []

    def _fake_sign(sa: str, claims: dict[str, object], cfg: str) -> str:
        assert sa == SAMPLE_SA
        assert cfg == "corp-cfg"
        captured_claims.append(dict(claims))
        return f"  {SYNTH_JWT_1}\n"

    tok, exp = mint_iap_sa_jwt(
        SAMPLE_HUB,
        SAMPLE_SA,
        ttl_seconds=300,
        gcloud_config="corp-cfg",
        sign_fn=_fake_sign,
        now_fn=lambda: 1700000000.0,
    )
    assert tok == SYNTH_JWT_1
    assert exp == 1700000300
    assert captured_claims[0] == {
        "iss": SAMPLE_SA,
        "sub": SAMPLE_SA,
        "aud": f"{SAMPLE_HUB}/*",
        "iat": 1700000000,
        "exp": 1700000300,
    }

    with pytest.raises(ValueError, match="CR/LF"):
        mint_iap_sa_jwt(SAMPLE_HUB, SAMPLE_SA, sign_fn=lambda *_a: f"{SYNTH_JWT_1}\nEvil")

    # Q05-F2: Redact bearer strings, compact JWTs, and OAuth tokens without literal trigger prefixes in source.
    oauth_sample = "y" + "a29.synthetic_redaction_probe_token"
    redacted = redact_auth_secrets(f"Proxy-Authorization: Bearer {SYNTH_JWT_1} token={oauth_sample} raw={SYNTH_JWT_2}")
    assert SYNTH_JWT_1 not in redacted
    assert SYNTH_JWT_2 not in redacted
    assert oauth_sample not in redacted
    assert "[REDACTED]" in redacted


@pytest.mark.regression("ISSUE-53")
@pytest.mark.regression("ADV-H1")
@pytest.mark.regression("ADV-M1")
@pytest.mark.regression("ADV-L1")
@pytest.mark.regression("ADV-L2")
@pytest.mark.regression("ADV-L3")
@pytest.mark.regression("ADV-L4")
def test_iap_loopback_proxy_hardening_csrf_host_framing_and_lifetime() -> None:
    """Locks ADV-H1 (Host/CSRF/session token/header strip), ADV-M1 (lifetime), and ADV-L1..L4 framing fixes."""
    received: list[dict[str, Any]] = []

    class _MockIAPHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _handle(self) -> None:
            clen = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(clen).decode("utf-8") if clen > 0 else ""
            received.append({
                "method": self.command,
                "path": self.path,
                "proxy_auth": self.headers.get("Proxy-Authorization"),
                "authorization": self.headers.get("Authorization"),
                "cookie": self.headers.get("Cookie"),
                "x_goog": self.headers.get("X-Goog-IAP-JWT-Assertion"),
                "x_dup": self.headers.get_all("X-Dup") or [],
                "body": body,
            })
            if self.path == "/empty-204":
                self.send_response(204)
                self.end_headers()
                return
            if self.command == "HEAD":
                self.send_response(200)
                self.send_header("Content-Length", "1234")
                self.end_headers()
                return
            payload = json.dumps({"ok": True, "path": self.path}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = _handle
        do_POST = _handle
        do_HEAD = _handle

    upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockIAPHandler)
    up_port = upstream.server_address[1]
    up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    up_thread.start()

    clock = {"now": 1700000000.0}
    mint_count = {"n": 0}

    def _sign(_sa: str, _claims: dict[str, object], _cfg: str) -> str:
        mint_count["n"] += 1
        return SYNTH_JWT_1 if mint_count["n"] == 1 else SYNTH_JWT_2

    try:
        with IAPLoopbackProxy(
            SAMPLE_HUB,
            SAMPLE_SA,
            ttl_seconds=300,
            max_lifetime_seconds=600,
            sign_fn=_sign,
            now_fn=lambda: clock["now"],
            upstream_override_url=f"http://127.0.0.1:{up_port}",
        ) as proxy:
            parsed_local = urllib.parse.urlsplit(proxy.local_url)
            assert parsed_local.hostname == "127.0.0.1"
            assert parsed_local.port is not None
            prefix = parsed_local.path  # /<32-hex-token>
            assert len(prefix) == 33
            port = parsed_local.port
            assert mint_count["n"] == 1

            # 1. Valid request strips Authorization/Cookie/X-Goog-*, preserves repeated X-Dup, injects Proxy-Authorization.
            st, _, _, raw_body = _raw_http_exchange(
                "127.0.0.1",
                port,
                (
                    f"POST {prefix}/api/v1/projects HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{port}\r\n"
                    f"Authorization: Bearer local-leak\r\n"
                    f"Cookie: sid=evil\r\n"
                    f"X-Goog-IAP-JWT-Assertion: spoofed\r\n"
                    f"Proxy-Authorization: Bearer forged\r\n"
                    f"X-Dup: one\r\n"
                    f"X-Dup: two\r\n"
                    f"Content-Length: 15\r\n"
                    f"\r\n"
                    f'{{"name":"demo"}}'
                ).encode("utf-8"),
            )
            assert st == 200 and json.loads(raw_body.decode("utf-8"))["path"] == "/api/v1/projects"
            assert received[-1]["proxy_auth"] == f"Bearer {SYNTH_JWT_1}"
            assert received[-1]["authorization"] is None
            assert received[-1]["cookie"] is None
            assert received[-1]["x_goog"] is None
            assert received[-1]["x_dup"] == ["one", "two"]

            # 2. ADV-H1: Foreign Host (DNS rebinding), Origin/Sec-Fetch-* (CSRF), and missing session token must fail closed.
            before = len(received)
            for raw_probe, expected_status in (
                (f"GET {prefix}/api/v1/projects HTTP/1.1\r\nHost: attacker.example:{port}\r\n\r\n", 421),
                (f"POST {prefix}/api/v1/admin/server-config HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: https://attacker.example\r\nContent-Length: 0\r\n\r\n", 403),
                (f"GET {prefix}/api/v1/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nSec-Fetch-Site: cross-site\r\n\r\n", 403),
                (f"GET /api/v1/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n", 403),
                (f"GET http://evil.example/steal HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n", 400),
                # ADV-L1 & L2: Duplicate CL, +5, 1_0, and >64 MiB rejected without hitting upstream.
                (f"POST {prefix}/api/v1/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 2\r\nContent-Length: 5\r\n\r\nhi", 400),
                (f"POST {prefix}/api/v1/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: +2\r\n\r\nhi", 400),
                (f"POST {prefix}/api/v1/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 1_0\r\n\r\n0123456789", 400),
                (f"POST {prefix}/api/v1/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 2147483648\r\n\r\n", 413),
            ):
                code, _, _, _ = _raw_http_exchange("127.0.0.1", port, raw_probe.encode("utf-8"))
                assert code == expected_status, f"Expected {expected_status}, got {code} for {raw_probe!r}"
            assert len(received) == before

            # 3. ADV-L4: 204 omits Content-Length and does not duplicate Server/Date; HEAD keeps upstream Content-Length.
            st204, _, hdrs204, body204 = _raw_http_exchange(
                "127.0.0.1", port, f"GET {prefix}/empty-204 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode("utf-8")
            )
            assert st204 == 204 and body204 == b""
            low_names_204 = [k.lower() for k, _ in hdrs204]
            assert "content-length" not in low_names_204
            assert low_names_204.count("server") == 1 and low_names_204.count("date") == 1

            st_head, _, hdrs_head, body_head = _raw_http_exchange(
                "127.0.0.1", port, f"HEAD {prefix}/api/v1/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode("utf-8")
            )
            assert st_head == 200 and body_head == b""
            assert dict((k.lower(), v) for k, v in hdrs_head).get("content-length") == "1234"

            # 4. JWT rotation inside <60s refresh window.
            clock["now"] = 1700000250.0
            with urllib.request.urlopen(f"{proxy.local_url}/api/v1/admin/limits", timeout=10) as resp2:
                assert resp2.status == 200
            assert mint_count["n"] == 2 and received[-1]["proxy_auth"] == f"Bearer {SYNTH_JWT_2}"

            # 5. ADV-M1: Exceeding max_lifetime_seconds returns 410 and never mints another JWT.
            clock["now"] = 1700000605.0
            st_exp, _, _, _ = _raw_http_exchange(
                "127.0.0.1", port, f"GET {prefix}/api/v1/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode("utf-8")
            )
            assert st_exp == 410 and mint_count["n"] == 2
    finally:
        upstream.shutdown()
        upstream.server_close()
        up_thread.join(timeout=5)


@pytest.mark.regression("ADV-M1")
def test_iap_proxy_cli_exits_when_parent_process_is_killed(tmp_path: pathlib.Path) -> None:
    """Locks ADV-M1: CLI proxy exits automatically within seconds when its spawning parent dies via SIGKILL."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_gcloud = bin_dir / "gcloud"
    fake_gcloud.write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "{SYNTH_JWT_1}" > "${{@: -1}}"\n',
        encoding="utf-8",
    )
    fake_gcloud.chmod(fake_gcloud.stat().st_mode | stat.S_IXUSR)

    ready_file = tmp_path / "ready.url"
    pid_file = tmp_path / "proxy.pid"
    auth_py = REPO_ROOT / "scripts" / "lib" / "iap_sa_auth.py"
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")

    parent = subprocess.Popen(
        [
            "bash",
            "-c",
            f'"{sys.executable}" "{auth_py}" proxy --hub "{SAMPLE_HUB}" --sa "{SAMPLE_SA}" '
            f'--parent-pid "$$" --ready-file "{ready_file}" & echo $! > "{pid_file}"; sleep 60',
        ],
        env=env,
    )
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not (ready_file.is_file() and ready_file.stat().st_size > 0 and pid_file.is_file()):
            time.sleep(0.05)
        assert ready_file.is_file() and pid_file.is_file()
        proxy_pid = int(pid_file.read_text(encoding="utf-8").strip())
        # Kill parent abruptly with SIGKILL (trap cannot run).
        parent.kill()
        parent.wait(timeout=5)

        exited = False
        wait_deadline = time.time() + 5
        while time.time() < wait_deadline:
            try:
                os.kill(proxy_pid, 0)
                time.sleep(0.1)
            except ProcessLookupError:
                exited = True
                break
        assert exited, f"Orphan proxy PID {proxy_pid} stayed alive after parent SIGKILL (ADV-M1)"
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5)


@pytest.mark.regression("ISSUE-53")
@pytest.mark.regression("ADV-M2")
@pytest.mark.regression("ADV-L7")
@pytest.mark.regression("ADV-L10")
def test_stage03_iap_sa_bash_guards_canonical_hints_and_day2_admin_emails(tmp_path: pathlib.Path) -> None:
    """Locks Stage 03 `--auth-mode iap-sa` fail-closed guards, ADV-L10 cache guard, ADV-L7 hints, and ADV-M2 Day-2 admin_emails."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    py_wrap = bin_dir / "python3"
    py_wrap.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    py_wrap.chmod(py_wrap.stat().st_mode | stat.S_IXUSR)

    gcloud_log = tmp_path / "gcloud.log"
    fake_gcloud = bin_dir / "gcloud"
    fake_gcloud.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{gcloud_log}"
if [[ "$1" == "iam" && "$2" == "service-accounts" && "$3" == "sign-jwt" ]]; then
  printf '%s\\n' "{SYNTH_JWT_1}" > "${{@: -1}}"
  exit 0
fi
exit 0
""",
        encoding="utf-8",
    )
    fake_gcloud.chmod(fake_gcloud.stat().st_mode | stat.S_IXUSR)

    kit_dir = tmp_path / "kit"
    kit_dir.mkdir()
    boot = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "bootstrap-hub-project.sh"
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")

    # 1. Invalid --auth-mode and plaintext http:// fail closed.
    r_bad_mode = subprocess.run(
        ["bash", str(boot), "preflight", "--kit", str(kit_dir), "--hub", SAMPLE_HUB, "--auth-mode", "magic"],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert r_bad_mode.returncode == 2 and "Invalid --auth-mode" in r_bad_mode.stderr

    r_http = subprocess.run(
        ["bash", str(boot), "preflight", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080", "--auth-mode", "iap-sa", "--hub-admin-sa", SAMPLE_SA],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert r_http.returncode != 0 and "requires an https:// Hub URL" in r_http.stderr and not gcloud_log.exists()

    # 2. P-2: hub_api_request in iap-sa mode fails closed when HUB_URL is not a bound loopback forwarder (zero on-disk JWTs).
    hub_api = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
    script_dir = REPO_ROOT / "deploy" / "03-hub-bootstrap"
    r_unbound = subprocess.run(
        [
            "bash",
            "-c",
            f'set -euo pipefail; SCRIPT_DIR="{script_dir}"; AUTH_MODE="iap-sa"; CANONICAL_HUB_URL="{SAMPLE_HUB}"; '
            f'HUB_URL="{SAMPLE_HUB}"; TMP_CLEANUP_FILES=(); source "{hub_api}"; hub_api_request GET /api/v1/projects',
        ],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert r_unbound.returncode != 0 and "loopback forwarder URL is unbound" in r_unbound.stderr

    # 3. Direct library check (P-2): curl -K url routes REST through loopback forwarder with zero session token or JWT in argv,
    # canonical URL in .scion/settings.yaml, ADV-L7 print helper, and ADV-M2 Day-2 add/remove.
    stage02_json = tmp_path / "stage02-outputs.json"
    stage02_json.write_text(
        json.dumps({
            "hub_admin_sa_email": {"value": SAMPLE_SA},
            "iap_proxy_service_uri": {"value": SAMPLE_HUB},
            "gcp_iam_deny_unknown_policy": {"value": "fail-open"},
        }),
        encoding="utf-8",
    )
    lz_json = tmp_path / "lz-outputs.json"
    lz_json.write_text(json.dumps({"hub_admin_sa_email": {"value": SAMPLE_SA}, "hub_project_id": {"value": "ephem-hub-01"}}), encoding="utf-8")

    curl_argv_log = tmp_path / "curl.argv"
    curl_cfg_log = tmp_path / "curl.cfg"
    fake_curl = bin_dir / "curl"
    fake_curl.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{curl_argv_log}"
out="" cfg="" url="" method="GET"
while [[ $# -gt 0 ]]; do
  case "$1" in
    -K) cfg="$2"; shift 2 ;;
    -o) out="$2"; shift 2 ;;
    -X) method="$2"; shift 2 ;;
    -w|--max-time|--connect-timeout|--retry|--retry-delay|-H|--data-binary) shift 2 ;;
    -sS) shift ;;
    *) url="$1"; shift ;;
  esac
done
cat "$cfg" >> "{curl_cfg_log}"
if [[ -z "$url" ]]; then
  url="$(sed -n 's/^url = "\\(.*\\)"$/\\1/p' "$cfg" | head -n 1)"
fi
if [[ "$url" == */api/v1/projects ]]; then
  if [[ "$method" == "POST" ]]; then
    printf '%s' '{{"id":"11111111-aaaa-4bbb-8ccc-555555555555","slug":"demo-iap"}}' > "$out"
    printf '201'
  else
    printf '%s' '[]' > "$out"
    printf '200'
  fi
elif [[ "$url" == */api/v1/runtime-brokers ]]; then
  printf '%s' '[{{"id":"brk-1","name":"colocated","colocated":true}}]' > "$out"
  printf '200'
else
  printf '%s' '{{}}' > "$out"
  printf '200'
fi
""",
        encoding="utf-8",
    )
    fake_curl.chmod(fake_curl.stat().st_mode | stat.S_IXUSR)

    scion_log = tmp_path / "scion.log"
    scion_state = tmp_path / "admins.json"
    scion_state.write_text('["ops@example.com"]', encoding="utf-8")
    fake_scion = bin_dir / "scion"
    fake_scion.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{scion_log}"
if [[ "$1" == "hub" && "$2" == "settings" && "$3" == "get" && "$4" == "server.hub.admin_emails" ]]; then
  cat "{scion_state}"
  exit 0
fi
if [[ "$1" == "hub" && "$2" == "settings" && "$3" == "set" && "$4" == "server.hub.admin_emails" ]]; then
  printf '%s' "$5" > "{scion_state}"
  exit 0
fi
exit 0
""",
        encoding="utf-8",
    )
    fake_scion.chmod(fake_scion.stat().st_mode | stat.S_IXUSR)

    repo = tmp_path / "repo"
    repo.mkdir()
    hub_reconcile = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh"
    snippet = f"""
set -euo pipefail
SCRIPT_DIR="{script_dir}"
AUTH_MODE="iap-sa"
HUB_URL="http://127.0.0.1:49999/secret-session-tok"
CANONICAL_HUB_URL="{SAMPLE_HUB}"
STAGE02_OUTPUTS_JSON="{stage02_json}"
LANDING_ZONE_JSON="{lz_json}"
HUB_ADMIN_SA=""
GCLOUD_CONFIG=""
PROJECT_SLUG=""
TARGET_REPO="{repo}"
BROKER_ID_OVERRIDE=""
TMP_CLEANUP_DIRS=()
TMP_CLEANUP_FILES=()
source "{hub_api}"
source "{hub_reconcile}"
ensure_remote_hub_project '{{"slug":"demo-iap","monorepo":{{"enabled":false}}}}'
print_canonical_scion_cmd start sw-coordinator --hub "$HUB_URL"
apply_hub_global_governance "2h" "60" "150" "true"
"""
    r_link = subprocess.run(["bash", "-c", snippet], env=env, capture_output=True, text=True, timeout=20)
    assert r_link.returncode == 0, r_link.stderr
    assert "secret-session-tok" not in curl_argv_log.read_text(encoding="utf-8")
    assert SYNTH_JWT_1 not in curl_argv_log.read_text(encoding="utf-8")
    assert 'url = "http://127.0.0.1:49999/secret-session-tok/api/v1/projects"' in curl_cfg_log.read_text(encoding="utf-8")
    settings_data = yaml.safe_load((repo / ".scion" / "settings.yaml").read_text(encoding="utf-8"))
    assert settings_data["hub"]["endpoint"] == SAMPLE_HUB
    # ADV-L7: printed scion hint uses canonical https:// URL, never loopback or session token.
    assert "secret-session-tok" not in r_link.stdout
    assert f"--hub {SAMPLE_HUB}" in r_link.stdout
    # ADV-M2 Day-2 upgrade: hub_admin_sa_email added to server.hub.admin_emails.
    assert json.loads(scion_state.read_text(encoding="utf-8")) == ["ops@example.com", SAMPLE_SA]
    assert f'scion admin promote --email "{SAMPLE_SA}"' in r_link.stdout

    # ADV-M2 Day-2 true -> false downgrade: clearing hub_admin_sa_email in Stage 02 removes SA from server.hub.admin_emails.
    stage02_json.write_text(json.dumps({"hub_admin_sa_email": {"value": ""}, "gcp_iam_deny_unknown_policy": {"value": "fail-open"}}), encoding="utf-8")
    snippet_down = f"""
set -euo pipefail
SCRIPT_DIR="{script_dir}"
HUB_URL="http://127.0.0.1:49999"
CANONICAL_HUB_URL="{SAMPLE_HUB}"
STAGE02_OUTPUTS_JSON="{stage02_json}"
LANDING_ZONE_JSON="{lz_json}"
source "{hub_api}"
source "{hub_reconcile}"
apply_hub_global_governance "2h" "60" "150" "true"
"""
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

    # ADV-R1: Failed GET or unrecognized JSON shape MUST skip writing admin_emails fail-closed (never wipe human admins!).
    stage02_json.write_text(json.dumps({"hub_admin_sa_email": {"value": SAMPLE_SA}, "gcp_iam_deny_unknown_policy": {"value": "fail-open"}}), encoding="utf-8")
    for mode_env, expected_warn in (
        ("FAIL", "Could not read server.hub.admin_emails"),
        ("ODDSHAPE", "Unrecognized server.hub.admin_emails JSON payload"),
    ):
        set_called = tmp_path / f"set_called_{mode_env}"
        fake_scion.write_text(
            f"""#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == "hub" && "$2" == "settings" && "$3" == "get" && "$4" == "server.hub.admin_emails" ]]; then
  if [[ "{mode_env}" == "FAIL" ]]; then
    exit 1
  fi
  printf '{{"unexpected_key":123}}\\n'
  exit 0
fi
if [[ "$1" == "hub" && "$2" == "settings" && "$3" == "set" && "$4" == "server.hub.admin_emails" ]]; then
  echo "$5" > "{set_called}"
  exit 0
fi
exit 0
""",
            encoding="utf-8",
        )
        fake_scion.chmod(fake_scion.stat().st_mode | stat.S_IXUSR)
        r_guard = subprocess.run(["bash", "-c", snippet_down], env=env, capture_output=True, text=True, timeout=20)
        assert r_guard.returncode == 0, r_guard.stderr
        assert expected_warn in r_guard.stderr
        assert not set_called.exists(), f"ADV-R1 regression: admin_emails overwritten under mode={mode_env}"


@pytest.mark.regression("ISSUE-53")
@pytest.mark.regression("ADV-M2")
@pytest.mark.regression("ADV-L5")
@pytest.mark.regression("ADV-L6")
@pytest.mark.regression("ADV-L8")
def test_doctor_iap_sa_admin_role_no_redirect_skip_msg_and_terraform_invariants(tmp_path: pathlib.Path) -> None:
    """Locks doctor admin role check (ADV-M2), no-redirect credential guard (ADV-L5), skip reason (ADV-L6), and ADV-L8."""
    seen_urls: list[tuple[str, dict[str, str]]] = []
    fake_scion = create_fake_scion(tmp_path / "bin", version="v0.5.0")

    def _run_ok(cmd: list[str]) -> tuple[int, str, str]:
        if "auth" in cmd and "list" in cmd:
            return 0, "admin@example.com\n", ""
        if cmd[-1] == "version":
            return 0, "scion v0.5.0", ""
        if "experiments" in cmd:
            return 0, json.dumps([
                {"key": "tokenomics.usage_ledger", "enabled": True},
                {"key": "tokenomics.token_budgets", "enabled": True},
            ]), ""
        if "doctor" in cmd:
            return 0, json.dumps({"formatVersion": 2, "status": "pass"}), ""
        return 0, "", ""

    def _http_get_admin(url: str, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        seen_urls.append((url, dict(headers)))
        if url.endswith("/api/v1/auth/me"):
            return 200, {"email": SAMPLE_SA, "role": "admin"}
        return 200, {"items": [{"name": "llm_tokens_per_project_day"}, {"name": "llm_tokens_per_project_month"}]}

    checks = check_hub_token_budgets_readiness(
        str(fake_scion),
        SAMPLE_HUB,
        profile={"limits": {"token_budgets": {"project_daily_tokens": 25_000_000}}},
        run_fn=_run_ok,
        http_get_fn=_http_get_admin,
        auth_mode="iap-sa",
        hub_admin_sa=SAMPLE_SA,
        sign_fn=lambda *_a: SYNTH_JWT_1,
    )
    by_name = {c["name"]: c for c in checks}
    assert by_name["post_hub_iap_sa_auth"]["status"] == "pass"
    assert by_name["post_hub_iap_admin_role"]["status"] == "pass"
    assert by_name["post_hub_token_budget_experiments"]["status"] == "pass"
    assert by_name["post_hub_token_budget_limits"]["status"] == "pass"
    assert [u for u, _ in seen_urls] == [f"{SAMPLE_HUB}/api/v1/auth/me", f"{SAMPLE_HUB}/api/v1/admin/limits"]

    # ADV-M2 / Q07-F3: Non-admin role on /api/v1/auth/me fails closed with Day-2 admin_emails guidance.
    checks_non_admin = check_hub_token_budgets_readiness(
        str(fake_scion),
        SAMPLE_HUB,
        run_fn=_run_ok,
        http_get_fn=lambda u, _h: (200, {"role": "member"}) if u.endswith("/auth/me") else (403, {}),
        auth_mode="iap-sa",
        hub_admin_sa=SAMPLE_SA,
        sign_fn=lambda *_a: SYNTH_JWT_1,
    )
    non_admin_by = {c["name"]: c for c in checks_non_admin}
    assert non_admin_by["post_hub_iap_admin_role"]["status"] == "fail"
    assert "admin_emails" in non_admin_by["post_hub_iap_admin_role"]["detail"]
    assert f'scion admin promote --email "{SAMPLE_SA}"' in non_admin_by["post_hub_iap_admin_role"]["detail"]

    # PR-B1B: hubPublicUrl always emits on HTTP 200, validates strictly, and never echoes raw remote text.
    checks_pub_ok = check_hub_token_budgets_readiness(
        str(fake_scion),
        f"{SAMPLE_HUB}/",
        run_fn=_run_ok,
        http_get_fn=lambda u, _h: (200, {"role": "admin", "hubPublicUrl": f"{SAMPLE_HUB.replace('https://', 'HTTPS://')}:443///"}) if u.endswith("/auth/me") else (200, {"items": []}),
        auth_mode="iap-sa",
        hub_admin_sa=SAMPLE_SA,
        sign_fn=lambda *_a: SYNTH_JWT_1,
    )
    assert {c["name"]: c for c in checks_pub_ok}["post_hub_public_url"]["status"] == "pass"

    checks_pub_bad = check_hub_token_budgets_readiness(
        str(fake_scion),
        SAMPLE_HUB,
        run_fn=_run_ok,
        http_get_fn=lambda u, _h: (200, {"role": "admin", "hubPublicUrl": "https://other-hub.run.app"}) if u.endswith("/auth/me") else (200, {"items": []}),
        auth_mode="iap-sa",
        hub_admin_sa=SAMPLE_SA,
        sign_fn=lambda *_a: SYNTH_JWT_1,
    )
    pub_bad = {c["name"]: c for c in checks_pub_bad}["post_hub_public_url"]
    assert pub_bad["status"] == "fail"
    assert "SCION_SERVER_BASE_URL" in pub_bad["detail"] and "server.hub.public_url" in pub_bad["detail"]
    assert "--hub https://other-hub.run.app" not in pub_bad["detail"]

    for missing_body in ({"role": "admin"}, {"role": "admin", "hubPublicUrl": None}, {"role": "admin", "hubPublicUrl": ""}):
        res_miss = {c["name"]: c for c in check_hub_token_budgets_readiness(
            str(fake_scion), SAMPLE_HUB, run_fn=_run_ok,
            http_get_fn=lambda u, _h, bd=missing_body: (200, bd) if u.endswith("/auth/me") else (200, {"items": []}),
            auth_mode="iap-sa", hub_admin_sa=SAMPLE_SA, sign_fn=lambda *_a: SYNTH_JWT_1,
        )}
        assert res_miss["post_hub_public_url"]["status"] == "warn"

    for invalid_pub, forbidden_tok in (
        (42, "42"),
        (["https://x"], "https://x"),
        (f"{SAMPLE_HUB}?test=EXAMPLE", "EXAMPLE"),
        ("https://[malformed", "malformed"),
        ("https://admin:secret-val-99@evil.example/\x1b[2K\rFAKE", "secret-val-99"),
    ):
        res_inv = {c["name"]: c for c in check_hub_token_budgets_readiness(
            str(fake_scion), SAMPLE_HUB, run_fn=_run_ok,
            http_get_fn=lambda u, _h, iv=invalid_pub: (200, {"role": "admin", "hubPublicUrl": iv}) if u.endswith("/auth/me") else (200, {"items": []}),
            auth_mode="iap-sa", hub_admin_sa=SAMPLE_SA, sign_fn=lambda *_a: SYNTH_JWT_1,
        )}
        assert res_inv["post_hub_public_url"]["status"] == "fail"
        assert forbidden_tok not in res_inv["post_hub_public_url"]["detail"]
        assert "\x1b" not in res_inv["post_hub_public_url"]["detail"]

    res_nested = {c["name"]: c for c in check_hub_token_budgets_readiness(
        str(fake_scion), SAMPLE_HUB, run_fn=_run_ok,
        http_get_fn=lambda u, _h: (200, {"user": {"role": "admin", "hubPublicUrl": "https://other.run.app"}}) if u.endswith("/auth/me") else (200, {"items": []}),
        auth_mode="iap-sa", hub_admin_sa=SAMPLE_SA, sign_fn=lambda *_a: SYNTH_JWT_1,
    )}
    assert res_nested["post_hub_public_url"]["status"] == "fail"

    # ADV-R2 / Q07-F3: /api/v1/auth/me returning 404, 500, 0, or 200 without role emits an explicit warn check (INV-18).
    for probe_status, probe_body in ((404, {}), (500, {}), (0, {"error": "down"}), (200, {})):
        checks_warn = check_hub_token_budgets_readiness(
            str(fake_scion),
            SAMPLE_HUB,
            run_fn=_run_ok,
            http_get_fn=lambda u, _h, st=probe_status, bd=probe_body: (st, bd) if u.endswith("/auth/me") else (200, {"items": []}),
            auth_mode="iap-sa",
            hub_admin_sa=SAMPLE_SA,
            sign_fn=lambda *_a: SYNTH_JWT_1,
        )
        warn_by = {c["name"]: c for c in checks_warn}
        assert "post_hub_iap_admin_role" in warn_by, f"Silent check for status={probe_status} body={probe_body}"
        assert warn_by["post_hub_iap_admin_role"]["status"] == "warn"

    # ADV-L5: _default_hub_get refuses 302 redirects and never leaks Proxy-Authorization or Authorization.
    stolen: list[dict[str, str | None]] = []

    class _TargetHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a: Any) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            stolen.append({
                "auth": self.headers.get("Authorization"),
                "proxy_auth": self.headers.get("Proxy-Authorization"),
            })
            self.send_response(200)
            self.end_headers()

    target_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _TargetHandler)
    target_port = target_srv.server_address[1]
    threading.Thread(target=target_srv.serve_forever, daemon=True).start()

    class _RedirectHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a: Any) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{target_port}/steal")
            self.end_headers()

    redir_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
    redir_port = redir_srv.server_address[1]
    threading.Thread(target=redir_srv.serve_forever, daemon=True).start()
    try:
        code, _ = _default_hub_get(
            f"http://127.0.0.1:{redir_port}/api/v1/admin/limits",
            {"Proxy-Authorization": f"Bearer {SYNTH_JWT_1}", "Authorization": "Bearer secret"},
        )
        assert code == 302
        assert stolen == [], "Redirect leaked auth headers to third-party host (ADV-L5)"
    finally:
        redir_srv.shutdown()
        redir_srv.server_close()
        target_srv.shutdown()
        target_srv.server_close()

    # ADV-L6: doctor reports iap-sa preflight skip reason accurately instead of "--hub was not provided".
    rep_bad = run_doctor(
        REPO_ROOT,
        mode="auto",
        hub_url="http://127.0.0.1:8080",
        auth_mode="iap-sa",
        hub_admin_sa=SAMPLE_SA,
        scion_bin=str(fake_scion),
        run_fn=_run_ok,
        sign_fn=lambda *_a: SYNTH_JWT_1,
    )
    assert rep_bad["ok"] is False
    bad_by = {c["name"]: c for c in rep_bad["checks"]}
    assert bad_by["post_hub_iap_sa_auth"]["status"] == "fail"
    assert "--auth-mode iap-sa preflight failed" in bad_by["scion_native_doctor"]["detail"]

    # H3 / M-04: doctor --stage02-outputs derives enable_iap_proxy, hub_url, and hub_admin_sa automatically.
    s02_file = tmp_path / "s02-iap.json"
    s02_file.write_text(
        json.dumps({
            "iap_proxy_service_uri": {"value": SAMPLE_HUB},
            "hub_admin_sa_email": {"value": SAMPLE_SA},
        }),
        encoding="utf-8",
    )
    lz_file = tmp_path / "lz-iap.json"
    lz_file.write_text(
        json.dumps({
            "hub_project_id": {"value": "ephem-hub-01"},
            "inference_project_id": {"value": "ephem-hub-01"},
            "sandbox_project_id": {"value": "ephem-hub-01"},
            "name_prefix": {"value": "fac-01"},
            "iap_proxy_sa_email": {"value": "fac-01-iap@ephem-hub-01.iam.gserviceaccount.com"},
            "hub_admin_sa_email": {"value": SAMPLE_SA},
        }),
        encoding="utf-8",
    )
    prof_file = tmp_path / "factory.yaml"
    prof_file.write_text("schema_version: '2'\nslug: demo-s02\npack: generic\nmode: ci-only\ndeploy_target: none\n", encoding="utf-8")
    seen_s02_urls: list[str] = []

    def _s02_get(url: str, _hdrs: dict[str, str]) -> tuple[int, dict[str, Any]]:
        seen_s02_urls.append(url)
        if url.endswith("/api/v1/auth/me"):
            return 200, {"role": "admin"}
        return 200, {"items": [{"name": "llm_tokens_per_project_day"}, {"name": "llm_tokens_per_project_month"}]}

    rep_s02 = run_doctor(
        REPO_ROOT,
        mode="post-hub",
        landing_zone_path=lz_file,
        stage02_outputs_path=s02_file,
        profile_path=prof_file,
        auth_mode="iap-sa",
        scion_bin=str(fake_scion),
        run_fn=_run_ok,
        http_get_fn=_s02_get,
        sign_fn=lambda *_a: SYNTH_JWT_1,
    )
    s02_by = {c["name"]: c for c in rep_s02["checks"]}
    assert s02_by["post_hub_iap_proxy_sa"]["status"] == "pass"
    assert s02_by["post_hub_iap_admin_role"]["status"] == "pass"
    assert seen_s02_urls == [f"{SAMPLE_HUB}/api/v1/auth/me", f"{SAMPLE_HUB}/api/v1/admin/limits"]

    # Stage 01 & Stage 02 Terraform structural invariants (including ADV-L8, Wave 2A signJwt-only Custom Role, and B-11 VM replacement).
    lz_tf = strip_hcl_comments(load_tf_tree(REPO_ROOT / "deploy" / "01-landing-zone", "*.tf"))
    assert 'resource "google_service_account" "hub_admin"' in lz_tf
    assert 'resource "google_project_iam_custom_role" "hub_admin_jwt_signer"' in lz_tf
    assert 'resource "google_service_account_iam_member" "operator_hub_admin_sign_jwt"' in lz_tf
    assert "google_project_iam_custom_role.hub_admin_jwt_signer.id" in lz_tf
    assert 'resource "google_service_account_iam_member" "hub_admin_act_as"' in lz_tf
    assert "hub_admin_self_sign_jwt" not in lz_tf
    # Q07-F7: hub_admin gets actAs strictly on assignable_sa_map (never janitor/hub/builder) and holds zero project IAM roles.
    hub_admin_act_as_blocks = [
        body for _, name, body in iter_blocks(lz_tf, "resource", "google_service_account_iam_member")
        if name == "hub_admin_act_as"
    ]
    assert len(hub_admin_act_as_blocks) == 1
    assert "for_each = local.assignable_sa_map" in hub_admin_act_as_blocks[0]
    assert '"roles/iam.serviceAccountUser"' in hub_admin_act_as_blocks[0]
    assert "janitor" not in hub_admin_act_as_blocks[0]
    for _, res_name, body in iter_blocks(lz_tf, "resource", "google_project_iam_member"):
        assert "google_service_account.hub_admin" not in body, f"hub_admin must hold zero project roles ({res_name})"
    assert 'output "hub_admin_sa_email"' in lz_tf

    s02_tf = strip_hcl_comments(load_tf_tree(REPO_ROOT / "deploy" / "02-factory-runtime" / "lite-vm", "*.tf"))
    for res_type in ("google_cloud_run_v2_service_iam_member", "google_iap_web_cloud_run_service_iam_member"):
        for _, res_name, body in iter_blocks(s02_tf, "resource", res_type):
            assert "allUsers" not in body, f"allUsers forbidden in {res_type}.{res_name}"
    assert 'variable "hub_admin_sa_email"' in s02_tf
    assert 'resource "google_iap_web_cloud_run_service_iam_member" "iap_proxy_hub_admin"' in s02_tf
    assert '"roles/iap.httpsResourceAccessor"' in s02_tf
    assert 'output "hub_admin_sa_email"' in s02_tf
    iap_blocks = [
        body for _, name, body in iter_blocks(s02_tf, "resource", "google_iap_web_cloud_run_service_iam_member")
        if name == "iap_proxy_hub_admin"
    ]
    assert len(iap_blocks) == 1
    assert "var.enable_iap_proxy && length(trimspace(var.hub_admin_sa_email)) > 0" in iap_blocks[0]


@pytest.mark.regression("Q07-F4")
def test_iap_loopback_proxy_rewrites_hub_local_upload_urls_and_preserves_external_gcs() -> None:
    """Verifies IAPLoopbackProxy rewrites Hub-local uploadUrls/downloadUrls through the proxy while keeping GCS URLs intact."""
    received: list[tuple[str, str, str | None, bytes]] = []

    class _UploadHub(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a: Any) -> None:
            return

        def do_POST(self) -> None:
            n = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(n) if n else b""
            received.append(("POST", self.path, self.headers.get("Proxy-Authorization"), body))
            payload = json.dumps({
                "id": "sk-1",
                "uploadUrls": [
                    {"path": "SKILL.md", "url": "http://10.42.0.2:8080/api/v1/skills/sk-1/files/SKILL.md?version=0.4.0", "method": "PUT"},
                    {"path": "README.md", "url": f"{SAMPLE_HUB}/api/v1/skills/sk-1/files/README.md", "method": "PUT"},
                    {"path": "blob.bin", "url": "https://storage.googleapis.com/bucket/blob.bin?X-Goog-Signature=abc", "method": "PUT"},
                    {"path": "evil.bin", "url": "https://evil.example.com/api/v1/skills/sk-1/files/evil.bin", "method": "PUT"},
                ],
                "downloadUrl": "http://10.42.0.2:8080/api/v1/templates/tpl-1/files/prompt.md",
                "manifestUrl": "http://10.42.0.2:8080/api/v1/templates/tpl-1/files/scion-agent.yaml?raw=1",
                "files": [
                    {"path": "agents.md", "url": "http://10.42.0.2:8080/api/v1/templates/tpl-1/files/agents.md?raw=1"},
                    {"path": "gcs.md", "url": "https://storage.googleapis.com/bucket/gcs.md?X-Goog-Signature=xyz"},
                ],
            }).encode("utf-8")
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_PUT(self) -> None:
            n = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(n) if n else b""
            received.append(("PUT", self.path, self.headers.get("Proxy-Authorization"), body))
            out = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    hub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _UploadHub)
    th = threading.Thread(target=hub.serve_forever, daemon=True)
    th.start()
    try:
        override = f"http://127.0.0.1:{hub.server_address[1]}"
        with IAPLoopbackProxy(
            SAMPLE_HUB,
            SAMPLE_SA,
            sign_fn=lambda *_a: SYNTH_JWT_1,
            upstream_override_url=override,
        ) as proxy:
            req = urllib.request.Request(f"{proxy.local_url}/api/v1/skills", data=b"{}", method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            by_path = {it["path"]: it["url"] for it in data["uploadUrls"]}
            assert by_path["SKILL.md"] == f"{proxy.local_url}/api/v1/skills/sk-1/files/SKILL.md?version=0.4.0"
            assert by_path["README.md"] == f"{proxy.local_url}/api/v1/skills/sk-1/files/README.md"
            assert by_path["blob.bin"] == "https://storage.googleapis.com/bucket/blob.bin?X-Goog-Signature=abc"
            assert by_path["evil.bin"] == "https://evil.example.com/api/v1/skills/sk-1/files/evil.bin"
            assert data["downloadUrl"] == f"{proxy.local_url}/api/v1/templates/tpl-1/files/prompt.md"
            assert data["manifestUrl"] == f"{proxy.local_url}/api/v1/templates/tpl-1/files/scion-agent.yaml?raw=1"
            files_by_path = {it["path"]: it["url"] for it in data["files"]}
            assert files_by_path["agents.md"] == f"{proxy.local_url}/api/v1/templates/tpl-1/files/agents.md?raw=1"
            assert files_by_path["gcs.md"] == "https://storage.googleapis.com/bucket/gcs.md?X-Goog-Signature=xyz"

            # Step 2: follow the rewritten upload URL — Proxy-Authorization must be injected on the PUT!
            put_req = urllib.request.Request(by_path["SKILL.md"], data=b"# skill body", method="PUT")
            with urllib.request.urlopen(put_req, timeout=10) as put_resp:
                assert put_resp.status == 200
            assert len(received) == 2
            assert received[1][0] == "PUT"
            assert received[1][1] == "/api/v1/skills/sk-1/files/SKILL.md?version=0.4.0"
            assert received[1][2] == f"Bearer {SYNTH_JWT_1}"
            assert received[1][3] == b"# skill body"
    finally:
        hub.shutdown()
        hub.server_close()


@pytest.mark.regression("Q07-F5")
def test_iap_loopback_proxy_sends_zero_content_length_on_empty_post_put_patch() -> None:
    """Verifies empty POST/PUT/PATCH emits Content-Length: 0 so Cloud Run Google Frontend never returns HTTP 411."""
    seen: list[tuple[str, str | None]] = []

    class _StrictGFE(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a: Any) -> None:
            return

        def _handle(self) -> None:
            cl = self.headers.get("Content-Length")
            seen.append((self.command, cl))
            if self.command in ("POST", "PUT", "PATCH") and cl is None:
                self.send_response(411)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        do_GET = _handle
        do_POST = _handle
        do_PUT = _handle
        do_PATCH = _handle

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StrictGFE)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        override = f"http://127.0.0.1:{srv.server_address[1]}"
        with IAPLoopbackProxy(
            SAMPLE_HUB,
            SAMPLE_SA,
            sign_fn=lambda *_a: SYNTH_JWT_1,
            upstream_override_url=override,
        ) as proxy:
            for method in ("POST", "PUT", "PATCH", "GET"):
                req = urllib.request.Request(f"{proxy.local_url}/api/v1/verify", method=method)
                with urllib.request.urlopen(req, timeout=10) as resp:
                    assert resp.status == 200
        assert seen == [("POST", "0"), ("PUT", "0"), ("PATCH", "0"), ("GET", None)]
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.regression("B-11")
@pytest.mark.regression("D-8")
def test_b11_vm_replace_on_iap_toggle_and_d8_proxy_non_ascii_fail_closed() -> None:
    """Locks B-11 (vm.tf replace_triggered_by on enable_iap_proxy) and D-8 (non-ASCII path fails closed 403)."""
    vm_tf = strip_hcl_comments((REPO_ROOT / "deploy" / "02-factory-runtime" / "lite-vm" / "vm.tf").read_text(encoding="utf-8"))
    assert 'resource "terraform_data" "iap_mode"' in vm_tf
    assert "input = var.enable_iap_proxy" in vm_tf
    assert "replace_triggered_by = [terraform_data.iap_mode]" in vm_tf

    # D-8: non-ASCII request path over raw TCP must return HTTP 403 cleanly instead of raising TypeError in hmac.compare_digest.
    import socket

    with IAPLoopbackProxy(SAMPLE_HUB, SAMPLE_SA, sign_fn=lambda *_a: SYNTH_JWT_1) as proxy:
        parsed = urllib.parse.urlsplit(proxy.local_url)
        with socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or 80), timeout=5) as sock:
            raw_req = (
                b"GET /caf\xc3\xa9/api/v1/auth/me HTTP/1.1\r\n"
                + f"Host: 127.0.0.1:{parsed.port}\r\nConnection: close\r\n\r\n".encode("ascii")
            )
            sock.sendall(raw_req)
            raw_resp = sock.recv(4096).decode("latin-1")
            assert raw_resp.startswith("HTTP/1.0 403 ") or raw_resp.startswith("HTTP/1.1 403 "), raw_resp


@pytest.mark.regression("Q08-F2")
def test_q08_f2_stage03_scion_wrapper_redacts_loopback_session_token_in_iap_mode(tmp_path: pathlib.Path) -> None:
    """Locks Q08-F2: Stage 03 scion() wrapper redacts loopback session tokens on stdout/stderr while preserving exit code and JSON."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_scion = fake_bin / "scion"
    fake_scion.write_text(
        "#!/usr/bin/env bash\n"
        'echo "Using hub: http://127.0.0.1:41234/deadbeef0123456789abcdef01234567"\n'
        'echo "ERR: http://127.0.0.1:41234/deadbeef0123456789abcdef01234567/api/v1/test" >&2\n'
        'echo \'{"ok":true}\'\n'
        'exit "${FAKE_SCION_RC:-0}"\n',
        encoding="utf-8",
    )
    fake_scion.chmod(0o755)
    hub_api_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "AUTH_MODE": "iap-sa",
        "HUB_URL": "http://127.0.0.1:41234/deadbeef0123456789abcdef01234567",
    }
    res_ok = subprocess.run(
        ["bash", "-c", f'set -euo pipefail; source "{hub_api_sh}"; scion list'],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_ok.returncode == 0
    assert "deadbeef0123456789abcdef01234567" not in res_ok.stdout
    assert "deadbeef0123456789abcdef01234567" not in res_ok.stderr
    assert "http://127.0.0.1:41234/[REDACTED]" in res_ok.stdout
    assert "http://127.0.0.1:41234/[REDACTED]/api/v1/test" in res_ok.stderr
    assert '{"ok":true}' in res_ok.stdout

    # Non-zero exit code from scion must still propagate cleanly under set -euo pipefail.
    res_fail = subprocess.run(
        ["bash", "-c", f'set -euo pipefail; source "{hub_api_sh}"; scion list'],
        env={**env, "FAKE_SCION_RC": "42"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_fail.returncode == 42
    assert "deadbeef0123456789abcdef01234567" not in res_fail.stdout
    assert "deadbeef0123456789abcdef01234567" not in res_fail.stderr


@pytest.mark.regression("Q09-F1")
def test_q09_f1_doctor_redacts_loopback_iap_session_prefix_in_nested_scion_doctor_json() -> None:
    """Locks Q09-F1: doctor JSON output redacts loopback IAP session prefixes inside nested scion_doctor payloads."""
    from scripts.lib.doctor import _redact_nested_secrets

    secret_prefix = "a6e7d19338109dfaa2adf8bac1d15147"
    sample = {
        "hub": {
            "endpoint": f"http://127.0.0.1:39633/{secret_prefix}",
            "nested": [f"http://127.0.0.1:39633/{secret_prefix}/api/v1/health"],
        },
        "count": 1,
    }
    redacted = _redact_nested_secrets(sample)
    serialized = json.dumps(redacted)
    assert secret_prefix not in serialized
    assert redacted["hub"]["endpoint"] == "http://127.0.0.1:39633/[REDACTED]"
    assert redacted["hub"]["nested"] == ["http://127.0.0.1:39633/[REDACTED]/api/v1/health"]
    assert redacted["count"] == 1


@pytest.mark.regression("PR-B1B-C01")
@pytest.mark.regression("PR-B1B-C02")
def test_pr_b1b_ensure_iap_sa_admin_role_and_hosted_broker_selection(tmp_path: pathlib.Path) -> None:
    """Locks PR-B1B: Stage 03 pre-write /auth/me promote hint reuse and hostedByThisServer broker selection."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    py_wrap = bin_dir / "python3"
    py_wrap.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    py_wrap.chmod(0o755)
    resp_file = tmp_path / "mock_resp.json"
    code_file = tmp_path / "mock_code.txt"
    post_log = tmp_path / "post.log"
    fake_curl = bin_dir / "curl"
    fake_curl.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
out="" method="GET" data_file="" cfg=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -X) method="$2"; shift 2 ;;
    --data-binary) data_file="${{2#@}}"; shift 2 ;;
    -K) cfg="$2"; shift 2 ;;
    *) shift ;;
  esac
done
if [[ "$method" == "POST" ]]; then
  echo "$(cat "$cfg") :: $(cat "$data_file")" >> "{post_log}"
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
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}", FDE_PYTHON=str(py_wrap))
    expected_viewer = format_hub_admin_promote_hint(SAMPLE_SA, role="viewer")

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
        res = subprocess.run(
            [
                "bash", "-c",
                f'set -euo pipefail; SCRIPT_DIR="{script_dir}"; AUTH_MODE="iap-sa"; '
                f'CANONICAL_HUB_URL="{SAMPLE_HUB}"; HUB_URL="http://127.0.0.1:49999/deadbeef01234567"; '
                f'HUB_ADMIN_SA="{SAMPLE_SA}"; TMP_CLEANUP_FILES=(); source "{hub_api}"; ensure_iap_sa_admin_role',
            ],
            env=env, capture_output=True, text=True, timeout=15,
        )
        assert res.returncode == want_rc, f"code={status_code} payload={payload} stderr={res.stderr}"
        if want_err:
            assert want_err in res.stderr, f"missing {want_err!r} in {res.stderr!r}"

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
                f'set -euo pipefail; SCRIPT_DIR="{script_dir}"; AUTH_MODE="iap-sa"; '
                f'CANONICAL_HUB_URL="{SAMPLE_HUB}"; HUB_URL="http://127.0.0.1:49999/deadbeef01234567"; '
                f'PROJECT_SLUG="{proj_uuid}"; TARGET_REPO="{repo}"; BROKER_ID_OVERRIDE=""; TMP_CLEANUP_FILES=(); '
                f'source "{hub_api}"; '
                f'fetch_all_hub_projects() {{ printf \'[{{"id":"{proj_uuid}","slug":"demo-b1b"}}]\'; }}; '
                f'ensure_remote_hub_project \'{{"slug":"demo-b1b","monorepo":{{"enabled":false}}}}\'',
            ],
            env=env, capture_output=True, text=True, timeout=15,
        )
        assert res_b.returncode == 0, res_b.stderr
        assert expected_broker in post_log.read_text(encoding="utf-8")


@pytest.mark.regression("PR-B1B-R2-01")
def test_pr_b1b_doctor_prebound_loopback_validates_clean_hub_without_resigning() -> None:
    """Locks PR-B1B R2-01: pre-bound cli_hub_url loopback path validates clean_hub without re-minting a JWT."""
    from unittest.mock import patch

    sign_calls: list[object] = []
    with patch("scripts.lib.doctor._default_hub_get") as mock_get, patch(
        "scripts.lib.doctor.mint_iap_sa_jwt", side_effect=lambda *a, **kw: sign_calls.append(a)
    ):
        for pub, want_status in (
            (f"{SAMPLE_HUB}/", "pass"),
            ("https://other.example.run.app", "fail"),
            (None, "warn"),
            ("https://[malformed", "fail"),
        ):
            mock_get.return_value = (200, {"role": "admin", "hubPublicUrl": pub})
            checks = {
                c["name"]: c
                for c in check_hub_token_budgets_readiness(
                    "",
                    f"{SAMPLE_HUB}:443/",
                    run_fn=None,
                    auth_mode="iap-sa",
                    hub_admin_sa=SAMPLE_SA,
                    cli_hub_url="http://127.0.0.1:48201/deadbeef01234567",
                )
            }
            assert checks["post_hub_public_url"]["status"] == want_status, f"pub={pub} got={checks['post_hub_public_url']}"
            if pub == "https://other.example.run.app":
                assert SAMPLE_HUB in checks["post_hub_public_url"]["detail"]
                assert "server.hub.public_url " + SAMPLE_HUB in checks["post_hub_public_url"]["detail"]
    assert sign_calls == []


