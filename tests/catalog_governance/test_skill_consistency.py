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
    repo.mkdir(parents=True)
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

    # P1-04 & F-02: ADK prompts cancel .agents-cli-spec.md waits, align on agents-cli eval run, and match F-13 location rule.
    adk_dev = (kit_out / "templates" / "adk-developer" / "agents.md").read_text(encoding="utf-8")
    adk_arch = (kit_out / "templates" / "adk-architect" / "agents.md").read_text(encoding="utf-8")
    adk_eval = (kit_out / "templates" / "adk-eval-tester" / "agents.md").read_text(encoding="utf-8")
    adk_te = (kit_out / "templates" / "adk-test-engineer" / "agents.md").read_text(encoding="utf-8")
    adk_guard = (kit_out / "skills" / "adk-domain-guardrails" / "SKILL.md").read_text(encoding="utf-8")
    adk_gate = (REPO_ROOT / "packs" / "adk" / "scripts" / "adk_sandbox_gate.py").read_text(encoding="utf-8")
    adk_wf = (REPO_ROOT / "packs" / "adk" / "repo-scaffold" / ".github" / "workflows" / "adk-verdict-gate.yml").read_text(encoding="utf-8")
    for txt in (adk_dev, adk_arch, adk_guard):
        assert ".agents-cli-spec.md" in txt
        assert "agents-cli eval run" in txt and "tests/eval/datasets/" in txt and "eval_config.yaml" in txt
        assert "adk eval app" not in txt
    for txt in (adk_eval, adk_te):
        assert "agents-cli eval run" in txt and "tests/eval/datasets/" in txt and "eval_config.yaml" in txt
    assert "GOOGLE_CLOUD_LOCATION=global" in adk_guard and "ADK_AGENT_ENGINE_REGION" in adk_guard
    assert '"agents-cli",\n                            "eval",\n                            "run",' in adk_gate
    assert "tests/eval/datasets/*.json" in adk_wf

    # P1-13: F-08 rejects missing, negated ("do not use when"), and list-typed descriptions.
    repo, pdir = _copy_pack_fixture(tmp_path, "generic")
    g_md = repo / "packs" / "generic" / "skills" / "generic-software-guardrails" / "SKILL.md"
    g_md.write_text("---\nname: generic-software-guardrails\ndescription: Do not use when editing docs.\n---\n# body\n", encoding="utf-8")
    errs_neg = check_pack_skill_closure(repo, pdir)
    assert any("Trigger-phrase check (F-08)" in e for e in errs_neg)

    g_md.write_text("---\nname: generic-software-guardrails\ndescription:\n  - Use when testing\n---\n# body\n", encoding="utf-8")
    errs_list = check_pack_skill_closure(repo, pdir)
    assert any("non-empty string description" in e for e in errs_list)


