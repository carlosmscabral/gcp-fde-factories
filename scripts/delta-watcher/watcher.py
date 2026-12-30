#!/usr/bin/env python3
"""External Delta Watcher Cloud Run v2 Job entrypoint and tick orchestrator (ADR-018, P-7).

Executes one deterministic poll-filter-persist-wake cycle per scheduled Job run with zero HTTP
server footprint. Reads the 6 mutable intake knobs dynamically from HEAD:.factory/factory.yaml
when available (falling back to Terraform env defaults) while keeping security trust lists strictly
in Terraform environment variables. Also preserves legacy offline --cursor/--items-json diffing.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import pathlib
import re
import tempfile
import time
from dataclasses import dataclass, replace
from typing import Any

from github import DEFAULT_GRAPHQL_URL, GitHubTrackerAdapter
from intake_filter import evaluate_tick, parse_dependencies
from intake_models import (
    DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS,
    DEFAULT_BOT_LOGINS,
    DEFAULT_CONCURRENT_ISSUES,
    DEFAULT_VETO_LABELS,
    MAX_CONCURRENT_ISSUES_CEILING,
    IntakePolicy,
    TrackerAdapter,
    WatcherState,
    is_ascii_scope_label,
    merge_veto_labels_additive,
    normalize_scope_label,
    redact_secrets,
    sanitize_untrusted_text,
)
from runtime_io import (
    DEFAULT_OIDC_AUDIENCE,
    ConcurrencyConflictError,
    GcsStateStore,
    HubNotifier,
    LocalFileStateStore,
    StateStore,
    set_tick_deadline,
)

LOG = logging.getLogger("delta_watcher")
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


@dataclass
class WatcherRuntime:
    """Bundles initialized dependencies for one Cloud Run v2 Job execution."""

    repo_slug: str
    policy: IntakePolicy
    adapter: TrackerAdapter
    state_store: StateStore
    notifier: HubNotifier | None
    config_path: str = ".factory/factory.yaml"
    project_id: str = ""
    coordinator_agent: str = ""
    sibling_contract: bool = False
    require_scoped_destination: bool = False


def _env_bool(name: str, default: bool) -> bool:
    """Parses a boolean environment variable cleanly."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def apply_repo_intake_overrides(policy: IntakePolicy, overrides: dict[str, Any] | None) -> IntakePolicy:
    """Overlays the 6 mutable intake fields from customer factory.yaml onto env defaults (P-7).

    veto_labels is strictly additive over the immutable Terraform/env floor so repository edits,
    empty lists, or malformed values never clear or weaken the configured floor.
    scope_label cannot be cleared or changed when trusted_env_scope_label or sibling_scope_labels is set.
    """
    if not overrides:
        return policy
    updates: dict[str, Any] = {}
    for key in ("release_label", "hold_label"):
        if key in overrides and isinstance(overrides[key], str):
            val = overrides[key].strip()
            if val:
                updates[key] = val
    pinned_env = normalize_scope_label(policy.trusted_env_scope_label)
    if "scope_label" in overrides and isinstance(overrides["scope_label"], str):
        candidate = overrides["scope_label"].strip()
        if policy.sibling_scope_labels or pinned_env:
            if not candidate or normalize_scope_label(candidate) != pinned_env:
                LOG.warning(
                    json.dumps(
                        {
                            "event": "delta_watcher_scope_override_rejected",
                            "pinned_scope_label": pinned_env,
                            "attempted_scope_label": candidate,
                        },
                        sort_keys=True,
                    )
                )
        else:
            updates["scope_label"] = candidate
    if "veto_labels" in overrides and isinstance(overrides["veto_labels"], (list, tuple)):
        updates["veto_labels"] = merge_veto_labels_additive(policy.veto_labels, overrides["veto_labels"])
    if "paused" in overrides and isinstance(overrides["paused"], bool):
        updates["paused"] = overrides["paused"]
    raw_cap = overrides.get("max_concurrent_issues")
    if "max_concurrent_issues" in overrides and isinstance(raw_cap, int) and not isinstance(raw_cap, bool):
        updates["max_concurrent_issues"] = max(1, min(MAX_CONCURRENT_ISSUES_CEILING, raw_cap))
    return replace(policy, **updates) if updates else policy


