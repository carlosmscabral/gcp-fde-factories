"""Orchestrator for 0-token Kaizen telemetry collection, closed-loop proposal verification, and snapshot history.

Combines Tier A sources, Day-2 repo drift detection, dated snapshot history deltas, and
deterministic proposal verification (`verified_pass` / `rollback_triggered` / `invalidated_regression`).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import pathlib
import re
import time
import uuid
from typing import Any, Iterable, Iterator
from zoneinfo import ZoneInfo

from scripts.lib.io_utils import atomic_write_bytes, safe_write_text_no_symlink, sha256_bytes
from scripts.lib.kaizen_feedback import (
    MAX_DEFERRED_DIRECTIVES,
    _format_utc_z,
    _prune_conversation_cursors,
    collect_operator_feedback,
    extract_feedback_ids,
    filter_active_deferred_directives,
    merge_seen_directive_ids,
)
from scripts.lib.kaizen_sources import (
    HttpGetFn,
    RunCmdFn,
    collect_control_plane,
    collect_github_ci,
    collect_hub_metrics,
    collect_scratchpad,
    default_http_get,
    default_run_cmd,
)
from scripts.lib.kaizen_usage import (
    collect_agent_model_usage,
    collect_agents_with_deleted,
    collect_github_prs_for_attribution,
    collect_tokenomics_usage,
)
from scripts.lib.kaizen_verifier import (
    KAIZEN_REF_RE,
    _parse_iso,
    compute_kaizen_state_hash,
    load_kaizen_state,
    load_latest_prior_snapshot,
    load_proposals,
    serialize_proposal_state,
    verify_proposals,
    write_proposal_state,
)
from scripts.lib.pr_cost_estimate import build_unit_economics
from scripts.lib.schema_validator import find_schema_path, validate_against_schema

EXIT_CODE_IDLE = 3
EXIT_CODE_RETRY = 4
IDLE_CLOCK_SKEW_MARGIN_SECONDS = 120
ORPHAN_EMPTY_PENDING_HOURS = 2
AGING_FEEDBACK_DAYS = 5
TERMINAL_EVICTION_AGE_DAYS = 8
PER_RUN_SNAPSHOT_RETENTION_DAYS = 14
STATE_LOCK_TIMEOUT_SECONDS = 10.0
_PER_RUN_HEX_RE = re.compile(r"^[0-9a-f]{16}$")


class KaizenStateConflictError(RuntimeError):
    """Raised when proposals.state.json lock acquisition times out or an active write sees a concurrent mutation."""
_URGENT_PROPOSAL_STATUSES = frozenset({"rollback_triggered", "invalidated_regression", "regressed_standing"})
_TERMINAL_PRUNE_STATUSES = frozenset({"retired", "superseded", "reverted", "rejected"})
_DIRECTIVE_REF_LINE_RE = re.compile(r"(?im)^\s*(?:[-*]\s+)?Directive-Refs?\s*:\s*(.+)$")
_DIRECTIVE_REF_TOKEN_RE = re.compile(r"(?:msg|dec):[A-Za-z0-9_.:/@-]{1,116}", re.I)


def _extract_merged_pr_directive_refs(merged_prs: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Extracts `Directive-Ref(s):` IDs strictly from human-reviewed PR bodies carrying a `Kaizen-Ref:` trailer."""
    refs: dict[str, int] = {}
    for pr in merged_prs:
        if not isinstance(pr, dict):
            continue
        pr_num = pr.get("number")
        if not isinstance(pr_num, int) or isinstance(pr_num, bool) or pr_num < 1:
            continue
        # Ignore titles and commit messages so a worker cannot bury a suppression trailer inside a routine PR.
        body = str(pr.get("body") or "")
        if not KAIZEN_REF_RE.search(body):
            continue
        for rhs in _DIRECTIVE_REF_LINE_RE.findall(body):
            for match in _DIRECTIVE_REF_TOKEN_RE.findall(rhs.replace("`", "")):
                cleaned = match.rstrip(".:,;)").strip()
                if cleaned:
                    prefix, _, rest = cleaned.partition(":")
                    refs.setdefault(f"{prefix.lower()}:{rest}", pr_num)
    return refs


def _safe_nonneg_int(value: Any) -> int:
    """Converts a numeric value into a non-negative integer while ignoring booleans."""
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _is_kaizen_self_agent(slug: str, extra_excluded: set[str] | None = None) -> bool:
    """Returns True for ephemeral Kaizen analysts and Coordinators so self-wakes never loop."""
    norm = slug.strip().lower()
    if not norm:
        return False
    if extra_excluded and norm in extra_excluded:
        return True
    return (
        norm == "coordinator"
        or norm.endswith("-coordinator")
        or norm.startswith("kaizen-")
        or "kaizen-analyst" in norm
    )


def _load_configured_coordinator_slugs(repo_dir: pathlib.Path | None) -> set[str]:
    """Reads optional custom kaizen.coordinator_agent slugs from .factory/[*/]factory.yaml."""
    slugs: set[str] = set()
    if not (repo_dir and repo_dir.is_dir()):
        return slugs
    factory_dir = repo_dir / ".factory"
    if not factory_dir.is_dir():
        return slugs
    candidates = [factory_dir / "factory.yaml", *sorted(factory_dir.glob("*/factory.yaml"))]
    try:
        import yaml
    except ImportError:
        return slugs
    for path in candidates:
        if not path.is_file() or path.is_symlink():
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if isinstance(data, dict):
            kz = data.get("kaizen")
            if isinstance(kz, dict) and isinstance(kz.get("coordinator_agent"), str) and kz["coordinator_agent"].strip():
                slugs.add(kz["coordinator_agent"].strip().lower())
    return slugs


_OPERATOR_SENDERS_SPEC_CACHE: tuple[int, re.Pattern[str]] | None = None


def _get_operator_senders_spec() -> tuple[int, re.Pattern[str]] | None:
    """Loads kaizen.operator_senders maxItems and item pattern from schemas/factory.schema.json once."""
    global _OPERATOR_SENDERS_SPEC_CACHE
    if _OPERATOR_SENDERS_SPEC_CACHE is not None:
        return _OPERATOR_SENDERS_SPEC_CACHE
    schema_path = find_schema_path("factory.schema.json")
    if schema_path is None:
        return None
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        spec = schema["properties"]["kaizen"]["properties"]["operator_senders"]
        max_items = int(spec["maxItems"])
        pattern = re.compile(str(spec["items"]["pattern"]), re.ASCII)
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, re.error):
        return None
    _OPERATOR_SENDERS_SPEC_CACHE = (max_items, pattern)
    return _OPERATOR_SENDERS_SPEC_CACHE


def _format_factory_read_error(filename: str, exc: BaseException) -> str:
    """Returns a redacted factory.yaml read error without leaking raw YAML line text into shared snapshots."""
    code = "yaml_parse_error" if type(exc).__module__.startswith("yaml") else "file_read_error"
    mark = getattr(exc, "problem_mark", None)
    loc = f", line={mark.line + 1}, col={mark.column + 1}" if (mark is not None and hasattr(mark, "line") and hasattr(mark, "column")) else ""
    return f"operator_feedback: failed to read {filename} (code={code}, error={type(exc).__name__}{loc})"


def _load_configured_operator_senders(
    repo_dir: pathlib.Path | None,
    coordinator_slug: str | None = None,
) -> tuple[list[str], bool, list[str]]:
    """Reads optional `kaizen.operator_senders` allowlist and fails closed in unresolved monorepos."""
    if not (repo_dir and repo_dir.is_dir()):
        return [], False, []
    factory_dir = repo_dir / ".factory"
    if not factory_dir.is_dir():
        return [], False, []
    candidates = [factory_dir / "factory.yaml", *sorted(factory_dir.glob("*/factory.yaml"))]
    valid_paths = [p for p in candidates if p.is_file() and not p.is_symlink()]
    if not valid_paths:
        return [], False, []
    try:
        import yaml
    except ImportError:
        return [], False, []
    target_slug = (coordinator_slug or "").strip().lower()
    entries: list[tuple[str, list[str], str | None]] = []
    parse_errors: list[str] = []
    for path in valid_paths:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            # Omit raw exception prose because PyYAML includes config lines from outside kaizen.operator_senders (R2.3).
            parse_errors.append(_format_factory_read_error(path.name, exc))
            continue
        if not isinstance(data, dict):
            parse_errors.append(f"operator_feedback: invalid {path.name} root (code=invalid_root)")
            continue
        if "kaizen" not in data:
            continue
        if not isinstance(data.get("kaizen"), dict):
            parse_errors.append(f"operator_feedback: invalid kaizen section in {path.name} (code=invalid_kaizen)")
            continue
        kz = data["kaizen"]
        # Match schemas/factory.schema.json default `coordinator` when coordinator_agent is omitted.
        coord = str(kz.get("coordinator_agent") or "").strip().lower() or "coordinator"
        ops: list[str] = []
        entry_err: str | None = None
        if "operator_senders" in kz:
            raw_ops = kz.get("operator_senders")
            spec = _get_operator_senders_spec()
            if spec is None:
                entry_err = f"operator_feedback: cannot validate kaizen.operator_senders in {path.name} (code=schema_missing)"
            else:
                max_items, item_re = spec
                # Distinguish omitted key and empty list from null, oversized lists, or entries failing factory.schema.json (R2.4).
                if (
                    not isinstance(raw_ops, list)
                    or len(raw_ops) > max_items
                    or any(not isinstance(s, str) or "\n" in s or "\r" in s or not item_re.fullmatch(s) for s in raw_ops)
                ):
                    entry_err = f"operator_feedback: invalid kaizen.operator_senders in {path.name} (code=invalid_operator_senders)"
                else:
                    ops = list(raw_ops)
        entries.append((coord, ops, entry_err))
    if parse_errors:
        return [], True, parse_errors
    if not entries:
        return [], False, []
    any_ops = any(bool(ops) or bool(err) for _, ops, err in entries)
    if target_slug:
        matches = [(ops, err) for coord, ops, err in entries if coord == target_slug]
        if len(matches) == 1:
            ops, err = matches[0]
            if err:
                return [], True, [err]
            return ops, bool(ops), []
        if len(matches) > 1:
            match_errs = [err for _, err in matches if err]
            if any_ops:
                return [], True, [
                    *match_errs,
                    f"operator_feedback: ambiguous coordinator_agent '{target_slug}' in monorepo, failing closed on operator_senders",
                ]
            return [], False, []
    if len(entries) == 1:
        _, ops, err = entries[0]
        if err:
            return [], True, [err]
        return ops, bool(ops), []
    if any_ops:
        all_errs = [err for _, _, err in entries if err]
        label = target_slug or "<unset>"
        return [], True, [
            *all_errs,
            f"operator_feedback: unresolved monorepo coordinator_agent '{label}' with kaizen.operator_senders configured, failing closed",
        ]
    return [], False, []


def _is_path_inside(candidate: pathlib.Path | None, root: pathlib.Path | None) -> bool:
    """Returns True when candidate resolves inside root (used to untrust shared scratchpad files)."""
    if candidate is None or root is None:
        return False
    try:
        candidate.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except (OSError, ValueError):
        return False


_OS_TOP_LEVEL_SYMLINK_DIRS = frozenset({"/tmp", "/var", "/var/tmp", "/etc"})


def validate_private_kaizen_path(
    path: pathlib.Path,
    *,
    scratchpad_dir: pathlib.Path | None = None,
    out_path: pathlib.Path | None = None,
    trusted_root: pathlib.Path | None = None,
) -> None:
    """Validates a Coordinator-private Kaizen path against symlinks below trusted_root and scratchpad/out overlap."""
    abs_path = pathlib.Path(os.path.abspath(str(path)))
    if path.is_symlink() or abs_path.is_symlink():
        raise ValueError(f"Refusing to read or write through symlink: {path}")
    if trusted_root is not None:
        abs_root = pathlib.Path(os.path.abspath(str(trusted_root)))
        try:
            rel_parts = abs_path.relative_to(abs_root).parts
        except ValueError:
            rel_parts = ()
        if rel_parts:
            cur = abs_root
            for part in rel_parts[:-1]:
                cur = cur / part
                if cur.is_symlink():
                    raise ValueError(f"Refusing to traverse symlink below trusted private root: {cur}")
        else:
            if abs_path.parent.is_symlink():
                raise ValueError(f"Refusing to traverse symlink parent: {abs_path.parent}")
    else:
        # Check every ancestor (not just the first existing one) so a real directory inside a symlinked ancestor is caught (G3).
        for anc in abs_path.parents:
            if anc == anc.parent:
                break
            if str(anc) in _OS_TOP_LEVEL_SYMLINK_DIRS:
                continue
            if anc.is_symlink():
                raise ValueError(f"Refusing to read or write through symlink: {anc}")

    if scratchpad_dir is not None and _is_path_inside(path, scratchpad_dir):
        raise ValueError(f"Refusing Coordinator-private Kaizen path inside shared scratchpad: {path}")
    if out_path is not None:
        try:
            res_p = path.resolve(strict=False)
            res_out = out_path.resolve(strict=False)
            if res_p == res_out or _is_path_inside(res_out, res_p) or _is_path_inside(res_p, res_out):
                raise ValueError(f"Refusing Coordinator-private Kaizen path overlapping shared --out: {path}")
        except OSError as exc:
            raise ValueError(f"Could not resolve Kaizen path {path}: {exc}") from exc


