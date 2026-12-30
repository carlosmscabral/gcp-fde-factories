"""Tests for offline Release Kit composition, pack scaffold parity, out-of-tree packs, and CLI contracts."""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys

import pytest
import yaml

from canaries.gecx.check_cli_contract import check_contract_snapshot
from scripts.build import run_check
from scripts.lib.lock_verifier import scan_for_floating_uris
from scripts.lib.release_kit import build_release_kit
from tests.helpers.paths import REPO_ROOT

SCAFFOLD_DIRS = sorted(p for p in (REPO_ROOT / "packs").glob("*/repo-scaffold") if (p / "AGENTS.md").is_file())

FORBIDDEN_TEMPLATE_KEYS = {
    "name",
    "model",
    "harness",
    "harness_config",
    "default_harness_config",
    "image",
    "resources",
    "volumes",
    "kubernetes",
    "hub",
    "telemetry",
    "persistence",
}


def _assert_templates_follow_scion_v04_rules(
    out_dir: pathlib.Path, prefix: str, expected_count: int
) -> set[str]:
    """Asserts every generated template obeys offline Scion v0.4 rules and prefix isolation."""
    assert scan_for_floating_uris(out_dir / "templates") == []
    tpl_dirs = sorted(p for p in (out_dir / "templates").iterdir() if p.is_dir())
    assert len(tpl_dirs) == expected_count

    for tdir in tpl_dirs:
        assert tdir.name.startswith(f"{prefix}-")
        assert not tdir.name.startswith(f"{prefix}-{prefix}-")
        cfg_file = tdir / "scion-agent.yaml"
        assert cfg_file.is_file() and not cfg_file.is_symlink()
        agent_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
        assert FORBIDDEN_TEMPLATE_KEYS.isdisjoint(agent_cfg.keys())
        assert agent_cfg["schema_version"] == "1"
        assert agent_cfg["description"]
        assert agent_cfg["agent_instructions"] == "agents.md"
        assert agent_cfg["system_prompt"] == "system-prompt.md"
        for sk_ref in agent_cfg.get("skills", []):
            assert sk_ref["uri"].startswith("skill://scion/global/")
        for content_file in (tdir / "agents.md", tdir / "system-prompt.md"):
            assert content_file.is_file() and not content_file.is_symlink()
            assert content_file.stat().st_size > 0
        agents_text = (tdir / "agents.md").read_text(encoding="utf-8")
        assert f"`{prefix}-*`" in agents_text

    return {d.name for d in tpl_dirs}


