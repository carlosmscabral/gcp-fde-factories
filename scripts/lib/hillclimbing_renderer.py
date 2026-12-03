"""Deterministic renderer from docs/hillclimbing-runs.jsonl to single-file HTML.

Reads the append-only qualification ledger and assembles a scalable, offline-safe
dashboard with program-level rollups, dual SVG trend charts, release-grouped
navigation, a compact sticky-column core_v1 heatmap, and JSON-hydrated run panels.
"""
from __future__ import annotations

import json
import pathlib
from typing import Any

from scripts.lib.hillclimbing_charts import (
    CORE_GATE_ORDER,
    LAYER_LABELS,
    RELEASE_DISPLAY_LABELS,
    build_program_summary,
    esc,
    release_group_key,
    render_trend_first_pass_svg,
    render_trend_friction_svg,
    short_run_code,
)
from scripts.lib.hillclimbing_matrix import (
    PERMANENT_SUITES,
    compute_coverage_freshness,
    extract_run_suites,
    load_ledger,
    read_current_scion_pin,
)
from scripts.lib.hillclimbing_template import load_dashboard_css, load_dashboard_js


def _render_release_chips(runs: list[dict[str, Any]]) -> str:
    """Builds compact release-family filter chips ordered newest-first after All."""
    counts: dict[str, int] = {}
    order: list[str] = []
    for run in runs:
        key = release_group_key(run)
        if key not in counts:
            order.append(key)
        counts[key] = counts.get(key, 0) + 1
    chips = [
        f'<button class="chip-btn rel-chip active" data-rel="all" '
        f'onclick="setReleaseFilter(\'all\')">All ({len(runs)})</button>'
    ]
    for key in reversed(order):
        label = RELEASE_DISPLAY_LABELS.get(key, key)
        chips.append(
            f'<button class="chip-btn rel-chip" data-rel="{esc(key)}" '
            f'onclick="setReleaseFilter(\'{esc(key)}\')">{esc(label)} ({counts[key]})</button>'
        )
    return "".join(chips)


def _safe_inline_json(payload: dict[str, Any]) -> str:
    """Serializes JSON safely for embedding inside an HTML script tag."""
    return (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )


