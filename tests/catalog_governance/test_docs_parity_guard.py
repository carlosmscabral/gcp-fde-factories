"""Deterministic L0 guard preventing Sync Tax drift and HTML architecture regressions.

Verifies that landing pages (README.md, README.en.md, docs-site index and reference MDX)
link to canonical single sources (QUALIFICATION_STATUS.md, docs/adr/README.md, INVARIANTS.md)
without mirroring volatile Q-NN campaign counts, and locks HTML architecture walkthrough hygiene.
"""
from __future__ import annotations

import json
import re

import pytest

from tests.helpers.paths import REPO_ROOT


@pytest.mark.regression("W2B-SYNC-TAX")
def test_landing_pages_delegate_volatile_counts_to_canonical_sources() -> None:
    """Confirms landing pages link to canonical governance files and never mirror volatile Q-NN counts."""
    landing_files = (
        ("README.md", ("docs/QUALIFICATION_STATUS.md", "docs/adr/README.md", "docs/INVARIANTS.md")),
        ("README.en.md", ("docs/QUALIFICATION_STATUS.md", "docs/adr/README.md", "docs/INVARIANTS.md")),
        ("docs-site/src/content/docs/index.mdx", ("/gcp-fde-factories/guias/qualification-status/",)),
        (
            "docs-site/src/content/docs/referencia/guias-e-adrs.mdx",
            ("/gcp-fde-factories/guias/qualification-status/", "docs/adr/README.md", "docs/INVARIANTS.md"),
        ),
    )
    volatile_re = re.compile(r"Q-01[–-]Q-0\d|\b\d+\s+(?:campanhas live|live GCP campaigns|Architecture Decision Records ativos|active Architecture Decision Records|Invariantes Arquiteturais ativos|active Architectural Invariants)", re.IGNORECASE)
    for rel, required_links in landing_files:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for link in required_links:
            assert link in text, f"{rel} must link to canonical source '{link}'."
        match = volatile_re.search(text)
        assert match is None, f"{rel} mirrored volatile count '{match.group(0)}' (Sync Tax regression)."

    # Keep READMEs crisp (< 95 lines) so Day-2 PRs never pay bilingual wall-of-text co-editing tax.
    for readme_rel in ("README.md", "README.en.md"):
        lines = (REPO_ROOT / readme_rel).read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 95, f"{readme_rel} grew to {len(lines)} lines; move detailed prose into docs/ or docs-site/."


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