def infer_trusted_private_root(path: pathlib.Path, *, repo_dir: pathlib.Path | None = None) -> pathlib.Path | None:
    """Infers the most specific lexical trusted private root (HOME or repo_dir) containing path (C4-8)."""
    abs_path = pathlib.Path(os.path.abspath(str(path)))
    candidates = [pathlib.Path.home()]
    if repo_dir is not None:
        candidates.append(repo_dir)
    best: pathlib.Path | None = None
    for root in candidates:
        abs_root = pathlib.Path(os.path.abspath(str(root)))
        try:
            abs_path.relative_to(abs_root)
        except ValueError:
            continue
        if best is None or len(abs_root.parts) > len(best.parts):
            best = abs_root
    return best


@contextlib.contextmanager
def kaizen_state_lock(
    state_path: pathlib.Path,
    *,
    scratchpad_dir: pathlib.Path | None = None,
    out_path: pathlib.Path | None = None,
    trusted_root: pathlib.Path | None = None,
    timeout_seconds: float = STATE_LOCK_TIMEOUT_SECONDS,
) -> Iterator[None]:
    """Acquires an exclusive non-blocking flock on proposals.state.json.lock with bounded retry wait."""
    validate_private_kaizen_path(state_path, scratchpad_dir=scratchpad_dir, out_path=out_path, trusted_root=trusted_root)
    lock_path = state_path.with_name(f"{state_path.name}.lock")
    validate_private_kaizen_path(lock_path, scratchpad_dir=scratchpad_dir, out_path=out_path, trusted_root=trusted_root)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.parent.is_symlink():
        raise ValueError(f"Refusing to create lockfile inside symlink directory: {lock_path.parent}")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError as exc:
        raise ValueError(f"Refusing to open lockfile {lock_path}: {exc}") from exc
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    locked = False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise KaizenStateConflictError(
                        f"Timed out waiting {timeout_seconds:.1f}s for exclusive lock on {lock_path}."
                    ) from None
                time.sleep(0.05)
        yield
    finally:
        if locked:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _advance_iso(existing: str | None, pending: str | None) -> str | None:
    """Returns pending when it is a valid UTC timestamp strictly after existing, else existing."""
    if not pending:
        return existing
    p_dt = _parse_iso(pending)
    if p_dt is None:
        return existing
    e_dt = _parse_iso(existing) if existing else None
    if e_dt is None or p_dt > e_dt:
        return pending
    return existing


def _max_utc_iso(*values: str | None) -> str | None:
    """Returns the latest valid UTC ISO string by parsed datetime instant, or None."""
    best_str: str | None = None
    best_dt: dt.datetime | None = None
    for val in values:
        if not val:
            continue
        parsed = _parse_iso(val)
        if parsed is None:
            continue
        if best_dt is None or parsed > best_dt:
            best_dt = parsed
            best_str = val
    return best_str


def _min_utc_iso(values: Iterable[str | None]) -> str | None:
    """Returns the earliest valid UTC ISO string by parsed datetime instant, or None."""
    best_str: str | None = None
    best_dt: dt.datetime | None = None
    for val in values:
        if not val:
            continue
        parsed = _parse_iso(val)
        if parsed is None:
            continue
        if best_dt is None or parsed < best_dt:
            best_dt = parsed
            best_str = val
    return best_str


def _clamp_iso_ceiling(candidate: str | None, ceiling_dt: dt.datetime) -> str | None:
    """Clamps candidate UTC timestamp to ceiling_dt using parsed datetime comparison."""
    if not candidate:
        return None
    cand_dt = _parse_iso(candidate)
    if cand_dt is None:
        return None
    return _format_utc_z(ceiling_dt) if cand_dt > ceiling_dt else candidate


def _can_advance_global_feedback_cursor(
    target_fb: str | None,
    *,
    final_conv_cursors: dict[str, str],
    final_dec_cursor: str | None,
    decisions_needs_anchor: bool,
    required_convs: Iterable[str],
    conv_list_outcome: str = "scanned",
) -> bool:
    """Returns True only when every skipped/incomplete/overflow/quarantined stream stays anchored <= target_fb."""
    if not target_fb or conv_list_outcome in ("skipped", "incomplete"):
        return False
    target_dt = _parse_iso(target_fb)
    if target_dt is None:
        return False
    if decisions_needs_anchor:
        dec_dt = _parse_iso(final_dec_cursor) if final_dec_cursor else None
        if dec_dt is None or dec_dt > target_dt:
            return False
    for cid in required_convs:
        c_iso = final_conv_cursors.get(cid)
        c_dt = _parse_iso(c_iso) if c_iso else None
        if c_dt is None or c_dt > target_dt:
            return False
    return True


def _apply_terminal_eviction(
    pending_ids: list[str],
    *,
    protected_delivered_ids: set[str],
    first_seen_map: dict[str, str],
    fallback_created_at: str | None,
    collected_ids: set[str],
    cursor_plan: dict[str, Any] | None,
    window_end_dt: dt.datetime,
    truncated: bool,
    has_operator_senders_error: bool,
    eviction_log: list[str],
) -> tuple[list[str], dict[str, str]]:
    """Evicts undelivered pending IDs without acking on full-coverage absence or >8d per-ID age limit."""
    if not pending_ids:
        return [], {}
    plan = cursor_plan if isinstance(cursor_plan, dict) else {}
    outcomes = plan.get("stream_outcomes") if isinstance(plan.get("stream_outcomes"), dict) else {}
    base_ok = (
        bool(plan)
        and plan.get("pending_feedback_cursor_utc") is not None
        and not truncated
        and not has_operator_senders_error
    )
    dec_full = base_ok and outcomes.get("decisions") == "scanned"
    conv_full = base_ok and outcomes.get("conversations") == "scanned" and outcomes.get("conversations_list") == "scanned"

    kept_ids: list[str] = []
    kept_first_seen: dict[str, str] = {}
    for pid in pending_ids:
        fs_iso = first_seen_map.get(pid) or fallback_created_at
        if pid in protected_delivered_ids or pid in collected_ids:
            kept_ids.append(pid)
            if fs_iso:
                kept_first_seen[pid] = fs_iso
            continue
        fs_dt = _parse_iso(fs_iso) if fs_iso else None
        if fs_dt is not None and (window_end_dt - fs_dt) > dt.timedelta(days=TERMINAL_EVICTION_AGE_DAYS):
            eviction_log.append(f"operator_feedback: undelivered pending {pid} evicted (age limit)")
            continue
        if pid.startswith("dec:"):
            can_evict = dec_full
        elif pid.startswith("msg:"):
            can_evict = conv_full
        else:
            can_evict = dec_full and conv_full
        if can_evict:
            eviction_log.append(f"operator_feedback: undelivered pending {pid} evicted (no longer collectable)")
            continue
        kept_ids.append(pid)
        if fs_iso:
            kept_first_seen[pid] = fs_iso
    return kept_ids, kept_first_seen


def _prune_stale_per_run_snapshots(out_path: pathlib.Path, now_utc: dt.datetime, *, keep_path: pathlib.Path | None = None) -> None:
    """Deletes stale per-run `<stem>.<16-hex><suffix>` files older than 14 days without following symlinks."""
    parent = out_path.parent
    if not parent.is_dir() or parent.is_symlink():
        return
    cutoff_ts = (now_utc - dt.timedelta(days=PER_RUN_SNAPSHOT_RETENTION_DAYS)).timestamp()
    prefix = f"{out_path.stem}."
    suffix = out_path.suffix
    try:
        entries = list(parent.iterdir())
    except OSError:
        return
    for entry in entries:
        if keep_path is not None and entry == keep_path:
            continue
        name = entry.name
        if not (name.startswith(prefix) and (not suffix or name.endswith(suffix))):
            continue
        mid = name[len(prefix) : len(name) - len(suffix) if suffix else len(name)]
        if not _PER_RUN_HEX_RE.fullmatch(mid):
            continue
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.stat(follow_symlinks=False).st_mtime < cutoff_ts:
                entry.unlink(missing_ok=True)
        except OSError:
            continue


def _active_unread_ids(
    cursors: dict[str, str],
    unread_ids: Iterable[str],
    global_cursor_utc: str | None,
) -> list[str]:
    """Returns unread conversation IDs whose cursor is strictly older than global_cursor_utc (R3-1)."""
    if not global_cursor_utc or not cursors:
        return []
    g_dt = _parse_iso(global_cursor_utc)
    if g_dt is None:
        return []
    out: list[str] = []
    for cid in dict.fromkeys(str(c).strip() for c in unread_ids if isinstance(c, str) and str(c).strip()):
        if cid not in cursors:
            continue
        c_dt = _parse_iso(cursors[cid])
        if c_dt is None or c_dt < g_dt:
            out.append(cid)
    return out


def _dedup_extend_errors(target: list[str], additions: Iterable[str]) -> None:
    """Appends truncated diagnostic lines without duplicating identical entries."""
    for msg in additions:
        trimmed = msg[:240]
        if trimmed not in target:
            target.append(trimmed)


def _expire_unlisted_unread_ids(
    unread_ids: list[str],
    cursors: dict[str, str],
    req_set: set[str],
    window_end_dt: dt.datetime | None,
    *,
    list_ok: bool,
    warnings_out: list[str],
) -> list[str]:
    """Drops unlisted unread anchors strictly past the 8-day eviction bound once list fetch succeeds (R4-1)."""
    if not unread_ids or window_end_dt is None or not list_ok:
        return list(unread_ids)
    kept: list[str] = []
    cutoff = dt.timedelta(days=TERMINAL_EVICTION_AGE_DAYS)
    for cid in unread_ids:
        if cid in req_set:
            kept.append(cid)
            continue
        ts = cursors.get(cid)
        c_dt = _parse_iso(ts) if isinstance(ts, str) else None
        if c_dt is not None and (window_end_dt - c_dt) > cutoff:
            msg = f"operator_feedback: 7d floor dropped unread anchor for {cid[:24]}"
            if msg not in warnings_out:
                warnings_out.append(msg)
            continue
        kept.append(cid)
    return kept


def _unlink_acked_snapshot(snap_path_str: str | None, run_id: str, scratchpad_dir: pathlib.Path | None) -> None:
    """Deletes the acked per-run snapshot strictly inside scratchpad_dir without traversing symlinks (G7, C4-9)."""
    if not snap_path_str or not run_id or scratchpad_dir is None:
        return
    if any(tok in run_id for tok in ("/", "\\", "..", "\n", "\r")):
        return
    snap_path = pathlib.Path(snap_path_str)
    if not snap_path.is_absolute():
        return
    if f".{run_id}." not in snap_path.name and not snap_path.name.endswith(f".{run_id}"):
        return
    abs_root = pathlib.Path(os.path.abspath(str(scratchpad_dir)))
    abs_snap = pathlib.Path(os.path.abspath(str(snap_path)))
    try:
        rel = abs_snap.relative_to(abs_root)
    except ValueError:
        return
    if not rel.parts or abs_root.is_symlink():
        return
    cur = abs_root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return
    if not _is_path_inside(abs_snap, abs_root):
        return
    try:
        if not abs_snap.is_file():
            return
        abs_snap.unlink(missing_ok=True)
    except OSError:
        return