def test_release_kit_is_offline_prefix_isolated_and_composes_core_deltas(tmp_path: pathlib.Path) -> None:
    """Verifies packs/gecx Release Kit composes core+pack deltas, excludes build-only libs, and builds template-pack."""
    out_dir = tmp_path / "gecx-kit"
    manifest = build_release_kit(REPO_ROOT, REPO_ROOT / "packs/gecx", out_dir)

    assert manifest["pack"] == "gecx"
    assert manifest["pack_prefix"] == "gecx"
    assert manifest["external_uris_remaining"] == 0
    assert manifest["toolchain_manifest"] == "packs/gecx/toolchain-manifest.json"
    assert "gecx-runtime" in manifest["images"]
    assert set(manifest["harness_configs"]) == {"gecx-claude-vertex", "gecx-antigravity-vertex"}
    assert (out_dir / "scripts" / "verify-verdict.py").is_file()
    assert (out_dir / "deploy" / "01-landing-zone" / "iam.tf").is_file()
    assert (out_dir / "fde-skills" / "factory-onboard" / "SKILL.md").is_file()
    assert (out_dir / "repo-scaffold" / ".factory" / "factory.yaml").is_file()

    # 2D-2: Release Kits materialize Stage 02 pinned Scion variables from compat.yaml (no hardcoded TF defaults).
    scion_auto = json.loads(
        (out_dir / "deploy" / "02-factory-runtime" / "lite-vm" / "scion.auto.tfvars.json").read_text(encoding="utf-8")
    )
    compat_disk = yaml.safe_load((out_dir / "compat.yaml").read_text(encoding="utf-8"))
    assert scion_auto["scion_version"] == compat_disk["scion"]["tested"][0]
    assert scion_auto["scion_binary_sha256"] == compat_disk["scion"]["binary_sha256"]

    # Catalog-only scripts/lib modules must not be shipped inside customer Release Kits (C-19).
    assert not (out_dir / "scripts" / "lib" / "sanitizer.py").exists()
    assert not (out_dir / "scripts" / "lib" / "release_kit.py").exists()

    # Verify Vertex AI-first defaults using Scion generic tiers (zero hardcoded model versions in harness-configs).
    agy_hc = yaml.safe_load((out_dir / "harness-configs" / "gecx-antigravity-vertex" / "config.yaml").read_text(encoding="utf-8"))
    assert agy_hc["auth_selected_type"] == "vertex-ai"
    assert agy_hc["model"] == "extra-large"
    assert "model_aliases" not in agy_hc
    cld_hc = yaml.safe_load((out_dir / "harness-configs" / "gecx-claude-vertex" / "config.yaml").read_text(encoding="utf-8"))
    assert cld_hc["auth_selected_type"] == "vertex-ai"
    assert cld_hc["model"] == "large"
    assert "model_aliases" not in cld_hc
    assert cld_hc["env"]["CLOUD_ML_REGION"] == "global"
    assert "ANTHROPIC_MODEL" not in cld_hc["env"]

    tpl_names = _assert_templates_follow_scion_v04_rules(out_dir, "gecx", expected_count=16)
    assert "gecx-kaizen-analyst" in tpl_names

    # Verify core-gcp-fde/templates/kaizen-analyst/delta.md IS composed before pack delta (KZ-12).
    kz_agents = (out_dir / "templates" / "gecx-kaizen-analyst" / "agents.md").read_text(encoding="utf-8")
    assert "Core FDE Override Rules" in kz_agents
    assert "Pack Override Rules" in kz_agents
    assert "proposal_verifications" in kz_agents

    manifest_disk = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest_disk["skills"]) == 15
    for sk in manifest_disk["skills"]:
        assert len(sk["tree_sha256"]) == 64

    # Verify packs/_template-pack builds cleanly too (C-15).
    tpl_kit = tmp_path / "template-kit"
    tpl_manifest = build_release_kit(REPO_ROOT, REPO_ROOT / "packs/_template-pack", tpl_kit)
    assert tpl_manifest["pack"] == "example-pack"
    assert (tpl_kit / "packs" / "_template-pack" / "Dockerfile").is_file()


def test_adk_release_kit_ships_22_skills_and_adk_runtime_compat(tmp_path: pathlib.Path) -> None:
    """Verifies packs/adk Release Kit builds 16 adk-* templates, 22 skills (incl. docs-update, 7 agents-cli + 3 addyosmani), and adk-runtime."""
    out_dir = tmp_path / "adk-kit"
    manifest = build_release_kit(REPO_ROOT, REPO_ROOT / "packs/adk", out_dir)

    assert manifest["pack"] == "adk"
    assert manifest["external_uris_remaining"] == 0
    assert "adk-runtime" in manifest["images"]
    assert "gecx-runtime" not in manifest["images"]
    assert set(manifest["harness_configs"]) == {"adk-claude-vertex", "adk-antigravity-vertex"}
    assert (out_dir / "packs" / "adk" / "scripts" / "ge_export.py").is_file()

    tpl_names = _assert_templates_follow_scion_v04_rules(out_dir, "adk", expected_count=16)
    assert {"adk-coordinator", "adk-deployer", "adk-eval-tester", "adk-kaizen-analyst"}.issubset(tpl_names)

    assert len(manifest["skills"]) == 22
    skill_names = {s["name"] for s in manifest["skills"]}
    assert {
        "google-agents-cli-workflow",
        "google-agents-cli-adk-code",
        "google-agents-cli-scaffold",
        "google-agents-cli-eval",
        "google-agents-cli-deploy",
        "google-agents-cli-publish",
        "google-agents-cli-observability",
        "test-driven-development",
        "debugging-and-error-recovery",
        "security-and-hardening",
    }.issubset(skill_names)
    assert "spec-driven-development" not in skill_names