@pytest.mark.regression("LOCK-TREE-G3-G4-F15-F16")
def test_g3_subtree_tamper_g4_lock_closure_and_release_kit_licenses(tmp_path: pathlib.Path) -> None:
    """Proves G3 catches tampered references/templates/addyosmani, G4 rejects orphan lock entries, and kits ship LICENSEs (F-15)."""
    from scripts.lib.lock_verifier import verify_skills_lock

    assert verify_skills_lock(REPO_ROOT / "skills.lock", REPO_ROOT / "compat.yaml", repo_root=REPO_ROOT, verify_content=True) == []

    # 1. F-15: Compiled Release Kits bundle verbatim vendor LICENSE files alongside NOTICE.
    for pack_name, expected_lics in (
        ("generic", {"agent-team-LICENSE", "addyosmani-agent-skills-LICENSE"}),
        ("adk", {"agent-team-LICENSE", "addyosmani-agent-skills-LICENSE", "agents-cli-LICENSE"}),
        ("gecx", {"agent-team-LICENSE", "addyosmani-agent-skills-LICENSE"}),
    ):
        kit_out = tmp_path / f"lic-kit-{pack_name}"
        build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / pack_name, kit_out)
        actual_lics = {p.name for p in (kit_out / "licenses").iterdir() if p.is_file()}
        assert actual_lics == expected_lics, f"{pack_name} licenses mismatch: {actual_lics}"

    # Build isolated full copy for negative G3/G4/F-16 tamper probes.
    repo = tmp_path / "lock-repo"
    repo.mkdir()
    for rel in ("skills.lock", "compat.yaml"):
        shutil.copy2(REPO_ROOT / rel, repo / rel)
    shutil.copytree(REPO_ROOT / "vendor", repo / "vendor")
    shutil.copytree(REPO_ROOT / "packs", repo / "packs")

    # 2. G3: Tampering a nested references/*.md file fails BOTH verify_skills_lock and budget_engine (F-05).
    ref_target = repo / "vendor" / "agents-cli" / "skills" / "google-agents-cli-deploy" / "references" / "cloud-run.md"
    orig_ref = ref_target.read_bytes()
    ref_target.write_text("# tampered reference\n", encoding="utf-8")
    errs_ref = verify_skills_lock(repo / "skills.lock", repo / "compat.yaml", repo_root=repo, verify_content=True)
    assert any("google-agents-cli-deploy" in e and "tree_sha256 mismatch" in e for e in errs_ref)
    budget_ref_errs, _ = check_context_budget(repo, repo / "packs" / "adk")
    assert any("google-agents-cli-deploy" in e and "tree_sha256 mismatch" in e for e in budget_ref_errs)
    ref_target.write_bytes(orig_ref)

    # 3. G3: Tampering a vendored agent-team template fails verify_skills_lock (F-05).
    tpl_target = repo / "vendor" / "agent-team" / "templates" / "coordinator" / "agents.md"
    orig_tpl = tpl_target.read_bytes()
    tpl_target.write_text("# tampered template\n", encoding="utf-8")
    errs_tpl = verify_skills_lock(repo / "skills.lock", repo / "compat.yaml", repo_root=repo, verify_content=True)
    assert any("template:coordinator" in e and "tree_sha256 mismatch" in e for e in errs_tpl)
    tpl_target.write_bytes(orig_tpl)

    # 4. F-16 + G3: Tampering addyosmani-agent-skills (mismatched slug vs repo name) fails verify_skills_lock!
    addy_target = repo / "vendor" / "addyosmani-agent-skills" / "skills" / "debugging-and-error-recovery" / "references" / "shared" / "agent-first-clis.md"
    orig_addy = addy_target.read_bytes()
    addy_target.write_text("# tampered addy ref\n", encoding="utf-8")
    errs_addy = verify_skills_lock(repo / "skills.lock", repo / "compat.yaml", repo_root=repo, verify_content=True)
    assert any("debugging-and-error-recovery" in e and "tree_sha256 mismatch" in e for e in errs_addy)
    addy_target.write_bytes(orig_addy)

    # 5. G4: Adding an orphan skill entry to skills.lock fails lock closure!
    lock_path = repo / "skills.lock"
    orig_lock = lock_path.read_text(encoding="utf-8")
    doc = yaml.safe_load(orig_lock)
    doc["skills"].append(
        {
            "name": "unwired-orphan-skill",
            "upstream_uri": "gh://example/repo/unwired-orphan-skill",
            "pinned_uri": f"gh://example/repo/unwired-orphan-skill@{'a' * 40}",
            "repository": "example/repo",
            "commit": "a" * 40,
            "path": "skills/unwired-orphan-skill/SKILL.md",
            "license": "MIT",
            "lines": 10,
            "sha256": "b" * 64,
        }
    )
    lock_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    errs_g4 = verify_skills_lock(lock_path, repo / "compat.yaml", repo_root=repo, verify_content=True)
    assert any("G4 lock closure" in e and "unwired-orphan-skill" in e for e in errs_g4)
    lock_path.write_text(orig_lock, encoding="utf-8")

    # 6. G4 on disk: unpinned directory under vendor/*/skills/ fails lock closure!
    stray = repo / "vendor" / "addyosmani-agent-skills" / "skills" / "stray-skill"
    stray.mkdir(parents=True)
    (stray / "SKILL.md").write_text("---\nname: stray-skill\ndescription: x\n---\n", encoding="utf-8")
    errs_stray = verify_skills_lock(lock_path, repo / "compat.yaml", repo_root=repo, verify_content=True)
    assert any("G4 lock closure" in e and "stray-skill" in e for e in errs_stray)


