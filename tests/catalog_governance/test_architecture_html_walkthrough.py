"""Structural, accessibility, and dynamic IaC-parity regression tests for docs/gcp-factory-architectures.html."""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import tempfile

import pytest

from scripts.lib.sanitizer import scan_text_for_leaks
from scripts.lib.prereqs_generator import load_prereqs_catalog
from tests.helpers.paths import REPO_ROOT

ARCH_HTML = REPO_ROOT / "docs" / "gcp-factory-architectures.html"


def _extract_topologies(html: str) -> list[dict]:
    """Extracts and parses the declarative TOPOLOGIES JSON array from the standalone HTML file."""
    marker = "const TOPOLOGIES = "
    idx = html.find(marker)
    assert idx != -1, "Missing const TOPOLOGIES declaration in gcp-factory-architectures.html"
    parsed, _ = json.JSONDecoder().raw_decode(html, idx + len(marker))
    assert isinstance(parsed, list)
    return parsed


def _on_boundary(unit: dict, pt: list[int | float]) -> bool:
    """Checks whether a connector endpoint lands on the rectangle border of unit."""
    x, y = pt
    tol = 0.6
    in_x = unit["x"] - tol <= x <= unit["x"] + unit["w"] + tol
    in_y = unit["y"] - tol <= y <= unit["y"] + unit["h"] + tol
    edge_dist = min(
        abs(x - unit["x"]),
        abs(x - (unit["x"] + unit["w"])),
        abs(y - unit["y"]),
        abs(y - (unit["y"] + unit["h"])),
    )
    return in_x and in_y and edge_dist <= tol


@pytest.mark.regression("ARCH-HTML")
def test_architecture_html_structure_geometry_origins_and_didactic_fields() -> None:
    """Validates all 5 topologies, exact-match origin diversity, containment, orthogonal wires, and slides."""
    html = ARCH_HTML.read_text(encoding="utf-8")
    topologies = _extract_topologies(html)

    assert [t["id"] for t in topologies] == [
        "scion-xray",
        "setup-1",
        "setup-2",
        "setup-3",
        "analytics-finops",
    ]

    for topo in topologies:
        tid = topo["id"]
        units = topo["OUTSIDE"] + topo["CARDS"]
        by_id = {u["id"]: u for u in units}
        assert len(by_id) == len(units), f"{tid}: duplicate unit IDs detected"

        grp_by_id = {g["id"]: g for g in topo["GROUPS"]}
        for card in topo["CARDS"]:
            grp = grp_by_id.get(card["group"])
            assert grp is not None, f"{tid}/{card['id']}: unknown group {card['group']}"
            assert card["x"] >= grp["x"] + 6, f"{tid}/{card['id']}: overflows group left"
            assert card["x"] + card["w"] <= grp["x"] + grp["w"] - 6, f"{tid}/{card['id']}: overflows group right"
            assert card["y"] >= grp["y"] + 22, f"{tid}/{card['id']}: collides with group title"
            assert card["y"] + card["h"] <= grp["y"] + grp["h"] - 6, f"{tid}/{card['id']}: overflows group bottom"

        origin_counts = {"scion": 0, "fde": 0, "gcp": 0}
        for unit in units:
            assert unit["w"] > 0 and unit["h"] > 0
            orig = unit.get("origin")
            assert orig in origin_counts, f"{tid}/{unit['id']}: invalid origin '{orig}'"
            origin_counts[orig] += 1
            for field in ("title", "sub", "where", "what", "why", "source"):
                assert str(unit.get(field, "")).strip(), f"{tid}/{unit['id']}: missing didactic field '{field}'"

        # Every origin filter button must highlight >= 2 units and dim >= 2 units on every tab (H1 lock).
        for orig, count in origin_counts.items():
            assert count >= 2, f"{tid}: origin '{orig}' has only {count} unit(s)"
            assert len(units) - count >= 2, f"{tid}: origin '{orig}' filter would dim < 2 units"

        # Reject overlapping unit rectangles.
        for i, left in enumerate(units):
            for right in units[i + 1 :]:
                overlap = (
                    left["x"] < right["x"] + right["w"]
                    and right["x"] < left["x"] + left["w"]
                    and left["y"] < right["y"] + right["h"]
                    and right["y"] < left["y"] + left["h"]
                )
                assert not overlap, f"{tid}: overlapping units {left['id']} and {right['id']}"

        edge_ids = set()
        connected = set()
        for edge in topo["EDGES"]:
            eid = edge["id"]
            assert eid not in edge_ids, f"{tid}: duplicate edge ID {eid}"
            edge_ids.add(eid)
            connected.add(edge["from"])
            connected.add(edge["to"])
            pts = edge["pts"]
            assert len(pts) >= 2
            assert _on_boundary(by_id[edge["from"]], pts[0]), f"{tid}/{eid}: start misses {edge['from']}"
            assert _on_boundary(by_id[edge["to"]], pts[-1]), f"{tid}/{eid}: end misses {edge['to']}"
            for idx in range(1, len(pts)):
                a, b = pts[idx - 1], pts[idx]
                assert a[0] == b[0] or a[1] == b[1], f"{tid}/{eid}: non-orthogonal segment {idx}"
                sx1, sx2 = min(a[0], b[0]), max(a[0], b[0])
                sy1, sy2 = min(a[1], b[1]), max(a[1], b[1])
                for unit in units:
                    if unit["id"] in (edge["from"], edge["to"]):
                        continue
                    cuts = (
                        sx1 < unit["x"] + unit["w"] - 1
                        and sx2 > unit["x"] + 1
                        and sy1 < unit["y"] + unit["h"] - 1
                        and sy2 > unit["y"] + 1
                    )
                    assert not cuts, f"{tid}/{eid}: segment {idx} cuts through non-endpoint unit {unit['id']}"

        for unit in units:
            if unit.get("group") != "limits":
                assert unit["id"] in connected, f"{tid}: orphan unit {unit['id']}"

        slides = topo["SLIDES"]
        assert len(slides) >= 3
        assert not slides[0]["units"] and not slides[0]["edges"], f"{tid}: first slide must show whole diagram"
        assert not slides[-1]["units"] and not slides[-1]["edges"], f"{tid}: last slide must show whole diagram"
        step_nums = [int(s["n"]) for s in slides if s.get("n")]
        assert step_nums == list(range(1, len(step_nums) + 1)), f"{tid}: non-sequential step numbers {step_nums}"
        for slide in slides:
            for uid in slide["units"]:
                assert uid in by_id, f"{tid}: unknown slide unit {uid}"
            for eid in slide["edges"]:
                assert eid in edge_ids, f"{tid}: unknown slide edge {eid}"


