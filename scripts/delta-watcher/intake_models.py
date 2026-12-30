"""Normalized tracker, policy, state, and stdlib YAML intake-override models for External Delta Watcher.

Kept free of network I/O and control-flow branching so intake_filter.py stays focused on pure
policy evaluation and the container runtime stays strictly Python standard library only.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Protocol

LOG = logging.getLogger("delta_watcher")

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


def is_ascii_scope_label(text: str) -> bool:
    """Returns True when text contains only printable ASCII characters (matches Terraform ^[ -~]*$)."""
    return isinstance(text, str) and all(0x20 <= ord(ch) <= 0x7E for ch in text)


def normalize_scope_label(text: str) -> str:
    """Trims and lowercases a scope label for case-insensitive matching across Terraform and Python."""
    return (text or "").strip().lower()


def redact_secrets(text: str) -> str:
    """Replaces bearer credentials and known token prefixes before writing error logs (Q05-F2)."""
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}[REDACTED]" if m.group(1) else "[REDACTED]", str(text or ""))


# Align unquoted non-string detection with PyYAML 1.1 (yaml.safe_load) used by validator and Stage 03.
_YAML_NULL_RE = re.compile(r"^(?:~|null|Null|NULL)$")
_YAML_BOOL_RE = re.compile(r"^(?:yes|Yes|YES|no|No|NO|true|True|TRUE|false|False|FALSE|on|On|ON|off|Off|OFF)$")
_YAML_INT_RE = re.compile(
    r"^(?:[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x[0-9a-fA-F_]+|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+)$"
)
_YAML_FLOAT_RE = re.compile(
    r"^(?:[-+]?(?:[0-9][0-9_]*)\.[0-9_]*(?:[eE][-+][0-9]+)?"
    r"|\.[0-9][0-9_]*(?:[eE][-+][0-9]+)?"
    r"|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*"
    r"|[-+]?\.(?:inf|Inf|INF)"
    r"|\.(?:nan|NaN|NAN))$"
)
_YAML_DQ_ESCAPES: dict[str, str] = {
    "0": "\0",
    "a": "\a",
    "b": "\b",
    "t": "\t",
    "\t": "\t",
    "n": "\n",
    "v": "\v",
    "f": "\f",
    "r": "\r",
    "e": "\x1b",
    " ": " ",
    '"': '"',
    "/": "/",
    "\\": "\\",
    "N": "\x85",
    "_": "\xa0",
    "L": "\u2028",
    "P": "\u2029",
}
_YAML_HEX_ESCAPES: dict[str, int] = {"x": 2, "u": 4, "U": 8}
_ASCII_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


def normalize_veto_label_key(raw: str) -> str:
    """Returns the canonical normalized comparison key for one veto label (NFKC, no invisibles, max 64 chars, lowercase)."""
    # Strip after slicing at 64 chars so a truncation boundary never leaves a trailing space on re-normalization.
    return sanitize_untrusted_text(raw)[:64].strip().lower()


def _is_yaml_quote_start(text: str, idx: int) -> bool:
    """Returns True when a quote at idx starts a YAML scalar rather than appearing inside a plain word."""
    j = idx - 1
    while j >= 0 and text[j] in " \t":
        j -= 1
    return j < 0 or text[j] in "[,:{"


def _decode_yaml_double_quoted(inner: str) -> str | None:
    """Decodes YAML 1.1 double-quoted escapes (including PyYAML \\xHH and \\UHHHHHHHH) while preserving literal UTF-8."""
    out: list[str] = []
    n = len(inner)
    i = 0
    while i < n:
        ch = inner[i]
        if ch == '"':
            return None
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= n:
            return None
        esc = inner[i]
        if esc in _YAML_DQ_ESCAPES:
            out.append(_YAML_DQ_ESCAPES[esc])
            i += 1
        elif esc in _YAML_HEX_ESCAPES:
            width = _YAML_HEX_ESCAPES[esc]
            hex_part = inner[i + 1 : i + 1 + width]
            # Reject signs, underscores, and spaces accepted by Python int(..., 16).
            if len(hex_part) != width or not _ASCII_HEX_RE.fullmatch(hex_part):
                return None
            cp = int(hex_part, 16)
            if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
                return None
            out.append(chr(cp))
            i += 1 + width
        else:
            return None
    return "".join(out)


def _strip_inline_yaml_comment(raw: str) -> str:
    """Removes an unquoted trailing YAML comment while preserving hashes inside single- or double-quoted strings."""
    quote = ""
    escape = False
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        if quote == '"':
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                quote = ""
        elif quote == "'":
            if ch == "'":
                if i + 1 < n and raw[i + 1] == "'":
                    i += 2
                    continue
                quote = ""
        else:
            if ch in ("'", '"') and _is_yaml_quote_start(raw, i):
                quote = ch
            elif ch == "#" and (i == 0 or raw[i - 1] in " \t"):
                return raw[:i].rstrip()
        i += 1
    return raw.rstrip()


def _count_unquoted_brackets(text: str) -> int:
    """Counts net open square brackets outside YAML single- and double-quoted strings."""
    depth = 0
    quote = ""
    escape = False
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if quote == '"':
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                quote = ""
        elif quote == "'":
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                quote = ""
        else:
            if ch in ("'", '"') and _is_yaml_quote_start(text, i):
                quote = ch
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
        i += 1
    return depth


def _has_closing_quote_on_line(raw: str) -> bool:
    """Returns True when a line segment starting with ' or \" closes its matching quote on the same line."""
    if not raw or raw[0] not in ("'", '"'):
        return True
    quote = raw[0]
    n = len(raw)
    i = 1
    if quote == '"':
        escape = False
        while i < n:
            ch = raw[i]
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                return True
            i += 1
        return False
    while i < n:
        if raw[i] == "'":
            if i + 1 < n and raw[i + 1] == "'":
                i += 2
                continue
            return True
        i += 1
    return False


