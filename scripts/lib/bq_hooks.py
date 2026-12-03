"""Entrypoint export hooks connecting `bq_export.py`, `kaizen_collect.py`, and `verify-verdict.py` to BigQuery.

Keeps CLI composition roots thin (`<= 150` lines) while resolving repository slug, pack name,
Stage 01 outputs, and non-blocking BigQuery batch-load-and-MERGE ingestion cleanly (ADR-024).
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
from typing import Any

import yaml

from scripts.lib.bq_normalizers import (
    normalize_kaizen_proposal_rows,
    normalize_pr_verdict_row,
    normalize_unit_economics_rows,
    parse_eval_report,
    parse_junit_xml,
)
from scripts.lib.bq_schema import (
    TABLE_EVAL_CASES,
    TABLE_KAIZEN_PROPOSALS,
    TABLE_PR_VERDICTS,
    TABLE_UNIT_ECONOMICS,
)
from scripts.lib.bq_sink import BqHttpFn, default_bq_http, export_tables_safely, resolve_bq_target
from scripts.lib.kaizen_verifier import load_proposals
from scripts.lib.onboard_tier_a import read_git_origin_url
from scripts.lib.prereqs_tfvars import parse_github_slug


def infer_repo_slug(explicit: str, repo_dir: pathlib.Path | None) -> str:
    """Resolves `owner/repo` from explicit flag, GITHUB_REPOSITORY env, or local git origin URL."""
    if explicit.strip():
        return explicit.strip()
    env_repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if env_repo:
        return env_repo
    if repo_dir is not None and repo_dir.is_dir():
        parsed = parse_github_slug(read_git_origin_url(repo_dir.resolve()))
        return parsed or repo_dir.resolve().name
    return "unknown/repo"


def infer_repo_pack(explicit: str, repo_dir: pathlib.Path | None) -> str:
    """Resolves the active Factory Pack from explicit flag or `.factory/` configuration."""
    if explicit.strip():
        return explicit.strip()
    if repo_dir is not None and repo_dir.is_dir():
        for rel in (".factory/factory.yaml", ".factory/hub-project.yaml"):
            cfg = repo_dir / rel
            if cfg.is_file():
                try:
                    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and str(data.get("pack") or "") in ("gecx", "adk", "generic"):
                        return str(data["pack"])
                except (OSError, yaml.YAMLError):
                    pass
    return "generic"


def export_artifacts_to_bq(
    *,
    snapshot_path: pathlib.Path | None = None,
    proposals_path: pathlib.Path | None = None,
    verdict_path: pathlib.Path | None = None,
    junit_xmls: list[pathlib.Path] | None = None,
    eval_reports: list[pathlib.Path] | None = None,
    repo_slug: str = "",
    pack: str = "generic",
    inference_project: str = "",
    pr_number: int | None = None,
    commit_sha: str = "",
    evals_sha256: str = "",
    gate_layer: str = "L1",
    test_kind: str = "unit",
    run_attempt: int | None = None,
    wall_clock_sec: int | None = None,
    first_pass: bool | None = None,
    bq_project: str = "",
    bq_dataset: str = "",
    bq_staging_dataset: str = "",
    bq_location: str = "",
    impersonate_sa: str = "",
    stage01_outputs: pathlib.Path | None = None,
    strict: bool = False,
    dry_run: bool = False,
    http_fn: BqHttpFn = default_bq_http,
) -> tuple[int, dict[str, Any]]:
    """Normalizes selected local factory artifacts and exports them to BigQuery (DRY orchestration)."""
    target = resolve_bq_target(
        project_id=bq_project, dataset_id=bq_dataset, staging_dataset_id=bq_staging_dataset,
        location=bq_location, writer_sa=impersonate_sa, stage01_outputs_path=stage01_outputs,
    )
    resolved_slug = infer_repo_slug(repo_slug, (verdict_path or snapshot_path).parent if (verdict_path or snapshot_path) else None)
    table_rows: dict[str, list[dict[str, Any]]] = {
        TABLE_UNIT_ECONOMICS: [], TABLE_PR_VERDICTS: [],
        TABLE_EVAL_CASES: [], TABLE_KAIZEN_PROPOSALS: [],
    }
    pr_num, c_sha, e_sha, eff_pack = pr_number, commit_sha.strip(), evals_sha256.strip(), pack or "generic"
    snap_verifications: list[dict[str, Any]] | None = None
    snap_collected: str | None = None

    try:
        if snapshot_path is not None:
            snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
            snap_collected = str(snap.get("collected_at_utc") or "") or None
            snap_verifications = snap.get("proposal_verifications") if isinstance(snap.get("proposal_verifications"), list) else None
            hub_pid = target.get("project_id") or str(snap.get("hub_project_id") or "local-hub")
            table_rows[TABLE_UNIT_ECONOMICS].extend(
                normalize_unit_economics_rows(snap, hub_project_id=hub_pid, inference_project_id=inference_project, repo_slug=resolved_slug, pack=eff_pack)
            )
        if verdict_path is not None:
            verdict = json.loads(verdict_path.read_text(encoding="utf-8"))
            eff_pack = str(verdict.get("pack") or eff_pack)
            pr_num = pr_num if pr_num is not None else int(verdict["pr_number"])
            c_sha = c_sha or str(verdict["commit_sha"])
            e_sha = e_sha or str(verdict.get("evals_tree_sha256") or "")
            table_rows[TABLE_PR_VERDICTS].append(
                normalize_pr_verdict_row(verdict, repo_slug=resolved_slug, default_pack=eff_pack, wall_clock_sec=wall_clock_sec, first_pass=first_pass)
            )
        if proposals_path is not None:
            props, prop_errs = load_proposals(proposals_path)
            for err in prop_errs:
                print(f"BQ EXPORT WARNING: {err}", file=sys.stderr)
            table_rows[TABLE_KAIZEN_PROPOSALS].extend(
                normalize_kaizen_proposal_rows(props, snap_verifications, repo_slug=resolved_slug, verified_at_utc=snap_collected)
            )
        for xml_path in junit_xmls or ():
            if pr_num is None or not c_sha:
                raise ValueError("--junit-xml requires --verdict or explicit --pr-number and --commit-sha.")
            table_rows[TABLE_EVAL_CASES].extend(
                parse_junit_xml(xml_path, repo_slug=resolved_slug, pack=eff_pack, pr_number=pr_num, commit_sha=c_sha, evals_tree_sha256=e_sha or None, gate_layer=gate_layer, test_kind=test_kind, run_attempt=run_attempt)
            )
        for rep_path in eval_reports or ():
            if pr_num is None or not c_sha:
                raise ValueError("--eval-report requires --verdict or explicit --pr-number and --commit-sha.")
            table_rows[TABLE_EVAL_CASES].extend(
                parse_eval_report(rep_path, repo_slug=resolved_slug, pack=eff_pack, pr_number=pr_num, commit_sha=c_sha, evals_tree_sha256=e_sha or None, gate_layer="L2", run_attempt=run_attempt)
            )
    except Exception as exc:
        print(f"BQ EXPORT ERROR: {exc}", file=sys.stderr)
        return (1 if strict else 0), {"ok": False, "errors": [str(exc)], "results": []}

    return export_tables_safely(table_rows, target=target, strict=strict, dry_run=dry_run, http_fn=http_fn)


def export_kaizen_snapshot_to_bq(
    snapshot: dict[str, Any],
    *,
    repo_dir: pathlib.Path | None = None,
    proposals_path: pathlib.Path | None = None,
    repo_slug: str = "",
    pack: str = "",
    inference_project: str = "",
    bq_project: str = "",
    bq_dataset: str = "",
    bq_staging_dataset: str = "",
    bq_location: str = "",
    impersonate_sa: str = "",
    stage01_outputs: pathlib.Path | None = None,
    strict: bool = False,
    dry_run: bool = False,
    http_fn: BqHttpFn = default_bq_http,
) -> tuple[int, dict[str, Any]]:
    """Exports unit economics and Kaizen proposal lifecycle rows from a collected snapshot."""
    target = resolve_bq_target(
        project_id=bq_project, dataset_id=bq_dataset, staging_dataset_id=bq_staging_dataset,
        location=bq_location, writer_sa=impersonate_sa, stage01_outputs_path=stage01_outputs,
    )
    resolved_slug = infer_repo_slug(repo_slug, repo_dir)
    resolved_pack = infer_repo_pack(pack, repo_dir)
    hub_pid = target.get("project_id") or str(snapshot.get("hub_project_id") or "local-hub")
    table_rows: dict[str, list[dict[str, Any]]] = {TABLE_UNIT_ECONOMICS: [], TABLE_KAIZEN_PROPOSALS: []}
    try:
        table_rows[TABLE_UNIT_ECONOMICS] = normalize_unit_economics_rows(
            snapshot, hub_project_id=hub_pid, inference_project_id=inference_project,
            repo_slug=resolved_slug, pack=resolved_pack,
        )
        prop_file = proposals_path or ((repo_dir / ".factory" / "kaizen" / "proposals.jsonl") if repo_dir else None)
        if prop_file and prop_file.is_file():
            props, errs = load_proposals(prop_file)
            for err in errs:
                print(f"BQ EXPORT WARNING: {err}", file=sys.stderr)
            verifications = snapshot.get("proposal_verifications") if isinstance(snapshot.get("proposal_verifications"), list) else None
            table_rows[TABLE_KAIZEN_PROPOSALS] = normalize_kaizen_proposal_rows(
                props, verifications, repo_slug=resolved_slug,
                verified_at_utc=str(snapshot.get("collected_at_utc") or "") or None,
            )
    except Exception as exc:
        print(f"BQ EXPORT WARNING: snapshot normalization failed: {exc}", file=sys.stderr)
        return (1 if strict else 0), {"ok": False, "errors": [str(exc)], "results": []}
    return export_tables_safely(table_rows, target=target, strict=strict, dry_run=dry_run, http_fn=http_fn)


def export_verdict_to_bq(
    verdict_path: pathlib.Path,
    *,
    repo_slug: str = "",
    pack: str = "",
    bq_project: str = "",
    bq_dataset: str = "",
    bq_staging_dataset: str = "",
    bq_location: str = "",
    impersonate_sa: str = "",
    stage01_outputs: pathlib.Path | None = None,
    junit_xmls: list[pathlib.Path] | None = None,
    eval_reports: list[pathlib.Path] | None = None,
    run_attempt: int | None = None,
    wall_clock_sec: int | None = None,
    first_pass: bool | None = None,
    strict: bool = False,
    dry_run: bool = False,
    http_fn: BqHttpFn = default_bq_http,
) -> tuple[int, dict[str, Any]]:
    """Exports a verified Contract 5 Verdict plus optional JUnit/eval case reports to BigQuery."""
    return export_artifacts_to_bq(
        verdict_path=verdict_path, junit_xmls=junit_xmls, eval_reports=eval_reports,
        repo_slug=repo_slug, pack=pack or infer_repo_pack("", verdict_path.parent),
        run_attempt=run_attempt, wall_clock_sec=wall_clock_sec, first_pass=first_pass,
        bq_project=bq_project, bq_dataset=bq_dataset, bq_staging_dataset=bq_staging_dataset,
        bq_location=bq_location, impersonate_sa=impersonate_sa, stage01_outputs=stage01_outputs,
        strict=strict, dry_run=dry_run, http_fn=http_fn,
    )