def parse_sibling_scope_labels_env(
    raw: str | None,
    *,
    require_sibling: bool,
    own_scope_label: str,
) -> tuple[str, ...]:
    """Validates DELTA_WATCHER_SIBLING_SCOPE_LABELS strictly before HEAD fetch or cursor writes."""
    stripped = (raw or "").strip()
    if not stripped:
        if require_sibling:
            raise ValueError(
                "scope_misconfigured: --sibling-contract=1 requires DELTA_WATCHER_SIBLING_SCOPE_LABELS with at least 2 labels."
            )
        return ()
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise ValueError(f"scope_misconfigured: DELTA_WATCHER_SIBLING_SCOPE_LABELS is not valid JSON: {exc}") from exc
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise ValueError("scope_misconfigured: DELTA_WATCHER_SIBLING_SCOPE_LABELS must be a JSON array of strings.")
    if len(parsed) == 0:
        if require_sibling:
            raise ValueError(
                "scope_misconfigured: --sibling-contract=1 requires DELTA_WATCHER_SIBLING_SCOPE_LABELS with at least 2 labels."
            )
        return ()
    normalized: list[str] = []
    seen: set[str] = set()
    for elem in parsed:
        trimmed = elem.strip()
        if not trimmed:
            raise ValueError("scope_misconfigured: DELTA_WATCHER_SIBLING_SCOPE_LABELS contains an empty label.")
        if not is_ascii_scope_label(elem):
            raise ValueError(f"scope_misconfigured: sibling scope label '{elem}' contains non-ASCII characters.")
        low = trimmed.lower()
        if low in seen:
            raise ValueError(f"scope_misconfigured: duplicate sibling scope label '{low}'.")
        seen.add(low)
        normalized.append(low)
    if len(normalized) < 2:
        raise ValueError("scope_misconfigured: DELTA_WATCHER_SIBLING_SCOPE_LABELS must contain at least 2 labels when set.")
    own_norm = normalize_scope_label(own_scope_label)
    if not own_norm or own_norm not in seen:
        raise ValueError(
            f"scope_misconfigured: DELTA_WATCHER_SCOPE_LABEL '{own_norm}' must be non-empty and included in DELTA_WATCHER_SIBLING_SCOPE_LABELS."
        )
    return tuple(sorted(normalized))


def _parse_veto_labels_env() -> tuple[str, ...]:
    """Parses DELTA_WATCHER_VETO_LABELS as a JSON array of non-empty strings, failing closed on malformed input."""
    raw = os.environ.get("DELTA_WATCHER_VETO_LABELS")
    if raw is None or not raw.strip():
        return DEFAULT_VETO_LABELS
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"DELTA_WATCHER_VETO_LABELS must be a valid JSON array: {exc}") from exc
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise ValueError("DELTA_WATCHER_VETO_LABELS must be a JSON array of strings.")
    if any(not item.strip() or not sanitize_untrusted_text(item) for item in parsed):
        raise ValueError("DELTA_WATCHER_VETO_LABELS must not contain empty, whitespace-only, or invisible-only entries.")
    return merge_veto_labels_additive((), parsed)


