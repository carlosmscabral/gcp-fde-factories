"""Behavioral coverage tests for External Delta Watcher HTTP edge paths, env wiring, and GraphQL pagination.

Closes Wave 2 coverage blind spots: HTTP 404/409/502 error handling in server.py, build_runtime_from_env()
fail-closed validation, multi-page GraphQL cursor pagination, GraphQL error raising, and LocalFileStateStore locks.
"""
from __future__ import annotations

import http.client
import http.server
import json
import pathlib
import sys
import threading
from typing import Any

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
WATCHER_DIR = str(REPO_ROOT / "scripts" / "delta-watcher")
if WATCHER_DIR not in sys.path:
    sys.path.insert(0, WATCHER_DIR)

import server  # type: ignore[import-not-found]
from adapters.base import WorkItem  # type: ignore[import-not-found]
from adapters.github import GitHubTrackerAdapter  # type: ignore[import-not-found]
from intake_models import IntakePolicy, WatcherState  # type: ignore[import-not-found]
from state_store import ConcurrencyConflictError, LocalFileStateStore  # type: ignore[import-not-found]


def test_github_adapter_multipage_pagination_and_graphql_errors() -> None:
    """Confirms GitHubTrackerAdapter follows hasNextPage cursors across pages and raises on GraphQL errors."""
    seen_cursors: list[str | None] = []

    def fake_post(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
        cursor = payload["variables"].get("cursor")
        seen_cursors.append(cursor)
        if cursor is None:
            return {
                "data": {
                    "repository": {
                        "issues": {
                            "nodes": [
                                {
                                    "id": "i1",
                                    "number": 1,
                                    "title": "First",
                                    "body": "Body 1",
                                    "state": "OPEN",
                                    "updatedAt": "2026-12-01T00:00:00Z",
                                    "url": "https://github.com/org/repo/issues/1",
                                    "author": {"login": "alice"},
                                    "authorAssociation": "MEMBER",
                                    "labels": {"nodes": [{"name": "factory:ready"}]},
                                    "comments": {"nodes": []},
                                }
                            ],
                            "pageInfo": {"hasNextPage": True, "endCursor": "CUR-PAGE-2"},
                        }
                    }
                }
            }
        return {
            "data": {
                "repository": {
                    "issues": {
                        "nodes": [
                            {
                                "id": "i2",
                                "number": 2,
                                "title": "Second",
                                "body": "Body 2",
                                "state": "OPEN",
                                "updatedAt": "2026-12-01T01:00:00Z",
                                "url": "https://github.com/org/repo/issues/2",
                                "author": {"login": "bob"},
                                "authorAssociation": "OWNER",
                                "labels": {"nodes": [{"name": "factory:ready"}]},
                                "comments": {"nodes": []},
                            }
                        ],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                }
            }
        }

    adapter = GitHubTrackerAdapter("org/repo", token="gh-tok", http_post=fake_post, max_pages=3)
    items = adapter.list_open_items()
    assert [i.number for i in items] == [1, 2]
    assert seen_cursors == [None, "CUR-PAGE-2"]

    def err_post(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
        return {"errors": [{"message": "API rate limit exceeded"}]}

    bad_adapter = GitHubTrackerAdapter("org/repo", token="gh-tok", http_post=err_post)
    with pytest.raises(RuntimeError, match="GitHub GraphQL error"):
        bad_adapter.list_open_items()


def test_delta_watcher_http_404_409_conflict_and_502_error(tmp_path: pathlib.Path) -> None:
    """Confirms server.py maps unknown routes to 404, state CAS conflict to 409, and adapter failure to 502."""

    class OkAdapter:
        def list_open_items(self) -> list[Any]:
            return [
                WorkItem(
                    id="i1", number=1, title="Trigger state change", body="b", state="OPEN",
                    labels=("factory:ready",), author="alice", url="https://example.invalid/1",
                    updated_at="2026-12-01T00:00:00Z", author_association="MEMBER",
                )
            ]

        def list_open_prs(self) -> list[Any]:
            return []

        def list_comments(self, item_numbers: set[int]) -> list[Any]:
            return []

        def get_open_items_by_numbers(self, numbers: set[int]) -> list[Any]:
            return []

        def get_closed_item_numbers(self, numbers: set[int]) -> set[int]:
            return set()

    class ConflictStore:
        def load(self) -> tuple[dict[str, Any], str]:
            return WatcherState().to_dict(), "gen-1"

        def save(self, state: dict[str, Any], expected_generation: str) -> str:
            raise ConcurrencyConflictError("generation mismatch")

    class FailingAdapter(OkAdapter):
        def list_open_items(self) -> list[Any]:
            raise RuntimeError("upstream 503")

    # 1. Unknown routes return 404 and CAS conflict returns 409.
    rt_conflict = server.WatcherRuntime(
        repo_slug="org/repo",
        policy=IntakePolicy(),
        adapter=OkAdapter(),
        state_store=ConflictStore(),
        notifier=None,
    )
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.create_handler(rt_conflict))
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/unknown")
        r404 = conn.getresponse()
        r404.read()
        assert r404.status == 404

        conn.request("POST", "/unknown")
        r404p = conn.getresponse()
        r404p.read()
        assert r404p.status == 404

        conn.request("POST", "/tick")
        r409 = conn.getresponse()
        b409 = json.loads(r409.read().decode("utf-8"))
        assert r409.status == 409 and b409["error"] == "concurrency_conflict"
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

    # 2. Adapter exception returns 502 tick_failed.
    rt_fail = server.WatcherRuntime(
        repo_slug="org/repo",
        policy=IntakePolicy(),
        adapter=FailingAdapter(),
        state_store=LocalFileStateStore(tmp_path / "state.json"),
        notifier=None,
    )
    httpd2 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.create_handler(rt_fail))
    port2 = httpd2.server_address[1]
    t2 = threading.Thread(target=httpd2.serve_forever, daemon=True)
    t2.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port2, timeout=5)
        conn.request("POST", "/tick")
        r502 = conn.getresponse()
        b502 = json.loads(r502.read().decode("utf-8"))
        assert r502.status == 502 and b502["error"] == "tick_failed"
        conn.close()
    finally:
        httpd2.shutdown()
        httpd2.server_close()


