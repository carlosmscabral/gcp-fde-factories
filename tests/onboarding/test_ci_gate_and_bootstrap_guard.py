"""Regression tests for Fix 1: proportional git_flow.ci_gate, managed markers, L1 hardening, and H1 bootstrap guard.

Verifies all five surfaces (schema/validator, emitter/summary, prereqs, doctor, and Stage 03 parser)
plus real Git subprocess tests of the extracted bootstrap guard across gecx, adk, and generic workflows.
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
from typing import Any

import pytest
import yaml

from scripts.lib.ci_gate import (
    MANAGED_WORKFLOW_PREFIX,
    inspect_managed_workflow,
    render_generic_l1_ci_workflow,
    resolve_effective_ci_gate,
    validate_ci_gate_and_commands,
    wrap_managed_workflow,
)
from scripts.lib.doctor import compute_shared_hub_delta, run_doctor
from scripts.lib.onboard_emitter import emit_layer3_overlay
from scripts.lib.onboard_summary import build_blueprint_summary, render_blueprint_markdown
from scripts.lib.onboard_validator import check_v2_readiness
from scripts.lib.prereqs_generator import generate_prereqs_plan
from scripts.lib.prereqs_renderer import render_access_request_markdown
from tests.helpers.paths import REPO_ROOT

SCHEMA_PATH = REPO_ROOT / "schemas" / "factory.schema.json"
PINNED_IMAGE = "us-central1-docker.pkg.dev/demo-hub/factory-images/generic-runtime@sha256:" + ("a" * 64)


def _base_profile(
    *,
    pack: str = "generic",
    mode: str = "sandbox-direct",
    deploy_target: str = "none",
    ci_gate: str | None = None,
    commands: dict[str, str] | None = None,
    disabled_roles: list[str] | None = None,
    git_support_tier: str = "native_github",
    monorepo: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Builds a minimal valid v2 factory profile for Fix 1 unit tests."""
    gf: dict[str, Any] = {
        "base_branch": "main",
        "branch_pattern": "feat/<issue>-<slug>",
        "commit_convention": "conventional-commits",
        "ci_platform": "github-actions",
        "workflows": [],
    }
    if ci_gate is not None:
        gf["ci_gate"] = ci_gate
    prof: dict[str, Any] = {
        "schema_version": "2",
        "slug": "demo-ci-app",
        "pack": pack,
        "pack_version": "0.12.0",
        "confirmed_by": "Ana Silva",
        "existing_hub": False,
        "mode": mode,
        "deploy_target": deploy_target,
        "diversity_profile": "cross-model",
        "autonomy": "supervised",
        "git_support_tier": git_support_tier,
        "mission": "Deliver a fast demo service with proportional CI checks.",
        "git_flow": gf,
        "commands": commands or {"build": "python3 -m py_compile app.py", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "roster": {
            "preset": "lean",
            "enabled_roles": ["coordinator", "developer", "code-reviewer", "security-auditor", "test-engineer"],
            "disabled_roles": disabled_roles or [],
            "max_wip": 3,
            "reviewer_replicas": 1,
        },
        "limits": {
            "default_max_duration": "2h",
            "default_max_turns": 60,
            "default_max_model_calls": 150,
            "auto_suspend_idle": True,
        },
    }
    if monorepo is not None:
        prof["monorepo"] = monorepo
    return prof


def _git(repo: pathlib.Path, *args: str) -> str:
    """Runs git inside repo and returns stripped stdout."""
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        text=True,
        capture_output=True,
    )
    return proc.stdout.strip()


def _init_git_repo_with_base(repo: pathlib.Path, files: dict[str, str]) -> str:
    """Creates a Git repository with one base commit containing files and returns base SHA."""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base commit")
    return _git(repo, "rev-parse", "HEAD")


def _commit_pr_files(repo: pathlib.Path, files: dict[str, str]) -> str:
    """Creates a PR branch commit with files and returns head SHA."""
    _git(repo, "checkout", "-b", "feat/onboarding")
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "pr commit")
    return _git(repo, "rev-parse", "HEAD")


