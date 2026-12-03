#!/usr/bin/env python3
"""Thin CLI entrypoint for per-Issue and per-PR Unit Economics reporting (ADR-023).

Packaged into /opt/gcp-fde/pr_unit_economics.py inside core-gcp-fde/images/base.Dockerfile.
Validates snapshot inputs (M7), resolves open/target PRs (H7), supports --since auto (M1),
writes atomically without following symlinks (M8), and renders PR Markdown or quality_metrics (L2).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
from typing import Any

SCRIPT_ROOT = pathlib.Path(__file__).resolve().parent
_CANDIDATE_ROOT = SCRIPT_ROOT.parents[1] if len(SCRIPT_ROOT.parents) > 1 else SCRIPT_ROOT
REPO_ROOT = _CANDIDATE_ROOT if (_CANDIDATE_ROOT / "scripts" / "lib").exists() else SCRIPT_ROOT
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.lib.io_utils import safe_write_text_no_symlink
from scripts.lib.kaizen_sources import collect_github_ci, default_run_cmd
from scripts.lib.kaizen_unit_accumulator import resolve_auto_since
from scripts.lib.kaizen_unit_economics import build_unit_economics
from scripts.lib.kaizen_unit_economics_format import (
    extract_benchmark_quality_metrics,
    render_pr_unit_economics_markdown,
    select_work_item,
    to_verdict_tokenomics_summary,
    validate_unit_economics_payload,
)
from scripts.lib.kaizen_usage import (
    collect_agent_model_usage,
    collect_agents_with_deleted,
    collect_github_prs_for_attribution,
)


def _default_snapshot_schema() -> pathlib.Path | None:
    """Resolves kaizen-snapshot.schema.json inside the source repo or /opt/gcp-fde."""
    for cand in (REPO_ROOT / "schemas/kaizen-snapshot.schema.json", pathlib.Path("/opt/gcp-fde/schemas/kaizen-snapshot.schema.json")):
        if cand.is_file():
            return cand
    return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses CLI flags for per-PR Unit Economics collection, Verdict summaries, and benchmarks."""
    p = argparse.ArgumentParser(description="Compute or render zero-token PR Unit Economics (ADR-023).")
    p.add_argument("--snapshot", type=pathlib.Path, default=None, help="Existing Kaizen snapshot JSON path.")
    p.add_argument("--hub-url", default=os.environ.get("SCION_HUB_ENDPOINT", ""))
    p.add_argument("--project-id", default=os.environ.get("SCION_PROJECT_ID", ""))
    p.add_argument("--repo", type=pathlib.Path, default=None, help="Optional git repo for gh PR cross-linking.")
    p.add_argument("--since", default="auto", help="Lookback window (auto, 7d, 24h, or YYYY-MM-DD).")
    p.add_argument("--pricing-file", type=pathlib.Path, default=None, help="Optional YAML public list-price rate card.")
    p.add_argument("--work-item", default="", help="Canonical work_item label (e.g. issue-42 or wave-1-t2).")
    p.add_argument("--issue-number", type=int, default=None, help="GitHub Issue number to select.")
    p.add_argument("--pr-number", type=int, default=None, help="GitHub PR number to select.")
    p.add_argument("--out-json", type=pathlib.Path, default=None, help="Write full rollup or selected item JSON.")
    p.add_argument("--out-verdict-summary", type=pathlib.Path, default=None, help="Write Verdict tokenomics_summary JSON.")
    p.add_argument("--out-md", type=pathlib.Path, default=None, help="Write PR Unit Economics Markdown table.")
    p.add_argument("--out-quality-metrics", type=pathlib.Path, default=None, help="Write Phase 2 quality_metrics JSON (L2).")
    p.add_argument("--task-id", default="BM-GENERIC-01")
    p.add_argument("--pass-at-1", action="store_true")
    p.add_argument("--first-pass-rate", type=float, default=100.0)
    p.add_argument("--verdict-level", default="offline-verified", choices=("offline-verified", "live-gcp-verified"))
    p.add_argument("--wall-clock-min", type=float, default=None)
    return p.parse_args(argv)


