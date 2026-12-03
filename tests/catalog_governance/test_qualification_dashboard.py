"""Tests for the Hillclimbing Qualification ledger, v2 matrix schema, and deterministic HTML dashboard."""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess

import pytest

from scripts.lib.hillclimbing_charts import CORE_GATE_ORDER, LAYER_LABELS, build_program_summary, short_run_code
from scripts.lib.hillclimbing_matrix import (
    HISTORICAL_V1_SUITES,
    compute_coverage_freshness,
    validate_v2_run,
)
from scripts.lib.hillclimbing_renderer import load_ledger, render_dashboard_html
from tests.helpers.paths import REPO_ROOT


def test_hillclimbing_v2_modules_respect_line_budget_and_layer_coverage() -> None:
    """Every hillclimbing Python module must stay <= 250 lines and cover all ledger layers."""
    for rel in (
        "scripts/lib/hillclimbing_charts.py",
        "scripts/lib/hillclimbing_matrix.py",
        "scripts/lib/hillclimbing_template.py",
        "scripts/lib/hillclimbing_renderer.py",
    ):
        lines = (REPO_ROOT / rel).read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 250, f"{rel} has {len(lines)} lines (> 250 limit)"

    runs, _ = load_ledger(REPO_ROOT / "docs/hillclimbing-runs.jsonl")
    observed_layers = {f.get("layer", "") for r in runs for f in (r.get("findings") or [])}
    missing = observed_layers - set(LAYER_LABELS.keys())
    assert not missing, f"Unmapped finding layers in LAYER_LABELS: {sorted(missing)}"


@pytest.mark.regression("HC-01")
def test_hillclimbing_ledger_and_zero_drift_dashboard_sync() -> None:
    """Confirms HC-01 baseline schema, evolution metrics arithmetic, and byte-exact committed HTML sync."""
    ledger_path = REPO_ROOT / "docs/hillclimbing-runs.jsonl"
    html_path = REPO_ROOT / "docs/hillclimbing-dashboard.html"
    runs, digest = load_ledger(ledger_path)

    baseline = runs[0]
    assert baseline["run_id"] == "HC-2026-11-24-01"
    assert baseline["core_v1"]["immutable"] is True
    assert list(baseline["core_v1"]["gates"].keys()) == CORE_GATE_ORDER

    ev = baseline["core_v1"]["evolution_metrics"]
    assert set(ev["manual_friction_count"].keys()) >= {"total", "showstoppers", "minor"}
    assert ev["manual_friction_count"]["total"] == (
        ev["manual_friction_count"]["showstoppers"] + ev["manual_friction_count"]["minor"]
    )
    assert ev["mock_to_reality_escape_rate"]["count"] == len(ev["mock_to_reality_escape_rate"]["finding_ids"])

    v2_gates = baseline["additive_gates"]["v2_cross_project"]["gates"]
    assert set(v2_gates.keys()) == {"M2.4", "M3.3", "M4.4", "M4.5", "M5.4"}

    assert html_path.is_file()
    assert html_path.read_text(encoding="utf-8") == render_dashboard_html(runs, digest)


def test_hillclimbing_v2_html_embeds_safe_json_and_valid_js() -> None:
    """Rendered HTML must escape script-breaking characters, keep zero hardcoded pack headers, and parse in Node."""
    runs, digest = load_ledger(REPO_ROOT / "docs/hillclimbing-runs.jsonl")
    prog = build_program_summary(runs)
    assert prog["total_runs"] == len(runs)
    assert prog["total_residual_usd"] == 0.0

    html_doc = render_dashboard_html(runs, digest)
    assert "Track A: Lite Single-VM + packs/gecx</h3>" not in html_doc
    assert "Track B: GKE Standard + packs/adk</h3>" not in html_doc
    assert 'id="hc-ledger-data"' in html_doc
    assert 'id="heatmap-mount"' in html_doc
    assert "Target 90%" in html_doc

    # Verify XSS-safe escaping: no inline onclick handlers remain and script breakouts are escaped.
    assert "onclick=\"selectRun(" not in html_doc
    poisoned = copy.deepcopy(runs[-1])
    poisoned["topology"] = "</script><img src=x onerror=alert(1)>"
    safe_html = render_dashboard_html([poisoned], "deadbeef" * 8)
    assert "</script><img" not in safe_html
    assert "\\u003c/script\\u003e" in safe_html

    # Verify JS parses cleanly with node --check (mandatory in CI).
    node_bin = shutil.which("node")
    if not node_bin and os.environ.get("CI") == "true":
        pytest.fail("node binary is required in CI to verify inline dashboard JS.")
    if node_bin:
        scripts = re.findall(r"<script>(.*?)</script>", html_doc, re.S)
        assert scripts
        res = subprocess.run([node_bin, "--check"], input=scripts[-1], text=True, capture_output=True, check=False)
        assert res.returncode == 0, res.stderr


