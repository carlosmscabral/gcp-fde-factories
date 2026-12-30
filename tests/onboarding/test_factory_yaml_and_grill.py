"""Tests for Tier-A scan, 2-block /grill-me, Blueprint Summary sign-off, unified factory.yaml, and multi-factory coexistence."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest
import yaml

from scripts.lib.onboard_emitter import emit_layer3_overlay
from scripts.lib.onboard_factory_v2 import AGENTS_MD_MAX_BYTES, validate_factory_repo
from scripts.lib.onboard_questions import build_draft_profile
from scripts.lib.onboard_roles import LEAN_CORE_ROLES, propose_roles
from scripts.lib.onboard_scanner import scan_repository_facts
from scripts.lib.onboard_summary import (
    build_blueprint_summary,
    render_blueprint_markdown,
    render_scan_sanity_check_markdown,
)
from scripts.lib.onboard_tier_a import scan_tier_a_signals
from tests.helpers.paths import REPO_ROOT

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
    """Confirms v2 draft surfaces editable limits/models/skills and emit preserves PO overlay choices."""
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

    draft_path = tmp_path / "factory-draft.yaml"
    draft_path.write_text(yaml.safe_dump(draft, sort_keys=False), encoding="utf-8")
    summary_r1 = build_blueprint_summary(draft, repo_dir=repo)
    assert summary_r1["cost_and_limits"]["shared_hub_limits_warning"] is not None
    assert summary_r1["brownfield_inferred"]["git_host"] == "github"
    assert "AGENTS.md" in summary_r1["brownfield_inferred"]["ai_files_detected"]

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
        capture_output=True, text=True, check=True,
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
    assert "`lifecycle.never_suspend`" in md
    assert "core.hooksPath=/dev/null" in md
    assert "Adjust Anything Before Emit" in md

    proc_json = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "summary", "--profile", str(draft_path), "--repo", str(repo), "--json"],
        capture_output=True, text=True, check=True,
    )
    parsed = json.loads(proc_json.stdout)
    assert parsed["editable_before_signoff"] is True
    assert "gcp-kaizen-light" not in parsed["skills"]["project_skills"]
    assert parsed["skills"]["excluded_skills"] == ["gcp-kaizen-light"]
    assert "web.decisions" in parsed["scion_platform_defaults"]["hub_experiments"]
    assert "lifecycle.idle_suspend" in parsed["scion_platform_defaults"]["hub_experiments"]
    assert render_blueprint_markdown(parsed) == md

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

    cfg_path = repo / ".factory" / "factory.yaml"
    day2 = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    day2["limits"] = {"default_max_duration": "12h", "default_max_turns": 200, "default_max_model_calls": 500, "auto_suspend_idle": False}
    day2["kaizen"]["schedule_cron"] = "0 3 * * *"
    day2["model_routing"]["developer"] = {"harness": "antigravity-vertex", "model": "large", "thinking_level": 30}
    day2["overlay_skills"].append({"dir": "skills/legacy-extra", "version": "1.0.0"})
    day2["exclude_skills"] = ["gcp-kaizen-light"]
    cfg_path.write_text(yaml.safe_dump(day2, sort_keys=False), encoding="utf-8")

    summary = build_blueprint_summary(draft, repo_dir=repo)
    assert summary["cost_and_limits"]["limits"]["default_max_duration"] == "12h"
    assert summary["cost_and_limits"]["limits"]["auto_suspend_idle"] is False
    assert summary["cost_and_limits"]["kaizen"]["schedule_cron"] == "0 3 * * *"
    dev_row = next(r for r in summary["roles_and_models"]["enabled"] if r["role"] == "developer")
    assert dev_row["model"] == "large" and dev_row["thinking_level"] == 30
    assert "skills/legacy-extra" in summary["skills"]["overlay_skills"]
    assert summary["skills"]["excluded_skills"] == ["gcp-kaizen-light"]
    assert summary["preserved_day2_overrides"]
    md = render_blueprint_markdown(summary)
    assert "Day-2 Values Preserved from Existing factory.yaml" in md

    emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA)
    after_preserve = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert after_preserve["limits"] == summary["cost_and_limits"]["limits"]
    assert after_preserve["kaizen"]["schedule_cron"] == "0 3 * * *"
    assert after_preserve["model_routing"]["developer"]["model"] == "large"

    summary_reset = build_blueprint_summary(draft, repo_dir=repo, replace_existing=True)
    assert summary_reset["cost_and_limits"]["limits"]["default_max_duration"] == "2h"
    assert summary_reset["cost_and_limits"]["kaizen"]["schedule_cron"] == "0 0 * * *"
    assert summary_reset["preserved_day2_overrides"] == []
    emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA, replace_existing=True)
    after_reset = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert after_reset["limits"]["default_max_duration"] == "2h"
    assert after_reset["kaizen"]["schedule_cron"] == "0 0 * * *"
    assert after_reset["exclude_skills"] == []


def test_markdown_sanitization_heavy_prefix_safe_types_and_cross_vendor_checks(tmp_path: pathlib.Path) -> None:
    """Locks M5 Markdown injection sanitization, L8 heavy-binary prefix parity, L9 safe parsing, and L12 cross-vendor."""
    repo = _make_sample_brownfield_repo(tmp_path / "sec-repo")
    evil_cmd = "pytest` | **Workspace Hazards & Warnings** | `0\n| **Injected** | `pwn` |\u202e\u200b"
    scan_facts = {
        "repo_path": str(repo), "stacks": ["python"], "runtime_versions": {"python": "3.12\n| injected |"},
        "monorepo": {"detected": False}, "recommended_pack": {"pack": "generic"}, "suggested_deploy_target": "none",
        "git_support_tier": "native_github", "git_flow": {"base_branch": "main", "ci_platform": "github-actions"},
        "tier_a": {"remote_host": "github", "ci_workflow_pointers": [], "task_wrappers": ["Makefile"]},
        "detected_binaries": ["python3"], "missing_binaries": [], "heavy_test_binaries": [],
        "commands": {"lint": "ruff check .", "test": evil_cmd, "build": "", "e2e": ""},
        "ai_files_detected": ["AGENTS.md"], "skill_collisions": [], "advisory_findings": [], "knowledge_sources": [],
    }
    sanity_md = render_scan_sanity_check_markdown(scan_facts)
    assert "\n| **Injected** |" not in sanity_md
    assert "\u202e" not in sanity_md and "\u200b" not in sanity_md
    assert "``" in sanity_md

    facts = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    draft = build_draft_profile(facts, pack="generic", roster_preset="lean", schema_version="2")
    draft.update({
        "confirmed_by": "Ana Silva", "existing_hub": "false",
        "mission": "Deliver verified endpoints with browser checks.", "non_goals": ["No direct DB migrations."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [], "heavy_test_binaries": ["playwright"], "diversity_profile": "cross-vendor",
        "harnesses": {"default": "antigravity-vertex", "claude_model_garden_enabled": True},
        "roster": {**draft["roster"], "max_wip": 3, "reviewer_replicas": "not-an-int"},
    })
    s_auto = build_blueprint_summary(draft, repo_dir=repo)
    assert s_auto["identity"]["existing_hub"] is False
    assert s_auto["identity"]["harness_config_prefix"].startswith("sw-sec-repo")
    assert any("roster.max_wip" in w and "limits.max_agents_per_project" in w for w in s_auto["validation_warnings"])
    assert any("roster.reviewer_replicas" in w for w in s_auto["validation_warnings"])
    rev_row = next(r for r in s_auto["roles_and_models"]["enabled"] if r["role"] == "code-reviewer")
    assert rev_row["harness"] == "claude-vertex"

    draft["model_routing"] = {
        "default": {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 25},
        "code-reviewer": {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 25},
        "security-auditor": {"harness": "antigravity-vertex", "model": "medium", "thinking_level": 25},
    }
    s_warn = build_blueprint_summary(draft, repo_dir=repo)
    assert any("0 enabled roles route to 'claude-vertex'" in w for w in s_warn["validation_warnings"])
    assert "Validation Warnings (Resolve Before Emit)" in render_blueprint_markdown(s_warn)


def test_tier_a_five_monorepo_layouts_and_zero_secret_leaks(tmp_path: pathlib.Path) -> None:
    """Proves Tier-A detects all 5 canonical monorepo layouts, best_effort GitLab, Tier-C, collisions, and zero .env values."""
    repo = tmp_path / "polyglot-mono"
    (repo / ".git" / "refs" / "heads").mkdir(parents=True)
    (repo / ".git" / "config").write_text('[remote "origin"]\n\turl = https://gitlab.corp.example/org/platform.git\n', encoding="utf-8")
    (repo / ".git" / "refs" / "heads" / "main").write_text("0" * 40 + "\n", encoding="utf-8")
    (repo / ".git" / "refs" / "heads" / "develop").write_text("0" * 40 + "\n", encoding="utf-8")
    (repo / ".gitmodules").write_text('[submodule "sub"]\n\tpath = sub\n', encoding="utf-8")
    (repo / ".gitattributes").write_text("*.bin filter=lfs diff=lfs merge=lfs -text\n", encoding="utf-8")
    (repo / "pnpm-workspace.yaml").write_text("packages:\n  - 'apps/*'\n", encoding="utf-8")
    (repo / "settings.gradle.kts").write_text('include(":svc-a", ":svc-b")\n', encoding="utf-8")
    (repo / "go.work").write_text("go 1.23\nuse ./services/api\n", encoding="utf-8")
    (repo / "Cargo.toml").write_text('[workspace]\nmembers = ["crates/core"]\n', encoding="utf-8")
    (repo / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["libs/*"]\n', encoding="utf-8")
    (repo / ".nvmrc").write_text("22.11.0\n", encoding="utf-8")
    (repo / ".npmrc").write_text("//registry.internal/:_authToken=SUPER_SECRET_NEVER_LEAK\n", encoding="utf-8")
    (repo / ".env.example").write_text("DATABASE_URL=postgres://secret:pass@localhost/db\nAPI_KEY=dummy123\n", encoding="utf-8")
    (repo / "docker-compose.yml").write_text("services:\n  db:\n    image: postgres:16\n", encoding="utf-8")
    (repo / "WORKSPACE.bazel").write_text("# bazel\n", encoding="utf-8")
    (repo / "Jenkinsfile").write_text('@Library("shared-ci") _\npipeline {}\n', encoding="utf-8")
    (repo / ".cursor" / "rules").mkdir(parents=True)
    (repo / ".github" / "instructions").mkdir(parents=True)
    (repo / "apps" / "web").mkdir(parents=True)
    (repo / "apps" / "web" / "AGENTS.md").write_text("# Nested web rules\n", encoding="utf-8")
    (repo / ".claude" / "skills" / "gcp-fde-guardrails").mkdir(parents=True)
    (repo / ".claude" / "skills" / "gcp-fde-guardrails" / "SKILL.md").write_text("# shadow\n", encoding="utf-8")

    tier_a = scan_tier_a_signals(repo)
    assert set(tier_a["monorepo"]["layouts"]) == {"js-ts", "jvm", "go", "rust", "python"}
    assert tier_a["remote_host"] == "gitlab"
    assert tier_a["git_support_tier"] == "best_effort"
    assert tier_a["has_submodules"] is True
    assert tier_a["has_git_lfs"] is True
    assert tier_a["version_pins"]["node"] == "22.11.0"
    assert ".npmrc" in tier_a["private_registries"]
    assert tier_a["env_example_keys"] == ["API_KEY", "DATABASE_URL"]
    assert "SUPER_SECRET_NEVER_LEAK" not in json.dumps(tier_a)
    assert "postgres://secret" not in json.dumps(tier_a)
    assert "docker-compose.yml" in tier_a["local_services"]
    assert "apps/web/AGENTS.md" in tier_a["ai_files"]
    assert ".cursor/rules/" in tier_a["ai_files"]
    assert any("gcp-fde-guardrails" in c for c in tier_a["skill_collisions"])
    codes = {w["code"] for w in tier_a["tier_c_warnings"]}
    assert {"TIER_C_BAZEL", "TIER_C_JENKINS_SHARED_LIB"}.issubset(codes)


def test_scan_runs_without_jsonschema_dependency(tmp_path: pathlib.Path) -> None:
    """Proves factory_onboard.py scan runs cleanly even when jsonschema is absent from the Python environment."""
    repo = tmp_path / "bare-py"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname = 'bare'\n", encoding="utf-8")

    runner = (
        "import sys; sys.meta_path.insert(0, type('Block', (), {"
        "'find_spec': lambda self, name, *a: (_ for _ in ()).throw(ImportError('blocked')) if name == 'jsonschema' else None"
        "})()); "
        f"sys.argv = ['factory_onboard.py', 'scan', '--repo', {str(repo)!r}, '--pack', 'generic']; "
        f"import runpy; runpy.run_path({str(ONBOARD_CLI)!r}, run_name='__main__')"
    )
    proc = subprocess.run([sys.executable, "-c", runner], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["selected_pack"] == "generic"
    assert "tier_a" in out


def test_lean_5_role_default_vs_full_roster_preset_and_two_block_grill(tmp_path: pathlib.Path) -> None:
    """Confirms default lean preset yields 5 core roles, full yields complete SEP team, and /grill-me has 2 blocks."""
    repo = tmp_path / "web-app"
    repo.mkdir()
    (repo / "package.json").write_text(
        json.dumps({"dependencies": {"react": "^19.0.0"}, "scripts": {"test": "vitest", "lint": "eslint ."}}),
        encoding="utf-8",
    )
    scan_lean = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    lean_enabled = {r["role"] for r in scan_lean["proposed_roles"]["enabled_roles"]}
    assert scan_lean["proposed_roles"]["preset"] == "lean"
    assert set(LEAN_CORE_ROLES).issubset(lean_enabled)
    assert "eng-manager" not in lean_enabled
    assert "architect" not in lean_enabled
    assert "Day 2" in scan_lean["proposed_roles"]["preset_tradeoff"]

    full_proposed = propose_roles(scan_lean, pack="generic", deploy_target="cloud-run", roster_preset="full")
    full_enabled = {r["role"] for r in full_proposed["enabled_roles"]}
    assert full_proposed["preset"] == "full"
    assert {"coordinator", "eng-manager", "architect", "web-builder", "generic-deployer", "qa-tester"}.issubset(full_enabled)
    assert "higher token cost" in full_proposed["preset_tradeoff"]

    blocks = {q["block"] for q in scan_lean["grill_questions"]}
    assert blocks == {"po", "engineering"}
    assert len(scan_lean["grill_questions"]) == 8
    q_ids = {q["id"] for q in scan_lean["grill_questions"]}
    assert {"mission_and_scope", "roster_preset", "commands_and_pyramid", "toolchain_and_dockerfile"}.issubset(q_ids)


def test_unified_factory_yaml_monorepo_coexistence_anti_bloat_and_validate(tmp_path: pathlib.Path) -> None:
    """Proves 2 sibling factories coexist in one monorepo (.factory/<prefix>/factory.yaml), zero empty Day-0 stubs, <=6KB AGENTS.md, and validate()."""
    repo = tmp_path / "mono-duo"
    (repo / "services" / "api").mkdir(parents=True)
    (repo / "apps" / "web").mkdir(parents=True)
    (repo / "pnpm-workspace.yaml").write_text("packages:\n  - 'apps/*'\n", encoding="utf-8")
    (repo / "services" / "api" / "go.mod").write_text("module example.com/api\ngo 1.23\n", encoding="utf-8")
    (repo / "apps" / "web" / "package.json").write_text('{"name":"web","scripts":{"test":"vitest"}}\n', encoding="utf-8")

    scan = scan_repository_facts(repo, pack="generic", roster_preset="lean")

    draft_api = build_draft_profile(scan, pack="generic", roster_preset="lean", schema_version="2")
    draft_api.update({
        "slug": "mono-api", "confirmed_by": "Ana Silva", "deploy_target": "none",
        "mission": "Serve deterministic billing HTTP APIs in Go.",
        "non_goals": ["Never mutate legacy ERP tables directly."],
        "commands": {"build": "go build ./...", "lint": "go vet ./...", "test": "go test ./...", "e2e": ""},
        "invariants": ["Every HTTP handler must enforce caller auth before DB reads."],
        "monorepo": {"enabled": True, "tool": "pnpm-workspace", "subdir": "services/api", "agent_prefix": "api"},
        "missing_binaries": [], "heavy_test_binaries": [],
    })
    res_api = emit_layer3_overlay(repo, draft_api, PINNED_IMG, PROFILE_SCHEMA)
    assert res_api["config_path"] == ".factory/api/factory.yaml"
    assert (repo / ".factory" / "api" / "factory.yaml").is_file()
    assert (repo / ".factory" / "api" / "coordinator-bootstrap-brief.md").is_file()
    assert not (repo / ".factory" / "modernization-backlog.yaml").exists()
    assert not (repo / ".factory" / "api" / "knowledge" / "glossary.md").exists()
    assert not (repo / ".factory" / "hub-project.yaml").exists()

    draft_web = build_draft_profile(scan, pack="generic", roster_preset="full", schema_version="2")
    draft_web.update({
        "slug": "mono-web", "confirmed_by": "Ana Silva", "deploy_target": "none",
        "mission": "Render accessible React billing portal screens.",
        "non_goals": ["No direct backend SQL calls from frontend."],
        "commands": {"build": "", "lint": "echo ok", "test": "echo ok", "e2e": ""},
        "monorepo": {"enabled": True, "tool": "pnpm-workspace", "subdir": "apps/web", "agent_prefix": "web"},
        "missing_binaries": [], "heavy_test_binaries": [],
    })
    res_web = emit_layer3_overlay(repo, draft_web, PINNED_IMG, PROFILE_SCHEMA)
    assert res_web["config_path"] == ".factory/web/factory.yaml"

    agents_txt = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "<!-- gcp-fde-factory:api:start -->" in agents_txt
    assert "<!-- gcp-fde-factory:web:start -->" in agents_txt
    assert len(agents_txt.encode("utf-8")) < AGENTS_MD_MAX_BYTES

    v_auto = validate_factory_repo(repo)
    assert v_auto["ok"] is True, v_auto
    assert isinstance(v_auto["config_path"], list) and len(v_auto["config_path"]) == 2
    assert (repo / "skills" / "mono-api-api-repo-conventions" / "SKILL.md").is_file()
    assert (repo / "skills" / "mono-web-web-repo-conventions" / "SKILL.md").is_file()

    bad_cfg = yaml.safe_load((repo / ".factory" / "api" / "factory.yaml").read_text(encoding="utf-8"))
    bad_cfg["confirmed_by"] = "Claude"
    (repo / ".factory" / "api" / "factory.yaml").write_text(yaml.safe_dump(bad_cfg, sort_keys=False), encoding="utf-8")
    (repo / "AGENTS.md").write_text("# Legacy customer rules\n" + ("x" * 7000) + "\n" + agents_txt, encoding="utf-8")
    v_bad = validate_factory_repo(repo, config_path=pathlib.Path(".factory/api/factory.yaml"))
    assert v_bad["ok"] is False
    assert any("confirmed_by" in e for e in v_bad["errors"])
    assert any("Pre-existing customer AGENTS.md" in w for w in v_bad["warnings"])

    bloated_block = "<!-- gcp-fde-factory:api:start -->\n" + ("rule " * 500) + "\n<!-- gcp-fde-factory:api:end -->\n"
    (repo / "AGENTS.md").write_text(bloated_block, encoding="utf-8")
    v_bloat = validate_factory_repo(repo, config_path=pathlib.Path(".factory/api/factory.yaml"))
    assert v_bloat["ok"] is False
    assert any("Emitted factory overlay" in e for e in v_bloat["errors"])

    v_esc = validate_factory_repo(repo, config_path=pathlib.Path("/etc/hostname"))
    assert v_esc["ok"] is False


def test_wave2_adversarial_hardening_regressions(tmp_path: pathlib.Path) -> None:
    """Locks C1, C2, H2, H3, H4, M5, M6, M8, L3, and L4 adversarial review findings."""
    bs_root = REPO_ROOT / "deploy/03-hub-bootstrap"
    bootstrap_txt = "\n".join(p.read_text(encoding="utf-8") for p in [bs_root / "bootstrap-hub-project.sh", *sorted((bs_root / "lib").glob("*.sh"))])
    assert '"--network=none"' in bootstrap_txt
    assert "platform-init) do_platform_init" in bootstrap_txt
    assert "--allow-hub-customer-image-build" in bootstrap_txt
    assert "SKIP Hub-global settings, experiments, and telemetry updates (existing_hub=true" in bootstrap_txt
    assert "daily-kaizen-${kz_coord}" in bootstrap_txt
    assert 'git -C "$TARGET_REPO" archive' in bootstrap_txt

    wf_txt = (REPO_ROOT / "packs" / "generic" / "repo-scaffold" / ".github" / "workflows" / "generic-verdict-gate.yml").read_text(encoding="utf-8")
    assert "Dockerfile\\.customer" in wf_txt
    assert '--config "$1"' in wf_txt and "RESOLVED_CFG_PATH" in wf_txt
    assert "/opt/gcp-fde/ci_verdict_checks.py read-deploy-target" in wf_txt

    coord_delta = (REPO_ROOT / "packs" / "generic" / "templates" / "coordinator" / "delta.md").read_text(encoding="utf-8")
    em_delta = (REPO_ROOT / "packs" / "generic" / "templates" / "eng-manager" / "delta.md").read_text(encoding="utf-8")
    assert "harness_config_prefix" in coord_delta
    assert "harness_config_prefix" in em_delta

    repo = tmp_path / "hardening-repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text('[remote "origin"]\n\turl = https://github-mirror.gitlab.corp/org/app.git\n', encoding="utf-8")
    outside = tmp_path / "outside-secret.env"
    outside.write_text("SECRET_OUTSIDE=do_not_read\n", encoding="utf-8")
    (repo / ".env.example").symlink_to(outside)
    tier_a = scan_tier_a_signals(repo)
    assert tier_a["git_support_tier"] == "best_effort"
    assert "SECRET_OUTSIDE" not in tier_a["env_example_keys"]

    (repo / "go.mod").write_text("module example.com/app\ngo 1.23\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("# Docs\n```markdown\n<!-- gcp-fde-factory:start -->\nexample only\n<!-- gcp-fde-factory:end -->\n```\n", encoding="utf-8")
    scan = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    draft = build_draft_profile(scan, pack="generic", roster_preset="lean", schema_version="2")
    assert draft["existing_hub"] is False
    assert "go version" in draft["toolchain"]["verify_binaries"]

    draft.update({
        "slug": "hardening-app", "confirmed_by": "Ana Silva", "deploy_target": "none",
        "mission": "Serve verified HTTP endpoints.", "non_goals": ["No direct DB migrations."],
        "commands": {"build": "go build ./...", "lint": "go vet ./...", "test": "go test ./...", "e2e": ""},
        "monorepo": {"enabled": False, "tool": "none", "subdir": "", "agent_prefix": ""},
        "missing_binaries": [], "heavy_test_binaries": [],
        "toolchain": {"dockerfile": None, "tester_dockerfile": None, "verify_binaries": [], "pinned_image": None},
    })
    emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA)
    agents_after = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert agents_after.count("<!-- gcp-fde-factory:start -->") == 2

    cfg_path = repo / ".factory" / "factory.yaml"
    day2 = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    day2["kaizen"]["enabled"] = False
    cfg_path.write_text(yaml.safe_dump(day2, sort_keys=False), encoding="utf-8")
    emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA)
    re_emitted = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert re_emitted["kaizen"]["enabled"] is False

    mono_dup = tmp_path / "mono-dup"
    mono_dup.mkdir()
    (mono_dup / "AGENTS.md").write_text("# Root\n", encoding="utf-8")
    for sub in ("a", "b"):
        (mono_dup / ".factory" / sub).mkdir(parents=True)
        dup_cfg = {
            **re_emitted,
            "monorepo": {"enabled": True, "tool": "pnpm-workspace", "subdir": f"apps/{sub}", "agent_prefix": "same"},
            "kaizen": {**re_emitted["kaizen"], "coordinator_agent": "same-coordinator"},
            "overlay_skills": [{"dir": "skills/dup-repo-conventions", "version": "1.0.0"}],
        }
        (mono_dup / ".factory" / sub / "factory.yaml").write_text(yaml.safe_dump(dup_cfg, sort_keys=False), encoding="utf-8")
    v_dup = validate_factory_repo(mono_dup)
    assert v_dup["ok"] is False
    assert any("Duplicate monorepo.agent_prefix" in e for e in v_dup["errors"])
    assert any("Duplicate kaizen.coordinator_agent" in e for e in v_dup["errors"])
    assert any("Duplicate overlay_skills dir" in e for e in v_dup["errors"])


@pytest.mark.regression("DOGFOOD-01")
def test_dogfood_greenfield_scan_emit_routing_and_overlay_role_parity(tmp_path: pathlib.Path) -> None:
    """Locks DOGFOOD-01: greenfield flow, Trixie Playwright/idempotent node recipes, routing harness_config, autonomy, and overlay_skills[*].roles."""
    repo = tmp_path / "space-shooter-2-0"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (repo / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/example-org/space-shooter-2-0.git\n',
        encoding="utf-8",
    )

    scan = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    assert scan["is_greenfield"] is True
    gap_ids = {g["id"] for g in scan["modernization_gaps"]}
    assert "GAP-W0-SCAFFOLD" in gap_ids
    assert "GAP-EVALS" not in gap_ids and "GAP-CODEOWNERS" not in gap_ids
    gf_md = render_scan_sanity_check_markdown(scan)
    assert gf_md.startswith("# Greenfield Target Check")
    assert "PO / Tech Lead Greenfield Check" in gf_md

    draft = build_draft_profile(scan, pack="generic", roster_preset="lean", schema_version="2")
    draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Build a deterministic canvas arcade shooter with Playwright E2E checks.",
        "non_goals": ["No backend multiplayer server."],
        "git_flow": {**draft["git_flow"], "ci_platform": "github-actions"},
        "commands": {"build": "npm run build", "lint": "npm run lint", "test": "npm test", "e2e": "npx playwright test"},
        "missing_binaries": ["node"],
        "heavy_test_binaries": ["playwright-cli"],
        "toolchain": {
            "dockerfile": ".factory/Dockerfile.customer",
            "tester_dockerfile": ".factory/Dockerfile.customer-tester",
            "verify_binaries": ["node --version", "npm --version"],
            "tester_verify_binaries": ["playwright-cli --version"],
            "pinned_image": None,
        },
        "roster": {
            "preset": "full",
            "enabled_roles": ["coordinator", "developer", "code-reviewer", "security-auditor", "test-engineer", "qa-tester"],
            "disabled_roles": ["web-builder"],
            "reviewer_replicas": 1,
        },
        "overlay_skills": [
            {"dir": "skills/playwright-cli", "version": "1.0.0", "roles": ["qa-tester"]},
        ],
    })

    # Seed a 497-line vetted external skill (above old 300-line cap, below 500-line advisory).
    pw_skill = repo / "skills" / "playwright-cli"
    pw_skill.mkdir(parents=True)
    pw_lines = ["---", "name: playwright-cli", "description: Headless browser verification.", "---", "# Playwright CLI"]
    pw_lines.extend(f"- rule {idx}" for idx in range(492))
    (pw_skill / "SKILL.md").write_text("\n".join(pw_lines) + "\n", encoding="utf-8")

    # Generic auto defaults to hardened zero-WIF l1-only CI plus CODEOWNERS, Dockerfiles, CLAUDE.md, and .gitignore.
    res = emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA)
    assert ".factory/Dockerfile.customer" in res["emitted_files"]
    assert ".factory/Dockerfile.customer-tester" in res["emitted_files"]
    assert "CLAUDE.md" in res["emitted_files"]
    assert ".github/CODEOWNERS" in res["emitted_files"]
    assert ".github/workflows/generic-l1-ci.yml" in res["emitted_files"]
    assert (repo / "CLAUDE.md").read_text(encoding="utf-8") == "@AGENTS.md\n"
    gi_txt = (repo / ".gitignore").read_text(encoding="utf-8")
    assert ".scion/agents/" in gi_txt and ".scion/harness-configs/" in gi_txt

    core_df = (repo / ".factory" / "Dockerfile.customer").read_text(encoding="utf-8")
    assert f"ARG BASE_IMAGE={PINNED_IMG}" in core_df
    assert "FROM ${BASE_IMAGE}" in core_df
    assert "command -v node" in core_df

    tester_df = (repo / ".factory" / "Dockerfile.customer-tester").read_text(encoding="utf-8")
    assert f"ARG BASE_IMAGE={PINNED_IMG}" in tester_df
    assert "FROM ${BASE_IMAGE}" in tester_df
    assert "@playwright/test@1.65.2" in tester_df
    assert "@playwright/cli@0.1.25" in tester_df
    assert "libgl1" in tester_df

    brief_txt = (repo / ".factory" / "coordinator-bootstrap-brief.md").read_text(encoding="utf-8")
    assert "Dispatch gate:" in brief_txt and "web.decisions" in brief_txt

    # Validate passes with 0 warnings for 497-line skill.
    v_ok = validate_factory_repo(repo)
    assert v_ok["ok"] is True, v_ok
    assert not any("playwright-cli" in w for w in v_ok["warnings"])

    # Routing returns exact harness_config including -tester- for qa-tester and autonomy mode.
    r_qa = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "routing", "--repo", str(repo), "--role", "qa-tester"],
        capture_output=True, text=True, check=True,
    )
    qa_data = json.loads(r_qa.stdout)
    assert qa_data["roles"]["qa-tester"]["harness_config"].endswith("-tester-antigravity-vertex")
    assert qa_data["autonomy"] == "supervised"
    r_dev = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "routing", "--repo", str(repo), "--role", "developer"],
        capture_output=True, text=True, check=True,
    )
    dev_data = json.loads(r_dev.stdout)
    assert dev_data["roles"]["developer"]["harness_config"].endswith("-antigravity-vertex")
    assert "-tester-" not in dev_data["roles"]["developer"]["harness_config"]

    # Blueprint summary displays role-scoped overlays clearly.
    summary = build_blueprint_summary(draft, repo_dir=repo)
    assert "skills/playwright-cli (roles: qa-tester)" in summary["skills"]["overlay_skills"]
    assert "playwright-cli [overlay]" in summary["skills"]["role_skills"]["qa-tester"]
    md_sum = render_blueprint_markdown(summary)
    assert "Tester Dockerfile (`qa-tester` / `test-engineer`)" in md_sum

    # 520-line overlay skill produces advisory warning (ok=True), while frontmatter mismatch and invalid role fail closed.
    (pw_skill / "SKILL.md").write_text("\n".join(pw_lines + ["- extra"] * 30) + "\n", encoding="utf-8")
    v_warn = validate_factory_repo(repo)
    assert v_warn["ok"] is True, v_warn
    assert any("advisory guideline: <= 500" in w for w in v_warn["warnings"])

    (pw_skill / "SKILL.md").write_text("---\nname: wrong-name\n---\n# Bad\n", encoding="utf-8")
    v_bad_fm = validate_factory_repo(repo)
    assert v_bad_fm["ok"] is False
    assert any("frontmatter name 'wrong-name'" in e for e in v_bad_fm["errors"])

    # All 3 pack Coordinator deltas wire autonomy (Depth-1 direct, Depth-3 web.decisions) and harness_config.
    for pack_name in ("generic", "adk", "gecx"):
        delta = (REPO_ROOT / "packs" / pack_name / "templates" / "coordinator" / "delta.md").read_text(encoding="utf-8")
        assert "web.decisions" in delta
        assert "overriding upstream" in delta
        assert "harness_config" in delta


@pytest.mark.regression("DOGFOOD-P0-1")
def test_p0_1_day2_scan_emit_draft_seeds_existing_and_guards_slug_and_intent(tmp_path: pathlib.Path) -> None:
    """Locks P0-1: Day-2 scan --emit-draft seeds existing config and merge guards slug and non-empty Day-2 intent."""
    repo = tmp_path / "dir-basename-repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[project]\nname = "billing"\n', encoding="utf-8")
    (repo / "README.md").write_text("# Billing\n", encoding="utf-8")

    # Day-0 emit with custom slug, full roster, invariants, waves, and absorbed conventions.
    scan0 = scan_repository_facts(repo, pack="generic", roster_preset="full")
    draft0 = build_draft_profile(scan0, pack="generic", roster_preset="full", schema_version="2")
    draft0.update({
        "slug": "custom-payments-slug",
        "confirmed_by": "Ana Silva <ana@example.com>",
        "deploy_target": "none",
        "mission": "Deliver verified payment ledger endpoints without touching ERP tables.",
        "non_goals": ["Never run schema migrations outside CI."],
        "invariants": ["Every ledger mutation requires an idempotency key."],
        "requirements": [{"id": "REQ-001", "summary": "Idempotent charge endpoint.", "acceptance_criteria": ["Duplicate key returns 200 without double charge."]}],
        "waves": [{"id": "W1-01", "title": "Add idempotency guard", "req_ids": ["REQ-001"], "size": "small"}],
        "absorbed_conventions": ["Keep ruff line-length at 100."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    emit_layer3_overlay(repo, draft0, PINNED_IMG, PROFILE_SCHEMA)

    # Day-2 scan --emit-draft automatically seeds from root .factory/factory.yaml.
    seeded_path = tmp_path / "day2-draft.yaml"
    res = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(repo), "--emit-draft", str(seeded_path)],
        capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stderr
    scan_out = json.loads(res.stdout)
    assert scan_out["seeded_from_existing_config"] == ".factory/factory.yaml"
    seeded = yaml.safe_load(seeded_path.read_text(encoding="utf-8"))
    assert seeded["slug"] == "custom-payments-slug"
    assert seeded["mission"] == draft0["mission"]
    assert seeded["invariants"] == draft0["invariants"]
    assert seeded["waves"] == draft0["waves"]
    assert seeded["roster"]["preset"] == "full"
    assert seeded["confirmed_by"] == "Ana Silva <ana@example.com>"

    # Defense-in-depth: an unseeded draft with a mismatched slug fails closed in emit and warns in summary.
    bad_slug_draft = build_draft_profile(scan0, pack="generic", roster_preset="lean", schema_version="2")
    bad_slug_draft.update({
        "slug": "dir-basename-repo",
        "confirmed_by": "Ana Silva <ana@example.com>",
        "deploy_target": "none",
        "mission": "Accidental overwrite",
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    sum_bad = build_blueprint_summary(bad_slug_draft, repo_dir=repo)
    assert any("slug mismatch" in w for w in sum_bad["validation_warnings"])
    assert sum_bad["identity"]["slug"] == "custom-payments-slug"
    with pytest.raises(ValueError, match="slug mismatch"):
        emit_layer3_overlay(repo, bad_slug_draft, PINNED_IMG, PROFILE_SCHEMA)

    # Defense-in-depth: summary preserves Day-2 mission/confirmed_by when a draft leaves them blank.
    blank_scalar_draft = {**bad_slug_draft, "slug": "custom-payments-slug", "mission": "", "confirmed_by": ""}
    sum_preserved = build_blueprint_summary(blank_scalar_draft, repo_dir=repo)
    assert sum_preserved["identity"]["mission"] == draft0["mission"]
    assert sum_preserved["identity"]["confirmed_by"] == "Ana Silva <ana@example.com>"

    # Defense-in-depth: an unseeded draft with matching slug and empty Day-2 lists preserves existing PO intent,
    # operational scalars (mode, autonomy, roster, intake, commands), and SKILL.md (P0-1, H-2).
    # First upgrade Day-0 to shared-Hub, ci-only, standard autonomy, and intake enabled to test H-2 guards.
    draft0_ops = {
        **draft0,
        "existing_hub": True,
        "mode": "ci-only",
        "autonomy": "standard",
        "intake": {**draft0["intake"], "enabled": True},
        "commands": {"build": "python3 -m build", "lint": "ruff check .", "test": "pytest -q", "e2e": "pytest tests/e2e"},
    }
    emit_layer3_overlay(repo, draft0_ops, PINNED_IMG, PROFILE_SCHEMA, replace_existing=True)

    # Flipping existing_hub true -> false on an unseeded draft fails closed (protects H4 shared Hub globals).
    flip_hub_draft = {**bad_slug_draft, "slug": "custom-payments-slug", "existing_hub": False}
    with pytest.raises(ValueError, match="existing_hub mismatch"):
        emit_layer3_overlay(repo, flip_hub_draft, PINNED_IMG, PROFILE_SCHEMA)

    # Matching slug + existing_hub=true but unseeded default mode/autonomy/roster/intake/commands/empty lists preserves Day-2 values.
    unseeded_same_slug = {
        **bad_slug_draft,
        "slug": "custom-payments-slug",
        "existing_hub": True,
        "mode": "sandbox-direct",
        "autonomy": "supervised",
        "mission": draft0["mission"],
        "non_goals": [],
        "invariants": [],
        "waves": [],
        "absorbed_conventions": [],
        "intake": {**bad_slug_draft["intake"], "enabled": False},
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -v -m scan-default", "e2e": ""},
    }
    emit_layer3_overlay(repo, unseeded_same_slug, PINNED_IMG, PROFILE_SCHEMA)
    after = yaml.safe_load((repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert after["existing_hub"] is True
    assert after["mode"] == "ci-only"
    assert after["autonomy"] == "standard"
    assert after["roster"]["preset"] == "full"
    assert after["intake"]["enabled"] is True
    assert after["commands"]["build"] == "python3 -m build"
    assert after["commands"]["test"] == "pytest -q"
    assert after["commands"]["e2e"] == "pytest tests/e2e"
    assert after["mission"] == draft0["mission"]
    assert after["invariants"] == draft0["invariants"]
    assert after["waves"] == draft0["waves"]
    assert after["non_goals"] == draft0["non_goals"]
    assert after["absorbed_conventions"] == draft0["absorbed_conventions"]
    assert "x_seeded_from" not in after
    conv_skill = (repo / "skills" / "custom-payments-slug-repo-conventions" / "SKILL.md").read_text(encoding="utf-8")
    assert "Keep ruff line-length at 100." in conv_skill

    # Seeded Day-2 draft honors intentional edits BACK to defaults (autonomy, mode, intake, kaizen, roster) without --replace-existing (N-1).
    seeded_edit_path = tmp_path / "seeded-edit.yaml"
    r_seed2 = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(repo), "--roster-preset", "lean", "--emit-draft", str(seeded_edit_path)],
        capture_output=True, text=True, check=False,
    )
    assert r_seed2.returncode == 0, r_seed2.stderr
    seeded_edit = yaml.safe_load(seeded_edit_path.read_text(encoding="utf-8"))
    assert seeded_edit.get("x_seeded_from", "").startswith(".factory/factory.yaml@sha256:")
    seeded_edit["autonomy"] = "supervised"
    seeded_edit["mode"] = "sandbox-direct"
    seeded_edit["intake"]["enabled"] = False
    seeded_edit["kaizen"]["enabled"] = False
    emit_layer3_overlay(repo, seeded_edit, PINNED_IMG, PROFILE_SCHEMA)
    after_edit = yaml.safe_load((repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert "x_seeded_from" not in after_edit
    assert after_edit["autonomy"] == "supervised"
    assert after_edit["mode"] == "sandbox-direct"
    assert after_edit["intake"]["enabled"] is False
    assert after_edit["kaizen"]["enabled"] is False
    assert after_edit["roster"]["preset"] == "lean"

    # Re-enabling kaizen.enabled (false -> true) on a seeded Day-2 draft is also honored verbatim (N-1 / R5).
    seeded_re_kz_path = tmp_path / "seeded-re-kz.yaml"
    subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(repo), "--emit-draft", str(seeded_re_kz_path)],
        capture_output=True, text=True, check=True,
    )
    seeded_re_kz = yaml.safe_load(seeded_re_kz_path.read_text(encoding="utf-8"))
    seeded_re_kz["kaizen"]["enabled"] = True
    emit_layer3_overlay(repo, seeded_re_kz, PINNED_IMG, PROFILE_SCHEMA)
    assert yaml.safe_load((repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))["kaizen"]["enabled"] is True

    # Day-2 scan --emit-draft + emit preserves full roster and custom mission instead of downgrading to lean (H-1).
    emit_layer3_overlay(repo, draft0_ops, PINNED_IMG, PROFILE_SCHEMA, replace_existing=True)
    day2_preserve_draft = tmp_path / "day2-preserve.yaml"
    subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(repo), "--emit-draft", str(day2_preserve_draft)],
        capture_output=True, text=True, check=True,
    )
    day2_data = yaml.safe_load(day2_preserve_draft.read_text(encoding="utf-8"))
    day2_data["confirmed_by"] = "Ana Silva <ana@example.com>"
    emit_layer3_overlay(repo, day2_data, PINNED_IMG, PROFILE_SCHEMA)
    after_day2 = yaml.safe_load((repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert after_day2["roster"]["preset"] == "full"
    assert after_day2["mission"] == draft0["mission"]

    # Explicit non-v2 --config on scan --emit-draft fails closed instead of silently ignoring (M-5).
    bad_v1 = repo / ".factory" / "legacy.yaml"
    bad_v1.write_text("schema_version: '1'\nslug: old\n", encoding="utf-8")
    r_bad_cfg = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(repo), "--config", ".factory/legacy.yaml", "--emit-draft", str(tmp_path / "bad.yaml")],
        capture_output=True, text=True, check=False,
    )
    assert r_bad_cfg.returncode != 0
    assert "schema_version '2'" in (r_bad_cfg.stdout + r_bad_cfg.stderr)
    bad_v1.unlink()

    # Monorepo scan --emit-draft never guesses a sibling without --config, and seeds explicitly when --config is set.
    mono = tmp_path / "mono-seed"
    (mono / "apps" / "api").mkdir(parents=True)
    (mono / "pnpm-workspace.yaml").write_text("packages:\n  - 'apps/*'\n", encoding="utf-8")
    (mono / "apps" / "api" / "pyproject.toml").write_text('[project]\nname = "api"\n', encoding="utf-8")
    m_scan = scan_repository_facts(mono, pack="generic", roster_preset="lean")
    m_api = build_draft_profile(m_scan, pack="generic", roster_preset="lean", schema_version="2")
    m_api.update({
        "slug": "mono-api",
        "confirmed_by": "Ana Silva",
        "deploy_target": "none",
        "mission": "Own the API slice.",
        "monorepo": {"enabled": True, "tool": "pnpm-workspace", "subdir": "apps/api", "agent_prefix": "api"},
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    emit_layer3_overlay(mono, m_api, PINNED_IMG, PROFILE_SCHEMA)

    fresh_sibling = tmp_path / "mono-new-sibling.yaml"
    r_no_cfg = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(mono), "--emit-draft", str(fresh_sibling)],
        capture_output=True, text=True, check=False,
    )
    assert r_no_cfg.returncode == 0, r_no_cfg.stderr
    assert "seeded_from_existing_config" not in json.loads(r_no_cfg.stdout)

    seeded_sibling = tmp_path / "mono-seeded-api.yaml"
    r_with_cfg = subprocess.run(
        [
            sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(mono),
            "--config", ".factory/api/factory.yaml", "--emit-draft", str(seeded_sibling),
        ],
        capture_output=True, text=True, check=False,
    )
    assert r_with_cfg.returncode == 0, r_with_cfg.stderr
    assert json.loads(r_with_cfg.stdout)["seeded_from_existing_config"] == ".factory/api/factory.yaml"
    assert yaml.safe_load(seeded_sibling.read_text(encoding="utf-8"))["slug"] == "mono-api"


@pytest.mark.regression("DOGFOOD-P0-3")
def test_p0_3_singleton_delta_watcher_guard_in_validate_doctor_and_summary(tmp_path: pathlib.Path) -> None:
    """Locks P0-3: validate and doctor --mode delta enforce the singleton Stage 02 Delta Watcher limit."""
    from scripts.lib.doctor import compute_shared_hub_delta

    repo = tmp_path / "mono-intake"
    (repo / "services" / "pay").mkdir(parents=True)
    (repo / "apps" / "web").mkdir(parents=True)
    (repo / "pnpm-workspace.yaml").write_text("packages:\n  - 'apps/*'\n", encoding="utf-8")
    (repo / "services" / "pay" / "pyproject.toml").write_text('[project]\nname = "pay"\n', encoding="utf-8")
    (repo / "apps" / "web" / "package.json").write_text('{"name":"web","scripts":{"test":"vitest"}}\n', encoding="utf-8")

    scan = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    pay = build_draft_profile(scan, pack="generic", roster_preset="lean", schema_version="2")
    pay.update({
        "slug": "mono-pay",
        "confirmed_by": "Ana Silva",
        "existing_hub": True,
        "deploy_target": "none",
        "mission": "Serve payment APIs.",
        "monorepo": {"enabled": True, "tool": "pnpm-workspace", "subdir": "services/pay", "agent_prefix": "pay"},
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "intake": {**pay["intake"], "enabled": True, "provider": "github"},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    emit_layer3_overlay(repo, pay, PINNED_IMG, PROFILE_SCHEMA)

    web = build_draft_profile(scan, pack="generic", roster_preset="lean", schema_version="2")
    web.update({
        "slug": "mono-web",
        "confirmed_by": "Ana Silva",
        "existing_hub": True,
        "deploy_target": "none",
        "mission": "Render payment portal.",
        "monorepo": {"enabled": True, "tool": "pnpm-workspace", "subdir": "apps/web", "agent_prefix": "web"},
        "commands": {"build": "", "lint": "echo ok", "test": "echo ok", "e2e": ""},
        "intake": {**web["intake"], "enabled": True, "provider": "github"},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    # emit itself fails closed when a second sibling enables intake.enabled=true (M-6).
    with pytest.raises(ValueError, match="Multiple factories enable intake.enabled=true"):
        emit_layer3_overlay(repo, web, PINNED_IMG, PROFILE_SCHEMA)

    # Emit web cleanly with intake=false, then simulate a manual edit flipping intake=true to verify validate().
    web_off = {**web, "intake": {**web["intake"], "enabled": False}}
    emit_layer3_overlay(repo, web_off, PINNED_IMG, PROFILE_SCHEMA)
    web_cfg_path = repo / ".factory" / "web" / "factory.yaml"
    web_on_disk = yaml.safe_load(web_cfg_path.read_text(encoding="utf-8"))
    web_on_disk["intake"]["enabled"] = True
    web_cfg_path.write_text(yaml.safe_dump(web_on_disk, sort_keys=False), encoding="utf-8")

    # Two intake-enabled sibling factories must fail closed in validate.
    v_fail = validate_factory_repo(repo)
    assert v_fail["ok"] is False
    assert any("Multiple factories enable intake.enabled=true" in e for e in v_fail["errors"])

    # doctor --mode delta reports both sibling intake collision and shared-Hub singleton warning.
    lz = {
        "hub_project_id": {"value": "shared-hub"},
        "inference_project_id": {"value": "shared-inf"},
        "delta_watcher_sa_email": {"value": "dw@shared-hub.iam.gserviceaccount.com"},
    }
    delta = compute_shared_hub_delta(
        REPO_ROOT,
        lz,
        web,
        target_repo=repo,
        profile_path=repo / ".factory" / "web" / "factory.yaml",
    )
    assert delta["has_delta"] is True
    assert any("intake.enabled=true collides with sibling" in c for c in delta["collisions"])
    assert any(c["name"] == "delta_external_watcher_singleton" and c["status"] == "warn" for c in delta["checks"])

    # Blueprint Summary surfaces both the singleton constraint and the sibling collision before emit (N-6).
    sum_web = build_blueprint_summary(web, repo_dir=repo)
    assert any("Multiple factories enable intake.enabled=true" in w for w in sum_web["validation_warnings"])
    md = render_blueprint_markdown(sum_web)
    assert "Delta Watcher Multi-Factory Mode" in md

    # Disabling intake on the second sibling via a seeded Day-2 draft resolves the collision without --replace-existing (N-2).
    seeded_web_path = tmp_path / "seeded-web.yaml"
    r_sw = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(repo), "--config", ".factory/web/factory.yaml", "--emit-draft", str(seeded_web_path)],
        capture_output=True, text=True, check=False,
    )
    assert r_sw.returncode == 0, r_sw.stderr
    seeded_web = yaml.safe_load(seeded_web_path.read_text(encoding="utf-8"))
    seeded_web["intake"]["enabled"] = False
    emit_layer3_overlay(repo, seeded_web, PINNED_IMG, PROFILE_SCHEMA)
    v_ok = validate_factory_repo(repo)
    assert v_ok["ok"] is True, v_ok

    # Day-2 doctor --mode delta for pay with a temp draft (profile_path=None) must NOT false-collide with itself (M-6).
    delta_day2_pay = compute_shared_hub_delta(REPO_ROOT, lz, pay, target_repo=repo, profile_path=None)
    assert delta_day2_pay["collisions"] == []


@pytest.mark.regression("DOGFOOD-P0-4")
def test_p0_4_lean_enables_ephemeral_kaizen_by_default_with_explicit_opt_out_and_fail_closed(
    tmp_path: pathlib.Path,
) -> None:
    """Locks P0-4: lean enables ephemeral kaizen-analyst by default, allows explicit opt-out, and fails closed on contradiction."""
    import importlib.util

    repo = tmp_path / "lean-kaizen-app"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[project]\nname = "lean-kaizen"\n', encoding="utf-8")

    scan = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    lean_enabled = {r["role"] for r in scan["proposed_roles"]["enabled_roles"]}
    lean_disabled = {r["role"] for r in scan["proposed_roles"]["disabled_roles"]}
    assert "kaizen-analyst" in lean_enabled
    assert "kaizen-analyst" not in lean_disabled

    draft = build_draft_profile(scan, pack="generic", roster_preset="lean", schema_version="2")
    assert draft["kaizen"]["enabled"] is True
    assert "kaizen-analyst" in draft["roster"]["enabled_roles"]
    assert all(
        (d["role"] if isinstance(d, dict) else d) != "kaizen-analyst"
        for d in draft["roster"]["disabled_roles"]
    )
    draft.update({
        "confirmed_by": "Ana Silva",
        "deploy_target": "none",
        "mission": "Deliver verified API endpoints with daily Kaizen telemetry.",
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    md = render_blueprint_markdown(build_blueprint_summary(draft, repo_dir=repo))
    assert "`sw-kaizen-analyst`" in md

    emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA)
    assert validate_factory_repo(repo)["ok"] is True

    spec = importlib.util.spec_from_file_location(
        "parse_hub_project_p04",
        REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py",
    )
    assert spec and spec.loader
    parser_mod = importlib.util.module_from_spec(spec)
    sys.modules["parse_hub_project_p04"] = parser_mod
    spec.loader.exec_module(parser_mod)

    parsed_on = parser_mod.parse_hub_project(repo, expected_pack="generic")
    assert parsed_on["kaizen"]["enabled"] is True
    assert "kaizen-analyst" not in parsed_on["roster"]["disabled_roles"]

    # Contradiction (kaizen.enabled=true + kaizen-analyst in disabled_roles) fails closed in validate and Stage 03 parser.
    cfg_path = repo / ".factory" / "factory.yaml"
    broken_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    broken_cfg["roster"]["enabled_roles"] = [r for r in broken_cfg["roster"]["enabled_roles"] if r != "kaizen-analyst"]
    broken_cfg["roster"]["disabled_roles"].append({"role": "kaizen-analyst", "reason": "Manually disabled"})
    cfg_path.write_text(yaml.safe_dump(broken_cfg, sort_keys=False), encoding="utf-8")

    v_broken = validate_factory_repo(repo)
    assert v_broken["ok"] is False
    assert any("kaizen.enabled is true while 'kaizen-analyst'" in e for e in v_broken["errors"])
    with pytest.raises(ValueError, match="kaizen.enabled is true while 'kaizen-analyst'"):
        parser_mod.parse_hub_project(repo, expected_pack="generic")

    # Explicit customer opt-out (kaizen.enabled=false) validates cleanly and disables kaizen-analyst in Stage 03.
    opt_out_cfg = {**broken_cfg, "kaizen": {**broken_cfg["kaizen"], "enabled": False}}
    cfg_path.write_text(yaml.safe_dump(opt_out_cfg, sort_keys=False), encoding="utf-8")
    assert validate_factory_repo(repo)["ok"] is True
    parsed_off = parser_mod.parse_hub_project(repo, expected_pack="generic")
    assert parsed_off["kaizen"]["enabled"] is False
    assert "kaizen-analyst" in parsed_off["roster"]["disabled_roles"]

    # Legacy v0.9.0 lean fixture (auto-deferred kaizen-analyst with kaizen.enabled=true) warns rather than breaking,
    # auto-enables kaizen-analyst in Stage 03, and self-heals on Day-2 scan --emit-draft (H-4).
    legacy_v090 = {
        **broken_cfg,
        "kaizen": {**broken_cfg["kaizen"], "enabled": True},
        "roster": {
            **broken_cfg["roster"],
            "preset": "lean",
            "disabled_roles": [
                {"role": "kaizen-analyst", "reason": "Deferred under lean preset (enable via roster.preset: full when project complexity warrants)."},
            ],
        },
    }
    cfg_path.write_text(yaml.safe_dump(legacy_v090, sort_keys=False), encoding="utf-8")
    v_legacy = validate_factory_repo(repo)
    assert v_legacy["ok"] is True, v_legacy
    assert any("Legacy v0.9.0 lean config" in w for w in v_legacy["warnings"])
    parsed_legacy = parser_mod.parse_hub_project(repo, expected_pack="generic")
    assert "kaizen-analyst" not in parsed_legacy["roster"]["disabled_roles"]
    healed_draft = tmp_path / "healed-v090.yaml"
    r_heal = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(repo), "--emit-draft", str(healed_draft)],
        capture_output=True, text=True, check=False,
    )
    assert r_heal.returncode == 0, r_heal.stderr
    healed = yaml.safe_load(healed_draft.read_text(encoding="utf-8"))
    assert "kaizen-analyst" in healed["roster"]["enabled_roles"]
    assert all((d["role"] if isinstance(d, dict) else d) != "kaizen-analyst" for d in healed["roster"]["disabled_roles"])

    # Full preset symmetry: kaizen.enabled=false without kaizen-analyst in enabled_roles disables it in Stage 03 (L-3).
    full_opt_out = {
        **broken_cfg,
        "kaizen": {**broken_cfg["kaizen"], "enabled": False},
        "roster": {"preset": "full", "enabled_roles": ["coordinator", "developer"], "disabled_roles": []},
    }
    cfg_path.write_text(yaml.safe_dump(full_opt_out, sort_keys=False), encoding="utf-8")
    parsed_full_off = parser_mod.parse_hub_project(repo, expected_pack="generic")
    assert "kaizen-analyst" in parsed_full_off["roster"]["disabled_roles"]


@pytest.mark.regression("DOGFOOD-P1-3")
def test_p1_3_doctor_delta_mode_skips_missing_factory_yaml_pre_emit_and_validates_day2(tmp_path: pathlib.Path) -> None:
    """Locks P1-3: doctor --mode delta --repo --profile skips target_repo_factory_config pre-emit and validates on Day-2."""
    from scripts.lib.doctor import run_doctor

    repo = tmp_path / "pre-emit-repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    scan = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    draft = build_draft_profile(scan, pack="generic", roster_preset="lean", schema_version="2")
    draft.update({
        "slug": "pre-emit-repo",
        "confirmed_by": "Ana Silva",
        "existing_hub": True,
        "deploy_target": "none",
        "mode": "ci-only",
        "mission": "Run deterministic offline Python services.",
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    draft_path = tmp_path / "draft.yaml"
    draft_path.write_text(yaml.safe_dump(draft, sort_keys=False), encoding="utf-8")

    lz_path = tmp_path / "lz.json"
    lz_path.write_text(
        json.dumps({
            "hub_project_id": {"value": "hub-p"},
            "inference_project_id": {"value": "inf-p"},
            "sandbox_project_id": {"value": ""},
        }),
        encoding="utf-8",
    )

    rep_pre = run_doctor(
        REPO_ROOT,
        mode="delta",
        target_repo=repo,
        profile_path=draft_path,
        landing_zone_path=lz_path,
        existing_hub=True,
        run_fn=lambda cmd: (0, "scion version v0.5.0", ""),
    )
    by_name = {c["name"]: c for c in rep_pre["checks"]}
    assert by_name["target_repo_factory_config"]["status"] == "skip", by_name["target_repo_factory_config"]
    assert not any(c["status"] == "fail" for c in rep_pre["checks"]), rep_pre["checks"]

    # Post-emit (Day-2): target_repo_factory_config validates cleanly without self-collision.
    emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA)
    rep_day2 = run_doctor(
        REPO_ROOT,
        mode="delta",
        target_repo=repo,
        profile_path=draft_path,
        landing_zone_path=lz_path,
        existing_hub=True,
        run_fn=lambda cmd: (0, "scion version v0.5.0", ""),
    )
    by_name2 = {c["name"]: c for c in rep_day2["checks"]}
    assert by_name2["target_repo_factory_config"]["status"] == "pass", by_name2["target_repo_factory_config"]
    assert not any(c["status"] == "fail" for c in rep_day2["checks"]), rep_day2["checks"]

    # Escaping monorepo.agent_prefix fails closed instead of returning skip (L7).
    evil_draft = tmp_path / "evil-draft.yaml"
    evil_draft.write_text(
        yaml.safe_dump({**draft, "monorepo": {"enabled": True, "subdir": "apps/x", "agent_prefix": "../../escape"}}, sort_keys=False),
        encoding="utf-8",
    )
    rep_evil = run_doctor(
        REPO_ROOT,
        mode="delta",
        target_repo=repo,
        profile_path=evil_draft,
        landing_zone_path=lz_path,
        existing_hub=True,
        run_fn=lambda cmd: (0, "scion version v0.5.0", ""),
    )
    evil_by_name = {c["name"]: c for c in rep_evil["checks"]}
    assert evil_by_name["target_repo_factory_config"]["status"] == "fail"


@pytest.mark.regression("DOGFOOD-P1-4")
def test_p1_4_agents_md_cap_is_per_block_and_brownfield_4_5kb_prose_warns_only(tmp_path: pathlib.Path) -> None:
    """Locks P1-4: 2 KB cap applies per monorepo block and 4.5 KB customer prose warns instead of hard-failing."""
    repo = tmp_path / "bf-agents"
    (repo / "services" / "pay").mkdir(parents=True)
    (repo / "apps" / "web").mkdir(parents=True)
    (repo / "pnpm-workspace.yaml").write_text("packages:\n  - 'apps/*'\n", encoding="utf-8")
    (repo / "services" / "pay" / "go.mod").write_text("module example.com/pay\ngo 1.24\n", encoding="utf-8")
    (repo / "apps" / "web" / "package.json").write_text('{"name":"web","scripts":{"test":"vitest"}}\n', encoding="utf-8")
    # 5.9 KB customer prose (< 6,144 B alone, > 6,144 B with overlay: exact old 4.1-6 KB error cliff).
    (repo / "AGENTS.md").write_text("# Customer Guide\n" + ("Customer rule line.\n" * 295), encoding="utf-8")

    scan_pay = scan_repository_facts(repo, pack="generic", roster_preset="lean", subdir="services/pay")
    pay = build_draft_profile(scan_pay, pack="generic", roster_preset="lean", schema_version="2")
    pay.update({
        "slug": "mono-pay",
        "confirmed_by": "Ana Silva",
        "deploy_target": "none",
        "mission": "Serve Go payment APIs.",
        "commands": {"build": "go build ./...", "lint": "go vet ./...", "test": "go test ./...", "e2e": ""},
        "monorepo": {"enabled": True, "tool": "pnpm-workspace", "subdir": "services/pay", "agent_prefix": "pay"},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    emit_layer3_overlay(repo, pay, PINNED_IMG, PROFILE_SCHEMA)

    # 1. Total > 6,144 B with 4.8 KB customer prose warns only (ok=True).
    v1 = validate_factory_repo(repo)
    assert v1["ok"] is True, v1
    assert any("Pre-existing customer AGENTS.md" in w for w in v1["warnings"])

    # 2. Two monorepo blocks each 1,400 B (sum 2,800 B > 2,048 B, each block <= 2,048 B) still pass.
    scan_web = scan_repository_facts(repo, pack="generic", roster_preset="lean", subdir="apps/web")
    web = build_draft_profile(scan_web, pack="generic", roster_preset="lean", schema_version="2")
    web.update({
        "slug": "mono-web",
        "confirmed_by": "Ana Silva",
        "deploy_target": "none",
        "mission": "Serve web storefront UI.",
        "commands": {"build": "", "lint": "npm run lint", "test": "npm test", "e2e": ""},
        "monorepo": {"enabled": True, "tool": "pnpm-workspace", "subdir": "apps/web", "agent_prefix": "web"},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    emit_layer3_overlay(repo, web, PINNED_IMG, PROFILE_SCHEMA)
    # Pad both blocks to ~1,400 B each so combined > 2,048 B while each block stays under 2,048 B.
    txt = (repo / "AGENTS.md").read_text(encoding="utf-8")
    pad = "\n" + ("# rule\n" * 160)
    txt = txt.replace("<!-- gcp-fde-factory:pay:end -->", pad + "<!-- gcp-fde-factory:pay:end -->")
    txt = txt.replace("<!-- gcp-fde-factory:web:end -->", pad + "<!-- gcp-fde-factory:web:end -->")
    (repo / "AGENTS.md").write_text(txt, encoding="utf-8")
    v2 = validate_factory_repo(repo)
    assert v2["ok"] is True, v2

    # 3. Single block > 2,048 B still hard-fails.
    txt_bad = txt.replace("<!-- gcp-fde-factory:pay:end -->", ("x" * 1500) + "\n<!-- gcp-fde-factory:pay:end -->")
    (repo / "AGENTS.md").write_text(txt_bad, encoding="utf-8")
    v3 = validate_factory_repo(repo)
    assert v3["ok"] is False
    assert any("Emitted factory overlay" in e for e in v3["errors"])

    # 4. Malformed or unbalanced factory markers fail closed, while backtick-quoted markers in customer prose pass (L3, R3).
    (repo / "AGENTS.md").write_text("Use `<!-- gcp-fde-factory:start -->` markers carefully.\n" + txt, encoding="utf-8")
    assert validate_factory_repo(repo)["ok"] is True
    txt_unbalanced = txt.replace("<!-- gcp-fde-factory:pay:end -->", "")
    (repo / "AGENTS.md").write_text(txt_unbalanced, encoding="utf-8")
    v4 = validate_factory_repo(repo)
    assert v4["ok"] is False
    assert any("Malformed or unbalanced gcp-fde-factory marker" in e for e in v4["errors"])


@pytest.mark.regression("DOGFOOD-P1-6")
def test_p1_6_verdict_gate_emitted_on_greenfield_native_github_with_zero_drift(tmp_path: pathlib.Path) -> None:
    """Locks P1-6: greenfield native_github repos (ci_platform=none) plan and emit verdict-gate.yml with zero drift."""
    from scripts.lib.onboard_scanner import detect_repo_drift
    from scripts.lib.onboard_summary import build_blueprint_summary

    repo = tmp_path / "gf-adk"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/example-org/gf-adk.git"], cwd=repo, check=True, capture_output=True)

    scan = scan_repository_facts(repo, pack="adk", roster_preset="lean")
    assert scan["is_greenfield"] is True
    assert scan["git_flow"]["ci_platform"] == "none"

    draft = build_draft_profile(scan, pack="adk", roster_preset="lean", schema_version="2")
    draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Deliver a greenfield ADK enterprise assistant.",
        "git_flow": {**draft["git_flow"], "ci_gate": "verdict-gate"},
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    summary = build_blueprint_summary(draft, repo_dir=repo)
    assert ".github/workflows/adk-verdict-gate.yml" in summary["planned_outputs"]
    assert summary["backlog"]["wave_0_open"] == 1

    res = emit_layer3_overlay(repo, draft, PINNED_IMG, PROFILE_SCHEMA)
    assert ".github/workflows/adk-verdict-gate.yml" in res["emitted_files"]
    assert (repo / ".github" / "workflows" / "adk-verdict-gate.yml").is_file()
    emitted_cfg = yaml.safe_load((repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert ".github/workflows/adk-verdict-gate.yml" in emitted_cfg["git_flow"]["workflows"]
    gap_map = {g["id"]: g["status"] for g in emitted_cfg["wave_0"]}
    assert gap_map["GAP-VERDICT-CI"] == "done"
    assert gap_map["GAP-W0-SCAFFOLD"] == "open"
    brief_txt = (repo / ".factory" / "coordinator-bootstrap-brief.md").read_text(encoding="utf-8")
    assert "Open Wave-0 modernization gaps: `1`" in brief_txt
    drift = detect_repo_drift(repo)
    assert not any("CI workflows" in n for n in drift["notes"]), drift

    # Generic l1-only CI gate (test-engineer disabled) does NOT mark GAP-VERDICT-CI as done (PR #93 invariant).
    l1_repo = tmp_path / "gf-generic-l1"
    l1_repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=l1_repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/example-org/gf-generic-l1.git"], cwd=l1_repo, check=True, capture_output=True)
    l1_scan = scan_repository_facts(l1_repo, pack="generic", roster_preset="lean")
    l1_draft = build_draft_profile(l1_scan, pack="generic", roster_preset="lean", schema_version="2")
    l1_draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Deliver a lean generic service with L1-only CI.",
        "deploy_target": "none",
        "mode": "ci-only",
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    l1_draft["roster"]["enabled_roles"] = [r for r in l1_draft["roster"]["enabled_roles"] if r != "test-engineer"]
    l1_draft["roster"]["disabled_roles"].append({"role": "test-engineer", "reason": "Disabled for L1-only test."})
    l1_summary = build_blueprint_summary(l1_draft, repo_dir=l1_repo)
    assert l1_summary["verification_and_toolchain"]["ci_gate"]["resolved_gate"] == "l1-only"
    assert l1_summary["backlog"]["wave_0_open"] == 2
    l1_res = emit_layer3_overlay(l1_repo, l1_draft, PINNED_IMG, PROFILE_SCHEMA)
    assert ".github/workflows/generic-l1-ci.yml" in l1_res["emitted_files"]
    l1_cfg = yaml.safe_load((l1_repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert {g["id"]: g["status"] for g in l1_cfg["wave_0"]}["GAP-VERDICT-CI"] == "open"

    # Non-GitHub (best_effort) repos do not emit GitHub Actions verdict-gate.yml and keep GAP-VERDICT-CI open.
    gl_repo = tmp_path / "gf-gitlab"
    gl_repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=gl_repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://gitlab.example.com/team/gf-gitlab.git"], cwd=gl_repo, check=True, capture_output=True)
    gl_scan = scan_repository_facts(gl_repo, pack="adk", roster_preset="lean")
    gl_draft = build_draft_profile(gl_scan, pack="adk", roster_preset="lean", schema_version="2")
    gl_draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Deliver a greenfield GitLab ADK service.",
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    gl_res = emit_layer3_overlay(gl_repo, gl_draft, PINNED_IMG, PROFILE_SCHEMA)
    assert ".github/workflows/adk-verdict-gate.yml" not in gl_res["emitted_files"]
    gl_cfg = yaml.safe_load((gl_repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert {g["id"]: g["status"] for g in gl_cfg["wave_0"]}["GAP-VERDICT-CI"] == "open"

    # Brownfield GitHub repos with existing CI do NOT get auto-injected verdict-gate.yml (INV-12, H2).
    bf_repo = tmp_path / "bf-gh"
    (bf_repo / ".github" / "workflows").mkdir(parents=True)
    (bf_repo / ".github" / "workflows" / "ci.yml").write_text("name: CI\non: [pull_request]\njobs: {}\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=bf_repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/example-org/bf-gh.git"], cwd=bf_repo, check=True, capture_output=True)
    bf_scan = scan_repository_facts(bf_repo, pack="adk", roster_preset="lean")
    bf_draft = build_draft_profile(bf_scan, pack="adk", roster_preset="lean", schema_version="2")
    bf_draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Evolve an existing brownfield ADK service.",
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    assert ".github/workflows/adk-verdict-gate.yml" not in build_blueprint_summary(bf_draft, repo_dir=bf_repo)["planned_outputs"]
    bf_res = emit_layer3_overlay(bf_repo, bf_draft, PINNED_IMG, PROFILE_SCHEMA)
    assert ".github/workflows/adk-verdict-gate.yml" not in bf_res["emitted_files"]


@pytest.mark.regression("DOGFOOD-P1-10")
def test_p1_10_scan_subdir_isolates_stacks_versions_workflows_tools_dir_and_no_fake_pytest(tmp_path: pathlib.Path) -> None:
    """Locks P1-10: scan --subdir scopes stacks, pins, and path-filtered CI workflows, finds tools/, and never injects pytest."""
    repo = tmp_path / "poly-mono"
    (repo / "services" / "payments").mkdir(parents=True)
    (repo / "apps" / "web").mkdir(parents=True)
    (repo / "tools" / "score-calc").mkdir(parents=True)
    (repo / ".github" / "workflows").mkdir(parents=True)

    (repo / "services" / "payments" / "go.mod").write_text("module example.com/payments\ngo 1.24\n", encoding="utf-8")
    (repo / "apps" / "web" / "package.json").write_text('{"name":"web","dependencies":{"react":"^19.0.0"}}\n', encoding="utf-8")
    (repo / "apps" / "web" / ".nvmrc").write_text("20.18.0\n", encoding="utf-8")
    (repo / "tools" / "score-calc" / "go.mod").write_text("module example.com/score\ngo 1.24\n", encoding="utf-8")

    (repo / ".github" / "workflows" / "payments-ci.yml").write_text(
        "name: Payments CI\non:\n  push:\n    paths:\n      - 'services/payments/**'\n  pull_request:\n    paths:\n      - 'services/payments/**'\njobs: {}\n",
        encoding="utf-8",
    )
    (repo / ".github" / "workflows" / "web-ci.yml").write_text(
        "name: Web CI\non:\n  pull_request:\n    paths:\n      - 'apps/web/**'\njobs: {}\n",
        encoding="utf-8",
    )
    (repo / ".github" / "workflows" / "security.yml").write_text(
        "name: Repo Security\non: [push, pull_request]\njobs: {}\n",
        encoding="utf-8",
    )
    # Glob, paths-ignore, negation (M3), and root Bazel Tier-C hazard (M4).
    (repo / ".github" / "workflows" / "go-lint.yml").write_text(
        "name: Go Lint\non:\n  pull_request:\n    paths:\n      - '**/*.go'\njobs: {}\n",
        encoding="utf-8",
    )
    (repo / ".github" / "workflows" / "all-services.yml").write_text(
        "name: Services Src\non:\n  pull_request:\n    paths:\n      - 'services/*/src/**'\njobs: {}\n",
        encoding="utf-8",
    )
    (repo / ".github" / "workflows" / "ignore-pay.yml").write_text(
        "name: Ignore Pay\non:\n  pull_request:\n    paths-ignore:\n      - 'services/payments/**'\njobs: {}\n",
        encoding="utf-8",
    )
    (repo / ".github" / "workflows" / "negate-pay.yml").write_text(
        "name: Negate Pay\non:\n  pull_request:\n    paths:\n      - '**'\n      - '!services/payments/**'\njobs: {}\n",
        encoding="utf-8",
    )
    (repo / "MODULE.bazel").write_text('module(name = "poly")\n', encoding="utf-8")

    # 1. Root scan discovers tools/score-calc alongside services/payments and apps/web.
    root_scan = scan_repository_facts(repo, pack="generic", roster_preset="lean")
    assert "tools/score-calc" in root_scan["monorepo"]["candidates"]
    assert "services/payments" in root_scan["monorepo"]["candidates"]

    # 2. CLI scan --subdir services/payments isolates Go stack, excludes web-ci.yml and .nvmrc, pre-fills monorepo.subdir.
    pay_draft_path = tmp_path / "pay-draft.yaml"
    r_pay = subprocess.run(
        [
            sys.executable, str(ONBOARD_CLI), "scan",
            "--repo", str(repo),
            "--pack", "generic",
            "--subdir", "services/payments",
            "--emit-draft", str(pay_draft_path),
        ],
        capture_output=True, text=True, check=False,
    )
    assert r_pay.returncode == 0, r_pay.stderr
    pay_facts = json.loads(r_pay.stdout)
    assert pay_facts["stacks"] == ["go"]
    assert "node" not in pay_facts["runtime_versions"]
    assert pay_facts["commands"]["test"] == "go test ./..."
    assert ".github/workflows/payments-ci.yml" in pay_facts["git_flow"]["workflows"]
    assert ".github/workflows/security.yml" in pay_facts["git_flow"]["workflows"]
    assert ".github/workflows/go-lint.yml" in pay_facts["git_flow"]["workflows"]
    assert ".github/workflows/all-services.yml" in pay_facts["git_flow"]["workflows"]
    assert ".github/workflows/web-ci.yml" not in pay_facts["git_flow"]["workflows"]
    assert ".github/workflows/ignore-pay.yml" not in pay_facts["git_flow"]["workflows"]
    assert ".github/workflows/negate-pay.yml" not in pay_facts["git_flow"]["workflows"]
    # Root Tier-C Bazel warning survives --subdir scanning (M4).
    assert any(w["code"] == "TIER_C_BAZEL" for w in pay_facts["tier_a"]["tier_c_warnings"])
    pay_draft = yaml.safe_load(pay_draft_path.read_text(encoding="utf-8"))
    assert pay_draft["monorepo"]["subdir"] == "services/payments"
    assert pay_draft["evaluation_pyramid"]["l1_offline"] == "go test ./..."

    # 3. CLI scan --subdir apps/web (no test script in package.json) never falls back to pytest -q.
    web_draft_path = tmp_path / "web-draft.yaml"
    r_web = subprocess.run(
        [
            sys.executable, str(ONBOARD_CLI), "scan",
            "--repo", str(repo),
            "--pack", "generic",
            "--subdir", "apps/web",
            "--emit-draft", str(web_draft_path),
        ],
        capture_output=True, text=True, check=False,
    )
    assert r_web.returncode == 0, r_web.stderr
    web_facts = json.loads(r_web.stdout)
    assert web_facts["stacks"] == ["node"]
    assert web_facts["runtime_versions"].get("node") == "20.18.0"
    assert ".github/workflows/web-ci.yml" in web_facts["git_flow"]["workflows"]
    assert ".github/workflows/payments-ci.yml" not in web_facts["git_flow"]["workflows"]
    web_draft = yaml.safe_load(web_draft_path.read_text(encoding="utf-8"))
    assert web_draft["commands"]["test"] == ""
    assert web_draft["evaluation_pyramid"]["l1_offline"] == ""
    assert "pytest" not in str(web_draft["evaluation_pyramid"])


@pytest.mark.regression("DOGFOOD-P2-1")
@pytest.mark.regression("DOGFOOD-P2-2")
@pytest.mark.regression("DOGFOOD-P2-3")
@pytest.mark.regression("DOGFOOD-P2-5")
@pytest.mark.regression("DOGFOOD-P2-6")
@pytest.mark.regression("DOGFOOD-P2-7")
@pytest.mark.regression("DOGFOOD-P2-21")
@pytest.mark.regression("DOGFOOD-P2-22")
def test_p2_bundle1_summary_scan_and_preserved_dockerfile_polish(tmp_path: pathlib.Path) -> None:
    """Locks P2-1..P2-7, P2-21, and P2-22 summary rendering, scan --pack deploy target, and preserved Dockerfiles."""
    # P2-21: grill-questions.yaml drops residual BigQuery USD mention (ADR-026).
    grill_txt = (REPO_ROOT / "core-gcp-fde" / "data" / "grill-questions.yaml").read_text(encoding="utf-8")
    assert "BigQuery" not in grill_txt

    # P2-7: greenfield scan --pack adk --summary reflects selected pack and pack-derived deploy_target.
    gf_repo = tmp_path / "gf-adk"
    gf_repo.mkdir()
    (gf_repo / ".git").mkdir()
    (gf_repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (gf_repo / ".git" / "config").write_text('[remote "origin"]\n\turl = https://github.com/acme/gf-adk.git\n', encoding="utf-8")
    gf_facts = scan_repository_facts(gf_repo, pack="adk", roster_preset="lean")
    assert gf_facts["selected_pack"] == "adk"
    assert gf_facts["suggested_deploy_target"] == "agent-engine"
    deployer_entry = next(r for r in gf_facts["proposed_roles"]["enabled_roles"] if r["role"] == "adk-deployer")
    assert "agent-engine" in deployer_entry["reason"] and "(none)" not in deployer_entry["reason"]
    sanity_md = render_scan_sanity_check_markdown(gf_facts)
    assert "selected pack: `adk` (recommended: `generic`)" in sanity_md
    assert "deploy: `agent-engine`" in sanity_md

    # P2-1, P2-2, P2-3, P2-6: ADK greenfield summary has single-prefixed templates, deduped warnings, Greenfield heading, and CLAUDE.md/.gitignore.
    gf_draft = build_draft_profile(gf_facts, pack="adk", roster_preset="lean")
    gf_draft.update({
        "confirmed_by": "Carlos",
        "mission": "Deliver a reliable ADK concierge agent with strict safety guardrails.",
        "non_goals": ["No direct database writes."],
        "diversity_profile": "cross-vendor",
        "harnesses": {"default": "antigravity-vertex", "claude_model_garden_enabled": False},
        "missing_binaries": ["jq"],
    })
    gf_summary = build_blueprint_summary(gf_draft, repo_dir=gf_repo)
    templates = {row["role"]: row["template"] for row in gf_summary["roles_and_models"]["enabled"]}
    assert templates["adk-deployer"] == "adk-deployer"
    assert templates["adk-eval-tester"] == "adk-eval-tester"
    assert templates["coordinator"] == "adk-coordinator"
    assert all("adk-adk-" not in tpl for tpl in templates.values())
    claude_warns = [w for w in gf_summary["validation_warnings"] if "claude_model_garden_enabled" in w]
    assert len(claude_warns) == 1
    assert "CLAUDE.md (@AGENTS.md bridge)" in gf_summary["planned_outputs"]
    assert ".gitignore (Scion runtime ignores)" in gf_summary["planned_outputs"]
    gf_md = render_blueprint_markdown(gf_summary)
    assert "## 1. Greenfield Target Check (Inferred from Repo)" in gf_md
    assert ".factory/Dockerfile.customer (planned)" in gf_md
    assert "none (pack runtime image)" not in gf_md

    # P2-5: monorepo.subdir/agent_prefix, intake.scope_label, commands.teardown, and not_verifiable_in_sandbox render in Markdown.
    bf_repo = _make_sample_brownfield_repo(tmp_path / "mono-cust")
    bf_draft = build_draft_profile(scan_repository_facts(bf_repo, pack="generic", roster_preset="lean"), pack="generic")
    bf_draft.update({
        "confirmed_by": "Ana",
        "mission": "Ship payments API changes with deterministic CI teardown.",
        "non_goals": ["No billing UI edits."],
        "deploy_target": "custom",
        "monorepo": {"enabled": True, "tool": "pnpm-workspace", "subdir": "services/pay", "agent_prefix": "pay"},
        "intake": {"enabled": True, "provider": "github", "release_label": "factory:ready", "scope_label": "area:pay", "max_concurrent_issues": 2, "cadence_cron": "*/5 * * * *"},
        "commands": {"build": "go build ./...", "lint": "golangci-lint run", "test": "go test ./...", "e2e": "make e2e", "teardown": "make teardown"},
        "not_verifiable_in_sandbox": ["Private ERP webhook behind corporate VPN"],
    })
    bf_md = render_blueprint_markdown(build_blueprint_summary(bf_draft, repo_dir=bf_repo))
    assert "## 1. Brownfield Discovery Sanity Check (Inferred from Repo)" in bf_md
    assert "**Monorepo Scope:** subdir `services/pay` | agent_prefix `pay`" in bf_md
    assert "scope `area:pay`" in bf_md
    assert "teardown `make teardown`" in bf_md
    assert "**Not Verifiable in Sandbox:** Private ERP webhook behind corporate VPN" in bf_md

    # M2: gecx repo with a Dockerfile still resolves deploy_target == ces in both scan and draft.
    gecx_repo = tmp_path / "gecx-docker"
    gecx_repo.mkdir()
    (gecx_repo / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
    gecx_facts = scan_repository_facts(gecx_repo, pack="gecx", roster_preset="lean")
    assert gecx_facts["suggested_deploy_target"] == "ces"
    assert build_draft_profile(gecx_facts, pack="gecx")["deploy_target"] == "ces"

    # P2-22 + L3: hand-authored Dockerfile.customer declared in toolchain.dockerfile is listed as preserved in summary and emit.
    cust_repo = _make_sample_brownfield_repo(tmp_path / "cust-df")
    (cust_repo / ".factory").mkdir()
    (cust_repo / ".factory" / "Dockerfile.customer").write_text(
        f"ARG BASE_IMAGE={PINNED_IMG}\nFROM ${{BASE_IMAGE}}\nUSER root\nRUN apt-get update\nUSER scion\nRUN jq --version\n",
        encoding="utf-8",
    )
    cust_draft = build_draft_profile(scan_repository_facts(cust_repo, pack="generic", roster_preset="lean"), pack="generic")
    cust_draft.update({
        "confirmed_by": "Ana",
        "mission": "Preserve hand-authored customer Dockerfile across emit runs.",
        "non_goals": ["No infrastructure rewrite."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": ["jq"],
        "toolchain": {"dockerfile": ".factory/Dockerfile.customer", "verify_binaries": ["jq --version"]},
    })
    cust_summary = build_blueprint_summary(cust_draft, repo_dir=cust_repo)
    assert ".factory/Dockerfile.customer (preserved)" in cust_summary["planned_outputs"]
    dry = emit_layer3_overlay(cust_repo, cust_draft, dry_run=True)
    assert ".factory/Dockerfile.customer" in dry["preserved_custom_dockerfiles"]
    real = emit_layer3_overlay(cust_repo, cust_draft, dry_run=False)
    assert ".factory/Dockerfile.customer" in real["preserved_custom_dockerfiles"]


@pytest.mark.regression("DOGFOOD-P2-8")
@pytest.mark.regression("DOGFOOD-P2-9")
@pytest.mark.regression("DOGFOOD-P2-10")
@pytest.mark.regression("DOGFOOD-P2-17")
@pytest.mark.regression("DOGFOOD-P2-18")
@pytest.mark.regression("DOGFOOD-P2-20")
def test_p2_bundle2_and_bundle3_cli_scanner_gitops_routing_and_skill(tmp_path: pathlib.Path) -> None:
    """Locks P2-8, P2-9, P2-10, P2-17, P2-18..24 SKILL UX, and P2-20 standalone routing with roster gating."""
    from scripts.lib.onboard_git_ops import open_onboarding_pr
    from scripts.lib.onboard_scanner import detect_repo_drift

    # P2-18..24: SKILL.md conversational UX rules stay concise and complete within 120 lines.
    skill_txt = (REPO_ROOT / "core-gcp-fde" / "skills" / "factory-onboard" / "SKILL.md").read_text(encoding="utf-8")
    assert "2,500" in skill_txt
    assert "lean + named extra roles" in skill_txt
    assert "verbatim" in skill_txt
    assert "existing_hub` Semantics" in skill_txt
    assert len(skill_txt.splitlines()) <= 120

    # P2-9 + L8: package.json build/lint/e2e/test:e2e scripts map to npm, pnpm, and yarn cleanly.
    node_repo = tmp_path / "node-app"
    node_repo.mkdir()
    (node_repo / "package.json").write_text(
        json.dumps({"name": "web", "scripts": {"build": "vite build", "lint": "biome check", "test": "vitest", "test:e2e": "playwright test"}}),
        encoding="utf-8",
    )
    npm_facts = scan_repository_facts(node_repo, pack="generic")
    assert npm_facts["commands"] == {"build": "npm run build", "lint": "npm run lint", "test": "npm test", "e2e": "npm run test:e2e"}
    (node_repo / "yarn.lock").write_text("# yarn lockfile v1\n", encoding="utf-8")
    yarn_facts = scan_repository_facts(node_repo, pack="generic")
    assert yarn_facts["commands"] == {"build": "yarn run build", "lint": "yarn run lint", "test": "yarn test", "e2e": "yarn run test:e2e"}
    (node_repo / "yarn.lock").unlink()
    (node_repo / "bun.lock").write_text("{}\n", encoding="utf-8")
    bun_facts = scan_repository_facts(node_repo, pack="generic")
    assert bun_facts["commands"] == {"build": "bun run build", "lint": "bun run lint", "test": "bun run test", "e2e": "bun run test:e2e"}
    (node_repo / "bun.lock").unlink()
    (node_repo / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
    (node_repo / "package.json").write_text(
        json.dumps({"name": "web", "scripts": {"build": "vite build", "lint": "biome check", "test": "vitest", "e2e": "playwright test"}}),
        encoding="utf-8",
    )
    pnpm_facts = scan_repository_facts(node_repo, pack="generic")
    assert pnpm_facts["commands"] == {"build": "pnpm run build", "lint": "pnpm run lint", "test": "pnpm test", "e2e": "pnpm run e2e"}

    # M-02: scan --drift CLI flag is removed while internal detect_repo_drift() remains intact below.
    r_drift_cli = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(node_repo), "--drift"],
        capture_output=True, text=True, check=False,
    )
    assert r_drift_cli.returncode == 2 and "unrecognized arguments" in r_drift_cli.stderr

    # P2-10: factory-owned AGENTS.md and @AGENTS.md CLAUDE.md do not trigger Day-2 ai_files drift noise.
    gf_repo = tmp_path / "clean-gf"
    gf_repo.mkdir()
    gf_draft = build_draft_profile(scan_repository_facts(gf_repo, pack="generic", roster_preset="lean"), pack="generic")
    gf_draft.update({
        "confirmed_by": "Carlos",
        "mission": "Bootstrap a clean greenfield factory with zero Day-2 drift noise.",
        "non_goals": ["No production writes."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
    })
    emit_layer3_overlay(gf_repo, gf_draft, dry_run=False)
    drift_after = detect_repo_drift(gf_repo)
    assert drift_after["drift_detected"] is False, drift_after
    assert scan_repository_facts(gf_repo, pack="generic")["ai_files_detected"] == []
    # Customer prose added outside factory markers in AGENTS.md is still detected.
    (gf_repo / "AGENTS.md").write_text("# Customer Rules\n" + (gf_repo / "AGENTS.md").read_text(encoding="utf-8"), encoding="utf-8")
    assert "AGENTS.md" in scan_repository_facts(gf_repo, pack="generic")["ai_files_detected"]

    # P2-20 + H2 + M1: routing works with --config alone, fails closed (rc 1) on disabled --role, and matches Stage 03 roster rules.
    from scripts.lib.model_routing import describe_spawn_routing

    r_route = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "routing", "--config", str(gf_repo / ".factory" / "factory.yaml")],
        capture_output=True, text=True, check=False,
    )
    assert r_route.returncode == 0, r_route.stdout + r_route.stderr
    route_data = json.loads(r_route.stdout)
    assert "developer" in route_data["roles"]
    assert "kaizen-analyst" in route_data["roles"]
    assert "doc-writer" not in route_data["roles"]
    assert "doc-writer" in route_data.get("disabled_roles", [])
    r_disabled_role = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "routing", "--config", str(gf_repo / ".factory" / "factory.yaml"), "--role", "doc-writer"],
        capture_output=True, text=True, check=False,
    )
    assert r_disabled_role.returncode == 1
    blocked_payload = json.loads(r_disabled_role.stdout)
    assert blocked_payload["gate"] == "blocked" and blocked_payload["disabled"] is True and blocked_payload["roles"] == {}

    # M1 parity checks: lean + 5 core roles keeps kaizen-analyst, full + kaizen=false disables kaizen-analyst, full partial keeps reviewers, prefixed key normalizes.
    lean_5_cfg = {
        "pack": "generic",
        "diversity_profile": "cross-model",
        "kaizen": {"enabled": True},
        "roster": {"preset": "lean", "enabled_roles": ["coordinator", "developer", "code-reviewer", "security-auditor", "test-engineer"]},
        "model_routing": {"sw-developer": {"harness": "antigravity-vertex", "model": "extra-large", "thinking_level": 100}},
    }
    lean_5_out = describe_spawn_routing(lean_5_cfg)
    assert "kaizen-analyst" in lean_5_out["roles"]
    assert "developer" in lean_5_out["roles"]
    full_off_cfg = {
        "pack": "generic",
        "diversity_profile": "cross-model",
        "kaizen": {"enabled": False},
        "roster": {"preset": "full", "enabled_roles": ["coordinator", "developer"]},
    }
    full_off_out = describe_spawn_routing(full_off_cfg)
    assert "code-reviewer" in full_off_out["roles"] and "security-auditor" in full_off_out["roles"]
    assert "kaizen-analyst" not in full_off_out["roles"]
    assert describe_spawn_routing(full_off_cfg, "kaizen-analyst")["gate"] == "blocked"

    # P2-17 + H1: best_effort returns pushed_manual_mr without calling gh, and squash-merged branches recreate cleanly from base.
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    work = tmp_path / "gitlab-work"
    subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ops@example.com"], cwd=work, check=True)
    subprocess.run(["git", "config", "user.name", "Ops"], cwd=work, check=True)
    (work / "README.md").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=work, check=True, capture_output=True)

    (work / "factory.txt").write_text("day0\n", encoding="utf-8")
    pr1 = open_onboarding_pr(work, "demo", "main", ["factory.txt"], git_support_tier="best_effort")
    assert pr1["status"] == "pushed_manual_mr"
    assert "Merge Request" in pr1["manual_commands"][0]

    # Probe A + B + C (P2-H1, P2-M1): add an unpushed WIP commit on Day-0 branch, squash-merge keeping remote head,
    # and advance factory.txt on main. Day-2 must cut a fresh suffixed branch from HEAD without dropping WIP.
    (work / "wip.txt").write_text("unpushed wip\n", encoding="utf-8")
    subprocess.run(["git", "add", "wip.txt"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-m", "unpushed wip commit"], cwd=work, check=True, capture_output=True)
    wip_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, text=True).strip()

    subprocess.run(["git", "checkout", "main"], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "merge", "--squash", "chore/factory-onboarding-demo"], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "squash onboard"], cwd=work, check=True, capture_output=True)
    (work / "factory.txt").write_text("day1-hotfix-on-main\n", encoding="utf-8")
    subprocess.run(["git", "add", "factory.txt"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-m", "hotfix factory.txt on main"], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=work, check=True, capture_output=True)
    main_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, text=True).strip()

    (work / "factory.txt").write_text("day2\n", encoding="utf-8")
    pr2 = open_onboarding_pr(work, "demo", "main", ["factory.txt"], git_support_tier="best_effort")
    assert pr2["status"] == "pushed_manual_mr", pr2
    assert pr2["branch"].startswith("chore/factory-onboarding-demo-")
    parent_sha = subprocess.check_output(["git", "rev-parse", "HEAD~1"], cwd=work, text=True).strip()
    assert parent_sha == main_sha
    # Original branch still points at the unpushed WIP commit (zero data loss, M8 / P2-H1).
    preserved_sha = subprocess.check_output(["git", "rev-parse", "refs/heads/chore/factory-onboarding-demo"], cwd=work, text=True).strip()
    assert preserved_sha == wip_sha


@pytest.mark.regression("ISSUE-COMMENTARY")
def test_post_issue_updates_defaults_summary_brief_and_day2_preservation(tmp_path: pathlib.Path) -> None:
    """Confirms intake.post_issue_updates defaults by git_support_tier, renders in summary/brief, and survives Day-2 merges."""
    # 1. native_github repo defaults post_issue_updates=True in scan prefill, draft, summary, and bootstrap brief.
    gh_repo = _make_sample_brownfield_repo(tmp_path / "gh-payments")
    gh_facts = scan_repository_facts(gh_repo, pack="generic", roster_preset="lean")
    gh_q = next(q for q in gh_facts["grill_questions"] if q["id"] == "autonomy_and_intake")
    assert gh_q["prefilled_from_scan"]["post_issue_updates"] is True

    gh_draft = build_draft_profile(gh_facts, pack="generic", roster_preset="lean", schema_version="2")
    assert gh_draft["git_support_tier"] == "native_github"
    assert gh_draft["intake"]["post_issue_updates"] is True
    gh_draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Deliver verified Pix webhook endpoints with low-noise GitHub Issue commentary.",
        "non_goals": ["No direct production deploys without human PR approval."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    gh_sum = build_blueprint_summary(gh_draft, repo_dir=gh_repo)
    assert gh_sum["cost_and_limits"]["intake"]["post_issue_updates"] is True
    gh_md = render_blueprint_markdown(gh_sum)
    assert "GitHub Issue Updates (`intake.post_issue_updates`):** `true`" in gh_md
    assert "<!-- scion-factory -->" in gh_md

    emit_layer3_overlay(gh_repo, gh_draft, PINNED_IMG, PROFILE_SCHEMA)
    brief_on = (gh_repo / ".factory" / "coordinator-bootstrap-brief.md").read_text(encoding="utf-8")
    assert "read `intake.post_issue_updates` from `.factory/factory.yaml` before posting" in brief_on
    assert "intake.post_issue_updates=true" in brief_on
    assert "<!-- scion-factory -->" in brief_on
    assert validate_factory_repo(gh_repo)["ok"] is True

    # 2. Legacy factory.yaml omitting intake entirely or omitting post_issue_updates validates, summarizes, and re-emits cleanly (L7e).
    cfg_path = gh_repo / ".factory" / "factory.yaml"
    legacy_no_intake = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    legacy_no_intake.pop("intake", None)
    cfg_path.write_text(yaml.safe_dump(legacy_no_intake, sort_keys=False), encoding="utf-8")
    assert validate_factory_repo(gh_repo)["ok"] is True
    legacy_sum = build_blueprint_summary(legacy_no_intake, repo_dir=gh_repo)
    assert legacy_sum["cost_and_limits"]["intake"]["post_issue_updates"] is True
    assert "GitHub Issue Updates (`intake.post_issue_updates`):** `true`" in render_blueprint_markdown(legacy_sum)
    emit_layer3_overlay(gh_repo, legacy_no_intake, PINNED_IMG, PROFILE_SCHEMA)
    assert "intake.post_issue_updates=true" in (gh_repo / ".factory" / "coordinator-bootstrap-brief.md").read_text(encoding="utf-8")

    # 3. Manual Day-2 opt-out in factory.yaml stays valid without stale imperative contradiction in brief (M2)
    # and survives an unseeded default re-emit.
    opt_out_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    opt_out_cfg["intake"] = {**(opt_out_cfg.get("intake") or {}), "post_issue_updates": False}
    cfg_path.write_text(yaml.safe_dump(opt_out_cfg, sort_keys=False), encoding="utf-8")
    assert validate_factory_repo(gh_repo)["ok"] is True
    stale_brief = (gh_repo / ".factory" / "coordinator-bootstrap-brief.md").read_text(encoding="utf-8")
    assert "read `intake.post_issue_updates` from `.factory/factory.yaml` before posting" in stale_brief
    assert "skip silently if set to `false`" in stale_brief

    unseeded_sum = build_blueprint_summary(gh_draft, repo_dir=gh_repo)
    assert unseeded_sum["cost_and_limits"]["intake"]["post_issue_updates"] is False
    assert any("intake.post_issue_updates" in n for n in unseeded_sum["preserved_day2_overrides"])
    assert "GitHub Issue Updates (`intake.post_issue_updates`):** `false`" in render_blueprint_markdown(unseeded_sum)

    emit_layer3_overlay(gh_repo, gh_draft, PINNED_IMG, PROFILE_SCHEMA)
    after_unseeded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert after_unseeded["intake"]["post_issue_updates"] is False
    brief_off = (gh_repo / ".factory" / "coordinator-bootstrap-brief.md").read_text(encoding="utf-8")
    assert "intake.post_issue_updates=false" in brief_off
    assert "opt-out active" in brief_off

    # 4. Seeded Day-2 draft honors toggling false -> true intentionally without --replace-existing.
    seeded_path = tmp_path / "seeded-day2.yaml"
    r_seed = subprocess.run(
        [sys.executable, str(ONBOARD_CLI), "scan", "--repo", str(gh_repo), "--emit-draft", str(seeded_path)],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(r_seed.stdout)["seeded_from_existing_config"] == ".factory/factory.yaml"
    seeded_draft = yaml.safe_load(seeded_path.read_text(encoding="utf-8"))
    assert seeded_draft["intake"]["post_issue_updates"] is False
    seeded_draft["intake"]["post_issue_updates"] = True
    emit_layer3_overlay(gh_repo, seeded_draft, PINNED_IMG, PROFILE_SCHEMA)
    assert yaml.safe_load(cfg_path.read_text(encoding="utf-8"))["intake"]["post_issue_updates"] is True

    # 5. best_effort (GitLab) repo resolves post_issue_updates=False without writing a sticky literal false,
    # so migrating origin to GitHub flips to True while an explicit human opt-out survives round-trips (L2, R2-M1).
    gl_repo = tmp_path / "gl-payments"
    gl_repo.mkdir()
    (gl_repo / ".git").mkdir()
    (gl_repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (gl_repo / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://gitlab.com/example-org/gl-payments.git\n',
        encoding="utf-8",
    )
    (gl_repo / "pyproject.toml").write_text('[project]\nname = "gl-payments"\n', encoding="utf-8")
    gl_facts = scan_repository_facts(gl_repo, pack="generic", roster_preset="lean")
    gl_q = next(q for q in gl_facts["grill_questions"] if q["id"] == "autonomy_and_intake")
    assert gl_q["prefilled_from_scan"]["post_issue_updates"] is False

    gl_draft = build_draft_profile(gl_facts, pack="generic", roster_preset="lean", schema_version="2")
    assert gl_draft["git_support_tier"] == "best_effort"
    assert "post_issue_updates" not in gl_draft["intake"]
    gl_draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Deliver verified GitLab payment endpoints in best-effort mode.",
        "non_goals": ["No direct production deploys."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    gl_sum = build_blueprint_summary(gl_draft, repo_dir=gl_repo)
    assert gl_sum["cost_and_limits"]["intake"]["post_issue_updates"] is False
    assert "best_effort" in render_blueprint_markdown(gl_sum)
    emit_layer3_overlay(gl_repo, gl_draft, PINNED_IMG, PROFILE_SCHEMA)
    # Re-emitting unseeded on GitLab must keep post_issue_updates omitted (never materialize a sticky tier-default false).
    emit_layer3_overlay(gl_repo, gl_draft, PINNED_IMG, PROFILE_SCHEMA)
    gl_emitted = yaml.safe_load((gl_repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert "post_issue_updates" not in gl_emitted["intake"]
    gl_brief = (gl_repo / ".factory" / "coordinator-bootstrap-brief.md").read_text(encoding="utf-8")
    assert "intake.post_issue_updates=false" in gl_brief
    assert "best_effort" in gl_brief

    # T1: migrate origin from GitLab to GitHub and re-emit unseeded -> automatically enables post_issue_updates=True.
    (gl_repo / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/example-org/gl-payments.git\n',
        encoding="utf-8",
    )
    migrated_facts = scan_repository_facts(gl_repo, pack="generic", roster_preset="lean")
    migrated_draft = build_draft_profile(migrated_facts, pack="generic", roster_preset="lean", schema_version="2")
    migrated_draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Deliver verified GitHub payment endpoints after migration.",
        "non_goals": ["No direct production deploys."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    emit_layer3_overlay(gl_repo, migrated_draft, PINNED_IMG, PROFILE_SCHEMA)
    migrated_cfg = yaml.safe_load((gl_repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert migrated_cfg["git_support_tier"] == "native_github"
    assert migrated_cfg["intake"]["post_issue_updates"] is True

    # T2b (R2-M1): explicit human opt-out on GitHub survives a round-trip GitHub -> GitLab -> GitHub unseeded re-emit.
    migrated_cfg["intake"]["post_issue_updates"] = False
    (gl_repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(migrated_cfg, sort_keys=False), encoding="utf-8")
    (gl_repo / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://gitlab.com/example-org/gl-payments.git\n',
        encoding="utf-8",
    )
    rt_gl_draft = build_draft_profile(scan_repository_facts(gl_repo, pack="generic", roster_preset="lean"), pack="generic", roster_preset="lean", schema_version="2")
    rt_gl_draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Deliver verified GitLab payment endpoints after temporary move.",
        "non_goals": ["No direct production deploys."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    emit_layer3_overlay(gl_repo, rt_gl_draft, PINNED_IMG, PROFILE_SCHEMA)
    mid_cfg = yaml.safe_load((gl_repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert mid_cfg["git_support_tier"] == "best_effort"
    assert mid_cfg["intake"]["post_issue_updates"] is False

    (gl_repo / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/example-org/gl-payments.git\n',
        encoding="utf-8",
    )
    rt_gh_draft = build_draft_profile(scan_repository_facts(gl_repo, pack="generic", roster_preset="lean"), pack="generic", roster_preset="lean", schema_version="2")
    rt_gh_draft.update({
        "confirmed_by": "Ana Silva",
        "mission": "Deliver verified GitHub payment endpoints with preserved opt-out.",
        "non_goals": ["No direct production deploys."],
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "missing_binaries": [],
        "heavy_test_binaries": [],
    })
    rt_gh_sum = build_blueprint_summary(rt_gh_draft, repo_dir=gl_repo)
    assert rt_gh_sum["cost_and_limits"]["intake"]["post_issue_updates"] is False
    assert any("intake.post_issue_updates" in n for n in rt_gh_sum["preserved_day2_overrides"])
    emit_layer3_overlay(gl_repo, rt_gh_draft, PINNED_IMG, PROFILE_SCHEMA)
    final_cfg = yaml.safe_load((gl_repo / ".factory" / "factory.yaml").read_text(encoding="utf-8"))
    assert final_cfg["git_support_tier"] == "native_github"
    assert final_cfg["intake"]["post_issue_updates"] is False