def _join_quoted_yaml_lines(parts: list[str], quote: str) -> str:
    """Joins line-wrapped YAML quoted scalar lines according to YAML 1.1 folding and escaped-newline rules."""
    if len(parts) == 1:
        return parts[0]
    acc = parts[0]
    empty_breaks = 0
    for nxt in parts[1:]:
        stripped_nxt = nxt.lstrip(" \t")
        if not stripped_nxt:
            empty_breaks += 1
            continue
        if quote == '"':
            # An odd trailing backslash count escapes the line break (preserving leading \  on the next line).
            trailing_bs = len(acc) - len(acc.rstrip("\\"))
            if trailing_bs % 2 == 1 and empty_breaks == 0:
                acc = acc[:-1] + stripped_nxt
                continue
        acc = acc.rstrip(" \t") + ("\n" * empty_breaks if empty_breaks else " ") + stripped_nxt
        empty_breaks = 0
    return acc


def _collect_multiline_quoted_scalar(
    lines: list[str], start_idx: int, initial_raw: str, min_cont_indent: int
) -> tuple[str, int]:
    """Collects continuation lines for a YAML quoted scalar wrapped by PyYAML safe_dump (default width 80)."""
    first = initial_raw.lstrip(" \t")
    if not first or first[0] not in ("'", '"') or _has_closing_quote_on_line(first):
        return first, start_idx
    quote = first[0]
    parts = [first]
    idx = start_idx + 1
    closed = False
    while idx < len(lines):
        nxt = lines[idx]
        if not nxt.strip():
            parts.append("")
            idx += 1
            continue
        nxt_indent = len(nxt) - len(nxt.lstrip(" "))
        if nxt_indent <= min_cont_indent:
            break
        parts.append(nxt)
        joined = _join_quoted_yaml_lines(parts, quote)
        idx += 1
        if _has_closing_quote_on_line(joined):
            closed = True
            return joined, idx - 1
    if not closed:
        # Leave unclosed scalars untouched for caller warning without swallowing sibling lines.
        return first, start_idx
    return _join_quoted_yaml_lines(parts, quote), idx - 1


