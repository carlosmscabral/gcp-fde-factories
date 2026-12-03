"""Unit tests for the Phase 2 Agent Quality Benchmark catalog, schema enum binding, and canary (ADR-022)."""
from __future__ import annotations

import pathlib

import pytest
import yaml

from canaries.benchmarks.check_benchmark_catalog import validate_benchmark_catalog
from scripts.lib.hillclimbing_matrix import validate_v2_run
from tests.helpers.paths import REPO_ROOT


@pytest.mark.regression("ADV-M10-L1")
def test_phase2_benchmark_catalog_passes_contract_and_covers_all_packs() -> None:
    """Verifies canaries/benchmarks/tasks.yaml has unique pack tasks and valid targets."""
    assert validate_benchmark_catalog() == []
    cfg = yaml.safe_load((REPO_ROOT / "canaries/benchmarks/tasks.yaml").read_text(encoding="utf-8"))
    packs = [t["pack"] for t in cfg["tasks"]]
    assert len(packs) == 3 and set(packs) == {"generic", "adk", "gecx"}


@pytest.mark.regression("ADV-M10-L1")
def test_phase2_benchmark_enforces_ledger_task_id_zero_rounds_and_pack_suite_match(tmp_path: pathlib.Path) -> None:
    """Locks M10 ledger task_id/verdict_level validation and L1 review_rounds_max=0 / non-mapping guards."""
    sample_v2 = {
        "schema_version": "2",
        "run_id": "Q-2026-12-03-01",
        "date_brt": "2026-12-03",
        "completed_at_brt": "2026-12-03 10:00 BRT",
        "release_tag": "cupim",
        "release_version": "0.8.0",
        "release_display": "cupim (v0.8.0)",
        "scion_version": "v0.4.0-preview.5",
        "tier": "L3_quality_benchmark",
        "topology": "3-project (hub + inf + sbx) Lite VM + HA GKE Standard",
        "suites": {
            "S1": {"status": "NOT_RUN", "reason": "Already FRESH from HC-16 on v0.4.0-preview.5."},
            "S2": {"status": "PASS", "checks": ["remote-smoke", "verdict"]},
            "S3": {"status": "PASS", "checks": ["ces"]},
            "S4": {"status": "PASS", "checks": ["gke"]},
            "S5": {"status": "NOT_RUN", "reason": "Already FRESH from HC-16 on v0.4.0-preview.5."},
            "S6": {"status": "PASS", "checks": ["403"]},
        },
        "evolution_metrics": {
            "cold_start_first_pass_count": 4,
            "cold_start_first_pass_rate_pct": 100.0,
            "executed_suites_count": 4,
            "not_run_suites_count": 2,
            "end_of_round_pass_count": 4,
            "end_of_round_pass_rate_pct": 100.0,
            "manual_friction_count": {"total": 0, "showstoppers": 0, "minor": 0},
            "mock_to_reality_escape_rate": {"count": 0, "pct_of_friction": 0.0, "finding_ids": []},
        },
        "teardown": {"residual_usd": 0.0, "verified": True},
        "quality_metrics": {
            "task_id": "BM-ADK-01",
            "pass_at_1": True,
            "first_pass_verdict_rate_pct": 100.0,
            "review_rounds": 1,
            "wall_clock_min": 8.5,
            "tokens_total": 14200,
            "cost_usd": 0.12,
            "verdict_level": "live-gcp-verified",
        },
    }
    assert validate_v2_run(sample_v2) == []

    # M10: Unregistered task_id and invalid verdict_level must fail closed.
    bad_task = {**sample_v2, "quality_metrics": {**sample_v2["quality_metrics"], "task_id": "BM-ADK-99"}}
    assert any("not registered" in e for e in validate_v2_run(bad_task))
    bad_verdict = {**sample_v2, "quality_metrics": {**sample_v2["quality_metrics"], "verdict_level": "yolo"}}
    assert validate_v2_run(bad_verdict)

    # L1: review_rounds_max=0 must be accepted; mismatched prefix/pack and non-mapping YAML must fail cleanly.
    zero_rounds_cfg = yaml.safe_load((REPO_ROOT / "canaries/benchmarks/tasks.yaml").read_text(encoding="utf-8"))
    zero_rounds_cfg["targets"]["review_rounds_max"] = 0
    zero_path = tmp_path / "zero_rounds.yaml"
    zero_path.write_text(yaml.safe_dump(zero_rounds_cfg, sort_keys=False), encoding="utf-8")
    assert validate_benchmark_catalog(zero_path) == []

    mismatch_cfg = yaml.safe_load((REPO_ROOT / "canaries/benchmarks/tasks.yaml").read_text(encoding="utf-8"))
    mismatch_cfg["tasks"][0]["task_id"] = "BM-ADK-09"
    mismatch_cfg["tasks"][0]["suite"] = "S3"
    mismatch_cfg["tasks"][0]["max_wall_clock_min"] = -1
    mm_path = tmp_path / "mismatch.yaml"
    mm_path.write_text(yaml.safe_dump(mismatch_cfg, sort_keys=False), encoding="utf-8")
    mm_errs = validate_benchmark_catalog(mm_path)
    assert any("does not match pack" in e for e in mm_errs)
    assert any("must map to suite" in e for e in mm_errs)
    assert any("max_wall_clock_min" in e for e in mm_errs)

    not_map = tmp_path / "list.yaml"
    not_map.write_text("- not-a-mapping\n", encoding="utf-8")
    assert any("YAML mapping" in e for e in validate_benchmark_catalog(not_map))
