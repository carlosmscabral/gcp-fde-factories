"""Regression tests for headless Stage 03 and doctor Cloud Run IAP SA auth (Issue #53).

Verifies strict HTTPS and SA email validation, CR/LF rejection, secret redaction (Q05-F2),
deterministic `signJwt` claims (`aud: https://<host>/*`), ephemeral loopback forwarder header
injection and open-proxy guards, Stage 03 bash `--auth-mode iap-sa` curl `-K` hygiene and
canonical `https://` settings persistence, `fde-factory doctor` producer-to-consumer parity,
and Stage 01/02 Terraform IAP SA wiring.
"""
from __future__ import annotations

import http.client
import http.server
import json
import os
import pathlib
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest
import yaml

from scripts.lib.doctor import run_doctor
from scripts.lib.doctor_hub_budgets import check_hub_token_budgets_readiness
from scripts.lib.iap_sa_auth import (
    IAPLoopbackProxy,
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


@pytest.mark.regression("ISSUE-53")
def test_iap_sa_validators_claims_and_secret_redaction(tmp_path: pathlib.Path) -> None:
    """Locks strict HTTPS/SA validation, CR/LF rejection, `https://<host>/*` aud, and Q05-F2 redaction."""
    assert validate_https_hub_url(f" {SAMPLE_HUB}/ ") == SAMPLE_HUB
    assert iap_jwt_audience(f"{SAMPLE_HUB}/api/v1") == f"{SAMPLE_HUB}/*"
    assert validate_service_account_email(f" {SAMPLE_SA} ") == SAMPLE_SA

    for bad_url in (
        "http://127.0.0.1:8080",
        "http://hub.example.run.app",
        f"{SAMPLE_HUB}\nX-Evil: 1",
        "https://user:pass@hub.example.run.app",
        "https://hub.example.run.app with space",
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
def test_iap_loopback_proxy_injects_header_refreshes_and_blocks_open_proxy() -> None:
    """Tests IAPLoopbackProxy header injection, client header stripping, JWT refresh, and open-proxy rejection."""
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
                "x_custom": self.headers.get("X-Client-Header"),
                "body": body,
            })
            payload = json.dumps({"ok": True, "path": self.path}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = _handle
        do_POST = _handle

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
            sign_fn=_sign,
            now_fn=lambda: clock["now"],
            upstream_override_url=f"http://127.0.0.1:{up_port}",
        ) as proxy:
            assert proxy.local_url.startswith("http://127.0.0.1:")
            assert mint_count["n"] == 1

            # Client-supplied Proxy-Authorization must be overwritten with the fresh signed IAP JWT.
            req1 = urllib.request.Request(
                f"{proxy.local_url}/api/v1/projects",
                headers={"Proxy-Authorization": "Bearer forged", "X-Client-Header": "kept"},
                method="POST",
                data=b'{"name":"demo"}',
            )
            with urllib.request.urlopen(req1, timeout=10) as resp1:
                assert resp1.status == 200
                assert json.loads(resp1.read().decode("utf-8"))["path"] == "/api/v1/projects"
            assert received[-1]["proxy_auth"] == f"Bearer {SYNTH_JWT_1}"
            assert received[-1]["x_custom"] == "kept"
            assert received[-1]["body"] == '{"name":"demo"}'
            assert mint_count["n"] == 1

            # Advance clock inside the <60s refresh window and verify automatic JWT rotation.
            clock["now"] = 1700000250.0
            with urllib.request.urlopen(f"{proxy.local_url}/api/v1/admin/limits", timeout=10) as resp2:
                assert resp2.status == 200
            assert mint_count["n"] == 2
            assert received[-1]["proxy_auth"] == f"Bearer {SYNTH_JWT_2}"

            # Open-proxy / absolute-URI and protocol-relative path probes must return HTTP 400 and never reach upstream.
            host, port_str = proxy.local_url.removeprefix("http://").split(":")
            before_count = len(received)
            conn = http.client.HTTPConnection(host, int(port_str), timeout=5)
            conn.request("GET", "http://evil.example/steal")
            bad_resp = conn.getresponse()
            assert bad_resp.status == 400
            conn.close()
            assert len(received) == before_count
    finally:
        upstream.shutdown()
        upstream.server_close()
        up_thread.join(timeout=5)


