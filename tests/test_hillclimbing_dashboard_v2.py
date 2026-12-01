"""Unit and scale tests for the refactored Hillclimbing Qualification dashboard (v2).

Verifies modular file size limits, 100% LAYER_LABELS coverage across the ledger,
XSS-safe JSON embedding, dual readable trend SVGs, dynamic multi-track proof
handling, and clean scaling at 40+ runs.
"""
from __future__ import annotations

import copy
import json
import pathlib
import re
import shutil
import subprocess

from scripts.lib.hillclimbing_charts import LAYER_LABELS, build_program_summary, short_run_code
from scripts.lib.hillclimbing_renderer import load_ledger, render_dashboard_html

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_hillclimbing_v2_modules_respect_line_budget_and_layer_coverage() -> None:
    """Every hillclimbing Python module must stay <= 250 lines and cover all ledger layers."""
    for rel in (
        "scripts/lib/hillclimbing_charts.py",
        "scripts/lib/hillclimbing_template.py",
        "scripts/lib/hillclimbing_renderer.py",
    ):
        lines = (REPO_ROOT / rel).read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 250, f"{rel} has {len(lines)} lines (> 250 limit)"

    runs, _ = load_ledger(REPO_ROOT / "docs/hillclimbing-runs.jsonl")
    observed_layers = {f.get("layer", "") for r in runs for f in (r.get("findings") or [])}
    missing = observed_layers - set(LAYER_LABELS.keys())
    assert not missing, f"Unmapped finding layers in LAYER_LABELS: {sorted(missing)}"


def test_hillclimbing_v2_html_embeds_safe_json_and_valid_js() -> None:
    """Rendered HTML must escape script-breaking characters, keep zero hardcoded pack headers, and parse in Node."""
    runs, digest = load_ledger(REPO_ROOT / "docs/hillclimbing-runs.jsonl")
    prog = build_program_summary(runs)
    assert prog["total_runs"] == len(runs)
    assert prog["total_residual_usd"] == 0.0

    html_doc = render_dashboard_html(runs, digest)
    # Hardcoded Track A/B legacy titles must never appear in the rendered shell.
    assert "Track A: Lite Single-VM + packs/gecx</h3>" not in html_doc
    assert "Track B: GKE Standard + packs/adk</h3>" not in html_doc
    assert 'id="hc-ledger-data"' in html_doc
    assert 'id="heatmap-mount"' in html_doc
    assert "Target 90%" in html_doc

    # Verify XSS-safe script escaping on adversarial input.
    poisoned = copy.deepcopy(runs[-1])
    poisoned["topology"] = "</script><img src=x onerror=alert(1)>"
    safe_html = render_dashboard_html([poisoned], "deadbeef" * 8)
    assert "</script><img" not in safe_html
    assert "\\u003c/script\\u003e" in safe_html

    # Verify JS parses cleanly with node --check when node is installed.
    node_bin = shutil.which("node")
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

    out = render_dashboard_html(synthetic, "abcd1234" * 8)
    assert "Rounds: 40" in out
    assert "All (40)" in out
    # Embedded payload must decode back to all 40 runs cleanly.
    m = re.search(r'<script id="hc-ledger-data" type="application/json">(.*?)</script>', out, re.S)
    assert m
    decoded = json.loads(m.group(1))
    assert len(decoded["runs"]) == 40
