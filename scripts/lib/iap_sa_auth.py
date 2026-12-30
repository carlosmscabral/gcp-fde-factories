"""Stateless Cloud Run IAP service-account JWT minter for Stage 03 and doctor (Issue #53, WK-009).

Mints short-lived self-signed JWTs via `gcloud auth print-access-token` and IAM Credentials
`:signJwt` without writing tokens or claims to disk. Invoked directly by absolute path from
Release Kits via `SCION_TRANSPORT_TOKEN_CMD`, so this module uses Python stdlib only.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import re
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

SA_EMAIL_RE = re.compile(r"^[a-z][a-z0-9-]{4,29}@[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com$")
_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*$")
GCLOUD_CFG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
JWT_COMPACT_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
QUOTA_PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")

DEFAULT_TTL_SECONDS = 600
REFRESH_MARGIN_SECONDS = 120
# Stay under Scion transportauth cmdsource's 15-second command execution timeout.
SIGN_TIMEOUT_SECONDS = 12
_MAX_SIGN_JWT_RESPONSE_BYTES = 65536
SIGN_JWT_URL_TEMPLATE = "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{sa}:signJwt"

# Inherited Scion auth variables cleared exclusively in --auth-mode iap-sa (never in token mode).
INHERITED_SCION_AUTH_ENV_VARS: tuple[str, ...] = (
    "SCION_HUB_TOKEN",
    "SCION_AUTH_TOKEN",
    "SCION_TRANSPORT_TOKEN",
    "SCION_TRANSPORT_TOKEN_FILE",
    "SCION_TRANSPORT_TOKEN_EXPIRY",
    "SCION_TRANSPORT_SA",
    "SCION_TRANSPORT_AUDIENCE",
    "SCION_TRANSPORT_IAP_METHOD",
)

SignFn = Callable[[str, dict[str, object], str], str]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Blocks HTTP redirects so Bearer tokens never leave the IAM Credentials endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201, ARG002
        raise urllib.error.HTTPError(req.full_url, code, f"Refused HTTP {code} redirect", headers, fp)


def _redact_local(text: str) -> str:
    """Normalizes text with NFKC and redacts bearer credentials, JWTs, and OAuth tokens without scripts.lib imports (Q05-F2)."""
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    out = re.sub(r"(?i)((?:Bearer|Basic)\s+)[^\s\"'\\]+", r"\1[REDACTED]", normalized)
    out = re.sub(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b", "[REDACTED_JWT]", out)
    out = re.sub(r"\b[y]a29\.[A-Za-z0-9._-]+\b", "[REDACTED_TOKEN]", out)
    return out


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
    """Validates a strict HTTPS Hub origin (optional path only for audience extraction) without controls or secrets."""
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
        raise ValueError(f"Invalid --hub-admin-sa '{clean}'. Expected <account>@<project>.iam.gserviceaccount.com.")
    return clean


def validate_gcloud_config(gcloud_config: str) -> str:
    """Validates an optional gcloud named configuration identifier."""
    clean = str(gcloud_config or "").strip()
    if clean and not GCLOUD_CFG_RE.fullmatch(clean):
        raise ValueError(f"Invalid gcloud configuration name: '{clean}'.")
    return clean


def iap_jwt_audience(hub_url: str) -> str:
    """Derives the deterministic wildcard IAP JWT audience claim (`https://<host>/*`) from hub_url."""
    parsed = urllib.parse.urlsplit(validate_https_hub_url(hub_url, allow_path=True))
    return f"https://{parsed.netloc}/*"


def _reject_cmd_unsafe(value: str, label: str) -> str:
    """Rejects empty values, single quotes, and control characters before single-quote serialization."""
    if not value:
        raise ValueError(f"{label} must not be empty.")
    if "'" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{label} contains a single quote or control character.")
    return value


def build_transport_token_cmd(
    python_bin: str,
    script_path: str,
    hub_url: str,
    hub_admin_sa: str,
    *,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    gcloud_config: str = "",
) -> str:
    """Builds a single-quoted SCION_TRANSPORT_TOKEN_CMD parsed without a shell by Scion cmdsource."""
    clean_py = _reject_cmd_unsafe(str(python_bin or "").strip(), "python interpreter path")
    clean_script = _reject_cmd_unsafe(str(script_path or "").strip(), "iap_sa_auth.py path")
    clean_hub = _reject_cmd_unsafe(validate_https_hub_url(hub_url), "hub URL")
    clean_sa = _reject_cmd_unsafe(validate_service_account_email(hub_admin_sa), "service account email")
    clean_cfg = validate_gcloud_config(gcloud_config)
    ttl = int(ttl_seconds)
    if not (60 <= ttl <= 3600):
        raise ValueError("ttl_seconds must stay between 60 and 3600 seconds.")
    parts = [clean_py, clean_script, "mint", "--hub", clean_hub, "--sa", clean_sa, "--ttl", str(ttl)]
    if clean_cfg:
        parts.extend(["--gcloud-config", _reject_cmd_unsafe(clean_cfg, "gcloud configuration")])
    return " ".join(f"'{p}'" for p in parts)


def _sanitize_signed_jwt(raw_jwt: str) -> str:
    """Strips outer whitespace, rejects embedded CR/LF, and checks compact three-part JWT syntax."""
    stripped = str(raw_jwt or "").strip()
    if "\r" in stripped or "\n" in stripped:
        raise ValueError("Signed IAP JWT contains embedded CR/LF characters.")
    if not JWT_COMPACT_RE.fullmatch(stripped):
        raise ValueError("IAM Credentials signJwt returned a malformed compact JWT.")
    return stripped


def _remaining_timeout(deadline: float, cap: float | None = None) -> float:
    """Returns remaining seconds before deadline, raising TimeoutError when exhausted."""
    rem = deadline - time.monotonic()
    if rem <= 0.05:
        raise TimeoutError("Timed out while minting IAP JWT.")
    return min(rem, cap) if cap is not None else rem


def _active_gcloud_quota_project(gcloud_config: str, deadline: float) -> str:
    """Reads billing/quota_project from the active gcloud configuration, returning empty when unset."""
    cmd = ["gcloud", "config", "get-value", "billing/quota_project", "--quiet"]
    if gcloud_config:
        cmd.append(f"--configuration={gcloud_config}")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=_remaining_timeout(deadline, 4.0), check=False)
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired, TimeoutError):
        return ""
    if proc.returncode != 0:
        return ""
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines or lines[0] == "(unset)":
        return ""
    val = lines[0]
    return val if QUOTA_PROJECT_RE.fullmatch(val) else ""


def _set_stream_timeout(stream: object, timeout_s: float) -> None:
    """Applies the remaining socket timeout to a urllib response or HTTPError stream when exposed."""
    try:
        fp = getattr(stream, "fp", None)
        raw = getattr(fp, "raw", None)
        sock = getattr(raw, "_sock", None) or getattr(fp, "_sock", None)
        if sock is not None and hasattr(sock, "settimeout"):
            sock.settimeout(timeout_s)
    except OSError:
        pass


def _read_bounded_with_deadline(stream: object, deadline: float, *, max_bytes: int = _MAX_SIGN_JWT_RESPONSE_BYTES) -> bytes:
    """Reads up to max_bytes from stream while enforcing the cumulative monotonic deadline across chunks."""
    chunks: list[bytes] = []
    total = 0
    # Prefer read1 so a trickling Content-Length response yields after each packet instead of blocking until full.
    read_fn = getattr(stream, "read1", None) or stream.read
    while True:
        rem = _remaining_timeout(deadline)
        _set_stream_timeout(stream, rem)
        single_read = False
        try:
            chunk = read_fn(min(4096, max_bytes - total + 1))
        except TypeError:
            chunk = read_fn()
            single_read = True
        _remaining_timeout(deadline)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > max_bytes:
            raise RuntimeError("IAM Credentials signJwt response exceeded 64 KiB.")
        if single_read:
            break
    return b"".join(chunks)


def _open_and_read_with_deadline(
    opener: urllib.request.OpenerDirector,
    req: urllib.request.Request,
    deadline: float,
) -> tuple[int, bytes]:
    """Executes opener.open and full body read inside one cumulative deadline, including error responses."""
    done = threading.Event()
    result: dict[str, object] = {}

    def _worker() -> None:
        try:
            with opener.open(req, timeout=_remaining_timeout(deadline)) as resp:
                status = int(resp.status)
                data = _read_bounded_with_deadline(resp, deadline)
                result["ok"] = (status, data)
        except urllib.error.HTTPError as exc:
            try:
                try:
                    # Unwrap HTTPError.fp so _set_stream_timeout and read1 reach the underlying HTTPResponse socket.
                    err_stream = getattr(exc, "fp", None) or exc
                    err_bytes = _read_bounded_with_deadline(err_stream, deadline, max_bytes=4096) if hasattr(err_stream, "read") else b""
                except TimeoutError as t_exc:
                    result["err"] = t_exc
                    return
                except Exception:
                    err_bytes = b""
                result["http_error"] = (int(exc.code), err_bytes, str(exc))
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
        except Exception as exc:
            result["err"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    if not done.wait(timeout=_remaining_timeout(deadline)):
        # Do not call resp.close() from the caller thread because BufferedReader holds a lock while read() is active.
        # The daemon worker closes the response (and HTTPError) in its own context once read1() or the socket returns.
        raise TimeoutError("Timed out while minting IAP JWT.")
    if "ok" in result:
        _remaining_timeout(deadline)
        return result["ok"]  # type: ignore[return-value]
    if "http_error" in result:
        code, err_bytes, msg = result["http_error"]  # type: ignore[misc]
        detail = _redact_local(err_bytes.decode("utf-8", errors="replace").strip() or msg)[:240]
        raise RuntimeError(f"IAM Credentials signJwt failed (HTTP {code}): {detail}")
    exc = result.get("err")
    if isinstance(exc, RuntimeError):
        raise exc
    raise RuntimeError(f"IAM Credentials signJwt failed: {_redact_local(str(exc))}")


def _gcloud_sign_jwt(sa_email: str, claims: dict[str, object], gcloud_config: str) -> str:
    """Mints an IAP JWT in memory via `gcloud auth print-access-token` and IAM Credentials `:signJwt`."""
    clean_sa = validate_service_account_email(sa_email)
    clean_cfg = validate_gcloud_config(gcloud_config)
    deadline = time.monotonic() + SIGN_TIMEOUT_SECONDS

    tok_cmd = ["gcloud", "auth", "print-access-token", "--quiet"]
    if clean_cfg:
        tok_cmd.append(f"--configuration={clean_cfg}")
    try:
        tok_proc = subprocess.run(tok_cmd, capture_output=True, text=True, timeout=_remaining_timeout(deadline), check=False)
    except (OSError, subprocess.TimeoutExpired, TimeoutError) as exc:
        raise RuntimeError(f"gcloud auth print-access-token failed: {_redact_local(str(exc))}") from exc
    if tok_proc.returncode != 0:
        err = _redact_local((tok_proc.stderr or tok_proc.stdout).strip())[:240]
        raise RuntimeError(f"gcloud auth print-access-token failed (rc={tok_proc.returncode}): {err}")
    access_token = (tok_proc.stdout or "").strip()
    if not access_token or "\r" in access_token or "\n" in access_token or any(ch.isspace() for ch in access_token):
        raise RuntimeError("gcloud auth print-access-token returned an empty or malformed token.")

    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
    # Send x-goog-user-project only when configured because hubAdminJwtSigner omits serviceusage.services.use.
    quota_project = _active_gcloud_quota_project(clean_cfg, deadline)
    if quota_project:
        headers["x-goog-user-project"] = quota_project

    url = SIGN_JWT_URL_TEMPLATE.format(sa=urllib.parse.quote(clean_sa, safe=""))
    body = json.dumps({"payload": json.dumps(claims, separators=(",", ":"))}, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirectHandler)
    try:
        status, raw_body = _open_and_read_with_deadline(opener, req, deadline)
        if not (200 <= status < 300):
            raise RuntimeError(f"IAM Credentials signJwt returned HTTP {status}.")
        parsed = json.loads(raw_body.decode("utf-8"))
    except RuntimeError:
        raise
    except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"IAM Credentials signJwt failed: {_redact_local(str(exc))}") from exc

    if not isinstance(parsed, dict) or not isinstance(parsed.get("signedJwt"), str):
        raise RuntimeError("IAM Credentials signJwt response omitted signedJwt.")
    return _sanitize_signed_jwt(parsed["signedJwt"])


def mint_iap_sa_jwt(
    hub_url: str,
    hub_admin_sa: str,
    *,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    gcloud_config: str = "",
    sign_fn: SignFn | None = None,
    now_fn: Callable[[], float] = time.time,
) -> tuple[str, int]:
    """Builds claims and signs a short-lived IAP JWT for hub_admin_sa targeting hub_url."""
    clean_url = validate_https_hub_url(hub_url)
    clean_sa = validate_service_account_email(hub_admin_sa)
    clean_cfg = validate_gcloud_config(gcloud_config)
    ttl = int(ttl_seconds)
    if not (60 <= ttl <= 3600):
        raise ValueError("ttl_seconds must stay between 60 and 3600 seconds.")
    now_ts = int(now_fn())
    exp_ts = now_ts + ttl
    claims: dict[str, object] = {
        "iss": clean_sa,
        "sub": clean_sa,
        "aud": iap_jwt_audience(clean_url),
        "iat": now_ts,
        "exp": exp_ts,
    }
    signer = sign_fn or _gcloud_sign_jwt
    token = _sanitize_signed_jwt(signer(clean_sa, claims, clean_cfg))
    return token, exp_ts


def main(argv: list[str] | None = None) -> int:
    """Prints one compact three-part IAP JWT to stdout with zero trailing newline or JSON wrapper."""
    parser = argparse.ArgumentParser(prog="iap_sa_auth.py", description="Stateless Cloud Run IAP SA JWT minter.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_mint = sub.add_parser("mint", help="Mint one short-lived IAP JWT and write it to stdout.")
    p_mint.add_argument("--hub", required=True)
    p_mint.add_argument("--sa", required=True)
    p_mint.add_argument("--ttl", type=int, default=DEFAULT_TTL_SECONDS)
    p_mint.add_argument("--gcloud-config", default="")
    p_hint = sub.add_parser("promote-hint", help="Print the canonical Scion v0.5.0 hub_admin SA promotion hint.")
    p_hint.add_argument("--sa", default="")
    p_hint.add_argument("--role", default="")
    p_norm = sub.add_parser("normalize-url", help="Validate and print the canonical origin-only HTTPS Hub URL.")
    p_norm.add_argument("--hub", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "promote-hint":
            print(format_hub_admin_promote_hint(args.sa, role=args.role))
            return 0
        if args.cmd == "normalize-url":
            print(validate_https_hub_url(args.hub))
            return 0
        token, _ = mint_iap_sa_jwt(args.hub, args.sa, ttl_seconds=args.ttl, gcloud_config=args.gcloud_config)
        sys.stdout.write(token)
        sys.stdout.flush()
        return 0
    except Exception as exc:
        print(f"ERROR: {_redact_local(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
