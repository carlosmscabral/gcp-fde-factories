#!/usr/bin/env python3
"""Thin CLI entrypoint for basic per-Issue and per-PR cost estimation (ADR-023, ADR-026).

Packaged into /opt/gcp-fde/pr_unit_economics.py inside core-gcp-fde/images/base.Dockerfile.
Joins Scion native usage telemetry with the bundled Vertex AI public list-price rate card
and prints JSON or a Markdown PR/Issue comment table without writing through symlinks.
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
from scripts.lib.kaizen_usage import (
    collect_agent_model_usage,
    collect_agents_with_deleted,
    collect_github_prs_for_attribution,
)
from scripts.lib.pr_cost_estimate import (
    build_unit_economics,
    post_pr_cost_comments,
    render_pr_unit_economics_markdown,
    resolve_auto_since,
    select_work_item,
    validate_unit_economics_payload,
)


def _default_snapshot_schema() -> pathlib.Path | None:
    """Resolves kaizen-snapshot.schema.json inside the source repo or /opt/gcp-fde."""
    for cand in (REPO_ROOT / "schemas/kaizen-snapshot.schema.json", pathlib.Path("/opt/gcp-fde/schemas/kaizen-snapshot.schema.json")):
        if cand.is_file():
            return cand
    return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses CLI flags for per-Issue and per-PR cost estimation."""
    p = argparse.ArgumentParser(description="Compute or render zero-token PR/Issue cost estimates (public Vertex AI list prices).")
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
    p.add_argument("--out-md", type=pathlib.Path, default=None, help="Write PR/Issue cost estimate Markdown table.")
    p.add_argument(
        "--post-pr-comments",
        action="store_true",
        help="Post or update idempotent <!-- scion-factory-cost --> comments on attributed GitHub PRs via gh CLI.",
    )
    return p.parse_args(argv)


def _load_or_collect(args: argparse.Namespace) -> tuple[dict[str, Any] | None, list[str]]:
    """Loads unit_economics from a snapshot or collects live Hub usage plus PR links."""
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
    """Runs per-PR/Issue cost estimation and writes requested JSON or Markdown output."""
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
        if args.out_md and selected is None:
            print("UNIT ECONOMICS ERROR: --out-md requires --work-item, --issue-number, or --pr-number.", file=sys.stderr)
            return 2
        if args.out_md and selected is not None:
            safe_write_text_no_symlink(args.out_md, render_pr_unit_economics_markdown(selected, pricing_effective_date=str(ue.get("pricing_effective_date") or "")))
        if args.post_pr_comments:
            post_summary = post_pr_cost_comments(
                ue,
                args.repo or pathlib.Path("."),
                run_cmd=default_run_cmd,
                items=[selected] if selected is not None else None,
            )
            for warn in post_summary.get("warnings") or []:
                print(f"PR COST COMMENT WARNING: {warn}", file=sys.stderr)
            if args.out_json:
                safe_write_text_no_symlink(args.out_json, json.dumps(post_summary, indent=2) + "\n")
            else:
                print(
                    f"PR COST COMMENTS ({post_summary['status']}): "
                    f"created={post_summary['created']} updated={post_summary['updated']} "
                    f"unchanged={post_summary['unchanged']} failed={post_summary['failed']}"
                )
            return 0
        rendered = json.dumps(selected if selected is not None else ue, indent=2) + "\n"
        if args.out_json:
            safe_write_text_no_symlink(args.out_json, rendered)
        elif not args.out_md:
            print(rendered, end="")
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"UNIT ECONOMICS ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
