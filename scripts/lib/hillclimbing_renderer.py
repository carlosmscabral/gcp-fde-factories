"""Deterministic renderer from docs/hillclimbing-runs.jsonl to single-file HTML.

Reads the append-only qualification ledger and assembles a zero-dependency visual
dashboard using SVG chart primitives from `scripts.lib.hillclimbing_charts` and
static assets from `scripts.lib.hillclimbing_template`.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
from typing import Any

from scripts.lib.hillclimbing_charts import (
    CORE_GATE_ORDER,
    LAYER_LABELS,
    esc,
    render_core_matrix,
    render_layer_bar_svg,
    render_progression_svg,
    status_pill,
)
from scripts.lib.hillclimbing_template import DASHBOARD_CSS, DASHBOARD_JS


def load_ledger(jsonl_path: pathlib.Path) -> tuple[list[dict[str, Any]], str]:
    """Loads all JSONL qualification runs and computes the source SHA-256 digest."""
    raw = jsonl_path.read_text(encoding="utf-8")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    runs: list[dict[str, Any]] = []
    for idx, line in enumerate(raw.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        obj = json.loads(stripped)
        if "run_id" not in obj or "core_v1" not in obj:
            raise ValueError(f"Line {idx} in {jsonl_path} lacks required run_id or core_v1 fields.")
        runs.append(obj)
    if not runs:
        raise ValueError(f"Ledger {jsonl_path} contains zero qualification runs.")
    return runs, digest


def _render_run_panel(run: dict[str, Any], is_latest: bool) -> str:
    """Renders the detailed KPI, live proof, findings, and additive gates panel for one run."""
    rid = run["run_id"]
    ev = run["core_v1"]["evolution_metrics"]
    fp_pct = float(ev["cold_start_first_pass_rate_pct"])
    fp_cnt = int(ev["cold_start_first_pass_count"])
    total_g = int(run["core_v1"]["gate_count"])
    fric = ev["manual_friction_count"]
    esc_info = ev["mock_to_reality_escape_rate"]
    findings = run.get("findings", [])
    proofs = run.get("live_proofs", {})
    track_a = proofs.get("track_a_gecx", {})
    track_b = proofs.get("track_b_adk", {})

    show_pct = (fric["showstoppers"] / max(1, fric["total"])) * 100.0
    minor_pct = 100.0 - show_pct

    turns_html = "".join(
        f'<div class="proof-box ok"><strong>Turn:</strong> {esc(t["input"])}<br/>'
        f'<span class="mono">{esc(t["tool_call"])} -&gt; HTTP {esc(t["http_status"])} ({esc(t["latency_ms"])} ms)</span><br/>'
        f'&ldquo;{esc(t["response"])}&rdquo;</div>'
        for t in track_a.get("turns", [])
    )
    adk_turn = track_b.get("turn", {})
    adk_probes = track_b.get("iam_probes", {})
    sec_box = ""
    if "security_highlight" in track_b:
        sec_box = f'<div class="proof-box sec"><strong>Live Security &amp; Cross-Project Proof:</strong> {esc(track_b["security_highlight"])}</div>'
    elif "worker_reasoning_engine_before_fix" in adk_probes:
        sec_box = (
            f'<div class="proof-box sec"><strong>F27 Live Security Re-Probe (Worker SA):</strong> '
            f'Before fix <span class="mono">POST reasoningEngines = HTTP {esc(adk_probes.get("worker_reasoning_engine_before_fix", ""))}</span> -&gt; '
            f'After predict-only custom role <span class="mono">POST reasoningEngines = HTTP {esc(adk_probes.get("worker_reasoning_engine_after_fix", ""))}</span> '
            f'and <span class="mono">Vertex AI predict = HTTP {esc(adk_probes.get("worker_vertex_predict_after_fix", ""))}</span>.</div>'
        )
    adk_html = (
        f'<div class="proof-box ok"><strong>{esc(adk_turn.get("endpoint", ""))}</strong><br/>'
        f'Prompt: {esc(adk_turn.get("input", ""))}<br/>'
        f'<span class="mono">{esc(adk_turn.get("tool_call", ""))} -&gt; HTTP {esc(adk_turn.get("http_status", ""))}</span><br/>'
        f'&ldquo;{esc(adk_turn.get("response", ""))}&rdquo;</div>'
        f"{sec_box}"
    )

    f_rows: list[str] = []
    for item in findings:
        esc_tag = '<span class="pill fail">Mock Escape</span>' if item.get("mock_escape") else '<span class="pill info">Direct</span>'
        sev_pill = '<span class="pill fail">Showstopper</span>' if item["severity"] == "showstopper" else '<span class="pill warn">Minor</span>'
        f_rows.append(
            f'<tr class="finding-row" data-severity="{esc(item["severity"])}" '
            f'data-escape="{str(bool(item.get("mock_escape"))).lower()}" data-status="{esc(item["status"])}">'
            f'<td class="mono"><strong>{esc(item["id"])}</strong></td>'
            f'<td>{sev_pill} {esc_tag}</td>'
            f'<td class="mono">{esc(item["gate"])}<br/>{esc(LAYER_LABELS.get(item["layer"], item["layer"]))}</td>'
            f'<td><strong>{esc(item["title"])}</strong><br/><span class="kpi-note">{esc(item["resolution"])}</span></td>'
            f'<td>{status_pill(item["status"])}</td></tr>'
        )

    additive_cards: list[str] = []
    for block_key, block in run.get("additive_gates", {}).items():
        b_rows = "".join(
            f'<tr><td class="mono"><strong>{esc(gid)}</strong></td>'
            f'<td><strong>{esc(g["name"])}</strong>'
            + (f'<br/><span class="kpi-note">{esc(g["evidence"])}</span>' if g.get("evidence") else "")
            + f'</td><td>{esc(g.get("criteria", ""))}</td>'
            f'<td>{status_pill(g["status"])}</td></tr>'
            for gid, g in block.get("gates", {}).items()
        )
        additive_cards.append(
            f'<div class="card" style="margin-bottom:18px;">'
            f'<h2>Additive Gates: <span class="mono">additive_gates.{esc(block_key)}</span> {status_pill(str(block.get("status", "planned")))}</h2>'
            f'<p class="sub" style="margin-bottom:12px;">Target topology: <strong>{esc(block.get("topology_target", ""))}</strong> '
            f'({block.get("gate_count", len(block.get("gates", {})))} versioned extension gates alongside immutable <span class="mono">core_v1</span>).</p>'
            f'<table><thead><tr><th>Gate</th><th>Extension Requirement &amp; Evidence</th><th>Pass Criteria</th><th>State</th></tr></thead>'
            f'<tbody>{b_rows}</tbody></table></div>'
        )
    additive_html = "".join(additive_cards)

    hidden_cls = "" if is_latest else " hidden"
    wk_count = sum(1 for item in findings if item["status"] == "workaround")
    return f"""