def ack_pending_feedback(
    state_path: pathlib.Path,
    *,
    run_id: str,
    scratchpad_dir: pathlib.Path | None = None,
    trusted_root: pathlib.Path | None = None,
    lock_timeout_seconds: float = STATE_LOCK_TIMEOUT_SECONDS,
) -> tuple[str | None, int, bool]:
    """Promotes pending operator feedback cursors, delivered IDs, and deferred directives matching `run_id`.

    Returns `(cursor_utc, acked_count, applied)`. Skips as a no-op when no pending run exists,
    raises ValueError on `run_id` mismatch or invalid/corrupt state, raises KaizenStateConflictError
    on lock timeout, and leaves undelivered carry-over IDs in `pending_directive_ids`.
    """
    eff_root = trusted_root if trusted_root is not None else infer_trusted_private_root(state_path)
    with kaizen_state_lock(state_path, scratchpad_dir=scratchpad_dir, trusted_root=eff_root, timeout_seconds=lock_timeout_seconds):
        state = load_kaizen_state(state_path, strict=True)
        expected_run_id = state["pending_run_id"]
        if not expected_run_id:
            return state["feedback_cursor_utc"] or state["decisions_cursor_utc"], 0, False
        clean_run_id = (run_id or "").strip()
        if clean_run_id != expected_run_id:
            raise ValueError(f"Pending feedback run_id mismatch: expected '{expected_run_id}', got '{clean_run_id or '<empty>'}'.")

        required_anchors = list(state.get("pending_required_anchors") or ())
        decisions_needs_anchor = bool(state.get("pending_decisions_needs_anchor"))

        next_dec_cursor = _advance_iso(state["decisions_cursor_utc"], state["pending_decisions_cursor_utc"])
        merged_conv_cursors = dict(state["conversation_cursors"])
        for cid, pending_ts in state["pending_conversation_cursors"].items():
            advanced = _advance_iso(merged_conv_cursors.get(cid), pending_ts)
            if advanced:
                merged_conv_cursors[cid] = advanced
        prior_fb = state["feedback_cursor_utc"]
        cand_fb = _advance_iso(prior_fb, state["pending_feedback_cursor_utc"])
        prior_unread = list(state.get("unread_conversation_ids") or ())
        req_anchor_set = set(required_anchors)
        completed_on_ack = set(state["pending_conversation_cursors"].keys()) - req_anchor_set
        remaining_unread_pre = [cid for cid in dict.fromkeys([*prior_unread, *required_anchors]) if cid not in completed_on_ack]
        unread_prior_ack = _active_unread_ids(merged_conv_cursors, remaining_unread_pre, prior_fb)
        unread_cand_ack = _active_unread_ids(merged_conv_cursors, remaining_unread_pre, cand_fb)
        next_conv_cursors = _prune_conversation_cursors(
            merged_conv_cursors,
            protected_ids=[*required_anchors, *remaining_unread_pre],
            global_cursor_utc=prior_fb,
            lagging_only_ids=remaining_unread_pre,
        )
        if (
            cand_fb
            and cand_fb != prior_fb
            and not _can_advance_global_feedback_cursor(
                cand_fb,
                final_conv_cursors=next_conv_cursors,
                final_dec_cursor=next_dec_cursor,
                decisions_needs_anchor=decisions_needs_anchor and state["pending_decisions_cursor_utc"] is None,
                required_convs=[*required_anchors, *unread_prior_ack, *unread_cand_ack],
            )
        ):
            next_fb_cursor = prior_fb
        else:
            next_fb_cursor = cand_fb
        # Keep every unread ID still retained in next_conv_cursors until a completed scan promotes it (G-R4.1).
        next_unread_ack = [cid for cid in remaining_unread_pre if cid in next_conv_cursors]

        # Move strictly pending_delivered_ids into acked_directive_ids (legacy state without the key is normalized on load).
        if state["pending_delivered_ids"] is None:
            delivered_ids = list(state["pending_directive_ids"])
        else:
            delivered_ids = list(state["pending_delivered_ids"])
        delivered_set = set(delivered_ids)
        remaining_pending_ids = [pid for pid in state["pending_directive_ids"] if pid not in delivered_set]
        remaining_first_seen = {
            pid: ts
            for pid, ts in (state.get("pending_directive_first_seen") or {}).items()
            if pid in remaining_pending_ids
        }
        next_acked = merge_seen_directive_ids(state["acked_directive_ids"], delivered_ids)

        # Promote only delivered explicit directives to deferred_directives; retain undelivered overflow in pending (G4).
        deferred_by_id: dict[str, dict[str, Any]] = {}
        for item in state["deferred_directives"]:
            if not isinstance(item, dict) or item.get("already_proposed") is True:
                continue
            iid = str(item.get("id") or "").strip()
            if iid:
                deferred_by_id[iid] = {**item, "already_proposed": False}
        remaining_pending_set = set(remaining_pending_ids)
        remaining_pending_explicit: list[dict[str, Any]] = []
        for item in state["pending_explicit_directives"]:
            if not isinstance(item, dict) or item.get("already_proposed") is True:
                continue
            iid = str(item.get("id") or "").strip()
            if not iid:
                continue
            if iid in delivered_set:
                deferred_by_id[iid] = {**item, "already_proposed": False}
            elif iid in remaining_pending_set:
                remaining_pending_explicit.append({**item, "already_proposed": False})
        next_created_at = (
            (_min_utc_iso(remaining_first_seen.values()) or state.get("pending_created_at_utc"))
            if (remaining_pending_ids or remaining_pending_explicit)
            else None
        )
        # Retain up to 2x cap across ack so the next collector run evicts resolved items before logging true cap overflows.
        next_deferred = sorted(
            deferred_by_id.values(),
            key=lambda it: (str(it.get("ts_utc") or ""), str(it.get("id") or "")),
            reverse=True,
        )[: MAX_DEFERRED_DIRECTIVES * 2]

        old_snap_path = state.get("pending_snapshot_path")
        proposals_list = list(state["proposals"].values())
        write_proposal_state(
            state_path,
            proposals_list,
            feedback_cursor_utc=next_fb_cursor,
            conversation_cursors=next_conv_cursors or None,
            unread_conversation_ids=next_unread_ack,
            conversation_failures=state["conversation_failures"] or None,
            decisions_cursor_utc=next_dec_cursor,
            acked_directive_ids=next_acked or None,
            deferred_directives=next_deferred or None,
            pending_run_id=None,
            pending_created_at_utc=next_created_at,
            pending_feedback_cursor_utc=None,
            pending_conversation_cursors=None,
            pending_decisions_cursor_utc=None,
            pending_directive_ids=remaining_pending_ids or None,
            pending_delivered_ids=None,
            pending_directive_first_seen=remaining_first_seen or None,
            pending_explicit_directives=remaining_pending_explicit or None,
            pending_snapshot_path=None,
            pending_required_anchors=None,
            pending_decisions_needs_anchor=False,
        )
        _unlink_acked_snapshot(old_snap_path, clean_run_id, scratchpad_dir)
        return next_fb_cursor or next_dec_cursor, len(delivered_ids), True


def _extract_work_item_calls(snapshot: dict[str, Any], excluded: set[str] | None = None) -> dict[str, int]:
    """Extracts per-work-item model_calls for non-self delivery agents (WK-008 safe)."""
    ue = snapshot.get("unit_economics")
    if not isinstance(ue, dict):
        return {}
    by_wi: dict[str, int] = {}
    for item in ue.get("by_work_item") or []:
        if not isinstance(item, dict):
            continue
        wi = str(item.get("work_item") or "").strip()
        if not wi:
            continue
        agents = [str(s).strip() for s in (item.get("agents") or []) if isinstance(s, str) and s.strip()]
        if agents and all(_is_kaizen_self_agent(a, excluded) for a in agents):
            continue
        by_wi[wi] = by_wi.get(wi, 0) + _safe_nonneg_int(item.get("model_calls"))
    return by_wi


def _extract_fallback_model_calls(snapshot: dict[str, Any]) -> int:
    """Extracts fallback API call totals when unit_economics is unavailable (WK-008 safe)."""
    hm = snapshot.get("hub_metrics")
    if isinstance(hm, dict):
        tu = hm.get("tokenomics_usage")
        if isinstance(tu, dict):
            totals = tu.get("totals")
            if isinstance(totals, dict):
                return _safe_nonneg_int(totals.get("apiCalls") or totals.get("model_calls"))
    return 0


def _extract_tool_call_map(snapshot: dict[str, Any]) -> dict[str, int]:
    """Maps tool names to call counts from hub_metrics.tool_error_rates."""
    hm = snapshot.get("hub_metrics")
    if not isinstance(hm, dict):
        return {}
    rates = hm.get("tool_error_rates")
    if not isinstance(rates, list):
        return {}
    result: dict[str, int] = {}
    for row in rates:
        if isinstance(row, dict) and isinstance(row.get("tool"), str) and row["tool"].strip():
            tool = row["tool"].strip()
            result[tool] = result.get(tool, 0) + _safe_nonneg_int(row.get("calls"))
    return result


def _extract_agent_ids(snapshot: dict[str, Any], excluded: set[str] | None = None) -> set[str]:
    """Collects non-self agent slugs and IDs across unit_economics, hub_metrics, and control_plane."""
    ids: set[str] = set()
    ue = snapshot.get("unit_economics")
    if isinstance(ue, dict):
        for item in ue.get("by_work_item") or []:
            if isinstance(item, dict):
                for slug in item.get("agents") or []:
                    if isinstance(slug, str) and slug.strip() and not _is_kaizen_self_agent(slug, excluded):
                        ids.add(slug.strip())
        unattr = ue.get("unattributed_overhead")
        if isinstance(unattr, dict):
            for slug in unattr.get("agent_slugs") or []:
                if isinstance(slug, str) and slug.strip() and not _is_kaizen_self_agent(slug, excluded):
                    ids.add(slug.strip())
    hm = snapshot.get("hub_metrics")
    if isinstance(hm, dict):
        for row in hm.get("agents") or []:
            if isinstance(row, dict):
                candidates = [
                    str(row.get(k)).strip()
                    for k in ("slug", "name", "template", "agentId")
                    if isinstance(row.get(k), str) and str(row.get(k)).strip()
                ]
                if not candidates or any(_is_kaizen_self_agent(c, excluded) for c in candidates):
                    continue
                ident = row.get("slug") or row.get("name") or row.get("agentId")
                if isinstance(ident, str) and ident.strip():
                    ids.add(ident.strip())
    cp = snapshot.get("control_plane")
    if isinstance(cp, dict):
        for key in ("stalled_agents", "limits_exceeded_agents"):
            for slug in cp.get(key) or []:
                if isinstance(slug, str) and slug.strip() and not _is_kaizen_self_agent(slug, excluded):
                    ids.add(slug.strip())
    return ids


def _extract_ue_non_self_agent_total(snapshot: dict[str, Any], excluded: set[str] | None = None) -> int:
    """Counts non-self delivery agents in unit_economics so Kaizen self-runs do not trigger wakes."""
    ue = snapshot.get("unit_economics")
    if not isinstance(ue, dict):
        return 0
    slugs: set[str] = set()
    has_explicit_wi_agents = False
    for item in ue.get("by_work_item") or []:
        if isinstance(item, dict):
            raw_agents = item.get("agents")
            if isinstance(raw_agents, list) and raw_agents:
                has_explicit_wi_agents = True
            for slug in raw_agents or []:
                if isinstance(slug, str) and slug.strip() and not _is_kaizen_self_agent(slug, excluded):
                    slugs.add(slug.strip())
    unattr = ue.get("unattributed_overhead")
    if isinstance(unattr, dict):
        for slug in unattr.get("agent_slugs") or []:
            if isinstance(slug, str) and slug.strip() and not _is_kaizen_self_agent(slug, excluded):
                slugs.add(slug.strip())
    if has_explicit_wi_agents:
        return len(slugs)
    totals = ue.get("totals")
    attributed = _safe_nonneg_int(totals.get("attributed_agents")) if isinstance(totals, dict) else 0
    return max(attributed, len(slugs))


def _verdict_total(snapshot: dict[str, Any]) -> int:
    """Sums all recorded Verdict counts from snapshot scratchpad metrics."""
    sp = snapshot.get("scratchpad")
    if not isinstance(sp, dict):
        return 0
    vc = sp.get("verdict_counts")
    if not isinstance(vc, dict):
        return 0
    return sum(_safe_nonneg_int(v) for v in vc.values())


def _compute_tool_calls_delta(curr_tools: dict[str, int], prev_tools: dict[str, int]) -> int:
    """Computes non-negative per-tool call increases without treating sample decreases as resets (N5)."""
    return sum(max(0, curr_calls - prev_tools.get(tool, 0)) for tool, curr_calls in curr_tools.items())


def _count_new_operator_directives(snapshot: dict[str, Any]) -> int:
    """Counts unproposed explicit operator directives so tagged directives wake idle Kaizen cycles."""
    feedback = snapshot.get("operator_feedback")
    if not isinstance(feedback, dict):
        return 0
    explicit = feedback.get("explicit_directives")
    if not isinstance(explicit, list):
        return 0
    return sum(
        1
        for item in explicit
        if isinstance(item, dict) and item.get("already_proposed") is False
    )