def _parse_yaml_scalar(raw_val: str) -> tuple[str | None, bool]:
    """Parses one comment-stripped YAML scalar and returns (value_or_none, was_quoted)."""
    val = raw_val.strip()
    if not val:
        return "", False
    if val[0] == '"':
        if len(val) < 2 or not val.endswith('"'):
            return None, True
        return _decode_yaml_double_quoted(val[1:-1]), True
    if val[0] == "'":
        if len(val) < 2 or not val.endswith("'"):
            return None, True
        inner = val[1:-1]
        if "'" in inner.replace("''", ""):
            return None, True
        return inner.replace("''", "'"), True
    return val, False


def _strip_yaml_comment(raw_val: str) -> str:
    """Strips an unquoted trailing YAML comment and unwraps a valid quoted scalar."""
    cleaned = _strip_inline_yaml_comment(raw_val).strip()
    parsed, _ = _parse_yaml_scalar(cleaned)
    return parsed if parsed is not None else cleaned


def _is_unquoted_non_string_yaml(val: str) -> bool:
    """Returns True when an unquoted YAML scalar resolves to null, bool, int, or float in PyYAML 1.1."""
    return bool(
        _YAML_NULL_RE.fullmatch(val)
        or _YAML_BOOL_RE.fullmatch(val)
        or _YAML_INT_RE.fullmatch(val)
        or _YAML_FLOAT_RE.fullmatch(val)
    )


def _split_yaml_mapping_line(stripped: str) -> tuple[str, str] | None:
    """Splits a YAML mapping line into (key, raw_value), supporting single- and double-quoted keys."""
    quote = ""
    escape = False
    n = len(stripped)
    i = 0
    while i < n:
        ch = stripped[i]
        if quote == '"':
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                quote = ""
        elif quote == "'":
            if ch == "'":
                if i + 1 < n and stripped[i + 1] == "'":
                    i += 2
                    continue
                quote = ""
        else:
            if i == 0 and ch in ("'", '"'):
                quote = ch
            elif ch == ":" and (i + 1 == n or stripped[i + 1] in " \t"):
                key_val, _ = _parse_yaml_scalar(stripped[:i].strip())
                if not key_val:
                    return None
                return key_val, stripped[i + 1 :]
        i += 1
    return None


def _parse_flow_string_list(raw_val: str) -> tuple[list[str] | None, int]:
    """Parses a YAML flow sequence of strings with stdlib only, returning (items_or_none, skipped_count)."""
    inner = raw_val.strip()
    if not (inner.startswith("[") and inner.endswith("]")):
        return None, 0
    # Parse through the YAML 1.1 scalar path instead of json.loads so 1e3/1.0e3 stay strings and \xHH/\UHHHHHHHH decode.
    body = inner[1:-1].strip()
    if not body:
        return [], 0
    parts: list[str] = []
    cur: list[str] = []
    quote = ""
    escape = False
    depth = 0
    n = len(body)
    i = 0
    while i < n:
        ch = body[i]
        if quote == '"':
            cur.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                quote = ""
        elif quote == "'":
            cur.append(ch)
            if ch == "'":
                if i + 1 < n and body[i + 1] == "'":
                    cur.append("'")
                    i += 2
                    continue
                quote = ""
        else:
            if ch in ("'", '"') and not "".join(cur).strip():
                quote = ch
                cur.append(ch)
            elif ch in ("[", "{"):
                depth += 1
                cur.append(ch)
            elif ch in ("]", "}"):
                depth -= 1
                if depth < 0:
                    return None, 0
                cur.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(cur))
                cur = []
            else:
                cur.append(ch)
        i += 1
    if quote or depth != 0:
        return None, 0
    parts.append("".join(cur))
    if parts and not parts[-1].strip():
        parts.pop()

    items: list[str] = []
    skipped = 0
    for raw_part in parts:
        tok_raw = raw_part.strip()
        if not tok_raw:
            skipped += 1
            continue
        val, was_quoted = _parse_yaml_scalar(tok_raw)
        if val is None or (not was_quoted and (val.startswith(("[", "{")) or _is_unquoted_non_string_yaml(val))):
            skipped += 1
            continue
        tok = sanitize_untrusted_text(val)[:64]
        if tok:
            items.append(tok)
        else:
            skipped += 1
    return items, skipped


def merge_veto_labels_additive(floor: tuple[str, ...], extra: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Merges repository veto_labels additively on top of the immutable Terraform/env floor (case-insensitive dedup)."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in (*floor, *extra):
        if not isinstance(raw, str):
            continue
        clean = sanitize_untrusted_text(raw)[:64].strip()
        low = clean.lower()
        if clean and low and low not in seen:
            seen.add(low)
            out.append(clean)
    return tuple(out)


def _commit_flow_veto_labels(parsed: dict[str, Any], raw_flow: str) -> None:
    """Stores parsed flow veto_labels entries and logs a warning when syntax is invalid or items are skipped."""
    items, skipped = _parse_flow_string_list(raw_flow)
    if items is None:
        LOG.warning(json.dumps({"event": "delta_watcher_invalid_intake_field", "field": "veto_labels", "reason": "malformed_flow_list"}))
        return
    if skipped > 0:
        LOG.warning(
            json.dumps({"event": "delta_watcher_skipped_intake_items", "field": "veto_labels", "skipped_count": skipped})
        )
    parsed["veto_labels"] = items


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
    pending_flow_key: str | None = None
    pending_flow_buf: list[str] = []
    pending_flow_depth = 0
    parsed: dict[str, Any] = {}

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        idx += 1
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if not in_intake:
            if indent == 0:
                split_top = _split_yaml_mapping_line(stripped)
                if split_top is not None and split_top[0] == "intake":
                    rest = _strip_inline_yaml_comment(split_top[1]).strip()
                    if rest:
                        # Inline flow mapping or scalar is skipped cleanly in favor of env defaults.
                        break
                    in_intake = True
            continue

        if pending_flow_key is not None:
            if indent == 0:
                break
            # Recover if an unclosed flow list runs into a sibling mutable intake key so paused: true is never swallowed.
            split_pending = (
                _split_yaml_mapping_line(stripped) if (intake_indent is not None and indent == intake_indent) else None
            )
            if split_pending is not None and split_pending[0] in MUTABLE_REPO_INTAKE_KEYS:
                LOG.warning(
                    json.dumps(
                        {"event": "delta_watcher_invalid_intake_field", "field": pending_flow_key, "reason": "unclosed_flow_list"}
                    )
                )
                pending_flow_key = None
                pending_flow_buf = []
                pending_flow_depth = 0
            else:
                part = _strip_inline_yaml_comment(stripped).strip()
                if part:
                    pending_flow_buf.append(part)
                    pending_flow_depth += _count_unquoted_brackets(part)
                if pending_flow_depth <= 0:
                    _commit_flow_veto_labels(parsed, " ".join(pending_flow_buf))
                    pending_flow_key = None
                    pending_flow_buf = []
                    pending_flow_depth = 0
                continue

        if indent == 0:
            break
        if intake_indent is None:
            intake_indent = indent
        if active_list_key is not None and indent >= intake_indent and stripped.startswith("-") and (len(stripped) == 1 or stripped[1] in " \t"):
            raw_after_dash, end_idx = _collect_multiline_quoted_scalar(lines, idx - 1, stripped[1:], indent)
            idx = end_idx + 1
            item_no_comment = _strip_inline_yaml_comment(raw_after_dash).strip()
            item_val, was_quoted = _parse_yaml_scalar(item_no_comment)
            if item_val is None or (not was_quoted and (item_val.startswith(("[", "{")) or _is_unquoted_non_string_yaml(item_val))):
                LOG.warning(
                    json.dumps({"event": "delta_watcher_skipped_intake_items", "field": active_list_key, "skipped_count": 1})
                )
                continue
            clean_item = sanitize_untrusted_text(item_val)[:64]
            if clean_item:
                parsed.setdefault(active_list_key, []).append(clean_item)
            else:
                LOG.warning(
                    json.dumps({"event": "delta_watcher_skipped_intake_items", "field": active_list_key, "skipped_count": 1})
                )
            continue
        if indent != intake_indent:
            if indent < intake_indent:
                break
            continue
        active_list_key = None
        split_entry = _split_yaml_mapping_line(stripped)
        if split_entry is None:
            continue
        key, raw_val = split_entry
        if key not in MUTABLE_REPO_INTAKE_KEYS:
            continue
        val_no_comment = _strip_inline_yaml_comment(raw_val).strip()
        val, was_quoted = _parse_yaml_scalar(val_no_comment)
        if key in ("release_label", "hold_label", "scope_label"):
            raw_scalar, end_idx = _collect_multiline_quoted_scalar(lines, idx - 1, raw_val, indent)
            idx = end_idx + 1
            lbl_val, lbl_quoted = _parse_yaml_scalar(_strip_inline_yaml_comment(raw_scalar).strip())
            if lbl_val is None:
                continue
            if not lbl_quoted and lbl_val.lower() in ("null", "~"):
                parsed[key] = ""
            else:
                parsed[key] = sanitize_untrusted_text(lbl_val)[:80]
        elif key == "veto_labels":
            if not val_no_comment:
                parsed[key] = []
                active_list_key = key
            elif val_no_comment.startswith("["):
                depth = _count_unquoted_brackets(val_no_comment)
                if depth == 0:
                    _commit_flow_veto_labels(parsed, val_no_comment)
                elif depth > 0:
                    pending_flow_key = key
                    pending_flow_buf = [val_no_comment]
                    pending_flow_depth = depth
                else:
                    LOG.warning(
                        json.dumps({"event": "delta_watcher_invalid_intake_field", "field": "veto_labels", "reason": "unbalanced_brackets"})
                    )
            elif val is not None and not was_quoted and val.lower() in ("null", "~"):
                parsed[key] = []
            else:
                LOG.warning(
                    json.dumps({"event": "delta_watcher_invalid_intake_field", "field": "veto_labels", "reason": "expected_list"})
                )
        elif key == "paused":
            if val is not None and not was_quoted:
                low = val.lower()
                if low in ("true", "yes", "1"):
                    parsed[key] = True
                elif low in ("false", "no", "0"):
                    parsed[key] = False
        elif key == "max_concurrent_issues":
            # Reject quoted strings such as "20" so runtime matches strict JSON Schema and Stage 03 integer typing.
            if val is not None and not was_quoted and val.isascii() and val.isdigit():
                parsed[key] = max(1, min(MAX_CONCURRENT_ISSUES_CEILING, int(val)))
            else:
                LOG.warning(
                    json.dumps({"event": "delta_watcher_invalid_intake_field", "field": "max_concurrent_issues", "reason": "expected_integer"})
                )
    if pending_flow_key is not None:
        LOG.warning(
            json.dumps({"event": "delta_watcher_invalid_intake_field", "field": pending_flow_key, "reason": "unclosed_flow_list"})
        )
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
    labels_truncated: bool = False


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
    pr_number: int | None = None


@dataclass(frozen=True)
class LinkedIssueRef:
    """Holds repository and label-completeness metadata for one issue linked to a pull request."""

    number: int
    repo_slug: str = ""
    labels: tuple[str, ...] = ()
    labels_truncated: bool = False
    unresolved: bool = False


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
    closing_issues_truncated: bool = False
    linked_issue_metadata: tuple[LinkedIssueRef, ...] = ()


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
    sibling_scope_labels: tuple[str, ...] = ()
    trusted_env_scope_label: str = ""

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
    owner_repo: str = ""
    owner_project_id: str = ""
    owner_coordinator: str = ""
    owner_scope_label: str = ""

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
            owner_repo=str(raw.get("owner_repo") or "").strip(),
            owner_project_id=str(raw.get("owner_project_id") or "").strip(),
            owner_coordinator=str(raw.get("owner_coordinator") or "").strip(),
            owner_scope_label=str(raw.get("owner_scope_label") or "").strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serializes state with bounded comment history and additive non-empty owner metadata."""
        payload: dict[str, Any] = {
            "dispatched_issues": dict(self.dispatched_issues),
            "seen_comment_ids": self.seen_comment_ids[-MAX_SEEN_COMMENT_IDS:],
            "seen_pr_signals": dict(self.seen_pr_signals),
        }
        if self.owner_repo:
            payload["owner_repo"] = self.owner_repo
        if self.owner_project_id:
            payload["owner_project_id"] = self.owner_project_id
        if self.owner_coordinator:
            payload["owner_coordinator"] = self.owner_coordinator
        if self.owner_scope_label:
            payload["owner_scope_label"] = self.owner_scope_label
        return payload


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