def render_dashboard_html(runs: list[dict[str, Any]], ledger_sha256: str) -> str:
    """Renders the complete self-contained Hillclimbing HTML dashboard from ledger runs."""
    latest = runs[-1]
    prog = build_program_summary(runs)
    fp_delta = prog["latest_fp_pct"] - prog["baseline_fp_pct"]
    fp_sign = "+" if fp_delta >= 0 else ""
    residual_txt = f"${prog['total_residual_usd']:.0f}"
    current_scion = read_current_scion_pin()
    freshness_matrix = compute_coverage_freshness(runs, current_scion)
    run_suites = {r["run_id"]: extract_run_suites(r) for r in runs}

    embedded_payload = {
        "runs": runs,
        "core_gate_order": CORE_GATE_ORDER,
        "layer_labels": LAYER_LABELS,
        "release_labels": RELEASE_DISPLAY_LABELS,
        "current_scion_version": current_scion,
        "permanent_suites": PERMANENT_SUITES,
        "freshness_matrix": freshness_matrix,
        "run_suites": run_suites,
    }

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>gcp-fde-factories — Hillclimbing Qualification Tracker</title>
<style>{load_dashboard_css()}</style>
</head>
<body>
<div class="wrap">
  <header class="card hero">
    <div class="hero-head">
      <div>
        <h1>gcp-fde-factories — Hillclimbing Qualification Tracker</h1>
        <p class="sub">Single-source-of-truth progression dashboard generated deterministically from <span class="mono">docs/hillclimbing-runs.jsonl</span>. Same HTML artifact committed in git and synced to Artifacts Service with zero drift.</p>
      </div>
      <div class="meta-pills">
        <span class="pill info">Rounds: {prog['total_runs']}</span>
        <span class="pill pass">Latest: {esc(latest['release_display'])} ({esc(latest['release_version'])})</span>
        <span class="pill purple">Updated: {esc(latest['completed_at_brt'])}</span>
      </div>
    </div>

    <div class="summary-strip">
      <div class="stat-mini">
        <div class="lbl">Cold-Start First-Pass</div>
        <div class="val">{prog['latest_fp_pct']:.1f}%</div>
        <div class="hint">{fp_sign}{fp_delta:.1f} pp vs {esc(short_run_code(runs[0]['run_id']))} ({prog['baseline_fp_pct']:.1f}%)</div>
      </div>
      <div class="stat-mini">
        <div class="lbl">Latest End-of-Round</div>
        <div class="val">{prog['latest_end_pass']}/{prog['latest_gate_count']} PASS</div>
        <div class="hint">{"S1-S6 Tiered Matrix" if str(latest.get("schema_version") or "") == "2" else "Immutable core_v1 baseline"}</div>
      </div>
      <div class="stat-mini">
        <div class="lbl">Live Escapes Locked</div>
        <div class="val">{prog['total_escapes']}</div>
        <div class="hint">{prog['total_fixed']}/{prog['total_findings']} findings fixed across {prog['total_runs']} runs</div>
      </div>
      <div class="stat-mini">
        <div class="lbl">Showstoppers / Round</div>
        <div class="val">{prog['baseline_showstoppers']} &rarr; {prog['latest_showstoppers']}</div>
        <div class="hint">Baseline to {esc(short_run_code(latest['run_id']))}</div>
      </div>
      <div class="stat-mini">
        <div class="lbl">Cumulative Residual Cost</div>
        <div class="val">{esc(residual_txt)}</div>
        <div class="hint">100% ephemeral project teardown</div>
      </div>
    </div>

    <div class="nav-bar">
      <div class="rel-chips">{_render_release_chips(runs)}</div>
      <div class="run-controls">
        <button id="btn-prev" class="step-btn" onclick="stepRun(-1)" title="Previous run (Left arrow)">&larr;</button>
        <select id="run-select" class="run-select" aria-label="Select qualification run" onchange="selectRun(this.value)"></select>
        <button id="btn-next" class="step-btn" onclick="stepRun(1)" title="Next run (Right arrow)">&rarr;</button>
      </div>
    </div>
    <div id="run-rail" class="rail-wrap" aria-label="Run timeline rail"></div>
  </header>

  <div class="grid grid-2">
    <div class="card">
      <div class="chart-head">
        <h2>Cold-Start First-Pass Trend</h2>
        <div class="legend">
          <span><i style="background:#1a73e8"></i>First-Pass %</span>
          <span><i style="background:#137333"></i>90% Target</span>
        </div>
      </div>
      <p class="sub" style="margin-bottom:8px;">Click any point to inspect that round. Dashed verticals mark new release cuts.</p>
      <div class="svg-box">{render_trend_first_pass_svg(runs)}</div>
    </div>
    <div class="card">
      <div class="chart-head">
        <h2>Manual Friction Trend (Showstoppers vs Minor)</h2>
        <div class="legend">
          <span><i style="background:#c5221f"></i>Showstoppers</span>
          <span><i style="background:#e37400"></i>Minor</span>
        </div>
      </div>
      <p class="sub" style="margin-bottom:8px;">Empirical live-GCP friction per campaign. Click any bar to inspect findings.</p>
      <div class="svg-box">{render_trend_friction_svg(runs)}</div>
    </div>
  </div>

  <section class="card" id="freshness-panel">
    <h2>Capability Suite Freshness Matrix (S1&ndash;S6)</h2>
    <p class="sub" style="margin-bottom:10px;">Live qualification currency against pinned Scion <span class="mono">{esc(current_scion)}</span> (stale when verified on an older pin or &gt; 3 rounds behind).</p>
    <div id="freshness-mount"></div>
  </section>

  <section id="run-detail-mount" aria-live="polite">
    <noscript><div class="card"><p class="sub">Enable JavaScript to inspect interactive per-run findings, proofs, and heatmap drill-downs for {esc(latest['run_id'])}.</p></div></noscript>
  </section>

  <div class="card">
    <div class="toolbar-row">
      <div>
        <h2 style="margin-bottom:4px;">Immutable <span class="mono">core_v1</span> Heatmap (18 Gates, Levels 0-5)</h2>
        <p class="sub">Click any run column or cell to jump to that round. Hover for exact Cold/Final status and finding IDs.</p>
      </div>
      <div class="filter-bar">
        <button class="chip-btn win-btn" data-win="latest8" onclick="setMatrixWindow('latest8')">Latest 8</button>
        <button class="chip-btn win-btn" data-win="release" onclick="setMatrixWindow('release')">Active Release</button>
        <button class="chip-btn win-btn" data-win="all" onclick="setMatrixWindow('all')">All ({len(runs)})</button>
      </div>
    </div>
    <div class="legend" style="margin-bottom:10px;">
      <span><i style="background:var(--pass-bg);border:1px solid var(--pass)"></i>&#10003; Cold PASS</span>
      <span><i style="background:var(--warn-bg);border:1px solid var(--warn)"></i>&#9680; Cold Friction &rarr; Final PASS</span>
      <span><i style="background:var(--purple-bg);border:1px solid var(--purple)"></i>&#9651; Partial</span>
      <span><i style="background:var(--fail-bg);border:1px solid var(--fail)"></i>! Fail</span>
    </div>
    <div id="heatmap-mount"></div>
  </div>

  <footer class="sync">
    <span>Regenerate: <span class="mono">python3 scripts/render-hillclimbing-report.py</span></span>
    <span>Ledger SHA-256: <span class="mono">{ledger_sha256[:16]}</span></span>
    <span>Clean-Room Verified: zero private project IDs, billing IDs, or personal domains</span>
  </footer>
</div>
<script id="hc-ledger-data" type="application/json">{_safe_inline_json(embedded_payload)}</script>
<script>{load_dashboard_js()}</script>
</body>
</html>
"""


__all__ = ["CORE_GATE_ORDER", "LAYER_LABELS", "load_ledger", "render_dashboard_html"]
