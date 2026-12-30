"""Headless Cloud Run IAP service-account authentication helpers for Stage 03 and doctor (Issue #53).

Signs short-lived self-signed JWTs via IAM Credentials `signJwt` and optionally runs an
ephemeral loopback-only (`127.0.0.1:0`) reverse forwarder that injects `Proxy-Authorization`
headers for `scion` CLI subprocesses talking to an IAP-protected Hub. Hardened against
CSRF, DNS rebinding, local cross-UID snooping, orphan processes, and framing smuggling.
Uses Python stdlib only.
"""
from __future__ import annotations

import argparse
import ctypes
import hmac
import http.client
import http.server
import ipaddress
import json
import os
import pathlib
import re
import secrets
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
from typing import Callable

SA_EMAIL_RE = re.compile(r"^[a-z][a-z0-9-]{4,29}@[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com$")
GCLOUD_CFG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
JWT_COMPACT_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
STRICT_UINT_RE = re.compile(r"^[0-9]+$")
MAX_BODY_BYTES = 64 * 1024 * 1024  # 64 MiB defensive cap against local OOM/DoS (ADV-L2).
DEFAULT_MAX_LIFETIME_SECONDS = 14400  # 4 hours ceiling for long Stage 03 builds and orphan safety (ADV-M1, ADV-R3).
PR_SET_PDEATHSIG = 1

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
# Browser-originated headers rejected on loopback requests to defeat CSRF (ADV-H1).
BROWSER_CSRF_HEADERS = frozenset({
    "origin",
    "referer",
    "sec-fetch-site",
    "sec-fetch-mode",
    "sec-fetch-dest",
})
# Inbound auth/identity headers stripped so local callers never spoof upstream credentials (ADV-H1, ADV-L3).
STRIP_INBOUND_HEADERS = frozenset({
    "authorization",
    "cookie",
    "content-length",
    "accept-encoding",
})
# Upstream response headers emitted automatically by BaseHTTPRequestHandler (ADV-L4).
SKIP_RESPONSE_HEADERS = frozenset({
    "server",
    "date",
    "content-length",
})
SignFn = Callable[[str, dict[str, object], str], str]


def redact_auth_secrets(text: str) -> str:
    """Redacts bearer tokens, compact JWTs, OAuth tokens, and loopback session paths (Q05-F2, B-12)."""
    out = re.sub(r"(?i)(Bearer\s+)[^\s\"']+", r"\1[REDACTED]", text or "")
    out = re.sub(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b", "[REDACTED_JWT]", out)
    out = re.sub(r"\b[y]a29\.[A-Za-z0-9._-]+\b", "[REDACTED_TOKEN]", out)
    out = re.sub(r"(http://(?:127\.0\.0\.1|localhost):\d+)/[0-9a-fA-F]{16,}", r"\1/[REDACTED]", out)
    return out


_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*$")


def format_hub_admin_promote_hint(sa_email: str, role: str = "") -> str:
    """Formats the canonical Scion v0.5.0 hub_admin SA promotion hint shared by doctor and Stage 03."""
    clean_sa = re.sub(r"[\x00-\x1f\x7f\"'`$\\]", "", str(sa_email or "").strip()) or "<HUB_ADMIN_SA>"
    clean_role = re.sub(r"[^a-zA-Z0-9_.-]", "?", str(role or "").strip())[:40]
    prefix = f"Headless IAP SA authenticated as role='{clean_role}', expected 'admin'. " if clean_role else ""
    return (
        f"{prefix}In Scion v0.5.0, server.hub.admin_emails admits service accounts with default_user_role "
        "and does not auto-promote them. "
        "After backing up an existing Hub, run on the Hub VM: "
        f'sudo -u scion -H /opt/scion/current/scion admin promote --email "{clean_sa}" --config /home/scion/.scion/settings.yaml. '
        "Wait up to 60 s for the Hub identity cache to expire (or restart scion-hub.service) before retrying."
    )


def validate_https_hub_url(url: str, *, allow_path: bool = False) -> str:
    """Validates strict HTTPS Hub origin (optional path only for audience extraction) without controls or secrets."""
    raw = str(url or "")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or unicodedata.category(ch).startswith("C") for ch in raw):
        raise ValueError("Hub URL contains control characters. Provide a single-line https:// URL.")
    stripped = raw.strip()
    if not stripped or any(ch.isspace() for ch in stripped):
        raise ValueError("Hub URL is empty or contains whitespace. Provide a valid https:// URL.")
    if "?" in stripped or "#" in stripped:
        raise ValueError("Hub URL must not contain query parameters or fragments.")
    clean = stripped.rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(clean)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Hub URL is malformed. Provide a valid https:// origin.") from exc
    if parsed.scheme != "https" or not parsed.hostname or "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError("Headless IAP SA auth requires an https:// Hub URL without embedded credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("Hub URL must not contain query parameters or fragments.")
    if parsed.netloc.endswith(":"):
        raise ValueError("Hub URL contains an empty port.")
    host_raw = parsed.hostname.lower()
    if ":" in host_raw:
        if "%" in host_raw:
            raise ValueError("Hub URL IPv6 literal must not include a zone identifier.")
        try:
            ipaddress.ip_address(host_raw)
        except ValueError as exc:
            raise ValueError("Hub URL contains an invalid IPv6 host literal.") from exc
        host = f"[{host_raw}]"
    else:
        if not _HOSTNAME_RE.fullmatch(host_raw):
            raise ValueError("Hub URL contains an invalid hostname.")
        host = host_raw
    if port is not None:
        port_text = parsed.netloc.rsplit(":", 1)[1]
        if port_text.startswith("0") or not (1 <= port <= 65535):
            raise ValueError("Hub URL port must be an integer between 1 and 65535.")
    # Normalize explicit default :443 port out of netloc so IAP aud and curl paths stay canonical (ADV-L11).
    norm_netloc = f"{host}:{port}" if (port is not None and port != 443) else host
    norm_path = parsed.path.rstrip("/")
    if not allow_path and norm_path:
        raise ValueError("Headless IAP SA auth requires an origin-only https:// Hub URL without a path.")
    return f"https://{norm_netloc}{norm_path}"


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
    clean = validate_https_hub_url(hub_url, allow_path=True)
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


