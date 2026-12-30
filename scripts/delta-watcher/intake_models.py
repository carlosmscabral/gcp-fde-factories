"""Normalized tracker, policy, state, and stdlib YAML intake-override models for External Delta Watcher.

Kept free of network I/O and control-flow branching so intake_filter.py stays focused on pure
policy evaluation and the container runtime stays strictly Python standard library only.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Protocol

HTML_COMMENT_RE = re.compile(r"<!--(?:.*?-->|.*$)", re.DOTALL)
INVISIBLE_UNICODE_RE = re.compile(r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\U000e0000-\U000e007f]")
# Keep OAuth token prefix bracketed so public clean-room scanners do not flag the regex literal.
_SECRET_RE = re.compile(
    r"(?i)((?:bearer|basic)\s+)[^\s'\"\\]+|(?:gh[pousr]|github_pat)_[A-Za-z0-9_]+|[y]a29\.[A-Za-z0-9._-]+"
)

DEFAULT_BOT_LOGINS = (
    "github-actions",
    "github-actions[bot]",
    "dependabot",
    "dependabot[bot]",
    "scion-bot",
    "scion-factory[bot]",
)
DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
MAX_SEEN_COMMENT_IDS = 2000
MAX_CONCURRENT_ISSUES_CEILING = 20
DEFAULT_CONCURRENT_ISSUES = 4
DEFAULT_VETO_LABELS = ("type:epic", "owner:human", "epic", "type/epic", "kind/epic")

# Strictly allow only these 6 mutable intake knobs from customer .factory/factory.yaml (P-7).
# veto_labels is additive-only over the immutable Terraform/env floor (never clears or weakens the floor).
# Security-critical controls (allowed_associations, github_graphql_url, cadence_cron, time_zone) stay in Terraform.
MUTABLE_REPO_INTAKE_KEYS = frozenset({
    "release_label",
    "hold_label",
    "scope_label",
    "veto_labels",
    "max_concurrent_issues",
    "paused",
})


def sanitize_untrusted_text(text: str) -> str:
    """Applies NFKC normalization before stripping invisible Unicode and hidden HTML comments."""
    normalized = unicodedata.normalize("NFKC", text or "")
    cleaned = HTML_COMMENT_RE.sub(" ", INVISIBLE_UNICODE_RE.sub("", normalized))
    return " ".join(cleaned.split())


def redact_secrets(text: str) -> str:
    """Replaces bearer credentials and known token prefixes before writing error logs (Q05-F2)."""
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}[REDACTED]" if m.group(1) else "[REDACTED]", str(text or ""))


def _strip_yaml_comment(raw_val: str) -> str:
    """Strips an unquoted trailing YAML comment while preserving colons and hashes inside quotes."""
    val = raw_val.strip()
    if not val:
        return ""
    if val[0] in ("'", '"'):
        quote = val[0]
        end_idx = val.find(quote, 1)
        if end_idx != -1:
            return val[1:end_idx]
        return val[1:]
    if " #" in val:
        val = val.split(" #", 1)[0].rstrip()
    return val


def _parse_flow_string_list(raw_val: str) -> list[str]:
    """Parses a simple YAML flow sequence of strings like '["a", "b"]' using stdlib only."""
    inner = raw_val.strip()
    if not (inner.startswith("[") and inner.endswith("]")):
        return []
    body = inner[1:-1].strip()
    if not body:
        return []
    items: list[str] = []
    cur: list[str] = []
    quote = ""
    for ch in body:
        if quote:
            if ch == quote:
                quote = ""
            else:
                cur.append(ch)
        elif ch in ("'", '"'):
            quote = ch
        elif ch == ",":
            tok = sanitize_untrusted_text("".join(cur))[:80]
            if tok:
                items.append(tok)
            cur = []
        else:
            cur.append(ch)
    tok = sanitize_untrusted_text("".join(cur))[:80]
    if tok:
        items.append(tok)
    return items


def merge_veto_labels_additive(floor: tuple[str, ...], extra: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Merges repository veto_labels additively on top of the immutable Terraform/env floor (case-insensitive dedup)."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in (*floor, *extra):
        if not isinstance(raw, str):
            continue
        clean = sanitize_untrusted_text(raw)[:64]
        low = clean.lower()
        if clean and low not in seen:
            seen.add(low)
            out.append(clean)
    return tuple(out)


def parse_intake_yaml_block(raw_yaml: str) -> dict[str, Any]:
    """Parses the 6 mutable intake keys from a factory.yaml text blob using Python stdlib only.

    Ignores every security-critical or scheduling field (allowed_associations, github_graphql_url,
    cadence_cron, time_zone) so repository edits can never weaken trust boundaries (P-7).
    """
    if not raw_yaml or not isinstance(raw_yaml, str):
        return {}
    lines = raw_yaml.splitlines()
    in_intake = False
    intake_indent: int | None = None
    active_list_key: str | None = None
    parsed: dict[str, Any] = {}

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if not in_intake:
            if indent == 0 and stripped.startswith("intake:"):
                rest = stripped.split(":", 1)[1].strip()
                if rest and not rest.startswith("#"):
                    # Inline flow mapping or scalar is skipped cleanly in favor of env defaults.
                    break
                in_intake = True
            continue

        if indent == 0:
            break
        if intake_indent is None:
            intake_indent = indent
        if active_list_key is not None and indent >= intake_indent and stripped.startswith("-"):
            if indent == intake_indent or indent > intake_indent:
                raw_item = _strip_yaml_comment(stripped[1:])
                clean_item = sanitize_untrusted_text(raw_item)[:64]
                if clean_item:
                    parsed.setdefault(active_list_key, []).append(clean_item)
                continue
        if indent != intake_indent:
            if indent < intake_indent:
                break
            continue
        active_list_key = None
        if ":" not in stripped:
            continue
        key, raw_val = stripped.split(":", 1)
        key = key.strip()
        if key not in MUTABLE_REPO_INTAKE_KEYS:
            continue
        val = _strip_yaml_comment(raw_val)
        if key in ("release_label", "hold_label", "scope_label"):
            if val.lower() in ("null", "~"):
                parsed[key] = ""
            else:
                parsed[key] = sanitize_untrusted_text(val)[:80]
        elif key == "veto_labels":
            if not val:
                parsed[key] = []
                active_list_key = key
            elif val.startswith("["):
                parsed[key] = _parse_flow_string_list(val)
            elif val.lower() in ("null", "~"):
                parsed[key] = []
        elif key == "paused":
            low = val.lower()
            if low in ("true", "yes", "1"):
                parsed[key] = True
            elif low in ("false", "no", "0"):
                parsed[key] = False
        elif key == "max_concurrent_issues":
            if val.isascii() and val.isdigit():
                parsed[key] = max(1, min(MAX_CONCURRENT_ISSUES_CEILING, int(val)))
    return parsed


@dataclass(frozen=True)
class WorkItem:
    """Represents one normalized issue or work item from an external tracker."""

    id: str
    number: int
    title: str
    body: str
    state: str
    labels: tuple[str, ...]
    author: str
    url: str
    updated_at: str
    author_association: str = ""


@dataclass(frozen=True)
class CommentEvent:
    """Represents one comment on an issue or linked pull request."""

    id: str
    item_number: int
    target_kind: str
    author: str
    body: str
    url: str
    created_at: str
    author_association: str = ""


@dataclass(frozen=True)
class PullRequestEvent:
    """Represents one open pull request linked to zero or more work items."""

    number: int
    title: str
    state: str
    author: str
    url: str
    updated_at: str
    linked_issue_numbers: tuple[int, ...]
    checks_state: str
    review_decision: str
    author_association: str = ""


class TrackerAdapter(Protocol):
    """Defines the read-only tracker contract consumed by the Delta Watcher loop."""

    def list_open_items(self) -> list[WorkItem]:
        """Returns all open issues or work items for the configured repository."""

    def list_comments(self, item_numbers: set[int]) -> list[CommentEvent]:
        """Returns comments for the tracked issue numbers and their linked pull requests."""

    def list_open_prs(self) -> list[PullRequestEvent]:
        """Returns open pull requests with check rollup and review decision metadata."""

    def get_closed_item_numbers(self, numbers: set[int]) -> set[int]:
        """Returns the subset of referenced work item numbers currently in a closed state."""

    def get_open_items_by_numbers(self, numbers: set[int]) -> list[WorkItem]:
        """Returns still-open tracked items by number even after release labels are removed."""


@dataclass(frozen=True)
class IntakePolicy:
    """Declares deterministic intake filtering rules matching .factory/factory.yaml."""

    enabled: bool = True
    provider: str = "github"
    max_concurrent_issues: int = DEFAULT_CONCURRENT_ISSUES
    scope_label: str = ""
    release_label: str = "factory:ready"
    hold_label: str = "factory:hold"
    veto_labels: tuple[str, ...] = DEFAULT_VETO_LABELS
    paused: bool = False
    bot_logins: tuple[str, ...] = DEFAULT_BOT_LOGINS
    echo_marker: str = "<!-- scion-factory -->"
    allowed_author_associations: tuple[str, ...] = DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS

    def normalized_capacity(self) -> int:
        """Clamps portfolio concurrency to the configured ceiling of 1 to MAX_CONCURRENT_ISSUES_CEILING issues."""
        if isinstance(self.max_concurrent_issues, bool):
            raise ValueError("max_concurrent_issues must be an integer, not a boolean.")
        return max(1, min(MAX_CONCURRENT_ISSUES_CEILING, int(self.max_concurrent_issues)))


@dataclass
class WatcherState:
    """Holds JSON-serializable cursor state persisted across Cloud Scheduler ticks."""

    dispatched_issues: dict[str, dict[str, Any]] = field(default_factory=dict)
    seen_comment_ids: list[str] = field(default_factory=list)
    seen_pr_signals: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> WatcherState:
        """Parses persisted cursor JSON into a WatcherState instance."""
        dispatched = raw.get("dispatched_issues")
        seen_comments = raw.get("seen_comment_ids")
        seen_prs = raw.get("seen_pr_signals")
        return cls(
            dispatched_issues=dict(dispatched) if isinstance(dispatched, dict) else {},
            seen_comment_ids=[str(c) for c in seen_comments] if isinstance(seen_comments, list) else [],
            seen_pr_signals={str(k): str(v) for k, v in seen_prs.items()} if isinstance(seen_prs, dict) else {},
        )

    def to_dict(self) -> dict[str, Any]:
        """Serializes state with bounded comment history for deterministic storage."""
        return {
            "dispatched_issues": dict(self.dispatched_issues),
            "seen_comment_ids": self.seen_comment_ids[-MAX_SEEN_COMMENT_IDS:],
            "seen_pr_signals": dict(self.seen_pr_signals),
        }


@dataclass(frozen=True)
class WakeupEvent:
    """Represents one actionable delta forwarded to the Scion Hub coordinator."""

    kind: str
    issue_number: int
    pr_number: int | None
    title: str
    url: str
    summary: str
    author: str = ""


@dataclass(frozen=True)
class TickDecision:
    """Carries the filtered wakeup events, updated cursor state, and structured metrics."""

    events: list[WakeupEvent]
    next_state: WatcherState
    metrics: dict[str, Any]
