"""Stdlib HTTP retry, optimistic-concurrency cursor stores, and Scion Hub OIDC notifier.

Consolidates bounded 429/5xx HTTP retries with per-tick monotonic deadlines (ADV-M17, ADV-L20),
GCS ifGenerationMatch and local flocked state stores (ADV-H3), and GCP SA OIDC coordinator wake
POSTs without retries on non-idempotent messages (ADV-M16, Q05-F2).
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pathlib
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Protocol

from intake_models import WakeupEvent

RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
_DEADLINE_STATE = threading.local()

METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)
METADATA_ID_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"
)
DEFAULT_OIDC_AUDIENCE = "32555940559.apps.googleusercontent.com"

HttpRequestFn = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]]
HttpPostFn = Callable[[str, dict[str, Any], dict[str, str], float], tuple[int, bytes]]
TokenProviderFn = Callable[[], str]
IdentityTokenFn = Callable[[str], str]


def set_tick_deadline(deadline_mono: float | None) -> None:
    """Sets or clears the active thread monotonic deadline for outbound HTTP calls."""
    _DEADLINE_STATE.deadline = deadline_mono


def get_tick_deadline() -> float | None:
    """Returns the active thread monotonic deadline, or None if unbounded."""
    return getattr(_DEADLINE_STATE, "deadline", None)


def _retry_delay(attempt: int, retry_after: str | None, base_backoff: float) -> float:
    """Computes bounded sleep duration honoring ASCII integer Retry-After headers (ADV-L20)."""
    if retry_after:
        cleaned = retry_after.strip()
        if cleaned.isascii() and cleaned.isdecimal():
            return min(float(int(cleaned)), 15.0)
    return min(base_backoff * (2**attempt), 8.0)


def _effective_timeout(timeout: float, deadline_mono: float | None) -> float:
    """Caps socket timeout against the active monotonic tick deadline."""
    if deadline_mono is None:
        return timeout
    remaining = deadline_mono - time.monotonic()
    if remaining <= 0.0:
        raise TimeoutError("Delta Watcher tick exceeded its monotonic deadline.")
    return max(0.1, min(timeout, remaining))


def urlopen_with_retry(
    req: urllib.request.Request,
    *,
    timeout: float = 20.0,
    max_retries: int = 2,
    base_backoff: float = 0.5,
    deadline_mono: float | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    opener: Callable[..., Any] | None = None,
) -> tuple[int, bytes]:
    """Executes a urllib request with bounded retries on 429/5xx and transient URLError."""
    call_opener = opener or urllib.request.urlopen
    active_deadline = deadline_mono if deadline_mono is not None else get_tick_deadline()
    last_exc: Exception | None = None
    for attempt in range(max(1, max_retries + 1)):
        eff_timeout = _effective_timeout(timeout, active_deadline)
        try:
            with call_opener(req, timeout=eff_timeout) as resp:
                return int(resp.status), resp.read()
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            body = exc.read()
            if code in RETRYABLE_HTTP_CODES and attempt < max_retries:
                ra = exc.headers.get("Retry-After") if exc.headers else None
                delay = _retry_delay(attempt, ra, base_backoff)
                if active_deadline is not None and (active_deadline - time.monotonic()) <= delay:
                    return code, body
                sleep_fn(delay)
                continue
            return code, body
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < max_retries:
                delay = _retry_delay(attempt, None, base_backoff)
                if active_deadline is not None and (active_deadline - time.monotonic()) <= delay:
                    raise
                sleep_fn(delay)
                continue
            raise
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Unexpected retry loop termination.")


class ConcurrencyConflictError(RuntimeError):
    """Raised when a state write fails optimistic generation matching."""


class StateStore(Protocol):
    """Defines optimistic-concurrency load and save operations for watcher cursors."""

    def load(self) -> tuple[dict[str, Any], str]:
        """Loads persisted state and returns (state_dict, generation_token)."""

    def save(self, state: dict[str, Any], expected_generation: str) -> str:
        """Persists state only if current generation matches expected_generation."""


def _state_hash(raw_bytes: bytes) -> str:
    """Computes a deterministic content generation token for local file optimistic locking."""
    return hashlib.sha256(raw_bytes).hexdigest()[:16]


class LocalFileStateStore:
    """Persists cursor JSON to a local file with atomic rename and optimistic hash checks."""

    def __init__(self, path: pathlib.Path) -> None:
        self._path = path

    def load(self) -> tuple[dict[str, Any], str]:
        """Reads the local JSON cursor or returns an empty state with generation '0'."""
        if not self._path.exists():
            return {}, "0"
        raw = self._path.read_bytes()
        return json.loads(raw.decode("utf-8")), _state_hash(raw)

    def save(self, state: dict[str, Any], expected_generation: str) -> str:
        """Writes state atomically under an exclusive flock if the on-disk hash still matches."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self._path.with_name(f".{self._path.name}.lock")
        with open(lock_path, "a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                current_gen = _state_hash(self._path.read_bytes()) if self._path.exists() else "0"
                if current_gen != expected_generation:
                    raise ConcurrencyConflictError(
                        f"Local state conflict on {self._path}: expected {expected_generation}, found {current_gen}."
                    )
                payload = (json.dumps(state, indent=2, sort_keys=True) + "\n").encode("utf-8")
                fd, tmp_name = tempfile.mkstemp(prefix=".cursor-", dir=str(self._path.parent))
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(payload)
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tmp_name, self._path)
                    dir_fd = os.open(str(self._path.parent), os.O_RDONLY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except Exception:
                    if os.path.exists(tmp_name):
                        os.unlink(tmp_name)
                    raise
                return _state_hash(payload)
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _default_metadata_token() -> str:
    """Fetches a short-lived OAuth2 access token from the GCP metadata server."""
    env_tok = os.environ.get("GCS_ACCESS_TOKEN", "").strip()
    if env_tok:
        return env_tok
    req = urllib.request.Request(METADATA_TOKEN_URL, headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    token = str(data.get("access_token") or "")
    if not token:
        raise RuntimeError("Metadata server returned an empty access_token.")
    return token


def _default_http_request(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, bytes]:
    """Executes one HTTP request via stdlib urllib. Retries GET only so conditional writes never hit false 412 (ADV-H3)."""
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    retries = 2 if method.upper() == "GET" else 0
    return urlopen_with_retry(req, timeout=timeout, max_retries=retries)


class GcsStateStore:
    """Stores cursor JSON in a GCS object using ifGenerationMatch optimistic concurrency."""

    def __init__(
        self,
        bucket: str,
        object_name: str,
        token_provider: TokenProviderFn | None = None,
        http_request: HttpRequestFn | None = None,
        timeout: float = 15.0,
    ) -> None:
        if not bucket.strip() or not object_name.strip():
            raise ValueError("GcsStateStore requires non-empty bucket and object_name.")
        self._bucket = bucket.strip()
        self._object = object_name.strip().lstrip("/")
        self._token_provider = token_provider or _default_metadata_token
        self._http_request = http_request or _default_http_request
        self._timeout = timeout

    def _auth_headers(self, content_type: str = "") -> dict[str, str]:
        """Builds Authorization headers lazily using the active GCP service account token."""
        headers = {"Authorization": f"Bearer {self._token_provider()}"}
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def load(self) -> tuple[dict[str, Any], str]:
        """Loads GCS object metadata and JSON payload, returning ({}, '0') when absent."""
        encoded = urllib.parse.quote(self._object, safe="")
        meta_url = f"https://storage.googleapis.com/storage/v1/b/{self._bucket}/o/{encoded}"
        status, raw_meta = self._http_request("GET", meta_url, self._auth_headers(), None, self._timeout)
        if status == 404:
            return {}, "0"
        if status != 200:
            raise RuntimeError(f"GCS metadata load failed ({status}): {raw_meta[:200]!r}")
        meta = json.loads(raw_meta.decode("utf-8"))
        generation = str(meta.get("generation") or "0")

        media_url = f"{meta_url}?alt=media&generation={urllib.parse.quote(generation, safe='')}"
        m_status, raw_body = self._http_request("GET", media_url, self._auth_headers(), None, self._timeout)
        if m_status == 404:
            return {}, "0"
        if m_status != 200:
            raise RuntimeError(f"GCS object load failed ({m_status}): {raw_body[:200]!r}")
        data = json.loads(raw_body.decode("utf-8")) if raw_body.strip() else {}
        return (data if isinstance(data, dict) else {}), generation

    def save(self, state: dict[str, Any], expected_generation: str) -> str:
        """Uploads cursor JSON guarded by ifGenerationMatch to prevent concurrent overwrites."""
        query = urllib.parse.urlencode(
            {
                "uploadType": "media",
                "name": self._object,
                "ifGenerationMatch": str(expected_generation),
            }
        )
        upload_url = f"https://storage.googleapis.com/upload/storage/v1/b/{self._bucket}/o?{query}"
        payload = (json.dumps(state, indent=2, sort_keys=True) + "\n").encode("utf-8")
        status, raw_resp = self._http_request(
            "POST",
            upload_url,
            self._auth_headers("application/json"),
            payload,
            self._timeout,
        )
        if status == 412:
            raise ConcurrencyConflictError(
                f"GCS precondition failed (412) for gs://{self._bucket}/{self._object} "
                f"with ifGenerationMatch={expected_generation}."
            )
        if status not in (200, 201):
            raise RuntimeError(f"GCS state save failed ({status}): {raw_resp[:200]!r}")
        resp = json.loads(raw_resp.decode("utf-8")) if raw_resp.strip() else {}
        return str(resp.get("generation") or expected_generation)


def _validate_single_line_token(name: str, raw: str) -> str:
    """Strips surrounding whitespace and rejects embedded CR/LF characters without leaking token bytes (Q05-F2, B-12)."""
    clean = raw.strip()
    if "\r" in clean or "\n" in clean:
        raise ValueError(f"{name} contains embedded CR/LF characters.")
    return clean


def _default_identity_token(audience: str) -> str:
    """Mints an OIDC identity token from the Cloud Run metadata server or env override."""
    override = _validate_single_line_token("SCION_HUB_TOKEN", os.environ.get("SCION_HUB_TOKEN", ""))
    if override:
        return override
    query = urllib.parse.urlencode({"audience": audience, "format": "full"})
    req = urllib.request.Request(
        f"{METADATA_ID_URL}?{query}",
        headers={"Metadata-Flavor": "Google"},
    )
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        token = _validate_single_line_token("OIDC identity token", resp.read().decode("utf-8"))
    if not token:
        raise RuntimeError("Metadata server returned an empty OIDC identity token.")
    return token


def _default_hub_post(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, bytes]:
    """Posts JSON via stdlib urllib without retrying non-idempotent Hub wake POSTs (ADV-M16)."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    return urlopen_with_retry(req, timeout=timeout, max_retries=0)


def format_wakeup_message(repo_slug: str, provider: str, events: list[WakeupEvent]) -> str:
    """Renders a concise SEP-aligned coordinator wakeup payload for the detected deltas."""
    lines = [
        f"[External Delta Watcher | provider={provider} | repo={repo_slug}]",
        f"Detected {len(events)} actionable delta event(s). Follow SEP (Depth-1 vs Depth-3) without adding non-SEP status labels:",
    ]
    for ev in events:
        work_item = f"issue-{ev.issue_number}"
        if ev.kind == "new_issue":
            lines.append(f"- NEW ISSUE #{ev.issue_number} [work_item={work_item}]: {ev.title} ({ev.url})")
        elif ev.kind == "human_comment":
            lines.append(f"- HUMAN REPLY on #{ev.issue_number} [work_item={work_item}] by @{ev.author}: {ev.summary} ({ev.url})")
        elif ev.kind == "pr_action_needed":
            lines.append(f"- PR ACTION #{ev.pr_number} (issue #{ev.issue_number}, work_item={work_item}): {ev.summary} ({ev.url})")
        else:
            lines.append(f"- DELTA #{ev.issue_number} [work_item={work_item}]: {ev.summary} ({ev.url})")
    return "\n".join(lines)


class HubNotifier:
    """Sends wake=true coordinator notifications to a private Scion Hub endpoint."""

    def __init__(
        self,
        hub_url: str,
        project_id: str = "",
        coordinator_agent: str = "coordinator",
        oidc_audience: str = DEFAULT_OIDC_AUDIENCE,
        token_provider: IdentityTokenFn | None = None,
        http_post: HttpPostFn | None = None,
        timeout: float = 20.0,
    ) -> None:
        if not hub_url.strip():
            raise ValueError("HubNotifier requires a non-empty hub_url.")
        self._hub_url = hub_url.strip().rstrip("/")
        self._project_id = project_id.strip()
        self._coordinator = coordinator_agent.strip() or "coordinator"
        self._audience = oidc_audience.strip() or DEFAULT_OIDC_AUDIENCE
        self._token_provider = token_provider or _default_identity_token
        self._http_post = http_post or _default_hub_post
        self._timeout = timeout

    def _endpoint(self) -> str:
        """Builds the Scion Hub message API URL scoped to the configured project and agent."""
        agent_q = urllib.parse.quote(self._coordinator, safe="")
        if self._project_id:
            proj_q = urllib.parse.quote(self._project_id, safe="")
            return f"{self._hub_url}/api/v1/projects/{proj_q}/agents/{agent_q}/message"
        return f"{self._hub_url}/api/v1/agents/{agent_q}/message"

    def wake_coordinator(self, repo_slug: str, provider: str, events: list[WakeupEvent]) -> dict[str, Any]:
        """Posts a wake=true message to the Scion Hub coordinator when events is non-empty."""
        if not events:
            return {"status": "skipped", "reason": "no_events"}
        token = self._token_provider(self._audience)
        message_text = format_wakeup_message(repo_slug, provider, events)
        payload = {
            "message": message_text,
            "wake": True,
            "source": "delta-watcher",
            "events": [
                {
                    "kind": ev.kind,
                    "issue_number": ev.issue_number,
                    "pr_number": ev.pr_number,
                    "work_item": f"issue-{ev.issue_number}",
                    "url": ev.url,
                }
                for ev in events
            ],
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "gcp-fde-factories-delta-watcher",
        }
        status, raw = self._http_post(self._endpoint(), payload, headers, self._timeout)
        if status < 200 or status >= 300:
            detail = raw.decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"Scion Hub wake failed ({status}): {detail}")
        return {"status": "woken", "http_status": status, "event_count": len(events)}
