"""Regression tests for optional, brownfield-safe lightweight SDD preset (sdd.mode: none | lite).

Covers the 00/01/10/11 github_preset x sdd matrix, lean/full effective-role ownership, all 3 packs,
5-copy verdict-gate DISALLOWED parity (with real GNU grep -Ev replay), ci_gate=auto preservation on
human-edited sdd-gate workflows, monorepo single-workflow sharing and opt-out, sibling-wide starter
PR template union (R2-01), AGENTS.md 2048-byte UTF-8 compaction and overflow guard, the real
extracted require-mini-spec 6-step stdlib parser, deep-merge truth table, specs_root validation and
symlink containment, emit --pr Mini-Spec body + manual heredoc, leading-ID Knowledge Plane drift
warnings, brownfield spec detection, best_effort hosting, doctor/prereqs ruleset guidance, and
shallow Release Kit container layout execution.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any
from unittest import mock

import pytest
import yaml

from scripts.lib.ci_gate import inspect_managed_workflow, resolve_effective_ci_gate
from scripts.lib.doctor_github import check_github_control_plane
from scripts.lib.github_preset import (
    MINI_SPEC_TEMPLATE,
    PR_TEMPLATE_REL,
    known_starter_pr_templates,
    render_pr_template,
)
from scripts.lib.onboard_emitter import emit_layer3_overlay
from scripts.lib.onboard_factory_v2 import merge_factory_v2_config
from scripts.lib.onboard_git_ops import _build_manual_cmds, _onboarding_pr_body
from scripts.lib.onboard_parsers import detect_knowledge_sources, detect_sdd_framework
from scripts.lib.onboard_scanner import scan_repository_facts
from scripts.lib.onboard_summary import build_blueprint_summary, render_blueprint_markdown
from scripts.lib.onboard_validator import FACTORY_BLOCK_MAX_BYTES, measure_factory_block_bytes, validate_factory_repo
from scripts.lib.prereqs_generator import generate_prereqs_plan
from scripts.lib.prereqs_renderer import render_access_request_markdown
from scripts.lib.release_kit import RELEASE_KIT_LIB_ALLOWLIST
from scripts.lib.schema_validator import validate_against_schema
from scripts.lib.sdd_preset import (
    SDD_GATE_CHECK_NAME,
    SDD_GATE_HEADER_PACK,
    SDD_GATE_WORKFLOW_REL,
    find_existing_sdd_workflows,
    render_sdd_conventions_section,
    render_sdd_gate_workflow,
    validate_sdd_preset,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "schemas" / "factory.schema.json"
SCHEMAS_DIR = REPO_ROOT / "schemas"
VALID_MINI_SPEC = (
    "## Mini-Spec\n"
    "- **Goal:** Add deterministic retry backoff for webhook delivery.\n"
    "- **Non-goals:** None (no exclusions).\n"
    "- **Verified contracts:** docs/api-contract.md and schemas/webhook.json.\n"
    "- **Acceptance criteria:** Unit tests verify 3 retries and dead-letter handoff.\n"
    "- **Verification commands:** `pytest -q tests/test_webhook.py`\n"
)


def _base_profile(**overrides: Any) -> dict[str, Any]:
    """Builds a minimal valid schema_version 2 generic profile for SDD preset tests."""
    profile: dict[str, Any] = {
        "schema_version": "2",
        "slug": "demo-app",
        "pack": "generic",
        "pack_version": "0.12.0",
        "confirmed_by": "Test Owner <owner@example.com>",
        "mode": "sandbox-direct",
        "deploy_target": "none",
        "diversity_profile": "single-family",
        "autonomy": "supervised",
        "git_support_tier": "native_github",
        "mission": "Build and verify a sample repository.",
        "non_goals": ["No external partner portal in V0."],
        "invariants": ["Zero real customer data in fixtures."],
        "git_flow": {
            "base_branch": "main",
            "branch_pattern": "feat/<issue>-<slug>",
            "commit_convention": "conventional-commits",
            "ci_platform": "none",
            "workflows": [],
            "has_codeowners": False,
        },
        "commands": {
            "lint": "ruff check .",
            "test": "pytest -q",
        },
        "roster": {
            "preset": "lean",
            "enabled_roles": [
                "coordinator",
                "developer",
                "code-reviewer",
                "security-auditor",
                "test-engineer",
                "kaizen-analyst",
            ],
            "disabled_roles": [],
            "max_wip": 3,
            "reviewer_replicas": 1,
        },
    }
    profile.update(overrides)
    return profile


def _extract_sdd_gate_script() -> tuple[dict[str, Any], str]:
    """Parses render_sdd_gate_workflow() and returns the YAML document and extracted Python script."""
    doc = yaml.safe_load(render_sdd_gate_workflow().decode("utf-8"))
    run_block = str(doc["jobs"][SDD_GATE_CHECK_NAME]["steps"][0]["run"])
    match = re.search(r"python3 -I - <<'PYEOF'\n(.*)\nPYEOF", run_block, re.DOTALL)
    assert match, run_block
    return doc, match.group(1)


def _run_sdd_gate(
    body: str,
    *,
    title: str = "feat: sample",
    author: str = "octocat",
    event_file: pathlib.Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Executes the real extracted require-mini-spec script in isolated Python 3 mode."""
    import json as _json

    _, script = _extract_sdd_gate_script()
    env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_EVENT_PATH", "PR_BODY", "PR_TITLE", "PR_AUTHOR")}
    if event_file is not None:
        event_file.write_text(
            _json.dumps({"pull_request": {"body": body, "title": title, "user": {"login": author}}}),
            encoding="utf-8",
        )
        env["GITHUB_EVENT_PATH"] = str(event_file)
    else:
        env.update({"PR_BODY": body, "PR_TITLE": title, "PR_AUTHOR": author})
    return subprocess.run([sys.executable, "-I", "-c", script], env=env, capture_output=True, text=True, check=False, timeout=15)


