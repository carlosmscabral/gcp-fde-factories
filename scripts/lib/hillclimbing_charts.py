"""SVG trend chart builders and program metrics for the Hillclimbing dashboard.

Separates deterministic SVG plotting and ledger rollup helpers from HTML page
assembly so charts remain readable at 16 to 100+ qualification runs.
"""
from __future__ import annotations

import html
import re
from typing import Any

from scripts.lib.hillclimbing_matrix import normalize_run_metrics

CORE_GATE_ORDER = [
    "M0.1", "M0.2", "M0.3", "M0.4", "M1.1", "M1.2", "M1.3",
    "M2.1", "M2.2", "M2.3", "M3.1", "M3.2", "M4.1", "M4.2",
    "M4.3", "M5.1", "M5.2", "M5.3",
]

LAYER_LABELS = {
    "stage01-iam": "Stage 01 IAM",
    "stage01-infra": "Stage 01 Infra",
    "stage02-vm": "Stage 02 Lite VM",
    "stage02-lite-vm": "Stage 02 Lite VM",
    "stage02-gke": "Stage 02 HA GKE",
    "stage03-kit": "Stage 03 Kit Build",
    "stage03-bootstrap": "Stage 03 Bootstrap",
    "container-runtime": "Container Runtime",
    "delta-watcher": "Delta Watcher",
    "pack-adk": "Pack ADK",
    "brownfield": "Brownfield Onboarding",
    "cli-doctor": "Factory Doctor CLI",
    "ci-verdict": "CI & Verdict Gate",
    "kaizen": "Kaizen Engine",
    "upstream-scion": "Upstream Scion",
    "docs": "Docs & Scaffolding",
    "qualification-audit": "Qualification Audit (INV-18)",
}

RELEASE_DISPLAY_LABELS = {
    "acem": "acém (v0.4)",
    "bife": "bife (v0.5)",
    "contrafile": "contra-filé (v0.6)",
    "costela": "costela (v0.7)",
    "cupim": "cupim (v0.8)",
}


def esc(val: Any) -> str:
    """Escapes arbitrary values for safe HTML text and attribute rendering."""
    return html.escape(str(val), quote=True)


def short_run_code(run_id: str) -> str:
    """Shortens HC-YYYY-MM-DD-NN as HC-NN and Q-YYYY-MM-DD-NN as Q-NN."""
    match = re.match(r"^(HC|Q)-.*-(\d{2,3})$", run_id or "")
    return f"{match.group(1)}-{match.group(2)}" if match else run_id


def _chart_axis_code(run_id: str) -> str:
    """Shortens HC-01 to 01 for dense X-axis ticks while preserving Q-01."""
    code = short_run_code(run_id)
    return code[3:] if code.startswith("HC-") else code


def release_group_key(run: dict[str, Any]) -> str:
    """Normalizes the release family slug for grouping and timeline markers."""
    raw = str(run.get("release_tag") or run.get("release_display") or "other").strip().lower()
    return raw.replace("é", "e").replace(" ", "-")


