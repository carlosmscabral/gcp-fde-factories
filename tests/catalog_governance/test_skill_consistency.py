"""Regression tests for deterministic skill closure (G1/G2), eager-byte budgets (G5), and trigger phrases (F-08)."""
from __future__ import annotations

import importlib.util
import pathlib
import shutil
import sys

import pytest
import yaml

from scripts.lib.budget_engine import check_context_budget
from scripts.lib.release_kit import build_release_kit
from scripts.lib.schema_validator import validate_against_schema
from scripts.lib.skill_closure import (
    build_skill_name_universe,
    check_pack_skill_closure,
    load_scion_platform_skills,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PACK_SCHEMA = REPO_ROOT / "schemas" / "pack.schema.json"
ALL_PACKS = ("generic", "adk", "gecx", "_template-pack")
AGENTS_CLI_SKILLS = {
    "google-agents-cli-workflow",
    "google-agents-cli-adk-code",
    "google-agents-cli-scaffold",
    "google-agents-cli-eval",
    "google-agents-cli-deploy",
    "google-agents-cli-publish",
    "google-agents-cli-observability",
}


def _load_harness_renderer():
    """Loads deploy/03-hub-bootstrap/lib/harness_renderer.py for Stage 03 template exclusion tests."""
    bootstrap_dir = REPO_ROOT / "deploy" / "03-hub-bootstrap"
    if str(bootstrap_dir) not in sys.path:
        sys.path.insert(0, str(bootstrap_dir))
    spec = importlib.util.spec_from_file_location(
        "stage03_harness_renderer_test", bootstrap_dir / "lib" / "harness_renderer.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _copy_pack_fixture(tmp_path: pathlib.Path, pack_name: str) -> tuple[pathlib.Path, pathlib.Path]:
    """Creates an isolated miniature repo tree in tmp_path for negative closure and budget probes."""
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copy2(REPO_ROOT / "skills.lock", repo / "skills.lock")
    shutil.copytree(REPO_ROOT / "canaries" / "scion", repo / "canaries" / "scion")
    shutil.copytree(REPO_ROOT / "core-gcp-fde", repo / "core-gcp-fde")
    shutil.copytree(REPO_ROOT / "vendor", repo / "vendor")
    shutil.copytree(REPO_ROOT / "packs" / pack_name, repo / "packs" / pack_name)
    return repo, repo / "packs" / pack_name


@pytest.mark.regression("SKILL-CLOSURE-G1-G2")
def test_all_packs_pass_skill_name_and_reference_closure_and_trigger_phrases() -> None:
    """Confirms every in-tree pack passes G1 name closure, G2 reference closure, and F-08 trigger checks."""
    platform = load_scion_platform_skills(REPO_ROOT)
    assert {"git-sandbox", "scion-triggers", "scion-messaging"}.issubset(platform)
    for pack_name in ALL_PACKS:
        errs = check_pack_skill_closure(REPO_ROOT, REPO_ROOT / "packs" / pack_name)
        assert errs == [], f"Closure errors in packs/{pack_name}: {errs}"


@pytest.mark.regression("SKILL-CLOSURE-G1-G2")
def test_g1_universe_stays_closed_when_skills_lock_pruned_and_rejects_bad_waivers(tmp_path: pathlib.Path) -> None:
    """Proves G1 reads upstream listings independently of skills.lock and rejects unused, wildcard, or malformed waivers."""
    repo, pdir = _copy_pack_fixture(tmp_path, "generic")

    # Prune all addyosmani entries from skills.lock: universe U must retain every upstream skill name (P1-01).
    lock_path = repo / "skills.lock"
    lock_doc = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    lock_doc["skills"] = [s for s in lock_doc["skills"] if s.get("repository") != "addyosmani/agent-skills"]
    lock_path.write_text(yaml.safe_dump(lock_doc, sort_keys=False), encoding="utf-8")

    pack_cfg = yaml.safe_load((pdir / "pack.yaml").read_text(encoding="utf-8"))
    universe = build_skill_name_universe(repo, pack_cfg)
    for upstream_name in (
        "browser-testing-with-devtools",
        "observability-and-instrumentation",
        "api-and-interface-design",
        "using-agent-skills",
    ):
        assert upstream_name in universe

    # Inject unwaived upstream skill name + URL-glued skill name into developer delta -> G1 must fail (P1-01, P1-09).
    dev_delta = repo / "core-gcp-fde" / "templates" / "developer" / "delta.md"
    orig_delta = dev_delta.read_text(encoding="utf-8")
    dev_delta.write_text(
        orig_delta + "\n4. Follow `api-and-interface-design` and (https://example.com/x)|`interview-me`.\n",
        encoding="utf-8",
    )
    errs = check_pack_skill_closure(repo, pdir)
    assert any("api-and-interface-design" in e for e in errs)
    assert any("interview-me" in e for e in errs)

    # Restore delta and test dead waiver, wildcard skill waiver, and malformed non-dict waiver (P1-08, P1-12).
    dev_delta.write_text(orig_delta, encoding="utf-8")
    pack_yaml = pdir / "pack.yaml"
    cfg = yaml.safe_load(pack_yaml.read_text(encoding="utf-8"))
    cfg["skill_reference_waivers"].extend(
        [
            {"role": "developer", "target": "api-and-interface-design", "kind": "skill", "reason": "dead waiver test"},
            {"role": "*", "target": "interview-me", "kind": "skill", "reason": "wildcard skill waiver must fail"},
        ]
    )
    schema_errs = validate_against_schema(cfg, PACK_SCHEMA)
    assert any("does not match" in e for e in schema_errs)
    cfg["skill_reference_waivers"].append("not-a-dict-waiver")
    pack_yaml.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    errs_bad = check_pack_skill_closure(repo, pdir)
    assert any("Unused skill_reference_waiver" in e and "api-and-interface-design" in e for e in errs_bad)
    assert any("Wildcard role '*'" in e and "interview-me" in e for e in errs_bad)
    assert any("Malformed skill_reference_waivers" in e for e in errs_bad)


@pytest.mark.regression("SKILL-CLOSURE-G1-G2")
def test_g1_and_g2_cover_mounted_references_and_adk_co_mount(tmp_path: pathlib.Path) -> None:
    """Proves G2 catches unmounted sibling references and G1 catches phantom skills inside references/*.md (P1-09)."""
    repo, pdir = _copy_pack_fixture(tmp_path, "adk")
    pack_yaml = pdir / "pack.yaml"
    cfg = yaml.safe_load(pack_yaml.read_text(encoding="utf-8"))
    for tpl in cfg["specialist_templates"]:
        if tpl["name"] == "adk-deployer":
            tpl["role_skills"] = [s for s in tpl["role_skills"] if s != "google-agents-cli-adk-code"]
    pack_yaml.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    errs = check_pack_skill_closure(repo, pdir)
    assert any("G2 reference closure" in e and "references/adk-deploy.md" in e for e in errs)

    # Restore pack.yaml and inject an unmounted skill mention inside a mounted reference file.
    shutil.copy2(REPO_ROOT / "packs" / "adk" / "pack.yaml", pack_yaml)
    ref_file = repo / "vendor" / "agents-cli" / "skills" / "google-agents-cli-deploy" / "references" / "cloud-run.md"
    ref_file.write_text(ref_file.read_text(encoding="utf-8") + "\nSee `doubt-driven-development`.\n", encoding="utf-8")
    ref_errs = check_pack_skill_closure(repo, pdir)
    assert any("doubt-driven-development" in e and "references/cloud-run.md" in e for e in ref_errs)


@pytest.mark.regression("BUDGET-EAGER-G5")
def test_eager_byte_budget_legacy_migration_and_fail_closed_edges(tmp_path: pathlib.Path) -> None:
    """Proves G5 allows coherent agents-cli sets, rejects legacy pack.yaml, and fails closed on bad frontmatter/base_role."""
    errs, report = check_context_budget(REPO_ROOT, REPO_ROOT / "packs/adk")
    assert errs == []
    assert report["roles"]["developer"]["eager_bytes"] < 45000
    assert report["roles"]["developer"]["always_read_guardrail_bytes"] > 0
    assert report["roles"]["developer"]["lazy_tree_lines"] > 3000

    # Verify all 8 ADK roles that use agents-cli co-mount the full 7-skill block (F-06).
    adk_cfg = yaml.safe_load((REPO_ROOT / "packs/adk/pack.yaml").read_text(encoding="utf-8"))
    for tpl in adk_cfg["specialist_templates"]:
        rskills = set(tpl.get("role_skills") or [])
        if rskills & AGENTS_CLI_SKILLS:
            assert AGENTS_CLI_SKILLS.issubset(rskills), f"adk:{tpl['name']} split agents-cli set: {AGENTS_CLI_SKILLS - rskills}"

    # Day-2 legacy v0.12.0 pack.yaml with max_total_lines_per_role fails closed with migration hint (P1-03).
    repo, pdir = _copy_pack_fixture(tmp_path, "generic")
    legacy_cfg = yaml.safe_load((pdir / "pack.yaml").read_text(encoding="utf-8"))
    legacy_cfg["context_budget"].pop("max_eager_bytes_per_role")
    legacy_cfg["context_budget"]["max_total_lines_per_role"] = 1800
    schema_errs = validate_against_schema(legacy_cfg, PACK_SCHEMA)
    assert any("max_eager_bytes_per_role" in e for e in schema_errs)
    (pdir / "pack.yaml").write_text(yaml.safe_dump(legacy_cfg, sort_keys=False), encoding="utf-8")
    leg_errs, _ = check_context_budget(repo, pdir)
    assert any("max_total_lines_per_role" in e and "max_eager_bytes_per_role" in e for e in leg_errs)

    # Restore valid pack.yaml and verify prompt bloat, invalid YAML frontmatter, and missing base_role fail closed (P1-11).
    shutil.copy2(REPO_ROOT / "packs/generic/pack.yaml", pdir / "pack.yaml")
    coord_delta = repo / "core-gcp-fde" / "templates" / "coordinator" / "delta.md"
    coord_delta.write_text(coord_delta.read_text(encoding="utf-8") + "\n3. " + ("x" * 20000) + "\n", encoding="utf-8")
    g_md = repo / "packs" / "generic" / "skills" / "generic-software-guardrails" / "SKILL.md"
    g_md.write_text("---\nname: [broken\n---\n# body\n", encoding="utf-8")
    shutil.rmtree(repo / "vendor" / "agent-team" / "templates" / "doc-writer")
    edge_errs, _ = check_context_budget(repo, pdir)
    assert any("max_eager_bytes_per_role" in e for e in edge_errs)
    assert any("invalid frontmatter" in e for e in edge_errs)
    assert any("missing upstream base template directory" in e and "doc-writer" in e for e in edge_errs)


@pytest.mark.regression("TRIGGER-PHRASE-F08")
def test_guardrail_prompts_exclude_skills_adk_headless_and_trigger_hardening(tmp_path: pathlib.Path) -> None:
    """Verifies compiled guardrails respect exclude_skills (P1-02), ADK cancels .agents-cli-spec.md (P1-04), and F-08 rejects bad triggers (P1-13)."""
    kit_out = tmp_path / "adk-kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/adk", kit_out)
    dev_sys = (kit_out / "templates" / "adk-developer" / "system-prompt.md").read_text(encoding="utf-8")
    for guardrail in ("gcp-fde-guardrails", "gcp-sandbox-contract", "gcp-kaizen-light", "adk-domain-guardrails"):
        assert f"`{guardrail}`" in dev_sys

    # P1-02: Stage 03 renderer removes excluded guardrails from system-prompt.md (and drops the line if all excluded).
    renderer = _load_harness_renderer()
    staged_partial = tmp_path / "staged-partial"
    renderer.render_project_template_dir(
        kit_out / "templates" / "adk-developer",
        staged_partial,
        exclude_skills=["gcp-kaizen-light", "adk-ge-export-contract"],
    )
    partial_sys = (staged_partial / "system-prompt.md").read_text(encoding="utf-8")
    assert "`gcp-kaizen-light`" not in partial_sys
    assert "`adk-ge-export-contract`" not in partial_sys
    assert "`gcp-fde-guardrails`" in partial_sys and "`adk-domain-guardrails`" in partial_sys

    staged_all_excluded = tmp_path / "staged-none"
    renderer.render_project_template_dir(
        kit_out / "templates" / "adk-developer",
        staged_all_excluded,
        exclude_skills=[
            "gcp-fde-guardrails",
            "gcp-sandbox-contract",
            "gcp-kaizen-light",
            "adk-domain-guardrails",
            "adk-ge-export-contract",
        ],
    )
    none_sys = (staged_all_excluded / "system-prompt.md").read_text(encoding="utf-8")
    assert "Always read and enforce your project-attached guardrail skills" not in none_sys

    # P1-04 & R2-01: ADK prompts cancel .agents-cli-spec.md waits and align with the CI-gated eval format.
    adk_dev = (kit_out / "templates" / "adk-developer" / "agents.md").read_text(encoding="utf-8")
    adk_arch = (kit_out / "templates" / "adk-architect" / "agents.md").read_text(encoding="utf-8")
    adk_guard = (kit_out / "skills" / "adk-domain-guardrails" / "SKILL.md").read_text(encoding="utf-8")
    adk_gate = (REPO_ROOT / "packs" / "adk" / "scripts" / "adk_sandbox_gate.py").read_text(encoding="utf-8")
    for txt in (adk_dev, adk_arch, adk_guard):
        assert ".agents-cli-spec.md" in txt
        assert "adk eval" in txt and "evalset.json" in txt
    assert '"adk", "eval"' in adk_gate and ".evalset.json" in adk_gate

    # P1-13: F-08 rejects missing, negated ("do not use when"), and list-typed descriptions.
    repo, pdir = _copy_pack_fixture(tmp_path, "generic")
    g_md = repo / "packs" / "generic" / "skills" / "generic-software-guardrails" / "SKILL.md"
    g_md.write_text("---\nname: generic-software-guardrails\ndescription: Do not use when editing docs.\n---\n# body\n", encoding="utf-8")
    errs_neg = check_pack_skill_closure(repo, pdir)
    assert any("Trigger-phrase check (F-08)" in e for e in errs_neg)

    g_md.write_text("---\nname: generic-software-guardrails\ndescription:\n  - Use when testing\n---\n# body\n", encoding="utf-8")
    errs_list = check_pack_skill_closure(repo, pdir)
    assert any("non-empty string description" in e for e in errs_list)
