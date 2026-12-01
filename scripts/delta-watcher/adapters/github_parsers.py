"""Pure GraphQL response parsers for the GitHub External Delta Watcher adapter.

Converts raw GitHub GraphQL issue, pull request, and comment nodes into normalized
TrackerAdapter dataclasses so adapters/github.py stays focused on transport and caching.
"""
from __future__ import annotations

import re
from typing import Any

from adapters.base import CommentEvent, PullRequestEvent, WorkItem

ISSUE_REF_RE = re.compile(r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?)\s+#(\d+)", re.IGNORECASE)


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
    labels = tuple(
        str(lbl["name"])
        for lbl in ((node.get("labels") or {}).get("nodes") or [])
        if isinstance(lbl, dict) and lbl.get("name")
    )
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