def test_release_kit_refuses_deleting_non_kit_directory(tmp_path: pathlib.Path) -> None:
    """Negative test (IB-16): build_release_kit refuses deleting an arbitrary non-empty folder."""
    victim = tmp_path / "precious-folder"
    victim.mkdir()
    (victim / "notes.txt").write_text("do not delete\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Refusing to delete non-empty directory"):
        build_release_kit(REPO_ROOT, REPO_ROOT / "packs/gecx", victim)
    assert (victim / "notes.txt").exists()


def _install_stub_scion(bin_dir: pathlib.Path, log_file: pathlib.Path) -> None:
    """Writes an executable stub scion CLI that records every invocation to log_file."""
    stub = bin_dir / "scion"
    stub.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
if [[ "$1" == "version" ]]; then
  echo "scion version v0.4.0"
  exit 0
fi
if [[ "$*" == *"service-accounts list"* || "$*" == *"schedule list"* || "$*" == *"project skills list"* ]]; then
  echo "[]"
  exit 0
fi
if [[ "$*" == *" list "* ]]; then
  echo '[{{"name":"coordinator"}}]'
  exit 0
fi
if [[ "$*" == *"service-accounts add"* ]]; then
  echo '{{"id":"sa-stub-1"}}'
  exit 0
fi
if [[ "$*" == *"service-accounts verify"* ]]; then
  echo '{{"verified":true}}'
  exit 0
fi
if [[ "$*" == *"skills resolve"* || "$*" == *"templates pull"* ]]; then
  exit 1