@pytest.mark.regression("DOGFOOD-FIX1")
@pytest.mark.parametrize(
    ("pack", "job_key", "runtime_env_var", "wf_rel"),
    [
        ("generic", "verify-verdict", "GENERIC_RUNTIME_IMAGE", "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml"),
        ("gecx", "l2-ces-eval", "GECX_RUNTIME_IMAGE", "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml"),
        ("adk", "l2-adk-eval", "ADK_RUNTIME_IMAGE", "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml"),
    ],
)
def test_h1_verdict_gate_bootstrap_guard_structural_and_five_cases(
    tmp_path: pathlib.Path,
    pack: str,
    job_key: str,
    runtime_env_var: str,
    wf_rel: str,
) -> None:
    """Verifies H1 cases (a)-(e), M5 independent Job 2 detect-bootstrap, and M-F1-c always() gating."""
    wf_path = REPO_ROOT / wf_rel
    doc = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    # Job 1 (l1-ci) must hold zero WIF permissions and Job 2 must evaluate detect-bootstrap independently (M5).
    l1_job = doc["jobs"]["l1-ci"]
    assert l1_job["permissions"] == {"contents": "read"}
    assert "outputs" not in l1_job
    job = doc["jobs"][job_key]
    assert job["needs"] == "l1-ci"
    steps = job["steps"]
    detect_step = next(s for s in steps if s.get("id") == "detect-bootstrap")
    bash_script = str(detect_step["run"])

    # Every step after detect-bootstrap (including always() Janitor steps) must gate on bootstrap != 'true' (M-F1-c).
    detect_idx = steps.index(detect_step)
    for later_step in steps[detect_idx + 1 :]:
        cond = str(later_step.get("if") or "")
        assert "steps.detect-bootstrap.outputs.bootstrap != 'true'" in cond, (pack, later_step.get("name"), cond)
        if "always()" in cond:
            assert "steps.detect-bootstrap.outcome == 'success'" in cond, (pack, later_step.get("name"), cond)

    gate_rel = f".github/workflows/{pack}-verdict-gate.yml"

    def _run_detect(
        repo: pathlib.Path,
        *,
        base_sha: str,
        head_sha: str,
        runtime_img: str,
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        gh_out = tmp_path / f"gh-out-{pack}-{abs(hash((str(repo), base_sha, head_sha, runtime_img)))}.txt"
        gh_out.write_text("", encoding="utf-8")
        env = {
            **os.environ,
            runtime_env_var: runtime_img,
            "BASE_SHA": base_sha,
            "PR_HEAD_SHA": head_sha,
            "PACK_GATE_WORKFLOW": gate_rel,
            "GITHUB_OUTPUT": str(gh_out),
        }
        proc = subprocess.run(
            ["bash", "-eu", "-o", "pipefail", "-c", bash_script],
            cwd=repo,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        return proc, gh_out.read_text(encoding="utf-8")

    # Case (a): missing BASE_SHA commit fails closed.
    repo_a = tmp_path / f"{pack}-case-a"
    _init_git_repo_with_base(repo_a, {"README.md": "hello\n"})
    head_a = _commit_pr_files(repo_a, {".factory/factory.yaml": "schema_version: '2'\n", gate_rel: "name: gate\n"})
    proc_a, _ = _run_detect(repo_a, base_sha="0" * 40, head_sha=head_a, runtime_img="")
    assert proc_a.returncode != 0
    assert "history is unavailable" in proc_a.stdout

    # Case (b): monorepo already onboarded (.factory/web/factory.yaml on base) fails closed when digest is empty.
    repo_b = tmp_path / f"{pack}-case-b"
    base_b = _init_git_repo_with_base(repo_b, {".factory/web/factory.yaml": "schema_version: '2'\n"})
    head_b = _commit_pr_files(repo_b, {".factory/api/factory.yaml": "schema_version: '2'\n", gate_rel: "name: gate\n"})
    proc_b, _ = _run_detect(repo_b, base_sha=base_b, head_sha=head_b, runtime_img="")
    assert proc_b.returncode != 0
    assert "already-onboarded repository" in proc_b.stdout

    # Case (c): onboarding PR touching non-onboarding source code fails closed.
    repo_c = tmp_path / f"{pack}-case-c"
    base_c = _init_git_repo_with_base(repo_c, {"README.md": "hello\n"})
    head_c = _commit_pr_files(
        repo_c,
        {
            ".factory/factory.yaml": "schema_version: '2'\n",
            gate_rel: "name: gate\n",
            "src/backdoor.py": "print('evil')\n",
        },
    )
    proc_c, _ = _run_detect(repo_c, base_sha=base_c, head_sha=head_c, runtime_img="")
    assert proc_c.returncode != 0
    assert "non-onboarding files" in proc_c.stdout

    # Case (d): unpinned non-empty runtime image fails closed even on a valid onboarding PR.
    repo_d = tmp_path / f"{pack}-case-d"
    base_d = _init_git_repo_with_base(repo_d, {"README.md": "hello\n"})
    head_d = _commit_pr_files(
        repo_d,
        {
            ".factory/factory.yaml": "schema_version: '2'\n",
            ".factory/coordinator-bootstrap-brief.md": "# Standby\n",
            gate_rel: "name: gate\n",
            ".github/CODEOWNERS": "/.github/ @acme\n",
            "AGENTS.md": "# Agents\n",
            "CLAUDE.md": "@AGENTS.md\n",
            ".gitignore": ".scion/agents/\n",
            "skills/demo-repo-conventions/SKILL.md": "# Conv\n",
            "docs/onboarding.md": "# Note\n",
        },
    )
    proc_d_unpinned, _ = _run_detect(repo_d, base_sha=base_d, head_sha=head_d, runtime_img="us-central1-docker.pkg.dev/p/r/img:latest")
    assert proc_d_unpinned.returncode != 0
    assert "@sha256:" in proc_d_unpinned.stdout

    # Case (e): valid initial onboarding PR with empty digest succeeds with bootstrap=true.
    proc_e, out_e = _run_detect(repo_d, base_sha=base_d, head_sha=head_d, runtime_img="")
    assert proc_e.returncode == 0, proc_e.stdout + proc_e.stderr
    assert "bootstrap=true" in out_e
    assert "::notice::Initial factory onboarding bootstrap PR detected" in proc_e.stdout

    # Case (f): pinned digest succeeds with bootstrap=false.
    proc_f, out_f = _run_detect(repo_d, base_sha=base_d, head_sha=head_d, runtime_img=PINNED_IMAGE)
    assert proc_f.returncode == 0, proc_f.stdout + proc_f.stderr
    assert "bootstrap=false" in out_f

    # Case (g) (R2-L6): onboarding PR branched behind main still passes via merge-base diff.
    repo_g = tmp_path / f"{pack}-case-g"
    _init_git_repo_with_base(repo_g, {"README.md": "hello\n"})
    head_g = _commit_pr_files(
        repo_g,
        {
            ".factory/factory.yaml": "schema_version: '2'\n",
            gate_rel: "name: gate\n",
            "AGENTS.md": "# Agents\n",
        },
    )
    subprocess.run(["git", "checkout", "main"], cwd=repo_g, check=True, capture_output=True)
    (repo_g / "src").mkdir(parents=True, exist_ok=True)
    (repo_g / "src" / "app.py").write_text("print('new commit on main')\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo_g, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "main-advance"], cwd=repo_g, check=True, capture_output=True)
    base_g1 = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_g, text=True, capture_output=True, check=True
    ).stdout.strip()
    proc_g, out_g = _run_detect(repo_g, base_sha=base_g1, head_sha=head_g, runtime_img="")
    assert proc_g.returncode == 0, proc_g.stdout + proc_g.stderr
    assert "bootstrap=true" in out_g


@pytest.mark.regression("DOGFOOD-FIX1")
@pytest.mark.parametrize(
    ("pack", "mode", "gate_choice"),
    [
        ("gecx", "sandbox-direct", "l1-only"),
        ("gecx", "sandbox-direct", "none"),
        ("gecx", "ci-only", "l1-only"),
        ("gecx", "ci-only", "none"),
        ("adk", "sandbox-direct", "l1-only"),
        ("adk", "sandbox-direct", "none"),
        ("adk", "ci-only", "none"),
    ],
)
def test_m_f1_a_gecx_and_adk_reject_l1_only_and_none_in_validator_and_stage03(
    tmp_path: pathlib.Path,
    pack: str,
    mode: str,
    gate_choice: str,
) -> None:
    """Locks ADR-005 light-first policy: gecx and adk accept l1-only and none freely while invalid gates still fail closed."""
    deploy_target = "ces" if pack == "gecx" else "agent-engine"
    prof = _base_profile(pack=pack, mode=mode, deploy_target=deploy_target, ci_gate=gate_choice)

    gate = check_v2_readiness(prof, SCHEMA_PATH)
    assert gate["ready"] is True, gate["missing_or_weak"]

    repo = tmp_path / f"{pack}-{mode}-{gate_choice}"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(prof, sort_keys=False), encoding="utf-8")
    parse_cli = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py"
    proc = subprocess.run(
        [sys.executable, str(parse_cli), "--repo", str(repo), "--expected-pack", pack],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    # Invalid ci_gate values still fail closed.
    bad_prof = _base_profile(pack=pack, mode=mode, deploy_target=deploy_target, ci_gate="invalid-gate")
    assert validate_ci_gate_and_commands(bad_prof) != []


@pytest.mark.regression("DOGFOOD-FIX1")
def test_m_f1_b_l1_workflow_hardening_hostile_commands_and_monorepo_subdir() -> None:
    """Locks M-F1-b: rejects ${{ expression injection and safely serializes YAML-hostile commands via env."""
    # Expression injection fails closed in validator and renderer.
    inj_prof = _base_profile(
        ci_gate="l1-only",
        commands={"lint": "echo ${{ secrets.TOKEN }}", "test": "pytest -q", "build": ""},
    )
    errs = validate_ci_gate_and_commands(inj_prof)
    assert any("commands.lint" in e and "${{" in e for e in errs)
    with pytest.raises(ValueError, match="expression syntax"):
        render_generic_l1_ci_workflow(inj_prof)

    # Hostile YAML punctuation serializes cleanly via yaml.safe_dump + step env variables.
    hostile_cmds = {
        "lint": "a: b # c",
        "test": "*x",
        "build": "&anchor !tag 'quoted'",
    }
    safe_prof = _base_profile(
        ci_gate="l1-only",
        commands=hostile_cmds,
        monorepo={"enabled": True, "tool": "pnpm", "subdir": "apps/web", "agent_prefix": "web"},
    )
    rendered = render_generic_l1_ci_workflow(safe_prof)
    text = rendered.decode("utf-8")
    assert text.startswith(f"{MANAGED_WORKFLOW_PREFIX} generic/l1-only sha256:")
    doc = yaml.safe_load(text)
    job = doc["jobs"]["l1-ci"]
    assert job["permissions"] == {"contents": "read"}
    assert job["defaults"]["run"]["working-directory"] == "apps/web"
    env_map = {}
    for step in job["steps"]:
        if "env" in step:
            env_map.update(step["env"])
            assert "a: b # c" not in step["run"]
            assert "*x" not in step["run"]
            assert 'bash -euo pipefail -c "$CMD_' in step["run"]
    assert env_map["CMD_LINT"] == "a: b # c"
    assert env_map["CMD_TEST"] == "*x"
    assert env_map["CMD_BUILD"] == "&anchor !tag 'quoted'"


@pytest.mark.regression("DOGFOOD-FIX1")
def test_h4_ci_gate_matrix_day2_transitions_human_edit_preservation_and_downgrade_warning(tmp_path: pathlib.Path) -> None:
    """Locks Fix 1 proportional auto matrix, H4 Day-2 verdict-gate <-> l1-only transitions, human-edit protection, and LOW-F1-f."""
    # 1. Greenfield generic with deploy_target=cloud-run and test-engineer disabled -> l1-only + explicit downgrade warning.
    repo_xgh = tmp_path / "xgh-repo"
    repo_xgh.mkdir()
    xgh_prof = _base_profile(
        pack="generic",
        deploy_target="cloud-run",
        disabled_roles=["test-engineer"],
        commands={"lint": "python3 -m py_compile app.py", "test": "pytest -q", "build": "", "e2e": ""},
    )
    xgh_prof["missing_binaries"] = ["node"]
    summary = build_blueprint_summary(xgh_prof, repo_dir=repo_xgh)
    assert summary["verification_and_toolchain"]["ci_gate"]["resolved_gate"] == "l1-only"
    md = render_blueprint_markdown(summary)
    assert "L1 CI Toolchain Note" in md
    assert "generic-l1-ci.yml" in summary["planned_outputs"][-1]

    # 2. Day-2 lifecycle: verdict-gate -> l1-only -> (git rm) -> verdict-gate + human-edit untouched.
    repo = tmp_path / "day2-ci"
    _init_git_repo_with_base(repo, {"README.md": "demo\n"})
    vg_prof = _base_profile(pack="generic", deploy_target="cloud-run", ci_gate="verdict-gate")
    res1 = emit_layer3_overlay(repo, vg_prof, PINNED_IMAGE, SCHEMA_PATH)
    assert res1["resolved_ci_gate"] == "verdict-gate"
    vg_file = repo / ".github" / "workflows" / "generic-verdict-gate.yml"
    assert vg_file.is_file()
    assert inspect_managed_workflow(vg_file, listed_workflows={".github/workflows/generic-verdict-gate.yml"}, rel_path=".github/workflows/generic-verdict-gate.yml")["is_managed"]

    # Switch Day-2 to l1-only: emits generic-l1-ci.yml, does NOT silently delete verdict-gate, prints git rm.
    l1_prof = _base_profile(pack="generic", deploy_target="cloud-run", ci_gate="l1-only")
    res2 = emit_layer3_overlay(repo, l1_prof, PINNED_IMAGE, SCHEMA_PATH, replace_existing=True)
    assert res2["resolved_ci_gate"] == "l1-only"
    l1_file = repo / ".github" / "workflows" / "generic-l1-ci.yml"
    assert l1_file.is_file()
    assert vg_file.is_file()  # INV-12: never silently delete
    assert any(item["command"] == "git rm .github/workflows/generic-verdict-gate.yml" for item in res2["superseded_managed_workflows"])

    # Simulate operator git rm + squash-merge, then switch back to verdict-gate.
    vg_file.unlink()
    res3 = emit_layer3_overlay(repo, vg_prof, PINNED_IMAGE, SCHEMA_PATH, replace_existing=True)
    assert res3["resolved_ci_gate"] == "verdict-gate"
    assert vg_file.is_file()
    assert any(item["command"] == "git rm .github/workflows/generic-l1-ci.yml" for item in res3["superseded_managed_workflows"])

    # Human edits verdict-gate -> no longer factory-managed -> re-emit preserves human file untouched.
    l1_file.unlink()
    vg_file.write_text(vg_file.read_text(encoding="utf-8") + "\n# human custom edit\n", encoding="utf-8")
    res4 = emit_layer3_overlay(repo, vg_prof, PINNED_IMAGE, SCHEMA_PATH, replace_existing=True)
    assert ".github/workflows/generic-verdict-gate.yml" in res4["preserved_workflows"]
    assert "# human custom edit" in vg_file.read_text(encoding="utf-8")

    # 3. Brownfield repo with unmanaged ci.yml: auto preserves brownfield, explicit verdict-gate force-emits.
    bf_repo = tmp_path / "brownfield"
    (bf_repo / ".github" / "workflows").mkdir(parents=True)
    (bf_repo / ".github" / "workflows" / "ci.yml").write_text("name: Human CI\n", encoding="utf-8")
    bf_auto = resolve_effective_ci_gate(bf_repo, _base_profile(pack="generic", deploy_target="cloud-run", ci_gate="auto"))
    assert bf_auto["resolved_gate"] == "none"
    assert bf_auto["emit_workflow"] is False
    bf_optin = resolve_effective_ci_gate(bf_repo, _base_profile(pack="generic", deploy_target="cloud-run", ci_gate="verdict-gate"))
    assert bf_optin["resolved_gate"] == "verdict-gate"
    assert bf_optin["emit_workflow"] is True


@pytest.mark.regression("DOGFOOD-FIX1")
def test_m_f1_d_five_surface_negative_least_privilege_for_l1_only(tmp_path: pathlib.Path) -> None:
    """Locks M-F1-d: l1-only omits WIF pool, 6 CI vars, WIF executor role, and doctor WIF warnings."""
    prof = _base_profile(pack="generic", deploy_target="cloud-run", ci_gate="l1-only")
    plan = generate_prereqs_plan(
        REPO_ROOT,
        prof,
        hub_project_id="demo-hub",
        inference_project_id="demo-inf",
        sandbox_project_id="demo-sbx",
        github_repo="example-org/demo-ci-app",
    )
    assert plan["identity"]["resolved_ci_gate"] == "l1-only"
    assert plan["stage01_toggles"]["enable_github_wif"] is False
    assert plan["github_ci"] is None
    md = render_access_request_markdown(plan)
    sec1_to_3 = md.split("## 4.")[0]
    assert "Workload Identity Pool Admin" not in sec1_to_3
    assert "GENERIC_RUNTIME_IMAGE_DIGEST" not in md
    assert "Zero GitHub Actions WIF pool" in md

    # Doctor delta and post-hub emit zero WIF warnings when ci_gate=l1-only.
    lz = {
        "hub_project_id": {"value": "demo-hub"},
        "inference_project_id": {"value": "demo-inf"},
        "sandbox_project_id": {"value": "demo-sbx"},
        "generic_sandbox_roles_enabled": {"value": True},
    }
    delta = compute_shared_hub_delta(REPO_ROOT, lz, prof)
    assert "github_wif" not in delta["missing_capabilities"]
    assert not any(c["name"].startswith("delta_github_wif") for c in delta["checks"])

    lz_path = tmp_path / "lz.json"
    lz_path.write_text(yaml.safe_dump(lz), encoding="utf-8")
    # Write JSON for doctor --landing-zone.
    import json
    lz_path.write_text(json.dumps(lz), encoding="utf-8")
    prof_path = tmp_path / "factory.yaml"
    prof_path.write_text(yaml.safe_dump(prof, sort_keys=False), encoding="utf-8")

    def fake_run(cmd: list[str]) -> tuple[int, str, str]:
        joined = " ".join(cmd)
        if "auth list" in joined:
            return 0, "user@example.com\n", ""
        if "services list" in joined:
            return 0, "\n".join(plan["apis_by_project"]["hub"] + plan["apis_by_project"]["inference"] + plan["apis_by_project"]["sandbox"]) + "\n", ""
        if "service-accounts list" in joined:
            return 0, "", ""
        if "roles list" in joined:
            return 0, "", ""
        return 0, "", ""

    rep = run_doctor(
        REPO_ROOT,
        mode="post-hub",
        profile_path=prof_path,
        landing_zone_path=lz_path,
        run_fn=fake_run,
    )
    assert not any(c["name"] == "post_hub_wif" for c in rep["checks"])


@pytest.mark.regression("DOGFOOD-FIX1-R2")
def test_r2_h2_legacy_pre_marker_workflows_upgrade_and_monorepo_l1_isolation(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Locks R2-H2 (pre-marker scaffold recognition + Day-2 migration) and R2-L5 (monorepo L1 prefix isolation)."""
    import hashlib
    from scripts.lib import ci_gate
    from scripts.lib.ci_gate import LEGACY_MANAGED_WORKFLOW_SHA256S

    # Pin the final pre-PR #93 commit instead of mutable origin/main so post-merge CI stays green.
    pre_pr93_commit = "20b86177746a962c0d98760ba1a8475a604bb400"
    expected_pre_pr93_digests = {
        "generic": "0fa5101329eeec64a909777fafb42eb8439cbc6ceb0e391a3b848b2343e7e808",
        "gecx": "df5a727d8c44f4c62e6c5fcf8b3dabed8bf7a92fe0d24266c62859a5cafc126b",
        "adk": "effa5c8287635073f9f2189fa76b62312d167c6a48e97037a0668860dbd2b6c6",
    }

    for pack, expected_sha in expected_pre_pr93_digests.items():
        src_rel = f"packs/{pack}/repo-scaffold/.github/workflows/{pack}-verdict-gate.yml"
        dst_rel = f".github/workflows/{pack}-verdict-gate.yml"
        assert expected_sha in LEGACY_MANAGED_WORKFLOW_SHA256S[dst_rel]
        git_show = subprocess.run(
            ["git", "show", f"{pre_pr93_commit}:{src_rel}"],
            cwd=REPO_ROOT,
            capture_output=True,
            check=False,
        )
        if git_show.returncode == 0:
            norm_sha = hashlib.sha256(git_show.stdout.replace(b"\r\n", b"\n")).hexdigest()
            assert norm_sha == expected_sha
            assert norm_sha in LEGACY_MANAGED_WORKFLOW_SHA256S[dst_rel]

    # Run the dogfood upgrade path unconditionally on both full clones and shallow CI checkouts.
    git_show = subprocess.run(
        ["git", "show", f"{pre_pr93_commit}:packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if git_show.returncode == 0:
        legacy_bytes = git_show.stdout
    else:
        legacy_bytes = b"name: Generic Verdict Gate (Pre-Marker Legacy Fixture)\non: [pull_request]\n"
        legacy_sha = hashlib.sha256(legacy_bytes).hexdigest()
        monkeypatch.setitem(
            ci_gate.LEGACY_MANAGED_WORKFLOW_SHA256S,
            ".github/workflows/generic-verdict-gate.yml",
            LEGACY_MANAGED_WORKFLOW_SHA256S[".github/workflows/generic-verdict-gate.yml"] | {legacy_sha},
        )

    # Dogfood upgrade path: unmodified legacy generic-verdict-gate.yml (incl. CRLF line endings) upgrades cleanly.
    dogfood_repo = tmp_path / "legacy-dogfood"
    _init_git_repo_with_base(dogfood_repo, {"README.md": "demo\n"})
    (dogfood_repo / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (dogfood_repo / ".github" / "workflows" / "generic-verdict-gate.yml").write_bytes(
        legacy_bytes.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    )

    prof_auto = _base_profile(
        pack="generic",
        deploy_target="none",
        ci_gate="auto",
        disabled_roles=["test-engineer", "code-reviewer"],
    )
    prof_auto["git_flow"]["workflows"] = [".github/workflows/generic-verdict-gate.yml"]
    res_auto = emit_layer3_overlay(dogfood_repo, prof_auto, PINNED_IMAGE, SCHEMA_PATH, replace_existing=True)
    assert res_auto["resolved_ci_gate"] == "l1-only"
    assert (dogfood_repo / ".github" / "workflows" / "generic-l1-ci.yml").is_file()
    assert any(
        item["command"] == "git rm .github/workflows/generic-verdict-gate.yml"
        for item in res_auto["superseded_managed_workflows"]
    )

    # Human-edited legacy gate stays untouched and triggers a Blueprint Summary warning.
    edited_repo = tmp_path / "edited-legacy"
    _init_git_repo_with_base(edited_repo, {"README.md": "demo\n"})
    (edited_repo / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (edited_repo / ".github" / "workflows" / "generic-verdict-gate.yml").write_bytes(
        legacy_bytes + b"\n# custom team tweak\n"
    )
    summary_ed = build_blueprint_summary(prof_auto, repo_dir=edited_repo)
    assert any("Human-modified legacy factory workflow" in w for w in summary_ed["validation_warnings"])

    # R2-L5: two generic monorepo factories get prefix-isolated generic-<prefix>-l1-ci.yml workflows.
    mono = tmp_path / "mono-generic"
    _init_git_repo_with_base(mono, {"README.md": "mono\n"})
    for slug, prefix, subdir in (("mono-web", "web", "apps/web"), ("mono-api", "api", "apps/api")):
        (mono / subdir).mkdir(parents=True, exist_ok=True)
        prof = _base_profile(pack="generic", deploy_target="none", ci_gate="auto")
        prof["slug"] = slug
        prof["monorepo"] = {"enabled": True, "subdir": subdir, "agent_prefix": prefix}
        res_m = emit_layer3_overlay(mono, prof, PINNED_IMAGE, SCHEMA_PATH)
        assert res_m["resolved_ci_gate"] == "l1-only"
        assert (mono / ".github" / "workflows" / f"generic-{prefix}-l1-ci.yml").is_file()
        assert res_m["superseded_managed_workflows"] == []


@pytest.mark.regression("DOGFOOD-FIX1-R2")
def test_r2_m2_brownfield_gecx_five_surface_parity_and_inv07_warning(tmp_path: pathlib.Path) -> None:
    """Locks light-first 5-surface parity: brownfield gecx preserves unmanaged ci.yml cleanly, and explicit verdict-gate wires WIF."""
    import json

    bf = tmp_path / "bf-gecx"
    _init_git_repo_with_base(bf, {"README.md": "gecx app\n"})
    (bf / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (bf / ".github" / "workflows" / "ci.yml").write_text("name: Existing Team CI\n", encoding="utf-8")

    # 1. Auto mode preserves existing unmanaged ci.yml cleanly across all 5 surfaces (zero WIF required).
    prof_auto = _base_profile(pack="gecx", deploy_target="ces", ci_gate="auto")
    prof_auto["slug"] = "bf-gecx-app"
    res_emit = emit_layer3_overlay(bf, prof_auto, PINNED_IMAGE, SCHEMA_PATH)
    assert res_emit["resolved_ci_gate"] == "none"
    assert not (bf / ".github" / "workflows" / "gecx-verdict-gate.yml").exists()

    plan_auto = generate_prereqs_plan(
        REPO_ROOT, prof_auto, hub_project_id="demo-hub", inference_project_id="demo-inf",
        sandbox_project_id="demo-sbx", github_repo="example-org/bf-gecx-app", target_repo=bf,
    )
    assert plan_auto["stage01_toggles"]["enable_github_wif"] is False

    # 2. Explicit opt-in ci_gate=verdict-gate agrees across emit, prereqs, and Stage 03 parser.
    prof_vg = _base_profile(pack="gecx", deploy_target="ces", ci_gate="verdict-gate")
    prof_vg["slug"] = "bf-gecx-app"
    res_vg = emit_layer3_overlay(bf, prof_vg, PINNED_IMAGE, SCHEMA_PATH, replace_existing=True)
    assert res_vg["resolved_ci_gate"] == "verdict-gate"
    assert (bf / ".github" / "workflows" / "gecx-verdict-gate.yml").is_file()

    for repo_arg in (None, bf):
        plan_vg = generate_prereqs_plan(
            REPO_ROOT, prof_vg, hub_project_id="demo-hub", inference_project_id="demo-inf",
            sandbox_project_id="demo-sbx", github_repo="example-org/bf-gecx-app", target_repo=repo_arg,
        )
        assert plan_vg["stage01_toggles"]["enable_github_wif"] is True
        assert plan_vg["github_ci"] is not None

    parse_hub_py = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py"
    parsed_s3 = subprocess.run(
        [sys.executable, str(parse_hub_py), "--repo", str(bf), "--expected-pack", "gecx"],
        text=True, capture_output=True, check=False,
    )
    assert parsed_s3.returncode == 0, parsed_s3.stderr
    assert json.loads(parsed_s3.stdout)["git_flow"]["resolved_ci_gate"] == "verdict-gate"

    # 3. Greenfield gecx auto defaults to gecx-l1-ci.yml with zero-WIF JSON/symlink checks and guarded cxas steps.
    gf_gecx = tmp_path / "gf-gecx-spike"
    _init_git_repo_with_base(gf_gecx, {"README.md": "cx spike\n"})
    gecx_prof = _base_profile(
        pack="gecx", deploy_target="ces", ci_gate="auto",
        commands={"lint": "cxas lint --app-dir app", "test": "cxas test-callbacks --app-dir app", "build": "cxas lint --app-dir app"},
    )
    assert resolve_effective_ci_gate(gf_gecx, gecx_prof)["resolved_gate"] == "l1-only"
    gecx_l1_txt = render_generic_l1_ci_workflow(gecx_prof, repo_dir=gf_gecx).decode("utf-8")
    assert "python3 -I" in gecx_l1_txt
    assert "command -v cxas" in gecx_l1_txt
    assert "Skipping optional CI CES evaluation" in (REPO_ROOT / "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml").read_text(encoding="utf-8")
    assert "HAS_GECX_EVALS" in (REPO_ROOT / "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml").read_text(encoding="utf-8")


@pytest.mark.regression("ADR005-REDESIGN")
def test_adr005_doctor_github_c2_codeowners_and_l1_toolchain_install(tmp_path: pathlib.Path) -> None:
    """Locks C2 doctor_github.py App/PAT workflow-scope checks, CODEOWNERS emission, ADK no-sandbox l1-only, and lockfile install."""
    from scripts.lib.doctor_github import check_github_control_plane

    # 1. Generic auto defaults to l1-only with Node/Python setup and npm ci when package-lock.json exists.
    node_repo = tmp_path / "node-app"
    node_repo.mkdir()
    (node_repo / "package.json").write_text('{"name":"demo","scripts":{"lint":"eslint .","test":"vitest run"}}\n', encoding="utf-8")
    (node_repo / "package-lock.json").write_text('{"lockfileVersion":3}\n', encoding="utf-8")
    prof = _base_profile(pack="generic", deploy_target="cloud-run", ci_gate="auto", commands={"lint": "npm run lint", "test": "npm test", "build": "npm run build"})
    plan = resolve_effective_ci_gate(node_repo, prof)
    assert plan["resolved_gate"] == "l1-only"
    l1_doc = yaml.safe_load(render_generic_l1_ci_workflow(prof, repo_dir=node_repo).decode("utf-8"))
    step_uses = [s.get("uses", "") for s in l1_doc["jobs"]["l1-ci"]["steps"]]
    assert any(u.startswith("actions/setup-node@") for u in step_uses)
    step_envs = {k: v for s in l1_doc["jobs"]["l1-ci"]["steps"] for k, v in (s.get("env") or {}).items()}
    assert step_envs["CMD_INSTALL"] == "npm ci"

    # 2. ADK without sandbox (deploy_target=none or mode=ci-only) cleanly resolves to l1-only.
    adk_no_sbx = _base_profile(pack="adk", mode="ci-only", deploy_target="none", ci_gate="auto")
    assert validate_ci_gate_and_commands(adk_no_sbx) == []
    assert resolve_effective_ci_gate(tmp_path / "adk-nosbx", adk_no_sbx)["resolved_gate"] == "l1-only"

    # 3. doctor_github C2: PAT with workflow scope fails closed, App with workflows:write fails closed, clean App passes.
    repo_co = tmp_path / "co-repo"
    (repo_co / ".github").mkdir(parents=True)
    (repo_co / ".github" / "CODEOWNERS").write_text(
        "/.github/ @acme-lead\n/.github/CODEOWNERS @acme-lead\n/.factory/ @acme-lead\n/evals/ @acme-lead\n",
        encoding="utf-8",
    )

    def fake_bad_pat(url: str, _hdrs: dict[str, str]) -> tuple[int, dict[str, str], Any]:
        if url.endswith("/installation"):
            return 403, {}, {"message": "Must have admin rights to Repository."}
        if url.endswith("/user"):
            return 200, {"X-OAuth-Scopes": "repo, workflow"}, {"login": "solo-owner"}
        if "/rules/branches/" in url:
            return 200, {}, [
                {"type": "pull_request", "parameters": {
                    "dismiss_stale_reviews_on_push": True,
                    "require_last_push_approval": True,
                    "require_code_owner_review": True,
                }}
            ]
        return 404, {}, {}

    checks_bad = check_github_control_plane(
        target_repo=repo_co, profile=prof, ci_gate_plan=plan,
        github_repo="acme/demo", github_token="ghp_test", github_get_fn=fake_bad_pat,
    )
    by_bad = {c["name"]: c for c in checks_bad}
    assert by_bad["github_codeowners"]["status"] == "pass"
    assert by_bad["github_token_workflow_scope"]["status"] == "fail"
    assert by_bad["github_branch_ruleset_sha_binding"]["status"] == "pass"

    def fake_bad_app(url: str, _hdrs: dict[str, str]) -> tuple[int, dict[str, str], Any]:
        if url.endswith("/installation"):
            return 200, {}, {"permissions": {"workflows": "write"}}
        if "/rules/branches/" in url:
            return 200, {}, []
        return 404, {}, {}

    checks_app_bad = check_github_control_plane(
        target_repo=repo_co, profile=prof, ci_gate_plan=plan,
        github_repo="acme/demo", github_token="ghs_inst", github_get_fn=fake_bad_app,
    )
    by_app_bad = {c["name"]: c for c in checks_app_bad}
    assert by_app_bad["github_token_workflow_scope"]["status"] == "fail"
    assert by_app_bad["github_branch_ruleset_sha_binding"]["status"] == "warn"

    # N3: Missing token/JWT emits explicit warn instead of silent silence; App JWT authenticates GET /repos/{slug}/installation.
    checks_notok = check_github_control_plane(
        target_repo=repo_co, profile=prof, ci_gate_plan=plan,
        github_repo="acme/demo", github_token="", github_app_jwt="",
    )
    by_notok = {c["name"]: c for c in checks_notok}
    assert by_notok["github_token_workflow_scope"]["status"] == "warn"
    assert "not verified" in by_notok["github_token_workflow_scope"]["detail"]

    seen_auth_headers: list[str] = []

    def fake_jwt_and_extras(url: str, hdrs: dict[str, str]) -> tuple[int, dict[str, str], Any]:
        seen_auth_headers.append(hdrs.get("Authorization", ""))
        if url.endswith("/installation"):
            return (200, {}, {"permissions": {"contents": "write"}}) if hdrs.get("Authorization") == "Bearer eyJ.app.jwt" else (403, {}, {})
        if url.endswith("/codeowners/errors"):
            return 200, {}, {"errors": [{"line": 3, "kind": "Unknown owner", "message": "@acme is an organization"}]}
        if url.endswith("/variables/VERDICT_ALLOW_SELF_LABEL"):
            return 200, {}, {"name": "VERDICT_ALLOW_SELF_LABEL", "value": "true"}
        return 404, {}, {}

    checks_jwt = check_github_control_plane(
        target_repo=repo_co, profile=prof, ci_gate_plan=plan,
        github_repo="acme/demo", github_token="ghs_repo_tok", github_app_jwt="eyJ.app.jwt",
        github_get_fn=fake_jwt_and_extras,
    )
    by_jwt = {c["name"]: c for c in checks_jwt}
    assert by_jwt["github_token_workflow_scope"]["status"] == "pass"
    assert by_jwt["github_codeowners_errors"]["status"] == "fail"
    assert by_jwt["github_self_label_opt_in"]["status"] == "warn"
    assert "Bearer eyJ.app.jwt" in seen_auth_headers

    # N7 + N18: ADK l1-only infers Python uv install + .venv/bin PATH export, scaffold lint/build work without /opt/adk-factory,
    # and monorepo l1-ci sets a disambiguated display name.
    adk_scaffold_cfg = yaml.safe_load((REPO_ROOT / "packs/adk/repo-scaffold/.factory/factory.yaml").read_text(encoding="utf-8"))
    adk_l1_cfg = {**adk_scaffold_cfg, "mode": "ci-only", "deploy_target": "none", "git_flow": {**adk_scaffold_cfg["git_flow"], "ci_gate": "l1-only"}}
    adk_l1_doc = yaml.safe_load(render_generic_l1_ci_workflow(adk_l1_cfg, repo_dir=REPO_ROOT / "packs/adk/repo-scaffold").decode("utf-8"))
    adk_step_envs = {k: v for s in adk_l1_doc["jobs"]["l1-ci"]["steps"] for k, v in (s.get("env") or {}).items()}
    assert "uv sync" in adk_step_envs["CMD_INSTALL"]
    assert "/opt/adk-factory/ge_export.py ]" in adk_step_envs["CMD_LINT"]
    assert "compileall" in adk_step_envs["CMD_BUILD"]
    assert any("GITHUB_PATH" in str(s.get("run") or "") for s in adk_l1_doc["jobs"]["l1-ci"]["steps"])

    mono_prof = {**prof, "monorepo": {"enabled": True, "subdir": "apps/web", "agent_prefix": "web"}}
    mono_doc = yaml.safe_load(render_generic_l1_ci_workflow(mono_prof).decode("utf-8"))
    assert mono_doc["jobs"]["l1-ci"]["name"] == "l1-ci (web)"

    # R3-1: PEP 621 project using optional-dependencies.dev (no dependency-groups) gets --extra dev instead of --group dev.
    opt_py = tmp_path / "pep621-extra"
    opt_py.mkdir()
    (opt_py / "pyproject.toml").write_text('[project]\nname = "demo"\n[project.optional-dependencies]\ndev = ["pytest"]\n', encoding="utf-8")
    opt_doc = yaml.safe_load(render_generic_l1_ci_workflow(prof, repo_dir=opt_py).decode("utf-8"))
    opt_envs = {k: v for s in opt_doc["jobs"]["l1-ci"]["steps"] for k, v in (s.get("env") or {}).items()}
    assert "--extra dev" in opt_envs["CMD_INSTALL"] and "--group dev" not in opt_envs["CMD_INSTALL"]

    # N8: Emitted CODEOWNERS uses @<owner>/factory-maintainers placeholder so org repos never write invalid bare @org.
    from scripts.lib.doctor_github import check_local_codeowners, sign_github_app_jwt
    from scripts.lib.onboard_emitter import _render_codeowners_scaffold
    org_repo = tmp_path / "org-repo"
    (org_repo / ".git").mkdir(parents=True)
    (org_repo / ".git" / "config").write_text('[remote "origin"]\n\turl = https://github.com/acme-org/svc.git\n', encoding="utf-8")
    co_bytes, is_real = _render_codeowners_scaffold(org_repo)
    assert is_real is False
    assert b"@acme-org/factory-maintainers" in co_bytes
    (org_repo / ".github").mkdir(parents=True)
    (org_repo / ".github" / "CODEOWNERS").write_bytes(co_bytes)
    assert check_local_codeowners(org_repo)["status"] == "warn"

    # N3 RS256 signing probe: sign_github_app_jwt produces a valid 3-part RS256 JWT with openssl.
    if shutil.which("openssl"):
        key_pem = tmp_path / "app.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(key_pem), "2048"], check=True, capture_output=True)
        jwt_tok, jwt_err = sign_github_app_jwt("123456", key_pem, now_epoch=1700000000)
        assert jwt_err is None and jwt_tok.count(".") == 2
