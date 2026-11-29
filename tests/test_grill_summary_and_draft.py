"""Unit tests for upfront brownfield sanity check, explicit draft defaults, and Blueprint Summary sign-off."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import yaml

from scripts.lib.onboard_emitter import emit_layer3_overlay
from scripts.lib.onboard_questions import build_draft_profile
from scripts.lib.onboard_scanner import scan_repository_facts
from scripts.lib.onboard_summary import (
    build_blueprint_summary,
    render_blueprint_markdown,
    render_scan_sanity_check_markdown,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
ONBOARD_CLI = REPO_ROOT / "core-gcp-fde" / "scripts" / "factory_onboard.py"
PROFILE_SCHEMA = REPO_ROOT / "schemas" / "factory-profile.schema.json"
PINNED_IMG = "us-central1-docker.pkg.dev/demo/repo/generic-runtime@" + "sha256:" + ("a" * 64)


def _make_sample_brownfield_repo(root: pathlib.Path) -> pathlib.Path:
    """Creates a minimal brownfield Python + Docker repo with CI workflow and AGENTS.md."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text("[project]\nname = 'billing-api'\nrequires-python = '>=3.12'\n", encoding="utf-8")
    (root / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Team Rules\nKeep commits small.\n", encoding="utf-8")
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".github" / "workflows" / "ci.yml").write_text("name: ci\non: [push]\n", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (root / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/example-org/billing-api.git\n',
        encoding="utf-8",
    )
    return root


def test_scan_prefills_harnesses_models_limits_skills_and_brownfield_sanity_check(tmp_path: pathlib.Path) -> None:
    """Confirms scan exposes harnesses, model_routing, limits, pack skills, and Markdown sanity check."""
    repo = _make_sample_brownfield_repo(tmp_path / "billing-api")
    facts = scan_repository_facts(repo, pack="generic", roster_preset="lean")

    q_by_id = {q["id"]: q for q in facts["grill_questions"]}
    mode_prefill = q_by_id["cloud_and_models"]["prefilled_from_scan"]
    assert "harnesses" in mode_prefill
    assert "model_routing" in mode_prefill
    assert "limits" in mode_prefill
    assert "kaizen" in mode_prefill

    conv_prefill = q_by_id["conventions_and_hazards"]["prefilled_from_scan"]
    assert "gcp-fde-guardrails" in conv_prefill["pack_project_skills"]
    assert "overlay_skills" in conv_prefill
    assert "exclude_skills" in conv_prefill

    md = render_scan_sanity_check_markdown(facts)
    assert "Brownfield Discovery Sanity Check" in md
    assert "github" in md
    assert "AGENTS.md" in md
    assert "PO / Tech Lead Sanity Check" in md

    # Verify CLI `scan --summary` works on bare python without requiring jsonschema.
    proc = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(repo), "--pack", "generic", "--summary"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "# Brownfield Discovery Sanity Check" in proc.stdout
    assert "Stacks & Runtime Pins" in proc.stdout


def test_v2_draft_contains_explicit_cost_model_skill_fields_and_preserves_custom_overlays(tmp_path: pathlib.Path) -> None:
    """Confirms v2 draft exposes harnesses, model_routing, limits, kaizen, and emit preserves custom overlays."""
    repo = _make_sample_brownfield_repo(tmp_path / "billing-api")
    facts = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    draft = build_draft_profile(facts, pack="generic", roster_preset="lean", schema_version="2")

    for required_key in ("limits", "harnesses", "model_routing", "kaizen", "exclude_skills", "overlay_skills"):
        assert required_key in draft, f"Expected explicit '{required_key}' in v2 draft."

    draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Deliver deterministic billing API endpoints on Cloud Run.",
        "non_goals": ["No direct ERP database writes."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "overlay_skills": [{"dir": "skills/team-billing-rules", "version": "1.0.0"}],
        "exclude_skills": ["gcp-kaizen-light"],
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    emit_res = emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA)
    emitted_cfg = yaml.safe_load((repo / emit_res["config_path"]).read_text(encoding="utf-8"))
    overlay_dirs = {ov["dir"] for ov in emitted_cfg["overlay_skills"]}
    assert "skills/team-billing-rules" in overlay_dirs
    assert "skills/billing-api-repo-conventions" in overlay_dirs
    assert emitted_cfg["exclude_skills"] == ["gcp-kaizen-light"]


def test_blueprint_summary_supports_iterative_po_adjustments_and_shared_hub_warning(tmp_path: pathlib.Path) -> None:
    """Verifies `factory_onboard.py summary` reflects arbitrary post-summary PO edits and warns on existing_hub."""
    repo = _make_sample_brownfield_repo(tmp_path / "billing-api")
    facts = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    draft = build_draft_profile(facts, pack="generic", roster_preset="lean", schema_version="2")
    draft.update({
        "confirmed_by": "Ana Silva",
        "existing_hub": True,
        "mission": "Build a lightweight billing service on Cloud Run.",
        "non_goals": ["No legacy SOAP endpoints."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
    })

    # Round 1 summary before PO adjustments.
    draft_path = tmp_path / "factory-draft.yaml"
    draft_path.write_text(yaml.safe_dump(draft, sort_keys=False), encoding="utf-8")
    summary_r1 = build_blueprint_summary(draft, repo_dir=repo)
    assert summary_r1["cost_and_limits"]["shared_hub_limits_warning"] is not None
    assert summary_r1["brownfield_inferred"]["git_host"] == "github"
    assert "AGENTS.md" in summary_r1["brownfield_inferred"]["ai_files_detected"]

    # Round 2: PO adjusts models, thinking levels, cost limits, excluded skills, and overlay skills.
    draft["model_routing"] = {
        "default": {"harness": "antigravity-vertex", "model": "small", "thinking_level": 0},
        "coordinator": {"harness": "antigravity-vertex", "model": "large", "thinking_level": 10},
        "developer": {"harness": "antigravity-vertex", "model": "small", "thinking_level": 0},
    }
    draft["limits"] = {
        "default_max_duration": "15m",
        "default_max_turns": 12,
        "default_max_model_calls": 20,
        "auto_suspend_idle": True,
    }
    draft["exclude_skills"] = ["gcp-kaizen-light"]
    draft["overlay_skills"] = [{"dir": "skills/custom-domain-rules", "version": "1.0.0"}]
    draft_path.write_text(yaml.safe_dump(draft, sort_keys=False), encoding="utf-8")

    proc_md = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "summary", "--profile", str(draft_path), "--repo", str(repo)],
        capture_output=True,
        text=True,
        check=True,
    )
    md = proc_md.stdout
    assert "Brownfield Discovery Sanity Check" in md
    assert "| `coordinator` | `sw-coordinator` | `antigravity-vertex` | `large` | `10` |" in md
    assert "| `developer` | `sw-developer` | `antigravity-vertex` | `small` | `0` |" in md
    assert "max_duration=15m" in md and "max_turns=12" in md and "max_model_calls=20" in md
    assert "Shared-Hub Warning" in md
    assert "`skills/custom-domain-rules`" in md
    assert "`gcp-kaizen-light`" in md
    assert "Scion Platform Defaults (Read-Only Transparency" in md
    assert "inherited from Phase A platform-init" in md
    assert "`web.decisions`" in md
    assert "`hub.artifacts`" in md
    assert "`lifecycle.never_suspend`" in md
    assert "core.hooksPath=/dev/null" in md
    assert "Adjust Anything Before Emit" in md

    proc_json = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "summary", "--profile", str(draft_path), "--repo", str(repo), "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc_json.stdout)
    assert parsed["editable_before_signoff"] is True
    assert "gcp-kaizen-light" not in parsed["skills"]["project_skills"]
    assert parsed["skills"]["excluded_skills"] == ["gcp-kaizen-light"]
    assert "web.decisions" in parsed["scion_platform_defaults"]["hub_experiments"]
    assert "hub.artifacts" in parsed["scion_platform_defaults"]["hub_experiments"]
    assert "lifecycle.idle_suspend" in parsed["scion_platform_defaults"]["hub_experiments"]
    assert render_blueprint_markdown(parsed) == md

    # Dedicated Hub with intake enabled switches scope note and shows Delta Watcher 2-perm RBAC.
    draft["existing_hub"] = False
    draft["intake"]["enabled"] = True
    dedicated = build_blueprint_summary(draft, repo_dir=repo)
    assert dedicated["cost_and_limits"]["shared_hub_limits_warning"] is None
    assert "dedicated Hub" in dedicated["scion_platform_defaults"]["hub_scope_note"]
    assert "delta-watcher-messenger" in dedicated["scion_platform_defaults"]["project_and_container_defaults"]["delta_watcher_rbac"]