@pytest.mark.regression("SDD-PRESET-LITE")
@pytest.mark.parametrize(
    ("gp", "sdd_mode"),
    [("none", "none"), ("none", "lite"), ("issue-driven", "none"), ("issue-driven", "lite")],
)
def test_preset_matrix_00_01_10_11_and_omitted_default(tmp_path: pathlib.Path, gp: str, sdd_mode: str) -> None:
    """Confirm all four github_preset x sdd.mode combinations emit exact templates, workflows, and SKILL sections."""
    prof = _base_profile()
    prof["git_flow"]["github_preset"] = gp
    if sdd_mode == "lite":
        prof["sdd"] = {"mode": "lite", "specs_root": "docs/specs"}
    else:
        prof["sdd"] = {"mode": "none"}

    summary = build_blueprint_summary(prof, repo_dir=tmp_path)
    md = render_blueprint_markdown(summary)
    if sdd_mode == "lite":
        assert SDD_GATE_WORKFLOW_REL in summary["planned_outputs"]
        assert PR_TEMPLATE_REL in summary["planned_outputs"]
        assert "require-mini-spec" in md
        assert "merge_group" in md
        assert "overlay-sync" in md

    res = emit_layer3_overlay(tmp_path, prof, profile_schema_path=SCHEMA_PATH)
    assert res["sdd_mode"] == sdd_mode
    saved = yaml.safe_load((tmp_path / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    if sdd_mode == "none":
        assert "sdd" not in saved
        assert not (tmp_path / SDD_GATE_WORKFLOW_REL).exists()
        assert res["sdd_check_name"] == ""
    else:
        assert saved["sdd"] == {"mode": "lite", "specs_root": "docs/specs"}
        assert (tmp_path / SDD_GATE_WORKFLOW_REL).is_file()
        assert res["sdd_check_name"] == SDD_GATE_CHECK_NAME
        info = inspect_managed_workflow(tmp_path / SDD_GATE_WORKFLOW_REL, rel_path=SDD_GATE_WORKFLOW_REL)
        assert info["is_managed"] is True
        assert info["pack"] == SDD_GATE_HEADER_PACK
        assert info["gate_kind"] == "sdd-gate"

    pr_tpl = tmp_path / PR_TEMPLATE_REL
    want_issue = gp == "issue-driven"
    want_sdd = sdd_mode == "lite"
    if not (want_issue or want_sdd):
        assert not pr_tpl.exists()
    else:
        assert pr_tpl.read_text(encoding="utf-8") == render_pr_template(want_issue, want_sdd)

    skill = (tmp_path / "skills" / "demo-app-repo-conventions" / "SKILL.md").read_text(encoding="utf-8")
    agents = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    if want_sdd:
        expected_sec = "## 4. Spec-Driven Development (`lite`)" if want_issue else "## 3. Spec-Driven Development (`lite`)"
        assert expected_sec in skill
        assert MINI_SPEC_TEMPLATE.strip() in skill
        assert "docs/specs" in agents
    else:
        assert "Spec-Driven Development" not in skill
        assert "SDD (`lite`)" not in agents

    assert validate_factory_repo(tmp_path, schemas_dir=SCHEMAS_DIR)["ok"] is True


@pytest.mark.regression("SDD-PRESET-LITE")
def test_effective_role_ownership_for_lean_and_full_rosters() -> None:
    """Confirm render_sdd_conventions_section keys on effective enabled roles and never names disabled roles."""
    lean = _base_profile(sdd={"mode": "lite"})
    lean_txt = render_sdd_conventions_section(lean)
    assert "`developer` updates contracts" in lean_txt
    assert "`coordinator` links dispatch briefs" in lean_txt
    assert "`architect`" not in lean_txt
    assert "`eng-manager`" not in lean_txt
    assert "`qa-tester`" not in lean_txt

    lean_plus = _base_profile(sdd={"mode": "lite"})
    lean_plus["roster"]["enabled_roles"].append("architect")
    assert "`architect` updates contracts" in render_sdd_conventions_section(lean_plus)

    full = _base_profile(
        sdd={"mode": "lite"},
        roster={
            "preset": "full",
            "enabled_roles": [
                "coordinator", "developer", "code-reviewer", "security-auditor",
                "test-engineer", "architect", "eng-manager", "qa-tester", "kaizen-analyst",
            ],
            "disabled_roles": ["doc-writer"],
            "max_wip": 3,
            "reviewer_replicas": 1,
        },
    )
    full_txt = render_sdd_conventions_section(full)
    assert "`architect` updates contracts" in full_txt
    assert "`eng-manager` links dispatch briefs" in full_txt
    assert "`developer` maintains repository docs." in full_txt
    assert "`doc-writer`" not in full_txt
    assert "`qa-tester` maps Level 2 evidence" in full_txt


@pytest.mark.regression("SDD-PRESET-LITE")
def test_sdd_gate_workflow_static_and_parser_corpus() -> None:
    """Verify static workflow hardening and execute the real 6-step Mini-Spec parser against adversarial inputs."""
    doc, script = _extract_sdd_gate_script()
    assert doc["permissions"] == {}
    assert "paths" not in doc["on"]["pull_request"]
    job = doc["jobs"][SDD_GATE_CHECK_NAME]
    assert job["permissions"] == {}
    cond = str(job["if"])
    assert "github.event.pull_request.user.login != 'dependabot[bot]'" in cond
    assert "github.event.pull_request.user.login != 'renovate[bot]'" in cond
    assert "github.actor" not in cond
    assert "user.type" not in cond
    step = job["steps"][0]
    assert "PR_BODY" not in (step.get("env") or {})
    assert "GITHUB_EVENT_PATH" in script
    assert "${{" not in str(step["run"])
    assert "${{" not in script

    valid_cases = [
        (VALID_MINI_SPEC, "feat: retry", "dev1"),
        (VALID_MINI_SPEC.replace("\n", "\r\n"), "feat: crlf", "dev1"),
        (VALID_MINI_SPEC.replace("- **", "* "), "feat: asterisks", "dev1"),
        (
            "## mini-spec <!-- trailing comment -->\n"
            "### Details\n"
            "- Goal: Handle `<!--` comments inside inline code.\n"
            "- Non-goals: None (no exclusions).\n"
            "- Verified contracts: SPEC.md\n"
            "- Acceptance criteria: Parser keeps inline code.\n"
            "- Verification commands: <pytest -q>\n",
            "feat: edge valid",
            "dev1",
        ),
        ("Reverts octo/demo#42\n\nExtra context.\n", 'Revert "feat: old change"', "dev1"),
        ("no mini spec needed for bot", "chore(deps): bump", "dependabot[bot]"),
        ("no mini spec needed for bot", "chore(deps): bump", "renovate[bot]"),
    ]
    for body, title, author in valid_cases:
        proc = _run_sdd_gate(body, title=title, author=author)
        assert proc.returncode == 0, (title, proc.stdout, proc.stderr)

    def _with_goal(val: str) -> str:
        return VALID_MINI_SPEC.replace("Add deterministic retry backoff for webhook delivery.", val)

    invalid_cases = [
        ("", "feat: empty"),
        ("## Summary\nNo mini-spec here.\n", "feat: missing heading"),
        (VALID_MINI_SPEC.replace("## Mini-Spec", "＃＃ Mini-Spec"), "feat: fullwidth heading"),
        ("```markdown\n" + VALID_MINI_SPEC + "```\n", "feat: fenced backticks"),
        ("   ```markdown\n" + VALID_MINI_SPEC + "   ```\n", "feat: indented 3-space fence"),
        ("~~~\n" + VALID_MINI_SPEC + "~~~\n", "feat: tilde fence"),
        ("````\n```\n" + VALID_MINI_SPEC + "````\n", "feat: 4-tick fence not closed by 3"),
        ("<!--\n" + VALID_MINI_SPEC + "-->\n", "feat: html comment"),
        ("<!-- unterminated\n" + VALID_MINI_SPEC, "feat: unterminated html comment"),
        (VALID_MINI_SPEC.replace("- **Goal:** Add deterministic retry backoff for webhook delivery.\n", ""), "feat: missing goal"),
        ("Reverts #42\n", 'Revert "feat: bad body"'),
        ("Reverts octo/demo#42\n", "feat: not a revert title"),
    ]
    for bad_val in (
        "",
        "   ",
        "<!-- hidden -->",
        "TBD",
        "**TBD**",
        "**TBD.**",
        "**TBD**!",
        "_n/a_",
        "`todo`",
        "todo   later",
        "na",
        "none",
        "tba",
        "fixme",
        "placeholder",
        "x",
        "\u200bTBD\u200b",
        "ＴＢＤ",
        "-",
        "–",
        "—",
        "??",
        "...",
        "<single-line objective>",
        "`<single-line objective>`",
        "<single-line objective>.",
    ):
        invalid_cases.append((_with_goal(bad_val), f"feat: bad goal {bad_val!r}"))

    for body, title in invalid_cases:
        proc = _run_sdd_gate(body, title=title)
        assert proc.returncode == 1, (title, proc.stdout, proc.stderr)
        assert "## Mini-Spec" in proc.stdout


@pytest.mark.regression("SDD-PRESET-LITE")
def test_human_edited_or_crlf_sdd_gate_keeps_ci_gate_auto_at_l1_only(tmp_path: pathlib.Path) -> None:
    """Confirm human-edited or CRLF factory-sdd-gate.yml is preserved and never flips ci_gate=auto to none (F-01)."""
    prof = _base_profile(sdd={"mode": "lite"})
    emit_layer3_overlay(tmp_path, prof, profile_schema_path=SCHEMA_PATH)
    wf = tmp_path / SDD_GATE_WORKFLOW_REL
    raw = wf.read_bytes()

    # CRLF checkout stays managed with zero diff.
    wf.write_bytes(raw.replace(b"\n", b"\r\n"))
    assert inspect_managed_workflow(wf, rel_path=SDD_GATE_WORKFLOW_REL)["is_managed"] is True

    # Human edit is preserved and excluded from unmanaged_workflows.
    edited = raw.decode("utf-8") + "# custom org tweak\n"
    wf.write_text(edited, encoding="utf-8")
    res2 = emit_layer3_overlay(tmp_path, prof, profile_schema_path=SCHEMA_PATH)
    assert wf.read_text(encoding="utf-8") == edited
    assert SDD_GATE_WORKFLOW_REL in res2["preserved_sdd_workflows"]
    assert res2["resolved_ci_gate"] == "l1-only"
    assert res2["superseded_managed_workflows"] == []
    assert resolve_effective_ci_gate(tmp_path, prof)["unmanaged_workflows"] == []
    assert find_existing_sdd_workflows(tmp_path) == [SDD_GATE_WORKFLOW_REL]


@pytest.mark.regression("SDD-PRESET-LITE")
def test_monorepo_shared_sdd_gate_and_sibling_wide_pr_template_union(tmp_path: pathlib.Path) -> None:
    """Verify F-02 single core/sdd-gate sharing and R2-01 sibling-wide PR template union + ownership guard."""
    (tmp_path / "apps" / "a").mkdir(parents=True)
    (tmp_path / "apps" / "b").mkdir(parents=True)

    # R2-01: Byte-identical starter PR template when neither preset was previously active stays untouched.
    pre_repo = tmp_path / "pre"
    pre_repo.mkdir()
    (pre_repo / ".github").mkdir()
    (pre_repo / PR_TEMPLATE_REL).write_text(render_pr_template(True, False), encoding="utf-8")
    res_pre = emit_layer3_overlay(pre_repo, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)
    assert res_pre["pr_template_action"] == "preserved"
    assert (pre_repo / PR_TEMPLATE_REL).read_text(encoding="utf-8") == render_pr_template(True, False)
    assert any(PR_TEMPLATE_REL in n for n in res_pre["preserved_github_files"])

    # Sibling A enables issue-driven -> emits (True, False).
    prof_a = _base_profile(slug="svc-a", pack="generic", monorepo={"enabled": True, "subdir": "apps/a", "agent_prefix": "aa"})
    prof_a["git_flow"]["github_preset"] = "issue-driven"
    emit_layer3_overlay(tmp_path, prof_a, profile_schema_path=SCHEMA_PATH)
    assert (tmp_path / PR_TEMPLATE_REL).read_text(encoding="utf-8") == render_pr_template(True, False)

    # Sibling B (mixed pack adk) enables sdd=lite -> upgrades starter to (True, True) preserving A's Closes #.
    prof_b = _base_profile(
        slug="svc-b",
        pack="adk",
        deploy_target="cloud-run",
        monorepo={"enabled": True, "subdir": "apps/b", "agent_prefix": "bb"},
        sdd={"mode": "lite", "specs_root": "apps/b/specs"},
    )
    res_b = emit_layer3_overlay(tmp_path, prof_b, profile_schema_path=SCHEMA_PATH)
    assert res_b["pr_template_action"] == "updated"
    assert (tmp_path / PR_TEMPLATE_REL).read_text(encoding="utf-8") == render_pr_template(True, True)
    assert (tmp_path / SDD_GATE_WORKFLOW_REL).is_file()

    # Sibling A enables sdd=lite too -> zero diff on shared factory-sdd-gate.yml.
    prof_a_sdd = {**prof_a, "sdd": {"mode": "lite"}}
    dry_a = emit_layer3_overlay(tmp_path, prof_a_sdd, profile_schema_path=SCHEMA_PATH, dry_run=True)
    assert SDD_GATE_WORKFLOW_REL not in dry_a["diffs"]
    emit_layer3_overlay(tmp_path, prof_a_sdd, profile_schema_path=SCHEMA_PATH)

    # Sibling B opts out of sdd -> no git rm (A still active) and PR template stays (True, True).
    prof_b_off = {**prof_b, "sdd": {"mode": "none"}}
    res_b_off = emit_layer3_overlay(tmp_path, prof_b_off, profile_schema_path=SCHEMA_PATH)
    assert res_b_off["superseded_managed_workflows"] == []
    assert (tmp_path / PR_TEMPLATE_REL).read_text(encoding="utf-8") == render_pr_template(True, True)

    # Sibling A opts out of sdd (keeping issue-driven) -> prints git rm for sdd-gate and downgrades template to (True, False).
    prof_a_nosdd = {**prof_a, "sdd": {"mode": "none"}}
    res_a_nosdd = emit_layer3_overlay(tmp_path, prof_a_nosdd, profile_schema_path=SCHEMA_PATH)
    assert any(s["command"] == f"git rm {SDD_GATE_WORKFLOW_REL}" for s in res_a_nosdd["superseded_managed_workflows"])
    assert (tmp_path / PR_TEMPLATE_REL).read_text(encoding="utf-8") == render_pr_template(True, False)
    assert len(known_starter_pr_templates()) == 4


@pytest.mark.regression("SDD-PRESET-LITE")
def test_sdd_deep_merge_truth_table_and_replace_existing(tmp_path: pathlib.Path) -> None:
    """Lock the full plan §4.2 deep-merge truth table including --replace-existing git rm hint preservation."""
    from scripts.lib.onboard_factory_v2 import SEED_PROVENANCE_KEY, compute_config_seed_provenance

    cfg_path = tmp_path / ".factory" / "factory.yaml"
    emit_layer3_overlay(tmp_path, _base_profile(sdd={"mode": "lite", "specs_root": "docs/specs"}), profile_schema_path=SCHEMA_PATH)
    assert (tmp_path / SDD_GATE_WORKFLOW_REL).is_file()

    # Unseeded omitted draft preserves sdd + specs_root.
    merged, _, notes, _ = merge_factory_v2_config(tmp_path, _base_profile(), factory_dir_rel=".factory", conv_dir_rel="skills/demo-app-repo-conventions")
    assert merged["sdd"] == {"mode": "lite", "specs_root": "docs/specs"}
    assert any("sdd" in n for n in notes)

    # Unseeded partial {mode: lite} preserves specs_root with note.
    merged2, _, notes2, _ = merge_factory_v2_config(tmp_path, _base_profile(sdd={"mode": "lite"}), factory_dir_rel=".factory", conv_dir_rel="skills/demo-app-repo-conventions")
    assert merged2["sdd"] == {"mode": "lite", "specs_root": "docs/specs"}
    assert any("specs_root" in n for n in notes2)

    # Explicit specs_root: null clears specs_root.
    merged3, _, _, _ = merge_factory_v2_config(tmp_path, _base_profile(sdd={"mode": "lite", "specs_root": None}), factory_dir_rel=".factory", conv_dir_rel="skills/demo-app-repo-conventions")
    assert merged3["sdd"] == {"mode": "lite"}

    # Explicit mode: none opts out and omits sdd.
    merged4, _, _, _ = merge_factory_v2_config(tmp_path, _base_profile(sdd={"mode": "none"}), factory_dir_rel=".factory", conv_dir_rel="skills/demo-app-repo-conventions")
    assert "sdd" not in merged4

    # Seeded draft with sdd omitted applies verbatim (omits sdd).
    prov = compute_config_seed_provenance(tmp_path, cfg_path)
    seeded = _base_profile()
    seeded[SEED_PROVENANCE_KEY] = prov
    merged5, _, _, _ = merge_factory_v2_config(tmp_path, seeded, factory_dir_rel=".factory", conv_dir_rel="skills/demo-app-repo-conventions")
    assert "sdd" not in merged5

    # --replace-existing omits sdd while still capturing disk was_active for git rm hint.
    res_rep = emit_layer3_overlay(tmp_path, _base_profile(), profile_schema_path=SCHEMA_PATH, replace_existing=True)
    assert "sdd" not in yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert any(s["command"] == f"git rm {SDD_GATE_WORKFLOW_REL}" for s in res_rep["superseded_managed_workflows"])


@pytest.mark.regression("SDD-PRESET-LITE")
def test_sdd_specs_root_validation_containment_and_symlink_escape(tmp_path: pathlib.Path) -> None:
    """Confirm strict sdd.specs_root pattern, monorepo.subdir containment, and symlink escape refusal."""
    for bad in ("..", ".", "-specs", "docs/-x", "docs/specs/", "./specs", "docs/my specs", "docs/@a", "docs/specs\n", "a" * 161, ""):
        prof = _base_profile(sdd={"mode": "lite", "specs_root": bad})
        assert validate_sdd_preset(prof), bad
        if bad not in ("docs/specs\n", ""):
            assert validate_against_schema(prof, SCHEMA_PATH), bad

    # Monorepo containment (including legacy trailing slash on subdir).
    mono_bad = _base_profile(
        monorepo={"enabled": True, "subdir": "apps/web/", "agent_prefix": "web"},
        sdd={"mode": "lite", "specs_root": "apps/api/specs"},
    )
    assert any("monorepo.subdir" in e for e in validate_sdd_preset(mono_bad))
    mono_ok = _base_profile(
        monorepo={"enabled": True, "subdir": "apps/web/", "agent_prefix": "web"},
        sdd={"mode": "lite", "specs_root": "apps/web/specs"},
    )
    assert validate_sdd_preset(mono_ok) == []

    # Symlink escape rejected when repo is supplied.
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "specs").symlink_to(outside)
    assert validate_sdd_preset(_base_profile(sdd={"mode": "lite", "specs_root": "specs"}), repo=repo)


@pytest.mark.regression("SDD-PRESET-LITE")
def test_agents_md_2048_byte_guard_with_sdd_ascii_ptbr_and_cjk(tmp_path: pathlib.Path) -> None:
    """Confirm borderline AGENTS.md with sdd=lite compacts cleanly and oversized PT-BR/CJK fails closed (F-06)."""
    invs = [f"Invariant {i} " + ("a" * 200) for i in range(5)]
    ngs = [f"NonGoal {i} " + ("b" * 225) for i in range(3)]
    prof = _base_profile(invariants=invs, non_goals=ngs, sdd={"mode": "lite"})
    prof["git_flow"]["github_preset"] = "issue-driven"
    ok_repo = tmp_path / "ok"
    ok_repo.mkdir()
    res = emit_layer3_overlay(ok_repo, prof, profile_schema_path=SCHEMA_PATH)
    assert res["agents_md_compacted"] is True
    merged = (ok_repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "sdd:lite (Skill §4)" in merged
    assert (measure_factory_block_bytes(merged) or 0) <= FACTORY_BLOCK_MAX_BYTES
    assert validate_factory_repo(ok_repo, schemas_dir=SCHEMAS_DIR)["ok"] is True

    for tag, ch in (("ptbr", "ç"), ("cjk", "規")):
        repo_big = tmp_path / f"big-{tag}"
        repo_big.mkdir()
        prof_big = _base_profile(
            invariants=[f"Inv{i} " + (ch * 200) for i in range(5)],
            non_goals=[f"Ng{i} " + (ch * 200) for i in range(3)],
            sdd={"mode": "lite"},
        )
        with pytest.raises(ValueError, match="2048 bytes"):
            emit_layer3_overlay(repo_big, prof_big, profile_schema_path=SCHEMA_PATH)
        assert not (repo_big / "AGENTS.md").exists()


@pytest.mark.regression("SDD-PRESET-LITE")
def test_verdict_gate_disallowed_accepts_sdd_matrix_with_real_gnu_grep(tmp_path: pathlib.Path) -> None:
    """Replay all 5 verdict-gate DISALLOWED regexes with GNU grep -Ev across 3 packs and 00/01/10/11 (F-12)."""
    wf_files = {
        "generic": REPO_ROOT / "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml",
        "adk": REPO_ROOT / "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml",
        "gecx": REPO_ROOT / "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml",
    }
    patterns_by_pack: dict[str, list[str]] = {}
    normalized: set[str] = set()
    for pack, path in wf_files.items():
        pats = re.findall(r"DISALLOWED=\"\$\(grep -Ev '([^']+)'", path.read_text(encoding="utf-8"))
        assert len(pats) == (1 if pack == "gecx" else 2)
        patterns_by_pack[pack] = pats
        for pat in pats:
            normalized.add(pat.replace(f"{pack}-verdict-gate\\.yml", "PACK-verdict-gate\\.yml"))
    assert len(normalized) == 1

    for pack, dt in (("generic", "none"), ("adk", "cloud-run"), ("gecx", "ces")):
        for gp in ("none", "issue-driven"):
            for sdd_mode in ("none", "lite"):
                repo = tmp_path / f"{pack}-{gp}-{sdd_mode}"
                repo.mkdir()
                prof = _base_profile(pack=pack, deploy_target=dt)
                prof["git_flow"]["ci_gate"] = "verdict-gate"
                prof["git_flow"]["github_preset"] = gp
                if sdd_mode == "lite":
                    prof["sdd"] = {"mode": "lite"}
                res = emit_layer3_overlay(repo, prof, profile_schema_path=SCHEMA_PATH, dry_run=True)
                payload = "\n".join(res["would_emit_files"]) + "\n"
                for pat in patterns_by_pack[pack]:
                    chk = subprocess.run(["grep", "-Ev", pat], input=payload, text=True, capture_output=True, check=False)
                    assert chk.stdout == "", (pack, gp, sdd_mode, chk.stdout)
        for hostile in (".github/workflows/factory-sdd-gate.yml.bak", ".github/workflows/evil.yml", "src/app.py"):
            chk = subprocess.run(["grep", "-Ev", patterns_by_pack[pack][0]], input=hostile + "\n", text=True, capture_output=True, check=False)
            assert chk.stdout.strip() == hostile


@pytest.mark.regression("SDD-PRESET-LITE")
def test_onboarding_pr_body_manual_heredoc_and_cli_wiring(tmp_path: pathlib.Path) -> None:
    """Confirm emit --pr passes require-mini-spec and manual fallback commands use single-quoted heredoc (F-15)."""
    body_lite = _onboarding_pr_body("demo-app", sdd_mode="lite")
    proc = _run_sdd_gate(body_lite, title="chore(factory): onboard demo-app")
    assert proc.returncode == 0, proc.stdout

    cmds = _build_manual_cmds("chore/factory-onboarding-demo-app", "main", "demo-app", [".factory/factory.yaml"], "native_github", sdd_mode="lite")
    pr_cmd = cmds[-1]
    assert "--body-file - <<'EOF'" in pr_cmd
    assert "## Mini-Spec" in pr_cmd
    assert "--body \"" not in pr_cmd

    # Verify factory_onboard.py CLI passes sdd_mode into open_onboarding_pr.
    import importlib.util

    spec = importlib.util.spec_from_file_location("factory_onboard_cli", REPO_ROOT / "core-gcp-fde" / "scripts" / "factory_onboard.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    draft_path = tmp_path / "draft.yaml"
    draft_path.write_text(yaml.safe_dump(_base_profile(sdd={"mode": "lite"})), encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    with mock.patch.object(mod, "open_onboarding_pr", return_value={"status": "skipped", "reason": "test"}) as m_pr:
        rc = mod.main(["emit", "--repo", str(repo), "--profile", str(draft_path), "--pr", "--json"])
    assert rc == 0
    assert m_pr.call_args.kwargs["sdd_mode"] == "lite"


@pytest.mark.regression("SDD-PRESET-LITE")
def test_leading_id_drift_warning_brownfield_detection_and_best_effort(tmp_path: pathlib.Path) -> None:
    """Verify F-18 leading-ID drift warning (ignoring prose refs), brownfield spec detection, and best_effort host."""
    repo = tmp_path / "repo"
    (repo / "specs").mkdir(parents=True)
    (repo / "specs" / "core.md").write_text("# Core\n", encoding="utf-8")
    (repo / "openspec" / "specs").mkdir(parents=True)
    (repo / "openspec" / "specs" / "auth.md").write_text("# Auth\n", encoding="utf-8")
    (repo / "openspec" / "changes" / "wip").mkdir(parents=True)
    (repo / "openspec" / "changes" / "wip" / "delta.md").write_text("# Transient\n", encoding="utf-8")
    (repo / ".specify" / "memory").mkdir(parents=True)
    (repo / ".specify" / "memory" / "constitution.md").write_text("# Const\n", encoding="utf-8")

    ks = detect_knowledge_sources(repo)
    assert "specs/core.md" in ks
    assert "openspec/specs/auth.md" in ks
    assert ".specify/memory/constitution.md" in ks
    assert not any("openspec/changes" in p for p in ks)
    assert detect_sdd_framework(repo) == "openspec"
    scan = scan_repository_facts(repo, pack="generic")
    assert scan["detected_sdd_framework"] == "openspec"

    prof = _base_profile(
        sdd={"mode": "lite"},
        requirements=[{"id": "REQ-001", "summary": "First requirement summary.", "acceptance_criteria": ["Passes test."]}],
        decisions=[{"id": "ADR-001", "title": "Choice", "status": "accepted", "decision": "Use SQLite for local tests."}],
    )
    emit_layer3_overlay(repo, prof, profile_schema_path=SCHEMA_PATH)
    saved = yaml.safe_load((repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert "specs/core.md" in saved["knowledge_sources"]
    assert "openspec/specs/auth.md" in saved["knowledge_sources"]

    # Prose cross-reference to REQ-999 must NOT trigger a drift warning.
    req_md = repo / ".factory" / "knowledge" / "requirements.md"
    req_md.write_text(req_md.read_text(encoding="utf-8") + "\nSee REQ-999 and ADR-999 in prose.\n", encoding="utf-8")
    rep_clean = validate_factory_repo(repo, schemas_dir=SCHEMAS_DIR)
    assert rep_clean["ok"] is True
    assert not any("ID drift" in w for w in rep_clean["warnings"])

    # Leading definition REQ-002 triggers a non-blocking warning.
    req_md.write_text(req_md.read_text(encoding="utf-8") + "\n## REQ-002: Added in markdown only\n", encoding="utf-8")
    rep_drift = validate_factory_repo(repo, schemas_dir=SCHEMAS_DIR)
    assert rep_drift["ok"] is True
    assert any("REQ-002" in w and "ID drift" in w for w in rep_drift["warnings"])

    # best_effort host: valid, no factory-sdd-gate.yml, no .github/PULL_REQUEST_TEMPLATE.md, honest note in SKILL.md.
    be_repo = tmp_path / "be"
    be_repo.mkdir()
    be_prof = _base_profile(git_support_tier="best_effort", sdd={"mode": "lite"})
    res_be = emit_layer3_overlay(be_repo, be_prof, profile_schema_path=SCHEMA_PATH)
    assert res_be["sdd_mode"] == "lite"
    assert res_be["sdd_check_name"] == ""
    assert not (be_repo / SDD_GATE_WORKFLOW_REL).exists()
    assert not (be_repo / PR_TEMPLATE_REL).exists()
    assert "not emitted on this host" in (be_repo / "skills" / "demo-app-repo-conventions" / "SKILL.md").read_text(encoding="utf-8")

    # native_github with non-GitHub-Actions ci_platform skips factory-sdd-gate.yml while keeping sdd=lite valid.
    gl_repo = tmp_path / "gl"
    gl_repo.mkdir()
    gl_prof = _base_profile(sdd={"mode": "lite"})
    gl_prof["git_flow"]["ci_platform"] = "gitlab-ci"
    res_gl = emit_layer3_overlay(gl_repo, gl_prof, profile_schema_path=SCHEMA_PATH)
    assert res_gl["sdd_mode"] == "lite"
    assert res_gl["sdd_check_name"] == ""
    assert not (gl_repo / SDD_GATE_WORKFLOW_REL).exists()


@pytest.mark.regression("SDD-PRESET-LITE")
def test_doctor_prereqs_grill_and_shallow_release_kit_layout(tmp_path: pathlib.Path) -> None:
    """Verify doctor/prereqs ruleset guidance, 2-block/8-question grill bank, allowlist, and shallow kit import."""
    assert "sdd_preset.py" in RELEASE_KIT_LIB_ALLOWLIST
    prof = _base_profile(sdd={"mode": "lite"})
    prof["git_flow"]["github_preset"] = "issue-driven"

    plan = generate_prereqs_plan(REPO_ROOT, prof, topology="1-project", hub_project_id="demo-hub")
    assert plan["identity"]["recommended_hygiene_checks"] == ["require-linked-issue", "require-mini-spec"]
    md = render_access_request_markdown(plan)
    assert "require-linked-issue" in md
    assert "require-mini-spec" in md
    assert "merge_group" in md

    # Doctor warns offline, passes when live ruleset requires both checks.
    off_checks = {c["name"]: c for c in check_github_control_plane(profile=prof)}
    assert off_checks["github_hygiene_ruleset_checks"]["status"] == "warn"
    assert "require-mini-spec" in off_checks["github_hygiene_ruleset_checks"]["detail"]

    def _fake_get(url: str, _hdrs: dict[str, str]) -> tuple[int, dict[str, str], Any]:
        if url.endswith("/rules/branches/main"):
            return 200, {}, [
                {"type": "pull_request", "parameters": {"dismiss_stale_reviews_on_push": True, "require_last_push_approval": True, "require_code_owner_review": True}},
                {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "require-linked-issue"}, {"context": "require-mini-spec"}]}},
            ]
        return 404, {}, {}

    live_checks = {
        c["name"]: c
        for c in check_github_control_plane(profile=prof, github_repo="octo/demo", github_token="test-token-value", github_get_fn=_fake_get)
    }
    assert live_checks["github_hygiene_ruleset_checks"]["status"] == "pass"

    # Grill bank stays strictly 2 blocks / 8 questions.
    grill = yaml.safe_load((REPO_ROOT / "core-gcp-fde" / "data" / "grill-questions.yaml").read_text(encoding="utf-8"))
    qs = grill["questions"]
    assert len(qs) == 8
    assert {q["block"] for q in qs} == {"po", "engineering"}
    by_id = {q["id"]: q["prompt"] for q in qs}
    assert "sdd.mode" in by_id["roster_preset"]
    assert "sdd" in by_id["conventions_and_hazards"]

    # Shallow container layout subprocess probe using RELEASE_KIT_LIB_ALLOWLIST.
    shallow = tmp_path / "opt"
    lib_dir = shallow / "scripts" / "lib"
    lib_dir.mkdir(parents=True)
    for mod_name in RELEASE_KIT_LIB_ALLOWLIST:
        shutil.copy2(REPO_ROOT / "scripts" / "lib" / mod_name, lib_dir / mod_name)
    (shallow / "schemas").mkdir()
    shutil.copy2(SCHEMA_PATH, shallow / "schemas" / "factory.schema.json")
    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from scripts.lib.sdd_preset import render_sdd_gate_workflow, validate_sdd_preset; "
        "assert validate_sdd_preset({'sdd': {'mode': 'lite', 'specs_root': 'docs/specs'}}) == []; "
        "assert b'core/sdd-gate' in render_sdd_gate_workflow()"
    )
    res = subprocess.run([sys.executable, "-c", probe, str(shallow)], capture_output=True, text=True, check=False, timeout=15)
    assert res.returncode == 0, res.stderr


@pytest.mark.regression("SDD-PRESET-LITE")
def test_sdd_crlf_strict_mode_split_ruleset_and_symlinked_repo_path(tmp_path: pathlib.Path) -> None:
    """Verify CRLF PR template preservation, strict sdd validation, unrelated sibling skip, and symlinked repo paths."""
    from scripts.lib.github_preset import plan_shared_pr_template, render_pr_template

    # 1. Strict sdd validation rejects explicit null/empty/uppercase mode to match schemas/factory.schema.json.
    for bad in ({"sdd": None}, {"sdd": {"mode": None}}, {"sdd": {"mode": ""}}, {"sdd": {"mode": "LITE"}}, {"sdd": {"mode": True}}):
        assert validate_sdd_preset(bad), bad

    # 2. CRLF starter PR template stays CRLF when upgraded in place; unrelated none/none sibling does not rewrite it.
    repo = tmp_path / "real-repo"
    (repo / ".github").mkdir(parents=True)
    (repo / PR_TEMPLATE_REL).write_bytes(render_pr_template(True, False).replace("\n", "\r\n").encode("utf-8"))
    prof_both = _base_profile(sdd={"mode": "lite"})
    prof_both["git_flow"]["github_preset"] = "issue-driven"
    upd = plan_shared_pr_template(repo, prof_both, existing_github_preset="issue-driven")
    assert upd["action"] == "updated" and upd["emit_file"] is not None
    assert b"\r\n## Mini-Spec\r\n" in upd["emit_file"][1]

    (repo / ".factory" / "sib-a").mkdir(parents=True)
    (repo / ".factory" / "sib-a" / "factory.yaml").write_text(
        yaml.safe_dump({"git_support_tier": "native_github", "sdd": {"mode": "lite"}}), encoding="utf-8"
    )
    prof_idle = _base_profile()
    idle = plan_shared_pr_template(repo, prof_idle, current_config_rel=".factory/sib-b/factory.yaml")
    assert idle["action"] == "none" and idle["emit_file"] is None

    # 3. Symlinked repo path handles leading-ID drift warnings without relative_to ValueError.
    shutil.rmtree(repo / ".factory" / "sib-a")
    emit_layer3_overlay(
        repo,
        _base_profile(
            sdd={"mode": "lite"},
            requirements=[{"id": "REQ-001", "summary": "First requirement summary.", "acceptance_criteria": ["Passes test cleanly."]}],
        ),
        profile_schema_path=SCHEMA_PATH,
    )
    req_md = repo / ".factory" / "knowledge" / "requirements.md"
    req_md.write_text(req_md.read_text(encoding="utf-8") + "\n## REQ-009: Extra\n", encoding="utf-8")
    alias = tmp_path / "repo-link"
    alias.symlink_to(repo)
    rep = validate_factory_repo(alias, schemas_dir=SCHEMAS_DIR)
    assert rep["ok"] is True and any("REQ-009" in w for w in rep["warnings"])

    # 4. Doctor merges split ruleset + classic branch protection contexts when one hygiene check lives in each.
    def _split_get(url: str, _hdrs: dict[str, str]) -> tuple[int, dict[str, str], Any]:
        if url.endswith("/rules/branches/main"):
            return 200, {}, [
                {"type": "pull_request", "parameters": {"dismiss_stale_reviews_on_push": True, "require_last_push_approval": True, "require_code_owner_review": True}},
                {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "require-linked-issue"}]}},
            ]
        if url.endswith("/branches/main/protection"):
            return 200, {}, {"required_status_checks": {"contexts": ["require-mini-spec"]}}
        return 404, {}, {}

    checks = {
        c["name"]: c
        for c in check_github_control_plane(profile=prof_both, github_repo="octo/demo", github_token="test-token-value", github_get_fn=_split_get)
    }
    assert checks["github_hygiene_ruleset_checks"]["status"] == "pass"

    # 5. Summary markdown distinguishes preserved existing SDD workflow from manual-only verification.
    from scripts.lib.onboard_summary import build_blueprint_summary, render_blueprint_markdown

    bf = tmp_path / "bf"
    (bf / ".github" / "workflows").mkdir(parents=True)
    (bf / ".github" / "workflows" / "custom-sdd-gate.yml").write_text("name: Custom SDD\n", encoding="utf-8")
    md = render_blueprint_markdown(build_blueprint_summary(_base_profile(sdd={"mode": "lite"}), repo_dir=bf))
    assert "preserved existing workflow" in md


