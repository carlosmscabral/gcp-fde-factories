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

from scripts.lib.kaizen_collector import EXIT_CODE_IDLE, build_kaizen_snapshot, write_validated_snapshot  # noqa: E402
from scripts.lib.kaizen_sources import resolve_hub_auth_header  # noqa: E402


def _default_workarounds(repo: pathlib.Path) -> pathlib.Path | None:
    """Resolves WORKAROUNDS.yaml from target repo or packaged /opt/gcp-fde."""
    for cand in (repo / "WORKAROUNDS.yaml", pathlib.Path("/opt/gcp-fde/WORKAROUNDS.yaml")):
        if cand.is_file():
            return cand
    return None


def _default_toolchain_manifest() -> pathlib.Path | None:
    """Resolves a packaged pack toolchain manifest inside /opt/gcp-fde when omitted."""
    opt_dir = pathlib.Path("/opt/gcp-fde")
    if opt_dir.is_dir():
        matches = sorted(opt_dir.glob("*-toolchain-manifest.json"))
        if matches:
            return matches[0]
    return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses CLI arguments for the zero-token Kaizen snapshot collector."""
    p = argparse.ArgumentParser(description="Collect 0-token factory telemetry for Kaizen analysis.")
    p.add_argument("--hub-url", default=os.environ.get("SCION_HUB_ENDPOINT", ""))
    p.add_argument("--project-id", default=os.environ.get("SCION_PROJECT_ID", ""))
    p.add_argument("--repo", type=pathlib.Path, default=pathlib.Path("."))
    p.add_argument("--scratchpad", type=pathlib.Path, default=pathlib.Path("/scion-volumes/scratchpad"))
    p.add_argument("--verdicts-dir", type=pathlib.Path, default=None)
    p.add_argument("--workarounds", type=pathlib.Path, default=None)
    p.add_argument("--proposals", type=pathlib.Path, default=None)
    p.add_argument("--state-file", type=pathlib.Path, default=None, help="Path to persisted proposals.state.json.")
    p.add_argument(
        "--standing-ref",
        default=None,
        help="Optional git ref (for example origin/HEAD) to evaluate standing_check files without touching worktree HEAD.",
    )
    p.add_argument("--history-dir", type=pathlib.Path, default=None)
    p.add_argument("--no-history", action="store_true", help="Disable reading and writing dated snapshot archives.")
    p.add_argument("--toolchain-manifest", type=pathlib.Path, default=None)
    p.add_argument("--usage-since", default="7d", help="Lookback window for `scion usage` queries.")
    p.add_argument("--pricing-file", type=pathlib.Path, default=None, help="Optional YAML public list-price rate card.")
    p.add_argument("--time-zone", default="America/Sao_Paulo")
    p.add_argument("--skip-drift", action="store_true")
    p.add_argument(
        "--exit-if-idle",
        action="store_true",
        help="Exit with code 3 when activity_delta.has_new_activity is false so coordinators skip idle kaizen-analyst spawns.",
    )
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--schema", type=pathlib.Path, default=REPO_ROOT / "schemas" / "kaizen-snapshot.schema.json")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Collects telemetry, validates against schema, writes snapshot JSON, and persists proposal state."""
    args = parse_args(argv)
    resolved_history = None if args.no_history else (args.history_dir or (args.repo / ".factory" / "kaizen" / "snapshots"))
    if args.state_file is not None:
        state_path: pathlib.Path | None = args.state_file
    elif args.proposals is not None:
        state_path = args.proposals.parent / "proposals.state.json"
    elif args.no_history:
        state_path = None
    elif args.history_dir is not None:
        state_path = args.history_dir.parent / "proposals.state.json"
    else:
        state_path = args.repo / ".factory" / "kaizen" / "proposals.state.json"

    snapshot = build_kaizen_snapshot(
        hub_url=args.hub_url, project_id=args.project_id, auth_headers=resolve_hub_auth_header(),
        repo_dir=args.repo, scratchpad_dir=args.scratchpad, verdicts_dir=args.verdicts_dir,
        workarounds_path=args.workarounds or _default_workarounds(args.repo), proposals_path=args.proposals,
        proposal_state_path=state_path, standing_ref=args.standing_ref, history_dir=resolved_history, use_history=not args.no_history,
        toolchain_manifest=args.toolchain_manifest or _default_toolchain_manifest(),
        include_drift=not args.skip_drift, time_zone=args.time_zone,
        usage_since=args.usage_since, pricing_path=args.pricing_file,
    )
    delta = snapshot.get("activity_delta") if isinstance(snapshot.get("activity_delta"), dict) else {}
    idle_skip = bool(args.exit_if_idle and delta.get("has_new_activity") is False)
    # Avoid dirtying history or proposal state files when skipping an idle scheduled wake.
    errors = write_validated_snapshot(
        snapshot,
        args.out,
        args.schema,
        history_dir=None if idle_skip else resolved_history,
        proposal_state_path=(None if idle_skip else (state_path if snapshot.get("proposal_verifications") else None)),
    )
    if errors:
        for err in errors:
            print(f"SNAPSHOT SCHEMA ERROR: {err}", file=sys.stderr)
        return 1
    if idle_skip:
        print(f"KAIZEN IDLE: no new activity since prior snapshot ({args.out})")
        return EXIT_CODE_IDLE
    print(f"KAIZEN SNAPSHOT READY: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
