#!/usr/bin/env python3
"""Thin CLI entrypoint for Zero-PII BigQuery Analytical Plane export (ADR-024, INV-23).

Packaged into /opt/gcp-fde/bq_export.py inside core-gcp-fde/images/base.Dockerfile.
Delegates artifact normalization, Zero-PII sanitization, and batch load + MERGE ingestion
to scripts/lib/bq_hooks.py (DRY single source of truth).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

_THIS = pathlib.Path(__file__).resolve()
_PARENTS = _THIS.parents
_CANDIDATE_ROOT = _PARENTS[2] if len(_PARENTS) > 2 else _THIS.parent
REPO_ROOT = _CANDIDATE_ROOT if (_CANDIDATE_ROOT / "scripts" / "lib").exists() else _THIS.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.lib.bq_hooks import export_artifacts_to_bq  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses CLI flags for BigQuery analytical export across all 4 core tables."""
    p = argparse.ArgumentParser(description="Export Zero-PII factory metrics to BigQuery via batch load + MERGE (ADR-024).")
    p.add_argument("--bq-project", default="", help="Hub GCP project hosting the BigQuery dataset.")
    p.add_argument("--bq-dataset", default="", help="BigQuery dataset ID (or project.dataset).")
    p.add_argument("--bq-staging-dataset", default="", help="Optional staging dataset ID (defaults to <dataset>_staging).")
    p.add_argument("--bq-location", default="", help="BigQuery dataset location (auto-discovered if omitted).")
    p.add_argument("--impersonate-sa", default="", help="Optional analytics_writer SA email to impersonate.")
    p.add_argument("--stage01-outputs", type=pathlib.Path, default=None, help="Optional Stage 01 Terraform output -json path.")
    p.add_argument("--repo-slug", default=os.environ.get("GITHUB_REPOSITORY", ""), help="Repository slug (owner/repo).")
    p.add_argument("--pack", default="generic", choices=("gecx", "adk", "generic"))
    p.add_argument("--inference-project", default=os.environ.get("GOOGLE_CLOUD_PROJECT", ""))
    p.add_argument("--snapshot", type=pathlib.Path, default=None, help="Kaizen snapshot JSON path.")
    p.add_argument("--proposals", type=pathlib.Path, default=None, help="Kaizen proposals.jsonl path.")
    p.add_argument("--verdict", type=pathlib.Path, default=None, help="Validated Contract 5 Verdict JSON path.")
    p.add_argument("--wall-clock-sec", type=int, default=None)
    p.add_argument("--first-pass", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--junit-xml", action="append", type=pathlib.Path, default=[], help="Repeatable JUnit XML path.")
    p.add_argument("--eval-report", action="append", type=pathlib.Path, default=[], help="Repeatable eval/test JSON report path.")
    p.add_argument("--pr-number", type=int, default=None, help="PR number for standalone JUnit/eval exports.")
    p.add_argument("--commit-sha", default="", help="40-char commit SHA for standalone JUnit/eval exports.")
    p.add_argument("--evals-sha256", default="", help="Optional 64-char evals tree SHA-256.")
    p.add_argument("--gate-layer", default="L1", choices=("L0", "L1", "L2"))
    p.add_argument("--test-kind", default="unit", choices=("unit", "integration", "adk_eval", "ces_eval", "golden", "smoke"))
    p.add_argument("--run-attempt", type=int, default=None, help="CI run attempt number (defaults to GITHUB_RUN_ATTEMPT or 1).")
    p.add_argument("--dry-run", action="store_true", help="Sanitize and render MERGE SQL preview without network calls.")
    p.add_argument("--strict-bq", action="store_true", help="Return non-zero exit code on BigQuery or input errors.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Delegates artifact normalization and BigQuery export to scripts.lib.bq_hooks."""
    args = parse_args(argv)
    rc, summary = export_artifacts_to_bq(
        snapshot_path=args.snapshot, proposals_path=args.proposals, verdict_path=args.verdict,
        junit_xmls=args.junit_xml, eval_reports=args.eval_report, repo_slug=args.repo_slug,
        pack=args.pack, inference_project=args.inference_project, pr_number=args.pr_number,
        commit_sha=args.commit_sha, evals_sha256=args.evals_sha256, gate_layer=args.gate_layer,
        test_kind=args.test_kind, run_attempt=args.run_attempt, wall_clock_sec=args.wall_clock_sec,
        first_pass=args.first_pass, bq_project=args.bq_project, bq_dataset=args.bq_dataset,
        bq_staging_dataset=args.bq_staging_dataset, bq_location=args.bq_location,
        impersonate_sa=args.impersonate_sa, stage01_outputs=args.stage01_outputs,
        strict=args.strict_bq, dry_run=args.dry_run,
    )
    print(json.dumps(summary, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