@pytest.mark.regression("SDD-PRESET-LITE")
def test_sdd_r2_verdict_gate_coexistence_f2_f3_f4_f5_f6_f7(tmp_path: pathlib.Path) -> None:
    """Cover PR #112 Round 1 adversarial fixes F1 through F7 (F1-F6 plus F7 parser subset)."""
    from scripts.lib.ci_gate import wrap_managed_workflow
    from scripts.lib.github_preset import render_pr_template
    from scripts.lib.onboard_summary import build_blueprint_summary, render_blueprint_markdown
    from scripts.lib.onboard_validator import measure_factory_block_bytes

    # F1: <pack>-verdict-gate.yml on disk (managed or human-edited) never blocks factory-sdd-gate.yml.
    for pack, dt in (("generic", "none"), ("adk", "cloud-run"), ("gecx", "ces")):
        r_upg = tmp_path / f"f1-upg-{pack}"
        r_upg.mkdir()
        p_none = _base_profile(pack=pack, deploy_target=dt)
        p_none["git_flow"]["ci_gate"] = "verdict-gate"
        emit_layer3_overlay(r_upg, p_none, profile_schema_path=SCHEMA_PATH)
        p_lite = _base_profile(pack=pack, deploy_target=dt, sdd={"mode": "lite"})
        p_lite["git_flow"]["ci_gate"] = "verdict-gate"
        res_upg = emit_layer3_overlay(r_upg, p_lite, profile_schema_path=SCHEMA_PATH)
        assert res_upg["sdd_check_name"] == "require-mini-spec", pack
        assert (r_upg / SDD_GATE_WORKFLOW_REL).is_file(), pack

        # Stale unmodified managed gate refreshes on Day-2 even when verdict-gate is human-edited.
        vg = r_upg / ".github" / "workflows" / f"{pack}-verdict-gate.yml"
        vg.write_text(vg.read_text(encoding="utf-8") + "\n# human edit\n", encoding="utf-8")
        stale = wrap_managed_workflow("core", "sdd-gate", "name: Old\n'on': push\njobs: {}\n")
        (r_upg / SDD_GATE_WORKFLOW_REL).write_bytes(stale)
        res_d2 = emit_layer3_overlay(r_upg, p_lite, profile_schema_path=SCHEMA_PATH)
        assert res_d2["sdd_check_name"] == "require-mini-spec", pack
        assert (r_upg / SDD_GATE_WORKFLOW_REL).read_bytes() == render_sdd_gate_workflow(), pack

    # Genuine preserved unmanaged SDD workflow is reflected honestly in SKILL.md.
    r_cust = tmp_path / "f1-custom"
    (r_cust / ".github" / "workflows").mkdir(parents=True)
    (r_cust / ".github" / "workflows" / "team-mini-spec.yml").write_text("name: Team\n", encoding="utf-8")
    emit_layer3_overlay(r_cust, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)
    assert "Preserved existing workflow" in (r_cust / "skills" / "demo-app-repo-conventions" / "SKILL.md").read_text(encoding="utf-8")

    # F2: only dedicated spec paths auto-register when knowledge_sources is omitted; PO pruning persists; summary discloses them.
    r_f2 = tmp_path / "f2"
    (r_f2 / "docs").mkdir(parents=True)
    (r_f2 / "docs" / "notes.md").write_text("# Notes\n", encoding="utf-8")
    (r_f2 / "specs").mkdir(parents=True)
    (r_f2 / "specs" / "api.md").write_text("# API\n", encoding="utf-8")
    (r_f2 / "README.md").write_text("# Demo\n", encoding="utf-8")
    p_pruned = _base_profile(sdd={"mode": "lite"}, knowledge_sources=["README.md"])
    emit_layer3_overlay(r_f2, p_pruned, profile_schema_path=SCHEMA_PATH)
    assert yaml.safe_load((r_f2 / ".factory" / "factory.yaml").read_text(encoding="utf-8"))["knowledge_sources"] == ["README.md"]

    r_f2_omit = tmp_path / "f2-omit"
    shutil.copytree(r_f2 / "docs", r_f2_omit / "docs")
    shutil.copytree(r_f2 / "specs", r_f2_omit / "specs")
    md_f2 = render_blueprint_markdown(build_blueprint_summary(_base_profile(sdd={"mode": "lite"}), repo_dir=r_f2_omit))
    assert "specs/api.md" in md_f2 and "docs/notes.md" not in md_f2
    emit_layer3_overlay(r_f2_omit, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)
    assert yaml.safe_load((r_f2_omit / ".factory" / "factory.yaml").read_text(encoding="utf-8"))["knowledge_sources"] == ["specs/api.md"]

    # F3: human PR template matching (False, False) stays preserved across repeated identical emits.
    r_f3 = tmp_path / "f3"
    (r_f3 / ".github").mkdir(parents=True)
    human_tpl = render_pr_template(False, False)
    (r_f3 / PR_TEMPLATE_REL).write_text(human_tpl, encoding="utf-8")
    assert emit_layer3_overlay(r_f3, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)["pr_template_action"] == "preserved"
    assert emit_layer3_overlay(r_f3, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)["pr_template_action"] == "preserved"
    assert (r_f3 / PR_TEMPLATE_REL).read_text(encoding="utf-8") == human_tpl

    # F4: keeping sdd=lite while switching to best_effort or gitlab-ci prints git rm for stale managed gate.
    for label, mod_fn in (
        ("be", lambda p: p.update(git_support_tier="best_effort")),
        ("gl", lambda p: p["git_flow"].update(ci_platform="gitlab-ci")),
    ):
        r_f4 = tmp_path / f"f4-{label}"
        r_f4.mkdir()
        emit_layer3_overlay(r_f4, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)
        p_next = _base_profile(sdd={"mode": "lite"})
        mod_fn(p_next)
        res_f4 = emit_layer3_overlay(r_f4, p_next, profile_schema_path=SCHEMA_PATH)
        assert any(item["path"] == SDD_GATE_WORKFLOW_REL for item in res_f4["superseded_managed_workflows"]), label

    # F5: schema-max profile fits inside 2048 UTF-8 prose bytes with sdd=lite alone and paired with issue-driven.
    for gp in ("none", "issue-driven"):
        r_f5 = tmp_path / f"f5-{gp}"
        r_f5.mkdir()
        p_max = _base_profile(
            sdd={"mode": "lite"},
            invariants=[f"{i} " + "A" * 237 for i in range(5)],
            non_goals=[f"{i} " + "B" * 237 for i in range(3)],
        )
        p_max["git_flow"]["github_preset"] = gp
        res_f5 = emit_layer3_overlay(r_f5, p_max, profile_schema_path=SCHEMA_PATH)
        assert res_f5["agents_md_compacted"] is True
        measured = measure_factory_block_bytes((r_f5 / "AGENTS.md").read_text(encoding="utf-8"))
        assert measured is not None and measured <= 2048, (gp, measured)

    # F6: ADR/REQ IDs inside fenced code blocks do not emit drift warnings.
    r_f6 = tmp_path / "f6"
    r_f6.mkdir()
    emit_layer3_overlay(
        r_f6,
        _base_profile(
            sdd={"mode": "lite"},
            decisions=[{"id": "ADR-001", "title": "Choice", "status": "accepted", "decision": "Use SQLite for local tests."}],
        ),
        profile_schema_path=SCHEMA_PATH,
    )
    dec_md = r_f6 / ".factory" / "knowledge" / "decisions.md"
    dec_md.write_text(dec_md.read_text(encoding="utf-8") + "\n```markdown\n- **ADR-999:** example\n```\n", encoding="utf-8")
    rep_f6 = validate_factory_repo(r_f6, schemas_dir=SCHEMAS_DIR)
    assert not any("ID drift" in w for w in rep_f6["warnings"])

    # F7 hardened subset: closing ATX hashes pass; Hangul filler, escaped placeholder, [TBD], and cross-paragraph stray backticks fail.
    assert _run_sdd_gate(VALID_MINI_SPEC.replace("## Mini-Spec", "## Mini-Spec ##")).returncode == 0
    for bad_body in (
        VALID_MINI_SPEC.replace("Add deterministic retry backoff for webhook delivery.", "\u3164"),
        VALID_MINI_SPEC.replace("Add deterministic retry backoff for webhook delivery.", "\\<single-line objective\\>"),
        VALID_MINI_SPEC.replace("Add deterministic retry backoff for webhook delivery.", "[TBD]"),
        f"note `\n\n<!--\n{VALID_MINI_SPEC}-->\n\n` end\n",
    ):
        assert _run_sdd_gate(bad_body).returncode == 1, bad_body