def compute_activity_delta(
    current_snapshot: dict[str, Any],
    prior_snapshot: dict[str, Any] | None,
    *,
    merged_prs: list[dict[str, Any]] | None = None,
    exclude_agents: set[str] | None = None,
    floored_streams: Iterable[str] | None = None,
    cursor_plan: dict[str, Any] | None = None,
    pending_run_id: str | None = None,
    pending_created_at_utc: str | None = None,
    pending_explicit_directives: Iterable[dict[str, Any]] | None = None,
    pending_directive_ids: Iterable[str] | None = None,
    pending_delivered_ids: Iterable[str] | None = None,
    prior_feedback_cursor_utc: str | None = None,
    prior_conversation_cursors: dict[str, str] | None = None,
    prior_unread_conversation_ids: Iterable[str] | None = None,
    prior_decisions_cursor_utc: str | None = None,
    has_operator_senders_error: bool = False,
    window_end_utc: str | None = None,
) -> dict[str, Any]:
    """Computes a WK-008-safe, self-wake-free quiet-wake activity delta against prior_snapshot."""
    excluded = {s.strip().lower() for s in (exclude_agents or set()) if s.strip()}
    curr_gh = current_snapshot.get("github_ci") if isinstance(current_snapshot.get("github_ci"), dict) else {}
    sample_size_prs = _safe_nonneg_int(curr_gh.get("merged_prs"))
    curr_props = current_snapshot.get("proposal_verifications") or []
    curr_urgent_ids = {
        str(p.get("proposal_id"))
        for p in curr_props
        if isinstance(p, dict) and p.get("proposal_id") and str(p.get("status") or "") in _URGENT_PROPOSAL_STATUSES
    }
    curr_wi_calls = _extract_work_item_calls(current_snapshot, excluded)
    curr_ue = current_snapshot.get("unit_economics")
    curr_tool_map = _extract_tool_call_map(current_snapshot)
    new_operator_directives = _count_new_operator_directives(current_snapshot)

    if not isinstance(prior_snapshot, dict):
        reasons = ["no_prior_snapshot"]
        if curr_urgent_ids:
            reasons.append("urgent_proposal_alert")
        if new_operator_directives > 0:
            reasons.append("new_operator_directives")
        init_calls = sum(curr_wi_calls.values()) if isinstance(curr_ue, dict) else _extract_fallback_model_calls(current_snapshot)
        return {
            "has_new_activity": True,
            "baseline_found": False,
            "reasons": reasons,
            "new_merged_prs": sample_size_prs,
            "new_agent_runs": max(
                _extract_ue_non_self_agent_total(current_snapshot, excluded),
                len(_extract_agent_ids(current_snapshot, excluded)),
                0 if isinstance(curr_ue, dict) else _safe_nonneg_int((current_snapshot.get("control_plane") or {}).get("agent_count")),
            ),
            "new_model_calls": init_calls,
            "new_tool_calls": sum(curr_tool_map.values()),
            "proposal_state_changes": len(curr_props),
            "sample_size_prs": sample_size_prs,
            "new_operator_directives": new_operator_directives,
        }

    reasons: list[str] = []
    prev_gh = prior_snapshot.get("github_ci") if isinstance(prior_snapshot.get("github_ci"), dict) else {}
    curr_pr_nums = curr_gh.get("merged_pr_numbers")
    prev_pr_nums = prev_gh.get("merged_pr_numbers")
    if isinstance(curr_pr_nums, list) and isinstance(prev_pr_nums, list):
        new_merged_prs = len(set(curr_pr_nums) - set(prev_pr_nums))
    else:
        prior_ts = _parse_iso(prior_snapshot.get("collected_at_utc"))
        if prior_ts is not None and isinstance(merged_prs, list):
            new_merged_prs = sum(
                1
                for pr in merged_prs
                if isinstance(pr, dict) and (pr_dt := _parse_iso(pr.get("mergedAt"))) is not None and pr_dt > prior_ts
            )
        else:
            new_merged_prs = max(0, sample_size_prs - _safe_nonneg_int(prev_gh.get("merged_prs")))
        # Force a single baseline upgrade when a legacy snapshot sits at the 25-PR cap without merged_pr_numbers.
        if new_merged_prs == 0 and isinstance(curr_pr_nums, list) and not isinstance(prev_pr_nums, list) and sample_size_prs >= 25:
            reasons.append("legacy_baseline_upgrade")
    if new_merged_prs > 0:
        reasons.append("new_merged_prs")

    prev_ue = prior_snapshot.get("unit_economics")
    has_ue_both = isinstance(curr_ue, dict) and isinstance(prev_ue, dict)
    new_agent_ids = len(_extract_agent_ids(current_snapshot, excluded) - _extract_agent_ids(prior_snapshot, excluded))
    new_ue_agents = max(
        0,
        _extract_ue_non_self_agent_total(current_snapshot, excluded) - _extract_ue_non_self_agent_total(prior_snapshot, excluded),
    )
    if has_ue_both:
        new_agent_runs = max(new_ue_agents, new_agent_ids)
    else:
        curr_cp_agents = _safe_nonneg_int((current_snapshot.get("control_plane") or {}).get("agent_count"))
        prev_cp_agents = _safe_nonneg_int((prior_snapshot.get("control_plane") or {}).get("agent_count"))
        new_agent_runs = max(max(0, curr_cp_agents - prev_cp_agents), new_ue_agents, new_agent_ids)
    if new_agent_runs > 0:
        reasons.append("new_agent_runs")

    # Compare per-work-item calls when unit_economics is active so rolling 7d shrink never masks new calls
    # and Kaizen/Coordinator self-calls in unattributed_overhead never trigger a self-wake loop.
    if has_ue_both:
        prev_wi_calls = _extract_work_item_calls(prior_snapshot, excluded)
        new_model_calls = sum(max(0, calls - prev_wi_calls.get(wi, 0)) for wi, calls in curr_wi_calls.items())
        # Prefer the separated unattributed_worker_overhead bucket when present so mixed coordinator + worker
        # traffic wakes strictly on worker call increases without self-waking on coordinator overhead (#123).
        curr_worker_ov = curr_ue.get("unattributed_worker_overhead")
        prev_worker_ov = prev_ue.get("unattributed_worker_overhead")
        if isinstance(curr_worker_ov, dict) and isinstance(prev_worker_ov, dict):
            curr_w_slugs = [str(s) for s in (curr_worker_ov.get("agent_slugs") or []) if isinstance(s, str) and s.strip()]
            if not any(_is_kaizen_self_agent(s, excluded) for s in curr_w_slugs):
                new_model_calls += max(
                    0,
                    _safe_nonneg_int(curr_worker_ov.get("model_calls")) - _safe_nonneg_int(prev_worker_ov.get("model_calls")),
                )
        else:
            # Legacy snapshots without split buckets: include unattributed_overhead only when no self-agent is mixed in.
            curr_unattr = curr_ue.get("unattributed_overhead") if isinstance(curr_ue.get("unattributed_overhead"), dict) else {}
            prev_unattr = prev_ue.get("unattributed_overhead") if isinstance(prev_ue.get("unattributed_overhead"), dict) else {}
            curr_u_slugs = [str(s) for s in (curr_unattr.get("agent_slugs") or []) if isinstance(s, str) and s.strip()]
            if curr_u_slugs and not any(_is_kaizen_self_agent(s, excluded) for s in curr_u_slugs):
                new_model_calls += max(
                    0,
                    _safe_nonneg_int(curr_unattr.get("model_calls")) - _safe_nonneg_int(prev_unattr.get("model_calls")),
                )
    else:
        curr_fb = sum(curr_wi_calls.values()) if isinstance(curr_ue, dict) else _extract_fallback_model_calls(current_snapshot)
        prev_fb = (
            sum(_extract_work_item_calls(prior_snapshot, excluded).values())
            if isinstance(prev_ue, dict)
            else _extract_fallback_model_calls(prior_snapshot)
        )
        new_model_calls = max(0, curr_fb - prev_fb)
    if new_model_calls > 0:
        reasons.append("new_model_calls")

    prev_tool_map = _extract_tool_call_map(prior_snapshot)
    # Hub tool_error_rates samples top-10 tools across the newest 100 sessions (including Kaizen self-runs)
    # and shrinks on session rolloff, so keep new_tool_calls informational and never wake on it (N5).
    new_tool_calls = _compute_tool_calls_delta(curr_tool_map, prev_tool_map)

    prev_prop_map = {
        str(p.get("proposal_id")): str(p.get("status") or "")
        for p in (prior_snapshot.get("proposal_verifications") or [])
        if isinstance(p, dict) and p.get("proposal_id")
    }
    proposal_state_changes = 0
    newly_urgent = False
    for p in curr_props:
        if not isinstance(p, dict) or not p.get("proposal_id"):
            continue
        pid = str(p["proposal_id"])
        curr_st = str(p.get("status") or "")
        prev_st = prev_prop_map.get(pid)
        # Do not self-wake when a newly authored proposal enters the registry as "proposed" for the first time.
        if prev_st is None and curr_st == "proposed":
            continue
        if prev_st != curr_st:
            proposal_state_changes += 1
            if curr_st in _URGENT_PROPOSAL_STATUSES:
                newly_urgent = True
    if proposal_state_changes > 0:
        reasons.append("proposal_state_changes")
    if newly_urgent:
        reasons.append("urgent_proposal_alert")

    if _verdict_total(current_snapshot) > _verdict_total(prior_snapshot):
        reasons.append("new_verdicts")
    curr_events = _safe_nonneg_int((current_snapshot.get("scratchpad") or {}).get("kaizen_events_count"))
    prev_events = _safe_nonneg_int((prior_snapshot.get("scratchpad") or {}).get("kaizen_events_count"))
    if curr_events > prev_events:
        reasons.append("new_kaizen_events")
    if _safe_nonneg_int(curr_gh.get("failed_ci_runs")) > _safe_nonneg_int(prev_gh.get("failed_ci_runs")):
        reasons.append("new_failed_ci_runs")
    curr_drift = bool((current_snapshot.get("repo_drift") or {}).get("drift_detected"))
    prev_drift = bool((prior_snapshot.get("repo_drift") or {}).get("drift_detected"))
    if curr_drift and not prev_drift:
        reasons.append("new_repo_drift")
    if new_operator_directives > 0:
        reasons.append("new_operator_directives")

    # Aging operator feedback (>5d) from deliverable fresh items, carried pending_explicit_directives, or active pending run.
    ops_err = bool(
        has_operator_senders_error
        or (isinstance(cursor_plan, dict) and cursor_plan.get("operator_senders_error"))
    )
    ref_end_dt = _parse_iso(window_end_utc) or _parse_iso(current_snapshot.get("collected_at_utc"))
    if ref_end_dt is not None:
        aging_timestamps: list[str] = []
        fb_obj = current_snapshot.get("operator_feedback")
        # Omit fresh items while operator_senders has an error because active runs cannot clear downgraded items (R2-1).
        if isinstance(fb_obj, dict) and not ops_err:
            for bucket in ("human_chat_signals", "decided_prompts", "explicit_directives"):
                for item in fb_obj.get(bucket) or ():
                    if isinstance(item, dict) and isinstance(item.get("ts_utc"), str):
                        aging_timestamps.append(item["ts_utc"])
        for item in pending_explicit_directives or ():
            if isinstance(item, dict) and isinstance(item.get("ts_utc"), str):
                aging_timestamps.append(item["ts_utc"])
        if pending_run_id and pending_created_at_utc and (list(pending_directive_ids or ()) or list(pending_delivered_ids or ())):
            aging_timestamps.append(pending_created_at_utc)
        if any(
            (ts_dt := _parse_iso(ts)) is not None and (ref_end_dt - ts_dt) > dt.timedelta(days=AGING_FEEDBACK_DAYS)
            for ts in aging_timestamps
        ):
            reasons.append("aging_operator_feedback")

    # Heal-gated operator_feedback_floor_gap: controls ONLY adding this reason, never suppressing other reasons.
    # Omit while operator_senders has an error because the active writer holds cursors and cannot heal (R2-1, R2.2).
    fl_list = [str(s) for s in (floored_streams or ()) if str(s)]
    if fl_list and isinstance(cursor_plan, dict) and not ops_err:
        plan_fb = cursor_plan.get("pending_feedback_cursor_utc")
        plan_dec = cursor_plan.get("pending_decisions_cursor_utc")
        plan_conv = cursor_plan.get("pending_conversation_cursors") or {}
        req_convs = list(cursor_plan.get("required_anchored_conversations") or ())
        dec_needs_anchor = bool(cursor_plan.get("decisions_needs_anchor"))
        list_outcome = str((cursor_plan.get("stream_outcomes") or {}).get("conversations_list") or "scanned")

        all_healable = True
        for stream_key in fl_list:
            if stream_key == "default":
                if not plan_fb:
                    all_healable = False
                    break
                proj_conv = dict(prior_conversation_cursors or {})
                for cid, ats in (cursor_plan.get("anchor_conversation_cursors") or {}).items():
                    proj_conv.setdefault(cid, ats)
                for cid, pts in plan_conv.items():
                    adv = _advance_iso(proj_conv.get(cid), pts)
                    if adv:
                        proj_conv[cid] = adv
                prior_fb_proj = prior_feedback_cursor_utc or cursor_plan.get("anchor_feedback_cursor_utc")
                req_set_proj = set(req_convs)
                base_unread_proj = (
                    list(prior_unread_conversation_ids)
                    if prior_unread_conversation_ids is not None
                    else list(proj_conv.keys())
                )
                rem_unread_proj = [
                    cid for cid in dict.fromkeys([*base_unread_proj, *req_convs])
                    if cid in req_set_proj or cid not in plan_conv
                ]
                proj_lag_prior = _active_unread_ids(proj_conv, rem_unread_proj, prior_fb_proj)
                proj_lag_cand = _active_unread_ids(proj_conv, rem_unread_proj, plan_fb)
                proj_conv = _prune_conversation_cursors(
                    proj_conv,
                    protected_ids=[*req_convs, *rem_unread_proj],
                    global_cursor_utc=prior_fb_proj,
                    lagging_only_ids=rem_unread_proj,
                )
                proj_dec = _advance_iso(
                    prior_decisions_cursor_utc or cursor_plan.get("anchor_decisions_cursor_utc"),
                    plan_dec,
                )
                if not _can_advance_global_feedback_cursor(
                    plan_fb,
                    final_conv_cursors=proj_conv,
                    final_dec_cursor=proj_dec,
                    decisions_needs_anchor=dec_needs_anchor,
                    required_convs=[*req_convs, *proj_lag_prior, *proj_lag_cand],
                    conv_list_outcome=list_outcome,
                ):
                    all_healable = False
                    break
            elif stream_key == "decisions":
                if not plan_dec:
                    all_healable = False
                    break
            elif stream_key.startswith("conv:"):
                if not plan_conv.get(stream_key[5:]):
                    all_healable = False
                    break
        if all_healable:
            reasons.append("operator_feedback_floor_gap")

    return {
        "has_new_activity": bool(reasons),
        "baseline_found": True,
        "reasons": reasons,
        "new_merged_prs": new_merged_prs,
        "new_agent_runs": new_agent_runs,
        "new_model_calls": new_model_calls,
        "new_tool_calls": new_tool_calls,
        "proposal_state_changes": proposal_state_changes,
        "sample_size_prs": sample_size_prs,
        "new_operator_directives": new_operator_directives,
    }


