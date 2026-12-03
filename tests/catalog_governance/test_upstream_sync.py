"""Hermetic unit tests for upstream pin drift detection, transactional sync, and workflow guards (Issue #1)."""
from __future__ import annotations

import hashlib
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
from scripts.lib.upstream_fetch import (
    _AllowlistedRedirectHandler,
    _assert_allowed_url,
    _parse_checksums_asset,
    is_newer_scion_tag,
    parse_scion_version,
)
from scripts.lib.upstream_report import find_impacted_workarounds, render_drift_pr_body
from scripts.lib.upstream_sync import apply_upstream_snapshot, plan_upstream_drift, read_current_pins
from tests.helpers.paths import REPO_ROOT


def _copy_sync_fixture(tmp_path: pathlib.Path) -> pathlib.Path:
    """Copies the full pin-checked tree into tmp_path for isolated transactional mutation tests."""
    root = tmp_path / "repo"
    root.mkdir()
    for rel in ("compat.yaml", "skills.lock", "WORKAROUNDS.yaml", "NOTICE"):
        shutil.copy2(REPO_ROOT / rel, root / rel)
    for rel_dir in ("vendor/agent-team", "vendor/agents-cli", "canaries/scion"):
        shutil.copytree(REPO_ROOT / rel_dir, root / rel_dir)
    for pat in ("packs/*/compat.yaml", "packs/*/pack.yaml", "packs/*/Dockerfile"):
        for p in sorted(REPO_ROOT.glob(pat)):
            dst = root / p.relative_to(REPO_ROOT)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    for tf_rel in (
        pathlib.Path("deploy/02-factory-runtime/lite-vm/variables.tf"),
        pathlib.Path("deploy/02-factory-runtime/ha-gke/variables.tf"),
    ):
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
def test_transactional_apply_syncs_all_pin_sites_and_preserves_yaml_comments(tmp_path: pathlib.Path) -> None:
    """Verifies C1 pin parity across Dockerfiles/Terraform/NOTICE/templates and H7 comment preservation."""
    repo = _copy_sync_fixture(tmp_path)
    orig_pack_comments = [ln for ln in (repo / "packs/gecx/pack.yaml").read_text(encoding="utf-8").splitlines() if ln.strip().startswith("#")]
    new_scion_sha, new_tar_sha = "a" * 64, "9" * 64
    new_team_sha, new_cli_sha, new_cxas_sha = "1" * 40, "2" * 40, "3" * 40

    snapshot = {
        "scion": {
            "tag": "v0.4.0-preview.6",
            "binary_url": "https://github.com/GoogleCloudPlatform/scion/releases/download/v0.4.0-preview.6/scion-linux-amd64.tar.gz",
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
            "tag": "v1.17.0",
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

    res = apply_upstream_snapshot(repo, snapshot, today_brt="2026-12-03")
    assert res["applied"] is True
    assert res["validation_errors"] == []
    assert check_upstream_pin_consistency(repo) == []

    # Verify C1 shipped artifact pin sites all moved cleanly.
    assert "ARG AGENTS_CLI_VERSION=1.17.0" in (repo / "packs/adk/Dockerfile").read_text(encoding="utf-8")
    gecx_df = (repo / "packs/gecx/Dockerfile").read_text(encoding="utf-8")
    assert f"ARG FOUNDRY_COMMIT={new_cxas_sha}" in gecx_df
    assert f"ARG FOUNDRY_TARBALL_SHA256={new_tar_sha}" in gecx_df
    notice = (repo / "NOTICE").read_text(encoding="utf-8")
    assert "v0.4.0-preview.6" in notice and new_team_sha in notice and new_cli_sha in notice and new_cxas_sha in notice

    # Verify H7 comment preservation and L8 2-entry scion.tested convention.
    after_comments = [ln for ln in (repo / "packs/gecx/pack.yaml").read_text(encoding="utf-8").splitlines() if ln.strip().startswith("#")]
    assert after_comments == orig_pack_comments
    root_compat = yaml.safe_load((repo / "compat.yaml").read_text(encoding="utf-8"))
    assert root_compat["scion"]["tested"] == ["v0.4.0-preview.6", "v0.4.0-preview.5"]

    # Verify M4 non-vendored skill preview and compare links render in PR body.
    pr_md = render_drift_pr_body(res)
    assert "https://github.com/GoogleCloudPlatform/scion/compare/" in pr_md
    assert "Non-Vendored Skill Content Previews" in pr_md

    # Re-applying the same snapshot is an idempotent no-op.
    second = apply_upstream_snapshot(repo, snapshot, today_brt="2026-12-03")
    assert second["has_drift"] is False and second["applied"] is False


@pytest.mark.regression("ADV-C1-H6-M1-M2-M3")
def test_upstream_sync_guards_partial_artifacts_downgrades_baselines_and_redirects(tmp_path: pathlib.Path) -> None:
    """Locks C1/M3 partial-bump refusal, H6 downgrade block, M1 baseline stability, L7 exact WK match, and L12 auth strip."""
    repo = _copy_sync_fixture(tmp_path)

    # H6: Backport / older Scion tag must never register as an upgrade.
    assert parse_scion_version("v0.4.0-preview.6") > parse_scion_version("v0.4.0-preview.5")
    assert parse_scion_version("v0.4.0") > parse_scion_version("v0.4.0-preview.5")
    assert is_newer_scion_tag("v0.3.1", "v0.4.0-preview.5") is False
    assert parse_scion_version('nightly-bad"quote') is None
    downgrade_plan = plan_upstream_drift(
        repo,
        {"scion": {"tag": "v0.3.1", "binary_url": "https://github.com/GoogleCloudPlatform/scion/releases/download/v0.3.1/scion-linux-amd64.tar.gz", "binary_sha256": "a" * 64}},
    )
    assert downgrade_plan["has_drift"] is False

    # C1 / M3: Missing template_files or skill_files or tarball_sha256 must fail closed with zero disk mutations (M2).
    before_compat = (repo / "compat.yaml").read_bytes()
    with pytest.raises(ValueError, match="template_files"):
        apply_upstream_snapshot(repo, {"agent-team": {"repository": "scion-frontiers/agent-team", "commit": "1" * 40, "skill_files": _collect_repo_skill_files(repo, "scion-frontiers/agent-team")}})
    assert (repo / "compat.yaml").read_bytes() == before_compat

    with pytest.raises(ValueError, match="tarball_sha256"):
        apply_upstream_snapshot(repo, {"cxas-scrapi": {"repository": "GoogleCloudPlatform/cxas-scrapi", "commit": "3" * 40, "skill_files": _collect_repo_skill_files(repo, "GoogleCloudPlatform/cxas-scrapi")}})
    assert (repo / "compat.yaml").read_bytes() == before_compat

    # M1: Non-agent-team bump must leave layer0_baseline_lines completely untouched.
    before_baselines = yaml.safe_load((repo / "skills.lock").read_text(encoding="utf-8"))["layer0_baseline_lines"]
    addy_res = apply_upstream_snapshot(
        repo,
        {"addyosmani": {"repository": "addyosmani/agent-skills", "commit": "4" * 40, "license": "MIT", "skill_files": _collect_repo_skill_files(repo, "addyosmani/agent-skills")}},
        today_brt="2026-12-03",
    )
    assert addy_res["applied"] is True
    assert yaml.safe_load((repo / "skills.lock").read_text(encoding="utf-8"))["layer0_baseline_lines"] == before_baselines

    # L7: Workaround match must use exact package prefix, never substring.
    assert find_impacted_workarounds(repo, ["agent-team"]) == []
    assert {w["id"] for w in find_impacted_workarounds(repo, ["scion"])} == {"WK-003", "WK-004", "WK-006", "WK-007"}

    # L12: Cross-host redirect must strip Authorization header.
    import urllib.request
    req = urllib.request.Request("https://api.github.com/repos/foo/bar", headers={"Authorization": "Bearer secret-tok"})
    redir = _AllowlistedRedirectHandler().redirect_request(req, None, 302, "Found", {}, "https://objects.githubusercontent.com/file")
    assert redir.get_header("Authorization") is None

    # SSRF host allowlist and checksum parser.
    with pytest.raises(ValueError, match="allowlist"):
        _assert_allowed_url("http://api.github.com/repos/foo/bar")
    assert _parse_checksums_asset(f"{'b' * 64}  scion-linux-amd64.tar.gz\n", "scion-linux-amd64.tar.gz") == "b" * 64


@pytest.mark.regression("ADV-H1-H2-H3-M5")
def test_upstream_drift_workflow_two_job_security_and_release_kit_exclusion(tmp_path: pathlib.Path) -> None:
    """Enforces 2-job least-privilege workflow, safe force-with-lease, alert always(), and Release Kit exclusion."""
    wf_text = (REPO_ROOT / ".github/workflows/upstream-drift-watch.yml").read_text(encoding="utf-8")
    assert "permissions: {}" in wf_text
    assert "persist-credentials: false" in wf_text
    assert "git ls-remote --heads origin" in wf_text
    assert '--force-with-lease="refs/heads/${branch}:${remote_sha}"' in wf_text
    assert "gh workflow run ci.yml --ref" in wf_text
    assert "if: always()" in wf_text
    assert "|| exit 1" not in wf_text
    assert "--auto" not in wf_text
    uses = re.findall(r"uses:\s*([^\s#]+)", wf_text)
    assert uses and all(re.search(r"@[0-9a-f]{40}$", ref) for ref in uses)

    # Verify Release Kits exclude catalog-maintainer upstream_*.py modules (L12).
    kit_dir = tmp_path / "kit-generic"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/generic", kit_dir)
    assert not list((kit_dir / "scripts/lib").glob("upstream_*.py"))

    # Verify CLI --snapshot-out replays cleanly without error (L5).
    repo = _copy_sync_fixture(tmp_path)
    snap_in = tmp_path / "snap_in.json"
    snap_out = tmp_path / "snap_out.json"
    snap_in.write_text(json.dumps({"scion": {"tag": "v0.4.0-preview.6", "binary_url": "https://github.com/GoogleCloudPlatform/scion/releases/download/v0.4.0-preview.6/scion-linux-amd64.tar.gz", "binary_sha256": "c" * 64}}), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/sync-upstreams.py"), "--repo-root", str(repo), "--check", "--component", "scion", "--snapshot", str(snap_in), "--snapshot-out", str(snap_out), "--fail-on-drift", "--json"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 3
    assert json.loads(snap_out.read_text(encoding="utf-8"))["scion"]["tag"] == "v0.4.0-preview.6"


@pytest.mark.regression("ISSUE-1")
def test_upstream_fetch_semver_selection_ignores_backport_dates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verifies fetch_latest_scion_release picks highest semver even if an older backport was published later (H6)."""
    import scripts.lib.upstream_fetch as uf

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