def test_factory_onboard_skill_enforces_sanity_check_summary_and_po_adjustment_loop() -> None:
    """Confirms core-gcp-fde/skills/factory-onboard/SKILL.md mandates sanity checks, sign-off, and mktemp draft hygiene."""
    skill_path = REPO_ROOT / "core-gcp-fde" / "skills" / "factory-onboard" / "SKILL.md"
    text = skill_path.read_text(encoding="utf-8")
    assert "Upfront Brownfield Discovery Sanity Check" in text
    assert "factory_onboard.py summary" in text
    assert "Allow Arbitrary Post-Summary Adjustments" in text
    assert "NEVER jump straight to `emit`" in text
    assert "mktemp -d" in text
    assert "sha256sum" in text
    assert len(text.splitlines()) <= 120


def test_summary_matches_emit_on_day2_overrides_and_supports_replace_existing(tmp_path: pathlib.Path) -> None:
    """Locks H3 sign-off parity and M6 unified Day-2 preservation across limits, kaizen, model_routing, and overlays."""
    repo = _make_sample_brownfield_repo(tmp_path / "billing-api")
    facts = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    draft = build_draft_profile(facts, pack="generic", roster_preset="lean", schema_version="2")
    draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Deliver deterministic billing API endpoints on Cloud Run.",
        "non_goals": ["No legacy SOAP writes."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA)

    # Simulate Day-2 operational edits across limits, kaizen, model_routing, overlays, and exclude_skills.
    cfg_path = repo / ".factory" / "factory.yaml"
    day2 = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    day2["limits"] = {
        "default_max_duration": "12h",
        "default_max_turns": 200,
        "default_max_model_calls": 500,
        "auto_suspend_idle": False,
    }
    day2["kaizen"]["enable_gcp_obs"] = True
    day2["model_routing"]["developer"] = {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 30}
    day2["overlay_skills"].append({"dir": "skills/legacy-extra", "version": "1.0.0"})
    day2["exclude_skills"] = ["gcp-kaizen-light"]
    cfg_path.write_text(yaml.safe_dump(day2, sort_keys=False), encoding="utf-8")

    # Re-running summary with unmodified draft defaults MUST match emit 100% and surface preserved Day-2 notes.
    summary = build_blueprint_summary(draft, repo_dir=repo)
    assert summary["cost_and_limits"]["limits"]["default_max_duration"] == "12h"
    assert summary["cost_and_limits"]["limits"]["auto_suspend_idle"] is False
    assert summary["cost_and_limits"]["kaizen"]["enable_gcp_obs"] is True
    dev_row = next(r for r in summary["roles_and_models"]["enabled"] if r["role"] == "developer")
    assert dev_row["model"] == "medium" and dev_row["thinking_level"] == 30
    assert "skills/legacy-extra" in summary["skills"]["overlay_skills"]
    assert summary["skills"]["excluded_skills"] == ["gcp-kaizen-light"]
    assert summary["preserved_day2_overrides"]
    md = render_blueprint_markdown(summary)
    assert "Day-2 Values Preserved from Existing factory.yaml" in md

    emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA)
    after_preserve = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert after_preserve["limits"] == summary["cost_and_limits"]["limits"]
    assert after_preserve["kaizen"]["enable_gcp_obs"] is True
    assert after_preserve["model_routing"]["developer"]["model"] == "medium"  # M6: cost tuning survived!

    # Passing replace_existing=True resets Day-2 values cleanly in BOTH summary and emit.
    summary_reset = build_blueprint_summary(draft, repo_dir=repo, replace_existing=True)
    assert summary_reset["cost_and_limits"]["limits"]["default_max_duration"] == "2h"
    assert summary_reset["cost_and_limits"]["kaizen"]["enable_gcp_obs"] is False
    assert summary_reset["preserved_day2_overrides"] == []
    emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA, replace_existing=True)
    after_reset = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert after_reset["limits"]["default_max_duration"] == "2h"
    assert after_reset["kaizen"]["enable_gcp_obs"] is False
    assert after_reset["exclude_skills"] == []


