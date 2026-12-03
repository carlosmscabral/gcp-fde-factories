#!/usr/bin/env python3
"""Thin CLI composition root for the 0-token Kaizen telemetry collector (v0.4.0, ADR-024).

Packaged into /opt/gcp-fde/kaizen_collect.py inside core-gcp-fde/images/base.Dockerfile.
Delegates telemetry collection to scripts/lib/kaizen_collector.py and optional BigQuery export
to scripts/lib/bq_hooks.py without blocking local snapshot writes.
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

from scripts.lib.kaizen_collector import build_kaizen_snapshot, write_validated_snapshot  # noqa: E402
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
    """Parses CLI arguments for the Kaizen snapshot collector and optional BigQuery export."""
    p = argparse.ArgumentParser(description="Collect 0-token factory telemetry for Kaizen analysis.")
    p.add_argument("--hub-url", default=os.environ.get("SCION_HUB_ENDPOINT", ""))
    p.add_argument("--project-id", default=os.environ.get("SCION_PROJECT_ID", ""))
    p.add_argument("--repo", type=pathlib.Path, default=pathlib.Path("."))
    p.add_argument("--scratchpad", type=pathlib.Path, default=pathlib.Path("/scion-volumes/scratchpad"))
    p.add_argument("--verdicts-dir", type=pathlib.Path, default=None)
    p.add_argument("--workarounds", type=pathlib.Path, default=None)
    p.add_argument("--proposals", type=pathlib.Path, default=None)
    p.add_argument("--history-dir", type=pathlib.Path, default=None)
    p.add_argument("--no-history", action="store_true", help="Disable dated snapshot archiving.")
    p.add_argument("--toolchain-manifest", type=pathlib.Path, default=None)
    p.add_argument("--usage-since", default="7d", help="Lookback window for `scion usage` queries.")
    p.add_argument("--pricing-file", type=pathlib.Path, default=None, help="Optional YAML public list-price rate card.")
    p.add_argument("--time-zone", default="America/Sao_Paulo")
    p.add_argument("--skip-drift", action="store_true")
    p.add_argument("--enable-gcp-obs", action="store_true")
    p.add_argument("--inference-project", default=os.environ.get("GOOGLE_CLOUD_PROJECT", ""))
    p.add_argument("--sandbox-project", default=os.environ.get("SANDBOX_PROJECT_ID", ""))
    p.add_argument("--gcp-obs-window-hours", type=int, default=24)
    p.add_argument("--gcp-obs-json", type=pathlib.Path, default=None)
    p.add_argument("--export-bq", action="store_true", help="Optionally export sanitized rows to BigQuery (ADR-024).")
    p.add_argument("--strict-bq", action="store_true", help="Fail non-zero if --export-bq encounters an error.")
    p.add_argument("--bq-project", default="", help="Hub GCP project hosting the BigQuery dataset.")
    p.add_argument("--bq-dataset", default="", help="BigQuery dataset ID or project.dataset.")
    p.add_argument("--bq-staging-dataset", default="", help="Optional staging dataset ID (defaults to <dataset>_staging).")
    p.add_argument("--bq-location", default="", help="BigQuery dataset location.")
    p.add_argument("--impersonate-sa", default="", help="Optional analytics_writer SA email to impersonate (operator-only).")
    p.add_argument("--stage01-outputs", type=pathlib.Path, default=None, help="Optional stage01-outputs.json path.")
    p.add_argument("--repo-slug", default="", help="Override repository slug (owner/repo) for BigQuery export.")
    p.add_argument("--pack", default="", help="Override pack name (gecx, adk, generic) for BigQuery export.")
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--schema", type=pathlib.Path, default=REPO_ROOT / "schemas" / "kaizen-snapshot.schema.json")
    return p.parse_args(argv)


def _load_gcp_obs_payload(obs_path: pathlib.Path | None) -> tuple[dict[str, object] | None, str | None]:
    """Reads an optional pre-fetched Cloud Monitoring/Logging JSON summary."""
    if obs_path is None:
        return None, None
    try:
        raw = json.loads(obs_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"gcp_observability: unreadable --gcp-obs-json '{obs_path}': {exc}"
    if not isinstance(raw, dict):
        return None, f"gcp_observability: --gcp-obs-json '{obs_path}' must contain a JSON object."
    return raw, None


def main(argv: list[str] | None = None) -> int:
    """Collects telemetry, validates against schema, writes snapshot JSON, and optionally exports to BigQuery."""
    args = parse_args(argv)
    resolved_history = None if args.no_history else (args.history_dir or (args.repo / ".factory" / "kaizen" / "snapshots"))
    obs_payload, obs_err = _load_gcp_obs_payload(args.gcp_obs_json)
    snapshot = build_kaizen_snapshot(
        hub_url=args.hub_url, project_id=args.project_id, auth_headers=resolve_hub_auth_header(),
        repo_dir=args.repo, scratchpad_dir=args.scratchpad, verdicts_dir=args.verdicts_dir,
        workarounds_path=args.workarounds or _default_workarounds(args.repo), proposals_path=args.proposals,
        history_dir=resolved_history, toolchain_manifest=args.toolchain_manifest or _default_toolchain_manifest(),
        include_drift=not args.skip_drift, enable_gcp_obs=bool(args.enable_gcp_obs or args.gcp_obs_json is not None),
        gcp_obs_payload=obs_payload, inference_project=args.inference_project if args.enable_gcp_obs else "",
        sandbox_project=args.sandbox_project if args.enable_gcp_obs else "",
        gcp_obs_window_hours=args.gcp_obs_window_hours, time_zone=args.time_zone,
        usage_since=args.usage_since, pricing_path=args.pricing_file,
    )
    if obs_err:
        snapshot["source_errors"].append(obs_err[:240])
    state_path = (args.proposals.parent / "proposals.state.json") if args.proposals else (args.repo / ".factory" / "kaizen" / "proposals.state.json")
    errors = write_validated_snapshot(
        snapshot, args.out, args.schema, history_dir=resolved_history,
        proposal_state_path=state_path if snapshot.get("proposal_verifications") else None,
    )
    if errors:
        for err in errors:
            print(f"SNAPSHOT SCHEMA ERROR: {err}", file=sys.stderr)
        return 1
    print(f"KAIZEN SNAPSHOT READY: {args.out}")
    if args.export_bq:
        from scripts.lib.bq_hooks import export_kaizen_snapshot_to_bq

        bq_rc, _ = export_kaizen_snapshot_to_bq(
            snapshot, repo_dir=args.repo, proposals_path=args.proposals, repo_slug=args.repo_slug,
            pack=args.pack, inference_project=args.inference_project, bq_project=args.bq_project,
            bq_dataset=args.bq_dataset, bq_staging_dataset=args.bq_staging_dataset, bq_location=args.bq_location,
            impersonate_sa=args.impersonate_sa, stage01_outputs=args.stage01_outputs, strict=args.strict_bq,
        )
        return bq_rc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