def _is_hub_local_transfer_url(raw_url: str, allowed_hosts: set[str]) -> urllib.parse.SplitResult | None:
    """Returns parsed URL when raw_url is a Hub-hosted /api/v1/ transfer URL that must route via the loopback proxy (Q07-F4)."""
    if not isinstance(raw_url, str) or not raw_url:
        return None
    parsed = urllib.parse.urlsplit(raw_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if not parsed.path.startswith("/api/v1/"):
        return None
    host = parsed.hostname.lower()
    if host in allowed_hosts or host == "localhost" or host.endswith(".internal"):
        return parsed
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if ip.is_private or ip.is_loopback or ip.is_link_local:
        return parsed
    return None


def _rewrite_hub_transfer_urls(body: bytes, local_url: str, allowed_hosts: set[str]) -> bytes:
    """Rewrites Hub-hosted uploadUrls, downloadUrls, manifestUrl, and files[] URLs in JSON responses to route through the authenticated loopback proxy (Q07-F4, Q07-F6)."""
    if not body or b"/api/v1/" not in body:
        return body
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return body
    changed = False

    def _rewrite_one(val: object) -> object:
        nonlocal changed
        if not isinstance(val, str):
            return val
        parsed = _is_hub_local_transfer_url(val, allowed_hosts)
        if parsed is None:
            return val
        changed = True
        rewritten = f"{local_url}{parsed.path}"
        return f"{rewritten}?{parsed.query}" if parsed.query else rewritten

    def _walk(node: object) -> None:
        if isinstance(node, dict):
            for key, val in list(node.items()):
                if key in ("uploadUrl", "downloadUrl", "manifestUrl") and isinstance(val, str):
                    node[key] = _rewrite_one(val)
                elif key in ("uploadUrls", "downloadUrls", "files") and isinstance(val, list):
                    for item in val:
                        if isinstance(item, dict) and isinstance(item.get("url"), str):
                            item["url"] = _rewrite_one(item["url"])
                        else:
                            _walk(item)
                else:
                    _walk(val)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(payload)
    if not changed:
        return body
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _lookup_linux_loopback_peer_uid(client_port: int, server_port: int) -> int | None:
    """Returns the owning UID of a 127.0.0.1 TCP client socket from `/proc/net/tcp`, or None if unavailable."""
    proc_tcp = pathlib.Path("/proc/net/tcp")
    if not proc_tcp.is_file():
        return None
    # On little-endian Linux, 127.0.0.1 encodes as 0100007F; also accept big-endian 7F000001.
    loop_ips = ("0100007F", "7F000001")
    c_hex = f"{client_port:04X}"
    s_hex = f"{server_port:04X}"
    try:
        for line in proc_tcp.read_text(encoding="utf-8").splitlines()[1:]:
            cols = line.split()
            if len(cols) < 8:
                continue
            local_ip, local_port = cols[1].split(":", 1)
            rem_ip, rem_port = cols[2].split(":", 1)
            if local_ip in loop_ips and rem_ip in loop_ips and local_port == c_hex and rem_port == s_hex:
                return int(cols[7])
    except (OSError, ValueError):
        return None
    return None


def _install_linux_pdeathsig() -> None:
    """Requests SIGTERM from the Linux kernel when the spawning parent process dies (ADV-M1)."""
    if not sys.platform.startswith("linux"):
        return
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
    except OSError:
        return


def _parent_is_alive(expected_parent_pid: int | None) -> bool:
    """Returns False when the parent process has exited or reparented the proxy process (ADV-M1)."""
    if expected_parent_pid is None or expected_parent_pid <= 0:
        return True
    if os.getppid() != expected_parent_pid:
        return False
    try:
        os.kill(expected_parent_pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class IAPLoopbackProxy:
    """Loopback-only HTTP forwarder injecting fresh IAP Proxy-Authorization JWTs for CLI tools.

    Enforces four local security controls (ADV-H1, ADV-M1):
    1. Per-session 128-bit random URL path prefix verified in constant time.
    2. Strict `Host` allowlist (`127.0.0.1:<port>` or `localhost:<port>`) blocking DNS rebinding.
    3. Rejection of browser CSRF headers (`Origin`, `Referer`, `Sec-Fetch-*`) and stripping of
       inbound `Authorization`, `Cookie`, and `X-Goog-*` headers.
    4. Linux `/proc/net/tcp` peer UID check matching `os.getuid()` plus a hard lifetime ceiling.
    """

    def __init__(
        self,
        hub_url: str,
        hub_admin_sa: str,
        *,
        ttl_seconds: int = 300,
        max_lifetime_seconds: int = DEFAULT_MAX_LIFETIME_SECONDS,
        gcloud_config: str = "",
        sign_fn: SignFn | None = None,
        ssl_context: ssl.SSLContext | None = None,
        timeout_seconds: int = 60,
        upstream_override_url: str | None = None,
        now_fn: Callable[[], float] = time.time,
        enforce_peer_uid: bool = True,
    ) -> None:
        self.hub_url = validate_https_hub_url(hub_url)
        self.hub_admin_sa = validate_service_account_email(hub_admin_sa)
        self.ttl_seconds = int(ttl_seconds)
        if not (60 <= int(max_lifetime_seconds) <= 14400):
            raise ValueError("max_lifetime_seconds must stay between 60 and 14400 seconds.")
        self.max_lifetime_seconds = int(max_lifetime_seconds)
        self.gcloud_config = gcloud_config
        self.sign_fn = sign_fn
        self.ssl_context = ssl_context or ssl.create_default_context()
        self.timeout_seconds = int(timeout_seconds)
        self.now_fn = now_fn
        self.enforce_peer_uid = enforce_peer_uid
        self._owner_uid = os.getuid() if hasattr(os, "getuid") else None
        self._session_token = secrets.token_hex(16)
        self._started_at = int(self.now_fn())
        self._deadline_ts = self._started_at + self.max_lifetime_seconds
        # Allow unit tests to redirect socket traffic to a local test server while keeping HTTPS claim checks strict.
        self._connect_target = urllib.parse.urlsplit(upstream_override_url or self.hub_url)
        self._lock = threading.Lock()
        self._cached_jwt = ""
        self._cached_exp = 0
        self._port = 0
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.local_url = ""

    def is_expired(self) -> bool:
        """Returns True once this ephemeral forwarder has exceeded its hard lifetime ceiling."""
        return int(self.now_fn()) >= self._deadline_ts

    def get_jwt(self) -> str:
        """Returns a cached signed IAP JWT or mints a fresh one before expiry while within max lifetime."""
        with self._lock:
            now = int(self.now_fn())
            if now >= self._deadline_ts:
                self._cached_jwt = ""
                self._cached_exp = 0
                raise RuntimeError("Headless IAP loopback forwarder exceeded its maximum session lifetime.")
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
        """Builds a hardened request handler bound to this proxy instance without shared globals."""
        proxy = self

        class _ForwardHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            # Bound idle/slowloris local sockets to 30 seconds (ADV-L2).
            timeout = 30

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                """Suppresses stderr request logging so signed credentials and session tokens never log."""
                return

            def _send_plain(self, status: int, text: str) -> None:
                """Writes a minimal plain-text error response with Connection: close."""
                msg = redact_auth_secrets(text).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(msg)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(msg)

            def _strip_session_prefix(self, raw_path: str) -> str | None:
                """Validates and strips the per-session random URL path prefix in constant time (ADV-H1)."""
                expected_prefix = f"/{proxy._session_token}"
                if not raw_path.startswith("/"):
                    return None
                candidate = raw_path[: len(expected_prefix)]
                # Compare UTF-8 bytes so non-ASCII request paths fail closed instead of raising TypeError (D-8).
                if not hmac.compare_digest(
                    candidate.encode("utf-8", errors="surrogateescape"),
                    expected_prefix.encode("ascii"),
                ):
                    return None
                rest = raw_path[len(expected_prefix) :]
                if rest == "":
                    return "/"
                if rest.startswith("/") and not rest.startswith("//"):
                    return rest
                return None

            def _forward(self) -> None:
                """Validates local caller invariants and forwards one HTTP request with IAP JWT injected."""
                # 1. Enforce hard lifetime cap so orphaned forwarders never mint indefinitely (ADV-M1).
                if proxy.is_expired():
                    self._send_plain(410, "Loopback IAP forwarder session expired.")
                    return

                # 2. Enforce strict Host allowlist to defeat DNS rebinding (ADV-H1).
                req_host = (self.headers.get("Host") or "").strip().lower()
                allowed_hosts = {f"127.0.0.1:{proxy._port}", f"localhost:{proxy._port}"}
                if req_host not in allowed_hosts:
                    self._send_plain(421, "Loopback forwarder rejects non-loopback Host headers.")
                    return

                # 3. Reject browser-originated CSRF headers unconditionally (ADV-H1).
                for hdr in BROWSER_CSRF_HEADERS:
                    if self.headers.get(hdr) is not None:
                        self._send_plain(403, f"Loopback forwarder rejects browser header '{hdr}'.")
                        return

                # 4. Enforce Linux peer UID isolation when /proc/net/tcp reports the socket owner (ADV-H1).
                if proxy.enforce_peer_uid and proxy._owner_uid is not None:
                    peer_port = int(self.client_address[1])
                    peer_uid = _lookup_linux_loopback_peer_uid(peer_port, proxy._port)
                    if peer_uid is not None and peer_uid != proxy._owner_uid:
                        self._send_plain(403, "Loopback forwarder rejects connections from other local UIDs.")
                        return

                # 5. Reject absolute-form / open-proxy paths and verify per-session URL prefix (ADV-H1).
                if not self.path.startswith("/") or self.path.startswith("//"):
                    self._send_plain(400, "Loopback forwarder accepts origin-form paths only.")
                    return
                upstream_rel_path = self._strip_session_prefix(self.path)
                if upstream_rel_path is None:
                    self._send_plain(403, "Missing or invalid loopback forwarder session token.")
                    return

                # 6. Validate framing strictly: reject chunked, duplicate/malformed Content-Length, and >64 MiB (ADV-L1, L2).
                if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                    self._send_plain(501, "Chunked request bodies are unsupported by the loopback IAP forwarder.")
                    return
                cl_values = self.headers.get_all("Content-Length") or []
                if len(cl_values) > 1:
                    self._send_plain(400, "Duplicate Content-Length headers rejected.")
                    return
                content_len = 0
                if len(cl_values) == 1:
                    raw_cl = cl_values[0].strip()
                    if not STRICT_UINT_RE.fullmatch(raw_cl):
                        self._send_plain(400, "Malformed Content-Length header.")
                        return
                    content_len = int(raw_cl)
                if content_len > MAX_BODY_BYTES:
                    self._send_plain(413, f"Request body exceeds {MAX_BODY_BYTES} byte limit.")
                    return

                try:
                    jwt_tok = proxy.get_jwt()
                except Exception as exc:
                    self._send_plain(502, f"IAP JWT signing failed: {exc}")
                    return

                req_body = self.rfile.read(content_len) if content_len > 0 else None
                base_path = proxy._connect_target.path.rstrip("/")
                req_path = f"{base_path}{upstream_rel_path}" if base_path else upstream_rel_path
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
                    # Emit headers via putheader so repeated non-auth headers survive without collapsing (ADV-L3).
                    conn.putrequest(self.command, req_path, skip_host=True, skip_accept_encoding=True)
                    conn.putheader("Host", proxy._connect_target.netloc)
                    conn.putheader("Proxy-Authorization", f"Bearer {jwt_tok}")
                    conn.putheader("Accept-Encoding", "identity")
                    conn.putheader("Connection", "close")
                    if req_body is not None:
                        conn.putheader("Content-Length", str(len(req_body)))
                    elif self.command in ("POST", "PUT", "PATCH"):
                        # Google Frontend (Cloud Run) returns HTTP 411 Length Required on empty POST/PUT/PATCH without Content-Length: 0 (Q07-F5).
                        conn.putheader("Content-Length", "0")
                    for key, val in self.headers.items():
                        low = key.lower()
                        if low in HOP_BY_HOP_HEADERS or low in STRIP_INBOUND_HEADERS or low.startswith("x-goog-"):
                            continue
                        conn.putheader(key, val)
                    conn.endheaders(req_body)

                    resp = conn.getresponse()
                    no_body_status = (100 <= resp.status < 200) or resp.status in (204, 304)
                    if self.command == "HEAD" or no_body_status:
                        resp_body = b""
                    else:
                        # Cap upstream response reads to MAX_BODY_BYTES so a runaway Hub cannot exhaust memory (D-8).
                        resp_body = resp.read(MAX_BODY_BYTES + 1)
                        if len(resp_body) > MAX_BODY_BYTES:
                            self._send_plain(502, f"Upstream response exceeded {MAX_BODY_BYTES} byte limit.")
                            return
                    upstream_cl = resp.getheader("Content-Length")
                    resp_ct = (resp.getheader("Content-Type") or "").lower()
                    if (
                        200 <= resp.status < 300
                        and resp_body
                        and "application/json" in resp_ct
                        and self.command != "HEAD"
                    ):
                        hub_hosts = {
                            h.lower()
                            for h in (
                                proxy._connect_target.hostname,
                                urllib.parse.urlsplit(proxy.hub_url).hostname,
                            )
                            if h
                        }
                        resp_body = _rewrite_hub_transfer_urls(resp_body, proxy.local_url, hub_hosts)

                    self.send_response(resp.status, resp.reason)
                    for key, val in resp.getheaders():
                        low = key.lower()
                        if low in HOP_BY_HOP_HEADERS or low in SKIP_RESPONSE_HEADERS:
                            continue
                        self.send_header(key, val)
                    # Preserve RFC 9110 framing for 1xx/204/304 and HEAD responses (ADV-L4).
                    if self.command == "HEAD":
                        if upstream_cl is not None:
                            self.send_header("Content-Length", upstream_cl)
                    elif not no_body_status:
                        self.send_header("Content-Length", str(len(resp_body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if self.command != "HEAD" and not no_body_status and resp_body:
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
        self._port = port
        self._server = server
        self.local_url = f"http://127.0.0.1:{port}/{self._session_token}"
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
    """CLI entrypoint for the ephemeral `proxy` loopback forwarder invoked by Stage 03 (P-2)."""
    parser = argparse.ArgumentParser(prog="iap_sa_auth.py", description="Headless Cloud Run IAP SA auth forwarder.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_proxy = sub.add_parser("proxy", help="Run an ephemeral 127.0.0.1:0 loopback forwarder injecting IAP JWTs.")
    p_proxy.add_argument("--hub", required=True)
    p_proxy.add_argument("--sa", required=True)
    p_proxy.add_argument("--ttl", type=int, default=300)
    p_proxy.add_argument("--max-lifetime", type=int, default=DEFAULT_MAX_LIFETIME_SECONDS)
    p_proxy.add_argument("--parent-pid", type=int, default=0)
    p_proxy.add_argument("--gcloud-config", default="")
    p_proxy.add_argument("--ready-file", required=True, type=pathlib.Path)

    p_hint = sub.add_parser("promote-hint", help="Print the canonical Scion v0.5.0 hub_admin SA promotion hint.")
    p_hint.add_argument("--sa", default="")
    p_hint.add_argument("--role", default="")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "promote-hint":
            print(format_hub_admin_promote_hint(args.sa, role=args.role))
            return 0
        if args.cmd == "proxy":
            stop_evt = threading.Event()
            parent_pid = int(args.parent_pid) if int(args.parent_pid) > 0 else None

            def _handle_signal(_signum: int, _frame: object) -> None:
                stop_evt.set()

            signal.signal(signal.SIGTERM, _handle_signal)
            signal.signal(signal.SIGINT, _handle_signal)
            if parent_pid is not None:
                _install_linux_pdeathsig()
                if not _parent_is_alive(parent_pid):
                    return 0

            with IAPLoopbackProxy(
                args.hub,
                args.sa,
                ttl_seconds=args.ttl,
                max_lifetime_seconds=args.max_lifetime,
                gcloud_config=args.gcloud_config,
            ) as proxy:
                _write_0600(args.ready_file, proxy.local_url + "\n")
                while not stop_evt.wait(timeout=0.25):
                    if proxy.is_expired() or not _parent_is_alive(parent_pid):
                        break
            return 0
    except Exception as exc:
        print(f"ERROR: {redact_auth_secrets(str(exc))}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