def build_runtime_from_env(*, sibling_contract: bool = False) -> WatcherRuntime:
    """Constructs WatcherRuntime lazily from Cloud Run v2 Job environment variables."""
    provider = os.environ.get("DELTA_WATCHER_PROVIDER", "github").strip().lower()
    repo_slug = os.environ.get("DELTA_WATCHER_REPO", "").strip()
    if provider != "github":
        raise ValueError(f"Unsupported tracker provider '{provider}' (expected 'github').")
    if not repo_slug or not _REPO_SLUG_RE.match(repo_slug) or repo_slug.lower().endswith(".git"):
        raise ValueError("DELTA_WATCHER_REPO must be set to 'owner/repo' without a '.git' suffix.")

    raw_scope_env = os.environ.get("DELTA_WATCHER_SCOPE_LABEL", "")
    if raw_scope_env and not is_ascii_scope_label(raw_scope_env):
        raise ValueError("scope_misconfigured: DELTA_WATCHER_SCOPE_LABEL must contain printable ASCII characters only.")
    scope_env = raw_scope_env.strip()
    sibling_scopes = parse_sibling_scope_labels_env(
        os.environ.get("DELTA_WATCHER_SIBLING_SCOPE_LABELS"),
        require_sibling=sibling_contract,
        own_scope_label=scope_env,
    )
    active_sibling = sibling_contract or bool(sibling_scopes)
    require_scoped = _env_bool("DELTA_WATCHER_REQUIRE_SCOPED_DESTINATION", False) or active_sibling

    raw_project_id = os.environ.get("SCION_HUB_PROJECT_ID", "").strip()
    raw_coordinator = os.environ.get("DELTA_WATCHER_COORDINATOR_AGENT", "").strip()
    if require_scoped:
        if not raw_project_id or not _UUID_RE.fullmatch(raw_project_id):
            raise ValueError(
                "scope_misconfigured: map or sibling mode requires a valid UUID SCION_HUB_PROJECT_ID."
            )
        if not raw_coordinator:
            raise ValueError(
                "scope_misconfigured: map or sibling mode requires a non-empty DELTA_WATCHER_COORDINATOR_AGENT."
            )
    elif raw_project_id and not _UUID_RE.fullmatch(raw_project_id):
        raise ValueError("scope_misconfigured: SCION_HUB_PROJECT_ID must be a valid UUID when set.")
    effective_coordinator = raw_coordinator or "coordinator"

    extra_bots = [
        b.strip()
        for b in os.environ.get("DELTA_WATCHER_BOT_LOGINS", "").split(",")
        if b.strip()
    ]
    raw_assocs = [
        a.strip().upper()
        for a in os.environ.get("DELTA_WATCHER_ALLOWED_ASSOCIATIONS", "").split(",")
        if a.strip()
    ]
    policy = IntakePolicy(
        enabled=_env_bool("DELTA_WATCHER_ENABLED", True),
        provider=provider,
        max_concurrent_issues=int((os.environ.get("DELTA_WATCHER_MAX_CONCURRENT_ISSUES") or "").strip() or DEFAULT_CONCURRENT_ISSUES),
        scope_label=scope_env,
        release_label=os.environ.get("DELTA_WATCHER_RELEASE_LABEL", "factory:ready").strip(),
        hold_label=os.environ.get("DELTA_WATCHER_HOLD_LABEL", "factory:hold").strip(),
        veto_labels=_parse_veto_labels_env(),
        paused=_env_bool("DELTA_WATCHER_PAUSED", False),
        bot_logins=tuple(dict.fromkeys([*DEFAULT_BOT_LOGINS, *extra_bots])),
        allowed_author_associations=tuple(raw_assocs) if raw_assocs else DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS,
        sibling_scope_labels=sibling_scopes,
        trusted_env_scope_label=scope_env.lower() if scope_env else "",
    )

    server_labels = (policy.release_label,) if policy.release_label else ()
    graphql_url = os.environ.get("DELTA_WATCHER_GITHUB_GRAPHQL_URL", DEFAULT_GRAPHQL_URL).strip() or DEFAULT_GRAPHQL_URL
    adapter: TrackerAdapter = GitHubTrackerAdapter(
        repo_slug=repo_slug,
        api_url=graphql_url,
        filter_labels=server_labels,
        resolve_pr_issue_labels=bool(sibling_scopes),
    )
    bucket = os.environ.get("DELTA_WATCHER_STATE_BUCKET", "").strip()
    obj_name = os.environ.get("DELTA_WATCHER_STATE_OBJECT", "delta-watcher/cursor.json").strip()
    if bucket:
        store: StateStore = GcsStateStore(bucket=bucket, object_name=obj_name)
    else:
        local_path = pathlib.Path(os.environ.get("DELTA_WATCHER_LOCAL_CURSOR", "/tmp/delta-watcher-cursor.json"))
        store = LocalFileStateStore(local_path)

    hub_url = os.environ.get("SCION_HUB_URL", "").strip()
    notifier = (
        HubNotifier(
            hub_url=hub_url,
            project_id=raw_project_id,
            coordinator_agent=effective_coordinator,
            oidc_audience=os.environ.get("DELTA_WATCHER_OIDC_AUDIENCE", DEFAULT_OIDC_AUDIENCE).strip(),
        )
        if hub_url
        else None
    )
    cfg_path = os.environ.get("DELTA_WATCHER_CONFIG_PATH", ".factory/factory.yaml").strip() or ".factory/factory.yaml"
    return WatcherRuntime(
        repo_slug=repo_slug,
        policy=policy,
        adapter=adapter,
        state_store=store,
        notifier=notifier,
        config_path=cfg_path,
        project_id=raw_project_id,
        coordinator_agent=raw_coordinator,
        sibling_contract=active_sibling,
        require_scoped_destination=require_scoped,
    )