def test_hillclimbing_v2_scales_cleanly_to_40_runs() -> None:
    """Dashboard must render cleanly at 40 runs without exploding viewBox ratios or crashing."""
    runs, _ = load_ledger(REPO_ROOT / "docs/hillclimbing-runs.jsonl")
    synthetic = []
    for idx in range(1, 41):
        clone = copy.deepcopy(runs[idx % len(runs)])
        clone["run_id"] = f"HC-2026-12-01-{idx:02d}"
        synthetic.append(clone)
    assert short_run_code("HC-2026-12-01-40") == "HC-40"
    assert short_run_code("Q-2026-12-02-01") == "Q-01"

    out = render_dashboard_html(synthetic, "abcd1234" * 8)
    assert "Rounds: 40" in out
    assert "All (40)" in out
    m = re.search(r'<script id="hc-ledger-data" type="application/json">(.*?)</script>', out, re.S)
    assert m
    decoded = json.loads(m.group(1))
    assert len(decoded["runs"]) == 40


def test_coverage_freshness_matrix_and_ledger_schema_v2(tmp_path) -> None:
    """Verifies S1-S6 freshness across historical v1 and live Q-01 v2 runs, validation rules, and mixed rendering."""
    runs, _ = load_ledger(REPO_ROOT / "docs/hillclimbing-runs.jsonl")
    # Historical v1 baseline (HC-01..HC-16) flags S2/S3/S4 as STALE against v0.4.0-preview.5.
    v1_runs = [r for r in runs if str(r.get("schema_version") or "1") == "1"]
    v1_freshness = {item["id"]: item for item in compute_coverage_freshness(v1_runs, "v0.4.0-preview.5")}
    assert v1_freshness["S1"]["freshness"] == "FRESH"
    assert v1_freshness["S5"]["freshness"] == "FRESH"
    assert v1_freshness["S6"]["freshness"] == "FRESH"
    assert v1_freshness["S2"]["freshness"] == "STALE"
    assert v1_freshness["S3"]["freshness"] == "STALE"
    assert v1_freshness["S4"]["freshness"] == "STALE"

    # Full ledger including Q-2026-12-03-01 (Ledger v2 debut) brings all 6 suites S1-S6 to FRESH.
    freshness = {item["id"]: item for item in compute_coverage_freshness(runs, "v0.4.0-preview.5")}
    for sid in ("S1", "S2", "S3", "S4", "S5", "S6"):
        assert freshness[sid]["freshness"] == "FRESH", f"{sid} expected FRESH, got {freshness[sid]}"

    v2_run = {
        "schema_version": "2",
        "run_id": "Q-2026-12-04-02",
        "date_brt": "2026-12-04",
        "completed_at_brt": "2026-12-04 18:00 BRT",
        "release_tag": "cupim",
        "release_version": "v0.8.0",
        "release_display": "Cupim",
        "scion_version": "v0.4.0-preview.5",
        "tier": "L3_quality_benchmark",
        "topology": "3-project ADK + CES matrix",
        "suites": {
            "S1": {"status": "NOT_RUN", "reason": "Covered by L1 shift-left and HC-16."},
            "S2": {"status": "PASS", "checks": ["adk-deploy", "remote-smoke", "verdict-readback"]},
            "S3": {"status": "PASS", "checks": ["ces-run-session"]},
            "S4": {"status": "NOT_RUN", "reason": "GKE queued for RC freeze."},
            "S5": {"status": "PASS", "checks": ["delta-watcher", "kaizen"]},
            "S6": {"status": "PASS", "checks": ["403-probes"]},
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
            "wall_clock_min": 14.5,
            "tokens_total": 85000,
            "cost_usd": 0.42,
            "verdict_level": "live-gcp-verified",
        },
    }
    assert validate_v2_run(v2_run) == []

    # Verify traceable evidence pointers in HISTORICAL_V1_SUITES resolve in the real JSONL ledger.
    by_id = {r["run_id"]: r for r in runs}
    for rid, suite_ev in HISTORICAL_V1_SUITES.items():
        rec = by_id[rid]
        for path_str in suite_ev.values():
            cur = rec
            for part in path_str.split("."):
                assert isinstance(cur, dict) and part in cur, f"{rid} missing evidence key {path_str}"
                cur = cur[part]

    # NOT_RUN/PARTIAL without reason, placeholder checks, and inconsistent counts MUST fail validation.
    invalid_run = copy.deepcopy(v2_run)
    invalid_run["suites"]["S4"] = {"status": "NOT_RUN"}
    assert validate_v2_run(invalid_run)

    bad_checks = copy.deepcopy(v2_run)
    bad_checks["suites"]["S2"] = {"status": "PASS", "checks": ["x"]}
    assert any("Suite S2" in e for e in validate_v2_run(bad_checks))

    bad_math = copy.deepcopy(v2_run)
    bad_math["evolution_metrics"]["cold_start_first_pass_count"] = 2
    assert any("cold_start_first_pass_rate_pct" in e for e in validate_v2_run(bad_math))

    # PASS followed by FAIL must emit REGRESSED instead of staying FRESH.
    regressed_run = copy.deepcopy(v2_run)
    regressed_run["run_id"] = "Q-2026-12-05-03"
    regressed_run["date_brt"] = "2026-12-05"
    regressed_run["completed_at_brt"] = "2026-12-05 18:00 BRT"
    regressed_run["suites"]["S1"] = {"status": "FAIL", "reason": "Live container smoke regression."}
    regressed_run["evolution_metrics"]["executed_suites_count"] = 5
    regressed_run["evolution_metrics"]["not_run_suites_count"] = 1
    regressed_run["evolution_metrics"]["cold_start_first_pass_count"] = 4
    regressed_run["evolution_metrics"]["cold_start_first_pass_rate_pct"] = 80.0
    regressed_run["evolution_metrics"]["end_of_round_pass_count"] = 4
    regressed_run["evolution_metrics"]["end_of_round_pass_rate_pct"] = 80.0
    reg_matrix = {item["id"]: item for item in compute_coverage_freshness([*runs, regressed_run], "v0.4.0-preview.5")}
    assert reg_matrix["S1"]["freshness"] == "REGRESSED"

    # Mixed v1 + v2 ledger loads cleanly and renders without errors; invalid v2 line fails load_ledger and CLI --check.
    mixed_path = tmp_path / "mixed.jsonl"
    mixed_path.write_text(
        "\n".join(json.dumps(r) for r in [*runs, v2_run]) + "\n",
        encoding="utf-8",
    )
    loaded, digest = load_ledger(mixed_path)
    assert len(loaded) == len(runs) + 1
    mixed_html = render_dashboard_html(loaded, digest)
    assert "Capability Suite Freshness Matrix" in mixed_html
    assert "Q-2026-12-04-02" in mixed_html
    assert "Q-02" in mixed_html

    bad_ledger = tmp_path / "bad_v2.jsonl"
    bad_entry = copy.deepcopy(v2_run)
    bad_entry["run_id"] = "Q-2026-12-04-02');alert(1);//"
    bad_ledger.write_text(json.dumps(bad_entry) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid run_id"):
        load_ledger(bad_ledger)