@pytest.mark.regression("SDD-PRESET-LITE")
def test_sdd_pr112_residual_r2_and_f7_f9_fixes(tmp_path: pathlib.Path) -> None:
    """Verify PR #112 residual LOW fixes: R2-1..R2-5, remaining F7 parser/event-path items, and F9 pr_body."""
    from scripts.lib.ci_gate import wrap_managed_workflow
    from scripts.lib.github_preset import render_pr_template
    from scripts.lib.onboard_git_ops import open_onboarding_pr
    from scripts.lib.onboard_summary import build_blueprint_summary

    # R2-1: opting out to empty union leaves owned starter untouched and prints git rm instead of writing (0, 0).
    r_r1 = tmp_path / "r2-1"
    r_r1.mkdir()
    emit_layer3_overlay(r_r1, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)
    before_tpl = (r_r1 / PR_TEMPLATE_REL).read_text(encoding="utf-8")
    assert before_tpl == render_pr_template(False, True)
    res_off = emit_layer3_overlay(r_r1, _base_profile(sdd={"mode": "none"}), profile_schema_path=SCHEMA_PATH)
    assert res_off["pr_template_action"] == "superseded"
    assert (r_r1 / PR_TEMPLATE_REL).read_text(encoding="utf-8") == before_tpl
    assert any(item["command"] == f"git rm {PR_TEMPLATE_REL}" for item in res_off["superseded_managed_workflows"])

    # R2-1 tier guard: best_effort -> best_effort never treats a pre-existing starter lookalike as owned.
    r_be = tmp_path / "r2-1-be"
    (r_be / ".github").mkdir(parents=True)
    human_01 = render_pr_template(False, True)
    (r_be / PR_TEMPLATE_REL).write_text(human_01, encoding="utf-8")
    emit_layer3_overlay(r_be, _base_profile(git_support_tier="best_effort", sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)
    res_be2 = emit_layer3_overlay(r_be, _base_profile(git_support_tier="best_effort", sdd={"mode": "none"}), profile_schema_path=SCHEMA_PATH)
    assert res_be2["pr_template_action"] == "none"
    assert not any(item["path"] == PR_TEMPLATE_REL for item in res_be2["superseded_managed_workflows"])

    # R2-2: unseeded Day-2 draft omitting knowledge_sources does not re-add pruned specs when on-disk config defines the key.
    r_r2 = tmp_path / "r2-2"
    (r_r2 / "specs").mkdir(parents=True)
    (r_r2 / "SPEC.md").write_text("# Spec\n", encoding="utf-8")
    (r_r2 / "specs" / "extra.md").write_text("# Extra\n", encoding="utf-8")
    emit_layer3_overlay(r_r2, _base_profile(sdd={"mode": "lite"}, knowledge_sources=["SPEC.md"]), profile_schema_path=SCHEMA_PATH)
    sum_r2 = build_blueprint_summary(_base_profile(sdd={"mode": "lite"}), repo_dir=r_r2)
    assert sum_r2["verification_and_toolchain"]["sdd"]["auto_added_specs"] == []
    emit_layer3_overlay(r_r2, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)
    assert yaml.safe_load((r_r2 / ".factory" / "factory.yaml").read_text(encoding="utf-8"))["knowledge_sources"] == ["SPEC.md"]

    # R2-3: human-edited generic-sdd-gate-l1-ci.yml and 'echo require-mini-spec-v2' do not block factory-sdd-gate.yml.
    r_r3 = tmp_path / "r2-3"
    (r_r3 / ".github" / "workflows").mkdir(parents=True)
    edited_l1 = wrap_managed_workflow("generic", "l1-only", "name: L1\n'on': push\njobs: {}\n").decode("utf-8") + "# edited\n"
    (r_r3 / ".github" / "workflows" / "generic-sdd-gate-l1-ci.yml").write_text(edited_l1, encoding="utf-8")
    (r_r3 / ".github" / "workflows" / "ci.yml").write_text(
        "name: CI\n'on': push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo require-mini-spec-v2\n",
        encoding="utf-8",
    )
    res_r3 = emit_layer3_overlay(r_r3, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)
    assert res_r3["sdd_check_name"] == "require-mini-spec"

    # R2-3 positive: anchored YAML job key 'require-mini-spec:' inside another workflow is still preserved.
    (r_r3 / SDD_GATE_WORKFLOW_REL).unlink()
    (r_r3 / ".github" / "workflows" / "ci.yml").write_text(
        "name: CI\n'on': pull_request\njobs:\n  require-mini-spec:\n    runs-on: ubuntu-latest\n    steps: []\n",
        encoding="utf-8",
    )
    res_r3_pos = emit_layer3_overlay(r_r3, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)
    assert res_r3_pos["sdd_check_name"] == ""
    assert ".github/workflows/ci.yml" in res_r3_pos["preserved_sdd_workflows"]

    # R2-4: human-edited factory-sdd-gate.yml says 'is not rewritten' in SKILL.md.
    r_r4 = tmp_path / "r2-4"
    (r_r4 / ".github" / "workflows").mkdir(parents=True)
    (r_r4 / SDD_GATE_WORKFLOW_REL).write_bytes(render_sdd_gate_workflow() + b"# human tweak\n")
    emit_layer3_overlay(r_r4, _base_profile(sdd={"mode": "lite"}), profile_schema_path=SCHEMA_PATH)
    skill_r4 = (r_r4 / "skills" / "demo-app-repo-conventions" / "SKILL.md").read_text(encoding="utf-8")
    assert "is not rewritten" in skill_r4

    # R2-5: two stray backticks inside the same paragraph cannot span an HTML comment block.
    assert _run_sdd_gate(f"note `\n<!--\n{VALID_MINI_SPEC}-->\n` end\n").returncode == 1

    # F7.1..F7.3: nested fence closing indent, mid-line unclosed '<!--', and stray backtick + inline `<!--` pass.
    assert _run_sdd_gate("1. step\n   ```bash\n   make\n     ```\n\n" + VALID_MINI_SPEC).returncode == 0
    assert _run_sdd_gate("Arrow a <!-- b in prose.\n\n" + VALID_MINI_SPEC).returncode == 0
    assert _run_sdd_gate("The ` char and `<!--` token.\n\n" + VALID_MINI_SPEC).returncode == 0
    # Unclosed line-start '<!--' still consumes trailing content fail-closed.
    assert _run_sdd_gate("<!-- unclosed block\n" + VALID_MINI_SPEC).returncode == 1

    # F7.4: body > 128 KiB UTF-8 (45k CJK chars) succeeds via GITHUB_EVENT_PATH without hitting execve env limits.
    huge_body = VALID_MINI_SPEC + "\n" + ("\u3042" * 45000)
    assert len(huge_body.encode("utf-8")) > 131072
    ev_path = tmp_path / "event.json"
    assert _run_sdd_gate(huge_body, event_file=ev_path).returncode == 0

    # F9: open_onboarding_pr exposes unescaped pr_body alongside manual_commands.
    r_f9 = tmp_path / "not-a-git-repo"
    r_f9.mkdir()
    pr_res = open_onboarding_pr(r_f9, "main", "demo-app", ["AGENTS.md"], sdd_mode="lite")
    assert "## Mini-Spec\n" in pr_res["pr_body"]
