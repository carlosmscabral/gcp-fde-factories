#!/usr/bin/env python3
"""Thin CLI composition root for the 0-token Kaizen telemetry collector (v0.4.0).

Packaged into /opt/gcp-fde/kaizen_collect.py inside core-gcp-fde/images/base.Dockerfile.
Delegates telemetry collection and validated snapshot writes to scripts/lib/kaizen_collector.py.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys

_THIS = pathlib.Path(__file__).resolve()
_PARENTS = _THIS.parents
_CANDIDATE_ROOT = _PARENTS[2] if len(_PARENTS) > 2 else _THIS.parent
REPO_ROOT = _CANDIDATE_ROOT if (_CANDIDATE_ROOT / "scripts" / "lib").exists() else _THIS.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.lib.kaizen_collector import (  # noqa: E402
    EXIT_CODE_IDLE,
    ack_pending_feedback,
    build_kaizen_snapshot,
    write_validated_snapshot,
)
from scripts.lib.kaizen_sources import resolve_hub_auth_header  # noqa: E402
from scripts.lib.kaizen_verifier import load_kaizen_state  # noqa: E402


def _default_workarounds(repo: pathlib.Path) -> pathlib.Path | None:
    """Resolves WORKAROUNDS.yaml from target repo or packaged /opt/gcp-fde."""
    for cand in (repo / "WORKAROUNDS.yaml", pathlib.Path("/opt/gcp-fde/WORKAROUNDS.yaml")):
        if cand.is_file():
            return cand
    return None


def _default_toolchain_manifest() -> pathlib.Path | None:
    """Resolves a packaged pack toolchain manifest inside /opt/gcp-fde or KAIZEN_TOOLCHAIN_MANIFEST."""
    env_override = os.environ.get("KAIZEN_TOOLCHAIN_MANIFEST", "").strip()
    if env_override:
        cand = pathlib.Path(env_override)
        return cand if cand.is_file() else None
    opt_dir = pathlib.Path("/opt/gcp-fde")
    if opt_dir.is_dir():
        matches = sorted(opt_dir.glob("*-toolchain-manifest.json"))
        if matches:
            return matches[0]
    return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses the core CLI flags for the zero-token Kaizen snapshot collector.

    Runtime endpoints and paths (SCION_HUB_ENDPOINT, SCION_PROJECT_ID, KAIZEN_SCRATCHPAD_DIR,
    KAIZEN_PROPOSALS_PATH, KAIZEN_TIME_ZONE, KAIZEN_TOOLCHAIN_MANIFEST) come from environment
    variables or repo conventions so operators and schedules avoid redundant flag boilerplate.
    Run inside the Coordinator container (SCION_CLI_MODE=agent) to capture operator_feedback DMs
    because human host callers see dmPeer.kind="agent" on Coordinator DMs (Q10-F6).
    """
    p = argparse.ArgumentParser(description="Collect 0-token factory telemetry for Kaizen analysis.")
    p.add_argument("--repo", type=pathlib.Path, default=pathlib.Path("."))
    p.add_argument("--out", type=pathlib.Path, default=None)
    p.add_argument(
        "--ack-feedback",
        action="store_true",
        help="Promote pending operator feedback cursors and IDs in proposals.state.json after kaizen-analyst succeeds.",
    )
    p.add_argument(
        "--run-id",
        default=None,
        help="Pending run_id printed by KAIZEN SNAPSHOT READY (required with --ack-feedback).",
    )
    p.add_argument(
        "--standing-ref",
        default=None,
        help="Optional git ref (for example origin/HEAD) to evaluate standing_check files without touching worktree HEAD.",
    )
    p.add_argument("--history-dir", type=pathlib.Path, default=None)
    p.add_argument("--no-history", action="store_true", help="Disable reading and writing dated snapshot archives.")
    p.add_argument(
        "--exit-if-idle",
        action="store_true",
        help="Exit with code 3 when activity_delta.has_new_activity is false so coordinators skip idle kaizen-analyst spawns.",
    )
    p.add_argument("--usage-since", default="7d", help="Lookback window for `scion usage` queries.")
    p.add_argument("--skip-drift", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Collects telemetry, validates against schema, writes snapshot JSON, and persists proposal state."""
    args = parse_args(argv)
    if not args.ack_feedback and args.out is None:
        print("ERROR: --out is required unless --ack-feedback is set.", file=sys.stderr)
        return 2
    hub_url = os.environ.get("SCION_HUB_ENDPOINT", "")
    project_id = os.environ.get("SCION_PROJECT_ID", "")
    scratchpad = pathlib.Path(os.environ.get("KAIZEN_SCRATCHPAD_DIR", "/scion-volumes/scratchpad"))
    proposals_env = os.environ.get("KAIZEN_PROPOSALS_PATH", "").strip()
    proposals_path = pathlib.Path(proposals_env) if proposals_env else None
    time_zone = os.environ.get("KAIZEN_TIME_ZONE", "America/Sao_Paulo").strip() or "America/Sao_Paulo"
    schema_path = REPO_ROOT / "schemas" / "kaizen-snapshot.schema.json"

    resolved_history = None if args.no_history else (args.history_dir or (args.repo / ".factory" / "kaizen" / "snapshots"))
    if proposals_path is not None:
        state_path: pathlib.Path | None = proposals_path.parent / "proposals.state.json"
    elif args.no_history:
        state_path = None
    elif args.history_dir is not None:
        state_path = args.history_dir.parent / "proposals.state.json"
    else:
        state_path = args.repo / ".factory" / "kaizen" / "proposals.state.json"

    if args.ack_feedback:
        if not (args.run_id and args.run_id.strip()):
            print("ERROR: --run-id is required when --ack-feedback is set.", file=sys.stderr)
            return 2
        if state_path is None:
            print("ERROR: --ack-feedback requires a writable state path (omit --no-history).", file=sys.stderr)
            return 2
        try:
            cursor_utc, ack_count, applied = ack_pending_feedback(state_path, run_id=args.run_id.strip())
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if not applied:
            print("KAIZEN FEEDBACK ACK SKIPPED: no pending run")
            return 0
        print(f"KAIZEN FEEDBACK ACKED: cursor={cursor_utc or 'unchanged'} acked={ack_count}")
        return 0

    coord_slug = (
        args.history_dir.parent.name
        if args.history_dir is not None and args.history_dir.name == "snapshots"
        else os.environ.get("SCION_AGENT_NAME", "").strip() or None
    )
    cursor_plan: dict[str, object] = {}
    meta_out: dict[str, object] = {}
    snapshot = build_kaizen_snapshot(
        hub_url=hub_url, project_id=project_id, auth_headers=resolve_hub_auth_header(),
        repo_dir=args.repo, scratchpad_dir=scratchpad, verdicts_dir=None,
        workarounds_path=_default_workarounds(args.repo), proposals_path=proposals_path,
        proposal_state_path=state_path, standing_ref=args.standing_ref, history_dir=resolved_history, use_history=not args.no_history,
        toolchain_manifest=_default_toolchain_manifest(),
        include_drift=not args.skip_drift, time_zone=time_zone,
        coordinator_slug=coord_slug,
        cursor_plan_out=cursor_plan,
        meta_out=meta_out,
        usage_since=args.usage_since, pricing_path=None,
    )
    delta = snapshot.get("activity_delta") if isinstance(snapshot.get("activity_delta"), dict) else {}
    idle_skip = bool(args.exit_if_idle and delta.get("has_new_activity") is False)
    # Avoid dirtying history or proposal state files when skipping an idle scheduled wake.
    actual_out: list[pathlib.Path] = []
    try:
        errors = write_validated_snapshot(
            snapshot,
            args.out,
            schema_path,
            history_dir=None if idle_skip else resolved_history,
            proposal_state_path=None if idle_skip else state_path,
            cursor_plan=cursor_plan,
            trusted_proposal_refs=meta_out.get("deferred_eviction_refs") or (),  # type: ignore[arg-type]
            prune_terminal_missing=bool(meta_out.get("proposals_loaded_cleanly")),
            actual_out_path_out=actual_out,
        )
    except (ValueError, OSError) as exc:
        print(f"SNAPSHOT WRITE ERROR: {exc}", file=sys.stderr)
        return 1
    if errors:
        for err in errors:
            print(f"SNAPSHOT SCHEMA ERROR: {err}", file=sys.stderr)
        return 1
    written_out = actual_out[0] if actual_out else args.out
    if written_out != args.out:
        print(f"WARNING: requested --out path {args.out} was blocked, wrote snapshot to {written_out}", file=sys.stderr)
    if idle_skip:
        print(f"KAIZEN IDLE: no new activity since prior snapshot ({written_out})")
        return EXIT_CODE_IDLE
    pending_run_id = load_kaizen_state(state_path)["pending_run_id"] if state_path is not None else None
    if pending_run_id:
        print(f"KAIZEN SNAPSHOT READY: {written_out} (run_id={pending_run_id})")
    else:
        print(f"KAIZEN SNAPSHOT READY: {written_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
