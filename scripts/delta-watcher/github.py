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
MAX_GITHUB_ISSUE_NUMBER = 2_147_483_647
MAX_BODY_SCOPE_REFS_PER_PR = 50
MAX_BODY_REF_BATCHES_PER_TICK = 10
ISSUE_REF_RE = re.compile(r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?)\s+#(\d{1,10})(?!\d)", re.IGNORECASE)
_SCOPE_REF_TOKEN = r"(?:[A-Za-z0-9-]+/[A-Za-z0-9_.-]+)?#\d{1,10}(?!\d)"
_SCOPE_REF_LIST_RE = re.compile(
    rf"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?)(?:\s*:\s*|\s+)"
    rf"({_SCOPE_REF_TOKEN}(?:(?:\s*,\s*(?:and\s+|&\s+)?|\s+(?:and|&)\s+){_SCOPE_REF_TOKEN})*)",
    re.IGNORECASE,
)
_SCOPE_REF_ITEM_RE = re.compile(r"(?:([A-Za-z0-9-]+/[A-Za-z0-9_.-]+))?#(\d{1,10})(?!\d)")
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
        if isinstance(node, dict) and not isinstance(node.get("number"), bool) and isinstance(node.get("number"), int):
            num = int(node["number"])
            if 1 <= num <= MAX_GITHUB_ISSUE_NUMBER:
                refs.add(num)
    for match in ISSUE_REF_RE.finditer(_strip_markdown_ignored_spans(str(pr_node.get("body") or ""))):
        num = int(match.group(1))
        if 1 <= num <= MAX_GITHUB_ISSUE_NUMBER:
            refs.add(num)
    return tuple(sorted(refs))


