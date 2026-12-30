"""GitHub GraphQL adapter, query templates, response parsers, and factory.yaml intake reader.

Fetches open issues, linked pull requests, recent comments, dependency closure states, and
mutable intake overrides from HEAD:.factory/[<prefix>/]factory.yaml via bounded GraphQL calls.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import threading
import urllib.request
from typing import Any, Callable

from intake_models import (
    CommentEvent,
    PullRequestEvent,
    WorkItem,
    parse_intake_yaml_block,
)
from runtime_io import urlopen_with_retry

DEFAULT_GRAPHQL_URL = "https://api.github.com/graphql"
ISSUE_REF_RE = re.compile(r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?)\s+#(\d+)", re.IGNORECASE)
HttpPostFn = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]

OPEN_ISSUES_QUERY = """
query($owner: String!, $name: String!, $cursor: String, $labels: [String!]) {
  repository(owner: $owner, name: $name) {
    issues(states: OPEN, labels: $labels, first: 50, after: $cursor, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        id
        number
        title
        body
        state
        url
        updatedAt
        authorAssociation
        author { login }
        labels(first: 100) { pageInfo { hasNextPage } nodes { name } }
        comments(last: 20) {
          nodes {
            id
            body
            url
            createdAt
            authorAssociation
            author { login }
          }
        }
      }
    }
  }
}
"""

OPEN_PRS_QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 50, after: $cursor, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        title
        body
        state
        url
        updatedAt
        reviewDecision
        authorAssociation
        author { login }
        closingIssuesReferences(first: 10) { nodes { number } }
        commits(last: 1) {
          nodes { commit { statusCheckRollup { state } } }
        }
        comments(last: 20) {
          nodes {
            id
            body
            url
            createdAt
            authorAssociation
            author { login }
          }
        }
      }
    }
  }
}
"""

FACTORY_CONFIG_BLOB_QUERY = """
query($owner: String!, $name: String!, $expr: String!) {
  repository(owner: $owner, name: $name) {
    object(expression: $expr) {
      ... on Blob { text }
    }
  }
}
"""


def build_open_issues_by_numbers_query(numbers: list[int]) -> str:
    """Builds one aliased GraphQL batch query fetching tracked issues by number regardless of labels."""
    aliases = "\n".join(
        f"""i{n}: issueOrPullRequest(number: {n}) {{ ... on Issue {{
          id number title body state url updatedAt authorAssociation
          author {{ login }}
          labels(first: 100) {{ pageInfo {{ hasNextPage }} nodes {{ name }} }}
          comments(last: 20) {{ nodes {{ id body url createdAt authorAssociation author {{ login }} }} }}
        }} }}"""
        for n in numbers
    )
    return f"query($owner: String!, $name: String!) {{ repository(owner: $owner, name: $name) {{ {aliases} }} }}"


def build_closed_items_query(numbers: list[int]) -> str:
    """Builds one aliased GraphQL batch query checking closed states for dependency numbers."""
    aliases = "\n".join(
        f"i{n}: issueOrPullRequest(number: {n}) {{ ... on Issue {{ number state }} }}"
        for n in numbers
    )
    return f"query($owner: String!, $name: String!) {{ repository(owner: $owner, name: $name) {{ {aliases} }} }}"


def extract_linked_issues(pr_node: dict[str, Any]) -> tuple[int, ...]:
    """Collects linked issue numbers from closing references and PR body keywords."""
    refs: set[int] = set()
    closing = (pr_node.get("closingIssuesReferences") or {}).get("nodes") or []
    for node in closing:
        if isinstance(node, dict) and isinstance(node.get("number"), int):
            refs.add(node["number"])
    for match in ISSUE_REF_RE.finditer(str(pr_node.get("body") or "")):
        refs.add(int(match.group(1)))
    return tuple(sorted(refs))


def extract_checks_state(pr_node: dict[str, Any]) -> str:
    """Extracts the latest commit statusCheckRollup state from a GitHub PR node."""
    commits = (pr_node.get("commits") or {}).get("nodes") or []
    if not commits:
        return "UNKNOWN"
    rollup = ((commits[-1] or {}).get("commit") or {}).get("statusCheckRollup") or {}
    return str(rollup.get("state") or "UNKNOWN").upper()


