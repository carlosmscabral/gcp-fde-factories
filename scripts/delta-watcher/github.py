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
from dataclasses import replace
from typing import Any, Callable

from intake_models import (
    CommentEvent,
    LinkedIssueRef,
    PullRequestEvent,
    WorkItem,
    parse_intake_yaml_block,
)
from runtime_io import urlopen_with_retry

DEFAULT_GRAPHQL_URL = "https://api.github.com/graphql"
MAX_LABEL_PAGES = 10
ISSUE_REF_RE = re.compile(r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?)\s+#(\d+)", re.IGNORECASE)
HttpPostFn = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]

OPEN_ISSUES_QUERY = """
query($owner: String!, $name: String!, $cursor: String, $labels: [String!]) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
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
        labels(first: 100) { pageInfo { hasNextPage endCursor } nodes { name } }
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

ISSUE_LABELS_PAGE_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    issue(number: $number) {
      labels(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes { name }
      }
    }
  }
}
"""

OPEN_PRS_QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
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
        closingIssuesReferences(first: 10) {
          pageInfo { hasNextPage }
          nodes {
            repository { nameWithOwner }
            number
            labels(first: 100) { pageInfo { hasNextPage endCursor } nodes { name } }
          }
        }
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
    nameWithOwner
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
          labels(first: 100) {{ pageInfo {{ hasNextPage endCursor }} nodes {{ name }} }}
          comments(last: 20) {{ nodes {{ id body url createdAt authorAssociation author {{ login }} }} }}
        }} }}"""
        for n in numbers
    )
    return f"query($owner: String!, $name: String!) {{ repository(owner: $owner, name: $name) {{ nameWithOwner {aliases} }} }}"


def build_issue_labels_batch_query(numbers: list[int]) -> str:
    """Builds one aliased GraphQL batch query resolving labels for PR-body issue references via issueOrPullRequest."""
    aliases = "\n".join(
        f"""i{n}: issueOrPullRequest(number: {n}) {{
          __typename
          ... on Issue {{
            number
            labels(first: 100) {{ pageInfo {{ hasNextPage endCursor }} nodes {{ name }} }}
          }}
        }}"""
        for n in numbers
    )
    return f"query($owner: String!, $name: String!) {{ repository(owner: $owner, name: $name) {{ nameWithOwner {aliases} }} }}"


def build_closed_items_query(numbers: list[int]) -> str:
    """Builds one aliased GraphQL batch query checking closed states for dependency numbers."""
    aliases = "\n".join(
        f"i{n}: issueOrPullRequest(number: {n}) {{ ... on Issue {{ number state }} }}"
        for n in numbers
    )
    return f"query($owner: String!, $name: String!) {{ repository(owner: $owner, name: $name) {{ nameWithOwner {aliases} }} }}"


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


def parse_comments(
    nodes: list[Any],
    item_number: int,
    target_kind: str,
    *,
    pr_number: int | None = None,
) -> list[CommentEvent]:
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
            pr_number=pr_number,
        )
        for c in nodes
        if isinstance(c, dict) and c.get("id")
    ]


def _extract_label_connection(conn: Any) -> tuple[tuple[str, ...], bool, str | None]:
    """Extracts label names, hasNextPage flag, and endCursor from a GraphQL label connection."""
    if not isinstance(conn, dict):
        return (), False, None
    labels = tuple(
        str(lbl["name"])
        for lbl in (conn.get("nodes") or [])
        if isinstance(lbl, dict) and lbl.get("name")
    )
    page = conn.get("pageInfo") if isinstance(conn.get("pageInfo"), dict) else {}
    has_next = bool(page.get("hasNextPage"))
    end_cursor = str(page["endCursor"]) if page.get("endCursor") else None
    return labels, has_next, end_cursor


def parse_issue_node(node: dict[str, Any]) -> tuple[WorkItem, list[CommentEvent]]:
    """Normalizes one GraphQL Issue node into a WorkItem and its recent CommentEvent list."""
    num = int(node["number"])
    labels, labels_truncated, _ = _extract_label_connection(node.get("labels"))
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
    closing_conn = node.get("closingIssuesReferences") if isinstance(node.get("closingIssuesReferences"), dict) else {}
    closing_truncated = bool((closing_conn.get("pageInfo") or {}).get("hasNextPage"))
    refs: list[LinkedIssueRef] = []
    for cnode in closing_conn.get("nodes") or []:
        if not isinstance(cnode, dict) or not isinstance(cnode.get("number"), int):
            continue
        c_repo = str(((cnode.get("repository") or {}).get("nameWithOwner")) or "").strip()
        c_labels, c_trunc, _ = _extract_label_connection(cnode.get("labels"))
        refs.append(LinkedIssueRef(number=int(cnode["number"]), repo_slug=c_repo, labels=c_labels, labels_truncated=c_trunc))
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
        closing_issues_truncated=closing_truncated,
        linked_issue_metadata=tuple(refs),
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
        resolve_pr_issue_labels: bool = False,
        max_label_pages: int = MAX_LABEL_PAGES,
    ) -> None:
        parts = repo_slug.strip().split("/")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError(f"Invalid GitHub repository slug: '{repo_slug}'. Expected 'owner/repo'.")
        self._owner, self._name = parts[0], parts[1]
        self._repo_lower = f"{self._owner}/{self._name}".lower()
        self._token = token
        self._api_url = api_url
        self._max_pages = max(1, max_pages)
        self._max_label_pages = max(1, max_label_pages)
        self._timeout = timeout
        self._http_post = http_post or _default_http_post
        self._filter_labels = tuple(lbl.strip() for lbl in filter_labels if lbl and lbl.strip())
        self._resolve_pr_issue_labels = bool(resolve_pr_issue_labels)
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

    def _verify_repository_slug(self, data: dict[str, Any]) -> None:
        """Fails closed when GitHub resolves a renamed or mismatched repository alias (C3-02)."""
        repo = data.get("repository")
        if not isinstance(repo, dict):
            return
        actual = str(repo.get("nameWithOwner") or "").strip().lower()
        if not actual or actual != self._repo_lower:
            raise RuntimeError(
                f"GitHub repository slug mismatch: expected '{self._repo_lower}', got '{actual or 'missing'}'."
            )

    def _complete_labels(self, number: int, labels_conn: Any) -> tuple[tuple[str, ...], bool]:
        """Paginates remaining issue labels up to max_label_pages, flagging truncation on overflow or error (G06)."""
        initial, has_next, cursor = _extract_label_connection(labels_conn)
        if not has_next:
            return initial, False
        collected = list(initial)
        for _ in range(self._max_label_pages - 1):
            if not cursor:
                return tuple(collected), True
            try:
                data = self._graphql(
                    ISSUE_LABELS_PAGE_QUERY,
                    {"owner": self._owner, "name": self._name, "number": number, "cursor": cursor},
                )
            except Exception:  # noqa: BLE001
                return tuple(collected), True
            issue_node = (data.get("repository") or {}).get("issue") or {}
            page_labels, has_next, cursor = _extract_label_connection(issue_node.get("labels"))
            collected.extend(page_labels)
            if not has_next:
                return tuple(collected), False
        return tuple(collected), True

    def _resolve_body_issue_refs(self, numbers: set[int]) -> dict[int, LinkedIssueRef | None]:
        """Resolves PR-body #N references via issueOrPullRequest, ignoring PRs/missing and flagging errors unresolved."""
        if not numbers:
            return {}
        resolved: dict[int, LinkedIssueRef | None] = {}
        sorted_nums = sorted(numbers)
        for start in range(0, len(sorted_nums), 50):
            batch = sorted_nums[start : start + 50]
            try:
                data = self._graphql(
                    build_issue_labels_batch_query(batch),
                    {"owner": self._owner, "name": self._name},
                )
            except Exception:  # noqa: BLE001
                for n in batch:
                    resolved[n] = LinkedIssueRef(number=n, repo_slug=self._repo_lower, unresolved=True)
                continue
            repo = data.get("repository") or {}
            for n in batch:
                node = repo.get(f"i{n}")
                if node is None:
                    resolved[n] = None
                    continue
                if not isinstance(node, dict):
                    resolved[n] = LinkedIssueRef(number=n, repo_slug=self._repo_lower, unresolved=True)
                    continue
                typename = str(node.get("__typename") or "")
                if typename and typename != "Issue":
                    resolved[n] = None
                    continue
                if not isinstance(node.get("number"), int):
                    resolved[n] = None
                    continue
                labels, truncated = self._complete_labels(n, node.get("labels"))
                resolved[n] = LinkedIssueRef(
                    number=n,
                    repo_slug=self._repo_lower,
                    labels=labels,
                    labels_truncated=truncated,
                )
        return resolved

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
        result = data.get("data") or {}
        self._verify_repository_slug(result)
        return result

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
                if item.labels_truncated:
                    full_labels, still_trunc = self._complete_labels(item.number, node.get("labels"))
                    item = replace(item, labels=full_labels, labels_truncated=still_trunc)
                items.append(item)
                issue_cache[item.number] = node_comments
            page = conn.get("pageInfo") or {}
            if not page.get("hasNextPage") or not page.get("endCursor"):
                break
            cursor = str(page["endCursor"])
        return items

    def list_open_prs(self) -> list[PullRequestEvent]:
        """Fetches open pull requests, linked-issue scope metadata, and caches recent comments by linked issue."""
        raw_entries: list[tuple[PullRequestEvent, tuple[int, ...], list[Any], dict[str, Any]]] = []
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
                raw_entries.append((pr, linked, raw_comments, node))
            page = conn.get("pageInfo") or {}
            if not page.get("hasNextPage") or not page.get("endCursor"):
                break
            cursor = str(page["endCursor"])

        body_only_nums: set[int] = set()
        if self._resolve_pr_issue_labels:
            for pr, _, _, node in raw_entries:
                same_repo_closing = {
                    ref.number
                    for ref in pr.linked_issue_metadata
                    if not ref.repo_slug or ref.repo_slug.strip().lower() == self._repo_lower
                }
                body_nums = {int(m.group(1)) for m in ISSUE_REF_RE.finditer(str(node.get("body") or ""))}
                body_only_nums.update(body_nums - same_repo_closing)
        resolved_body = self._resolve_body_issue_refs(body_only_nums) if body_only_nums else {}

        prs: list[PullRequestEvent] = []
        for pr, linked, raw_comments, node in raw_entries:
            if self._resolve_pr_issue_labels:
                closing_nodes = {
                    int(cn["number"]): cn
                    for cn in (((node.get("closingIssuesReferences") or {}).get("nodes")) or [])
                    if isinstance(cn, dict)
                    and isinstance(cn.get("number"), int)
                    and (not ((cn.get("repository") or {}).get("nameWithOwner")) or str(cn["repository"]["nameWithOwner"]).strip().lower() == self._repo_lower)
                }
                enriched_refs: list[LinkedIssueRef] = []
                seen_same_repo: set[int] = set()
                for ref in pr.linked_issue_metadata:
                    is_same = not ref.repo_slug or ref.repo_slug.strip().lower() == self._repo_lower
                    if is_same:
                        seen_same_repo.add(ref.number)
                        if ref.labels_truncated and ref.number in closing_nodes:
                            full_labels, still_trunc = self._complete_labels(ref.number, closing_nodes[ref.number].get("labels"))
                            ref = replace(ref, labels=full_labels, labels_truncated=still_trunc)
                    enriched_refs.append(ref)
                body_nums = {int(m.group(1)) for m in ISSUE_REF_RE.finditer(str(node.get("body") or ""))}
                for n in sorted(body_nums):
                    if n in seen_same_repo:
                        continue
                    body_ref = resolved_body.get(n)
                    if body_ref is not None:
                        enriched_refs.append(body_ref)
                pr = replace(pr, linked_issue_metadata=tuple(enriched_refs))
            prs.append(pr)
            for issue_num in linked:
                pr_cache.setdefault(issue_num, []).extend(parse_comments(raw_comments, issue_num, "pr", pr_number=pr.number))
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
        sorted_nums = sorted(numbers)
        found: list[WorkItem] = []
        for start in range(0, len(sorted_nums), 50):
            batch = sorted_nums[start : start + 50]
            data = self._graphql(build_open_issues_by_numbers_query(batch), {"owner": self._owner, "name": self._name})
            repo = data.get("repository") or {}
            for n in batch:
                node = repo.get(f"i{n}")
                if not isinstance(node, dict) or str(node.get("state") or "").upper() != "OPEN":
                    continue
                item, node_comments = parse_issue_node(node)
                if item.labels_truncated:
                    full_labels, still_trunc = self._complete_labels(item.number, node.get("labels"))
                    item = replace(item, labels=full_labels, labels_truncated=still_trunc)
                found.append(item)
                issue_cache[item.number] = node_comments
        return found

    def get_closed_item_numbers(self, numbers: set[int]) -> set[int]:
        """Queries GitHub in aliased GraphQL batches to check which dependencies are closed."""
        if not numbers:
            return set()
        sorted_nums = sorted(numbers)
        closed: set[int] = set()
        for start in range(0, len(sorted_nums), 50):
            batch = sorted_nums[start : start + 50]
            data = self._graphql(build_closed_items_query(batch), {"owner": self._owner, "name": self._name})
            repo = data.get("repository") or {}
            closed.update(
                n
                for n in batch
                if isinstance(repo.get(f"i{n}"), dict) and str(repo[f"i{n}"].get("state") or "").upper() == "CLOSED"
            )
        return closed