def _collect_optional_drift(
    repo_dir: pathlib.Path | None,
    toolchain_manifest: pathlib.Path | None,
) -> tuple[str, dict[str, Any], list[str]]:
    """Runs the static brownfield scanner in drift mode with safe error degradation."""
    empty = {"drift_detected": False, "missing_binaries": [], "notes": []}
    if not (repo_dir and repo_dir.exists()):
        return "skipped", empty, []
    try:
        from scripts.lib.onboard_scanner import detect_repo_drift

        return "ok", detect_repo_drift(repo_dir, toolchain_manifest), []
    except Exception as exc:
        return "error", empty, [f"repo_drift: scan failed: {exc}"]


def _resolve_proposals_path(
    explicit: pathlib.Path | None,
    repo_dir: pathlib.Path | None,
    scratchpad_dir: pathlib.Path | None,
) -> pathlib.Path | None:
    """Resolves the proposal registry from explicit path, .factory/kaizen/, or scratchpad."""
    candidates = [
        explicit,
        (repo_dir / ".factory" / "kaizen" / "proposals.jsonl") if repo_dir else None,
        (scratchpad_dir / "kaizen-proposals.jsonl") if scratchpad_dir else None,
    ]
    for cand in candidates:
        if cand and cand.is_file():
            return cand
    return None


def build_kaizen_snapshot(
    hub_url: str = "",
    project_id: str = "",
    agent_token: str = "",
    auth_headers: dict[str, str] | None = None,
    repo_dir: pathlib.Path | None = None,
    scratchpad_dir: pathlib.Path | None = None,
    verdicts_dir: pathlib.Path | None = None,
    workarounds_path: pathlib.Path | None = None,
    proposals_path: pathlib.Path | None = None,
    proposal_state_path: pathlib.Path | None = None,
    standing_ref: str | None = None,
    history_dir: pathlib.Path | None = None,
    use_history: bool = True,
    out_path: pathlib.Path | None = None,
    toolchain_manifest: pathlib.Path | None = None,
    include_drift: bool = True,
    today: dt.date | None = None,
    now_utc: dt.datetime | None = None,
    coordinator_slug: str | None = None,
    operator_senders: list[str] | None = None,
    time_zone: str = "America/Sao_Paulo",
    usage_since: str = "7d",
    pricing_path: pathlib.Path | None = None,
    cursor_plan_out: dict[str, Any] | None = None,
    meta_out: dict[str, Any] | None = None,
    http_get: HttpGetFn = default_http_get,
    run_cmd: RunCmdFn = default_run_cmd,
) -> dict[str, Any]:
    """Collects telemetry, evaluates open Kaizen proposals, and returns a snapshot dict."""
    resolved_auth = dict(auth_headers or {})
    if not resolved_auth and agent_token:
        resolved_auth = {"X-Scion-Agent-Token": agent_token}

    all_errors: list[str] = []
    cp_status, cp_data, agent_ids, cp_errs = collect_control_plane(
        hub_url, run_cmd=run_cmd, project_id=project_id
    )
    all_errors.extend(cp_errs)

    hm_status, hm_data, hm_errs = collect_hub_metrics(
        hub_url, project_id, resolved_auth, agent_ids, http_get=http_get
    )
    all_errors.extend(hm_errs)

    _, usage_data, usage_errs = collect_tokenomics_usage(hub_url, project_id, since=usage_since, run_cmd=run_cmd)
    hm_data["tokenomics_usage"] = usage_data
    all_errors.extend(usage_errs)

    gh_status, gh_data, merged_prs, gh_errs = collect_github_ci(repo_dir, run_cmd=run_cmd)
    all_errors.extend(gh_errs)

    ue_status, ue_usage, ue_errs = collect_agent_model_usage(hub_url, project_id, since=usage_since, run_cmd=run_cmd)
    all_errors.extend(ue_errs)
    unit_economics: dict[str, Any] | None = None
    deleted_agents: list[dict[str, Any]] = []
    if ue_status == "ok" and ue_usage is not None:
        del_status, deleted_agents, del_errs = collect_agents_with_deleted(hub_url, project_id, run_cmd=run_cmd)
        all_errors.extend(del_errs)
        attr_prs = collect_github_prs_for_attribution(repo_dir, merged_prs=merged_prs, run_cmd=run_cmd)
        configured_coords = _load_configured_coordinator_slugs(repo_dir)
        base_standing: set[str] = set(configured_coords)
        standing_ids: set[str] = set()
        standing_slugs: set[str] = set(configured_coords)
        for ag in deleted_agents:
            if not isinstance(ag, dict):
                continue
            tmpl = str(ag.get("template") or "").strip()
            id_vals = [str(ag.get(k) or "").strip() for k in ("slug", "name") if str(ag.get(k) or "").strip()]
            # Match against immutable base_standing and propagate only id/slug/name (never template) (C4-3).
            if (tmpl and _is_kaizen_self_agent(tmpl, base_standing)) or any(_is_kaizen_self_agent(v, base_standing) for v in id_vals):
                if aid := str(ag.get("id") or "").strip():
                    standing_ids.add(aid.lower())
                standing_slugs.update(v.lower() for v in id_vals)
        try:
            unit_economics = build_unit_economics(
                ue_usage,
                deleted_agents,
                attr_prs,
                since=usage_since,
                pricing_path=pricing_path,
                agents_status=del_status,
                standing_agent_ids=standing_ids,
                standing_agent_slugs=standing_slugs,
            )
        except (OSError, ValueError) as exc:
            all_errors.append(f"unit_economics: failed to build rollup: {exc}")

    resolved_verdicts = verdicts_dir or (repo_dir / ".factory" / "verdicts" if repo_dir else None)
    backlog_path = (repo_dir / ".factory" / "modernization-backlog.yaml") if repo_dir else None
    sp_status, sp_data, verdicts_by_pr, sp_errs = collect_scratchpad(
        scratchpad_dir,
        resolved_verdicts,
        workarounds_path,
        backlog_path=backlog_path,
        today=today,
        time_zone=time_zone,
    )
    all_errors.extend(sp_errs)

    if include_drift:
        dr_status, dr_data, dr_errs = _collect_optional_drift(repo_dir, toolchain_manifest)
        all_errors.extend(dr_errs)
    else:
        dr_status, dr_data = "skipped", {"drift_detected": False, "missing_binaries": [], "notes": []}

    ref_date_str = (today or dt.datetime.now(ZoneInfo(time_zone)).date()).isoformat()
    resolved_history = (
        (history_dir or ((repo_dir / ".factory" / "kaizen" / "snapshots") if repo_dir else None))
        if use_history
        else None
    )
    if resolved_history is not None:
        validate_private_kaizen_path(
            resolved_history,
            scratchpad_dir=scratchpad_dir,
            out_path=out_path,
            trusted_root=infer_trusted_private_root(resolved_history, repo_dir=repo_dir),
        )
    prior_snap = load_latest_prior_snapshot(resolved_history, ref_date_str)
    prop_file = _resolve_proposals_path(proposals_path, repo_dir, scratchpad_dir)
    proposals, prop_errs = load_proposals(prop_file)
    all_errors.extend(prop_errs)

    # Read durable proposal state strictly from trusted Coordinator-private or repo-local paths,
    # disabling repo fallback when use_history=False and no explicit proposal_state_path is passed (N1, G8).
    if proposal_state_path is not None:
        state_candidates: list[pathlib.Path | None] = [proposal_state_path]
    elif use_history:
        state_candidates = [
            (resolved_history.parent / "proposals.state.json") if resolved_history else None,
            (repo_dir / ".factory" / "kaizen" / "proposals.state.json") if repo_dir else None,
        ]
    else:
        state_candidates = []
    prior_state: dict[str, dict[str, Any]] = {}
    prior_cursor_utc: str | None = None
    prior_conv_cursors: dict[str, str] = {}
    prior_unread_conv_ids: list[str] = []
    prior_dec_cursor_utc: str | None = None
    prior_conv_failures: dict[str, dict[str, Any]] = {}
    acked_ids: list[str] = []
    deferred_directives: list[dict[str, Any]] = []
    prior_pending_run_id: str | None = None
    prior_pending_created_at: str | None = None
    prior_pending_explicit: list[dict[str, Any]] = []
    prior_pending_ids: list[str] = []
    prior_pending_delivered: list[str] = []
    base_state_hash: str | None = None
    if isinstance(prior_snap, dict):
        for entry in prior_snap.get("proposal_verifications") or []:
            if isinstance(entry, dict) and isinstance(entry.get("proposal_id"), str) and entry["proposal_id"].strip():
                prior_state[entry["proposal_id"].strip()] = entry
    for cand in state_candidates:
        if cand is None:
            continue
        if cand == proposal_state_path:
            validate_private_kaizen_path(
                cand,
                scratchpad_dir=scratchpad_dir,
                out_path=out_path,
                trusted_root=infer_trusted_private_root(cand, repo_dir=repo_dir),
            )
            loaded_full = load_kaizen_state(cand, strict=True)
            base_state_hash = compute_kaizen_state_hash(loaded_full)
        elif cand.is_file() and not cand.is_symlink():
            validate_private_kaizen_path(
                cand,
                scratchpad_dir=scratchpad_dir,
                out_path=out_path,
                trusted_root=infer_trusted_private_root(cand, repo_dir=repo_dir),
            )
            loaded_full = load_kaizen_state(cand, strict=True)
            base_state_hash = compute_kaizen_state_hash(loaded_full)
        else:
            continue
        if loaded_full["proposals"]:
            prior_state.update(loaded_full["proposals"])
        prior_cursor_utc = loaded_full["feedback_cursor_utc"]
        prior_conv_cursors = loaded_full["conversation_cursors"]
        prior_unread_conv_ids = list(loaded_full.get("unread_conversation_ids") or ())
        prior_dec_cursor_utc = loaded_full["decisions_cursor_utc"]
        prior_conv_failures = loaded_full["conversation_failures"]
        acked_ids = loaded_full["acked_directive_ids"]
        deferred_directives = loaded_full["deferred_directives"]
        prior_pending_run_id = loaded_full.get("pending_run_id")
        prior_pending_created_at = loaded_full.get("pending_created_at_utc")
        prior_pending_explicit = list(loaded_full.get("pending_explicit_directives") or ())
        prior_pending_ids = list(loaded_full.get("pending_directive_ids") or ())
        prior_pending_delivered = list(loaded_full.get("pending_delivered_ids") or ())
        if (
            cand == proposal_state_path
            or loaded_full["proposals"]
            or prior_cursor_utc
            or prior_conv_cursors
            or prior_dec_cursor_utc
            or prior_conv_failures
            or acked_ids
            or deferred_directives
            or loaded_full["pending_run_id"]
        ):
            break

    # Trust directive_refs for fresh `already_proposed` strictly from non-rejected proposals outside scratchpad (N1).
    # Keep merged Kaizen-PR `Directive-Ref:` trailers separate so they only evict already-deferred items.
    merged_pr_eviction_prs = _extract_merged_pr_directive_refs(merged_prs)
    trusted_proposal_refs: set[str] = set()
    if prop_file is not None and not _is_path_inside(prop_file, scratchpad_dir):
        for prop in proposals:
            if str(prop.get("status") or "").strip().lower() == "rejected":
                continue
            refs = prop.get("directive_refs")
            if isinstance(refs, list):
                for ref in refs:
                    if isinstance(ref, str) and ref.strip():
                        trusted_proposal_refs.add(ref.strip())

    # Capture the feedback upper bound BEFORE calling Hub CLIs so messages arriving mid-run stay in the next window.
    feedback_window_end = now_utc or dt.datetime.now(dt.timezone.utc)
    if feedback_window_end.tzinfo is None:
        feedback_window_end = feedback_window_end.replace(tzinfo=dt.timezone.utc)
    else:
        feedback_window_end = feedback_window_end.astimezone(dt.timezone.utc)
    feedback_window_end = feedback_window_end.replace(microsecond=0)

    if operator_senders is not None:
        resolved_ops = list(operator_senders)
        enforce_allowlist = bool(resolved_ops)
        ops_errs: list[str] = []
    else:
        resolved_ops, enforce_allowlist, ops_errs = _load_configured_operator_senders(repo_dir, coordinator_slug)
    all_errors.extend(ops_errs)

    local_cursor_plan: dict[str, Any] = cursor_plan_out if cursor_plan_out is not None else {}
    of_status, of_data, of_errs = collect_operator_feedback(
        hub_url,
        project_id,
        prior_snapshot=prior_snap,
        prior_cursor_utc=prior_cursor_utc,
        prior_conversation_cursors=prior_conv_cursors,
        prior_unread_conversation_ids=prior_unread_conv_ids,
        prior_decisions_cursor_utc=prior_dec_cursor_utc,
        prior_conversation_failures=prior_conv_failures,
        deferred_directives=deferred_directives,
        trusted_proposal_refs=trusted_proposal_refs,
        deferred_eviction_prs=merged_pr_eviction_prs,
        acked_directive_ids=acked_ids,
        operator_senders=resolved_ops,
        enforce_allowlist=enforce_allowlist,
        window_end_utc=feedback_window_end,
        run_cmd=run_cmd,
        cursor_plan_out=local_cursor_plan,
    )
    if ops_errs and local_cursor_plan:
        local_cursor_plan["operator_senders_error"] = True
    all_errors.extend(of_errs)

    verifications = verify_proposals(
        proposals,
        merged_prs,
        verdicts_by_pr,
        hm_data,
        prior_snapshot=prior_snap,
        repo_dir=repo_dir,
        prior_state=prior_state,
        standing_ref=standing_ref,
    )
    if meta_out is not None:
        meta_out["proposals_loaded_cleanly"] = bool(
            prop_file is not None and not prop_errs and len(proposals) > 0 and len(verifications) > 0
        )
        meta_out["trusted_proposal_refs"] = sorted(trusted_proposal_refs)
        meta_out["deferred_eviction_refs"] = sorted(trusted_proposal_refs | set(merged_pr_eviction_prs))
        meta_out["window_end_utc"] = feedback_window_end.isoformat().replace("+00:00", "Z")
        meta_out["base_state_hash"] = base_state_hash
        meta_out["has_operator_senders_error"] = bool(ops_errs)

    resolved_now = now_utc or dt.datetime.now(dt.timezone.utc)
    if resolved_now.tzinfo is None:
        resolved_now = resolved_now.replace(tzinfo=dt.timezone.utc)
    else:
        resolved_now = resolved_now.astimezone(dt.timezone.utc)

    snapshot: dict[str, Any] = {
        "schema_version": "1",
        "collected_at_utc": resolved_now.isoformat().replace("+00:00", "Z"),
        "hub_project_id": project_id or None,
        "time_zone": time_zone,
        "sources_status": {
            "hub_metrics": hm_status,
            "scion_control_plane": cp_status,
            "github_ci": gh_status,
            "scratchpad": sp_status,
            "repo_drift": dr_status,
            "operator_feedback": of_status,
        },
        "hub_metrics": hm_data,
        "control_plane": cp_data,
        "github_ci": gh_data,
        "scratchpad": sp_data,
        "repo_drift": dr_data,
        "operator_feedback": of_data,
        "unit_economics": unit_economics,
        "proposal_verifications": verifications,
        "source_errors": [e[:240] for e in all_errors],
    }
    base_self_agents = _load_configured_coordinator_slugs(repo_dir)
    self_agents = set(base_self_agents)
    # Exclude any agent whose template identifies it as a Kaizen analyst or Coordinator without propagating worker templates (C4-3).
    for agent in deleted_agents:
        if not isinstance(agent, dict):
            continue
        tmpl = str(agent.get("template") or "").strip()
        id_fields = [
            str(agent.get(k) or "").strip()
            for k in ("slug", "name", "id")
            if str(agent.get(k) or "").strip()
        ]
        if (tmpl and _is_kaizen_self_agent(tmpl, base_self_agents)) or any(_is_kaizen_self_agent(val, base_self_agents) for val in id_fields):
            self_agents.update(val.lower() for val in id_fields)
    snapshot["activity_delta"] = compute_activity_delta(
        snapshot,
        prior_snap,
        merged_prs=merged_prs,
        exclude_agents=self_agents,
        floored_streams=local_cursor_plan.get("floored_streams"),
        cursor_plan=local_cursor_plan or None,
        pending_run_id=prior_pending_run_id,
        pending_created_at_utc=prior_pending_created_at,
        pending_explicit_directives=prior_pending_explicit,
        pending_directive_ids=prior_pending_ids,
        pending_delivered_ids=prior_pending_delivered,
        prior_feedback_cursor_utc=prior_cursor_utc,
        prior_conversation_cursors=prior_conv_cursors,
        prior_unread_conversation_ids=prior_unread_conv_ids,
        prior_decisions_cursor_utc=prior_dec_cursor_utc,
        has_operator_senders_error=bool(ops_errs),
        window_end_utc=feedback_window_end.isoformat().replace("+00:00", "Z"),
    )
    return snapshot


