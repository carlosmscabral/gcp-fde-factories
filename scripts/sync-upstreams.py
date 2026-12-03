#!/usr/bin/env python3
"""Thin CLI composition root for upstream pin drift detection and transactional updates (Issue #1).

Supports --snapshot-out so CI workflows capture one immutable upstream snapshot during --check
and replay the exact same SHAs during --apply without TOCTOU races (L5).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import traceback
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.lib.io_utils import load_json
from scripts.lib.upstream_fetch import COMPONENT_REPOS, fetch_live_snapshot
from scripts.lib.upstream_report import render_drift_pr_body
from scripts.lib.upstream_sync import apply_upstream_snapshot, plan_upstream_drift


def _parse_components(raw_values: list[str]) -> list[str]:
    """Expands --component arguments into a deduplicated ordered component list."""
    all_names = list(COMPONENT_REPOS.keys())
    if not raw_values:
        return all_names
    selected: list[str] = []
    for item in raw_values:
        for token in item.split(","):
            name = token.strip().lower()
            if not name:
                continue
            if name == "all":
                return all_names
            if name not in COMPONENT_REPOS:
                raise ValueError(f"Unsupported component '{name}'. Choose from: all, {', '.join(all_names)}.")
            if name not in selected:
                selected.append(name)
    return selected or all_names


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses CLI flags for --check, --apply, --snapshot, --snapshot-out, and PR body output."""
    parser = argparse.ArgumentParser(description="Check or apply pinned upstream dependency updates transactionally.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Inspect upstream drift without modifying files.")
    mode.add_argument("--apply", action="store_true", help="Apply upstream pin updates with rollback-on-failure.")
    parser.add_argument("--repo-root", type=pathlib.Path, default=REPO_ROOT, help="Catalog repository root path.")
    parser.add_argument("--component", action="append", default=[], help="Target component (repeatable or comma-separated; default: all).")
    parser.add_argument("--snapshot", type=pathlib.Path, default=None, help="Offline JSON snapshot overriding live GitHub API queries.")
    parser.add_argument("--snapshot-out", type=pathlib.Path, default=None, help="Write resolved upstream snapshot JSON for replay in --apply.")
    parser.add_argument("--include-nightly", action="store_true", help="Allow Scion nightly-YYYYMMDD pre-releases during live GitHub lookup.")
    parser.add_argument("--fail-on-drift", action="store_true", help="Exit with code 3 when --check detects upstream drift.")
    parser.add_argument("--pr-body-out", type=pathlib.Path, default=None, help="Write review-gated Markdown PR body to this file.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    return parser.parse_args(argv)


def _render_text_summary(report: dict[str, Any]) -> str:
    """Formats a concise human-readable drift summary table."""
    lines = ["Upstream Pin Drift Check:"]
    for item in report.get("components", []):
        marker = "DRIFT" if item["changed"] else "OK   "
        lines.append(f"  [{marker}] {item['component']:15s} {item['current']} -> {item['latest']}")
    if report.get("fetch_errors"):
        lines.append("Fetch warnings:")
        for comp, err in sorted(report["fetch_errors"].items()):
            lines.append(f"  - {comp}: {err}")
    if report.get("updated_files"):
        lines.append(f"Updated files ({len(report['updated_files'])}): {', '.join(report['updated_files'])}")
    if report.get("validation_errors"):
        lines.append("Validation errors:")
        for err in report["validation_errors"]:
            lines.append(f"  - {err}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Executes upstream drift check or transactional pin update and emits JSON or text output."""
    args = parse_args(argv)
    try:
        repo_root = args.repo_root.resolve()
        components = _parse_components(args.component)
        fetch_errors: dict[str, str] = {}
        if args.snapshot is not None:
            raw_snap = load_json(args.snapshot)
            snapshot = {k: v for k, v in raw_snap.items() if k in components}
        else:
            snapshot, fetch_errors = fetch_live_snapshot(repo_root, components, include_nightly=args.include_nightly)
            if not snapshot and fetch_errors:
                raise RuntimeError(f"All upstream fetches failed: {fetch_errors}")

        if args.snapshot_out is not None:
            args.snapshot_out.parent.mkdir(parents=True, exist_ok=True)
            args.snapshot_out.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")

        report = (
            apply_upstream_snapshot(repo_root, snapshot, fetch_errors=fetch_errors)
            if args.apply
            else plan_upstream_drift(repo_root, snapshot, fetch_errors=fetch_errors)
        )
    except Exception as exc:  # noqa: BLE001
        if args.as_json:
            traceback.print_exc(file=sys.stderr)
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.pr_body_out is not None:
        args.pr_body_out.parent.mkdir(parents=True, exist_ok=True)
        args.pr_body_out.write_text(render_drift_pr_body(report), encoding="utf-8")

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(_render_text_summary(report), end="")

    if report.get("validation_errors"):
        return 1
    if args.check and args.fail_on_drift and report.get("has_drift"):
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