@pytest.mark.regression("ARCH-HTML")
def test_architecture_html_dynamic_iac_parity_accessibility_and_offline_hygiene() -> None:
    """Cross-checks HTML claims against parsed Terraform catalog, ARIA contracts, and clean-room rules."""
    html = ARCH_HTML.read_text(encoding="utf-8")
    cat = load_prereqs_catalog(REPO_ROOT)

    # Dynamic Terraform parity checks backed by deploy/01-landing-zone/prereqs.yaml (verified by terraform test).
    subnet_default = str(cat["defaults"]["subnet_cidr"]).strip('"')
    assert subnet_default in html, f"Expected Stage 01 subnet_cidr {subnet_default} in architecture HTML"
    assert f"{len(cat['custom_roles'])} explicit" in html, "Custom role count must match Stage 01 Terraform"
    deploy_readme = (REPO_ROOT / "deploy" / "README.md").read_text(encoding="utf-8")
    assert "scion-filestore-rwx" in deploy_readme and "scion-filestore-rwx" in html
    assert "in_cluster_hub_tls_required" in html
    for token in (
        "pr_cost_estimate.py",
        "pr_unit_economics.py",
        "model-pricing.yaml",
        "kaizen_verifier.py",
        "kaizen_feedback.py",
        "standing_invariant",
        "--ack-feedback",
        "limits.token_budgets",
        "existing_inference_predict_role_id",
        "iam.managed.allowedPolicyMembers",
        "hubAdminJwtSigner",
        "ADR-026",
    ):
        assert token in html, f"Expected FinOps/Kaizen/Brownfield token {token} in architecture HTML"

    # Guard against previously observed IaC drift, removed BigQuery/kaizen_viewer symbols, and external font leaks.
    for forbidden in (
        "v0.4.0-preview.4",
        "10.42.0.0/24",
        "90% kill-sw.",
        "4 base (+2 if DW",
        "5 base SAs (+1 IAP proxy",
        ".factory/kaizen/{snapshots/,proposals.jsonl,proposals.state.json}",
        "Grey dashed frame = features shipped in Stage 02 lite-vm TF only",
        "10 native platform skills",
        "harness images Uses an ephemeral",
        "gke-node@",
        "standard-rwx scratchpad",
        "strictly to serviceaccounts:get,list,watch",
        "fonts.googleapis.com",
        "<prefix>-sbx-images",
        'role="img"',
        "v_billing_reconciled_pr_cost",
        "70%/90%",
        "factoryAnalyticsWriter",
        "bigquery_analytics.tf",
        "kaizen-viewer@",
    ):
        assert forbidden not in html, f"Forbidden stale or defective pattern in HTML: {forbidden}"

    # Accessibility contracts (H6, L7): interactive SVG uses role="group", tooltip uses role="tooltip", tabpanel wired.
    assert 'role="group" aria-label=' in html
    assert 'id="tip" role="tooltip"' in html
    assert 'id="tabpanel" role="tabpanel"' in html
    assert 'aria-describedby' in html

    assert scan_text_for_leaks(html, "docs/gcp-factory-architectures.html") == []

    # Verify inline JavaScript syntax explicitly with node --check.
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node.js binary not installed in PATH")
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)
    assert len(scripts) == 1
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(scripts[0])
        js_path = pathlib.Path(tf.name)
    try:
        proc = subprocess.run([node_bin, "--check", str(js_path)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"node --check failed: {proc.stderr}"
    finally:
        js_path.unlink(missing_ok=True)
