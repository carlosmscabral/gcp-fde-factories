"""SVG chart and core_v1 gate matrix builders for the Hillclimbing dashboard.

Separates deterministic SVG drawing and immutable gate matrix formatting from
dashboard page assembly so both modules remain focused and easy to maintain.
"""
from __future__ import annotations

import html
from typing import Any

CORE_GATE_ORDER = [
    "M0.1", "M0.2", "M0.3", "M0.4",
    "M1.1", "M1.2", "M1.3",
    "M2.1", "M2.2", "M2.3",
    "M3.1", "M3.2",
    "M4.1", "M4.2", "M4.3",
    "M5.1", "M5.2", "M5.3",
]

LAYER_LABELS = {
    "stage01-iam": "Stage 01 IAM",
    "stage01-infra": "Stage 01 Infra",
    "stage02-vm": "Stage 02 Lite VM",
    "stage02-gke": "Stage 02 HA GKE",
    "stage03-kit": "Stage 03 Kit Build",
    "stage03-bootstrap": "Stage 03 Bootstrap",
    "pack-adk": "Pack ADK",
    "brownfield": "Brownfield Onboarding",
    "ci-verdict": "CI & Verdict Gate",
    "kaizen": "Kaizen Engine",
    "upstream-scion": "Upstream Scion",
    "docs": "Docs & Scaffolding",
}


def esc(val: Any) -> str:
    """Escapes arbitrary values for safe HTML text rendering."""
    return html.escape(str(val), quote=True)


def status_pill(status: str) -> str:
    """Maps a gate or finding status string to a styled status badge."""
    low = status.lower()
    if low in ("pass", "fixed", "live-gcp-verified", "completed"):
        cls = "pass"
    elif low in ("partial", "workaround", "minor", "verifier-blocked"):
        cls = "warn"
    elif low.startswith("planned"):
        cls = "purple"
    else:
        cls = "fail"
    return f'<span class="pill {cls}">{esc(status)}</span>'


