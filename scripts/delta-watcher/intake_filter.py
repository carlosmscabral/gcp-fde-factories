"""Pure deterministic intake filtering and coordinator wakeup policy.

Evaluates explicit PO opt-in, veto and pause gates, dependency satisfaction, SEP
portfolio concurrency caps, and anti-echo comment/PR rules at zero LLM tokens.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Any

from intake_models import (
    DEFAULT_BOT_LOGINS,
    INVISIBLE_UNICODE_RE,
    MAX_SEEN_COMMENT_IDS,
    CommentEvent,
    IntakePolicy,
    PullRequestEvent,
    TickDecision,
    WakeupEvent,
    WatcherState,
    WorkItem,
    normalize_scope_label,
    normalize_veto_label_key,
    sanitize_untrusted_text,
)

LOG = logging.getLogger("delta_watcher.filter")

# Tolerates LLM spacing, casing, NFKC compatibility forms, and HTML-escaped brackets on the canonical marker (M4).
_DEFAULT_ECHO_MARKER_RE = re.compile(r"(?:<|&lt;)!--\s*scion-factory\s*--(?:>|&gt;)", re.IGNORECASE)

DEPENDS_ON_RE = re.compile(r"\bdepends\s+on\s+#(\d+)\b", re.IGNORECASE)
WAVE_LABEL_RE = re.compile(r"^wave[-_:]?(\d+)$", re.IGNORECASE)
PRIORITY_RANK = {
    "priority:p0": 0,
    "priority:critical": 0,
    "priority:p1": 1,
    "priority:high": 1,
    "priority:p2": 2,
    "priority:medium": 2,
    "priority:p3": 3,
    "priority:low": 3,
}

__all__ = [
    "DEFAULT_BOT_LOGINS",
    "IntakePolicy",
    "TickDecision",
    "WakeupEvent",
    "WatcherState",
    "evaluate_tick",
    "parse_dependencies",
    "sanitize_untrusted_text",
]


def _is_trusted_association(author_association: str, policy: IntakePolicy) -> bool:
    """Allows trusted repo roles and fails closed on empty allowlists or untrusted associations (ADV-L21)."""
    allowed = {a.strip().upper() for a in policy.allowed_author_associations if a.strip()}
    if not allowed:
        return False
    assoc = author_association.strip().upper()
    return bool(assoc) and assoc in allowed


def parse_dependencies(body: str) -> set[int]:
    """Extracts all referenced work item numbers from 'Depends on #N' clauses."""
    return {int(match.group(1)) for match in DEPENDS_ON_RE.finditer(body or "")}


def _priority_sort_key(item: WorkItem) -> tuple[int, int, int]:
    """Orders eligible items deterministically by priority label, wave label, then ID."""
    lowered = [lbl.strip().lower() for lbl in item.labels]
    prio = min((PRIORITY_RANK[lbl] for lbl in lowered if lbl in PRIORITY_RANK), default=99)
    wave_nums = [int(m.group(1)) for lbl in lowered if (m := WAVE_LABEL_RE.match(lbl))]
    wave = min(wave_nums) if wave_nums else 999
    return (prio, wave, item.number)


def _is_echo_comment(comment: CommentEvent, policy: IntakePolicy) -> bool:
    """Returns True when a comment originates from a bot or carries the anti-echo marker (NFKC-tolerant, M4)."""
    author = comment.author.strip().lower()
    if not author or author.endswith("[bot]"):
        return True
    if author in {b.strip().lower() for b in policy.bot_logins}:
        return True
    if not policy.echo_marker:
        return False
    raw_body = comment.body or ""
    if policy.echo_marker in raw_body:
        return True
    normalized = INVISIBLE_UNICODE_RE.sub("", unicodedata.normalize("NFKC", raw_body))
    if policy.echo_marker.strip().lower() == "<!-- scion-factory -->":
        return bool(_DEFAULT_ECHO_MARKER_RE.search(normalized))
    return policy.echo_marker in normalized


def _is_cross_scope_pr(
    pr: PullRequestEvent,
    sibling_set: frozenset[str],
    own_scope: str,
    norm_repo: str,
    open_by_num: dict[int, WorkItem],
) -> bool:
    """Returns True when a PR touches a sibling scope, another repository, or truncated/unresolved linked metadata."""
    if pr.closing_issues_truncated:
        return True
    for ref in pr.linked_issue_metadata:
        ref_repo = (ref.repo_slug or "").strip().lower()
        if ref_repo and norm_repo and ref_repo != norm_repo:
            return True
        if ref.unresolved or ref.labels_truncated:
            return True
        ref_labels = {normalize_scope_label(lbl) for lbl in ref.labels if lbl.strip()}
        if (ref_labels & sibling_set) - {own_scope}:
            return True
    # Also inspect any already-fetched open linked issues when callers construct PullRequestEvent directly.
    for num in pr.linked_issue_numbers:
        item = open_by_num.get(num)
        if item is None:
            continue
        if item.labels_truncated:
            return True
        item_labels = {normalize_scope_label(lbl) for lbl in item.labels if lbl.strip()}
        if (item_labels & sibling_set) - {own_scope}:
            return True
    return False


def _next_watcher_state(
    state: WatcherState,
    active_dispatched: dict[str, dict[str, Any]],
    seen_comments: list[str],
    pr_signals: dict[str, str],
) -> WatcherState:
    """Builds the next WatcherState while preserving additive cursor owner metadata."""
    return WatcherState(
        dispatched_issues=active_dispatched,
        seen_comment_ids=seen_comments,
        seen_pr_signals=pr_signals,
        owner_repo=state.owner_repo,
        owner_project_id=state.owner_project_id,
        owner_coordinator=state.owner_coordinator,
        owner_scope_label=state.owner_scope_label,
    )


def evaluate_tick(
    policy: IntakePolicy,
    state: WatcherState,
    open_items: list[WorkItem],
    comments: list[CommentEvent],
    open_prs: list[PullRequestEvent],
    closed_dependency_numbers: set[int] | None = None,
    *,
    repo_slug: str = "",
) -> TickDecision:
    """Evaluates tracker snapshots against IntakePolicy and returns wakeup events and next state."""
    closed_deps = set(closed_dependency_numbers or set())
    open_by_num = {item.number: item for item in open_items}
    skipped: dict[str, int] = {}

    def _bump(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    # Retain only dispatched issues that remain open so closed issues release capacity slots.
    active_dispatched: dict[str, dict[str, Any]] = {
        k: dict(v)
        for k, v in state.dispatched_issues.items()
        if k.isdigit() and int(k) in open_by_num
    }
    seen_comment_set = set(state.seen_comment_ids)
    next_seen_comments = list(state.seen_comment_ids)
    open_pr_nums = {str(pr.number) for pr in open_prs}
    next_pr_signals = {k: v for k, v in state.seen_pr_signals.items() if k in open_pr_nums}
    events: list[WakeupEvent] = []
    dispatched_now: list[int] = []

    if not policy.enabled:
        return TickDecision(
            events=[],
            next_state=_next_watcher_state(state, active_dispatched, next_seen_comments, next_pr_signals),
            metrics={
                "scanned_items": len(open_items),
                "eligible_items": 0,
                "dispatched_ids": [],
                "skipped_reasons": {"intake_disabled": len(open_items)},
                "active_dispatched": sorted(int(k) for k in active_dispatched),
            },
        )

    sibling_set = frozenset(normalize_scope_label(s) for s in policy.sibling_scope_labels if s and s.strip())
    own_scope = normalize_scope_label(policy.trusted_env_scope_label) if sibling_set else ""
    eff_scope = normalize_scope_label(policy.scope_label)
    norm_repo = repo_slug.strip().lower()

    # Defense-in-depth: fail closed before reading/forwarding anything if sibling mode lacks a trusted own scope in S.
    if sibling_set and (not own_scope or own_scope not in sibling_set):
        LOG.error(json.dumps({"event": "scope_misconfigured", "own_scope": own_scope, "sibling_count": len(sibling_set)}))
        for item in open_items:
            if str(item.number) not in active_dispatched:
                _bump("scope_misconfigured")
        return TickDecision(
            events=[],
            next_state=_next_watcher_state(state, active_dispatched, next_seen_comments, next_pr_signals),
            metrics={
                "scanned_items": len(open_items),
                "eligible_items": 0,
                "dispatched_ids": [],
                "skipped_reasons": skipped or {"scope_misconfigured": 1},
                "active_dispatched": sorted(int(k) for k in active_dispatched),
            },
        )

    # 0. Re-check label completeness and sibling scope on active_dispatched before counting WIP or forwarding events (C3-01, G04).
    suspended_active: set[int] = set()
    released_transferred: set[int] = set()
    for key in list(active_dispatched):
        num = int(key)
        item = open_by_num[num]
        if item.labels_truncated:
            suspended_active.add(num)
            _bump("truncated_labels")
            continue
        if sibling_set:
            matches = {normalize_scope_label(lbl) for lbl in item.labels if lbl.strip()} & sibling_set
            if matches == {own_scope}:
                continue
            if not matches:
                suspended_active.add(num)
                _bump("active_missing_scope")
            elif own_scope in matches:
                suspended_active.add(num)
                _bump("ambiguous_scope_label")
            else:
                del active_dispatched[key]
                released_transferred.add(num)
                _bump("scope_transferred")

    # 1. Select newly eligible open issues under default-deny opt-in, scope, veto, and dependency gates.
    release_lbl = policy.release_label.strip().lower()
    hold_lbl = policy.hold_label.strip().lower()
    veto_lbls = {k for lbl in policy.veto_labels if (k := normalize_veto_label_key(lbl))}
    candidates: list[WorkItem] = []

    for item in open_items:
        if str(item.number) in active_dispatched or item.number in released_transferred:
            continue
        lowered = {lbl.strip().lower() for lbl in item.labels}
        if release_lbl not in lowered:
            _bump("missing_release_label")
            continue
        if sibling_set:
            matches = lowered & sibling_set
            if not matches:
                _bump("missing_scope_label")
                continue
            if matches != {own_scope}:
                _bump("ambiguous_scope_label" if len(matches) >= 2 else "other_scope")
                continue
        elif eff_scope and eff_scope not in lowered:
            _bump("missing_scope_label")
            continue
        if hold_lbl in lowered or "wontfix" in lowered:
            _bump("held_or_wontfix")
            continue
        if veto_lbls:
            # Apply NFKC + invisible-strip normalization strictly to veto matching, keeping opt-in labels exact.
            item_veto_keys = {k for lbl in item.labels if (k := normalize_veto_label_key(lbl))}
            if item_veto_keys & veto_lbls:
                _bump("vetoed_boundary_label")
                continue
        if item.labels_truncated:
            # Fail closed when GraphQL omitted additional labels that might carry a veto or hold label.
            _bump("truncated_labels")
            continue
        if any(dep in open_by_num or dep not in closed_deps for dep in parse_dependencies(item.body)):
            _bump("unmet_dependency")
            continue
        candidates.append(item)

    candidates.sort(key=_priority_sort_key)
    cap = policy.normalized_capacity()
    for item in candidates:
        if policy.paused:
            _bump("paused")
            continue
        if len(active_dispatched) >= cap:
            _bump("capacity_full")
            continue
        clean_title = sanitize_untrusted_text(item.title)
        active_dispatched[str(item.number)] = {
            "title": clean_title,
            "url": item.url,
            "updated_at": item.updated_at,
        }
        dispatched_now.append(item.number)
        events.append(
            WakeupEvent(
                kind="new_issue",
                issue_number=item.number,
                pr_number=None,
                title=clean_title,
                url=item.url,
                summary=f"Newly eligible issue #{item.number}: {clean_title}",
                author=item.author,
            )
        )

    active_nums = {int(k) for k in active_dispatched}
    forwardable_active = active_nums - suspended_active
    newly_dispatched_set = set(dispatched_now)

    # Determine cross-scope PRs before forwarding PR comments or PR signals so nothing is marked delivered (C3-06, G05).
    cross_scope_prs: set[int] = set()
    counted_cross_scope_prs: set[int] = set()
    if sibling_set:
        for pr in open_prs:
            if _is_cross_scope_pr(pr, sibling_set, own_scope, norm_repo, open_by_num):
                cross_scope_prs.add(pr.number)

    # 2. Seed pre-existing comments on newly dispatched issues and forward new human replies on active issues.
    for comment in comments:
        if comment.item_number not in forwardable_active or comment.id in seen_comment_set:
            continue
        if comment.target_kind == "pr" and comment.pr_number is not None and comment.pr_number in cross_scope_prs:
            if comment.pr_number not in counted_cross_scope_prs:
                counted_cross_scope_prs.add(comment.pr_number)
                _bump("cross_scope_pr")
            continue
        seen_comment_set.add(comment.id)
        next_seen_comments.append(comment.id)
        if comment.item_number in newly_dispatched_set:
            continue
        if _is_echo_comment(comment, policy):
            _bump("bot_or_echo_comment")
            continue
        if not _is_trusted_association(comment.author_association, policy):
            _bump("untrusted_author_association")
            continue
        snippet = sanitize_untrusted_text(comment.body)[:180]
        events.append(
            WakeupEvent(
                kind="human_comment",
                issue_number=comment.item_number,
                pr_number=None,
                title=sanitize_untrusted_text(open_by_num[comment.item_number].title),
                url=comment.url,
                summary=f"Human comment by @{comment.author} on {comment.target_kind} for #{comment.item_number}: {snippet}",
                author=comment.author,
            )
        )

    # 3. Forward actionable linked PR signals from trusted human roles or configured factory bots (ADV-M20).
    bot_logins = {b.strip().lower() for b in policy.bot_logins if b.strip()}
    for pr in open_prs:
        linked_active = sorted(n for n in pr.linked_issue_numbers if n in forwardable_active)
        if not linked_active:
            continue
        if pr.number in cross_scope_prs:
            if pr.number not in counted_cross_scope_prs:
                counted_cross_scope_prs.add(pr.number)
                _bump("cross_scope_pr")
            continue
        if not (_is_trusted_association(pr.author_association, policy) or pr.author.strip().lower() in bot_logins):
            _bump("untrusted_pr_author")
            continue
        needs_ci = pr.checks_state.upper() in ("FAILURE", "ERROR")
        needs_review = pr.review_decision.upper() == "CHANGES_REQUESTED"
        if not (needs_ci or needs_review):
            continue
        signal = f"{pr.checks_state.upper()}|{pr.review_decision.upper()}|{pr.updated_at}"
        pr_key = str(pr.number)
        if next_pr_signals.get(pr_key) == signal:
            _bump("unchanged_pr_signal")
            continue
        next_pr_signals[pr_key] = signal
        reasons = [r for r in (f"checks={pr.checks_state.upper()}" if needs_ci else "", "review=CHANGES_REQUESTED" if needs_review else "") if r]
        clean_pr_title = sanitize_untrusted_text(pr.title)
        events.append(
            WakeupEvent(
                kind="pr_action_needed",
                issue_number=linked_active[0],
                pr_number=pr.number,
                title=clean_pr_title,
                url=pr.url,
                summary=f"PR #{pr.number} ({', '.join(reasons)}) for issue #{linked_active[0]}: {clean_pr_title}",
                author=pr.author,
            )
        )

    if len(next_seen_comments) > MAX_SEEN_COMMENT_IDS:
        next_seen_comments = next_seen_comments[-MAX_SEEN_COMMENT_IDS:]

    return TickDecision(
        events=events,
        next_state=_next_watcher_state(state, active_dispatched, next_seen_comments, next_pr_signals),
        metrics={
            "scanned_items": len(open_items),
            "eligible_items": len(candidates),
            "dispatched_ids": dispatched_now,
            "skipped_reasons": skipped,
            "active_dispatched": sorted(active_nums),
        },
    )