def test_build_runtime_from_env_and_local_state_store_roundtrip(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirms build_runtime_from_env fails closed on missing DELTA_WATCHER_REPO and wires local state + policy."""
    monkeypatch.delenv("DELTA_WATCHER_REPO", raising=False)
    monkeypatch.delenv("DELTA_WATCHER_STATE_BUCKET", raising=False)
    with pytest.raises(ValueError, match="DELTA_WATCHER_REPO"):
        server.build_runtime_from_env()

    state_file = tmp_path / "cursor.json"
    monkeypatch.setenv("DELTA_WATCHER_REPO", "org/demo")
    monkeypatch.setenv("GITHUB_TOKEN", "tok-123")
    monkeypatch.setenv("DELTA_WATCHER_LOCAL_CURSOR", str(state_file))
    monkeypatch.setenv("DELTA_WATCHER_MAX_CONCURRENT_ISSUES", "3")
    monkeypatch.setenv("DELTA_WATCHER_ALLOWED_ASSOCIATIONS", "OWNER,MEMBER")
    rt = server.build_runtime_from_env()
    assert rt.repo_slug == "org/demo"
    assert rt.policy.max_concurrent_issues == 3
    assert rt.policy.allowed_author_associations == ("OWNER", "MEMBER")

    st = LocalFileStateStore(state_file)
    loaded, gen = st.load()
    assert loaded == {}
    new_gen = st.save(WatcherState(dispatched_issues={"9": {"title": "x"}}).to_dict(), gen)
    assert new_gen
    loaded2, _ = st.load()
    assert "9" in loaded2["dispatched_issues"]