def test_markdown_sanitization_heavy_prefix_safe_types_and_cross_vendor_checks(tmp_path: pathlib.Path) -> None:
    """Locks M5 Markdown injection sanitization, L8 heavy-binary prefix parity, L9 safe parsing, and L12 cross-vendor."""
    repo = _make_sample_brownfield_repo(tmp_path / "sec-repo")
    evil_cmd = "pytest` | **Workspace Hazards & Warnings** | `0\n| **Injected** | `pwn` |\u202e\u200b"
    scan_facts = {
        "repo_path": str(repo),
        "stacks": ["python"],
        "runtime_versions": {"python": "3.12\n| injected |"},
        "monorepo": {"detected": False},
        "recommended_pack": {"pack": "generic"},
        "suggested_deploy_target": "none",
        "git_support_tier": "native_github",
        "git_flow": {"base_branch": "main", "ci_platform": "github-actions"},
        "tier_a": {"remote_host": "github", "ci_workflow_pointers": [], "task_wrappers": ["Makefile"]},
        "detected_binaries": ["python3"],
        "missing_binaries": [],
        "heavy_test_binaries": [],
        "commands": {"lint": "ruff check .", "test": evil_cmd, "build": "", "e2e": ""},
        "ai_files_detected": ["AGENTS.md"],
        "skill_collisions": [],
        "advisory_findings": [],
        "knowledge_sources": [],
    }
    sanity_md = render_scan_sanity_check_markdown(scan_facts)
    assert "\n| **Injected** |" not in sanity_md
    assert "\u202e" not in sanity_md and "\u200b" not in sanity_md
    assert "``" in sanity_md  # Adaptive backtick fence neutralized embedded backtick.

    # L8 + L9 + L12: heavy_test_binaries alone isolates prefix; string "false" parses False; bad max_wip warns;
    # cross-vendor with untouched cross-model draft auto-upgrades reviewer to claude-vertex, and explicit Gemini-only warns.
    facts = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    draft = build_draft_profile(facts, pack="generic", roster_preset="lean", schema_version="2")
    draft.update({
        "confirmed_by": "Ana Silva",
        "existing_hub": "false",
        "mission": "Deliver verified endpoints with browser checks.",
        "non_goals": ["No direct DB migrations."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": ["playwright"],
        "diversity_profile": "cross-vendor",
        "harnesses": {"default": "antigravity-vertex", "claude_model_garden_enabled": True},
        "roster": {**draft["roster"], "max_wip": "not-an-int"},
    })
    s_auto = build_blueprint_summary(draft, repo_dir=repo)
    assert s_auto["identity"]["existing_hub"] is False  # L9: bool("false") bug fixed
    assert s_auto["identity"]["harness_config_prefix"].startswith("sw-sec-repo")  # L8: heavy_test_binaries isolates prefix
    assert any("roster.max_wip" in w for w in s_auto["validation_warnings"])  # L9
    rev_row = next(r for r in s_auto["roles_and_models"]["enabled"] if r["role"] == "code-reviewer")
    assert rev_row["harness"] == "claude-vertex"  # L12: untouched cross-model preset auto-upgraded

    # Explicit Gemini-only routing under cross-vendor emits a validation warning before sign-off (L12).
    draft["model_routing"] = {
        "default": {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 25},
        "code-reviewer": {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 25},
        "security-auditor": {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 25},
    }
    s_warn = build_blueprint_summary(draft, repo_dir=repo)
    assert any("0 enabled roles route to 'claude-vertex'" in w for w in s_warn["validation_warnings"])
    assert "Validation Warnings (Resolve Before Emit)" in render_blueprint_markdown(s_warn)