@pytest.mark.regression("ISSUE-53")
def test_stage03_iap_sa_bash_fail_closed_curl_k_and_canonical_settings(tmp_path: pathlib.Path) -> None:
    """Tests bootstrap-hub-project.sh `--auth-mode iap-sa` fail-closed guards, 0600 curl -K, and canonical HTTPS linking."""
    # Stage an isolated bin directory with a portable Python wrapper (no REPO_ROOT/.venv assumption).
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
  out_file="${{@: -1}}"
  printf '%s\\n' "{SYNTH_JWT_1}" > "$out_file"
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

    # 1. Invalid --auth-mode fails closed with exit code 2.
    r_bad_mode = subprocess.run(
        ["bash", str(boot), "preflight", "--kit", str(kit_dir), "--hub", SAMPLE_HUB, "--auth-mode", "magic"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert r_bad_mode.returncode == 2
    assert "Invalid --auth-mode" in r_bad_mode.stderr

    # 2. Plaintext http:// under --auth-mode iap-sa fails closed without invoking gcloud sign-jwt.
    r_http = subprocess.run(
        [
            "bash",
            str(boot),
            "preflight",
            "--kit",
            str(kit_dir),
            "--hub",
            "http://127.0.0.1:8080",
            "--auth-mode",
            "iap-sa",
            "--hub-admin-sa",
            SAMPLE_SA,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert r_http.returncode != 0
    assert "requires an https:// Hub URL" in r_http.stderr
    assert not gcloud_log.exists()

    # 3. Direct library check: resolve_iap_hub_admin_sa from stage02-outputs, 0600 curl -K header, and canonical URL in .scion/settings.yaml.
    stage02_json = tmp_path / "stage02-outputs.json"
    stage02_json.write_text(json.dumps({"hub_admin_sa_email": {"value": SAMPLE_SA}}), encoding="utf-8")
    curl_argv_log = tmp_path / "curl.argv"
    curl_cfg_log = tmp_path / "curl.cfg"
    fake_curl = bin_dir / "curl"
    fake_curl.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{curl_argv_log}"
out=""
cfg=""
url=""
method="GET"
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
elif [[ "$url" == */providers ]]; then
  printf '%s' '{{"ok":true}}' > "$out"
  printf '200'
else
  printf '%s' '{{}}' > "$out"
  printf '200'
fi
""",
        encoding="utf-8",
    )
    fake_curl.chmod(fake_curl.stat().st_mode | stat.S_IXUSR)

    repo = tmp_path / "repo"
    repo.mkdir()
    hub_api = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
    script_dir = REPO_ROOT / "deploy" / "03-hub-bootstrap"
    snippet = f"""
set -euo pipefail
SCRIPT_DIR="{script_dir}"
AUTH_MODE="iap-sa"
HUB_URL="http://127.0.0.1:49999"
CANONICAL_HUB_URL="{SAMPLE_HUB}"
STAGE02_OUTPUTS_JSON="{stage02_json}"
LANDING_ZONE_JSON=""
HUB_ADMIN_SA=""
GCLOUD_CONFIG=""
PROJECT_SLUG=""
TARGET_REPO="{repo}"
BROKER_ID_OVERRIDE=""
TMP_CLEANUP_DIRS=()
IAP_JWT_CACHE_FILE=""
source "{hub_api}"
trap 'for d in "${{TMP_CLEANUP_DIRS[@]:-}}"; do [[ -n "$d" && -d "$d" ]] && rm -rf "$d"; done' EXIT
ensure_remote_hub_project '{{"slug":"demo-iap","monorepo":{{"enabled":false}}}}'
"""
    r_link = subprocess.run(["bash", "-c", snippet], env=env, capture_output=True, text=True, timeout=20)
    assert r_link.returncode == 0, r_link.stderr
    assert SYNTH_JWT_1 not in curl_argv_log.read_text(encoding="utf-8")
    assert f'header = "Proxy-Authorization: Bearer {SYNTH_JWT_1}"' in curl_cfg_log.read_text(encoding="utf-8")
    settings_data = yaml.safe_load((repo / ".scion" / "settings.yaml").read_text(encoding="utf-8"))
    # Settings must record canonical https:// IAP URL, NEVER the ephemeral loopback proxy URL.
    assert settings_data["hub"]["endpoint"] == SAMPLE_HUB
    assert settings_data["hub"]["project_id"] == "11111111-aaaa-4bbb-8ccc-555555555555"


@pytest.mark.regression("ISSUE-53")
def test_doctor_post_hub_iap_sa_auth_parity_and_terraform_invariants(tmp_path: pathlib.Path) -> None:
    """Locks doctor `--auth-mode iap-sa` checks and Stage 01/02 Terraform IAP SA wiring."""
    seen_headers: list[dict[str, str]] = []
    fake_scion = create_fake_scion(tmp_path / "bin", version="v0.4.0")

    def _run_ok(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[-1] == "version":
            return 0, "scion v0.4.0", ""
        if "experiments" in cmd:
            return 0, json.dumps([
                {"key": "tokenomics.usage_ledger", "enabled": True},
                {"key": "tokenomics.token_budgets", "enabled": True},
            ]), ""
        if "doctor" in cmd:
            return 0, json.dumps({"formatVersion": 2, "status": "pass"}), ""
        return 0, "", ""

    def _http_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        assert url == f"{SAMPLE_HUB}/api/v1/admin/limits"
        seen_headers.append(dict(headers))
        return 200, {"items": [{"name": "llm_tokens_per_project_day"}, {"name": "llm_tokens_per_project_month"}]}

    checks = check_hub_token_budgets_readiness(
        str(fake_scion),
        SAMPLE_HUB,
        profile={"limits": {"token_budgets": {"project_daily_tokens": 25_000_000}}},
        run_fn=_run_ok,
        http_get_fn=_http_get,
        auth_mode="iap-sa",
        hub_admin_sa=SAMPLE_SA,
        sign_fn=lambda *_a: SYNTH_JWT_1,
    )
    by_name = {c["name"]: c for c in checks}
    assert by_name["post_hub_iap_sa_auth"]["status"] == "pass"
    assert by_name["post_hub_token_budget_experiments"]["status"] == "pass"
    assert by_name["post_hub_token_budget_limits"]["status"] == "pass"
    assert seen_headers == [{"Proxy-Authorization": f"Bearer {SYNTH_JWT_1}", "Accept": "application/json"}]

    # Fail closed in run_doctor when --auth-mode iap-sa is paired with plaintext http://.
    lz_path = tmp_path / "lz.json"
    lz_path.write_text(
        json.dumps({
            "hub_project_id": {"value": "ephem-hub-01"},
            "inference_project_id": {"value": "ephem-hub-01"},
            "sandbox_project_id": {"value": "ephem-hub-01"},
            "name_prefix": {"value": "fac-01"},
            "hub_admin_sa_email": {"value": SAMPLE_SA},
        }),
        encoding="utf-8",
    )
    prof_path = tmp_path / "prof.yaml"
    prof_path.write_text("schema_version: '2'\nslug: demo-iap\npack: generic\nmode: ci-only\ndeploy_target: none\n", encoding="utf-8")
    rep_bad = run_doctor(
        REPO_ROOT,
        mode="catalog",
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

    # Stage 01 & Stage 02 Terraform structural invariants for Issue #53.
    lz_tf = strip_hcl_comments(load_tf_tree(REPO_ROOT / "deploy" / "01-landing-zone", "*.tf"))
    assert 'resource "google_service_account" "hub_admin"' in lz_tf
    assert 'resource "google_service_account_iam_member" "operator_hub_admin_sign_jwt"' in lz_tf
    assert 'resource "google_service_account_iam_member" "hub_admin_self_sign_jwt"' in lz_tf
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