def _strip_markdown_ignored_spans(text: str) -> str:
    """Removes closed HTML comments, fenced code blocks, and inline code spans in linear time.

    Leaves unclosed delimiters intact so untrusted PR text cannot hide trailing link references.
    Memoizes failed closing searches so repeated unclosed openers never rescan to EOF.
    """
    out: list[str] = []
    n = len(text)
    i = 0
    no_html_end = False
    no_bt_fence = False
    no_tilde_fence = False
    while i < n:
        ch = text[i]
        if ch == "<" and not no_html_end and text.startswith("<!--", i):
            end = text.find("-->", i + 4)
            if end != -1:
                out.append(" ")
                i = end + 3
                continue
            no_html_end = True
        elif ch == "`" and not no_bt_fence and text.startswith("```", i):
            end = text.find("```", i + 3)
            if end != -1:
                out.append(" ")
                i = end + 3
                continue
            no_bt_fence = True
        elif ch == "~" and not no_tilde_fence and text.startswith("~~~", i):
            end = text.find("~~~", i + 3)
            if end != -1:
                out.append(" ")
                i = end + 3
                continue
            no_tilde_fence = True
        elif ch == "`":
            end = text.find("`", i + 1)
            nl = text.find("\n", i + 1)
            if end != -1 and (nl == -1 or end < nl):
                out.append(" ")
                i = end + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def extract_scope_issue_refs(
    body: str,
    own_repo_lower: str,
    *,
    max_refs: int = MAX_BODY_SCOPE_REFS_PER_PR,
) -> tuple[set[int], bool, bool]:
    """Extracts keyword-led same-repo #N links and flags cross-repo links or cap overflow for scope gating.

    Requires a link keyword (such as Closes, Fixes, Resolves, or Refs) outside HTML comments and code blocks
    so ordinary prose mentions, file paths, and comments do not suppress PR forwarding. Returns
    (same_repo_numbers, has_cross_repo, overflowed).
    """
    raw = str(body or "")
    if not raw:
        return set(), False, False
    cleaned = _strip_markdown_ignored_spans(raw)
    same_repo: set[int] = set()
    has_cross_repo = False
    norm_own = own_repo_lower.strip().lower()
    for list_match in _SCOPE_REF_LIST_RE.finditer(cleaned):
        for item_match in _SCOPE_REF_ITEM_RE.finditer(list_match.group(1)):
            num = int(item_match.group(2))
            if not (1 <= num <= MAX_GITHUB_ISSUE_NUMBER):
                continue
            slug = (item_match.group(1) or "").strip().lower()
            if slug and slug != norm_own:
                has_cross_repo = True
            else:
                same_repo.add(num)
                if len(same_repo) > max_refs:
                    return set(), has_cross_repo, True
    return same_repo, has_cross_repo, False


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
    """Extracts label names, hasNextPage flag, and endCursor, failing closed as truncated when metadata is absent."""
    if not isinstance(conn, dict):
        return (), True, None
    nodes = conn.get("nodes")
    page = conn.get("pageInfo")
    if not isinstance(nodes, list) or not isinstance(page, dict) or not isinstance(page.get("hasNextPage"), bool):
        return (), True, None
    labels = tuple(
        str(lbl["name"])
        for lbl in nodes
        if isinstance(lbl, dict) and lbl.get("name")
    )
    if len(labels) != len(nodes):
        return labels, True, None
    has_next = page["hasNextPage"]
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
    closing_raw = node.get("closingIssuesReferences")
    refs: list[LinkedIssueRef] = []
    if not isinstance(closing_raw, dict):
        closing_truncated = True
        closing_nodes: list[Any] = []
    else:
        c_page = closing_raw.get("pageInfo")
        c_nodes = closing_raw.get("nodes")
        if not isinstance(c_page, dict) or not isinstance(c_page.get("hasNextPage"), bool) or not isinstance(c_nodes, list):
            closing_truncated = True
            closing_nodes = c_nodes if isinstance(c_nodes, list) else []
        else:
            closing_truncated = c_page["hasNextPage"]
            closing_nodes = c_nodes
    for cnode in closing_nodes:
        # Treat null or malformed closing issue nodes (such as inaccessible issues) as truncated fail-closed.
        if not isinstance(cnode, dict) or isinstance(cnode.get("number"), bool) or not isinstance(cnode.get("number"), int):
            closing_truncated = True
            continue
        c_repo = str(((cnode.get("repository") or {}).get("nameWithOwner")) or "").strip()
        c_labels, c_trunc, _ = _extract_label_connection(cnode.get("labels"))
        refs.append(
            LinkedIssueRef(
                number=int(cnode["number"]),
                repo_slug=c_repo,
                labels=c_labels,
                labels_truncated=c_trunc,
                unresolved=(not c_repo),
            )
        )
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

    def _verify_repository_slug(self, data: dict[str, Any]) -> dict[str, Any]:
        """Fails closed when GitHub returns a null, missing, renamed, or mismatched repository object (C3-02, G1)."""
        if not isinstance(data, dict):
            raise RuntimeError(f"GitHub GraphQL returned invalid data envelope for '{self._repo_lower}'.")
        repo = data.get("repository")
        if not isinstance(repo, dict):
            raise RuntimeError(f"GitHub GraphQL returned null or missing repository for '{self._repo_lower}'.")
        actual = str(repo.get("nameWithOwner") or "").strip().lower()
        if not actual or actual != self._repo_lower:
            raise RuntimeError(
                f"GitHub repository slug mismatch: expected '{self._repo_lower}', got '{actual or 'missing'}'."
            )
        return repo

    def _complete_labels(
        self,
        number: int,
        labels_conn: Any,
        *,
        budget: list[int] | None = None,
    ) -> tuple[tuple[str, ...], bool]:
        """Paginates remaining issue labels up to max_label_pages, flagging truncation on missing data, budget exhaustion, overflow, or error."""
        initial, has_next, cursor = _extract_label_connection(labels_conn)
        if not has_next:
            return initial, False
        collected = list(initial)
        for _ in range(self._max_label_pages - 1):
            if not cursor:
                return tuple(collected), True
            if budget is not None:
                if budget[0] <= 0:
                    return tuple(collected), True
                budget[0] -= 1
            try:
                data = self._graphql(
                    ISSUE_LABELS_PAGE_QUERY,
                    {"owner": self._owner, "name": self._name, "number": number, "cursor": cursor},
                )
            except TimeoutError:
                if budget is not None:
                    budget[0] = 0
                return tuple(collected), True
            except Exception:  # noqa: BLE001
                return tuple(collected), True
            issue_node = (data.get("repository") or {}).get("issue")
            if not isinstance(issue_node, dict):
                return tuple(collected), True
            page_labels, has_next, cursor = _extract_label_connection(issue_node.get("labels"))
            collected.extend(page_labels)
            if not has_next:
                return tuple(collected), False
        return tuple(collected), True

    def _parse_body_ref_alias(
        self,
        number: int,
        node: Any,
        *,
        budget: list[int] | None = None,
    ) -> LinkedIssueRef | None:
        """Converts one issueOrPullRequest alias node into LinkedIssueRef, ignoring PRs and missing entries."""
        if node is None:
            return None
        if not isinstance(node, dict):
            return LinkedIssueRef(number=number, repo_slug=self._repo_lower, unresolved=True)
        typename = str(node.get("__typename") or "")
        if typename == "PullRequest":
            return None
        if typename != "Issue":
            return LinkedIssueRef(number=number, repo_slug=self._repo_lower, unresolved=True)
        node_num = node.get("number")
        if isinstance(node_num, bool) or not isinstance(node_num, int) or node_num != number:
            return LinkedIssueRef(number=number, repo_slug=self._repo_lower, unresolved=True)
        labels, truncated = self._complete_labels(number, node.get("labels"), budget=budget)
        return LinkedIssueRef(
            number=number,
            repo_slug=self._repo_lower,
            labels=labels,
            labels_truncated=truncated,
        )

    def _resolve_body_issue_batch(
        self,
        batch: list[int],
        *,
        allow_isolate: bool,
        budget: list[int] | None = None,
    ) -> dict[int, LinkedIssueRef | None]:
        """Resolves one alias batch while ignoring per-alias NOT_FOUND errors and respecting call budget."""
        if budget is not None:
            if budget[0] <= 0:
                return {n: LinkedIssueRef(number=n, repo_slug=self._repo_lower, unresolved=True) for n in batch}
            budget[0] -= 1
        try:
            result, errors = self._graphql_raw(
                build_issue_labels_batch_query(batch),
                {"owner": self._owner, "name": self._name},
            )
        except TimeoutError:
            if budget is not None:
                budget[0] = 0
            return {n: LinkedIssueRef(number=n, repo_slug=self._repo_lower, unresolved=True) for n in batch}
        except Exception:  # noqa: BLE001
            return {n: LinkedIssueRef(number=n, repo_slug=self._repo_lower, unresolved=True) for n in batch}
        repo = self._verify_repository_slug(result)
        alias_set = {f"i{n}" for n in batch}
        not_found: set[str] = set()
        failed: set[str] = set()
        unscoped_error = False
        for err in errors:
            if not isinstance(err, dict):
                unscoped_error = True
                continue
            path = err.get("path")
            err_type = str(err.get("type") or "").upper()
            if isinstance(path, list) and len(path) >= 2 and path[0] == "repository" and path[1] in alias_set:
                if len(path) == 2 and err_type == "NOT_FOUND":
                    not_found.add(str(path[1]))
                else:
                    failed.add(str(path[1]))
            else:
                unscoped_error = True
        if unscoped_error:
            can_isolate = allow_isolate and len(batch) > 1 and (budget is None and len(batch) <= 20 or (budget is not None and len(batch) <= budget[0]))
            if can_isolate:
                isolated: dict[int, LinkedIssueRef | None] = {}
                for n in batch:
                    isolated.update(self._resolve_body_issue_batch([n], allow_isolate=False, budget=budget))
                return isolated
            return {n: LinkedIssueRef(number=n, repo_slug=self._repo_lower, unresolved=True) for n in batch}
        out: dict[int, LinkedIssueRef | None] = {}
        for n in batch:
            alias = f"i{n}"
            if alias in failed or alias not in repo:
                out[n] = LinkedIssueRef(number=n, repo_slug=self._repo_lower, unresolved=True)
            elif alias in not_found:
                if repo.get(alias) is None:
                    out[n] = None
                else:
                    out[n] = LinkedIssueRef(number=n, repo_slug=self._repo_lower, unresolved=True)
            else:
                out[n] = self._parse_body_ref_alias(n, repo.get(alias), budget=budget)
        return out

    def _resolve_body_issue_refs(self, numbers: set[int]) -> dict[int, LinkedIssueRef | None]:
        """Resolves PR-body #N references via bounded issueOrPullRequest batches, marking excess or errors unresolved."""
        if not numbers:
            return {}
        resolved: dict[int, LinkedIssueRef | None] = {}
        budget = [MAX_BODY_REF_BATCHES_PER_TICK]
        sorted_nums = sorted(numbers)
        for start in range(0, len(sorted_nums), 50):
            batch = sorted_nums[start : start + 50]
            if budget[0] <= 0:
                for n in batch:
                    resolved[n] = LinkedIssueRef(number=n, repo_slug=self._repo_lower, unresolved=True)
                continue
            resolved.update(self._resolve_body_issue_batch(batch, allow_isolate=True, budget=budget))
        return resolved

    def _graphql_raw(self, query: str, variables: dict[str, Any]) -> tuple[dict[str, Any], list[Any]]:
        """Posts one GraphQL query and returns (data_dict, errors_list) without raising on partial GraphQL errors."""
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
        payload = self._http_post(self._api_url, {"query": query, "variables": variables}, headers, self._timeout)
        if not isinstance(payload, dict):
            raise RuntimeError("GitHub GraphQL returned a non-object JSON payload.")
        raw_errors = payload.get("errors")
        if raw_errors is None:
            errors: list[Any] = []
        elif isinstance(raw_errors, list):
            errors = raw_errors
        else:
            errors = [raw_errors]
        raw_data = payload.get("data")
        return (raw_data if isinstance(raw_data, dict) else {}), errors

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        """Executes one GraphQL query, failing closed on any GraphQL error or missing/mismatched repository."""
        result, errors = self._graphql_raw(query, variables)
        if errors:
            first = errors[0]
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
            conn = (data.get("repository") or {}).get("issues")
            if not isinstance(conn, dict) or not isinstance(conn.get("nodes"), list) or not isinstance(conn.get("pageInfo"), dict):
                raise RuntimeError("GitHub GraphQL returned incomplete issues connection.")
            for node in conn["nodes"]:
                if not isinstance(node, dict):
                    raise RuntimeError("GitHub GraphQL returned a null or non-object issue node.")
                item, node_comments = parse_issue_node(node)
                if item.labels_truncated:
                    full_labels, still_trunc = self._complete_labels(item.number, node.get("labels"))
                    item = replace(item, labels=full_labels, labels_truncated=still_trunc)
                items.append(item)
                issue_cache[item.number] = node_comments
            page = conn["pageInfo"]
            if not isinstance(page.get("hasNextPage"), bool):
                raise RuntimeError("GitHub GraphQL returned issues pageInfo without boolean hasNextPage.")
            if not page["hasNextPage"]:
                break
            if not page.get("endCursor"):
                raise RuntimeError("GitHub GraphQL returned issues hasNextPage=true without endCursor.")
            cursor = str(page["endCursor"])
        return items

    def list_open_prs(self, *, relevant_issue_numbers: set[int] | None = None) -> list[PullRequestEvent]:
        """Fetches open pull requests, linked-issue scope metadata, and caches recent comments by linked issue."""
        raw_entries: list[tuple[PullRequestEvent, tuple[int, ...], list[Any], dict[str, Any]]] = []
        pr_cache = self._pr_cache()
        pr_cache.clear()
        cursor: str | None = None
        for _ in range(self._max_pages):
            data = self._graphql(OPEN_PRS_QUERY, {"owner": self._owner, "name": self._name, "cursor": cursor})
            conn = (data.get("repository") or {}).get("pullRequests")
            if not isinstance(conn, dict) or not isinstance(conn.get("nodes"), list) or not isinstance(conn.get("pageInfo"), dict):
                raise RuntimeError("GitHub GraphQL returned incomplete pullRequests connection.")
            for node in conn["nodes"]:
                if not isinstance(node, dict):
                    raise RuntimeError("GitHub GraphQL returned a null or non-object pull request node.")
                pr, linked, raw_comments = parse_pr_node(node)
                raw_entries.append((pr, linked, raw_comments, node))
            page = conn["pageInfo"]
            if not isinstance(page.get("hasNextPage"), bool):
                raise RuntimeError("GitHub GraphQL returned pullRequests pageInfo without boolean hasNextPage.")
            if not page["hasNextPage"]:
                break
            if not page.get("endCursor"):
                raise RuntimeError("GitHub GraphQL returned pullRequests hasNextPage=true without endCursor.")
            cursor = str(page["endCursor"])

        body_scope_refs: dict[int, tuple[set[int], bool, bool]] = {}
        body_only_nums: set[int] = set()
        if self._resolve_pr_issue_labels:
            for pr, linked, _, node in raw_entries:
                if not linked or pr.closing_issues_truncated:
                    continue
                if relevant_issue_numbers is not None and not (set(linked) & relevant_issue_numbers):
                    continue
                all_closing_nums = {ref.number for ref in pr.linked_issue_metadata if ref.number > 0}
                same_repo_closing = {
                    ref.number
                    for ref in pr.linked_issue_metadata
                    if ref.repo_slug and ref.repo_slug.strip().lower() == self._repo_lower
                }
                same_nums, has_cross, overflowed = extract_scope_issue_refs(str(node.get("body") or ""), self._repo_lower)
                if not has_cross and not overflowed:
                    # Ensure every non-closing delivery-eligible body link is included in the verified scope set (R3-G1).
                    extra_linked = set(linked) - all_closing_nums
                    if extra_linked:
                        same_nums = same_nums | extra_linked
                        if len(same_nums) > MAX_BODY_SCOPE_REFS_PER_PR:
                            same_nums, overflowed = set(), True
                body_scope_refs[pr.number] = (same_nums, has_cross, overflowed)
                if not has_cross and not overflowed:
                    body_only_nums.update(same_nums - same_repo_closing)
        resolved_body = self._resolve_body_issue_refs(body_only_nums) if body_only_nums else {}

        prs: list[PullRequestEvent] = []
        for pr, linked, raw_comments, node in raw_entries:
            if self._resolve_pr_issue_labels and pr.number in body_scope_refs:
                closing_nodes = {
                    int(cn["number"]): cn
                    for cn in (((node.get("closingIssuesReferences") or {}).get("nodes")) or [])
                    if isinstance(cn, dict)
                    and not isinstance(cn.get("number"), bool)
                    and isinstance(cn.get("number"), int)
                    and bool((cn.get("repository") or {}).get("nameWithOwner"))
                    and str(cn["repository"]["nameWithOwner"]).strip().lower() == self._repo_lower
                }
                enriched_refs: list[LinkedIssueRef] = []
                seen_same_repo: set[int] = set()
                for ref in pr.linked_issue_metadata:
                    is_same = bool(ref.repo_slug) and ref.repo_slug.strip().lower() == self._repo_lower
                    if is_same:
                        seen_same_repo.add(ref.number)
                        if ref.labels_truncated and ref.number in closing_nodes:
                            full_labels, still_trunc = self._complete_labels(ref.number, closing_nodes[ref.number].get("labels"))
                            ref = replace(ref, labels=full_labels, labels_truncated=still_trunc)
                    enriched_refs.append(ref)
                same_nums, has_cross, overflowed = body_scope_refs[pr.number]
                if has_cross:
                    # Mark cross-repo body link unresolved without using a valid repo slug sentinel (R2-G3).
                    enriched_refs.append(LinkedIssueRef(number=0, repo_slug="", unresolved=True))
                elif not overflowed:
                    for n in sorted(same_nums):
                        if n in seen_same_repo:
                            continue
                        body_ref = resolved_body.get(n)
                        if body_ref is not None:
                            enriched_refs.append(body_ref)
                pr = replace(
                    pr,
                    linked_issue_metadata=tuple(enriched_refs),
                    closing_issues_truncated=(pr.closing_issues_truncated or overflowed),
                )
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
