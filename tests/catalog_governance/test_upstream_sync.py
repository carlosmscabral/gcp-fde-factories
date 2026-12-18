"""Hermetic unit tests for upstream pin drift detection, `fde-factory bump`, and weekly watch workflow (W1-7)."""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest
import yaml

from scripts.lib.compat_checks import check_upstream_pin_consistency
from scripts.lib.release_kit import build_release_kit
from scripts.lib.upstream_bump import (
    apply_upstream_bump,
    find_impacted_workarounds,
    plan_upstream_drift,
    render_drift_issue_markdown,
)
from scripts.lib.upstream_bump import (
    _AllowlistedRedirectHandler,
    _assert_allowed_url,
    _parse_checksums_asset,
    is_newer_scion_tag,
    parse_scion_version,
)
from tests.helpers.paths import REPO_ROOT


def _copy_sync_fixture(tmp_path: pathlib.Path) -> pathlib.Path:
    """Copies the full pin-checked tree into tmp_path for isolated transactional mutation tests."""
    root = tmp_path / "repo"
    root.mkdir()
    for rel in ("compat.yaml", "skills.lock", "WORKAROUNDS.yaml", "NOTICE"):
        shutil.copy2(REPO_ROOT / rel, root / rel)
    for rel_dir in ("vendor/agent-team", "vendor/agents-cli", "vendor/addyosmani-agent-skills", "canaries/scion"):
        shutil.copytree(REPO_ROOT / rel_dir, root / rel_dir)
    for pat in ("packs/*/pack.yaml", "packs/*/Dockerfile"):
        for p in sorted(REPO_ROOT.glob(pat)):
            dst = root / p.relative_to(REPO_ROOT)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    tf_rel = pathlib.Path("deploy/02-factory-runtime/lite-vm/variables.tf")
    (root / tf_rel).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / tf_rel, root / tf_rel)
    return root