def _assert_parent_not_symlink(path: pathlib.Path) -> None:
    """Refuses symlinked parent directories up to the first existing ancestor."""
    for anc in path.parents:
        if anc.is_symlink():
            raise ValueError(f"Refusing to write through symlink: {anc}")
        if anc == anc.parent or anc.exists():
            break


def write_validated_snapshot(
    snapshot: dict[str, Any],
    out_path: pathlib.Path,
    schema_path: pathlib.Path,
    history_dir: pathlib.Path | None = None,
    today: dt.date | None = None,
    proposal_state_path: pathlib.Path | None = None,
    *,
    idle: bool = False,
    cursor_plan: dict[str, Any] | None = None,
    trusted_proposal_refs: Iterable[str] = (),
    prune_terminal_missing: bool = False,
    actual_out_path_out: list[pathlib.Path] | None = None,
    base_state_hash: str | None = None,
    scratchpad_dir: pathlib.Path | None = None,
    trusted_root: pathlib.Path | None = None,
    has_operator_senders_error: bool = False,
    now_utc: dt.datetime | None = None,
    lock_timeout_seconds: float = STATE_LOCK_TIMEOUT_SECONDS,
    write_result_out: dict[str, Any] | None = None,
) -> list[str]:
    """Validates snapshot, persists private history and state under flock, then writes shared out_path.

    On idle=True, runs Phase A (unconditional maintenance) and guarded Phase B (per-stream cursor promotion)
    without writing dated history or overwriting shared out_path while a pending run remains active.
    On idle=False, writes a unique per-run `<stem>.<file_id><suffix>` file plus updates out_path as a pointer.
    """
    errors = validate_against_schema(snapshot, schema_path)
    if errors:
        return errors
    rendered = json.dumps(snapshot, indent=2) + "\n"
    rendered_bytes = rendered.encode("utf-8")
    digest = sha256_bytes(rendered_bytes)

    fb = snapshot.get("operator_feedback")
    ref_now = now_utc or (
        _parse_iso(fb.get("window_end_utc")) if isinstance(fb, dict) else None
    ) or _parse_iso(snapshot.get("collected_at_utc")) or dt.datetime.now(dt.timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=dt.timezone.utc)
    else:
        ref_now = ref_now.astimezone(dt.timezone.utc)
    now_z = _format_utc_z(ref_now)
    window_end_dt = (
        _parse_iso((cursor_plan or {}).get("window_end_utc"))
        or (_parse_iso(fb.get("window_end_utc")) if isinstance(fb, dict) else None)
        or ref_now
    )
    if window_end_dt.tzinfo is None:
        window_end_dt = window_end_dt.replace(tzinfo=dt.timezone.utc)
    else:
        window_end_dt = window_end_dt.astimezone(dt.timezone.utc)

    eff_root = trusted_root
    if eff_root is None and proposal_state_path is not None:
        eff_root = infer_trusted_private_root(proposal_state_path)
    if history_dir is not None:
        h_root = trusted_root if trusted_root is not None else infer_trusted_private_root(history_dir)
        validate_private_kaizen_path(history_dir, scratchpad_dir=scratchpad_dir, out_path=out_path, trusted_root=h_root)
    if proposal_state_path is not None:
        validate_private_kaizen_path(proposal_state_path, scratchpad_dir=scratchpad_dir, out_path=out_path, trusted_root=eff_root)

    lock_ctx = (
        kaizen_state_lock(
            proposal_state_path,
            scratchpad_dir=scratchpad_dir,
            out_path=out_path,
            trusted_root=eff_root,
            timeout_seconds=lock_timeout_seconds,
        )
        if proposal_state_path is not None
        else contextlib.nullcontext()
    )

    with lock_ctx:
        pending_run_id: str | None = None
        active_pending_blocks_idle_out = False
        idle_conflict = False
        eviction_log: list[str] = []
        orphan_cleared_id: str | None = None
        plan = cursor_plan if isinstance(cursor_plan, dict) else {}
        ops_err = bool(has_operator_senders_error or plan.get("operator_senders_error"))
        req_convs = list(plan.get("required_anchored_conversations") or ())
        dec_needs_anchor = bool(plan.get("decisions_needs_anchor"))
        list_outcome = str((plan.get("stream_outcomes") or {}).get("conversations_list") or "scanned")

        # Prepare per-run snapshot path upfront for active runs once pending_run_id is decided.
        file_id: str | None = None
        per_run_path: pathlib.Path | None = None

        if proposal_state_path is not None:
            existing = load_kaizen_state(proposal_state_path, strict=True)
            if base_state_hash is not None and compute_kaizen_state_hash(existing) != base_state_hash:
                if idle:
                    idle_conflict = True
                    active_pending_blocks_idle_out = True
                else:
                    raise KaizenStateConflictError(
                        f"Concurrent mutation detected on {proposal_state_path} during active collection."
                    )

            if not idle_conflict and idle:
                active_pending_blocks_idle_out = bool(existing["pending_run_id"])
                if plan:
                    # Phase A: unconditional private maintenance on idle when feedback ran.
                    committed_fb = existing["feedback_cursor_utc"]
                    if committed_fb is None:
                        anchor_fb = plan.get("anchor_feedback_cursor_utc")
                        if isinstance(anchor_fb, str) and _parse_iso(anchor_fb) is not None:
                            committed_fb = anchor_fb
                    committed_conv = dict(existing["conversation_cursors"])
                    for cid, ats in (plan.get("anchor_conversation_cursors") or {}).items():
                        if cid not in committed_conv and isinstance(ats, str) and _parse_iso(ats) is not None:
                            committed_conv[cid] = ats
                    prior_fb_a = existing["feedback_cursor_utc"] or committed_fb
                    req_set_a = set(req_convs)
                    listed_or_req_a = req_set_a | set(plan.get("listed_conversation_ids") or ()) | set((plan.get("pending_conversation_cursors") or {}).keys())
                    next_unread_a_pre = _expire_unlisted_unread_ids(
                        list(dict.fromkeys([*(existing.get("unread_conversation_ids") or ()), *req_convs])),
                        committed_conv,
                        listed_or_req_a,
                        window_end_dt,
                        list_ok=bool(plan.get("conversations_list_ok")),
                        warnings_out=eviction_log,
                    )
                    committed_conv = _prune_conversation_cursors(
                        committed_conv,
                        protected_ids=next_unread_a_pre,
                        global_cursor_utc=prior_fb_a,
                        lagging_only_ids=next_unread_a_pre,
                        warnings_out=eviction_log,
                    )
                    # Do not strip unread IDs merely because cursor == committed_fb before a completed scan (G-R4.1).
                    committed_unread = [cid for cid in next_unread_a_pre if cid in committed_conv]
                    committed_dec = existing["decisions_cursor_utc"]
                    if committed_dec is None:
                        anchor_dec = plan.get("anchor_decisions_cursor_utc")
                        if isinstance(anchor_dec, str) and _parse_iso(anchor_dec) is not None:
                            committed_dec = anchor_dec
                    next_failures = (
                        dict(plan["conversation_failures"])
                        if isinstance(plan.get("conversation_failures"), dict)
                        else dict(existing["conversation_failures"])
                    )
                    next_pending_run_id = existing["pending_run_id"]
                    next_pending_created = existing.get("pending_created_at_utc")
                    if next_pending_run_id and not next_pending_created:
                        next_pending_created = now_z
                    next_pending_fb = existing["pending_feedback_cursor_utc"]
                    next_pending_conv = dict(existing["pending_conversation_cursors"])
                    next_pending_dec = existing["pending_decisions_cursor_utc"]
                    next_pending_delivered = existing.get("pending_delivered_ids")
                    next_pending_explicit = list(existing["pending_explicit_directives"])
                    next_pending_snap = existing.get("pending_snapshot_path")
                    next_pending_req_anchors = list(existing.get("pending_required_anchors") or ())
                    next_pending_dec_anchor = bool(existing.get("pending_decisions_needs_anchor"))

                    collected_ids = set(extract_feedback_ids(fb if isinstance(fb, dict) else None))
                    is_truncated = bool(isinstance(fb, dict) and fb.get("truncated") is True)
                    protected_delivered = set(next_pending_delivered or ())
                    next_pending_ids, next_first_seen = _apply_terminal_eviction(
                        list(existing["pending_directive_ids"]),
                        protected_delivered_ids=protected_delivered,
                        first_seen_map=dict(existing.get("pending_directive_first_seen") or {}),
                        fallback_created_at=next_pending_created,
                        collected_ids=collected_ids,
                        cursor_plan=plan,
                        window_end_dt=window_end_dt,
                        truncated=is_truncated,
                        has_operator_senders_error=ops_err,
                        eviction_log=eviction_log,
                    )
                    # Drop stored explicit-directive payloads whose IDs were evicted so they cannot wake future cycles (R2.1).
                    surviving_idle_ids = set(next_pending_ids) | protected_delivered
                    next_pending_explicit = [
                        it
                        for it in next_pending_explicit
                        if isinstance(it, dict) and str(it.get("id") or "").strip() in surviving_idle_ids
                    ]
                    if next_pending_ids:
                        next_pending_created = _min_utc_iso(next_first_seen.values()) or next_pending_created
                    elif not next_pending_run_id:
                        next_pending_created = None
                    elif existing["pending_directive_ids"]:
                        # Reset orphan timer when eviction just emptied an active run so carry-over age does not expire a fresh run (C4-7).
                        next_pending_created = now_z

                    # Phase B: guarded per-stream cursor promotion.
                    floored = list(plan.get("floored_streams") or ())
                    zero_new_fb = (
                        not isinstance(fb, dict)
                        or (
                            not (fb.get("explicit_directives") or [])
                            and not (fb.get("human_chat_signals") or [])
                            and not (fb.get("decided_prompts") or [])
                            and not collected_ids
                        )
                    )
                    zero_prior_pending = (
                        not next_pending_ids
                        and not list(next_pending_delivered or ())
                        and not next_pending_explicit
                    )
                    run_is_orphan = False
                    if next_pending_run_id and zero_prior_pending and next_pending_created:
                        created_dt = _parse_iso(next_pending_created)
                        if created_dt is not None and (ref_now - created_dt) >= dt.timedelta(hours=ORPHAN_EMPTY_PENDING_HOURS):
                            run_is_orphan = True
                    no_inflight_run = (next_pending_run_id is None) or run_is_orphan

                    if (not ops_err) and (not floored) and zero_new_fb and zero_prior_pending and no_inflight_run:
                        safe_ceiling = window_end_dt - dt.timedelta(seconds=IDLE_CLOCK_SKEW_MARGIN_SECONDS)

                        def _promote_stream(cur_val: str | None, *plan_vals: str | None) -> str | None:
                            cur_dt = _parse_iso(cur_val) if cur_val else None
                            if cur_dt is not None and window_end_dt < cur_dt:
                                return cur_val
                            cand = _clamp_iso_ceiling(_max_utc_iso(*plan_vals), safe_ceiling)
                            return _advance_iso(cur_val, cand)

                        plan_conv = plan.get("pending_conversation_cursors") or {}
                        all_cids = set(committed_conv) | set(next_pending_conv) | set(plan_conv)
                        promoted_conv = dict(committed_conv)
                        for cid in all_cids:
                            adv = _promote_stream(committed_conv.get(cid), next_pending_conv.get(cid), plan_conv.get(cid))
                            if adv:
                                promoted_conv[cid] = adv
                        promoted_dec = _promote_stream(committed_dec, next_pending_dec, plan.get("pending_decisions_cursor_utc"))
                        cand_fb = _promote_stream(committed_fb, next_pending_fb, plan.get("pending_feedback_cursor_utc"))
                        rem_unread_b = [
                            cid
                            for cid in dict.fromkeys([*committed_unread, *req_convs])
                            if cid in req_set_a or cid not in plan_conv
                        ]
                        lagging_prior_b = _active_unread_ids(promoted_conv, rem_unread_b, committed_fb)
                        lagging_cand_b = _active_unread_ids(promoted_conv, rem_unread_b, cand_fb)
                        promoted_conv = _prune_conversation_cursors(
                            promoted_conv,
                            protected_ids=[*req_convs, *rem_unread_b],
                            global_cursor_utc=committed_fb,
                            lagging_only_ids=rem_unread_b,
                            warnings_out=eviction_log,
                        )
                        if (
                            cand_fb
                            and cand_fb != committed_fb
                            and _can_advance_global_feedback_cursor(
                                cand_fb,
                                final_conv_cursors=promoted_conv,
                                final_dec_cursor=promoted_dec,
                                decisions_needs_anchor=dec_needs_anchor,
                                required_convs=[*req_convs, *lagging_prior_b, *lagging_cand_b],
                                conv_list_outcome=list_outcome,
                            )
                        ):
                            promoted_fb = cand_fb
                        else:
                            promoted_fb = committed_fb
                            if cand_fb and cand_fb != committed_fb:
                                eviction_log.append(
                                    "operator_feedback: kept prior feedback_cursor_utc because a required sub-stream anchor was missing post-prune"
                                )

                        committed_fb = promoted_fb
                        committed_conv = promoted_conv
                        committed_dec = promoted_dec
                        committed_unread = [cid for cid in rem_unread_b if cid in committed_conv]
                        if run_is_orphan:
                            orphan_cleared_id = next_pending_run_id
                        next_pending_run_id = None
                        next_pending_created = None
                        next_pending_fb = None
                        next_pending_conv = {}
                        next_pending_dec = None
                        next_pending_delivered = None
                        next_pending_snap = None
                        next_pending_req_anchors = []
                        next_pending_dec_anchor = False

                    active_pending_blocks_idle_out = bool(next_pending_run_id)
                    new_serialized = serialize_proposal_state(
                        list(existing["proposals"].values()),
                        feedback_cursor_utc=committed_fb,
                        conversation_cursors=committed_conv or None,
                        unread_conversation_ids=committed_unread,
                        conversation_failures=next_failures or None,
                        decisions_cursor_utc=committed_dec,
                        acked_directive_ids=existing["acked_directive_ids"] or None,
                        deferred_directives=existing["deferred_directives"] or None,
                        pending_run_id=next_pending_run_id,
                        pending_created_at_utc=next_pending_created,
                        pending_feedback_cursor_utc=next_pending_fb,
                        pending_conversation_cursors=next_pending_conv or None,
                        pending_decisions_cursor_utc=next_pending_dec,
                        pending_directive_ids=next_pending_ids or None,
                        pending_delivered_ids=next_pending_delivered,
                        pending_directive_first_seen=next_first_seen or None,
                        pending_explicit_directives=next_pending_explicit or None,
                        pending_snapshot_path=next_pending_snap,
                        pending_required_anchors=next_pending_req_anchors or None,
                        pending_decisions_needs_anchor=next_pending_dec_anchor,
                    )
                    old_serialized = proposal_state_path.read_text(encoding="utf-8") if proposal_state_path.is_file() else ""
                    if new_serialized != old_serialized:
                        safe_write_text_no_symlink(proposal_state_path, new_serialized)
                    if eviction_log:
                        src_errs = list(snapshot.get("source_errors") or ())
                        _dedup_extend_errors(src_errs, eviction_log)
                        snapshot["source_errors"] = src_errs
                        rendered = json.dumps(snapshot, indent=2) + "\n"
                        rendered_bytes = rendered.encode("utf-8")
                        digest = sha256_bytes(rendered_bytes)

            elif not idle_conflict and not idle:
                merged_proposals = dict(existing["proposals"])
                current_ids: set[str] = set()
                for entry in snapshot.get("proposal_verifications") or []:
                    if isinstance(entry, dict) and isinstance(entry.get("proposal_id"), str) and entry["proposal_id"].strip():
                        pid = entry["proposal_id"].strip()
                        current_ids.add(pid)
                        merged_proposals[pid] = entry
                if prune_terminal_missing and current_ids:
                    for pid, old_entry in list(merged_proposals.items()):
                        if pid not in current_ids and str(old_entry.get("status") or "").strip().lower() in _TERMINAL_PRUNE_STATUSES:
                            del merged_proposals[pid]

                next_deferred = filter_active_deferred_directives(existing["deferred_directives"], trusted_proposal_refs, ref_now)
                next_failures = (
                    dict(plan["conversation_failures"])
                    if isinstance(plan.get("conversation_failures"), dict)
                    else dict(existing["conversation_failures"])
                )

                committed_fb_cursor = existing["feedback_cursor_utc"]
                committed_conv_cursors = dict(existing["conversation_cursors"])
                committed_unread_act = list(existing.get("unread_conversation_ids") or ())
                committed_dec_cursor = existing["decisions_cursor_utc"]
                if plan:
                    anchor_fb = plan.get("anchor_feedback_cursor_utc")
                    if committed_fb_cursor is None and isinstance(anchor_fb, str) and _parse_iso(anchor_fb) is not None:
                        committed_fb_cursor = anchor_fb
                    anchor_dec = plan.get("anchor_decisions_cursor_utc")
                    if committed_dec_cursor is None and isinstance(anchor_dec, str) and _parse_iso(anchor_dec) is not None:
                        committed_dec_cursor = anchor_dec
                    raw_anchors = plan.get("anchor_conversation_cursors")
                    if isinstance(raw_anchors, dict):
                        for cid, ats in raw_anchors.items():
                            if cid not in committed_conv_cursors and isinstance(ats, str) and _parse_iso(ats) is not None:
                                committed_conv_cursors[cid] = ats
                        prior_fb_act_a = existing["feedback_cursor_utc"] or committed_fb_cursor
                        listed_or_req_act = set(req_convs) | set(plan.get("listed_conversation_ids") or ()) | set((plan.get("pending_conversation_cursors") or {}).keys())
                        unread_act_pre = _expire_unlisted_unread_ids(
                            list(dict.fromkeys([*committed_unread_act, *req_convs])),
                            committed_conv_cursors,
                            listed_or_req_act,
                            window_end_dt,
                            list_ok=bool(plan.get("conversations_list_ok")),
                            warnings_out=eviction_log,
                        )
                        committed_conv_cursors = _prune_conversation_cursors(
                            committed_conv_cursors,
                            protected_ids=unread_act_pre,
                            global_cursor_utc=prior_fb_act_a,
                            lagging_only_ids=unread_act_pre,
                            warnings_out=eviction_log,
                        )
                        committed_unread_act = [cid for cid in unread_act_pre if cid in committed_conv_cursors]
                elif committed_fb_cursor is None and isinstance(fb, dict) and isinstance(fb.get("window_start_utc"), str):
                    ws_dt = _parse_iso(fb["window_start_utc"])
                    if ws_dt is not None:
                        committed_fb_cursor = (ws_dt - dt.timedelta(seconds=1)).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

                # Carry valid unacked private pending_explicit_directives into the active snapshot before validation and hashing (G4).
                acked_set = set(existing["acked_directive_ids"])
                trusted_refs_set = {str(r).strip() for r in trusted_proposal_refs if str(r).strip()}
                overflow_carried_explicit: list[dict[str, Any]] = []
                if isinstance(fb, dict):
                    fresh_explicit = [dict(item) for item in (fb.get("explicit_directives") or []) if isinstance(item, dict)]
                    seen_exp_ids = {str(it.get("id") or "").strip() for it in fresh_explicit if str(it.get("id") or "").strip()}
                    merged_explicit = list(fresh_explicit)
                    carried_added_ids: list[str] = []
                    for item in existing.get("pending_explicit_directives") or ():
                        if not isinstance(item, dict) or item.get("already_proposed") is True:
                            continue
                        iid = str(item.get("id") or "").strip()
                        if not iid or iid in seen_exp_ids or iid in acked_set or iid in trusted_refs_set:
                            continue
                        seen_exp_ids.add(iid)
                        carried_item = {**item, "already_proposed": False}
                        if len(merged_explicit) < MAX_DEFERRED_DIRECTIVES:
                            merged_explicit.append(carried_item)
                            carried_added_ids.append(iid)
                        else:
                            overflow_carried_explicit.append(carried_item)
                    if carried_added_ids:
                        fb["explicit_directives"] = merged_explicit
                        re_errors = validate_against_schema(snapshot, schema_path)
                        if re_errors:
                            return re_errors
                        rendered = json.dumps(snapshot, indent=2) + "\n"
                        rendered_bytes = rendered.encode("utf-8")
                        digest = sha256_bytes(rendered_bytes)
                else:
                    carried_added_ids = []
                    for item in existing.get("pending_explicit_directives") or ():
                        if not isinstance(item, dict) or item.get("already_proposed") is True:
                            continue
                        iid = str(item.get("id") or "").strip()
                        if iid and iid not in acked_set and iid not in trusted_refs_set:
                            overflow_carried_explicit.append({**item, "already_proposed": False})

                pending_fb_cursor: str | None = None
                pending_conv_cursors: dict[str, str] = {}
                pending_dec_cursor: str | None = None
                collected_ids_list: list[str] = []
                pending_explicit: list[dict[str, Any]] = []
                if isinstance(fb, dict):
                    collected_ids_list = extract_feedback_ids(fb)
                    pending_explicit = [
                        dict(item)
                        for item in (fb.get("explicit_directives") or [])
                        if isinstance(item, dict) and item.get("already_proposed") is False
                    ]
                    # Do not stage cursor advancement or ack newly downgraded items when operator_senders is invalid/ambiguous (G5).
                    if ops_err:
                        carried_set = set(carried_added_ids)
                        collected_ids_list = [cid for cid in collected_ids_list if cid in carried_set]
                        pending_explicit = [it for it in pending_explicit if str(it.get("id") or "").strip() in carried_set]
                    else:
                        if plan:
                            pending_fb_cursor = plan.get("pending_feedback_cursor_utc")
                            pending_conv_cursors = dict(plan.get("pending_conversation_cursors") or {})
                            pending_dec_cursor = plan.get("pending_decisions_cursor_utc")
                        elif fb.get("window_complete") is True and isinstance(fb.get("window_end_utc"), str):
                            pending_fb_cursor = fb["window_end_utc"]

                if pending_fb_cursor and plan:
                    proj_conv = dict(committed_conv_cursors)
                    for cid, pts in pending_conv_cursors.items():
                        adv = _advance_iso(proj_conv.get(cid), pts)
                        if adv:
                            proj_conv[cid] = adv
                    req_set_p = set(req_convs)
                    rem_unread_p = [
                        cid
                        for cid in dict.fromkeys([*committed_unread_act, *req_convs])
                        if cid in req_set_p or cid not in pending_conv_cursors
                    ]
                    lagging_prior_act_p = _active_unread_ids(proj_conv, rem_unread_p, committed_fb_cursor)
                    lagging_cand_act_p = _active_unread_ids(proj_conv, rem_unread_p, pending_fb_cursor)
                    proj_conv = _prune_conversation_cursors(
                        proj_conv,
                        protected_ids=[*req_convs, *rem_unread_p],
                        global_cursor_utc=committed_fb_cursor,
                        lagging_only_ids=rem_unread_p,
                    )
                    proj_dec = _advance_iso(committed_dec_cursor, pending_dec_cursor)
                    if not _can_advance_global_feedback_cursor(
                        pending_fb_cursor,
                        final_conv_cursors=proj_conv,
                        final_dec_cursor=proj_dec,
                        decisions_needs_anchor=dec_needs_anchor,
                        required_convs=[*req_convs, *lagging_prior_act_p, *lagging_cand_act_p],
                        conv_list_outcome=list_outcome,
                    ):
                        pending_fb_cursor = None
                        eviction_log.append(
                            "operator_feedback: withheld pending_feedback_cursor_utc because a required sub-stream anchor was missing post-prune"
                        )

                # Single pending-ID model: retain undelivered carry-over IDs while delivering only collected + carried snapshot items.
                snap_ids = set(collected_ids_list)
                carried_in_snap = [
                    str(it.get("id") or "").strip()
                    for it in (existing.get("pending_explicit_directives") or ())
                    if isinstance(it, dict) and str(it.get("id") or "").strip() in snap_ids
                ]
                delivered_ids = list(dict.fromkeys([*collected_ids_list, *carried_in_snap]))
                is_truncated = bool(isinstance(fb, dict) and fb.get("truncated") is True)
                protected_at_scan = set(existing.get("pending_delivered_ids") or ()) | set(delivered_ids)
                surviving_ids, next_first_seen = _apply_terminal_eviction(
                    list(existing["pending_directive_ids"]),
                    protected_delivered_ids=protected_at_scan,
                    first_seen_map=dict(existing.get("pending_directive_first_seen") or {}),
                    fallback_created_at=existing.get("pending_created_at_utc"),
                    collected_ids=snap_ids,
                    cursor_plan=plan or None,
                    window_end_dt=window_end_dt,
                    truncated=is_truncated,
                    has_operator_senders_error=ops_err,
                    eviction_log=eviction_log,
                )
                next_pending_ids = list(dict.fromkeys([*surviving_ids, *delivered_ids]))
                for pid in next_pending_ids:
                    next_first_seen.setdefault(pid, now_z)

                # Filter stored explicit payloads against surviving or delivered IDs so evicted payloads cannot loop (R2.1).
                keep_explicit_ids = set(surviving_ids) | set(delivered_ids)
                pending_explicit = [
                    it for it in pending_explicit
                    if isinstance(it, dict) and str(it.get("id") or "").strip() in keep_explicit_ids
                ]
                overflow_carried_explicit = [
                    it for it in overflow_carried_explicit
                    if isinstance(it, dict) and str(it.get("id") or "").strip() in keep_explicit_ids
                ]
                all_pending_explicit = [*pending_explicit, *overflow_carried_explicit]
                # Do not mint pending_run_id solely for undelivered overflow payloads absent from this snapshot (R2.1).
                has_pending = bool(
                    pending_fb_cursor or pending_conv_cursors or pending_dec_cursor or delivered_ids or pending_explicit
                )
                pending_run_id = uuid.uuid4().hex[:16] if has_pending else None
                file_id = pending_run_id or uuid.uuid4().hex[:16]
                per_run_path = out_path.with_name(f"{out_path.stem}.{file_id}{out_path.suffix}")
                if next_pending_ids:
                    next_pending_created = _min_utc_iso(next_first_seen.values()) or now_z
                elif pending_run_id:
                    next_pending_created = now_z
                else:
                    next_pending_created = None

                verifs_list = list(merged_proposals.values())
                should_write = bool(
                    verifs_list
                    or existing["proposals"]
                    or existing["feedback_cursor_utc"]
                    or committed_fb_cursor
                    or existing["conversation_cursors"]
                    or committed_conv_cursors
                    or existing.get("unread_conversation_ids")
                    or committed_unread_act
                    or existing["decisions_cursor_utc"]
                    or committed_dec_cursor
                    or existing["conversation_failures"]
                    or next_failures
                    or existing["acked_directive_ids"]
                    or existing["deferred_directives"]
                    or next_deferred
                    or existing["pending_run_id"]
                    or existing["pending_directive_ids"]
                    or next_pending_ids
                    or existing["pending_explicit_directives"]
                    or all_pending_explicit
                    or has_pending
                )
                if should_write:
                    write_proposal_state(
                        proposal_state_path,
                        verifs_list,
                        feedback_cursor_utc=committed_fb_cursor,
                        conversation_cursors=committed_conv_cursors or None,
                        unread_conversation_ids=committed_unread_act,
                        conversation_failures=next_failures or None,
                        decisions_cursor_utc=committed_dec_cursor,
                        acked_directive_ids=existing["acked_directive_ids"] or None,
                        deferred_directives=next_deferred or None,
                        pending_run_id=pending_run_id,
                        pending_created_at_utc=next_pending_created,
                        pending_feedback_cursor_utc=pending_fb_cursor,
                        pending_conversation_cursors=pending_conv_cursors or None,
                        pending_decisions_cursor_utc=pending_dec_cursor,
                        pending_directive_ids=next_pending_ids or None,
                        pending_delivered_ids=delivered_ids if has_pending else None,
                        pending_directive_first_seen=next_first_seen or None,
                        pending_explicit_directives=all_pending_explicit or None,
                        pending_snapshot_path=str(per_run_path.resolve(strict=False)) if has_pending else None,
                        pending_required_anchors=req_convs if has_pending else None,
                        pending_decisions_needs_anchor=dec_needs_anchor if has_pending else False,
                    )
                if eviction_log:
                    src_errs = list(snapshot.get("source_errors") or ())
                    _dedup_extend_errors(src_errs, eviction_log)
                    snapshot["source_errors"] = src_errs
                    rendered = json.dumps(snapshot, indent=2) + "\n"
                    rendered_bytes = rendered.encode("utf-8")
                    digest = sha256_bytes(rendered_bytes)
                if history_dir is not None:
                    tz = str(snapshot.get("time_zone") or "America/Sao_Paulo")
                    date_slug = (today or dt.datetime.now(ZoneInfo(tz)).date()).isoformat()
                    safe_write_text_no_symlink(history_dir / f"{date_slug}.json", rendered)
        elif history_dir is not None and not idle:
            tz = str(snapshot.get("time_zone") or "America/Sao_Paulo")
            date_slug = (today or dt.datetime.now(ZoneInfo(tz)).date()).isoformat()
            safe_write_text_no_symlink(history_dir / f"{date_slug}.json", rendered)

        # Publish shared snapshot while holding flock.
        target_out = out_path
        if idle:
            if not active_pending_blocks_idle_out:
                if target_out.is_dir() and not target_out.is_symlink():
                    target_out = out_path.with_name(f"{out_path.stem}-{uuid.uuid4().hex[:12]}{out_path.suffix}")
                _assert_parent_not_symlink(target_out)
                try:
                    atomic_write_bytes(target_out, rendered_bytes, mode=0o644)
                except (IsADirectoryError, PermissionError):
                    target_out = out_path.with_name(f"{out_path.stem}-{uuid.uuid4().hex[:12]}{out_path.suffix}")
                    _assert_parent_not_symlink(target_out)
                    atomic_write_bytes(target_out, rendered_bytes, mode=0o644)
        else:
            if per_run_path is None:
                file_id = pending_run_id or uuid.uuid4().hex[:16]
                per_run_path = out_path.with_name(f"{out_path.stem}.{file_id}{out_path.suffix}")
            _assert_parent_not_symlink(per_run_path)
            if per_run_path.is_dir() and not per_run_path.is_symlink():
                per_run_path = out_path.with_name(f"{out_path.stem}.{uuid.uuid4().hex[:16]}{out_path.suffix}")
            atomic_write_bytes(per_run_path, rendered_bytes, mode=0o644)
            target_out = per_run_path
            # Update --out atomically as a best-effort latest-view convenience pointer without failing on worker-planted dir.
            if not (out_path.is_dir() and not out_path.is_symlink()):
                try:
                    _assert_parent_not_symlink(out_path)
                    atomic_write_bytes(out_path, rendered_bytes, mode=0o644)
                except (IsADirectoryError, PermissionError):
                    pass
            _prune_stale_per_run_snapshots(out_path, ref_now, keep_path=per_run_path)

        if actual_out_path_out is not None:
            actual_out_path_out.append(target_out)
        if write_result_out is not None:
            write_result_out.update({
                "path": target_out,
                "sha256": digest,
                "pending_run_id": pending_run_id,
                "idle_conflict": idle_conflict,
                "orphan_cleared_id": orphan_cleared_id,
                "eviction_warnings": eviction_log,
            })
    return []
