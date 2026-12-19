#!/usr/bin/env python3
"""Thin CLI entrypoint that renders docs/QUALIFICATION_STATUS.md from docs/hillclimbing-runs.jsonl.

Generates the S1-S6 Freshness Matrix and Ledger v2 qualification summary deterministically
so CI can verify --check without maintaining a custom HTML/JS dashboard.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.lib.hillclimbing_matrix import (
    compute_commit_freshness,
    compute_coverage_freshness,
    load_ledger,
    render_qualification_markdown,
)


def main() -> int:
    """Loads the v2 qualification ledger and writes or verifies docs/QUALIFICATION_STATUS.md."""
    parser = argparse.ArgumentParser(
        description="Render docs/QUALIFICATION_STATUS.md deterministically from docs/hillclimbing-runs.jsonl."
    )
    parser.add_argument(
        "--ledger",
        default=str(REPO_ROOT / "docs/hillclimbing-runs.jsonl"),
        help="Path to the append-only Ledger v2 JSONL file.",
    )
    parser.add_argument(
        "--out",
        default=str(REPO_ROOT / "docs/QUALIFICATION_STATUS.md"),
        help="Path to write the generated Markdown qualification status page.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail with exit code 1 if the generated Markdown differs from the ledger.",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print live S1-S6 commit-distance freshness against Git HEAD without modifying files.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit --status output as JSON.",
    )
    parser.add_argument(
        "--max-commits",
        type=int,
        default=10,
        help="Maximum commits since last verified run before --status reports STALE (default: 10).",
    )
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="Git repository root used by --status to compute commit distance.",
    )
    args = parser.parse_args()

    ledger_path = pathlib.Path(args.ledger).resolve()
    out_path = pathlib.Path(args.out).resolve()
    runs, digest = load_ledger(ledger_path)

    if args.status:
        if args.max_commits < 0:
            print("ERROR: --max-commits must be non-negative.", file=sys.stderr)
            return 2
        matrix = compute_coverage_freshness(runs)
        rows = compute_commit_freshness(
            matrix,
            pathlib.Path(args.repo_root).resolve(),
            max_commits=args.max_commits,
        )
        if args.json:
            print(json.dumps({"max_commits": args.max_commits, "suites": rows}, indent=2))
            return 0
        print(f"Live commit-distance freshness (max_commits={args.max_commits}, ledger={len(runs)} run(s)):")
        print(f"{'SUITE':<6} {'LEDGER':<10} {'COMMIT_STATE':<13} {'COMMITS':<8} {'BASE_REF':<16} {'RUN_ID'}")
        for row in rows:
            cnt = "unknown" if row["commits_since_last_run"] is None else str(row["commits_since_last_run"])
            ref = str(row["base_ref"] or "—")
            if row["base_ref_source"] == "commit":
                ref = ref[:7]
            print(f"{row['id']:<6} {row['freshness']:<10} {row['commit_freshness']:<13} {cnt:<8} {ref:<16} {row['last_run_id'] or '—'}")
        return 0

    rendered = render_qualification_markdown(runs, digest)

    if args.check:
        if not out_path.is_file() or out_path.read_text(encoding="utf-8") != rendered:
            print(
                f"DRIFT DETECTED: {out_path} is out of sync with {ledger_path}. "
                "Run: python3 scripts/render-hillclimbing-report.py",
                file=sys.stderr,
            )
            return 1
        print(f"OK: {out_path} matches {ledger_path} (sha256:{digest[:16]}, {len(runs)} run(s)).")
        return 0

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rendered, encoding="utf-8")
    print(f"WROTE {out_path} from {ledger_path} ({len(runs)} run(s), sha256:{digest[:16]}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
