"""GitHub GraphQL adapter for the External Delta Watcher.

Fetches open issues, linked pull requests, and recent comments via bounded GraphQL
queries with thread-local comment caching and stdlib 429/5xx retries.
"""
from __future__ import annotations

import json
import os
import threading
import urllib.request
from typing import Any, Callable

from adapters.base import CommentEvent, PullRequestEvent, WorkItem
from adapters.github_parsers import parse_comments, parse_issue_node, parse_pr_node
from adapters.github_queries import (
    OPEN_ISSUES_QUERY,
    OPEN_PRS_QUERY,
    build_closed_items_query,
    build_open_issues_by_numbers_query,
)
from http_retry import urlopen_with_retry

DEFAULT_GRAPHQL_URL = "https://api.github.com/graphql"
HttpPostFn = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]


def _default_http_post(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    """Posts a JSON request via stdlib urllib with bounded 429/5xx retries and decodes JSON."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    status, raw = urlopen_with_retry(req, timeout=timeout)
    if status < 200 or status >= 300:
        detail = raw.decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"GitHub GraphQL HTTP {status}: {detail}")
    return json.loads(raw.decode("utf-8"))


class GitHubTrackerAdapter:
    """Implements TrackerAdapter against GitHub GraphQL with bounded pagination."""

    def __init__(
        self,
        repo_slug: str,
        token: str | None = None,
        api_url: str = DEFAULT_GRAPHQL_URL,
        max_pages: int = 5,
        timeout: float = 20.0,
        http_post: HttpPostFn | None = None,
        filter_labels: tuple[str, ...] = (),
    ) -> None:
        parts = repo_slug.strip().split("/")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError(f"Invalid GitHub repository slug: '{repo_slug}'. Expected 'owner/repo'.")
        self._owner, self._name = parts[0], parts[1]
        self._token = token
        self._api_url = api_url
        self._max_pages = max(1, max_pages)
        self._timeout = timeout
        self._http_post = http_post or _default_http_post
        self._filter_labels = tuple(lbl.strip() for lbl in filter_labels if lbl and lbl.strip())
        # Keep per-thread comment caches so concurrent HTTP threads never clobber each other (P0-5).
        self._local = threading.local()

    def _issue_cache(self) -> dict[int, list[CommentEvent]]:
        """Returns the current thread's isolated issue-comment cache."""
        cache = getattr(self._local, "issue_comments", None)
        if cache is None:
            cache = {}
            self._local.issue_comments = cache
        return cache

    def _pr_cache(self) -> dict[int, list[CommentEvent]]:
        """Returns the current thread's isolated linked-PR comment cache."""
        cache = getattr(self._local, "pr_comments", None)
        if cache is None:
            cache = {}
            self._local.pr_comments = cache
        return cache

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        """Executes one GraphQL query using the configured or environment token."""
        # Strip trailing newlines that Secret Manager versions often contain (Q05-F2).
        raw_token = self._token if self._token is not None else os.environ.get("GITHUB_TOKEN", "")
        token = raw_token.strip()
        if not token:
            raise RuntimeError("Missing GITHUB_TOKEN for GitHubTrackerAdapter.")
        if "\n" in token or "\r" in token:
            raise RuntimeError("GITHUB_TOKEN contains invalid control characters.")
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "gcp-fde-factories-delta-watcher",
        }
        data = self._http_post(self._api_url, {"query": query, "variables": variables}, headers, self._timeout)
        if data.get("errors"):
            raise RuntimeError(f"GitHub GraphQL error: {data['errors'][0]}")
        return data.get("data") or {}

    def list_open_items(self) -> list[WorkItem]:
        """Fetches open issues and caches their recent comments in thread-local storage."""
        items: list[WorkItem] = []
        issue_cache = self._issue_cache()
        issue_cache.clear()
        cursor: str | None = None
        for _ in range(self._max_pages):
            variables: dict[str, Any] = {
                "owner": self._owner,
                "name": self._name,
                "cursor": cursor,
                "labels": list(self._filter_labels) or None,
            }
            data = self._graphql(OPEN_ISSUES_QUERY, variables)
            conn = (data.get("repository") or {}).get("issues") or {}
            for node in conn.get("nodes") or []:
                if not isinstance(node, dict):
                    continue
                item, node_comments = parse_issue_node(node)
                items.append(item)
                issue_cache[item.number] = node_comments
            page = conn.get("pageInfo") or {}
            if not page.get("hasNextPage") or not page.get("endCursor"):
                break
            cursor = str(page["endCursor"])
        return items

    def list_open_prs(self) -> list[PullRequestEvent]:
        """Fetches open pull requests and caches their recent comments by linked issue."""
        prs: list[PullRequestEvent] = []
        pr_cache = self._pr_cache()
        pr_cache.clear()
        cursor: str | None = None
        for _ in range(self._max_pages):
            data = self._graphql(OPEN_PRS_QUERY, {"owner": self._owner, "name": self._name, "cursor": cursor})
            conn = (data.get("repository") or {}).get("pullRequests") or {}
            for node in conn.get("nodes") or []:
                if not isinstance(node, dict):
                    continue
                pr, linked, raw_comments = parse_pr_node(node)
                prs.append(pr)
                for issue_num in linked:
                    pr_cache.setdefault(issue_num, []).extend(parse_comments(raw_comments, issue_num, "pr"))
            page = conn.get("pageInfo") or {}
            if not page.get("hasNextPage") or not page.get("endCursor"):
                break
            cursor = str(page["endCursor"])
        return prs

    def list_comments(self, item_numbers: set[int]) -> list[CommentEvent]:
        """Returns thread-local cached issue and linked-PR comments for the requested issue numbers."""
        issue_cache = self._issue_cache()
        pr_cache = self._pr_cache()
        result: list[CommentEvent] = []
        for num in sorted(item_numbers):
            result.extend(issue_cache.get(num, []))
            result.extend(pr_cache.get(num, []))
        result.sort(key=lambda c: (c.created_at, c.id))
        return result

    def get_open_items_by_numbers(self, numbers: set[int]) -> list[WorkItem]:
        """Fetches currently open tracked issues by number regardless of labels so active slots never drop (H2)."""
        if not numbers:
            return []
        issue_cache = self._issue_cache()
        sorted_nums = sorted(numbers)[:50]
        data = self._graphql(build_open_issues_by_numbers_query(sorted_nums), {"owner": self._owner, "name": self._name})
        repo = data.get("repository") or {}
        found: list[WorkItem] = []
        for n in sorted_nums:
            node = repo.get(f"i{n}")
            if not isinstance(node, dict) or str(node.get("state") or "").upper() != "OPEN":
                continue
            item, node_comments = parse_issue_node(node)
            found.append(item)
            issue_cache[item.number] = node_comments
        return found

    def get_closed_item_numbers(self, numbers: set[int]) -> set[int]:
        """Queries GitHub in one aliased GraphQL batch to check which dependencies are closed."""
        if not numbers:
            return set()
        sorted_nums = sorted(numbers)[:50]
        data = self._graphql(build_closed_items_query(sorted_nums), {"owner": self._owner, "name": self._name})
        repo = data.get("repository") or {}
        return {
            n
            for n in sorted_nums
            if isinstance(repo.get(f"i{n}"), dict) and str(repo[f"i{n}"].get("state") or "").upper() == "CLOSED"
        }