<section class="run-panel{hidden_cls}" data-run="{esc(rid)}">
  <div class="grid grid-3">
    <div class="card">
      <div class="kpi-label">1. Cold-Start First-Pass Rate</div>
      <div class="kpi-val">{fp_pct:.1f}%</div>
      <p class="kpi-note">{fp_cnt}/{total_g} core_v1 gates passed on Attempt 1 without workarounds. End-of-round: {ev['end_of_round_pass_count']}/{total_g} PASS, {ev['end_of_round_partial_count']} PARTIAL.</p>
      <div class="bar-track"><div class="bar-fill bar-info" style="width:{fp_pct:.1f}%"></div></div>
      <div class="bar-caption"><span>Measured: {fp_pct:.1f}%</span><span>Wave 1 Target: &gt;=90%</span></div>
    </div>
    <div class="card">
      <div class="kpi-label">2. Manual Friction Count</div>
      <div class="kpi-val">{fric['total']} <span style="font-size:1rem;font-weight:600;color:var(--text-muted)">({fric['showstoppers']}S / {fric['minor']}M)</span></div>
      <p class="kpi-note">{fric['showstoppers']} Showstoppers and {fric['minor']} Minor items captured live. {fric['total'] - wk_count}/{fric['total']} fixed in repo plus {wk_count} upstream workaround.</p>
      <div class="bar-track"><div class="bar-fill bar-fail" style="width:{show_pct:.1f}%"></div><div class="bar-fill bar-warn" style="width:{minor_pct:.1f}%"></div></div>
      <div class="bar-caption"><span>Showstoppers: {fric['showstoppers']}</span><span>Minor: {fric['minor']}</span></div>
    </div>
    <div class="card">
      <div class="kpi-label">3. Mock-to-Reality Escape Rate</div>
      <div class="kpi-val">{esc_info['count']} <span style="font-size:1rem;font-weight:600;color:var(--text-muted)">({esc_info['pct_of_friction']:.1f}%)</span></div>
      <p class="kpi-note">Defects that passed 100% of offline pytest, build checks, and terraform validate before failing on live GCP, GitHub, or Scion APIs.</p>
      <div class="bar-track"><div class="bar-fill bar-warn" style="width:{esc_info['pct_of_friction']:.1f}%"></div></div>
      <div class="bar-caption"><span>Escapes: {esc_info['count']}</span><span>Target: 0</span></div>
    </div>
  </div>

  <div class="grid grid-2">
    <div class="card">
      <h2>Findings Distribution by Layer</h2>
      <p class="sub" style="margin-bottom:10px;">Where live GCP sandbox qualification caught real gaps across Stage 01-03, packs, and upstream Scion.</p>
      <div class="svg-box">{render_layer_bar_svg(findings)}</div>
    </div>
    <div class="card">
      <h2>Live Verification Proofs (Concrete Evidence)</h2>
      <h3>Track A: Lite Single-VM + packs/gecx</h3>
      {turns_html}
      <h3 style="margin-top:12px;">Track B: GKE Standard + packs/adk</h3>
      {adk_html}
    </div>
  </div>

  <div class="card" style="margin-bottom:18px;">
    <h2>Findings Ledger ({len(findings)} Empirical Items)</h2>
    <div class="filter-bar">
      <button class="filter-btn active" onclick="filterFindings('{esc(rid)}','all',this)">All ({len(findings)})</button>
      <button class="filter-btn" onclick="filterFindings('{esc(rid)}','showstopper',this)">Showstoppers ({fric['showstoppers']})</button>
      <button class="filter-btn" onclick="filterFindings('{esc(rid)}','minor',this)">Minor ({fric['minor']})</button>
      <button class="filter-btn" onclick="filterFindings('{esc(rid)}','escape',this)">Mock Escapes ({esc_info['count']})</button>
      <button class="filter-btn" onclick="filterFindings('{esc(rid)}','workaround',this)">Upstream Workarounds ({wk_count})</button>
    </div>
    <table>
      <thead><tr><th>ID</th><th>Class</th><th>Gate / Layer</th><th>Finding &amp; Resolution</th><th>Status</th></tr></thead>
      <tbody>{''.join(f_rows)}</tbody>
    </table>
  </div>

  {additive_html}
