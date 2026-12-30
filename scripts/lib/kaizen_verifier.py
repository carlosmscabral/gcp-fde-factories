"""Deterministic 0-token closed-loop Kaizen proposal verifier.

Tracks proposals from `proposed` through `implemented` (auto-detected via `Kaizen-Ref: <id>`
in merged PR titles, bodies, or commit messages) and `measuring` into `verified_pass`,
`rollback_triggered`, `invalidated_regression` (anti-reward-hacking quality guard),
`regressed_standing` (continuous standing invariant checks), `reverted`, `retired`,
or `superseded`, persisting durable lifecycle state across rolling PR windows.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import stat
import subprocess
from typing import Any

from scripts.lib.ci_gate import HYGIENE_CHECK_NAMES
from scripts.lib.io_utils import safe_write_text_no_symlink
from scripts.lib.kaizen_repo_sources import count_pr_review_rounds
from scripts.lib.schema_validator import validate_against_schema

KAIZEN_REF_RE = re.compile(r"Kaizen-Ref:\s*(KZ-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{2,})", re.I)
VALID_OPERATORS = frozenset({"<=", ">=", "<", ">"})
ANTI_HACK_MIN_VERDICTS = 2
ANTI_HACK_TOLERANCE = 0.05
# Prevent window_merged_prs=1 from bypassing the 2-verdict anti-reward-hacking guard on standing invariants.
STANDING_ANTI_HACK_MIN_WINDOW = 5
MAX_STANDING_FILE_BYTES = 2 * 1024 * 1024
MAX_REASON_LEN = 240
MAX_STANDING_PATH_LEN = 200
_HUMAN_TERMINAL_STATUSES = frozenset({"retired", "superseded", "reverted", "rejected"})
_DURABLE_PROGRESS_STATUSES = frozenset({
    "implemented",
    "measuring",
    "verified_pass",
    "regressed_standing",
    "rollback_triggered",
    "invalidated_regression",
})


def _safe_int(value: Any, default: int = 0) -> int:
    """Converts a numeric or string value to an integer without raising exceptions."""
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_iso(raw: Any) -> dt.datetime | None:
    """Parses an ISO-8601 timestamp string and normalizes naive values to UTC."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _compare(measured: float, op: str, target: float) -> bool | None:
    """Evaluates a supported rollback predicate, returning None on unknown operators."""
    if op == "<=":
        return measured <= target
    if op == ">=":
        return measured >= target
    if op == "<":
        return measured < target
    if op == ">":
        return measured > target
    return None


def _default_proposal_schema() -> pathlib.Path | None:
    """Resolves schemas/kaizen-proposal.schema.json inside repo or /opt/gcp-fde."""
    repo_root = pathlib.Path(__file__).resolve().parent.parent.parent
    for cand in (
        repo_root / "schemas" / "kaizen-proposal.schema.json",
        pathlib.Path("/opt/gcp-fde/schemas/kaizen-proposal.schema.json"),
    ):
        if cand.is_file():
            return cand
    return None


