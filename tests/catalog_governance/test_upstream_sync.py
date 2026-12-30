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
from scripts.lib.lock_verifier import VENDOR_ROOTS, verify_skills_lock
from scripts.lib.release_kit import build_release_kit
from scripts.lib.upstream_bump import (
    apply_upstream_bump,
    extract_pinned_subtree_archive,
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
    for doc_rel in ("docs/HANDS_ON_WALKTHROUGH.md", "docs/UPGRADE_AND_MAINTENANCE.md"):
        dst = root / doc_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / doc_rel, dst)
    return root


def _collect_repo_skill_files(repo_root: pathlib.Path, repo_slug: str, suffix: str = "\n# bumped\n") -> dict[str, str]:
    """Builds complete full-subtree skill_files payloads for all skills.lock entries belonging to repo_slug."""
    lock_cfg = yaml.safe_load((repo_root / "skills.lock").read_text(encoding="utf-8"))
    vendor_rel = VENDOR_ROOTS.get(repo_slug)
    out: dict[str, str] = {}
    for entry in lock_cfg["skills"]:
        if entry["repository"] != repo_slug:
            continue
        rel_md = str(entry["path"]).lstrip("/")
        if vendor_rel is not None:
            skill_dir = (repo_root / vendor_rel / rel_md).parent
            if skill_dir.is_dir():
                for fpath in sorted(p for p in skill_dir.rglob("*") if p.is_file()):
                    rel = fpath.relative_to(repo_root / vendor_rel).as_posix()
                    txt = fpath.read_text(encoding="utf-8")
                    out[rel] = (txt + suffix) if rel == rel_md else txt
                continue
        out[rel_md] = f"---\nname: {entry['name']}\n---\n# Updated{suffix}"
    return out


def _collect_agent_team_templates(repo_root: pathlib.Path) -> dict[str, str]:
    """Reads all vendored agent-team templates for complete C1 re-vendoring fixtures."""
    base = repo_root / "vendor/agent-team"
    return {p.relative_to(base).as_posix(): p.read_text(encoding="utf-8") for p in sorted((base / "templates").rglob("*.md"))}


def _read_pin_upstream_skills(repo_root: pathlib.Path, vendor_slug: str) -> list[str]:
    """Reads the pinned upstream_skills list from vendor/<vendor_slug>/UPSTREAM_PIN.yaml for test fixtures."""
    pin = yaml.safe_load((repo_root / "vendor" / vendor_slug / "UPSTREAM_PIN.yaml").read_text(encoding="utf-8"))
    return list(pin.get("upstream_skills") or [])


