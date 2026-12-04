"""Deterministic L0 parity guard preventing silent count drift in READMEs and hand-written docs-site pages.

Checks that campaign counts, latest Q-NN run labels, ADR counts, and INV counts stay synced
between source-of-truth files (docs/hillclimbing-runs.jsonl, docs/adr/, docs/INVARIANTS.md)
and human-maintained landing pages (README.md, README.en.md, docs-site index and reference MDX).
"""
from __future__ import annotations

import json
import re

import pytest

from tests.helpers.paths import REPO_ROOT


def _latest_q_short(runs: list[dict]) -> str:
    """Returns the latest Q-NN label (for example 'Q-05') from ledger run IDs."""
    q_runs = [str(r.get("run_id", "")) for r in runs if str(r.get("run_id", "")).startswith("Q-")]
    assert q_runs, "Expected at least one Schema v2 Q-* qualification run in docs/hillclimbing-runs.jsonl."
    return f"Q-{q_runs[-1].rsplit('-', 1)[-1]}"


@pytest.mark.regression("LEARN-Q05")
def test_handwritten_docs_and_docs_site_match_ledger_adr_and_inv_counts() -> None:
    """Locks campaign count, latest Q-NN, ADR count, and INV count across READMEs and docs-site MDX."""
    ledger_lines = [
        line.strip()
        for line in (REPO_ROOT / "docs/hillclimbing-runs.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    runs = [json.loads(line) for line in ledger_lines]
    total_runs = len(runs)
    latest_q = _latest_q_short(runs)

    adr_files = sorted((REPO_ROOT / "docs/adr").glob("ADR-[0-9][0-9][0-9]-*.md"))
    adr_count = len(adr_files)
    assert adr_files, "Expected active ADR-*.md files in docs/adr/."
    latest_adr = adr_files[-1].name[:7]

    inv_text = (REPO_ROOT / "docs/INVARIANTS.md").read_text(encoding="utf-8")
    inv_ids = sorted(set(re.findall(r"^### (INV-\d+)\b", inv_text, flags=re.MULTILINE)))
    inv_count = len(inv_ids)
    assert inv_ids, "Expected active INV-NN headings in docs/INVARIANTS.md."
    latest_inv = inv_ids[-1]

    # Verify root READMEs stay aligned on active ADR, INV, latest Q-NN, and total campaign counts.
    readme_pt = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    readme_en = (REPO_ROOT / "README.en.md").read_text(encoding="utf-8")
    assert f"{adr_count} Architecture Decision Records ativos (`ADR-001`–`{latest_adr}`)" in readme_pt
    assert f"{inv_count} Invariantes Arquiteturais ativos (`INV-01`–`{latest_inv}`)" in readme_pt
    assert f"`Q-01`–`{latest_q}`" in readme_pt
    assert f"{total_runs} campanhas live" in readme_pt

    assert f"{adr_count} active Architecture Decision Records (`ADR-001`–`{latest_adr}`)" in readme_en
    assert f"{inv_count} active Architectural Invariants (`INV-01`–`{latest_inv}`)" in readme_en
    assert f"`Q-01`–`{latest_q}`" in readme_en
    assert f"{total_runs} live GCP campaigns" in readme_en

    # Verify Charter section 7 and Operations Guide Appendix A.3 stay synced with the ledger.
    charter = (REPO_ROOT / "docs/HILLCLIMBING_CHARTER.md").read_text(encoding="utf-8")
    assert f"`Q-01`–`{latest_q}`" in charter
    assert f"All {total_runs} qualification campaigns" in charter

    guide = (REPO_ROOT / "docs/AGENT_AUTHORING_AND_OPERATIONS.md").read_text(encoding="utf-8")
    assert f"`Q-01`–`{latest_q}`" in guide
    assert f"**{total_runs} campanhas reais**" in guide
    assert f"{inv_count} Invariantes ativos" in guide
    assert f"{adr_count} ADRs ativos" in guide

    # Verify hand-written docs-site MDX pages that sync-guide.mjs does not overwrite.
    index_mdx = (REPO_ROOT / "docs-site/src/content/docs/index.mdx").read_text(encoding="utf-8")
    assert f"{total_runs} Campanhas Live GCP v2" in index_mdx
    assert f"Q-01–{latest_q}" in index_mdx

    ref_mdx = (REPO_ROOT / "docs-site/src/content/docs/referencia/guias-e-adrs.mdx").read_text(encoding="utf-8")
    assert f"{adr_count} Architecture Decision Records ativos" in ref_mdx
    assert f"{inv_count} Invariantes Arquiteturais ativos" in ref_mdx
    assert f"`ADR-001`–`{latest_adr}`" in ref_mdx
    assert f"`INV-01`–`{latest_inv}`" in ref_mdx
    assert f"Q-01–{latest_q}" in ref_mdx
    assert f"{total_runs} campanhas live v2" in ref_mdx


@pytest.mark.regression("LEARN-PORTAL-01")
def test_html_architecture_walkthrough_parity() -> None:
    """Locks Infra/Artifact tooltips and active ADR/INV hygiene in docs/gcp-factory-architectures.html."""
    html = (REPO_ROOT / "docs/gcp-factory-architectures.html").read_text(encoding="utf-8")
    match = re.search(r"const TOPOLOGIES = (\[.*?\]);", html, flags=re.DOTALL)
    assert match, "Expected const TOPOLOGIES = [...] JSON array in docs/gcp-factory-architectures.html."
    topologies = json.loads(match.group(1))
    assert len(topologies) >= 5

    active_adrs = {p.name[:7] for p in (REPO_ROOT / "docs/adr").glob("ADR-[0-9][0-9][0-9]-*.md")}
    inv_text = (REPO_ROOT / "docs/INVARIANTS.md").read_text(encoding="utf-8")
    active_invs = set(re.findall(r"^### (INV-\d+)\b", inv_text, flags=re.MULTILINE))

    retired_tokens = (
        "bigquery_analytics.tf",
        "enable_kaizen_gcp_obs",
        "kaizen_pricing.py",
        "kaizen-viewer",
        "4 (+1 opt",
        "optional BigQuery",
    )

    # Every clickable box across all tabs must expose a concrete Infra/Artifact label without retired Wave 1 references.
    for topo in topologies:
        tid = topo["id"]
        for group_key in ("OUTSIDE", "CARDS"):
            for unit in topo.get(group_key, []):
                artifact = str(unit.get("artifact", "")).strip()
                assert artifact, f"Missing non-empty 'artifact' infra classification on {tid}:{unit.get('id')}."
                assert artifact.lower() not in {"card", "outside"}, (
                    f"Unit {tid}:{unit.get('id')} leaked internal renderer kind '{artifact}'."
                )

    blob = match.group(1)
    for token in retired_tokens:
        assert token not in blob, f"Retired Wave 1 token '{token}' found in docs/gcp-factory-architectures.html."

    cited_adrs = set(re.findall(r"\bADR-\d{3}\b", blob))
    cited_invs = set(re.findall(r"\bINV-\d{2}\b", blob))
    assert cited_adrs <= active_adrs, f"Archived ADR IDs cited in HTML walkthrough: {sorted(cited_adrs - active_adrs)}"
    assert cited_invs <= active_invs, f"Archived INV IDs cited in HTML walkthrough: {sorted(cited_invs - active_invs)}"
