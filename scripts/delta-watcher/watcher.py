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
    merge_veto_labels_additive,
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


@dataclass
class WatcherRuntime:
    """Bundles initialized dependencies for one Cloud Run v2 Job execution."""

    repo_slug: str
    policy: IntakePolicy
    adapter: TrackerAdapter
    state_store: StateStore
    notifier: HubNotifier | None
    config_path: str = ".factory/factory.yaml"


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
    """
    if not overrides:
        return policy
    updates: dict[str, Any] = {}
    for key in ("release_label", "hold_label", "scope_label"):
        if key in overrides and isinstance(overrides[key], str):
            val = overrides[key].strip()
            if key == "scope_label" or val:
                updates[key] = val
    if "veto_labels" in overrides and isinstance(overrides["veto_labels"], (list, tuple)):
        updates["veto_labels"] = merge_veto_labels_additive(policy.veto_labels, overrides["veto_labels"])
    if "paused" in overrides and isinstance(overrides["paused"], bool):
        updates["paused"] = overrides["paused"]
    raw_cap = overrides.get("max_concurrent_issues")
    if "max_concurrent_issues" in overrides and isinstance(raw_cap, int) and not isinstance(raw_cap, bool):
        updates["max_concurrent_issues"] = max(1, min(MAX_CONCURRENT_ISSUES_CEILING, raw_cap))
    return replace(policy, **updates) if updates else policy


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


def build_runtime_from_env() -> WatcherRuntime:
    """Constructs WatcherRuntime lazily from Cloud Run v2 Job environment variables."""
    provider = os.environ.get("DELTA_WATCHER_PROVIDER", "github").strip().lower()
    repo_slug = os.environ.get("DELTA_WATCHER_REPO", "").strip()
    if provider != "github":
        raise ValueError(f"Unsupported tracker provider '{provider}' (expected 'github').")
    if not repo_slug:
        raise ValueError("DELTA_WATCHER_REPO must be set to 'owner/repo'.")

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
        scope_label=os.environ.get("DELTA_WATCHER_SCOPE_LABEL", "").strip(),
        release_label=os.environ.get("DELTA_WATCHER_RELEASE_LABEL", "factory:ready").strip(),
        hold_label=os.environ.get("DELTA_WATCHER_HOLD_LABEL", "factory:hold").strip(),
        veto_labels=_parse_veto_labels_env(),
        paused=_env_bool("DELTA_WATCHER_PAUSED", False),
        bot_logins=tuple(dict.fromkeys([*DEFAULT_BOT_LOGINS, *extra_bots])),
        allowed_author_associations=tuple(raw_assocs) if raw_assocs else DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS,
    )

    server_labels = (policy.release_label,) if policy.release_label else ()
    graphql_url = os.environ.get("DELTA_WATCHER_GITHUB_GRAPHQL_URL", DEFAULT_GRAPHQL_URL).strip() or DEFAULT_GRAPHQL_URL
    adapter: TrackerAdapter = GitHubTrackerAdapter(
        repo_slug=repo_slug,
        api_url=graphql_url,
        filter_labels=server_labels,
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
            project_id=os.environ.get("SCION_HUB_PROJECT_ID", "").strip(),
            coordinator_agent=os.environ.get("DELTA_WATCHER_COORDINATOR_AGENT", "coordinator").strip(),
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


def run_tick(
    adapter: TrackerAdapter,
    state_store: StateStore,
    policy: IntakePolicy,
    repo_slug: str,
    notifier: HubNotifier | None = None,
    max_conflict_retries: int = 2,
    tick_timeout_seconds: float = 90.0,
) -> dict[str, Any]:
    """Executes one idempotent poll-filter-persist-wake cycle with optimistic locking and monotonic deadline."""
    set_tick_deadline(time.monotonic() + tick_timeout_seconds if tick_timeout_seconds > 0 else None)
    try:
        return _run_tick_loop(adapter, state_store, policy, repo_slug, notifier, max_conflict_retries)
    finally:
        set_tick_deadline(None)


def _run_tick_loop(
    adapter: TrackerAdapter,
    state_store: StateStore,
    policy: IntakePolicy,
    repo_slug: str,
    notifier: HubNotifier | None,
    max_conflict_retries: int,
) -> dict[str, Any]:
    """Runs bounded optimistic-concurrency poll-filter-persist-wake attempts."""
    last_conflict: ConcurrencyConflictError | None = None
    for _ in range(max(1, max_conflict_retries + 1)):
        raw_state, generation = state_store.load()
        prev_state = WatcherState.from_dict(raw_state)

        open_items = adapter.list_open_items()
        open_nums = {item.number for item in open_items}
        active_prev_nums = {int(k) for k in prev_state.dispatched_issues if k.isdigit()}
        missing_active = active_prev_nums - open_nums
        # Preserve still-open dispatched issues even if their release label was removed (H2).
        if missing_active and hasattr(adapter, "get_open_items_by_numbers"):
            extra_open = adapter.get_open_items_by_numbers(missing_active)
            open_items.extend(extra_open)
            open_nums.update(item.number for item in extra_open)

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
        )

        next_dict = decision.next_state.to_dict()
        state_changed = next_dict != prev_state.to_dict()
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
        runtime = build_runtime_from_env()
    except Exception as exc:  # noqa: BLE001
        LOG.error(json.dumps({"event": "delta_watcher_config_error", "error": redact_secrets(str(exc))}))
        return 1
    rc, _ = execute_job(runtime)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