@pytest.mark.regression("ISSUE-1")
def test_transactional_bump_syncs_single_compat_and_all_pin_sites(tmp_path: pathlib.Path) -> None:
    """Verifies pin parity across single root compat.yaml, Dockerfiles, Terraform, NOTICE, and templates."""
    repo = _copy_sync_fixture(tmp_path)
    orig_pack_comments = [ln for ln in (repo / "packs/gecx/pack.yaml").read_text(encoding="utf-8").splitlines() if ln.strip().startswith("#")]
    new_scion_sha, new_tar_sha = "a" * 64, "9" * 64
    new_team_sha, new_cli_sha, new_cxas_sha = "1a" * 20, "2b" * 20, "3c" * 20

    snapshot = {
        "scion": {
            "tag": "v9.9.1",
            "binary_url": "https://github.com/GoogleCloudPlatform/scion/releases/download/v9.9.1/scion-linux-amd64.tar.gz",
            "binary_sha256": new_scion_sha,
        },
        "agent-team": {
            "repository": "scion-frontiers/agent-team",
            "commit": new_team_sha,
            "license": "Apache-2.0",
            "subtree_complete": True,
            "upstream_skills": _read_pin_upstream_skills(repo, "agent-team"),
            "skill_files": _collect_repo_skill_files(repo, "scion-frontiers/agent-team"),
            "template_files": _collect_agent_team_templates(repo),
        },
        "agents-cli": {
            "repository": "google/agents-cli",
            "tag": "v1.18.0",
            "commit": new_cli_sha,
            "license": "Apache-2.0",
            "subtree_complete": True,
            "upstream_skills": _read_pin_upstream_skills(repo, "agents-cli"),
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
    assert "v9.9.1" in notice and new_team_sha in notice and new_cli_sha in notice and new_cxas_sha in notice

    after_comments = [ln for ln in (repo / "packs/gecx/pack.yaml").read_text(encoding="utf-8").splitlines() if ln.strip().startswith("#")]
    assert after_comments == orig_pack_comments
    root_compat = yaml.safe_load((repo / "compat.yaml").read_text(encoding="utf-8"))
    assert root_compat["scion"]["tested"] == ["v9.9.1", "v0.5.0"]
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
        apply_upstream_bump(
            repo,
            {
                "agent-team": {
                    "repository": "scion-frontiers/agent-team",
                    "commit": "1" * 40,
                    "subtree_complete": True,
                    "upstream_skills": _read_pin_upstream_skills(repo, "agent-team"),
                    "skill_files": _collect_repo_skill_files(repo, "scion-frontiers/agent-team"),
                }
            },
        )
    assert (repo / "compat.yaml").read_bytes() == before_compat

    with pytest.raises(ValueError, match="tarball_sha256"):
        apply_upstream_bump(repo, {"cxas-scrapi": {"repository": "GoogleCloudPlatform/cxas-scrapi", "commit": "3" * 40, "skill_files": _collect_repo_skill_files(repo, "GoogleCloudPlatform/cxas-scrapi")}})
    assert (repo / "compat.yaml").read_bytes() == before_compat

    before_baselines = yaml.safe_load((repo / "skills.lock").read_text(encoding="utf-8"))["layer0_baseline_lines"]
    addy_res = apply_upstream_bump(
        repo,
        {
            "addyosmani": {
                "repository": "addyosmani/agent-skills",
                "commit": "4" * 40,
                "license": "MIT",
                "subtree_complete": True,
                "upstream_skills": _read_pin_upstream_skills(repo, "addyosmani-agent-skills"),
                "skill_files": _collect_repo_skill_files(repo, "addyosmani/agent-skills"),
            }
        },
        today_brt="2026-12-03",
    )
    assert addy_res["applied"] is True
    assert yaml.safe_load((repo / "skills.lock").read_text(encoding="utf-8"))["layer0_baseline_lines"] == before_baselines

    assert find_impacted_workarounds(repo, ["agent-team"]) == []
    assert {w["id"] for w in find_impacted_workarounds(repo, ["scion"])} == {"WK-003", "WK-004", "WK-006", "WK-008", "WK-009"}
    assert "WK-010" in {w["id"] for w in find_impacted_workarounds(repo, ["agents-cli"])}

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
    snap_in.write_text(json.dumps({"scion": {"tag": "v9.9.1", "binary_url": "https://github.com/GoogleCloudPlatform/scion/releases/download/v9.9.1/scion-linux-amd64.tar.gz", "binary_sha256": "c" * 64}}), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.lib.cli", "bump", "--repo-root", str(repo), "--check", "--component", "scion", "--snapshot", str(snap_in), "--snapshot-out", str(snap_out), "--issue-body-out", str(issue_md), "--fail-on-drift", "--json"],
        cwd=str(REPO_ROOT), capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 3, proc.stderr
    assert json.loads(snap_out.read_text(encoding="utf-8"))["scion"]["tag"] == "v9.9.1"
    assert "fde-factory bump --apply" in issue_md.read_text(encoding="utf-8")


@pytest.mark.regression("ISSUE-1")
def test_upstream_fetch_semver_selection_ignores_backport_dates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verifies fetch_latest_scion_release picks the highest GA semver and excludes prereleases (H6)."""
    import scripts.lib.upstream_bump as uf

    sha_v050 = "e" * 64
    sha_v040 = "d" * 64

    def fake_fetch_json(url: str, *, timeout: int = 30):  # noqa: ARG001
        if "GoogleCloudPlatform/scion/releases" in url:
            return [
                {"tag_name": "v0.4.0", "draft": False, "prerelease": False, "assets": [{"name": "scion-linux-amd64.tar.gz", "digest": f"sha256:{sha_v040}"}]},
                {"tag_name": "v0.6.0-preview.1", "draft": False, "prerelease": True, "assets": [{"name": "scion-linux-amd64.tar.gz", "digest": f"sha256:{'2' * 64}"}]},
                {"tag_name": "v0.6.0-rc.1", "draft": False, "assets": [{"name": "scion-linux-amd64.tar.gz", "digest": f"sha256:{'3' * 64}"}]},
                {"tag_name": "v0.5.0", "draft": False, "assets": [{"name": "scion-linux-amd64.tar.gz", "digest": f"sha256:{sha_v050}"}]},
                {"tag_name": "v0.5.1", "draft": False, "prerelease": True, "assets": [{"name": "scion-linux-amd64.tar.gz", "digest": f"sha256:{'4' * 64}"}]},
                {"tag_name": "nightly-20261230", "draft": False, "prerelease": True, "assets": []},
            ]
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(uf, "fetch_json", fake_fetch_json)
    scion = uf.fetch_latest_scion_release(include_nightly=False)
    assert scion["tag"] == "v0.5.0" and scion["binary_sha256"] == sha_v050

    sha_nightly = "f" * 64

    def fake_nightly_only(url: str, *, timeout: int = 30):  # noqa: ARG001
        return [
            {"tag_name": "v0.6.0-preview.1", "draft": False, "prerelease": True, "assets": []},
            {"tag_name": "nightly-20261230", "draft": False, "prerelease": True, "assets": [{"name": "scion-linux-amd64.tar.gz", "digest": f"sha256:{sha_nightly}"}]},
        ]

    monkeypatch.setattr(uf, "fetch_json", fake_nightly_only)
    with pytest.raises(ValueError, match="No qualifying"):
        uf.fetch_latest_scion_release(include_nightly=False)
    nightly = uf.fetch_latest_scion_release(include_nightly=True)
    assert nightly["tag"] == "nightly-20261230" and nightly["binary_sha256"] == sha_nightly

    monkeypatch.setattr(uf, "fetch_json", fake_fetch_json)
    assert uf.fetch_latest_scion_release(include_nightly=True)["tag"] == "v0.5.0"


@pytest.mark.regression("PR-A1-TAG-TRACKING")
def test_fetch_latest_tag_release_rejects_draft_and_prerelease(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verifies fetch_latest_tag_release rejects non-GA tags, falls back to GA list, and accepts +build metadata."""
    import scripts.lib.upstream_bump as uf

    for bad_rel in (
        {"tag_name": "v1.2.0", "draft": True, "prerelease": False},
        {"tag_name": "v1.2.0", "draft": False, "prerelease": True},
        {"tag_name": "v1.2.0-rc.1", "draft": False, "prerelease": False},
        {"tag_name": "0.6.23-preview.2", "draft": False, "prerelease": False},
        {"tag_name": "v2.0.0a2", "draft": False, "prerelease": False},
        {"tag_name": "v2.0.0b1", "draft": False, "prerelease": False},
        {"tag_name": "v1.13.0rc1", "draft": False, "prerelease": False},
        {"tag_name": "v1.13.0.dev1", "draft": False, "prerelease": False},
        {"tag_name": "v1.12.0-next.1", "draft": False, "prerelease": False},
        {"tag_name": "v1.12.0-rc.1.hotfix", "draft": False, "prerelease": False},
    ):
        def fake_no_ga(url: str, _rel: dict = bad_rel, **_kw):
            if url.endswith("/releases/latest"):
                return _rel
            if "/releases?per_page=" in url:
                return [_rel]
            return {"license": {"spdx_id": "MIT"}}

        monkeypatch.setattr(uf, "fetch_json", fake_no_ga)
        with pytest.raises(ValueError, match="No qualifying published GA"):
            uf.fetch_latest_tag_release("addyosmani/agent-skills")

    # Mislabeled prerelease at /releases/latest falls back to the highest GA tag in the releases list.
    def fake_fallback(url: str, **_kw):
        if url.endswith("/releases/latest"):
            return {"tag_name": "v1.12.0-rc.1", "draft": False, "prerelease": False}
        if "/releases?per_page=" in url:
            return [
                {"tag_name": "v1.12.0-rc.1", "draft": False, "prerelease": False},
                {"tag_name": "v1.11.0", "draft": False, "prerelease": False},
                {"tag_name": "v1.10.9", "draft": False, "prerelease": False},
            ]
        if "/commits/" in url:
            return {"sha": "a" * 40}
        return {"license": {"spdx_id": "Apache-2.0"}}

    monkeypatch.setattr(uf, "fetch_json", fake_fallback)
    assert uf.fetch_latest_tag_release("GoogleCloudPlatform/cxas-scrapi")["tag"] == "v1.11.0"

    # Strict GA tag with SemVer build metadata containing -rc1 is accepted.
    def fake_build_meta(url: str, **_kw):
        if url.endswith("/releases/latest"):
            return {"tag_name": "v1.12.0+build-rc1", "draft": False, "prerelease": False}
        if "/commits/" in url:
            return {"sha": "b" * 40}
        return {"license": {"spdx_id": "Apache-2.0"}}

    monkeypatch.setattr(uf, "fetch_json", fake_build_meta)
    assert uf.fetch_latest_tag_release("GoogleCloudPlatform/cxas-scrapi")["tag"] == "v1.12.0+build-rc1"


@pytest.mark.regression("PR-A1-TAG-TRACKING")
def test_tag_release_tracking_for_cxas_and_addyosmani_and_pip_notices(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifies cxas-scrapi and addyosmani use GitHub release tags, agent-team uses HEAD, and pip notices stay advisory."""
    import scripts.lib.upstream_bump as uf

    tag_calls: list[str] = []
    head_calls: list[str] = []

    def fake_tag(repo_slug: str) -> dict[str, str]:
        tag_calls.append(repo_slug)
        tags = {
            "google/agents-cli": ("v1.19.0", "1" * 40),
            "addyosmani/agent-skills": ("0.6.22", "2" * 40),
            "GoogleCloudPlatform/cxas-scrapi": ("v9.12.0", "3" * 40),
        }
        tag, sha = tags[repo_slug]
        return {"repository": repo_slug, "tag": tag, "commit": sha, "license": "Apache-2.0"}

    def fake_head(repo_slug: str) -> dict[str, str]:
        head_calls.append(repo_slug)
        return {"repository": repo_slug, "branch": "main", "commit": "4" * 40, "license": "Apache-2.0"}

    monkeypatch.setattr(uf, "fetch_latest_tag_release", fake_tag)
    monkeypatch.setattr(uf, "fetch_default_branch_head", fake_head)
    monkeypatch.setattr(uf, "fetch_bytes", lambda _url, **_kw: b"")
    monkeypatch.setattr(
        uf,
        "extract_pinned_subtree_archive",
        lambda *_a, **_kw: {"skill_files": {}, "template_files": {}, "upstream_skills": [], "license_text": "", "subtree_complete": True},
    )
    monkeypatch.setattr(uf, "fetch_pinned_files", lambda *_a, **_kw: {})
    monkeypatch.setattr(uf, "_sha256_url", lambda _url: "a" * 64)

    snap, errs = uf.fetch_live_snapshot(REPO_ROOT, ["agents-cli", "addyosmani", "cxas-scrapi", "agent-team"])
    assert errs == {}
    assert set(tag_calls) == {"google/agents-cli", "addyosmani/agent-skills", "GoogleCloudPlatform/cxas-scrapi"}
    assert head_calls == ["scion-frontiers/agent-team"]
    assert snap["addyosmani"]["tag"] == "0.6.22"
    assert snap["cxas-scrapi"]["tag"] == "v9.12.0"

    repo = _copy_sync_fixture(tmp_path)
    monkeypatch.setattr(
        uf,
        "fetch_json",
        lambda url, **_kw: {"tag_name": "v9.9.9", "draft": False, "prerelease": False}
        if "google/adk-python/releases/latest" in url
        else (_ for _ in ()).throw(AssertionError(url)),
    )
    notices = uf.fetch_advisory_pip_notices(repo, snap, components=["agents-cli", "cxas-scrapi"], fetch_remote=True)
    assert any("cxas-scrapi:" in n and "v9.12.0" in n and "toolchain-manifest.json" in n for n in notices)
    assert any("google-adk:" in n and "v9.9.9" in n for n in notices)

    # Confirm offline mode (fetch_remote=False) skips ADK network lookup and transient ADK failure stays advisory.
    monkeypatch.setattr(uf, "fetch_json", lambda url, **_kw: (_ for _ in ()).throw(RuntimeError(f"boom:{url}")))
    offline_notices = uf.fetch_advisory_pip_notices(repo, snap, components=["agents-cli"], fetch_remote=False)
    assert not any("google-adk:" in n for n in offline_notices)
    err_notices = uf.fetch_advisory_pip_notices(repo, snap, components=["agents-cli"], fetch_remote=True)
    assert any("google-adk: release lookup failed (RuntimeError)" in n for n in err_notices)

    # Confirm root toolchain.cxas_scrapi mismatch is detected even when packs.gecx matches the release tag.
    compat_path = repo / "compat.yaml"
    compat_txt = compat_path.read_text(encoding="utf-8")
    cur_cx_pip = str((uf.load_yaml(compat_path)["toolchain"]["cxas_scrapi"]["pip_version"]))
    compat_path.write_text(
        compat_txt.replace(f"      cxas_scrapi:\n        pip_version: {cur_cx_pip}", "      cxas_scrapi:\n        pip_version: 9.8.7"),
        encoding="utf-8",
    )
    root_only_notices = uf.fetch_advisory_pip_notices(repo, {"cxas-scrapi": {"tag": "v9.8.7"}})
    assert any("cxas-scrapi:" in n and cur_cx_pip in n for n in root_only_notices)
    compat_path.write_text(compat_txt, encoding="utf-8")

    # Confirm advisory pip notices render in Markdown without flipping --fail-on-drift when pins match.
    cur_pins = uf.read_current_pins(repo)
    snap_path = tmp_path / "snap_noop.json"
    snap_path.write_text(
        json.dumps({"cxas-scrapi": {"repository": "GoogleCloudPlatform/cxas-scrapi", "tag": "v9.9.9", "commit": cur_pins["cxas-scrapi"]["commit"], "license": "Apache-2.0"}}),
        encoding="utf-8",
    )
    body_path = tmp_path / "issue.md"
    rc = uf.cli_main(["--repo-root", str(repo), "--check", "--fail-on-drift", "--component", "cxas-scrapi", "--snapshot", str(snap_path), "--issue-body-out", str(body_path)])
    assert rc == 0
    assert "### Advisory Pip Notices (Manual Verification)" in body_path.read_text(encoding="utf-8")

    # Confirm a transient read error inside advisory pip lookup preserves drift exit code 3 instead of exit 2.
    snap_drift = tmp_path / "snap_drift.json"
    snap_drift.write_text(
        json.dumps({"cxas-scrapi": {"repository": "GoogleCloudPlatform/cxas-scrapi", "tag": "v9.9.9", "commit": "9" * 40, "license": "Apache-2.0"}}),
        encoding="utf-8",
    )
    real_load_yaml = uf.load_yaml
    calls = {"n": 0}

    def flaky_load_yaml(path: pathlib.Path):
        if path.name == "compat.yaml":
            calls["n"] += 1
            if calls["n"] >= 2:
                raise OSError("transient read error")
        return real_load_yaml(path)

    monkeypatch.setattr(uf, "load_yaml", flaky_load_yaml)
    body_drift = tmp_path / "issue_drift.md"
    rc_drift = uf.cli_main(["--repo-root", str(repo), "--check", "--fail-on-drift", "--component", "cxas-scrapi", "--snapshot", str(snap_drift), "--issue-body-out", str(body_drift)])
    assert rc_drift == 3
    assert "advisory pip notice check failed (OSError)" in body_drift.read_text(encoding="utf-8")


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
    addy_inv = _read_pin_upstream_skills(repo, "addyosmani-agent-skills")
    with pytest.raises(ValueError, match="Refusing label-only addyosmani"):
        apply_upstream_bump(
            repo,
            {
                "addyosmani": {
                    "repository": "addyosmani/agent-skills",
                    "commit": new_sha,
                    "license": "MIT",
                    "subtree_complete": True,
                    "upstream_skills": addy_inv,
                    "skill_files": incomplete,
                }
            },
            today_brt="2026-12-17",
        )

    res = apply_upstream_bump(
        repo,
        {
            "addyosmani": {
                "repository": "addyosmani/agent-skills",
                "commit": new_sha,
                "license": "MIT",
                "subtree_complete": True,
                "upstream_skills": addy_inv,
                "skill_files": skill_files,
            }
        },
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


@pytest.mark.regression("SUBTREE-BUMP-F03-R2-02")
def test_atomic_subtree_bump_creates_deletes_refreshes_inventory_and_rolls_back(tmp_path: pathlib.Path) -> None:
    """Verifies F-03 & R2-02: bump creates new references, deletes stale ones, refreshes upstream_skills, and rolls back cleanly."""
    import io
    import tarfile

    repo = _copy_sync_fixture(tmp_path)
    new_cli_sha = "5e" * 20
    cli_files = _collect_repo_skill_files(repo, "google/agents-cli", suffix="\n# bumped-cli\n")

    # Add a brand-new reference file and delete an existing upstream reference file in the incoming snapshot.
    new_ref = "skills/google-agents-cli-deploy/references/new-gke-autopilot.md"
    stale_ref = "skills/google-agents-cli-deploy/references/cloud-run.md"
    assert stale_ref in cli_files
    cli_files.pop(stale_ref)
    cli_files[new_ref] = "# New GKE Autopilot Guide\n"

    # Also test tarball extractor safety (skips symlinks, discovers upstream_skills, extracts LICENSE).
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        for rel, content in sorted(cli_files.items()):
            raw = content.encode("utf-8")
            ti = tarfile.TarInfo(name=f"agents-cli-{new_cli_sha}/{rel}")
            ti.size = len(raw)
            tf.addfile(ti, io.BytesIO(raw))
        # Extra unvendored upstream skill to test R2-02 upstream_skills discovery.
        extra_raw = b"---\nname: google-agents-cli-new-skill\ndescription: x\n---\n"
        ti_extra = tarfile.TarInfo(name=f"agents-cli-{new_cli_sha}/skills/google-agents-cli-new-skill/SKILL.md")
        ti_extra.size = len(extra_raw)
        tf.addfile(ti_extra, io.BytesIO(extra_raw))
        # Symlink inside archive must be ignored cleanly.
        ti_sym = tarfile.TarInfo(name=f"agents-cli-{new_cli_sha}/skills/google-agents-cli-deploy/references/evil.md")
        ti_sym.type = tarfile.SYMTYPE
        ti_sym.linkname = "/etc/passwd"
        tf.addfile(ti_sym)
        lic_raw = b"Apache License 2.0\n"
        ti_lic = tarfile.TarInfo(name=f"agents-cli-{new_cli_sha}/LICENSE")
        ti_lic.size = len(lic_raw)
        tf.addfile(ti_lic, io.BytesIO(lic_raw))

    extracted = extract_pinned_subtree_archive(
        tar_buf.getvalue(),
        {pathlib.PurePosixPath(k).parent.as_posix() for k in cli_files if k.endswith("SKILL.md")},
    )
    assert "google-agents-cli-new-skill" in extracted["upstream_skills"]
    assert new_ref in extracted["skill_files"]
    assert stale_ref not in extracted["skill_files"]
    assert not any("evil.md" in k for k in extracted["skill_files"])

    # Apply the extracted snapshot transactionally.
    res = apply_upstream_bump(
        repo,
        {
            "agents-cli": {
                "repository": "google/agents-cli",
                "tag": "v1.19.0",
                "commit": new_cli_sha,
                "license": "Apache-2.0",
                "subtree_complete": extracted["subtree_complete"],
                "skill_files": extracted["skill_files"],
                "upstream_skills": extracted["upstream_skills"],
                "license_text": extracted["license_text"],
            }
        },
        today_brt="2026-12-18",
    )
    assert res["applied"] is True, res
    assert res["validation_errors"] == []
    assert f"vendor/agents-cli/{new_ref}" in res["updated_files"]
    assert f"vendor/agents-cli/{stale_ref}" in res["deleted_files"]
    assert (repo / "vendor/agents-cli" / new_ref).is_file()
    assert not (repo / "vendor/agents-cli" / stale_ref).exists()
    pin_data = yaml.safe_load((repo / "vendor/agents-cli/UPSTREAM_PIN.yaml").read_text(encoding="utf-8"))
    assert "google-agents-cli-new-skill" in pin_data["upstream_skills"]
    assert verify_skills_lock(repo / "skills.lock", repo / "compat.yaml", repo_root=repo, verify_content=True) == []

    # Rollback test: delete LICENSE from another vendor root so post-write validation fails -> deleted file must be restored!
    (repo / "vendor/agent-team/LICENSE").unlink()
    next_sha = "6f" * 20
    rollback_files = dict(extracted["skill_files"])
    rollback_files.pop(new_ref)
    rollback_files["skills/google-agents-cli-deploy/references/temp-added.md"] = "# temp\n"
    rb_res = apply_upstream_bump(
        repo,
        {
            "agents-cli": {
                "repository": "google/agents-cli",
                "tag": "v1.20.0",
                "commit": next_sha,
                "license": "Apache-2.0",
                "subtree_complete": True,
                "skill_files": rollback_files,
                "upstream_skills": extracted["upstream_skills"],
            }
        },
        today_brt="2026-12-18",
    )
    assert rb_res["applied"] is False
    assert any("LICENSE" in e for e in rb_res["validation_errors"])
    assert (repo / "vendor/agents-cli" / new_ref).is_file(), "Rollback must restore deleted reference file"
    assert not (repo / "vendor/agents-cli/skills/google-agents-cli-deploy/references/temp-added.md").exists()


@pytest.mark.regression("PR2-ADV-DIGEST-FIXEDPOINT-LEGACY")
def test_pr2_prefix_digest_parity_template_fixed_point_legacy_snapshot_and_fetch_error_exit(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Locks PR2-01 (prefix dir digest parity), PR2-02 (template fixed point), PR2-03 (legacy snapshot refusal), and PR2-04 (non-zero fetch_errors)."""
    import io
    import tarfile

    import scripts.lib.upstream_bump as ub
    from scripts.lib.io_utils import sha256_tree

    # PR2-01: directory name prefixing sibling file ('shared/' vs 'shared-notes.md') matches io_utils.sha256_tree.
    tree_map = {"references/shared/a.md": b"1\n", "references/shared-notes.md": b"2\n"}
    probe_dir = tmp_path / "prefix-tree"
    for rel, raw in tree_map.items():
        (probe_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (probe_dir / rel).write_bytes(raw)
    assert ub._sha256_tree_mapping(tree_map) == sha256_tree(probe_dir)

    # PR2-02: agent-team tarball containing nested templates/web-builder/skills/*.md extracts ONLY agents.md & system-prompt.md (0 vendor changes on unchanged bump).
    repo = _copy_sync_fixture(tmp_path)
    team_files = _collect_repo_skill_files(repo, "scion-frontiers/agent-team", suffix="")
    team_tpls = _collect_agent_team_templates(repo)
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        for rel, txt in sorted({**team_files, **team_tpls}.items()):
            raw = txt.encode("utf-8")
            ti = tarfile.TarInfo(name=f"agent-team-new/{rel}")
            ti.size = len(raw)
            tf.addfile(ti, io.BytesIO(raw))
        # Extra nested .md under templates/web-builder/skills/ AND weird unrelated path elsewhere in repo.
        for extra_rel in (
            "templates/web-builder/skills/gcs-static-site/SKILL.md",
            "templates/web-builder/skills/gcs-auth-proxy/scripts/README.md",
            "unrelated\\weird-file.txt",
        ):
            raw = b"# nested\n"
            ti = tarfile.TarInfo(name=f"agent-team-new/{extra_rel}")
            ti.size = len(raw)
            tf.addfile(ti, io.BytesIO(raw))
    extracted = extract_pinned_subtree_archive(
        tar_buf.getvalue(),
        {pathlib.PurePosixPath(k).parent.as_posix() for k in team_files if k.endswith("SKILL.md")},
        template_dirs={pathlib.PurePosixPath(k).parent.as_posix() for k in team_tpls},
    )
    assert not any("web-builder/skills/" in k for k in extracted["template_files"])
    res_fp = apply_upstream_bump(
        repo,
        {
            "agent-team": {
                "repository": "scion-frontiers/agent-team",
                "commit": "7a" * 20,
                "license": "Apache-2.0",
                "subtree_complete": extracted["subtree_complete"],
                "upstream_skills": _read_pin_upstream_skills(repo, "agent-team"),
                "skill_files": extracted["skill_files"],
                "template_files": extracted["template_files"],
            }
        },
        today_brt="2026-12-18",
    )
    assert res_fp["applied"] is True
    assert res_fp["deleted_files"] == []
    assert not any(f.startswith("vendor/agent-team/templates/") or f.startswith("vendor/agent-team/skills/") for f in res_fp["updated_files"])

    # PR2-03: legacy/partial snapshot missing subtree_complete or upstream_skills fails closed without deleting references.
    legacy_snap = {
        "agents-cli": {
            "repository": "google/agents-cli",
            "tag": "v1.19.0",
            "commit": "8b" * 20,
            "license": "Apache-2.0",
            "skill_files": {
                k: v for k, v in _collect_repo_skill_files(repo, "google/agents-cli").items() if k.endswith("SKILL.md")
            },
        }
    }
    with pytest.raises(ValueError, match="subtree_complete"):
        apply_upstream_bump(repo, legacy_snap, today_brt="2026-12-18")
    assert (repo / "vendor/agents-cli/skills/google-agents-cli-deploy/references/cloud-run.md").is_file()

    # PR2-04: cli_main exits non-zero (4) when fetch_errors is non-empty instead of reporting exit 0.
    monkeypatch.setattr(
        ub,
        "fetch_live_snapshot",
        lambda _root, _comps, include_nightly=False: (
            {"scion": ub.read_current_pins(_root)["scion"]},
            {"addyosmani": "simulated fetch failure"},
        ),
    )
    rc = ub.cli_main(["--check", "--repo-root", str(repo), "--component", "scion,addyosmani", "--fail-on-drift", "--json"])
    assert rc == 4


@pytest.mark.regression("PR-B1A-R2-1")
def test_scion_bump_updates_walkthrough_idempotent_and_rolls_back(tmp_path: pathlib.Path) -> None:
    """Locks transactional SCION_VER/SCION_SHA sync in HANDS_ON_WALKTHROUGH.md, idempotency, and rollback."""
    from scripts.lib.compat_checks import check_upstream_pin_consistency

    repo = _copy_sync_fixture(tmp_path)
    wt_path = repo / "docs/HANDS_ON_WALKTHROUGH.md"
    orig_wt = wt_path.read_text(encoding="utf-8")
    new_sha = "c" * 64
    snap = {
        "scion": {
            "tag": "v0.5.1",
            "binary_sha256": new_sha,
            "binary_url": "https://github.com/GoogleCloudPlatform/scion/releases/download/v0.5.1/scion-linux-amd64.tar.gz",
        }
    }
    res = apply_upstream_bump(repo, snap, today_brt="2026-12-30")
    assert res["applied"] is True, res["validation_errors"]
    assert "docs/HANDS_ON_WALKTHROUGH.md" in res["updated_files"]
    updated_wt = wt_path.read_text(encoding="utf-8")
    assert 'SCION_VER="v0.5.1"' in updated_wt
    assert f'SCION_SHA="{new_sha}"' in updated_wt
    assert check_upstream_pin_consistency(repo) == []

    # Second run with the same snapshot is a clean no-op.
    res_idem = apply_upstream_bump(repo, snap, today_brt="2026-12-30")
    assert res_idem["updated_files"] == []
    assert res_idem["validation_errors"] == []

    # Rollback restores HANDS_ON_WALKTHROUGH.md when post-write pin validation fails.
    (repo / "docs/UPGRADE_AND_MAINTENANCE.md").write_text("missing floor\n", encoding="utf-8")
    snap2 = {
        "scion": {
            "tag": "v0.5.2",
            "binary_sha256": "d" * 64,
            "binary_url": "https://github.com/GoogleCloudPlatform/scion/releases/download/v0.5.2/scion-linux-amd64.tar.gz",
        }
    }
    res_fail = apply_upstream_bump(repo, snap2, today_brt="2026-12-30")
    assert res_fail["applied"] is False
    assert wt_path.read_text(encoding="utf-8") == updated_wt
    assert updated_wt != orig_wt