def render_layer_bar_svg(findings: list[dict[str, Any]]) -> str:
    """Draws an inline SVG stacked horizontal bar chart of findings by layer."""
    counts: dict[str, list[int]] = {}
    for item in findings:
        layer = item.get("layer", "other")
        bucket = counts.setdefault(layer, [0, 0])
        if item.get("severity") == "showstopper":
            bucket[0] += 1
        else:
            bucket[1] += 1

    ordered = sorted(counts.items(), key=lambda kv: (-(kv[1][0] + kv[1][1]), kv[0]))
    if not ordered:
        return '<p class="kpi-note">Zero friction items recorded.</p>'

    max_total = max(v[0] + v[1] for _, v in ordered)
    row_h, pad_top, label_w, chart_w = 28, 22, 150, 320
    svg_h = pad_top + len(ordered) * row_h + 16
    svg_w = label_w + chart_w + 68
    parts = [
        f'<svg viewBox="0 0 {svg_w} {svg_h}" width="100%" role="img" aria-label="Findings by layer">',
        '<text x="150" y="13" font-size="11" fill="currentColor" opacity="0.7">Showstoppers (red) vs Minor (amber)</text>',
    ]
    for idx, (layer, (show, minor)) in enumerate(ordered):
        y = pad_top + idx * row_h
        label = LAYER_LABELS.get(layer, layer)
        show_w = int(round((show / max_total) * chart_w))
        minor_w = int(round((minor / max_total) * chart_w))
        parts.append(
            f'<text x="{label_w - 10}" y="{y + 15}" text-anchor="end" font-size="12" fill="currentColor">{esc(label)}</text>'
        )
        if show_w > 0:
            parts.append(
                f'<rect x="{label_w}" y="{y + 3}" width="{show_w}" height="16" rx="3" fill="#c5221f"/>'
            )
        if minor_w > 0:
            parts.append(
                f'<rect x="{label_w + show_w + (2 if show_w else 0)}" y="{y + 3}" width="{minor_w}" height="16" rx="3" fill="#e37400"/>'
            )
        parts.append(
            f'<text x="{label_w + show_w + minor_w + 10}" y="{y + 15}" font-size="11" font-weight="700" fill="currentColor">{show}S / {minor}M</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def render_progression_svg(runs: list[dict[str, Any]]) -> str:
    """Draws cross-round evolution bars comparing recorded rounds against the Wave 1 target."""
    points = []
    for run in runs:
        ev = run["core_v1"]["evolution_metrics"]
        points.append((
            run["run_id"],
            float(ev["cold_start_first_pass_rate_pct"]),
            int(ev["manual_friction_count"]["showstoppers"]),
            int(ev["mock_to_reality_escape_rate"]["count"]),
        ))
    points.append(("Wave 1 Target", 90.0, 0, 0))

    col_w = 135
    svg_w = max(460, 70 + len(points) * col_w)
    svg_h = 185
    base_y = 148
    max_h = 105
    parts = [
        f'<svg viewBox="0 0 {svg_w} {svg_h}" width="100%" role="img" aria-label="Hillclimbing evolution chart">',
        f'<line x1="40" y1="{base_y}" x2="{svg_w - 20}" y2="{base_y}" stroke="currentColor" stroke-opacity="0.25"/>',
        '<text x="42" y="16" font-size="11" fill="currentColor" opacity="0.75">Cold-Start First-Pass % (blue) | Showstoppers (red) | Mock Escapes (amber)</text>',
    ]
    max_err = max([p[2] for p in points] + [p[3] for p in points] + [1])
    for idx, (label, fp_pct, shows, esc_cnt) in enumerate(points):
        x0 = 54 + idx * col_w
        fp_h = max(3, int(round((fp_pct / 100.0) * max_h)))
        sh_h = int(round((shows / max_err) * max_h)) if shows else 3
        es_h = int(round((esc_cnt / max_err) * max_h)) if esc_cnt else 3
        is_target = label == "Wave 1 Target"
        op = ' opacity="0.65" stroke-dasharray="3 2"' if is_target else ""
        parts.append(f'<rect x="{x0}" y="{base_y - fp_h}" width="24" height="{fp_h}" rx="3" fill="#1a73e8"{op}/>')
        parts.append(f'<text x="{x0 + 12}" y="{base_y - fp_h - 5}" text-anchor="middle" font-size="10" font-weight="700" fill="currentColor">{fp_pct:.0f}%</text>')
        parts.append(f'<rect x="{x0 + 30}" y="{base_y - sh_h}" width="24" height="{sh_h}" rx="3" fill="#c5221f"{op}/>')
        parts.append(f'<text x="{x0 + 42}" y="{base_y - sh_h - 5}" text-anchor="middle" font-size="10" font-weight="700" fill="currentColor">{shows}</text>')
        parts.append(f'<rect x="{x0 + 60}" y="{base_y - es_h}" width="24" height="{es_h}" rx="3" fill="#e37400"{op}/>')
        parts.append(f'<text x="{x0 + 72}" y="{base_y - es_h - 5}" text-anchor="middle" font-size="10" font-weight="700" fill="currentColor">{esc_cnt}</text>')
        parts.append(f'<text x="{x0 + 42}" y="{base_y + 18}" text-anchor="middle" font-size="11" font-weight="600" fill="currentColor">{esc(label)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def render_core_matrix(runs: list[dict[str, Any]]) -> str:
    """Renders the immutable core_v1 gate matrix across every recorded run."""
    headers = "".join(
        f'<th>{esc(r["run_id"])}<br/><span class="mono">Attempt 1 / Final</span></th>'
        for r in runs
    )
    latest_gates = runs[-1]["core_v1"]["gates"]
    rows: list[str] = []
    for gid in CORE_GATE_ORDER:
        gmeta = latest_gates.get(gid, {})
        cells: list[str] = []
        for run in runs:
            gate = run["core_v1"]["gates"].get(gid, {})
            fp = gate.get("first_pass", False)
            fp_badge = '<span class="pill pass">Cold PASS</span>' if fp else '<span class="pill warn">Cold FRICTION</span>'
            fin_badge = status_pill(str(gate.get("final_status", "FAIL")))
            fids = gate.get("friction_ids") or []
            fid_txt = f' <span class="mono">({", ".join(esc(x) for x in fids)})</span>' if fids else ""
            cells.append(f"<td>{fp_badge} {fin_badge}{fid_txt}</td>")
        rows.append(
            f'<tr><td class="mono"><strong>{esc(gid)}</strong></td>'
            f'<td>L{esc(gmeta.get("level", ""))}</td>'
            f'<td><strong>{esc(gmeta.get("name", gid))}</strong><br/>'
            f'<span class="kpi-note">{esc(gmeta.get("evidence", ""))}</span></td>'
            f"{''.join(cells)}</tr>"
        )
    return (
        '<div class="card" style="margin-bottom:18px;">'
        '<h2>Immutable <span class="mono">core_v1</span> Scorecard (18 Gates, Levels 0-5)</h2>'
        '<p class="sub" style="margin-bottom:12px;">Never mutates across rounds so every Hillclimbing iteration compares apples-to-apples against the release baseline.</p>'
        '<table><thead><tr><th>Gate</th><th>Lvl</th><th>Requirement &amp; Latest Evidence</th>'
        f"{headers}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )
