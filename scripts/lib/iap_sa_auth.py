"""Headless Cloud Run IAP service-account authentication helpers for Stage 03 and doctor (Issue #53).

Signs short-lived self-signed JWTs via IAM Credentials `signJwt` and optionally runs an
ephemeral loopback-only (`127.0.0.1:0`) reverse forwarder that injects `Proxy-Authorization`
headers for `scion` CLI subprocesses talking to an IAP-protected Hub. Uses Python stdlib only.
"""
from __future__ import annotations

import argparse
import http.client
import http.server
import json
import os
import pathlib
import re
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from typing import Callable

SA_EMAIL_RE = re.compile(r"^[a-z][a-z0-9-]{4,29}@[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com$")
GCLOUD_CFG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
JWT_COMPACT_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
})
SignFn = Callable[[str, dict[str, object], str], str]


def redact_auth_secrets(text: str) -> str:
    """Redacts bearer tokens, compact JWTs, and Google OAuth access tokens from diagnostic text."""
    out = re.sub(r"(?i)(Bearer\s+)[^\s\"']+", r"\1[REDACTED]", text or "")
    out = re.sub(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b", "[REDACTED_JWT]", out)
    out = re.sub(r"\b[y]a29\.[A-Za-z0-9._-]+\b", "[REDACTED_TOKEN]", out)
    return out


def validate_https_hub_url(url: str) -> str:
    """Validates that the Hub endpoint uses strict HTTPS with no whitespace, CR/LF, or embedded credentials."""
    raw = str(url or "")
    if "\r" in raw or "\n" in raw:
        raise ValueError("Hub URL contains CR/LF characters. Provide a single-line https:// URL.")
    clean = raw.strip().rstrip("/")
    if not clean or any(ch.isspace() for ch in clean):
        raise ValueError("Hub URL is empty or contains whitespace. Provide a valid https:// URL.")
    parsed = urllib.parse.urlsplit(clean)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Headless IAP SA auth requires an https:// Hub URL without embedded credentials.")
    return clean


def validate_service_account_email(email: str) -> str:
    """Validates a canonical Google Cloud Service Account email without whitespace or control characters."""
    raw = str(email or "")
    if "\r" in raw or "\n" in raw:
        raise ValueError("Service account email contains CR/LF characters.")
    clean = raw.strip()
    if not SA_EMAIL_RE.fullmatch(clean):
        raise ValueError(
            f"Invalid --hub-admin-sa '{clean}'. Expected <account>@<project>.iam.gserviceaccount.com."
        )
    return clean


def iap_jwt_audience(hub_url: str) -> str:
    """Derives the deterministic wildcard IAP JWT audience claim (`https://<host>/*`) from hub_url."""
    clean = validate_https_hub_url(hub_url)
    parsed = urllib.parse.urlsplit(clean)
    return f"https://{parsed.netloc}/*"


def _sanitize_signed_jwt(raw_jwt: str) -> str:
    """Strips outer whitespace, rejects embedded CR/LF, and validates compact three-part JWT syntax."""
    if "\r" in raw_jwt.strip() or "\n" in raw_jwt.strip():
        raise ValueError("Signed IAP JWT contains embedded CR/LF characters.")
    token = raw_jwt.strip()
    if not JWT_COMPACT_RE.fullmatch(token):
        raise ValueError("IAM Credentials signJwt returned a malformed compact JWT.")
    return token


def _gcloud_sign_jwt(sa_email: str, claims: dict[str, object], gcloud_config: str) -> str:
    """Calls `gcloud iam service-accounts sign-jwt` using 0600 temp files with zero JWT bytes in argv."""
    if gcloud_config and not GCLOUD_CFG_RE.fullmatch(gcloud_config):
        raise ValueError(f"Invalid gcloud configuration name: '{gcloud_config}'.")
    with tempfile.TemporaryDirectory(prefix="scion-iap-jwt-") as tmp_dir:
        os.chmod(tmp_dir, 0o700)
        claims_path = pathlib.Path(tmp_dir) / "claims.json"
        out_path = pathlib.Path(tmp_dir) / "signed.jwt"
        fd = os.open(claims_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(claims, handle, separators=(",", ":"))
        out_fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.close(out_fd)

        cmd = ["gcloud", "iam", "service-accounts", "sign-jwt", f"--iam-account={sa_email}"]
        if gcloud_config:
            cmd.append(f"--configuration={gcloud_config}")
        cmd.extend([str(claims_path), str(out_path)])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if proc.returncode != 0:
            err = redact_auth_secrets((proc.stderr or proc.stdout).strip())[:240]
            raise RuntimeError(f"gcloud iam service-accounts sign-jwt failed (rc={proc.returncode}): {err}")
        return _sanitize_signed_jwt(out_path.read_text(encoding="utf-8"))


def mint_iap_sa_jwt(
    hub_url: str,
    hub_admin_sa: str,
    *,
    ttl_seconds: int = 300,
    gcloud_config: str = "",
    sign_fn: SignFn | None = None,
    now_fn: Callable[[], float] = time.time,
) -> tuple[str, int]:
    """Builds claims and signs a short-lived IAP JWT for hub_admin_sa targeting hub_url."""
    clean_url = validate_https_hub_url(hub_url)
    clean_sa = validate_service_account_email(hub_admin_sa)
    if not (60 <= int(ttl_seconds) <= 3600):
        raise ValueError("ttl_seconds must stay between 60 and 3600 seconds.")
    now_ts = int(now_fn())
    exp_ts = now_ts + int(ttl_seconds)
    claims: dict[str, object] = {
        "iss": clean_sa,
        "sub": clean_sa,
        "aud": iap_jwt_audience(clean_url),
        "iat": now_ts,
        "exp": exp_ts,
    }
    signer = sign_fn or _gcloud_sign_jwt
    token = _sanitize_signed_jwt(signer(clean_sa, claims, gcloud_config))
    return token, exp_ts


class IAPLoopbackProxy:
    """Loopback-only HTTP forwarder that injects fresh IAP Proxy-Authorization JWTs for CLI tools."""

    def __init__(
        self,
        hub_url: str,
        hub_admin_sa: str,
        *,
        ttl_seconds: int = 300,
        gcloud_config: str = "",
        sign_fn: SignFn | None = None,
        ssl_context: ssl.SSLContext | None = None,
        timeout_seconds: int = 60,
        upstream_override_url: str | None = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.hub_url = validate_https_hub_url(hub_url)
        self.hub_admin_sa = validate_service_account_email(hub_admin_sa)
        self.ttl_seconds = int(ttl_seconds)
        self.gcloud_config = gcloud_config
        self.sign_fn = sign_fn
        self.ssl_context = ssl_context or ssl.create_default_context()
        self.timeout_seconds = int(timeout_seconds)
        self.now_fn = now_fn
        # Allow unit tests to redirect socket traffic to a local test server while keeping HTTPS claim checks strict.
        self._connect_target = urllib.parse.urlsplit(upstream_override_url or self.hub_url)
        self._lock = threading.Lock()
        self._cached_jwt = ""
        self._cached_exp = 0
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.local_url = ""

    def get_jwt(self) -> str:
        """Returns a cached signed IAP JWT or mints a fresh one when less than 60 seconds remain."""
        with self._lock:
            now = int(self.now_fn())
            if self._cached_jwt and (self._cached_exp - now) >= 60:
                return self._cached_jwt
            token, exp = mint_iap_sa_jwt(
                self.hub_url,
                self.hub_admin_sa,
                ttl_seconds=self.ttl_seconds,
                gcloud_config=self.gcloud_config,
                sign_fn=self.sign_fn,
                now_fn=self.now_fn,
            )
            self._cached_jwt = token
            self._cached_exp = exp
            return token

    def _build_handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        """Builds a request handler bound to this proxy instance without sharing mutable module globals."""
        proxy = self

        class _ForwardHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                """Suppresses stderr request logging so signed credentials never appear in logs."""
                return

            def _send_plain(self, status: int, text: str) -> None:
                """Writes a minimal plain-text error response with Connection: close."""
                msg = redact_auth_secrets(text).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(msg)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(msg)

            def _forward(self) -> None:
                """Forwards one HTTP request to the upstream IAP endpoint with Proxy-Authorization injected."""
                # Reject absolute-form or protocol-relative paths so the forwarder never acts as an open proxy.
                if not self.path.startswith("/") or self.path.startswith("//"):
                    self._send_plain(400, "Loopback forwarder accepts origin-form paths only.")
                    return
                if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                    self._send_plain(501, "Chunked request bodies are unsupported by the loopback IAP forwarder.")
                    return
                raw_cl = self.headers.get("Content-Length")
                try:
                    content_len = int(raw_cl) if raw_cl is not None else 0
                except ValueError:
                    self._send_plain(400, "Invalid Content-Length header.")
                    return
                if content_len < 0:
                    self._send_plain(400, "Negative Content-Length header.")
                    return
                try:
                    jwt_tok = proxy.get_jwt()
                except Exception as exc:
                    self._send_plain(502, f"IAP JWT signing failed: {exc}")
                    return

                req_body = self.rfile.read(content_len) if content_len > 0 else None
                out_headers: dict[str, str] = {}
                for key, val in self.headers.items():
                    if key.lower() in HOP_BY_HOP_HEADERS:
                        continue
                    out_headers[key] = val
                out_headers["Host"] = proxy._connect_target.netloc
                out_headers["Proxy-Authorization"] = f"Bearer {jwt_tok}"
                out_headers["Connection"] = "close"

                base_path = proxy._connect_target.path.rstrip("/")
                req_path = f"{base_path}{self.path}" if base_path else self.path
                conn: http.client.HTTPConnection | None = None
                try:
                    if proxy._connect_target.scheme == "https":
                        conn = http.client.HTTPSConnection(
                            proxy._connect_target.hostname or "",
                            proxy._connect_target.port or 443,
                            timeout=proxy.timeout_seconds,
                            context=proxy.ssl_context,
                        )
                    else:
                        conn = http.client.HTTPConnection(
                            proxy._connect_target.hostname or "",
                            proxy._connect_target.port or 80,
                            timeout=proxy.timeout_seconds,
                        )
                    conn.request(self.command, req_path, body=req_body, headers=out_headers)
                    resp = conn.getresponse()
                    resp_body = resp.read()
                    self.send_response(resp.status, resp.reason)
                    for key, val in resp.getheaders():
                        low = key.lower()
                        if low in HOP_BY_HOP_HEADERS or low == "content-length":
                            continue
                        self.send_header(key, val)
                    self.send_header("Content-Length", str(len(resp_body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if self.command != "HEAD" and resp_body:
                        self.wfile.write(resp_body)
                except Exception as exc:
                    self._send_plain(502, f"IAP upstream forward error: {exc}")
                finally:
                    if conn is not None:
                        conn.close()

            do_GET = _forward
            do_POST = _forward
            do_PUT = _forward
            do_PATCH = _forward
            do_DELETE = _forward
            do_HEAD = _forward
            do_OPTIONS = _forward

        return _ForwardHandler

    def start(self) -> str:
        """Starts the loopback server on 127.0.0.1:0, eagerly verifies JWT signing, and returns local_url."""
        # Validate signing up front so callers fail fast with an actionable IAM error before starting mutations.
        self.get_jwt()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._build_handler())
        server.daemon_threads = True
        port = int(server.server_address[1])
        self._server = server
        self.local_url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()
        return self.local_url

    def stop(self) -> None:
        """Shuts down the loopback forwarder and clears cached credentials from memory."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        with self._lock:
            self._cached_jwt = ""
            self._cached_exp = 0

    def __enter__(self) -> IAPLoopbackProxy:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()


def _write_0600(path: pathlib.Path, content: str) -> None:
    """Writes sensitive text atomically to a 0600 regular file while refusing symlinks."""
    if path.is_symlink():
        raise ValueError(f"Refusing to write credentials to symlink path: {path}")
    fd, tmp_name = tempfile.mkstemp(prefix=".iap-auth-", dir=str(path.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `sign-jwt` and `proxy` subcommands invoked by Stage 03 scripts."""
    parser = argparse.ArgumentParser(prog="iap_sa_auth.py", description="Headless Cloud Run IAP SA auth helper.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sign = sub.add_parser("sign-jwt", help="Mint one short-lived IAP signed JWT for hub_admin_sa.")
    p_sign.add_argument("--hub", required=True)
    p_sign.add_argument("--sa", required=True)
    p_sign.add_argument("--ttl", type=int, default=300)
    p_sign.add_argument("--gcloud-config", default="")
    p_sign.add_argument("--out", required=True, type=pathlib.Path)

    p_proxy = sub.add_parser("proxy", help="Run an ephemeral 127.0.0.1:0 loopback forwarder injecting IAP JWTs.")
    p_proxy.add_argument("--hub", required=True)
    p_proxy.add_argument("--sa", required=True)
    p_proxy.add_argument("--ttl", type=int, default=300)
    p_proxy.add_argument("--gcloud-config", default="")
    p_proxy.add_argument("--ready-file", required=True, type=pathlib.Path)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "sign-jwt":
            token, exp = mint_iap_sa_jwt(
                args.hub,
                args.sa,
                ttl_seconds=args.ttl,
                gcloud_config=args.gcloud_config,
            )
            _write_0600(args.out, token + "\n")
            print(exp)
            return 0

        if args.cmd == "proxy":
            stop_evt = threading.Event()

            def _handle_signal(_signum: int, _frame: object) -> None:
                stop_evt.set()

            signal.signal(signal.SIGTERM, _handle_signal)
            signal.signal(signal.SIGINT, _handle_signal)
            with IAPLoopbackProxy(
                args.hub,
                args.sa,
                ttl_seconds=args.ttl,
                gcloud_config=args.gcloud_config,
            ) as proxy:
                _write_0600(args.ready_file, proxy.local_url + "\n")
                while not stop_evt.wait(timeout=0.5):
                    continue
            return 0
    except Exception as exc:
        print(f"ERROR: {redact_auth_secrets(str(exc))}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