def _load_or_collect(args: argparse.Namespace) -> tuple[dict[str, Any] | None, list[str]]:
    """Loads and validates unit_economics from a snapshot or collects live Hub usage plus PR links."""
    if args.snapshot is not None:
        raw = json.loads(args.snapshot.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None, [f"Snapshot '{args.snapshot}' must contain a JSON object."]
        ue = raw.get("unit_economics") if "unit_economics" in raw else raw
        if ue is None:
            return None, []
        errs = validate_unit_economics_payload(ue, _default_snapshot_schema())
        return (None, errs) if errs else (ue, [])

    errors: list[str] = []
    del_status, agents, a_errs = collect_agents_with_deleted(args.hub_url, args.project_id, run_cmd=default_run_cmd)
    errors.extend(a_errs)
    since = resolve_auto_since(agents, args.work_item, args.issue_number, args.pr_number) if args.since == "auto" else args.since
    status, usage_payload, u_errs = collect_agent_model_usage(args.hub_url, args.project_id, since=since, run_cmd=default_run_cmd)
    errors.extend(u_errs)
    if status != "ok" or usage_payload is None:
        return None, errors

    merged_prs: list[dict[str, Any]] = []
    if args.repo and args.repo.exists() and args.pr_number is None:
        _, _, merged_prs, gh_errs = collect_github_ci(args.repo, run_cmd=default_run_cmd)
        errors.extend(gh_errs)
    prs = collect_github_prs_for_attribution(args.repo, pr_number=args.pr_number, merged_prs=merged_prs, run_cmd=default_run_cmd)
    ue = build_unit_economics(usage_payload, agents, prs, since=since, pricing_path=args.pricing_file, agents_status=del_status)
    return ue, errors


def main(argv: list[str] | None = None) -> int:
    """Runs per-PR Unit Economics selection and writes requested JSON, Markdown, or benchmark artifacts."""
    args = parse_args(argv)
    try:
        ue, errors = _load_or_collect(args)
        for err in errors:
            print(f"UNIT ECONOMICS WARNING: {err}", file=sys.stderr)
        if ue is None:
            print("UNIT ECONOMICS UNAVAILABLE: tokenomics.usage_ledger is disabled or returned no valid data.", file=sys.stderr)
            return 0 if not errors else 1
        wants_single = bool(args.work_item or args.issue_number is not None or args.pr_number is not None)
        selected = select_work_item(ue, work_item=args.work_item, issue_number=args.issue_number, pr_number=args.pr_number) if wants_single else None
        if wants_single and selected is None:
            print("UNIT ECONOMICS MISS: no attributed work item matched the selector.", file=sys.stderr)
            return 2
        if (args.out_verdict_summary or args.out_md or args.out_quality_metrics) and selected is None:
            print("UNIT ECONOMICS ERROR: output flag requires --work-item, --issue-number, or --pr-number.", file=sys.stderr)
            return 2
        if args.out_verdict_summary and selected is not None:
            safe_write_text_no_symlink(args.out_verdict_summary, json.dumps(to_verdict_tokenomics_summary(selected), indent=2) + "\n")
        if args.out_md and selected is not None:
            safe_write_text_no_symlink(args.out_md, render_pr_unit_economics_markdown(selected, pricing_effective_date=str(ue.get("pricing_effective_date") or "")))
        if args.out_quality_metrics and selected is not None:
            qm = extract_benchmark_quality_metrics(ue, str(selected["work_item"]), task_id=args.task_id, pass_at_1=args.pass_at_1, first_pass_verdict_rate_pct=args.first_pass_rate, verdict_level=args.verdict_level, wall_clock_min=args.wall_clock_min)
            safe_write_text_no_symlink(args.out_quality_metrics, json.dumps(qm, indent=2) + "\n")
        rendered = json.dumps(selected if selected is not None else ue, indent=2) + "\n"
        if args.out_json:
            safe_write_text_no_symlink(args.out_json, rendered)
        elif not (args.out_md or args.out_verdict_summary or args.out_quality_metrics):
            print(rendered, end="")
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"UNIT ECONOMICS ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