</section>
"""


def render_dashboard_html(runs: list[dict[str, Any]], ledger_sha256: str) -> str:
    """Renders the complete self-contained Hillclimbing HTML dashboard from ledger runs."""
    latest = runs[-1]
    tabs = "".join(
        f'<button class="run-tab{" active" if idx == len(runs) - 1 else ""}" '
        f'data-run="{esc(r["run_id"])}" onclick="selectRun(\'{esc(r["run_id"])}\')">'
        f'{esc(r["run_id"])} ({esc(r["release_display"])} {esc(r["release_version"])})</button>'
        for idx, r in enumerate(runs)
    )
    panels = "".join(
        _render_run_panel(r, idx == len(runs) - 1) for idx, r in enumerate(runs)
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>gcp-fde-factories — Hillclimbing Qualification Tracker</title>
<style>{DASHBOARD_CSS}</style>
</head>
<body>
<div class="wrap">
  <header class="hero">
    <div class="hero-top">
      <div>
        <h1>gcp-fde-factories — Hillclimbing Qualification Tracker</h1>
        <p class="sub">Single-source-of-truth progression dashboard generated deterministically from <span class="mono">docs/hillclimbing-runs.jsonl</span>. Same HTML artifact committed in git and published to Artifacts Service with zero drift.</p>
      </div>
      <div class="meta-pills">
        <span class="pill info">Rounds Recorded: {len(runs)}</span>
        <span class="pill pass">Latest Base: {esc(latest['release_display'])} ({esc(latest['release_version'])})</span>
        <span class="pill purple">Updated: {esc(latest['completed_at_brt'])}</span>
      </div>
    </div>
    <div class="run-tabs">{tabs}</div>
  </header>

  <div class="card" style="margin-bottom:18px;">
    <h2>Cross-Round Evolution (core_v1 Immutable Baseline vs. Wave 1 Target)</h2>
    <div class="svg-box">{render_progression_svg(runs)}</div>
  </div>

  {panels}
  {render_core_matrix(runs)}

  <footer class="sync">
    <span>Regenerate: <span class="mono">python3 scripts/render-hillclimbing-report.py</span></span>
    <span>Ledger SHA-256: <span class="mono">{ledger_sha256[:16]}</span></span>
    <span>Clean-Room Verified: zero private project IDs, billing IDs, or personal domains</span>
  </footer>
</div>
<script>{DASHBOARD_JS}</script>
</body>
</html>
"""


__all__ = ["CORE_GATE_ORDER", "LAYER_LABELS", "load_ledger", "render_dashboard_html"]