def _collect_repo_skill_files(repo_root: pathlib.Path, repo_slug: str, suffix: str = "\n# bumped\n") -> dict[str, str]:
    """Builds complete skill_files payloads for all skills.lock entries belonging to repo_slug."""
    lock_cfg = yaml.safe_load((repo_root / "skills.lock").read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for entry in lock_cfg["skills"]:
        if entry["repository"] == repo_slug:
            out[str(entry["path"]).lstrip("/")] = f"---\nname: {entry['name']}\n---\n# Updated{suffix}"
    return out


def _collect_agent_team_templates(repo_root: pathlib.Path) -> dict[str, str]:
    """Reads all vendored agent-team templates for complete C1 re-vendoring fixtures."""
    base = repo_root / "vendor/agent-team"
    return {p.relative_to(base).as_posix(): p.read_text(encoding="utf-8") for p in sorted((base / "templates").rglob("*.md"))}


@pytest.mark.regression("ISSUE-1")
def test_transactional_bump_syncs_single_compat_and_all_pin_sites(tmp_path: pathlib.Path) -> None:
    """Verifies pin parity across single root compat.yaml, Dockerfiles, Terraform, NOTICE, and templates."""
    repo = _copy_sync_fixture(tmp_path)
    orig_pack_comments = [ln for ln in (repo / "packs/gecx/pack.yaml").read_text(encoding="utf-8").splitlines() if ln.strip().startswith("#")]
    new_scion_sha, new_tar_sha = "a" * 64, "9" * 64
    new_team_sha, new_cli_sha, new_cxas_sha = "1a" * 20, "2b" * 20, "3c" * 20

    snapshot = {
        "scion": {
            "tag": "v0.4.1",
            "binary_url": "https://github.com/GoogleCloudPlatform/scion/releases/download/v0.4.1/scion-linux-amd64.tar.gz",
            "binary_sha256": new_scion_sha,
        },
        "agent-team": {
            "repository": "scion-frontiers/agent-team",
            "commit": new_team_sha,
            "license": "Apache-2.0",
            "skill_files": _collect_repo_skill_files(repo, "scion-frontiers/agent-team"),
            "template_files": _collect_agent_team_templates(repo),
        },
        "agents-cli": {
            "repository": "google/agents-cli",
            "tag": "v1.18.0",
            "commit": new_cli_sha,
            "license": "Apache-2.0",
            "skill_files": _collect_repo_skill_files(repo, "google/agents-cli"),
        },
        "cxas-scrapi": {
            "repository": "GoogleCloudPlatform/cxas-scrapi",
            "commit": new_cxas_sha,
            "tarball_sha256": new_tar_sha,
            "license": "Apache-2.0",
            "skill_files": _collect_repo_skill_files(repo, "GoogleCloudPlatform/cxas-scrapi"),
        },
    }

    res = apply_upstream_bump(repo, snapshot, today_brt="2026-12-03")
    assert res["applied"] is True
    assert res["validation_errors"] == []
    assert check_upstream_pin_consistency(repo) == []

    assert "ARG AGENTS_CLI_VERSION=1.18.0" in (repo / "packs/adk/Dockerfile").read_text(encoding="utf-8")
    gecx_df = (repo / "packs/gecx/Dockerfile").read_text(encoding="utf-8")
    assert f"ARG FOUNDRY_COMMIT={new_cxas_sha}" in gecx_df
    assert f"ARG FOUNDRY_TARBALL_SHA256={new_tar_sha}" in gecx_df
    notice = (repo / "NOTICE").read_text(encoding="utf-8")
    assert "v0.4.1" in notice and new_team_sha in notice and new_cli_sha in notice and new_cxas_sha in notice

    after_comments = [ln for ln in (repo / "packs/gecx/pack.yaml").read_text(encoding="utf-8").splitlines() if ln.strip().startswith("#")]
    assert after_comments == orig_pack_comments
    root_compat = yaml.safe_load((repo / "compat.yaml").read_text(encoding="utf-8"))
    assert root_compat["scion"]["tested"] == ["v0.4.1", "v0.4.0"]
    assert root_compat["packs"]["adk"]["toolchain"]["google_agents_cli"]["pip_version"] == "1.18.0"
    assert root_compat["packs"]["adk"]["toolchain"]["google_agents_cli"]["skill_commit"] == new_cli_sha
    assert root_compat["packs"]["gecx"]["toolchain"]["cxas_scrapi"]["skill_commit"] == new_cxas_sha
    assert root_compat["packs"]["generic"]["toolchain"]["core_base"]["skill_commit"] == new_team_sha

    issue_md = render_drift_issue_markdown(res)
    assert "https://github.com/GoogleCloudPlatform/scion/compare/" in issue_md
    assert "fde-factory bump --apply" in issue_md

    second = apply_upstream_bump(repo, snapshot, today_brt="2026-12-03")
    assert second["has_drift"] is False and second["applied"] is False


@pytest.mark.regression("ADV-C1-H6-M1-M2-M3")
def test_upstream_bump_guards_partial_artifacts_downgrades_baselines_and_redirects(tmp_path: pathlib.Path) -> None:
    """Locks partial-bump refusal, Scion downgrade block, baseline stability, exact WK match, and redirect auth strip."""
    repo = _copy_sync_fixture(tmp_path)

    assert parse_scion_version("v0.4.0-preview.6") > parse_scion_version("v0.4.0-preview.5")
    assert parse_scion_version("v0.4.0") > parse_scion_version("v0.4.0-preview.5")
    assert is_newer_scion_tag("v0.3.1", "v0.4.0-preview.5") is False
    assert parse_scion_version('nightly-bad"quote') is None
    downgrade_plan = plan_upstream_drift(
        repo,
        {"scion": {"tag": "v0.3.1", "binary_url": "https://github.com/GoogleCloudPlatform/scion/releases/download/v0.3.1/scion-linux-amd64.tar.gz", "binary_sha256": "a" * 64}},
    )
    assert downgrade_plan["has_drift"] is False

    before_compat = (repo / "compat.yaml").read_bytes()
    with pytest.raises(ValueError, match="template_files"):
        apply_upstream_bump(repo, {"agent-team": {"repository": "scion-frontiers/agent-team", "commit": "1" * 40, "skill_files": _collect_repo_skill_files(repo, "scion-frontiers/agent-team")}})
    assert (repo / "compat.yaml").read_bytes() == before_compat

    with pytest.raises(ValueError, match="tarball_sha256"):
        apply_upstream_bump(repo, {"cxas-scrapi": {"repository": "GoogleCloudPlatform/cxas-scrapi", "commit": "3" * 40, "skill_files": _collect_repo_skill_files(repo, "GoogleCloudPlatform/cxas-scrapi")}})
    assert (repo / "compat.yaml").read_bytes() == before_compat

    before_baselines = yaml.safe_load((repo / "skills.lock").read_text(encoding="utf-8"))["layer0_baseline_lines"]
    addy_res = apply_upstream_bump(
        repo,
        {"addyosmani": {"repository": "addyosmani/agent-skills", "commit": "4" * 40, "license": "MIT", "skill_files": _collect_repo_skill_files(repo, "addyosmani/agent-skills")}},
        today_brt="2026-12-03",
    )
    assert addy_res["applied"] is True
    assert yaml.safe_load((repo / "skills.lock").read_text(encoding="utf-8"))["layer0_baseline_lines"] == before_baselines

    assert find_impacted_workarounds(repo, ["agent-team"]) == []
    assert {w["id"] for w in find_impacted_workarounds(repo, ["scion"])} == {"WK-003", "WK-004", "WK-006", "WK-008", "WK-009"}

    import urllib.request
    req = urllib.request.Request("https://api.github.com/repos/foo/bar", headers={"Authorization": "Bearer secret-tok"})
    redir = _AllowlistedRedirectHandler().redirect_request(req, None, 302, "Found", {}, "https://objects.githubusercontent.com/file")
    assert redir.get_header("Authorization") is None
    codeload_redir = _AllowlistedRedirectHandler().redirect_request(
        req, None, 302, "Found", {}, "https://codeload.github.com/GoogleCloudPlatform/cxas-scrapi/tar.gz/deadbeef"
    )
    assert codeload_redir.get_header("Authorization") is None
    _assert_allowed_url("https://codeload.github.com/GoogleCloudPlatform/cxas-scrapi/tar.gz/deadbeef")

    with pytest.raises(ValueError, match="allowlist"):
        _assert_allowed_url("http://api.github.com/repos/foo/bar")
    assert _parse_checksums_asset(f"{'b' * 64}  scion-linux-amd64.tar.gz\n", "scion-linux-amd64.tar.gz") == "b" * 64


@pytest.mark.regression("W1-7")
def test_slim_weekly_drift_workflow_security_cli_and_release_kit_exclusion(tmp_path: pathlib.Path) -> None:
    """Enforces minimal read-only/issue-only weekly workflow, pinned action SHAs, CLI bump, and Release Kit exclusion."""
    wf_text = (REPO_ROOT / ".github/workflows/upstream-drift-watch.yml").read_text(encoding="utf-8")
    assert "permissions: {}" in wf_text
    assert "persist-credentials: false" in wf_text
    assert "contents: read" in wf_text
    assert "issues: write" in wf_text
    assert "contents: write" not in wf_text
    assert "pull-requests: write" not in wf_text
    assert "upstream-drift" in wf_text
    assert "0 12 * * 1" in wf_text
    uses = re.findall(r"uses:\s*([^\s#]+)", wf_text)
    assert uses and all(re.search(r"@[0-9a-f]{40}$", ref) for ref in uses)

    kit_dir = tmp_path / "kit-generic"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/generic", kit_dir)
    assert not list((kit_dir / "scripts/lib").glob("upstream_*.py"))

    repo = _copy_sync_fixture(tmp_path)
    snap_in = tmp_path / "snap_in.json"
    snap_out = tmp_path / "snap_out.json"
    issue_md = tmp_path / "drift.md"
    snap_in.write_text(json.dumps({"scion": {"tag": "v0.4.1", "binary_url": "https://github.com/GoogleCloudPlatform/scion/releases/download/v0.4.1/scion-linux-amd64.tar.gz", "binary_sha256": "c" * 64}}), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.lib.cli", "bump", "--repo-root", str(repo), "--check", "--component", "scion", "--snapshot", str(snap_in), "--snapshot-out", str(snap_out), "--issue-body-out", str(issue_md), "--fail-on-drift", "--json"],
        cwd=str(REPO_ROOT), capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 3, proc.stderr
    assert json.loads(snap_out.read_text(encoding="utf-8"))["scion"]["tag"] == "v0.4.1"
    assert "fde-factory bump --apply" in issue_md.read_text(encoding="utf-8")


@pytest.mark.regression("ISSUE-1")
def test_upstream_fetch_semver_selection_ignores_backport_dates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verifies fetch_latest_scion_release picks highest semver even if an older backport was published later (H6)."""
    import scripts.lib.upstream_bump as uf

    sha_p6 = "d" * 64

    def fake_fetch_json(url: str, *, timeout: int = 30):  # noqa: ARG001
        if "GoogleCloudPlatform/scion/releases" in url:
            return [
                {"tag_name": "v0.3.9", "draft": False, "assets": [{"name": "scion-linux-amd64.tar.gz", "digest": f"sha256:{'1' * 64}"}]},
                {"tag_name": "nightly-20261203", "draft": False, "assets": []},
                {"tag_name": "v0.4.0-preview.6", "draft": False, "assets": [{"name": "scion-linux-amd64.tar.gz", "digest": f"sha256:{sha_p6}"}]},
            ]
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(uf, "fetch_json", fake_fetch_json)
    scion = uf.fetch_latest_scion_release(include_nightly=False)
    assert scion["tag"] == "v0.4.0-preview.6" and scion["binary_sha256"] == sha_p6


@pytest.mark.regression("Q07-F2")
def test_compat_and_docs_pin_upstream_harness_base_images_by_digest() -> None:
    """Verifies compat.yaml and operator docs pin upstream GHCR harness base images by immutable @sha256 digest."""
    compat = yaml.safe_load((REPO_ROOT / "compat.yaml").read_text(encoding="utf-8"))
    base_imgs = compat["scion"].get("harness_base_images") or {}
    assert set(base_imgs) == {"antigravity", "claude"}
    for key, ref in base_imgs.items():
        assert "@sha256:" in ref, f"compat.yaml scion.harness_base_images.{key} must pin @sha256 digest"
        assert ":latest" not in ref and ":v0.4.0" not in ref

    for doc_rel in ("deploy/README.md", "docs/HANDS_ON_WALKTHROUGH.md"):
        text = (REPO_ROOT / doc_rel).read_text(encoding="utf-8")
        assert "scion-antigravity:v0.4.0" not in text, f"{doc_rel} must not use missing :v0.4.0 GHCR tag"
        assert "scion-claude:v0.4.0" not in text, f"{doc_rel} must not use missing :v0.4.0 GHCR tag"
        assert "compat.yaml" in text, f"{doc_rel} must defer GHCR harness base digests to compat.yaml"

    stage_sh = (REPO_ROOT / "deploy/03-hub-bootstrap/stage-release-kit.sh").read_text(encoding="utf-8")
    assert "harness_base_images" in stage_sh, "stage-release-kit.sh must read pinned harness_base_images from compat.yaml"


@pytest.mark.regression("UPSTREAM-ADDYOSMANI")
def test_transactional_addyosmani_bump_revendors_skills_refs_and_rejects_label_only(tmp_path: pathlib.Path) -> None:
    """Verifies addyosmani bump updates vendored SKILL.md, references, UPSTREAM_PIN, skills.lock, and NOTICE atomically."""
    repo = _copy_sync_fixture(tmp_path)
    new_sha = "4d" * 20
    skill_files = _collect_repo_skill_files(repo, "addyosmani/agent-skills", suffix="\n# bumped-addy\n")
    ref_rel = "skills/debugging-and-error-recovery/references/shared/agent-first-clis.md"
    skill_files[ref_rel] = "# Updated Agent-First CLIs Reference\n"

    # Negative check: label-only bump omitting a vendored SKILL.md must fail closed.
    incomplete = dict(skill_files)
    incomplete.pop("skills/test-driven-development/SKILL.md")
    with pytest.raises(ValueError, match="Refusing label-only addyosmani bump"):
        apply_upstream_bump(
            repo,
            {"addyosmani": {"repository": "addyosmani/agent-skills", "commit": new_sha, "license": "MIT", "skill_files": incomplete}},
            today_brt="2026-12-17",
        )

    res = apply_upstream_bump(
        repo,
        {"addyosmani": {"repository": "addyosmani/agent-skills", "commit": new_sha, "license": "MIT", "skill_files": skill_files}},
        today_brt="2026-12-17",
    )
    assert res["applied"] is True
    assert res["validation_errors"] == []
    assert check_upstream_pin_consistency(repo) == []

    addy_root = repo / "vendor/addyosmani-agent-skills"
    assert yaml.safe_load((addy_root / "UPSTREAM_PIN.yaml").read_text(encoding="utf-8"))["commit"] == new_sha
    assert "# bumped-addy" in (addy_root / "skills/test-driven-development/SKILL.md").read_text(encoding="utf-8")
    assert "Updated Agent-First CLIs Reference" in (addy_root / ref_rel).read_text(encoding="utf-8")
    assert new_sha in (repo / "NOTICE").read_text(encoding="utf-8")


