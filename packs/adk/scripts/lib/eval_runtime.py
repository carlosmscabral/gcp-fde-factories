"""Isolated loopback runtime helpers for packs/adk Level 2 evaluation (PR3-01, PR3-03, PR3-04, PR3-09).

Provides three boundaries that keep CI evaluations deterministic and fail-closed:
1. EvaluatorMetadataServer exposes strictly the Evaluator OAuth token and Sandbox project
   on 127.0.0.1 so google-auth resolves real ADC without credential files or ambient metadata leakage.
2. LocalAdkServer starts the agent directly from the pinned container interpreter (uvicorn or adk)
   and passes --url to agents-cli eval run, preventing cold uv run rebuilds and process leaks.
3. validate_agents_cli_eval_config enforces explicit numeric thresholds for every configured metric.
"""
from __future__ import annotations

import http.server
import json
import math
import os
import pathlib
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any

import yaml

METRIC_VERSION_SUFFIX_RE = re.compile(r"_v\d+$", re.I)


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Serves concurrent metadata requests without blocking shutdown."""

    daemon_threads = True
    allow_reuse_address = True


def _reject_header_injection(name: str, value: str) -> str:
    """Strips whitespace and rejects embedded CR or LF characters in secret or header values."""
    cleaned = value.strip()
    if "\r" in cleaned or "\n" in cleaned:
        raise ValueError(f"{name} must not contain CR or LF characters.")
    return cleaned


class EvaluatorMetadataServer:
    """Loopback GCE metadata server exposing strictly the short-lived Evaluator OAuth token.

    Binds exclusively to 127.0.0.1:0 and requires the Metadata-Flavor: Google header on every
    request. Isolating google-auth behind this server enables real ADC in GitHub-hosted CI
    containers while blocking ambient host metadata identities from leaking into evaluation runs.
    """

    def __init__(
        self,
        access_token: str,
        service_account_email: str,
        project_id: str,
        project_number: str = "",
    ) -> None:
        self._token = _reject_header_injection("ADK_EVALUATOR_OAUTH_TOKEN", access_token)
        if not self._token:
            raise ValueError("ADK_EVALUATOR_OAUTH_TOKEN must not be empty.")
        self._email = _reject_header_injection("expected_evaluator_sa", service_account_email)
        self._project_id = _reject_header_injection("sandbox_project", project_id)
        self._project_number = _reject_header_injection("sandbox_project_number", project_number) or "0"
        self._server: _ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    @property
    def host_port(self) -> str:
        """Returns the loopback host:port string for GCE_METADATA_HOST, GCE_METADATA_ROOT, and GCE_METADATA_IP."""
        if self.port <= 0:
            raise RuntimeError("EvaluatorMetadataServer is not running.")
        return f"127.0.0.1:{self.port}"

    def __enter__(self) -> EvaluatorMetadataServer:
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            """Serves GCE metadata v1 endpoints strictly when Metadata-Flavor: Google is present."""

            def log_message(self, format: str, *args: object) -> None:
                # Suppress default stderr logging so tokens and request paths never clutter gate output.
                return

            def do_GET(self) -> None:
                if self.headers.get("Metadata-Flavor") != "Google":
                    self.send_response(403)
                    self.end_headers()
                    return

                path = self.path.split("?", 1)[0]
                sa_prefixes = ("default", parent._email) if parent._email else ("default",)
                body: bytes | None = None
                content_type = "text/plain"

                if path in ("/", "/computeMetadata/v1", "/computeMetadata/v1/"):
                    body = b"instance/\nproject/\nuniverse/\n"
                elif path == "/computeMetadata/v1/universe/universe-domain":
                    body = b"googleapis.com"
                elif path == "/computeMetadata/v1/project/project-id":
                    body = parent._project_id.encode("utf-8")
                elif path == "/computeMetadata/v1/project/numeric-project-id":
                    body = parent._project_number.encode("utf-8")
                elif path == "/computeMetadata/v1/instance/service-accounts/":
                    entries = "\n".join(f"{name}/" for name in sa_prefixes) + "\n"
                    body = entries.encode("utf-8")
                else:
                    for sa in sa_prefixes:
                        base = f"/computeMetadata/v1/instance/service-accounts/{sa}"
                        if path in (base, f"{base}/"):
                            content_type = "application/json"
                            body = json.dumps(
                                {
                                    "aliases": ["default"],
                                    "email": parent._email or "default",
                                    "scopes": ["https://www.googleapis.com/auth/cloud-platform"],
                                }
                            ).encode("utf-8")
                            break
                        if path == f"{base}/email":
                            body = (parent._email or "default").encode("utf-8")
                            break
                        if path == f"{base}/scopes":
                            body = b"https://www.googleapis.com/auth/cloud-platform\n"
                            break
                        if path == f"{base}/token":
                            content_type = "application/json"
                            body = json.dumps(
                                {
                                    "access_token": parent._token,
                                    "expires_in": 3599,
                                    "token_type": "Bearer",
                                }
                            ).encode("utf-8")
                            break

                if body is None:
                    self.send_response(404)
                    self.send_header("Metadata-Flavor", "Google")
                    self.end_headers()
                    return

                self.send_response(200)
                self.send_header("Metadata-Flavor", "Google")
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = _ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


def pick_free_loopback_port() -> int:
    """Allocates an ephemeral unused TCP port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def resolve_agents_cli_app_name(
    repo: pathlib.Path,
    agent_dir: str,
    requested_agent_dir: str = "",
) -> str:
    """Resolves the ADK app_name for agents-cli eval run from CLI override, manifest, or directory name."""
    if requested_agent_dir.strip():
        return pathlib.Path(requested_agent_dir.strip()).name
    manifest_path = repo / "agents-cli-manifest.yaml"
    if manifest_path.is_file():
        try:
            raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            raw = None
        if isinstance(raw, dict):
            create_params = raw.get("create_params")
            candidates = [
                create_params.get("app_name") if isinstance(create_params, dict) else None,
                raw.get("app_name"),
                raw.get("agent_directory"),
            ]
            for cand in candidates:
                if isinstance(cand, str) and cand.strip():
                    name = pathlib.Path(cand.strip()).name
                    if name and name not in (".", ".."):
                        return name
    return pathlib.Path(agent_dir).name