fi
exit 0
""",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)


def test_bootstrap_schedules_weekly_kaizen_by_default_and_enforces_claude_model_garden(tmp_path: pathlib.Path) -> None:
    """Tests bootstrap-hub-project.sh end-to-end: placeholder image guard, global harness sync, Kaizen, and overlay checks."""
    kit_dir = tmp_path / "gecx-kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/gecx", kit_dir)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "scion.log"
    _install_stub_scion(bin_dir, log_file)

    lz = tmp_path / "lz.json"
    lz.write_text(
        json.dumps({
            "hub_project_id": {"value": "cust-hub-proj"},
            "inference_project_id": {"value": "cust-inf-proj"},
            "sandbox_project_id": {"value": "cust-sbx-proj"},
            "worker_sa_email": {"value": "worker@cust-inf-proj.iam.gserviceaccount.com"},
            "sandbox_deployer_sa_email": {"value": "dep@cust-sbx-proj.iam.gserviceaccount.com"},
            "sandbox_evaluator_sa_email": {"value": "eval@cust-sbx-proj.iam.gserviceaccount.com"},
        }),
        encoding="utf-8",
    )

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    py_bin = str(pathlib.Path(sys.executable).parent)
    env = {**os.environ, "HOME": str(fake_home), "PATH": f"{bin_dir}:{py_bin}:{os.environ.get('PATH', '')}"}
    bootstrap = kit_dir / "bootstrap" / "bootstrap-hub-project.sh"
    real_agy_img = "us-central1-docker.pkg.dev/cust-hub/factory-images/gecx-antigravity-runtime@sha256:" + ("a" * 64)
    real_cld_img = "us-central1-docker.pkg.dev/cust-hub/factory-images/gecx-claude-runtime@sha256:" + ("b" * 64)

    # 0. Negative test (C-02/D-01): apply WITHOUT staged real harness images MUST fail closed on placeholder REPLACE_HUB_PROJECT.
    placeholder_fail = subprocess.run(
        [str(bootstrap), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080", "--landing-zone", str(lz), "--backup-dir", str(tmp_path / "bkp0")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert placeholder_fail.returncode != 0
    assert "placeholder image" in placeholder_fail.stderr

    # 1. Default apply with real harness image: schedules daily-kaizen by default (W1-2a), syncs global harness-config, sets max_model_calls.
    log_file.write_text("", encoding="utf-8")
    res = subprocess.run(
        [
            str(bootstrap), "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:8080",
            "--landing-zone", str(lz),
            "--backup-dir", str(tmp_path / "bkp1"),
            "--harness-image-antigravity", real_agy_img,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    calls = log_file.read_text(encoding="utf-8")
    assert "schedule create-recurring --name daily-kaizen" in calls
    assert "default_agent_role" not in calls  # read-only in Scion v0.4 server-config API (dbUnwrittenLayer1Paths)
    assert "default_max_model_calls 150" in calls
    assert "hub experiments enable lifecycle.idle_suspend --hub" in calls
    for exp_name in ("web.decisions", "hub.artifacts", "web.artifact_review_editor", "hub.artifact_archive"):
        assert f"hub experiments enable {exp_name} --hub" in calls
    assert "hub settings set telemetry.enabled true --hub" in calls
    assert "hub settings set telemetry.cloud.enabled true --hub" in calls
    assert "hub settings set telemetry.cloud.provider gcp --hub" in calls
    assert "hub settings set telemetry.cloud.gcp_project_id cust-hub-proj --hub" in calls
    assert "default_harness_config gecx-antigravity-vertex" in calls
    assert "harness-config sync gecx-antigravity-vertex --global --hub" in calls
    assert "gecx-claude-vertex --global" not in calls
    staged_agy = yaml.safe_load((fake_home / ".scion" / "harness-configs" / "gecx-antigravity-vertex" / "config.yaml").read_text(encoding="utf-8"))
    assert staged_agy["image"] == real_agy_img
    assert not ({"schema_version", "name", "resources"} & set(staged_agy))

    # 2. Negative test: rollback on 0-template first-install backup must fail closed.
    rb = subprocess.run(
        [str(bootstrap), "rollback", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080", "--backup-dir", str(tmp_path / "bkp1")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert rb.returncode != 0
    assert "0 backed-up templates" in rb.stderr

    # 3. Negative test: cross-vendor repo with claude_model_garden_enabled=false must fail closed.
    bad_repo = tmp_path / "bad-repo"
    (bad_repo / ".factory").mkdir(parents=True)
    (bad_repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump({
            "schema_version": "2",
            "slug": "bad-repo",
            "pack": "gecx",
            "pack_version": "0.8.0",
            "confirmed_by": "Ana Silva",
            "mode": "sandbox-direct",
            "deploy_target": "ces",
            "diversity_profile": "cross-vendor",
            "autonomy": "standard",
            "git_flow": {
                "base_branch": "main",
                "branch_pattern": "feat/<issue>-<slug>",
                "commit_convention": "conventional-commits",
                "ci_platform": "github-actions",
            },
            "commands": {"lint": "ruff check .", "test": "pytest -q"},
            "harnesses": {"default": "antigravity-vertex", "claude_model_garden_enabled": False},
            "limits": {"default_max_duration": "2h", "default_max_turns": 60, "auto_suspend_idle": True},
            "overlay_skills": [],
        }),
        encoding="utf-8",
    )
    bad = subprocess.run(
        [str(bootstrap), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080", "--repo", str(bad_repo)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0
    assert "claude_model_garden_enabled is false" in bad.stderr

    # 4. Explicit opt-out kaizen.enabled=false skips schedule creation, and claude_model_garden_enabled=true syncs Claude globally.
    log_file.write_text("", encoding="utf-8")
    opt_repo = tmp_path / "opt-repo"
    (opt_repo / ".factory").mkdir(parents=True)
    (opt_repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump({
            "schema_version": "2",
            "slug": "opt-repo",
            "pack": "gecx",
            "pack_version": "0.8.0",
            "confirmed_by": "Ana Silva",
            "mode": "sandbox-direct",
            "deploy_target": "ces",
            "diversity_profile": "cross-vendor",
            "autonomy": "standard",
            "git_flow": {
                "base_branch": "main",
                "branch_pattern": "feat/<issue>-<slug>",
                "commit_convention": "conventional-commits",
                "ci_platform": "github-actions",
            },
            "commands": {"lint": "ruff check .", "test": "pytest -q"},
            "harnesses": {
                "default": "antigravity-vertex",
                "claude_model_garden_enabled": True,
                "vertex_claude_region": "global",
            },
            "kaizen": {"enabled": False},
            "limits": {"default_max_duration": "2h", "default_max_turns": 60, "auto_suspend_idle": True},
            "overlay_skills": [],
        }),
        encoding="utf-8",
    )
    res2 = subprocess.run(
        [
            str(bootstrap), "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:8080",
            "--landing-zone", str(lz),
            "--repo", str(opt_repo),
            "--backup-dir", str(tmp_path / "bkp2"),
            "--harness-image-antigravity", real_agy_img,
            "--harness-image-claude", real_cld_img,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res2.returncode == 0, res2.stderr
    calls2 = log_file.read_text(encoding="utf-8")
    assert "schedule create-recurring" not in calls2
    assert "harness-config sync gecx-claude-vertex --global --hub" in calls2

    # 5. Negative test (D-19): overlay-sync rejects overlay skill colliding with pack skill name.
    col_repo = tmp_path / "col-repo"
    (col_repo / ".factory").mkdir(parents=True)
    (col_repo / "skills" / "gcp-fde-guardrails").mkdir(parents=True)
    (col_repo / "skills" / "gcp-fde-guardrails" / "SKILL.md").write_text("# colliding\n", encoding="utf-8")
    (col_repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump({
            "schema_version": "2",
            "slug": "col-repo",
            "pack": "gecx",
            "pack_version": "0.8.0",
            "confirmed_by": "Ana Silva",
            "mode": "sandbox-direct",
            "deploy_target": "ces",
            "diversity_profile": "cross-model",
            "autonomy": "standard",
            "git_flow": {
                "base_branch": "main",
                "branch_pattern": "feat/<issue>-<slug>",
                "commit_convention": "conventional-commits",
                "ci_platform": "github-actions",
            },
            "commands": {"lint": "ruff check .", "test": "pytest -q"},
            "limits": {"default_max_duration": "2h", "default_max_turns": 60, "auto_suspend_idle": True},
            "overlay_skills": [{"dir": "skills/gcp-fde-guardrails", "version": "1.0.0"}],
        }),
        encoding="utf-8",
    )
    col_res = subprocess.run(
        [str(bootstrap), "overlay-sync", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080", "--repo", str(col_repo)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert col_res.returncode != 0
    assert "collides" in col_res.stderr


@pytest.mark.regression("HC-04")
def test_template_pack_out_of_tree_check_and_release_kit(tmp_path: pathlib.Path) -> None:
    """Verifies HC04-F1: cloning packs/_template-pack out-of-tree passes run_check and build_release_kit."""
    pack_dir = tmp_path / "demo-pack"
    shutil.copytree(REPO_ROOT / "packs/_template-pack", pack_dir)
    fpath = pack_dir / "pack.yaml"
    txt = fpath.read_text(encoding="utf-8")
    txt = (
        txt.replace("_template-pack", "demo-pack")
        .replace("example-pack", "demo-pack")
        .replace('prefix: "example"', 'prefix: "demo"')
    )
    fpath.write_text(txt, encoding="utf-8")

    assert run_check(str(pack_dir)) == 0
    kit_out = tmp_path / "demo-kit"
    manifest = build_release_kit(REPO_ROOT, pack_dir, kit_out)
    assert manifest["pack"] == "demo-pack"
    assert (kit_out / "packs/demo-pack/Dockerfile").is_file()

    readme = (REPO_ROOT / "packs/_template-pack/README.md").read_text(encoding="utf-8")
    assert "compat.yaml" in readme
    assert "runtime_image.dockerfile" in readme


@pytest.mark.parametrize("scaffold", SCAFFOLD_DIRS, ids=lambda p: p.parent.name)
def test_repo_scaffold_agents_claude_gemini_parity(scaffold: pathlib.Path) -> None:
    """Confirms CLAUDE.md and GEMINI.md import AGENTS.md via @AGENTS.md in every pack repo-scaffold (W0-5)."""
    assert (scaffold / "AGENTS.md").is_file()
    assert (scaffold / "CLAUDE.md").read_text(encoding="utf-8").strip() == "@AGENTS.md"
    assert (scaffold / "GEMINI.md").read_text(encoding="utf-8").strip() == "@AGENTS.md"


def test_cli_contract_snapshot_covers_all_required_cxas_1_12_flags() -> None:
    """Confirms the Spike-captured cxas 1.12.0 contract snapshot contains all required flags."""
    assert check_contract_snapshot(REPO_ROOT / "canaries/gecx/cxas_1.12.0_cli_contract.json") == []


def test_release_kit_grants_extended_limits_only_to_coordinator(tmp_path: pathlib.Path) -> None:
    """Confirms Release Kit sets 0s wall-clock and 400/800 token caps on coordinator templates while leaf workers inherit Hub defaults."""
    kit_dir = tmp_path / "adk-kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/adk", kit_dir)

    coord_yaml = yaml.safe_load((kit_dir / "templates/adk-coordinator/scion-agent.yaml").read_text(encoding="utf-8"))
    dev_yaml = yaml.safe_load((kit_dir / "templates/adk-developer/scion-agent.yaml").read_text(encoding="utf-8"))

    # "0s" satisfies Scion agent-v1.schema.json regex ^[0-9]+(s|m|h)$, blocks Hub 2h fallback, and disables wall-clock kill.
    assert coord_yaml["max_duration"] == "0s"
    assert re.fullmatch(r"[0-9]+(s|m|h)", coord_yaml["max_duration"])
    assert coord_yaml["max_turns"] == 400
    assert coord_yaml["max_model_calls"] == 800
    assert "SA slot: coordinator" in coord_yaml["description"]

    assert "max_duration" not in dev_yaml
    assert "max_turns" not in dev_yaml
    assert "max_model_calls" not in dev_yaml


@pytest.mark.regression("W2-M")
def test_release_kit_lib_allowlist_covers_transitive_imports_and_excludes_maintainer_tools(tmp_path: pathlib.Path) -> None:
    """Locks W2-M: RELEASE_KIT_LIB_ALLOWLIST includes every transitive runtime import and zero maintainer tools."""
    import ast
    from scripts.lib.release_kit import RELEASE_KIT_LIB_ALLOWLIST

    def _lib_imports(py_path: pathlib.Path) -> set[str]:
        tree = ast.parse(py_path.read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("scripts.lib."):
                found.add(f"{node.module.split('.')[2]}.py")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("scripts.lib."):
                        found.add(f"{alias.name.split('.')[2]}.py")
        return found

    roots = [
        *sorted((REPO_ROOT / "core-gcp-fde" / "scripts").glob("*.py")),
        *sorted((REPO_ROOT / "deploy" / "03-hub-bootstrap").rglob("*.py")),
        REPO_ROOT / "scripts" / "verify-verdict.py",
        *sorted((REPO_ROOT / "packs").glob("*/scripts/*.py")),
    ]
    closure: set[str] = {"__init__.py", "iap_sa_auth.py"}
    queue: list[str] = []
    for root in roots:
        for mod in sorted(_lib_imports(root)):
            if mod not in closure:
                closure.add(mod)
                queue.append(mod)
    while queue:
        cur = queue.pop(0)
        mod_path = REPO_ROOT / "scripts" / "lib" / cur
        assert mod_path.is_file(), f"Missing runtime module imported by Release Kit: {cur}"
        for dep in sorted(_lib_imports(mod_path)):
            if dep not in closure:
                closure.add(dep)
                queue.append(dep)

    allowset = set(RELEASE_KIT_LIB_ALLOWLIST)
    missing = sorted(closure - allowset)
    extra = sorted(allowset - closure)
    assert missing == [], f"RELEASE_KIT_LIB_ALLOWLIST missing runtime modules: {missing}"
    assert extra == [], f"RELEASE_KIT_LIB_ALLOWLIST contains unused modules: {extra}"

    kit_dir = tmp_path / "generic-kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/generic", kit_dir)
    shipped = {p.name for p in (kit_dir / "scripts" / "lib").glob("*.py")}
    assert shipped == allowset
    for forbidden in ("cli.py", "doctor.py", "doctor_gcp.py", "release_kit.py", "sanitizer.py", "upstream_bump.py"):
        assert forbidden not in shipped