def build_program_summary(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregates lifetime metrics across all recorded Hillclimbing qualification runs."""
    total_findings = sum(len(r.get("findings") or []) for r in runs)
    total_fixed = sum(1 for r in runs for f in (r.get("findings") or []) if str(f.get("status", "")).lower() == "fixed")
    total_escapes = 0
    for run in runs:
        ev = run["evolution_metrics"] if str(run.get("schema_version") or "") == "2" else run["core_v1"]["evolution_metrics"]
        total_escapes += int((ev.get("mock_to_reality_escape_rate") or {}).get("count", 0))
    total_residual = sum(
        float((r.get("teardown") or {}).get("residual_usd", (r.get("teardown") or {}).get("residual_cost_usd", 0)) or 0)
        for r in runs
    )
    latest, first = runs[-1], runs[0]
    latest_m, first_m = normalize_run_metrics(latest), normalize_run_metrics(first)
    if str(latest.get("schema_version") or "") == "2":
        latest_ev = latest["evolution_metrics"]
        latest_end_pass = int(latest_ev["end_of_round_pass_count"])
        latest_gate_count = int(latest_ev.get("executed_suites_count", latest_ev.get("executed_gates_count", 0)))
    else:
        latest_ev = latest["core_v1"]["evolution_metrics"]
        latest_end_pass = int(latest_ev["end_of_round_pass_count"])
        latest_gate_count = int(latest["core_v1"]["gate_count"])
    return {
        "total_runs": len(runs),
        "total_findings": total_findings,
        "total_fixed": total_fixed,
        "total_escapes": total_escapes,
        "total_residual_usd": total_residual,
        "latest_fp_pct": latest_m["cold_start_first_pass_rate_pct"],
        "baseline_fp_pct": first_m["cold_start_first_pass_rate_pct"],
        "latest_end_pass": latest_end_pass,
        "latest_gate_count": latest_gate_count,
        "latest_showstoppers": latest_m["friction_showstoppers"],
        "baseline_showstoppers": first_m["friction_showstoppers"],
    }


def _release_boundaries(runs: list[dict[str, Any]]) -> list[tuple[int, str]]:
    """Returns indices where a new release cut starts so charts draw subtle milestone dividers."""
    marks: list[tuple[int, str]] = []
    prev = ""
    for idx, run in enumerate(runs):
        key = release_group_key(run)
        if key != prev:
            marks.append((idx, RELEASE_DISPLAY_LABELS.get(key, str(run.get("release_display") or key))))
            prev = key
    return marks


def render_trend_first_pass_svg(runs: list[dict[str, Any]]) -> str:
    """Draws a crisp SVG line-and-area trend of Cold-Start First-Pass % with clickable points."""
    n = len(runs)
    pad_l, pad_r, pad_t, pad_b = 44, 28, 28, 34
    step_x = max(34, min(64, int(500 / max(1, n - 1)))) if n > 1 else 60
    plot_w = max(460, (n - 1) * step_x) if n > 1 else 460
    svg_w, svg_h = pad_l + plot_w + pad_r, 224
    plot_h = svg_h - pad_t - pad_b

    def x_at(i: int) -> float:
        return pad_l + (plot_w / 2.0 if n == 1 else i * (plot_w / (n - 1)))

    def y_at(pct: float) -> float:
        return pad_t + plot_h - (max(0.0, min(100.0, pct)) / 100.0) * plot_h

    parts = [
        f'<svg class="trend-svg" viewBox="0 0 {svg_w} {svg_h}" role="img" aria-label="Cold-Start First-Pass trend">',
        '<defs><linearGradient id="fpAreaGrad" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#1a73e8" stop-opacity="0.18"/>'
        '<stop offset="100%" stop-color="#1a73e8" stop-opacity="0.01"/></linearGradient></defs>',
    ]
    for grid in (0, 25, 50, 75, 100):
        gy = y_at(float(grid))
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{svg_w - pad_r}" y2="{gy:.1f}" stroke="currentColor" stroke-opacity="0.1"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" text-anchor="end" font-size="11" fill="currentColor" opacity="0.65">{grid}%</text>')

    ty = y_at(90.0)
    parts.append(f'<line x1="{pad_l}" y1="{ty:.1f}" x2="{svg_w - pad_r}" y2="{ty:.1f}" stroke="#137333" stroke-width="1.25" stroke-dasharray="5 4" stroke-opacity="0.75"/>')
    # Place Target label on the left edge so it never collides with the rightmost run data label.
    parts.append(f'<text x="{pad_l + 6}" y="{ty - 5:.1f}" text-anchor="start" font-size="10.5" font-weight="600" fill="#137333">Target 90%</text>')

    for b_idx, b_label in _release_boundaries(runs):
        bx = x_at(b_idx)
        if b_idx > 0:
            parts.append(f'<line x1="{bx:.1f}" y1="{pad_t}" x2="{bx:.1f}" y2="{pad_t + plot_h}" stroke="currentColor" stroke-opacity="0.14" stroke-dasharray="2 3"/>')
        short_rel = b_label.split(" ")[0]
        anchor = "end" if b_idx == n - 1 else "start"
        tx = bx if b_idx == n - 1 else bx + 3
        parts.append(f'<text x="{tx:.1f}" y="{pad_t - 9}" text-anchor="{anchor}" font-size="10" font-weight="600" fill="currentColor" opacity="0.6">{esc(short_rel)}</text>')

    coords = [(x_at(i), y_at(normalize_run_metrics(r)["cold_start_first_pass_rate_pct"])) for i, r in enumerate(runs)]
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    area = f"M {coords[0][0]:.1f},{pad_t + plot_h:.1f} " + " ".join(f"L {x:.1f},{y:.1f}" for x, y in coords) + f" L {coords[-1][0]:.1f},{pad_t + plot_h:.1f} Z"
    parts.append(f'<path d="{area}" fill="url(#fpAreaGrad)"/>')
    parts.append(f'<polyline fill="none" stroke="#1a73e8" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" points="{poly}"/>')

    stride = 1 if n <= 18 else (2 if n <= 36 else 3)
    for i, (run, (x, y)) in enumerate(zip(runs, coords)):
        rid = run["run_id"]
        pct = normalize_run_metrics(run)["cold_start_first_pass_rate_pct"]
        short_lbl = _chart_axis_code(rid)
        parts.append(
            f'<g class="chart-pt" data-run="{esc(rid)}" style="cursor:pointer">'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="9" fill="transparent"/>'
            f'<circle class="pt-dot" cx="{x:.1f}" cy="{y:.1f}" r="4.2" fill="#ffffff" stroke="#1a73e8" stroke-width="2.2"/>'
            f'<title>{esc(rid)} ({esc(run.get("release_display", ""))}): {pct:.1f}% Cold-Start First-Pass</title></g>'
        )
        if i == 0 or i == n - 1 or (i % stride == 0):
            parts.append(f'<text x="{x:.1f}" y="{pad_t + plot_h + 18}" text-anchor="middle" font-size="10.5" font-weight="600" fill="currentColor" opacity="0.72">{esc(short_lbl)}</text>')
        if i in (0, n - 1) or pct >= 94.0:
            ly = y - 9 if y > pad_t + 22 else y + 16
            parts.append(f'<text x="{x:.1f}" y="{ly:.1f}" text-anchor="middle" font-size="10.5" font-weight="700" fill="#1a73e8">{pct:.0f}%</text>')

    parts.append("</svg>")
    return "".join(parts)


def render_trend_friction_svg(runs: list[dict[str, Any]]) -> str:
    """Draws a crisp stacked SVG bar chart of Showstoppers (red) and Minor (amber) per run."""
    n = len(runs)
    pad_l, pad_r, pad_t, pad_b = 38, 18, 28, 34
    col_step = max(28, min(50, int(500 / max(1, n))))
    bar_w = max(14, min(24, col_step - 10))
    plot_w = max(460, n * col_step)
    svg_w, svg_h = pad_l + plot_w + pad_r, 224
    plot_h = svg_h - pad_t - pad_b

    totals = [normalize_run_metrics(r)["friction_total"] for r in runs]
    max_val = max(totals + [4])
    y_cap = int(((max_val + 4) // 5) * 5) if max_val > 5 else max(5, max_val)

    def y_at(v: float) -> float:
        return pad_t + plot_h - (v / max(1, y_cap)) * plot_h

    parts = [f'<svg class="trend-svg" viewBox="0 0 {svg_w} {svg_h}" role="img" aria-label="Manual friction trend">']
    for tick in range(0, y_cap + 1, max(1, y_cap // 4)):
        gy = y_at(float(tick))
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{svg_w - pad_r}" y2="{gy:.1f}" stroke="currentColor" stroke-opacity="0.1"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" text-anchor="end" font-size="11" fill="currentColor" opacity="0.65">{tick}</text>')

    stride = 1 if n <= 18 else (2 if n <= 36 else 3)
    base_y = pad_t + plot_h
    for i, run in enumerate(runs):
        rid = run["run_id"]
        metrics = normalize_run_metrics(run)
        show, minor = metrics["friction_showstoppers"], metrics["friction_minor"]
        tot = show + minor
        cx = pad_l + (i + 0.5) * (plot_w / max(1, n))
        bx = cx - bar_w / 2.0
        show_h = (show / max(1, y_cap)) * plot_h
        minor_h = (minor / max(1, y_cap)) * plot_h
        short_lbl = _chart_axis_code(rid)

        parts.append(f'<g class="chart-bar" data-run="{esc(rid)}" style="cursor:pointer">')
        parts.append(f'<title>{esc(rid)}: {tot} total ({show} Showstoppers, {minor} Minor)</title>')
        if show > 0:
            parts.append(f'<rect x="{bx:.1f}" y="{base_y - show_h:.1f}" width="{bar_w}" height="{max(2.0, show_h):.1f}" rx="3" fill="#c5221f"/>')
        if minor > 0:
            y_m = base_y - show_h - minor_h - (1.5 if show > 0 else 0.0)
            parts.append(f'<rect x="{bx:.1f}" y="{y_m:.1f}" width="{bar_w}" height="{max(2.0, minor_h):.1f}" rx="3" fill="#e37400"/>')
        if tot == 0:
            parts.append(f'<rect x="{bx:.1f}" y="{base_y - 3:.1f}" width="{bar_w}" height="3" rx="1.5" fill="#137333"/>')
        parts.append(f'<text x="{cx:.1f}" y="{base_y - show_h - minor_h - 6:.1f}" text-anchor="middle" font-size="10.5" font-weight="700" fill="currentColor">{tot}</text>')
        if i == 0 or i == n - 1 or (i % stride == 0):
            parts.append(f'<text x="{cx:.1f}" y="{base_y + 18:.1f}" text-anchor="middle" font-size="10.5" font-weight="600" fill="currentColor" opacity="0.72">{esc(short_lbl)}</text>')
        parts.append("</g>")

    parts.append("</svg>")
    return "".join(parts)