def redact_secret(text: str, secret: str) -> str:
    """Replaces any literal secret token occurrences with [REDACTED] before printing diagnostics."""
    if not text or not secret:
        return text
    return text.replace(secret, "[REDACTED]")


class LocalAdkServer:
    """Boots the ADK FastAPI server directly from the pinned runtime interpreter on 127.0.0.1.

    Passing --url to agents-cli eval run avoids upstream cold `uv run` environment rebuilds
    (30s timeout and unpinned package drift) and guarantees process-group teardown in __exit__.
    """

    def __init__(
        self,
        repo: pathlib.Path,
        agent_dir: str,
        env: dict[str, str],
        *,
        startup_timeout: float = 60.0,
        secret_to_redact: str = "",
    ) -> None:
        self._repo = repo
        self._agent_dir = agent_dir
        self._env = dict(env)
        self._env["PYTHONUNBUFFERED"] = "1"
        self._startup_timeout = startup_timeout
        self._secret_to_redact = secret_to_redact
        self._proc: subprocess.Popen[str] | None = None
        self._log_file: Any = None
        self._prev_sigterm: Any = None
        self.url: str = ""

    def _build_command(self, port: int) -> list[str]:
        """Selects pinned uvicorn for native fast_api_app.py layouts (supporting nested dirs via --app-dir) or adk api_server."""
        if (self._repo / self._agent_dir / "fast_api_app.py").is_file():
            rel = pathlib.PurePosixPath(self._agent_dir)
            cmd = [sys.executable, "-u", "-m", "uvicorn"]
            if len(rel.parts) > 1:
                cmd.extend(["--app-dir", str(self._repo / pathlib.Path(*rel.parts[:-1]))])
            cmd.extend([
                f"{rel.name}.fast_api_app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ])
            return cmd
        adk_bin = shutil.which("adk", path=self._env.get("PATH"))
        if adk_bin:
            return [
                adk_bin,
                "api_server",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                ".",
            ]
        raise RuntimeError(
            f"Cannot start local ADK server: '{self._agent_dir}/fast_api_app.py' not found and 'adk' is absent from PATH."
        )

    def _read_log_tail(self, limit: int = 400) -> str:
        """Reads the redacted tail of the local server log file for startup diagnostics."""
        if self._log_file is None:
            return ""
        try:
            self._log_file.flush()
            self._log_file.seek(0)
            content = self._log_file.read()
        except OSError:
            return ""
        return redact_secret(content.strip()[-limit:], self._secret_to_redact)

    def __enter__(self) -> LocalAdkServer:
        port = pick_free_loopback_port()
        cmd = self._build_command(port)
        # Write server output to a temp file rather than a pipe so verbose eval logs never block on a full pipe buffer.
        self._log_file = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
        # Install a SIGTERM handler on the main thread so terminating the gate reaps the child server group cleanly (R2-06).
        if threading.current_thread() is threading.main_thread():
            def _handle_sigterm(signum: int, frame: object) -> None:
                self.__exit__(None, None, None)
                raise SystemExit(128 + signum)

            self._prev_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, _handle_sigterm)
        try:
            self._proc = subprocess.Popen(
                cmd,
                cwd=str(self._repo),
                env=self._env,
                stdin=subprocess.DEVNULL,
                stdout=self._log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                text=True,
            )
            self.url = f"http://127.0.0.1:{port}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            deadline = time.monotonic() + self._startup_timeout
            last_err = ""
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    tail = self._read_log_tail()
                    raise RuntimeError(
                        f"Local ADK server exited early (rc={self._proc.returncode}): {tail or 'no output'}"
                    )
                try:
                    with opener.open(f"{self.url}/list-apps", timeout=2.0) as resp:
                        if resp.status == 200:
                            return self
                except (urllib.error.URLError, OSError) as exc:
                    last_err = str(exc)
                time.sleep(0.25)

            tail = self._read_log_tail()
            raise RuntimeError(
                f"Local ADK server did not become ready on {self.url}/list-apps within {self._startup_timeout:.0f}s "
                f"({last_err or 'timeout'}): {tail or 'no output'}"
            )
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *exc: object) -> None:
        if self._prev_sigterm is not None and threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, self._prev_sigterm)
            self._prev_sigterm = None
        proc = self._proc
        self._proc = None
        if proc is not None:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except OSError:
                    proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except OSError:
                        proc.kill()
                    proc.wait(timeout=5)
        if self._log_file is not None:
            try:
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None