def parse_comments(nodes: list[Any], item_number: int, target_kind: str) -> list[CommentEvent]:
    """Converts raw GraphQL comment nodes into normalized CommentEvent objects."""
    return [
        CommentEvent(
            id=str(c["id"]),
            item_number=item_number,
            target_kind=target_kind,
            author=str(((c.get("author") or {}).get("login")) or ""),
            body=str(c.get("body") or ""),
            url=str(c.get("url") or ""),
            created_at=str(c.get("createdAt") or ""),
            author_association=str(c.get("authorAssociation") or "").upper(),
        )
        for c in nodes
        if isinstance(c, dict) and c.get("id")
    ]


def parse_issue_node(node: dict[str, Any]) -> tuple[WorkItem, list[CommentEvent]]:
    """Normalizes one GraphQL Issue node into a WorkItem and its recent CommentEvent list."""
    num = int(node["number"])
    labels_conn = node.get("labels") or {}
    labels = tuple(
        str(lbl["name"])
        for lbl in (labels_conn.get("nodes") or [])
        if isinstance(lbl, dict) and lbl.get("name")
    )
    labels_truncated = bool((labels_conn.get("pageInfo") or {}).get("hasNextPage", False))
    item = WorkItem(
        id=str(node.get("id") or f"issue-{num}"),
        number=num,
        title=str(node.get("title") or ""),
        body=str(node.get("body") or ""),
        state=str(node.get("state") or "OPEN").upper(),
        labels=labels,
        author=str(((node.get("author") or {}).get("login")) or ""),
        url=str(node.get("url") or ""),
        updated_at=str(node.get("updatedAt") or ""),
        author_association=str(node.get("authorAssociation") or "").upper(),
        labels_truncated=labels_truncated,
    )
    comments = parse_comments((node.get("comments") or {}).get("nodes") or [], num, "issue")
    return item, comments


def parse_pr_node(node: dict[str, Any]) -> tuple[PullRequestEvent, tuple[int, ...], list[Any]]:
    """Normalizes one GraphQL PullRequest node and returns its linked issue numbers and raw comments."""
    pr_num = int(node["number"])
    linked = extract_linked_issues(node)
    pr = PullRequestEvent(
        number=pr_num,
        title=str(node.get("title") or ""),
        state=str(node.get("state") or "OPEN").upper(),
        author=str(((node.get("author") or {}).get("login")) or ""),
        url=str(node.get("url") or ""),
        updated_at=str(node.get("updatedAt") or ""),
        linked_issue_numbers=linked,
        checks_state=extract_checks_state(node),
        review_decision=str(node.get("reviewDecision") or "").upper(),
        author_association=str(node.get("authorAssociation") or "").upper(),
    )
    raw_comments = (node.get("comments") or {}).get("nodes") or []
    return pr, linked, raw_comments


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
        self._local = threading.local()

    def set_filter_labels(self, labels: tuple[str, ...]) -> None:
        """Updates server-side GraphQL release_label filtering after reading repo intake overrides."""
        self._filter_labels = tuple(lbl.strip() for lbl in labels if lbl and lbl.strip())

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
            first = data["errors"][0]
            hint = ""
            if isinstance(first, dict):
                err_type = str(first.get("type") or "").upper()
                path_parts = {str(p) for p in (first.get("path") or [])}
                msg = str(first.get("message") or "").lower()
                # Surface the required fine-grained PAT scope for statusCheckRollup (Q10-F5).
                if err_type == "FORBIDDEN" and ("statusCheckRollup" in path_parts or "personal access token" in msg):
                    hint = (
                        " Hint: grant the fine-grained PAT Read-only repository access to "
                        "Contents, Issues, Pull requests, and Commit statuses."
                    )
            raise RuntimeError(f"GitHub GraphQL error: {first}{hint}")
        return data.get("data") or {}

    def fetch_factory_intake_config(self, config_path: str = ".factory/factory.yaml") -> dict[str, Any] | None:
        """Reads the 6 mutable intake overrides from HEAD:<config_path> via GraphQL Blob lookup (P-7)."""
        clean = config_path.strip().lstrip("/")
        pure = pathlib.PurePosixPath(clean)
        if not clean or pure.is_absolute() or ".." in pure.parts or "\\" in clean or ":" in clean:
            return None
        data = self._graphql(
            FACTORY_CONFIG_BLOB_QUERY,
            {"owner": self._owner, "name": self._name, "expr": f"HEAD:{pure.as_posix()}"},
        )
        obj = (data.get("repository") or {}).get("object")
        if not isinstance(obj, dict) or not isinstance(obj.get("text"), str):
            return None
        return parse_intake_yaml_block(obj["text"])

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