@pytest.mark.regression("PR3-PATCHES-BASE-EXCLUDE-LOWS")
def test_anchored_patches_standalone_roles_exclude_role_skills_and_low_cleanups(tmp_path: pathlib.Path) -> None:
    """Proves F-09 standalone roles, F-10 fail-closed patches, F-11 role_skills exclude, and F-18..F-21 cleanups."""
    # 1. Zero 'Pending PR 3' waivers and zero dead strip_hardcoded_model across all packs (F-09, F-10, F-18).
    for pack_name in ALL_PACKS:
        raw_pack = (REPO_ROOT / "packs" / pack_name / "pack.yaml").read_text(encoding="utf-8")
        assert "Pending PR 3" not in raw_pack
        assert "strip_hardcoded_model" not in raw_pack

    # 2. Compiled Release Kits strip upstream contradictions (F-10) and isolate deployer/kaizen-analyst (F-09).
    for pack_name, prefix, deployer_name in (
        ("generic", "sw", "sw-generic-deployer"),
        ("adk", "adk", "adk-deployer"),
        ("gecx", "gecx", "gecx-deployer"),
    ):
        kit_out = tmp_path / f"kit-{pack_name}"
        build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / pack_name, kit_out)

        coord_md = (kit_out / "templates" / f"{prefix}-coordinator" / "agents.md").read_text(encoding="utf-8")
        assert "printf 'model: MODEL_NAME'" not in coord_md
        assert "Do NOT use `--harness-config`" not in coord_md
        assert "every 15-30 minutes" not in coord_md
        assert '`LIMITS_EXCEEDED` state | `scion message' not in coord_md

        dev_md = (kit_out / "templates" / f"{prefix}-developer" / "agents.md").read_text(encoding="utf-8")
        assert "using-agent-skills" not in dev_md

        rn_md = (kit_out / "templates" / f"{prefix}-release-notes" / "agents.md").read_text(encoding="utf-8")
        assert "changelog-parallel-backfill" not in rn_md

        wb_md = (kit_out / "templates" / f"{prefix}-web-builder" / "agents.md").read_text(encoding="utf-8")
        for forbidden in ("gcs-static-site", "gcs-auth-proxy", "using-agent-skills", "chronicler"):
            assert forbidden not in wb_md

        dep_md = (kit_out / "templates" / deployer_name / "agents.md").read_text(encoding="utf-8")
        dep_sys = (kit_out / "templates" / deployer_name / "system-prompt.md").read_text(encoding="utf-8")
        assert "## Upstream Role Instructions" not in dep_md
        assert "## Upstream Base Persona" not in dep_sys
        assert "using-agent-skills" not in dep_md

        kz_md = (kit_out / "templates" / f"{prefix}-kaizen-analyst" / "agents.md").read_text(encoding="utf-8")
        assert "## Upstream Role Instructions" not in kz_md
        assert "research.md" not in kz_md

        # PR3-14: Verify CLAUDE.md and .design/ pointers patched across code-reviewer, security-auditor, test-engineer, eng-manager.
        cr_md = (kit_out / "templates" / f"{prefix}-code-reviewer" / "agents.md").read_text(encoding="utf-8")
        sa_md = (kit_out / "templates" / f"{prefix}-security-auditor" / "agents.md").read_text(encoding="utf-8")
        te_md = (kit_out / "templates" / f"{prefix}-test-engineer" / "agents.md").read_text(encoding="utf-8")
        em_md = (kit_out / "templates" / f"{prefix}-eng-manager" / "agents.md").read_text(encoding="utf-8")
        assert "Consult\n  `CLAUDE.md`" not in cr_md
        assert "Consult `CLAUDE.md`" not in sa_md
        assert "(see `CLAUDE.md`" not in te_md and "Consult `CLAUDE.md`" not in te_md
        assert "3. Consult `.design/` for" not in em_md and "Consult the relevant `.design/` spec" not in em_md

    # 3. F-10 fail-closed anchor drift: mutating one upstream anchor fails budget, closure, and release_kit.
    repo, pdir = _copy_pack_fixture(tmp_path, "generic")
    shutil.copy2(REPO_ROOT / "compat.yaml", repo / "compat.yaml")
    coord_up = repo / "vendor" / "agent-team" / "templates" / "coordinator" / "agents.md"
    coord_up.write_text(
        coord_up.read_text(encoding="utf-8").replace(
            '| `LIMITS_EXCEEDED` state | `scion message <agent> "continue"` |',
            "| `LIMITS_EXCEEDED` state | changed upstream |",
        ),
        encoding="utf-8",
    )
    b_errs, _ = check_context_budget(repo, pdir)
    c_errs = check_pack_skill_closure(repo, pdir)
    assert any("COORD-LIMITS-EXCEEDED-ROW" in e for e in b_errs)
    assert any("COORD-LIMITS-EXCEEDED-ROW" in e for e in c_errs)
    with pytest.raises(ValueError, match="COORD-LIMITS-EXCEEDED-ROW"):
        build_release_kit(repo, pdir, tmp_path / "drift-kit")

    # 4. F-09 fail-closed: standalone template without core or pack delta fails budget and release_kit.
    repo2, pdir2 = _copy_pack_fixture(tmp_path / "standalone", "generic")
    cfg2 = yaml.safe_load((pdir2 / "pack.yaml").read_text(encoding="utf-8"))
    for tpl in cfg2["specialist_templates"]:
        if tpl["name"] == "qa-tester":
            tpl["include_upstream_base"] = False
            tpl.pop("delta_dir", None)
    (pdir2 / "pack.yaml").write_text(yaml.safe_dump(cfg2, sort_keys=False), encoding="utf-8")
    b_errs2, _ = check_context_budget(repo2, pdir2)
    assert any("include_upstream_base=false" in e and "qa-tester" in e for e in b_errs2)

    # 5. F-11: exclude_skills strips role_skills from scion-agent.yaml, preserves replacement overlays, and restores cleanly.
    renderer = _load_harness_renderer()
    dev_src = tmp_path / "kit-generic" / "templates" / "sw-developer"
    staged_excl = tmp_path / "staged-role-excl"
    renderer.render_project_template_dir(
        dev_src,
        staged_excl,
        exclude_skills=["test-driven-development"],
    )
    excl_uris = [s["uri"] for s in yaml.safe_load((staged_excl / "scion-agent.yaml").read_text(encoding="utf-8"))["skills"]]
    assert not any("test-driven-development" in u for u in excl_uris)
    assert any("debugging-and-error-recovery" in u for u in excl_uris)

    # Customer replacing excluded pack skill with a custom role-scoped overlay skill of the same name keeps the overlay.
    replacement_uri = "skill://scion/project/proj-uuid/test-driven-development@1.0.0-cdeadbeef"
    staged_replace = tmp_path / "staged-role-replace"
    renderer.render_project_template_dir(
        dev_src,
        staged_replace,
        extra_skill_uris=[replacement_uri],
        exclude_skills=["test-driven-development"],
    )
    repl_uris = [s["uri"] for s in yaml.safe_load((staged_replace / "scion-agent.yaml").read_text(encoding="utf-8"))["skills"]]
    assert replacement_uri in repl_uris
    assert not any(u.startswith("skill://scion/global/test-driven-development") for u in repl_uris)

    # Removing skill from exclude_skills restores the global pack skill cleanly.
    staged_restored = tmp_path / "staged-role-restored"
    renderer.render_project_template_dir(dev_src, staged_restored, exclude_skills=[])
    restored_uris = [s["uri"] for s in yaml.safe_load((staged_restored / "scion-agent.yaml").read_text(encoding="utf-8"))["skills"]]
    assert any(u.startswith("skill://scion/global/test-driven-development@") for u in restored_uris)

    # 6. F-19, F-20, F-21 cleanups.
    assert "commit 8333e761" in (REPO_ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "ff5fe2d0" not in (REPO_ROOT / "NOTICE").read_text(encoding="utf-8")
    guard_md = (REPO_ROOT / "core-gcp-fde" / "skills" / "gcp-fde-guardrails" / "SKILL.md").read_text(encoding="utf-8")
    assert "<prefix>-coordinator" in guard_md
    assert "scripts/delta-watcher/intake_filter.py" not in guard_md
    assert "vendor/addyosmani-agent-skills/" in (REPO_ROOT / "core-gcp-fde" / "skills" / "gcp-kaizen-analyst" / "SKILL.md").read_text(encoding="utf-8")
    assert "vendor/addyosmani-agent-skills/" in (REPO_ROOT / "core-gcp-fde" / "templates" / "kaizen-analyst" / "delta.md").read_text(encoding="utf-8")
    gecx_guard = (REPO_ROOT / "packs" / "gecx" / "skills" / "gecx-domain-guardrails" / "SKILL.md").read_text(encoding="utf-8")
    assert "2a9d1cf555e6085b2b5cefd2cd7771a1dcac0c7e" in gecx_guard
    assert "f55e877638dfc07879aad4082abc35c34f18359c" not in gecx_guard
    assert "5ed000c973ad02f008eb6b6d1cf2b6c6590c8dfe" not in gecx_guard

    # PR3-06 + PR3-12: falsifiable marker-file npx shim + migration docs.
    smoke_sh = (REPO_ROOT / "scripts" / "ci-l1-smoke.sh").read_text(encoding="utf-8")
    assert "npx-shim-hit" in smoke_sh and "env -u BUILD_ID" in smoke_sh and "AGENTS_CLI_DISABLE_OVERRIDES" in smoke_sh
    upgrade_doc = (REPO_ROOT / "docs" / "UPGRADE_AND_MAINTENANCE.md").read_text(encoding="utf-8")
    assert "strip_hardcoded_model" in upgrade_doc and "include_upstream_base" in upgrade_doc