def metric_names_match(configured: str, reported: str) -> bool:
    """Matches configured metric names against reported summary names, allowing upstream _v<N> suffixes."""
    c_norm = configured.strip().lower()
    r_norm = reported.strip().lower()
    if not c_norm or not r_norm:
        return False
    if c_norm == r_norm:
        return True
    if METRIC_VERSION_SUFFIX_RE.sub("", r_norm) == c_norm:
        return True
    if METRIC_VERSION_SUFFIX_RE.sub("", c_norm) == r_norm:
        return True
    return False


def validate_agents_cli_eval_config(cfg_path: pathlib.Path) -> tuple[list[str], str | None]:
    """Validates an agents-cli eval config fail-closed, requiring a numeric threshold for every metric in metrics_to_run."""
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return [], f"Unreadable eval config '{cfg_path}': {exc}"
    if not isinstance(raw, dict):
        return [], f"Eval config '{cfg_path.name}' must be a YAML or JSON mapping."

    metrics = raw.get("metrics_to_run")
    if not isinstance(metrics, list) or not metrics or not all(isinstance(m, str) and m.strip() for m in metrics):
        return [], f"Eval config '{cfg_path.name}' must declare a non-empty metrics_to_run list of metric names."

    thresholds = raw.get("thresholds")
    if not isinstance(thresholds, dict) or not thresholds:
        return [], f"Eval config '{cfg_path.name}' must declare explicit numeric thresholds for every metric in metrics_to_run."

    valid_threshold_keys: list[str] = []
    for k, v in thresholds.items():
        if not isinstance(k, str) or not k.strip():
            return [], f"Eval config '{cfg_path.name}' contains an invalid empty threshold key."
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
            return [], f"Eval config '{cfg_path.name}' threshold for '{k}' must be a finite number."
        valid_threshold_keys.append(k.strip())

    required: list[str] = []
    for m in metrics:
        m_clean = m.strip()
        if not any(metric_names_match(m_clean, tk) for tk in valid_threshold_keys):
            return (
                [],
                f"Eval config '{cfg_path.name}' metric '{m_clean}' in metrics_to_run lacks an explicit numeric threshold.",
            )
        required.append(m_clean)
    return required, None