def load_proposals(
    proposals_path: pathlib.Path | None,
    schema_path: pathlib.Path | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Loads, validates, and deduplicates append-only JSONL proposal records safely."""
    if not (proposals_path and proposals_path.is_file()):
        return [], []
    resolved_schema = schema_path or _default_proposal_schema()
    by_id: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    try:
        lines = proposals_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return [], [f"kaizen_verifier: unreadable {proposals_path.name}: {exc}"]

    for idx, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"kaizen_verifier: line {idx} invalid JSON: {exc}")
            continue
        if not isinstance(obj, dict) or not obj.get("proposal_id"):
            errors.append(f"kaizen_verifier: line {idx} missing proposal_id")
            continue
        if resolved_schema and resolved_schema.is_file():
            schema_errs = validate_against_schema(obj, resolved_schema)
            if schema_errs:
                errors.append(f"kaizen_verifier: line {idx} schema invalid: {schema_errs[0][:140]}")
                continue
        # Keep the latest state entry for each proposal_id in append-only logs.
        by_id[str(obj["proposal_id"])] = obj
    return list(by_id.values()), errors


def _pr_commit_messages(pr: dict[str, Any]) -> str:
    """Extracts commit headlines and bodies from GitHub CLI PR metadata."""
    commits = pr.get("commits")
    if not isinstance(commits, list):
        return ""
    parts: list[str] = []
    for commit in commits:
        if isinstance(commit, dict):
            parts.append(str(commit.get("messageHeadline") or ""))
            parts.append(str(commit.get("messageBody") or ""))
    return "\n".join(parts)


def _find_implementing_pr(proposal_id: str, merged_prs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Finds the merged PR referencing `Kaizen-Ref: <proposal_id>` in title, body, or commits."""
    target = proposal_id.upper()
    for pr in merged_prs:
        text = f"{pr.get('title', '')}\n{pr.get('body', '')}\n{_pr_commit_messages(pr)}"
        if any(m.upper() == target for m in KAIZEN_REF_RE.findall(text)):
            return pr
    return None


_CI_PASS_CONCLUSIONS = frozenset({"SUCCESS"})
_CI_IGNORED_CONCLUSIONS = frozenset({"SKIPPED", "NEUTRAL"})


def _pr_ci_checks_passed(pr: dict[str, Any]) -> bool | None:
    """Evaluates server-side GitHub Actions statusCheckRollup, ignoring SKIPPED/NEUTRAL while requiring >=1 SUCCESS (R3-3)."""
    rollup = pr.get("statusCheckRollup")
    if not isinstance(rollup, list) or not rollup:
        return None
    seen_success = 0
    seen_any = 0
    for item in rollup:
        if not isinstance(item, dict):
            continue
        check_name = str(item.get("name") or item.get("context") or "").strip().lower()
        if check_name in HYGIENE_CHECK_NAMES:
            continue
        concl = str(item.get("conclusion") or "").strip().upper()
        state = str(item.get("state") or item.get("status") or "").strip().upper()
        if not concl and not state:
            continue
        seen_any += 1
        if concl:
            if concl in _CI_IGNORED_CONCLUSIONS:
                continue
            if concl in _CI_PASS_CONCLUSIONS:
                seen_success += 1
            else:
                return False
        elif state == "SUCCESS":
            seen_success += 1
        else:
            return False
    if seen_any == 0:
        return None
    return seen_success > 0


def _compute_window_metrics(
    window_prs: list[dict[str, Any]],
    verdicts_by_pr: dict[int, str],
    hub_metrics: dict[str, Any],
    prior_snapshot: dict[str, Any] | None,
) -> tuple[dict[str, float | None], int, int]:
    """Computes objective post-merge metrics plus legacy verdict and server-verified CI sample counts (N10)."""
    rounds: list[int] = []
    leads: list[float] = []
    live_hits = 0
    verdict_total = 0
    ci_pass_hits = 0
    ci_check_total = 0

    for pr in window_prs:
        created = _parse_iso(pr.get("createdAt"))
        merged = _parse_iso(pr.get("mergedAt"))
        if created and merged and merged >= created:
            leads.append((merged - created).total_seconds() / 3600.0)
        rounds.append(count_pr_review_rounds(pr))

        pr_num = pr.get("number")
        if isinstance(pr_num, int) and pr_num in verdicts_by_pr:
            verdict_total += 1
            if verdicts_by_pr[pr_num] == "live-gcp-verified":
                live_hits += 1
        ci_ok = _pr_ci_checks_passed(pr)
        if ci_ok is not None:
            ci_check_total += 1
            if ci_ok:
                ci_pass_hits += 1

    curr_tools = hub_metrics.get("tool_error_rates") or []
    curr_calls = sum(max(0, _safe_int(t.get("calls"))) for t in curr_tools if isinstance(t, dict))
    curr_errs = sum(max(0, _safe_int(t.get("errors"))) for t in curr_tools if isinstance(t, dict))

    # Avoid recycling cumulative errors when no new calls occurred since prior_snapshot.
    if isinstance(prior_snapshot, dict):
        prev_tools = (prior_snapshot.get("hub_metrics") or {}).get("tool_error_rates") or []
        prev_calls = sum(max(0, _safe_int(t.get("calls"))) for t in prev_tools if isinstance(t, dict))
        prev_errs = sum(max(0, _safe_int(t.get("errors"))) for t in prev_tools if isinstance(t, dict))
        if curr_calls > prev_calls:
            delta_calls = curr_calls - prev_calls
            delta_errs = max(0, curr_errs - prev_errs)
        elif curr_calls == prev_calls:
            delta_calls, delta_errs = 0, 0
        else:
            # Handle Hub counter resets cleanly by treating current totals as the fresh period.
            delta_calls, delta_errs = curr_calls, curr_errs
    else:
        delta_calls, delta_errs = curr_calls, curr_errs

    tool_rate = round(min(1.0, delta_errs / delta_calls), 4) if delta_calls > 0 else None
    ci_rate = round(ci_pass_hits / ci_check_total, 4) if ci_check_total > 0 else None
    # Keep live_gcp_verified_rate distinct from server-verified pr_ci_pass_rate for baseline continuity (N10).
    live_rate = round(live_hits / verdict_total, 4) if verdict_total > 0 else None
    metrics = {
        "avg_review_rounds": round(sum(rounds) / len(rounds), 2) if rounds else None,
        "avg_lead_time_hours": round(sum(leads) / len(leads), 2) if leads else None,
        "live_gcp_verified_rate": live_rate,
        "pr_ci_pass_rate": ci_rate,
        "tool_error_rate": tool_rate,
    }
    return metrics, verdict_total, ci_check_total


def _default_snapshot_schema() -> pathlib.Path | None:
    """Resolves schemas/kaizen-snapshot.schema.json inside repo or /opt/gcp-fde."""
    repo_root = pathlib.Path(__file__).resolve().parent.parent.parent
    for cand in (
        repo_root / "schemas" / "kaizen-snapshot.schema.json",
        pathlib.Path("/opt/gcp-fde/schemas/kaizen-snapshot.schema.json"),
    ):
        if cand.is_file():
            return cand
    return None


def load_latest_prior_snapshot(
    history_dir: pathlib.Path | None,
    current_date: str,
    schema_path: pathlib.Path | None = None,
) -> dict[str, Any] | None:
    """Loads and schema-validates the most recent dated snapshot prior to current_date."""
    if not (history_dir and history_dir.is_dir()):
        return None
    if history_dir.is_symlink():
        raise ValueError(f"Refusing to read Kaizen history directory through symlink: {history_dir}")
    candidates = sorted(p for p in history_dir.glob("*.json") if p.stem < current_date)
    if not candidates:
        return None
    latest = candidates[-1]
    if latest.is_symlink() or not latest.is_file():
        raise ValueError(f"Refusing to read non-regular or symlinked Kaizen prior snapshot: {latest}")
    try:
        if latest.resolve(strict=True).parent != history_dir.resolve(strict=True):
            raise ValueError(f"Refusing Kaizen prior snapshot resolving outside history directory: {latest}")
    except OSError as exc:
        raise ValueError(f"Could not resolve Kaizen prior snapshot {latest}: {exc}") from exc
    resolved_schema = schema_path or _default_snapshot_schema()
    try:
        data = json.loads(latest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if resolved_schema and resolved_schema.is_file():
        if validate_against_schema(data, resolved_schema):
            return None
    return data


def _clean_str_list(raw_items: Any) -> list[str]:
    """Deduplicates non-empty string entries in insertion order while ignoring malformed values."""
    if not isinstance(raw_items, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for entry in raw_items:
        if isinstance(entry, str):
            val = entry.strip()
            if val and val not in seen:
                seen.add(val)
                out.append(val)
    return out


def _clean_cursor_map(raw_map: Any) -> dict[str, str]:
    """Validates a `{conversation_id: rfc3339_utc}` map and ignores malformed entries."""
    if not isinstance(raw_map, dict):
        return {}
    out: dict[str, str] = {}
    for key, val in raw_map.items():
        if isinstance(key, str) and key.strip():
            iso = _valid_utc_iso(val)
            if iso:
                out[key.strip()] = iso
    return out


def _clean_failure_map(raw_map: Any) -> dict[str, dict[str, Any]]:
    """Validates a `{conversation_id: {count, last_activity_utc}}` failure tracker."""
    if not isinstance(raw_map, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, val in raw_map.items():
        if not (isinstance(key, str) and key.strip() and isinstance(val, dict)):
            continue
        cnt = _safe_int(val.get("count"), 0)
        if cnt > 0:
            out[key.strip()] = {
                "count": cnt,
                "last_activity_utc": _valid_utc_iso(val.get("last_activity_utc")),
            }
    return out


def _clean_feedback_items(raw_items: Any) -> list[dict[str, Any]]:
    """Returns shallow copies of well-formed Coordinator-private deferred feedback items."""
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw_items:
        if (
            isinstance(entry, dict)
            and isinstance(entry.get("id"), str)
            and entry["id"].strip()
            and isinstance(entry.get("excerpt"), str)
            and entry["excerpt"].strip()
        ):
            out.append(dict(entry))
    return out


def load_kaizen_state(state_path: pathlib.Path | None, *, strict: bool = True) -> dict[str, Any]:
    """Loads proposals and two-phase operator feedback cursor state from proposals.state.json.

    Distinguishes a missing state file (empty bootstrap dict) from symlinks, unreadable files,
    or corrupt/non-object JSON (raises ValueError when strict=True so proposals are never wiped).
    """
    empty: dict[str, Any] = {
        "proposals": {},
        "feedback_cursor_utc": None,
        "conversation_cursors": {},
        "unread_conversation_ids": [],
        "conversation_failures": {},
        "decisions_cursor_utc": None,
        "acked_directive_ids": [],
        "deferred_directives": [],
        "pending_run_id": None,
        "pending_created_at_utc": None,
        "pending_feedback_cursor_utc": None,
        "pending_conversation_cursors": {},
        "pending_decisions_cursor_utc": None,
        "pending_directive_ids": [],
        "pending_delivered_ids": None,
        "pending_directive_first_seen": {},
        "pending_explicit_directives": [],
        "pending_snapshot_path": None,
        "pending_required_anchors": [],
        "pending_decisions_needs_anchor": False,
    }
    if state_path is None:
        return empty
    if state_path.is_symlink():
        if strict:
            raise ValueError(f"Refusing to read or write through symlink: {state_path}")
        return empty
    if not state_path.exists():
        return empty
    if not state_path.is_file():
        if strict:
            raise ValueError(f"Kaizen state path is not a regular file: {state_path}")
        return empty
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        if strict:
            raise ValueError(f"Corrupt or unreadable Kaizen state at {state_path}: {exc}") from exc
        return empty
    if not isinstance(raw, dict):
        if strict:
            raise ValueError(f"Corrupt Kaizen state at {state_path}: root must be a JSON object.")
        return empty
    by_id: dict[str, dict[str, Any]] = {}
    items = raw.get("proposals")
    if isinstance(items, list):
        for entry in items:
            if isinstance(entry, dict) and isinstance(entry.get("proposal_id"), str) and entry["proposal_id"].strip():
                by_id[entry["proposal_id"].strip()] = entry
    acked = _clean_str_list(raw.get("acked_directive_ids"))
    if not acked and raw.get("seen_directive_ids"):
        acked = _clean_str_list(raw.get("seen_directive_ids"))
    raw_run_id = raw.get("pending_run_id")
    pending_run_id = raw_run_id.strip() if isinstance(raw_run_id, str) and raw_run_id.strip() else None
    raw_snap_path = raw.get("pending_snapshot_path")
    pending_snapshot_path = (
        raw_snap_path.strip()
        if isinstance(raw_snap_path, str) and raw_snap_path.strip() and "\n" not in raw_snap_path and "\r" not in raw_snap_path
        else None
    )
    pending_directive_ids = _clean_str_list(raw.get("pending_directive_ids"))
    has_delivered_key = "pending_delivered_ids" in raw and raw.get("pending_delivered_ids") is not None
    if has_delivered_key:
        pending_delivered: list[str] | None = _clean_str_list(raw.get("pending_delivered_ids"))
    elif pending_run_id is not None:
        # Normalize legacy state without pending_delivered_ids once on load so idle, active, and ack agree (G6).
        pending_delivered = list(pending_directive_ids)
    else:
        pending_delivered = None
    fb_cursor_loaded = _valid_utc_iso(raw.get("feedback_cursor_utc"))
    conv_cursors_loaded = _clean_cursor_map(raw.get("conversation_cursors"))
    if "unread_conversation_ids" in raw and raw.get("unread_conversation_ids") is not None:
        unread_conv_ids = _clean_str_list(raw.get("unread_conversation_ids"))
    elif fb_cursor_loaded and conv_cursors_loaded:
        # Fail-safe legacy normalization: treat pre-existing lagging cursors as unread until scanned cleanly (R3-1).
        fb_dt_loaded = _parse_iso(fb_cursor_loaded)
        unread_conv_ids = sorted(
            cid
            for cid, ts in conv_cursors_loaded.items()
            if fb_dt_loaded is not None and ((c_dt := _parse_iso(ts)) is None or c_dt < fb_dt_loaded)
        )
    else:
        unread_conv_ids = []
    return {
        "proposals": by_id,
        "feedback_cursor_utc": fb_cursor_loaded,
        "conversation_cursors": conv_cursors_loaded,
        "unread_conversation_ids": unread_conv_ids,
        "conversation_failures": _clean_failure_map(raw.get("conversation_failures")),
        "decisions_cursor_utc": _valid_utc_iso(raw.get("decisions_cursor_utc")),
        "acked_directive_ids": acked,
        "deferred_directives": _clean_feedback_items(raw.get("deferred_directives")),
        "pending_run_id": pending_run_id,
        "pending_created_at_utc": _valid_utc_iso(raw.get("pending_created_at_utc")),
        "pending_feedback_cursor_utc": _valid_utc_iso(raw.get("pending_feedback_cursor_utc")),
        "pending_conversation_cursors": _clean_cursor_map(raw.get("pending_conversation_cursors")),
        "pending_decisions_cursor_utc": _valid_utc_iso(raw.get("pending_decisions_cursor_utc")),
        "pending_directive_ids": pending_directive_ids,
        "pending_delivered_ids": pending_delivered,
        "pending_directive_first_seen": _clean_cursor_map(raw.get("pending_directive_first_seen")),
        "pending_explicit_directives": _clean_feedback_items(raw.get("pending_explicit_directives")),
        "pending_snapshot_path": pending_snapshot_path,
        "pending_required_anchors": _clean_str_list(raw.get("pending_required_anchors")),
        "pending_decisions_needs_anchor": bool(raw.get("pending_decisions_needs_anchor")),
    }


def compute_kaizen_state_hash(state: dict[str, Any]) -> str:
    """Computes a deterministic SHA-256 hash of committed cursors and pending_* fields for CAS checks."""
    subset = {
        "feedback_cursor_utc": state.get("feedback_cursor_utc"),
        "conversation_cursors": dict(sorted((state.get("conversation_cursors") or {}).items())),
        "unread_conversation_ids": sorted(state.get("unread_conversation_ids") or []),
        "conversation_failures": dict(sorted((state.get("conversation_failures") or {}).items())),
        "decisions_cursor_utc": state.get("decisions_cursor_utc"),
        "acked_directive_ids": list(state.get("acked_directive_ids") or []),
        "deferred_directives": list(state.get("deferred_directives") or []),
        "pending_run_id": state.get("pending_run_id"),
        "pending_created_at_utc": state.get("pending_created_at_utc"),
        "pending_feedback_cursor_utc": state.get("pending_feedback_cursor_utc"),
        "pending_conversation_cursors": dict(sorted((state.get("pending_conversation_cursors") or {}).items())),
        "pending_decisions_cursor_utc": state.get("pending_decisions_cursor_utc"),
        "pending_directive_ids": list(state.get("pending_directive_ids") or []),
        "pending_delivered_ids": state.get("pending_delivered_ids"),
        "pending_directive_first_seen": dict(sorted((state.get("pending_directive_first_seen") or {}).items())),
        "pending_explicit_directives": list(state.get("pending_explicit_directives") or []),
        "pending_snapshot_path": state.get("pending_snapshot_path"),
        "pending_required_anchors": list(state.get("pending_required_anchors") or []),
        "pending_decisions_needs_anchor": bool(state.get("pending_decisions_needs_anchor")),
    }
    encoded = json.dumps(subset, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_proposal_state(state_path: pathlib.Path | None) -> dict[str, dict[str, Any]]:
    """Loads persisted proposal verification states keyed by proposal_id for cross-cycle durability."""
    return dict(load_kaizen_state(state_path)["proposals"])


def serialize_proposal_state(
    verifications: list[dict[str, Any]],
    *,
    feedback_cursor_utc: str | None = None,
    conversation_cursors: dict[str, str] | None = None,
    unread_conversation_ids: list[str] | None = None,
    conversation_failures: dict[str, dict[str, Any]] | None = None,
    decisions_cursor_utc: str | None = None,
    acked_directive_ids: list[str] | None = None,
    deferred_directives: list[dict[str, Any]] | None = None,
    pending_run_id: str | None = None,
    pending_created_at_utc: str | None = None,
    pending_feedback_cursor_utc: str | None = None,
    pending_conversation_cursors: dict[str, str] | None = None,
    pending_decisions_cursor_utc: str | None = None,
    pending_directive_ids: list[str] | None = None,
    pending_delivered_ids: list[str] | None = None,
    pending_directive_first_seen: dict[str, str] | None = None,
    pending_explicit_directives: list[dict[str, Any]] | None = None,
    pending_snapshot_path: str | None = None,
    pending_required_anchors: list[str] | None = None,
    pending_decisions_needs_anchor: bool = False,
    seen_directive_ids: list[str] | None = None,
) -> str:
    """Serializes proposal verification and two-phase feedback cursor state to canonical JSON."""
    body: dict[str, Any] = {"schema_version": "1", "proposals": verifications}
    if feedback_cursor_utc:
        body["feedback_cursor_utc"] = feedback_cursor_utc
    if conversation_cursors:
        body["conversation_cursors"] = dict(conversation_cursors)
    # Persist explicit empty lists alongside conversation_cursors so fully read states do not trigger legacy normalization (R3-1).
    if unread_conversation_ids is not None and (conversation_cursors or unread_conversation_ids):
        body["unread_conversation_ids"] = sorted(dict.fromkeys(unread_conversation_ids))
    if conversation_failures:
        body["conversation_failures"] = dict(conversation_failures)
    if decisions_cursor_utc:
        body["decisions_cursor_utc"] = decisions_cursor_utc
    effective_acked = acked_directive_ids if acked_directive_ids is not None else seen_directive_ids
    if effective_acked:
        body["acked_directive_ids"] = list(effective_acked)
    if deferred_directives:
        body["deferred_directives"] = list(deferred_directives)
    if pending_run_id:
        body["pending_run_id"] = pending_run_id
    if pending_created_at_utc:
        body["pending_created_at_utc"] = pending_created_at_utc
    if pending_feedback_cursor_utc:
        body["pending_feedback_cursor_utc"] = pending_feedback_cursor_utc
    if pending_conversation_cursors:
        body["pending_conversation_cursors"] = dict(pending_conversation_cursors)
    if pending_decisions_cursor_utc:
        body["pending_decisions_cursor_utc"] = pending_decisions_cursor_utc
    if pending_directive_ids:
        body["pending_directive_ids"] = list(pending_directive_ids)
    # Preserve an explicit empty list when pending_run_id is active so ack never confuses it with legacy state.
    if pending_delivered_ids is not None and (pending_run_id or pending_delivered_ids):
        body["pending_delivered_ids"] = list(pending_delivered_ids)
    if pending_directive_first_seen:
        body["pending_directive_first_seen"] = dict(pending_directive_first_seen)
    if pending_explicit_directives:
        body["pending_explicit_directives"] = list(pending_explicit_directives)
    if pending_snapshot_path:
        body["pending_snapshot_path"] = pending_snapshot_path
    if pending_required_anchors:
        body["pending_required_anchors"] = list(pending_required_anchors)
    if pending_decisions_needs_anchor and pending_run_id:
        body["pending_decisions_needs_anchor"] = True
    return json.dumps(body, indent=2) + "\n"


def write_proposal_state(
    state_path: pathlib.Path,
    verifications: list[dict[str, Any]],
    *,
    feedback_cursor_utc: str | None = None,
    conversation_cursors: dict[str, str] | None = None,
    unread_conversation_ids: list[str] | None = None,
    conversation_failures: dict[str, dict[str, Any]] | None = None,
    decisions_cursor_utc: str | None = None,
    acked_directive_ids: list[str] | None = None,
    deferred_directives: list[dict[str, Any]] | None = None,
    pending_run_id: str | None = None,
    pending_created_at_utc: str | None = None,
    pending_feedback_cursor_utc: str | None = None,
    pending_conversation_cursors: dict[str, str] | None = None,
    pending_decisions_cursor_utc: str | None = None,
    pending_directive_ids: list[str] | None = None,
    pending_delivered_ids: list[str] | None = None,
    pending_directive_first_seen: dict[str, str] | None = None,
    pending_explicit_directives: list[dict[str, Any]] | None = None,
    pending_snapshot_path: str | None = None,
    pending_required_anchors: list[str] | None = None,
    pending_decisions_needs_anchor: bool = False,
    seen_directive_ids: list[str] | None = None,
) -> None:
    """Persists proposal verification and feedback cursor state atomically without following symlinks."""
    payload = serialize_proposal_state(
        verifications,
        feedback_cursor_utc=feedback_cursor_utc,
        conversation_cursors=conversation_cursors,
        unread_conversation_ids=unread_conversation_ids,
        conversation_failures=conversation_failures,
        decisions_cursor_utc=decisions_cursor_utc,
        acked_directive_ids=acked_directive_ids,
        deferred_directives=deferred_directives,
        pending_run_id=pending_run_id,
        pending_created_at_utc=pending_created_at_utc,
        pending_feedback_cursor_utc=pending_feedback_cursor_utc,
        pending_conversation_cursors=pending_conversation_cursors,
        pending_decisions_cursor_utc=pending_decisions_cursor_utc,
        pending_directive_ids=pending_directive_ids,
        pending_delivered_ids=pending_delivered_ids,
        pending_directive_first_seen=pending_directive_first_seen,
        pending_explicit_directives=pending_explicit_directives,
        pending_snapshot_path=pending_snapshot_path,
        pending_required_anchors=pending_required_anchors,
        pending_decisions_needs_anchor=pending_decisions_needs_anchor,
        seen_directive_ids=seen_directive_ids,
    )
    safe_write_text_no_symlink(state_path, payload)


def _resolve_baseline_ci_rate(prop: dict[str, Any], prior_snapshot: dict[str, Any] | None) -> float | None:
    """Returns baseline server-verified CI pass rate, preferring pr_ci_pass_rate before legacy baseline_live_gcp_rate (N10)."""
    base_ci = prop.get("baseline_ci_pass_rate")
    if base_ci is not None:
        return float(base_ci)
    if isinstance(prior_snapshot, dict):
        prev_ci = prior_snapshot.get("github_ci") or {}
        prev_ci_rate = prev_ci.get("pr_ci_pass_rate")
        prev_ci_prs = _safe_int(prev_ci.get("merged_prs"), 0)
        if prev_ci_rate is not None and prev_ci_prs >= ANTI_HACK_MIN_VERDICTS:
            return float(prev_ci_rate)
    base_live = prop.get("baseline_live_gcp_rate")
    if base_live is not None:
        return float(base_live)
    return None


def _resolve_baseline_live_rate(prop: dict[str, Any], prior_snapshot: dict[str, Any] | None) -> float | None:
    """Returns legacy baseline live-gcp-verified rate from proposal or prior snapshot."""
    base_live = prop.get("baseline_live_gcp_rate")
    if base_live is not None:
        return float(base_live)
    if isinstance(prior_snapshot, dict):
        prev_vc = (prior_snapshot.get("scratchpad") or {}).get("verdict_counts") or {}
        prev_tot = sum(max(0, _safe_int(v)) for k, v in prev_vc.items() if k != "invalid")
        if prev_tot >= ANTI_HACK_MIN_VERDICTS:
            return round(max(0, _safe_int(prev_vc.get("live-gcp-verified"))) / prev_tot, 4)
    return None


def _check_anti_hack_regression(
    prop: dict[str, Any],
    prior_snapshot: dict[str, Any] | None,
    metrics: dict[str, float | None],
    verdict_total: int,
    ci_check_total: int,
) -> str | None:
    """Prefers server-verified statusCheckRollup over agent verdict JSON for the anti-reward-hacking guard (N10)."""
    if ci_check_total >= ANTI_HACK_MIN_VERDICTS:
        base_ci = _resolve_baseline_ci_rate(prop, prior_snapshot)
        curr_ci = metrics.get("pr_ci_pass_rate")
        if base_ci is not None and curr_ci is not None and curr_ci < (base_ci - ANTI_HACK_TOLERANCE):
            return f"Anti-reward-hacking guard triggered: pr_ci_pass_rate dropped {base_ci} -> {curr_ci}."
        return None
    if verdict_total >= ANTI_HACK_MIN_VERDICTS:
        base_live = _resolve_baseline_live_rate(prop, prior_snapshot)
        curr_live = metrics.get("live_gcp_verified_rate")
        if base_live is not None and curr_live is not None and curr_live < (base_live - ANTI_HACK_TOLERANCE):
            return f"Anti-reward-hacking guard triggered: live_gcp_verified_rate dropped {base_live} -> {curr_live}."
    return None


def _normalize_ws(text: str) -> str:
    """Collapses all whitespace runs into single spaces for literal standing checks."""
    return " ".join(text.split())


def _cap_reason(text: str) -> str:
    """Truncates a verification reason string to the snapshot schema maximum length."""
    cleaned = _normalize_ws(text)
    if len(cleaned) <= MAX_REASON_LEN:
        return cleaned
    return cleaned[: MAX_REASON_LEN - 3] + "..."


def _validate_standing_path(rel_path: Any) -> str | None:
    """Validates a repo-relative standing_check path and returns an error string when malformed."""
    if not isinstance(rel_path, str) or not rel_path or rel_path != rel_path.strip() or "\x00" in rel_path:
        return f"Malformed standing_check path rejected: {rel_path!r}"
    if len(rel_path) > MAX_STANDING_PATH_LEN:
        return f"Standing check path exceeds {MAX_STANDING_PATH_LEN} characters."
    if rel_path.startswith("/") or "\\" in rel_path or pathlib.Path(rel_path).is_absolute():
        return f"Absolute or backslash path rejected in standing_check: {rel_path}"
    candidate_rel = pathlib.PurePosixPath(rel_path)
    if candidate_rel.is_absolute() or not candidate_rel.parts:
        return f"Invalid standing_check path rejected: {rel_path}"
    if any(part in ("", ".", "..", ".git") for part in candidate_rel.parts):
        return f"Disallowed path segment rejected in standing_check: {rel_path}"
    return None


def _validate_standing_check_shape(standing_check: Any) -> tuple[list[str], list[tuple[str, str]], list[tuple[str, str]], str | None]:
    """Validates standing_check syntax and returns parsed files and pattern tuples or a shape error."""
    if not isinstance(standing_check, dict):
        return [], [], [], "Malformed standing_check object."
    raw_files = standing_check.get("files")
    if not isinstance(raw_files, list) or not raw_files or len(raw_files) > 20:
        return [], [], [], "Malformed standing_check: files must contain 1 to 20 entries."
    files: list[str] = []
    for rel_path in raw_files:
        path_err = _validate_standing_path(rel_path)
        if path_err is not None:
            return [], [], [], path_err
        files.append(rel_path)

    raw_must = standing_check.get("must_contain") or []
    raw_forbid = standing_check.get("forbid_patterns") or []
    if not isinstance(raw_must, list) or not isinstance(raw_forbid, list):
        return [], [], [], "Malformed standing_check: must_contain and forbid_patterns must be lists."
    if not raw_must and not raw_forbid:
        return [], [], [], "Malformed standing_check: declare at least one must_contain or forbid_patterns rule."

    must_patterns: list[tuple[str, str]] = []
    for raw_pat in raw_must:
        norm = _normalize_ws(str(raw_pat or ""))
        if not isinstance(raw_pat, str) or not norm:
            return [], [], [], "Empty must_contain literal rejected in standing_check."
        must_patterns.append((raw_pat, norm))

    forbid_patterns: list[tuple[str, str]] = []
    for raw_pat in raw_forbid:
        norm = _normalize_ws(str(raw_pat or ""))
        if not isinstance(raw_pat, str) or not norm:
            return [], [], [], "Empty forbid_patterns literal rejected in standing_check."
        forbid_patterns.append((raw_pat, norm))

    return files, must_patterns, forbid_patterns, None


def _read_safe_repo_file(repo_dir: pathlib.Path, rel_path: str) -> tuple[str | None, str | None]:
    """Reads a repo-bounded regular UTF-8 file while rejecting traversal, symlinks, and FIFOs."""
    path_err = _validate_standing_path(rel_path)
    if path_err is not None:
        return None, path_err
    candidate_rel = pathlib.PurePosixPath(rel_path)

    try:
        root_real = repo_dir.resolve(strict=True)
    except OSError as exc:
        return None, f"Repository root unreadable for standing_check: {exc}"

    # Check every component via lstat before open so symlinks, FIFOs, and directories never block or escape.
    cur = root_real
    last_idx = len(candidate_rel.parts) - 1
    for idx, part in enumerate(candidate_rel.parts):
        cur = cur / part
        try:
            st_comp = os.lstat(cur)
        except FileNotFoundError:
            return None, f"Standing check file missing: {rel_path}"
        except OSError as exc:
            return None, f"Standing check path unreadable ({rel_path}): {exc}"
        if stat.S_ISLNK(st_comp.st_mode):
            return None, f"Symlink rejected in standing_check path: {rel_path}"
        if idx < last_idx and not stat.S_ISDIR(st_comp.st_mode):
            return None, f"Non-directory path component in standing_check: {rel_path}"
        if idx == last_idx and not stat.S_ISREG(st_comp.st_mode):
            return None, f"Non-regular file rejected in standing_check: {rel_path}"
    try:
        resolved = cur.resolve(strict=True)
        resolved.relative_to(root_real)
    except FileNotFoundError:
        return None, f"Standing check file missing: {rel_path}"
    except (OSError, ValueError):
        return None, f"Standing check path escapes repository root: {rel_path}"

    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(cur), open_flags)
    except OSError as exc:
        return None, f"Cannot open standing_check file {rel_path}: {exc}"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, f"Non-regular file rejected in standing_check: {rel_path}"
        if st.st_size > MAX_STANDING_FILE_BYTES:
            return None, f"Standing check file exceeds 2 MiB limit: {rel_path}"
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            return handle.read(), None
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"Unreadable UTF-8 standing_check file {rel_path}: {exc}"
    finally:
        if fd >= 0:
            os.close(fd)


def _resolve_git_ref(repo_dir: pathlib.Path, standing_ref: str) -> tuple[str | None, str | None, bool]:
    """Resolves a git ref safely, distinguishing flag rejection from git infrastructure errors (N3)."""
    ref = standing_ref.strip()
    if not ref or ref.startswith("-") or any(ch.isspace() or ch == "\x00" for ch in ref):
        return None, f"Invalid standing_ref rejected: {standing_ref!r}", False
    candidates = [ref]
    if ref == "origin/HEAD":
        candidates = ["refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master"]
    for cand in candidates:
        try:
            proc = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", f"{cand}^{{commit}}"],
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return None, f"Git unavailable for standing_ref '{ref}': {exc}", True
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip(), None, False
    if ref == "origin/HEAD":
        # Allow local repositories without an origin remote to fall back to the working tree.
        try:
            rem = subprocess.run(
                ["git", "remote"],
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                timeout=5,
            )
            remotes = {line.strip() for line in rem.stdout.splitlines() if line.strip()}
            if rem.returncode == 0 and "origin" not in remotes:
                return None, None, False
            if rem.returncode != 0:
                return None, f"Git remote check failed for standing_ref '{ref}': {rem.stderr.strip()[:120]}", True
        except (OSError, subprocess.TimeoutExpired) as exc:
            return None, f"Git unavailable for standing_ref '{ref}': {exc}", True
    return None, f"Standing check git ref not found: {ref}", True


def _read_safe_git_ref_file(
    repo_dir: pathlib.Path,
    commit_sha: str,
    rel_path: str,
) -> tuple[str | None, str | None, bool]:
    """Reads a regular UTF-8 blob from a git commit, separating infra errors from content/security failures (N3)."""
    path_err = _validate_standing_path(rel_path)
    if path_err is not None:
        return None, path_err, False
    try:
        ls_proc = subprocess.run(
            ["git", "ls-tree", "-z", commit_sha, "--", rel_path],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"Git ls-tree failed for standing_check {rel_path}: {exc}", True
    if ls_proc.returncode != 0:
        return None, f"Git ls-tree error for standing_check {rel_path}: {ls_proc.stderr.strip()[:120]}", True
    entries = [entry for entry in ls_proc.stdout.split("\x00") if entry]
    if not entries:
        return None, f"Standing check file missing at ref {commit_sha[:12]}: {rel_path}", False
    meta, _, tree_path = entries[0].partition("\t")
    parts = meta.split()
    if len(parts) != 3 or tree_path != rel_path:
        return None, f"Unexpected git tree entry for standing_check: {rel_path}", True
    mode, obj_type, blob_sha = parts
    if mode not in ("100644", "100755") or obj_type != "blob":
        return None, f"Non-regular git object ({mode} {obj_type}) rejected in standing_check: {rel_path}", False
    try:
        size_proc = subprocess.run(
            ["git", "cat-file", "-s", blob_sha],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"Git size check failed for standing_check {rel_path}: {exc}", True
    if size_proc.returncode != 0 or not size_proc.stdout.strip().isdigit():
        return None, f"Cannot determine git blob size for standing_check: {rel_path}", True
    if int(size_proc.stdout.strip()) > MAX_STANDING_FILE_BYTES:
        return None, f"Standing check file exceeds 2 MiB limit: {rel_path}", False
    try:
        blob_proc = subprocess.run(
            ["git", "cat-file", "blob", blob_sha],
            cwd=str(repo_dir),
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"Git blob read failed for standing_check {rel_path}: {exc}", True
    if blob_proc.returncode != 0:
        return None, f"Cannot read git blob for standing_check: {rel_path}", True
    try:
        return blob_proc.stdout.decode("utf-8"), None, False
    except UnicodeDecodeError as exc:
        return None, f"Unreadable UTF-8 standing_check file {rel_path}: {exc}", False


def evaluate_standing_check(
    standing_check: dict[str, Any],
    repo_dir: pathlib.Path | None,
    *,
    standing_ref: str | None = None,
) -> tuple[bool | None, str]:
    """Re-verifies literal must_contain and forbid_patterns rules against repo files or a git ref."""
    files, must_patterns, forbid_patterns, shape_err = _validate_standing_check_shape(standing_check)
    if shape_err is not None:
        return False, shape_err

    if repo_dir is None:
        return None, "Repository path unavailable. Standing check skipped."

    resolved_commit: str | None = None
    if standing_ref:
        resolved_commit, ref_err, is_infra = _resolve_git_ref(repo_dir, standing_ref)
        if ref_err is not None:
            if is_infra:
                return None, f"Standing check skipped (git ref unavailable): {ref_err}"
            return False, ref_err

    for rel_path in files:
        if resolved_commit is not None:
            content, err, is_infra = _read_safe_git_ref_file(repo_dir, resolved_commit, rel_path)
            if is_infra and err is not None:
                return None, f"Standing check skipped (git error): {err}"
        else:
            content, err = _read_safe_repo_file(repo_dir, rel_path)
        if err is not None or content is None:
            return False, err or f"Unreadable standing_check file: {rel_path}"
        norm_content = _normalize_ws(content)
        for raw_pat, norm_pat in must_patterns:
            if norm_pat not in norm_content:
                return False, f"Standing invariant missing in {rel_path}: '{raw_pat[:80]}'"
        for raw_pat, norm_pat in forbid_patterns:
            if norm_pat in norm_content:
                return False, f"Forbidden pattern matched in {rel_path}: '{raw_pat[:80]}'"

    return True, f"Standing check passed across {len(files)} file(s)."


def _valid_sha40(value: Any) -> str | None:
    """Returns a 40-char lowercase hex SHA string when valid, else None."""
    if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value):
        return value
    return None


def _valid_utc_iso(value: Any) -> str | None:
    """Returns an ISO-8601 UTC timestamp string ending in Z when parseable, else None."""
    parsed = _parse_iso(value)
    if parsed is None:
        return None
    return parsed.isoformat().replace("+00:00", "Z")


def verify_proposals(
    proposals: list[dict[str, Any]],
    merged_prs: list[dict[str, Any]],
    verdicts_by_pr: dict[int, str],
    hub_metrics: dict[str, Any],
    prior_snapshot: dict[str, Any] | None = None,
    repo_dir: pathlib.Path | None = None,
    prior_state: dict[str, dict[str, Any]] | None = None,
    standing_ref: str | None = None,
) -> list[dict[str, Any]]:
    """Evaluates Kaizen proposals across post-merge PR windows and re-verifies standing invariants."""
    results: list[dict[str, Any]] = []
    pr_by_num = {pr.get("number"): pr for pr in merged_prs if isinstance(pr, dict) and isinstance(pr.get("number"), int)}

    for prop in proposals:
        pid = str(prop.get("proposal_id") or "unknown")
        rb = prop.get("rollback_criterion")
        if not isinstance(rb, dict) or _safe_int(rb.get("window_merged_prs")) < 1:
            results.append({
                "proposal_id": pid,
                "status": "rejected",
                "prs_observed": 0,
                "window_required": 1,
                "measured_value": None,
                "revert_command": None,
                "reason": "Malformed rollback_criterion in proposal record.",
            })
            continue
        window_req = _safe_int(rb.get("window_merged_prs"), 1)
        operator = str(rb.get("operator") or "")
        if operator not in VALID_OPERATORS:
            results.append({
                "proposal_id": pid,
                "status": "rejected",
                "prs_observed": 0,
                "window_required": window_req,
                "measured_value": None,
                "revert_command": None,
                "reason": _cap_reason(f"Unsupported rollback operator '{operator}'."),
            })
            continue

        raw_status = str(prop.get("status") or "proposed")
        standing_check = prop.get("standing_check")
        # Reject malformed standing_check definitions directly so authoring typos never fake a git revert.
        if standing_check is not None:
            _, _, _, shape_err = _validate_standing_check_shape(standing_check)
            if shape_err is not None:
                results.append({
                    "proposal_id": pid,
                    "status": "rejected",
                    "prs_observed": 0,
                    "window_required": window_req,
                    "measured_value": None,
                    "revert_command": None,
                    "reason": _cap_reason(shape_err),
                })
                continue

        # Merge persisted lifecycle state safely (H3 + N1 anti-forgery guard):
        # Never allow saved status to skip live window / anti-reward-hacking recomputation while the implementing PR is
        # still observable inside the 25-PR window or when saved provenance facts are incomplete.
        saved = (prior_state or {}).get(pid) if isinstance(prior_state, dict) else None
        status = raw_status
        impl_pr = prop.get("implemented_pr_number") if isinstance(prop.get("implemented_pr_number"), int) else None
        merge_sha = _valid_sha40(prop.get("merge_commit_sha"))
        merged_at_raw = prop.get("merged_at_utc")
        saved_prs_observed = 0
        saved_status = ""
        if raw_status not in _HUMAN_TERMINAL_STATUSES and isinstance(saved, dict):
            saved_status = str(saved.get("status") or "")
            saved_impl_pr = saved.get("implemented_pr_number") if isinstance(saved.get("implemented_pr_number"), int) and saved["implemented_pr_number"] >= 1 else None
            saved_merged_at = _valid_utc_iso(saved.get("merged_at_utc"))
            saved_prs_observed = _safe_int(saved.get("prs_observed"))
            if impl_pr is None and saved_impl_pr is not None:
                impl_pr = saved_impl_pr
            if merge_sha is None:
                merge_sha = _valid_sha40(saved.get("merge_commit_sha"))
            if not merged_at_raw and saved_merged_at:
                merged_at_raw = saved_merged_at
            window_satisfied = saved_prs_observed >= window_req or prop.get("target_metric") == "standing_invariant"
            aged_out_of_25_window = (
                saved_impl_pr is not None
                and saved_merged_at is not None
                and window_satisfied
                and len(pr_by_num) >= 25
                and saved_impl_pr not in pr_by_num
                and saved_impl_pr < min(pr_by_num)
            )
            if raw_status in ("proposed", "implemented", "measuring") and aged_out_of_25_window and saved_status in (
                "verified_pass",
                "regressed_standing",
                "rollback_triggered",
                "invalidated_regression",
            ):
                status = saved_status
            elif raw_status == "proposed" and saved_impl_pr is not None and saved_merged_at is not None and saved_status in ("implemented", "measuring"):
                status = saved_status

        revert_target = str(rb.get("revert_target") or "proposal")
        standing_revert = f"git revert {merge_sha}" if merge_sha else None

        if status in ("retired", "superseded"):
            ret_reason = str(prop.get("retirement_reason") or "").strip()
            if len(ret_reason) < 5:
                results.append({
                    "proposal_id": pid,
                    "status": "rejected",
                    "implemented_pr_number": impl_pr,
                    "merge_commit_sha": merge_sha,
                    "merged_at_utc": _valid_utc_iso(merged_at_raw),
                    "prs_observed": 0,
                    "window_required": window_req,
                    "measured_value": None,
                    "revert_command": None,
                    "reason": _cap_reason(f"Status '{status}' requires a non-empty retirement_reason."),
                })
                continue
            results.append({
                "proposal_id": pid,
                "status": status,
                "implemented_pr_number": impl_pr,
                "merge_commit_sha": merge_sha,
                "merged_at_utc": _valid_utc_iso(merged_at_raw),
                "prs_observed": 0,
                "window_required": window_req,
                "measured_value": None,
                "revert_command": None,
                "reason": _cap_reason(f"Terminal state '{status}' recorded: {ret_reason}"),
            })
            continue

        if status in ("verified_pass", "regressed_standing") and isinstance(standing_check, dict):
            sc_passed, sc_detail = evaluate_standing_check(standing_check, repo_dir, standing_ref=standing_ref)
            if sc_passed is False:
                results.append({
                    "proposal_id": pid,
                    "status": "regressed_standing",
                    "implemented_pr_number": impl_pr,
                    "merge_commit_sha": merge_sha,
                    "merged_at_utc": _valid_utc_iso(merged_at_raw),
                    "prs_observed": saved_prs_observed,
                    "window_required": window_req,
                    "measured_value": None,
                    "revert_command": standing_revert,
                    "reason": _cap_reason(f"Standing regression detected: {sc_detail}"),
                })
                continue
            resolved_status = "verified_pass" if sc_passed is True else status
            results.append({
                "proposal_id": pid,
                "status": resolved_status,
                "implemented_pr_number": impl_pr,
                "merge_commit_sha": merge_sha,
                "merged_at_utc": _valid_utc_iso(merged_at_raw),
                "prs_observed": saved_prs_observed,
                "window_required": window_req,
                "measured_value": None,
                "revert_command": standing_revert if resolved_status == "regressed_standing" else None,
                "reason": _cap_reason(f"Terminal state '{resolved_status}' re-verified: {sc_detail}"),
            })
            continue

        if status in ("verified_pass", "rollback_triggered", "invalidated_regression", "regressed_standing", "reverted", "rejected"):
            results.append({
                "proposal_id": pid,
                "status": status,
                "implemented_pr_number": impl_pr,
                "merge_commit_sha": merge_sha,
                "merged_at_utc": _valid_utc_iso(merged_at_raw),
                "prs_observed": saved_prs_observed,
                "window_required": window_req,
                "measured_value": None,
                "revert_command": standing_revert if status in ("rollback_triggered", "invalidated_regression", "regressed_standing") else None,
                "reason": _cap_reason(f"Terminal state '{status}' recorded."),
            })
            continue

        if status == "proposed":
            hit = _find_implementing_pr(pid, merged_prs)
            if not hit:
                results.append({
                    "proposal_id": pid,
                    "status": "proposed",
                    "prs_observed": 0,
                    "window_required": window_req,
                    "measured_value": None,
                    "revert_command": None,
                    "reason": "Awaiting merged PR referencing Kaizen-Ref trailer.",
                })
                continue
            status = "implemented"
            impl_pr = hit.get("number") if isinstance(hit.get("number"), int) else impl_pr
            merged_at_raw = hit.get("mergedAt")
            mc = hit.get("mergeCommit")
            if isinstance(mc, dict):
                merge_sha = _valid_sha40(mc.get("oid")) or merge_sha

        merged_dt = _parse_iso(merged_at_raw)
        if merged_dt is None and isinstance(impl_pr, int) and impl_pr in pr_by_num:
            merged_dt = _parse_iso(pr_by_num[impl_pr].get("mergedAt"))
        merged_iso = merged_dt.isoformat().replace("+00:00", "Z") if merged_dt is not None else None
        if merged_dt is None:
            results.append({
                "proposal_id": pid,
                "status": "measuring",
                "implemented_pr_number": impl_pr,
                "merge_commit_sha": merge_sha,
                "merged_at_utc": None,
                "prs_observed": 0,
                "window_required": window_req,
                "measured_value": None,
                "revert_command": None,
                "reason": "Missing merged_at_utc timestamp. Cannot bound post-merge PR window.",
            })
            continue

        post_prs_pairs: list[tuple[dt.datetime, dict[str, Any]]] = []
        for pr in merged_prs:
            pr_dt = _parse_iso(pr.get("mergedAt"))
            if pr_dt is not None and pr_dt > merged_dt and pr.get("number") != impl_pr:
                post_prs_pairs.append((pr_dt, pr))
        post_prs_pairs.sort(key=lambda pair: pair[0])
        post_prs = [pair[1] for pair in post_prs_pairs]
        metric_name = str(prop.get("target_metric") or "")
        revert_cmd = f"git revert {merge_sha}" if merge_sha else f"git revert <commit-for-{revert_target}>"

        # Verify behavioral operator-directive proposals directly against standing_check after merge
        # without forcing a synthetic numeric metric window, while retaining the anti-reward-hacking guard.
        if metric_name == "standing_invariant":
            if not isinstance(standing_check, dict):
                results.append({
                    "proposal_id": pid,
                    "status": "rejected",
                    "implemented_pr_number": impl_pr,
                    "merge_commit_sha": merge_sha,
                    "merged_at_utc": merged_iso,
                    "prs_observed": len(post_prs),
                    "window_required": window_req,
                    "measured_value": None,
                    "revert_command": None,
                    "reason": "Metric 'standing_invariant' requires a standing_check definition.",
                })
                continue
            window_slice = post_prs[:max(window_req, STANDING_ANTI_HACK_MIN_WINDOW)]
            if window_slice:
                metrics, verdict_total, ci_check_total = _compute_window_metrics(
                    window_slice, verdicts_by_pr, hub_metrics, prior_snapshot
                )
                hack_msg = _check_anti_hack_regression(prop, prior_snapshot, metrics, verdict_total, ci_check_total)
                if hack_msg is not None:
                    results.append({
                        "proposal_id": pid,
                        "status": "invalidated_regression",
                        "implemented_pr_number": impl_pr,
                        "merge_commit_sha": merge_sha,
                        "merged_at_utc": merged_iso,
                        "prs_observed": len(window_slice),
                        "window_required": window_req,
                        "measured_value": None,
                        "revert_command": revert_cmd,
                        "reason": _cap_reason(hack_msg),
                    })
                    continue
            sc_passed, sc_detail = evaluate_standing_check(standing_check, repo_dir, standing_ref=standing_ref)
            if sc_passed is None:
                preserved = saved_status if saved_status in ("verified_pass", "regressed_standing") else "measuring"
                results.append({
                    "proposal_id": pid,
                    "status": preserved,
                    "implemented_pr_number": impl_pr,
                    "merge_commit_sha": merge_sha,
                    "merged_at_utc": merged_iso,
                    "prs_observed": len(post_prs),
                    "window_required": window_req,
                    "measured_value": None,
                    "revert_command": revert_cmd if preserved == "regressed_standing" else None,
                    "reason": _cap_reason(sc_detail),
                })
                continue
            if sc_passed is False:
                results.append({
                    "proposal_id": pid,
                    "status": "regressed_standing",
                    "implemented_pr_number": impl_pr,
                    "merge_commit_sha": merge_sha,
                    "merged_at_utc": merged_iso,
                    "prs_observed": len(post_prs),
                    "window_required": window_req,
                    "measured_value": 0.0,
                    "revert_command": revert_cmd,
                    "reason": _cap_reason(f"Standing invariant failed: {sc_detail}"),
                })
                continue
            results.append({
                "proposal_id": pid,
                "status": "verified_pass",
                "implemented_pr_number": impl_pr,
                "merge_commit_sha": merge_sha,
                "merged_at_utc": merged_iso,
                "prs_observed": len(post_prs),
                "window_required": window_req,
                "measured_value": 1.0,
                "revert_command": None,
                "reason": _cap_reason(f"standing_invariant satisfied: {sc_detail}"),
            })
            continue

        if len(post_prs) < window_req:
            results.append({
                "proposal_id": pid,
                "status": "measuring",
                "implemented_pr_number": impl_pr,
                "merge_commit_sha": merge_sha,
                "merged_at_utc": merged_iso,
                "prs_observed": len(post_prs),
                "window_required": window_req,
                "measured_value": None,
                "revert_command": None,
                "reason": f"Collected {len(post_prs)}/{window_req} post-merge PRs.",
            })
            continue

        window_slice = post_prs[:window_req]
        metrics, verdict_total, ci_check_total = _compute_window_metrics(
            window_slice, verdicts_by_pr, hub_metrics, prior_snapshot
        )
        metric_name = str(prop.get("target_metric") or "")
        measured = metrics.get(metric_name)
        revert_cmd = f"git revert {merge_sha}" if merge_sha else f"git revert <commit-for-{revert_target}>"

        hack_msg = _check_anti_hack_regression(prop, prior_snapshot, metrics, verdict_total, ci_check_total)
        if hack_msg is not None:
            results.append({
                "proposal_id": pid,
                "status": "invalidated_regression",
                "implemented_pr_number": impl_pr,
                "merge_commit_sha": merge_sha,
                "merged_at_utc": merged_iso,
                "prs_observed": len(window_slice),
                "window_required": window_req,
                "measured_value": measured,
                "revert_command": revert_cmd,
                "reason": _cap_reason(hack_msg),
            })
            continue

        if measured is None:
            results.append({
                "proposal_id": pid,
                "status": "measuring",
                "implemented_pr_number": impl_pr,
                "merge_commit_sha": merge_sha,
                "merged_at_utc": merged_iso,
                "prs_observed": len(window_slice),
                "window_required": window_req,
                "measured_value": None,
                "revert_command": None,
                "reason": _cap_reason(f"Metric '{metric_name}' unavailable for observed PR window."),
            })
            continue

        target_val = float(rb["target_value"])
        passed = _compare(measured, operator, target_val)
        if passed and isinstance(standing_check, dict):
            sc_passed, sc_detail = evaluate_standing_check(standing_check, repo_dir, standing_ref=standing_ref)
            if sc_passed is False:
                results.append({
                    "proposal_id": pid,
                    "status": "regressed_standing",
                    "implemented_pr_number": impl_pr,
                    "merge_commit_sha": merge_sha,
                    "merged_at_utc": merged_iso,
                    "prs_observed": len(window_slice),
                    "window_required": window_req,
                    "measured_value": measured,
                    "revert_command": revert_cmd,
                    "reason": _cap_reason(f"Metric passed but standing check failed: {sc_detail}"),
                })
                continue

        results.append({
            "proposal_id": pid,
            "status": "verified_pass" if passed else "rollback_triggered",
            "implemented_pr_number": impl_pr,
            "merge_commit_sha": merge_sha,
            "merged_at_utc": merged_iso,
            "prs_observed": len(window_slice),
            "window_required": window_req,
            "measured_value": measured,
            "revert_command": None if passed else revert_cmd,
            "reason": _cap_reason(
                f"{metric_name}={measured} satisfied {operator} {target_val}."
                if passed
                else f"{metric_name}={measured} failed {operator} {target_val}."
            ),
        })
    return results