def compute_deltas(
    previous_state: dict[str, str], current_items: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Returns items whose updated_at changed since previous_state plus the new state map."""
    deltas: list[dict[str, Any]] = []
    next_state = dict(previous_state)
    for item in current_items:
        key = f"{item.get('kind', 'item')}#{item['number']}"
        updated = str(item.get("updated_at", ""))
        if previous_state.get(key) != updated:
            deltas.append(item)
            next_state[key] = updated
    return deltas, next_state


def load_cursor(cursor_path: pathlib.Path) -> dict[str, str]:
    """Loads persisted watcher state or returns an empty mapping on first run."""
    if not cursor_path.exists():
        return {}
    return json.loads(cursor_path.read_text(encoding="utf-8"))


def save_cursor(cursor_path: pathlib.Path, state: dict[str, str]) -> None:
    """Persists updated watcher state atomically via temp file and os.replace."""
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".cursor-", dir=str(cursor_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(state, indent=2, sort_keys=True) + "\n")
        os.replace(tmp_name, cursor_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _reconcile_cursor_owner(
    prev_state: WatcherState,
    *,
    owner_repo: str,
    owner_project_id: str,
    owner_coordinator: str,
    owner_scope_label: str,
) -> tuple[dict[str, str], list[str]]:
    """Checks cursor owner metadata fail-closed and returns resolved owner fields plus newly initialized keys.

    Rejects both non-empty X -> Y changes and implicit non-empty X -> empty clears so a reverse cutover
    cannot silently drop destination or scope ownership. Stamps owner_coordinator only when project_id is
    non-empty so a pre-Stage-03 tick using the default 'coordinator' slug does not block Day-0 setup.
    """
    norm_repo = owner_repo.strip().lower()
    prev_repo = prev_state.owner_repo.strip().lower()
    if prev_repo and (not norm_repo or prev_repo != norm_repo):
        raise ValueError(
            f"Cursor owner_repo mismatch: cursor belongs to '{prev_repo}', watcher targets '{norm_repo or '<empty>'}'."
        )
    previous = {
        "owner_repo": prev_repo,
        "owner_project_id": prev_state.owner_project_id.strip(),
        "owner_coordinator": prev_state.owner_coordinator.strip(),
        "owner_scope_label": normalize_scope_label(prev_state.owner_scope_label),
    }
    in_proj = owner_project_id.strip()
    in_coord = owner_coordinator.strip()
    in_scope = normalize_scope_label(owner_scope_label)
    incoming = {
        "owner_repo": norm_repo,
        "owner_project_id": in_proj,
        "owner_coordinator": in_coord,
        "owner_scope_label": in_scope,
    }
    for key in ("owner_project_id", "owner_coordinator", "owner_scope_label"):
        if previous[key] and previous[key] != incoming[key]:
            needs_clear = not incoming[key] or (key == "owner_coordinator" and not in_proj)
            clear_hint = f" Pass --clear-{key.replace('_', '-')} if clearing intentionally." if needs_clear else ""
            raise ValueError(
                f"Cursor {key} mismatch: cursor belongs to '{previous[key]}', watcher targets '{incoming[key] or '<empty>'}'. "
                f"Stop the scheduler, drain running executions, and run --migrate-owner during cutover.{clear_hint}"
            )
    effective_has_project = bool(in_proj or previous["owner_project_id"])
    stamp_coord = in_coord if effective_has_project else ""
    desired = {
        "owner_repo": norm_repo or prev_repo,
        "owner_project_id": in_proj or previous["owner_project_id"],
        "owner_coordinator": previous["owner_coordinator"] or stamp_coord,
        "owner_scope_label": previous["owner_scope_label"] or in_scope,
    }
    initialized: list[str] = [
        key
        for key in ("owner_repo", "owner_project_id", "owner_coordinator", "owner_scope_label")
        if not previous[key] and desired[key]
    ]
    return desired, initialized


def migrate_cursor_owner(
    runtime: WatcherRuntime,
    *,
    expect_project_id: str | None = None,
    expect_coordinator: str | None = None,
    expect_scope_label: str | None = None,
    clear_project_id: bool = False,
    clear_coordinator: bool = False,
    clear_scope_label: bool = False,
) -> dict[str, Any]:
    """Explicitly updates cursor owner metadata via optimistic concurrency after validating prior owner."""
    raw_state, generation = runtime.state_store.load()
    if generation == "0" and not raw_state:
        raise ValueError("Cannot run --migrate-owner on an absent cursor object.")
    prev = WatcherState.from_dict(raw_state)
    norm_repo = runtime.repo_slug.strip().lower()
    prev_repo = prev.owner_repo.strip().lower()
    if prev_repo and prev_repo != norm_repo:
        raise ValueError(
            f"Refusing --migrate-owner across repositories: cursor belongs to '{prev_repo}', watcher targets '{norm_repo}'."
        )
    env_proj = runtime.project_id.strip()
    env_coord = runtime.coordinator_agent.strip()
    env_scope = normalize_scope_label(runtime.policy.trusted_env_scope_label)
    if clear_project_id and env_proj:
        raise ValueError("Refusing --clear-owner-project-id while SCION_HUB_PROJECT_ID is set in the environment.")
    target_proj = "" if clear_project_id else (env_proj or prev.owner_project_id.strip())
    if clear_coordinator and target_proj and env_coord:
        raise ValueError(
            "Refusing --clear-owner-coordinator while SCION_HUB_PROJECT_ID and DELTA_WATCHER_COORDINATOR_AGENT are both set."
        )
    if clear_scope_label and env_scope:
        raise ValueError("Refusing --clear-owner-scope-label while DELTA_WATCHER_SCOPE_LABEL is set in the environment.")
    if clear_coordinator:
        target_coord = ""
    elif target_proj and env_coord:
        target_coord = env_coord
    else:
        target_coord = prev.owner_coordinator.strip()
    # Read owner_scope_label strictly from trusted env, never from mutable HEAD policy.scope_label (F4, G8).
    target_scope = "" if clear_scope_label else (env_scope or normalize_scope_label(prev.owner_scope_label))

    old_proj = prev.owner_project_id.strip()
    old_coord = prev.owner_coordinator.strip()
    old_scope = normalize_scope_label(prev.owner_scope_label)
    checks = (
        ("owner_project_id", old_proj, target_proj, expect_project_id),
        ("owner_coordinator", old_coord, target_coord, expect_coordinator),
        ("owner_scope_label", old_scope, target_scope, expect_scope_label),
    )
    for field_name, old_val, new_val, expected in checks:
        norm_expected = normalize_scope_label(expected) if (expected is not None and field_name == "owner_scope_label") else (expected.strip() if expected is not None else None)
        if old_val and old_val != new_val:
            if norm_expected is None:
                raise ValueError(
                    f"--migrate-owner changing {field_name} from '{old_val}' to '{new_val}' requires matching --expect-{field_name.replace('_', '-')}."
                )
            if norm_expected != old_val:
                raise ValueError(
                    f"--migrate-owner prior {field_name} mismatch: expected '{norm_expected}', found '{old_val}'."
                )
        elif norm_expected is not None and norm_expected != old_val:
            raise ValueError(
                f"--migrate-owner prior {field_name} mismatch: expected '{norm_expected}', found '{old_val}'."
            )

    if (norm_repo, target_proj, target_coord, target_scope) == (prev_repo, old_proj, old_coord, old_scope):
        return {
            "status": "unchanged",
            "previous_generation": generation,
            "new_generation": generation,
            "owner_repo": prev_repo,
            "owner_project_id": old_proj,
            "owner_coordinator": old_coord,
            "owner_scope_label": old_scope,
        }

    updated = WatcherState(
        dispatched_issues=dict(prev.dispatched_issues),
        seen_comment_ids=list(prev.seen_comment_ids),
        seen_pr_signals=dict(prev.seen_pr_signals),
        owner_repo=norm_repo,
        owner_project_id=target_proj,
        owner_coordinator=target_coord,
        owner_scope_label=target_scope,
    )
    new_gen = runtime.state_store.save(updated.to_dict(), generation)
    return {
        "status": "migrated",
        "previous_generation": generation,
        "new_generation": new_gen,
        "owner_repo": updated.owner_repo,
        "owner_project_id": updated.owner_project_id,
        "owner_coordinator": updated.owner_coordinator,
        "owner_scope_label": updated.owner_scope_label,
    }


def run_tick(
    adapter: TrackerAdapter,
    state_store: StateStore,
    policy: IntakePolicy,
    repo_slug: str,
    notifier: HubNotifier | None = None,
    max_conflict_retries: int = 2,
    tick_timeout_seconds: float = 90.0,
    *,
    owner_project_id: str = "",
    owner_coordinator: str = "",
) -> dict[str, Any]:
    """Executes one idempotent poll-filter-persist-wake cycle with optimistic locking and monotonic deadline."""
    set_tick_deadline(time.monotonic() + tick_timeout_seconds if tick_timeout_seconds > 0 else None)
    try:
        return _run_tick_loop(
            adapter,
            state_store,
            policy,
            repo_slug,
            notifier,
            max_conflict_retries,
            owner_project_id=owner_project_id,
            owner_coordinator=owner_coordinator,
        )
    finally:
        set_tick_deadline(None)


def _run_tick_loop(
    adapter: TrackerAdapter,
    state_store: StateStore,
    policy: IntakePolicy,
    repo_slug: str,
    notifier: HubNotifier | None,
    max_conflict_retries: int,
    *,
    owner_project_id: str = "",
    owner_coordinator: str = "",
) -> dict[str, Any]:
    """Runs bounded optimistic-concurrency poll-filter-persist-wake attempts."""
    last_conflict: ConcurrencyConflictError | None = None
    # Stamp and compare owner_scope_label strictly from trusted env, never mutable HEAD policy.scope_label (F4, G8).
    eff_owner_scope = policy.trusted_env_scope_label
    eff_owner_coord = (
        notifier.coordinator_agent.strip()
        if (notifier is not None and not owner_coordinator.strip() and getattr(notifier, "coordinator_agent", ""))
        else owner_coordinator.strip()
    )
    for _ in range(max(1, max_conflict_retries + 1)):
        raw_state, generation = state_store.load()
        prev_state = WatcherState.from_dict(raw_state)
        resolved_owner, initialized_fields = _reconcile_cursor_owner(
            prev_state,
            owner_repo=repo_slug,
            owner_project_id=owner_project_id,
            owner_coordinator=eff_owner_coord,
            owner_scope_label=eff_owner_scope,
        )
        has_existing_cursor = generation != "0" or bool(raw_state)
        if has_existing_cursor and initialized_fields:
            LOG.warning(
                json.dumps(
                    {"event": "cursor_owner_initialized", "fields": initialized_fields, "repo": resolved_owner["owner_repo"]},
                    sort_keys=True,
                )
            )

        open_items = adapter.list_open_items()
        open_nums = {item.number for item in open_items}
        active_prev_nums = {int(k) for k in prev_state.dispatched_issues if k.isdigit()}
        missing_active = active_prev_nums - open_nums
        # Preserve still-open dispatched issues even if their release label was removed (H2).
        if missing_active and hasattr(adapter, "get_open_items_by_numbers"):
            extra_open = adapter.get_open_items_by_numbers(missing_active)
            open_items.extend(extra_open)
            open_nums.update(item.number for item in extra_open)

        if getattr(adapter, "_resolve_pr_issue_labels", False):
            open_prs = adapter.list_open_prs(relevant_issue_numbers=active_prev_nums | open_nums)
        else:
            open_prs = adapter.list_open_prs()

        referenced_deps: set[int] = set()
        for item in open_items:
            referenced_deps.update(parse_dependencies(item.body))
        closed_deps = adapter.get_closed_item_numbers(referenced_deps - open_nums)

        comments = adapter.list_comments(active_prev_nums | open_nums)

        decision = evaluate_tick(
            policy=policy,
            state=prev_state,
            open_items=open_items,
            comments=comments,
            open_prs=open_prs,
            closed_dependency_numbers=closed_deps,
            repo_slug=repo_slug,
        )

        prev_dict = prev_state.to_dict()
        raw_next_dict = decision.next_state.to_dict()
        core_changed = raw_next_dict != prev_dict
        stamped_state = WatcherState(
            dispatched_issues=dict(decision.next_state.dispatched_issues),
            seen_comment_ids=list(decision.next_state.seen_comment_ids),
            seen_pr_signals=dict(decision.next_state.seen_pr_signals),
            owner_repo=resolved_owner["owner_repo"],
            owner_project_id=resolved_owner["owner_project_id"],
            owner_coordinator=resolved_owner["owner_coordinator"],
            owner_scope_label=resolved_owner["owner_scope_label"],
        )
        next_dict = stamped_state.to_dict() if (core_changed or (has_existing_cursor and initialized_fields)) else raw_next_dict
        state_changed = next_dict != prev_dict
        new_generation = generation

        if state_changed:
            try:
                new_generation = state_store.save(next_dict, generation)
            except ConcurrencyConflictError as exc:
                last_conflict = exc
                continue

        wake_result: dict[str, Any] = {"status": "skipped", "reason": "no_events"}
        if decision.events and notifier is not None:
            try:
                wake_result = notifier.wake_coordinator(repo_slug, policy.provider, decision.events)
            except Exception as exc:
                if state_changed:
                    try:
                        state_store.save(prev_state.to_dict(), new_generation)
                    except ConcurrencyConflictError:
                        pass
                raise RuntimeError(f"Hub wake failed and cursor rollback attempted: {exc}") from exc
        elif decision.events and notifier is None:
            wake_result = {"status": "dry_run", "event_count": len(decision.events)}

        return {
            **decision.metrics,
            "event_count": len(decision.events),
            "hub_wake_status": wake_result["status"],
            "wake_detail": wake_result,
        }

    raise ConcurrencyConflictError(f"Exhausted state conflict retries: {last_conflict}")


def execute_job(runtime: WatcherRuntime) -> tuple[int, dict[str, Any]]:
    """Applies dynamic repo intake overrides (best-effort) and runs one Cloud Run v2 Job tick."""
    effective_policy = runtime.policy
    if hasattr(runtime.adapter, "fetch_factory_intake_config") and runtime.config_path:
        try:
            overrides = runtime.adapter.fetch_factory_intake_config(runtime.config_path)
            effective_policy = apply_repo_intake_overrides(effective_policy, overrides)
            if hasattr(runtime.adapter, "set_filter_labels"):
                labels = (effective_policy.release_label,) if effective_policy.release_label else ()
                runtime.adapter.set_filter_labels(labels)
        except Exception as exc:  # noqa: BLE001
            LOG.warning(json.dumps({"event": "delta_watcher_config_fallback", "error": redact_secrets(str(exc))}))
    try:
        result = run_tick(
            adapter=runtime.adapter,
            state_store=runtime.state_store,
            policy=effective_policy,
            repo_slug=runtime.repo_slug,
            notifier=runtime.notifier,
            owner_project_id=runtime.project_id,
            owner_coordinator=runtime.coordinator_agent,
        )
        LOG.info(json.dumps({"event": "delta_watcher_tick", **result}, sort_keys=True))
        return 0, result
    except ConcurrencyConflictError as exc:
        safe_err = redact_secrets(str(exc))
        LOG.warning(json.dumps({"event": "delta_watcher_conflict", "error": safe_err}))
        return 1, {"error": "concurrency_conflict", "detail": safe_err}
    except Exception as exc:  # noqa: BLE001
        safe_err = redact_secrets(str(exc))
        LOG.error(json.dumps({"event": "delta_watcher_error", "error": safe_err}))
        return 1, {"error": "tick_failed", "detail": safe_err}


def main(argv: list[str] | None = None) -> int:
    """Runs one Cloud Run v2 Job tick by default, or legacy offline cursor diff when --cursor is passed."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="External Delta Watcher Cloud Run v2 Job and offline cursor diff CLI.")
    parser.add_argument("--cursor", type=pathlib.Path, default=None, help="Legacy offline cursor JSON file.")
    parser.add_argument("--items-json", type=pathlib.Path, default=None, help="Legacy offline items JSON list.")
    parser.add_argument(
        "--sibling-contract",
        choices=("1",),
        default=None,
        help="Require strict sibling scope isolation contract v1 before reading HEAD or mutating cursor state.",
    )
    parser.add_argument(
        "--migrate-owner",
        action="store_true",
        help="Update persisted cursor owner metadata atomically during an operational stop without polling.",
    )
    parser.add_argument("--expect-owner-project-id", default=None, help="Expected prior owner_project_id for --migrate-owner.")
    parser.add_argument("--expect-owner-coordinator", default=None, help="Expected prior owner_coordinator for --migrate-owner.")
    parser.add_argument("--expect-owner-scope-label", default=None, help="Expected prior owner_scope_label for --migrate-owner.")
    parser.add_argument("--clear-owner-project-id", action="store_true", help="Clear owner_project_id during --migrate-owner.")
    parser.add_argument("--clear-owner-coordinator", action="store_true", help="Clear owner_coordinator during --migrate-owner.")
    parser.add_argument("--clear-owner-scope-label", action="store_true", help="Clear owner_scope_label during --migrate-owner.")
    args = parser.parse_args(argv)

    if args.cursor is not None or args.items_json is not None:
        if args.cursor is None or args.items_json is None:
            parser.error("--cursor and --items-json must be passed together.")
        prev = load_cursor(args.cursor)
        items = json.loads(args.items_json.read_text(encoding="utf-8"))
        deltas, next_state = compute_deltas(prev, items if isinstance(items, list) else [])
        save_cursor(args.cursor, next_state)
        print(json.dumps({"delta_count": len(deltas), "deltas": deltas}, indent=2))
        return 0

    try:
        runtime = build_runtime_from_env(sibling_contract=(args.sibling_contract == "1"))
    except Exception as exc:  # noqa: BLE001
        safe_err = redact_secrets(str(exc))
        code = "scope_misconfigured" if "scope_misconfigured" in safe_err else "config_error"
        LOG.error(json.dumps({"event": "delta_watcher_config_error", "code": code, "error": safe_err}, sort_keys=True))
        return 1
    if args.migrate_owner:
        try:
            summary = migrate_cursor_owner(
                runtime,
                expect_project_id=args.expect_owner_project_id,
                expect_coordinator=args.expect_owner_coordinator,
                expect_scope_label=args.expect_owner_scope_label,
                clear_project_id=args.clear_owner_project_id,
                clear_coordinator=args.clear_owner_coordinator,
                clear_scope_label=args.clear_owner_scope_label,
            )
            LOG.info(json.dumps({"event": "delta_watcher_owner_migrated", **summary}, sort_keys=True))
            return 0
        except Exception as exc:  # noqa: BLE001
            LOG.error(json.dumps({"event": "delta_watcher_migrate_error", "error": redact_secrets(str(exc))}, sort_keys=True))
            return 1
    rc, _ = execute_job(runtime)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
