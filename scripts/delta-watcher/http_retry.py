"""Bounded stdlib HTTP retry helpers and per-tick monotonic deadline for External Delta Watcher.

Retries transient 429 and 5xx HTTP errors and socket timeouts with exponential backoff on
idempotent calls, respects ASCII Retry-After headers, and enforces a per-tick monotonic
deadline so polling never outlives the Cloud Scheduler attempt deadline (ADV-M17, ADV-L20).
"""
from __future__ import annotations

import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
_DEADLINE_STATE = threading.local()


def set_tick_deadline(deadline_mono: float | None) -> None:
    """Sets or clears the active thread's monotonic deadline for outbound HTTP calls."""
    _DEADLINE_STATE.deadline = deadline_mono


def get_tick_deadline() -> float | None:
    """Returns the active thread's monotonic deadline, or None if unbounded."""
    return getattr(_DEADLINE_STATE, "deadline", None)


def _retry_delay(attempt: int, retry_after: str | None, base_backoff: float) -> float:
    """Computes bounded sleep duration honoring ASCII integer Retry-After headers."""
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
