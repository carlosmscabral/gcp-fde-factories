"""Regression tests for Fix 3: content-derived prerelease skill versions and multi-cycle Day-2 reconciliation.

Verifies H3 (prerelease `<base>-c<sha256[:12]>` never hijacking latest and pinned role skills),
LOW-F3-d (junk file exclusion), LOW-F3-e (upstream agents-cli traceability), M-F3-a (exact
SkillBaseURI matching, remove by ID, 409 tolerance, loud remove failure), M-F3-b (managed-skills
tracking for dropped/flipped/excluded/deleted skills), and M-F3-c (overlay edits without version bump).
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import stat
import subprocess
import sys

import pytest
import yaml

from scripts.lib.io_utils import derive_content_skill_version, skill_base_uri
from scripts.lib.release_kit import build_release_kit
from tests.helpers.paths import REPO_ROOT

BOOTSTRAP_SH = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "bootstrap-hub-project.sh"
PINNED_AGY = "us-central1-docker.pkg.dev/demo-hub/factory-images/generic-antigravity@sha256:" + ("a" * 64)


def _write_stateful_skill_scion(
    bin_dir: pathlib.Path,
    state_file: pathlib.Path,
    log_file: pathlib.Path,
) -> None:
    """Writes a portable stateful fake scion CLI simulating Skill Bank publish/resolve and project skills CRUD."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    helper_py = bin_dir / "fake_skill_scion.py"
    helper_py.write_text(
        """
import json, pathlib, sys

state_path = pathlib.Path(sys.argv[1])
log_path = pathlib.Path(sys.argv[2])
args = sys.argv[3:]

with log_path.open("a", encoding="utf-8") as fh:
    fh.write(" ".join(args) + "\\n")

state = json.loads(state_path.read_text(encoding="utf-8"))
joined = " ".join(args)

if args[:1] == ["version"]:
    print("scion v0.4.0 (commit stub)")
    raise SystemExit(0)
if args[:2] == ["help", "start"]:
    print("  --never-suspend")
    raise SystemExit(0)
if "hub status" in joined:
    print("Hub Status: healthy")
    raise SystemExit(0)
if "hub experiments list" in joined:
    print(json.dumps([{"name": "lifecycle.never_suspend", "enabled": True}]))
    raise SystemExit(0)
if "project settings get" in joined:
    print("{}")
    raise SystemExit(0)
if "skills resolve" in joined:
    uri = args[args.index("resolve") + 1]
    if uri in state.get("published", []):
        print(json.dumps({"uri": uri, "resolvedVersion": uri.rsplit("@", 1)[-1]}))
        raise SystemExit(0)
    print("Error: resolution error: skill not found", file=sys.stderr)
    raise SystemExit(1)
if "skills publish" in joined:
    sdir = pathlib.Path(args[args.index("publish") + 1])
    ver = args[args.index("--version") + 1]
    scope = args[args.index("--scope") + 1]
    sname = sdir.name
    if scope == "global":
        uri = f"skill://scion/global/{sname}@{ver}"
    else:
        pid = state.get("project_id", "")
        uri = f"skill://scion/project/{pid}/{sname}@{ver}" if pid else f"skill://scion/project/{sname}@{ver}"
    if uri not in state["published"]:
        state["published"].append(uri)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    print(f"Published {sname} v{ver}")
    raise SystemExit(0)
if "project skills list" in joined:
    if state.get("fail_skills_list"):
        print("Error: hub unavailable", file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps({"entries": state.get("entries", [])}))
    raise SystemExit(0)
if "project skills add" in joined:
    uri = args[args.index("add") + 1]
    if state.get("simulate_add_409"):
        if not any(e["skillUri"] == uri for e in state["entries"]):
            seq = state.get("next_id", 1)
            state["next_id"] = seq + 1
            state["entries"].append({"id": f"entry-{seq}", "skillUri": uri, "sortOrder": seq})
            state_path.write_text(json.dumps(state), encoding="utf-8")
        print("Error: failed to add injected skill: conflict (status: 409)", file=sys.stderr)
        raise SystemExit(1)
    if any(e["skillUri"] == uri for e in state["entries"]):
        print("Error: conflict (status: 409)", file=sys.stderr)
        raise SystemExit(1)
    seq = state.get("next_id", 1)
    state["next_id"] = seq + 1
    state["entries"].append({"id": f"entry-{seq}", "skillUri": uri, "sortOrder": seq})
    state_path.write_text(json.dumps(state), encoding="utf-8")
    print(f"Added injected skill (ID: entry-{seq})")
    raise SystemExit(0)
if "project skills remove" in joined:
    target = args[args.index("remove") + 1]
    fails_left = int(state.get("fail_remove_count", 0))
    if fails_left > 0:
        state["fail_remove_count"] = fails_left - 1
        state_path.write_text(json.dumps(state), encoding="utf-8")
        print("Error: transient 503 during remove", file=sys.stderr)
        raise SystemExit(1)
    before = len(state["entries"])
    state["entries"] = [e for e in state["entries"] if e["id"] != target and e["skillUri"] != target]
    if len(state["entries"]) == before:
        print(f"Error: skill entry {target} not found", file=sys.stderr)
        raise SystemExit(1)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    print(f"Removed injected skill (ID: {target})")
    raise SystemExit(0)
if "templates list" in joined:
    print(json.dumps(state.get("templates", [])))
    raise SystemExit(0)
if "schedule list" in joined or "--format json list" in joined or "service-accounts list" in joined:
    print("[]")
    raise SystemExit(0)
raise SystemExit(0)
""",
        encoding="utf-8",
    )
    stub = bin_dir / "scion"
    stub.write_text(
        f'#!/usr/bin/env bash\nexec "{sys.executable}" "{helper_py}" "{state_file}" "{log_file}" "$@"\n',
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)


@pytest.mark.regression("DOGFOOD-FIX3")
def test_h3_release_kit_prerelease_versions_pinned_role_skills_and_junk_ignore(tmp_path: pathlib.Path) -> None:
    """Locks H3, LOW-F3-d, and LOW-F3-e: prerelease versions, pinned role_skills, agents-cli traceability, and junk ignore."""
    # Junk files inside a skill directory must not alter derive_content_skill_version.
    sdir = tmp_path / "sample-skill"
    sdir.mkdir()
    (sdir / "SKILL.md").write_text("---\nname: sample-skill\ndescription: test\n---\n# v1\n", encoding="utf-8")
    ver_clean, hash_clean = derive_content_skill_version("0.4.0", sdir)
    assert re.fullmatch(r"0\.4\.0-c[0-9a-f]{12}", ver_clean)
    (sdir / ".DS_Store").write_bytes(b"junk")
    (sdir / "SKILL.md.swp").write_text("swap", encoding="utf-8")
    (sdir / "notes~").write_text("tilde", encoding="utf-8")
    (sdir / "__pycache__").mkdir()
    (sdir / "__pycache__" / "mod.pyc").write_bytes(b"pyc")
    ver_with_junk, hash_with_junk = derive_content_skill_version("0.4.0", sdir)
    assert (ver_with_junk, hash_with_junk) == (ver_clean, hash_clean)

    # Editing SKILL.md by 1 byte produces a different prerelease version.
    (sdir / "SKILL.md").write_text("---\nname: sample-skill\ndescription: test\n---\n# v2\n", encoding="utf-8")
    ver_v2, _ = derive_content_skill_version("0.4.0", sdir)
    assert ver_v2 != ver_clean and ver_v2.startswith("0.4.0-c")

    # skill_base_uri strips only the version suffix without prefix collision.
    assert skill_base_uri("skill://scion/global/code-review@0.4.0-c123456789abc") == "skill://scion/global/code-review"
    assert skill_base_uri("skill://scion/global/code-review-strict@0.4.0-c123456789abc") == "skill://scion/global/code-review-strict"

    # ADK Release Kit keeps upstream agents-cli base_version visible and pins every template role_skill URI.
    adk_kit = tmp_path / "adk-kit"
    manifest = build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / "adk", adk_kit)
    skill_ver_map = {s["name"]: s["version"] for s in manifest["skills"]}
    for sk in manifest["skills"]:
        assert sk["version"] == f"{sk['base_version']}-c{sk['tree_sha256'][:12]}"
        if sk["name"].startswith("google-agents-cli-"):
            assert sk["version"].startswith(f"{sk['base_version']}-c")

    for tpl_meta in manifest["templates"]:
        cfg = yaml.safe_load((adk_kit / "templates" / tpl_meta["name"] / "scion-agent.yaml").read_text(encoding="utf-8"))
        for ref in cfg.get("skills") or []:
            uri = ref["uri"]
            assert "@" in uri, f"Unversioned role skill URI in {tpl_meta['name']}: {uri}"
            sname = skill_base_uri(uri).rsplit("/", 1)[-1]
            assert uri == f"skill://scion/global/{sname}@{skill_ver_map[sname]}"


@pytest.mark.regression("DOGFOOD-FIX3")
def test_rule11_multi_cycle_skill_reconciliation_upgrades_failures_drops_and_prefix_isolation(tmp_path: pathlib.Path) -> None:
    """Locks AGENTS.md Rule 11 and M-F3-a/b/c across 9 full Stage 03 apply/overlay-sync cycles."""
    kit_dir = tmp_path / "kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / "generic", kit_dir)

    # Trim kit skills to 3 deterministic skills (including 'code-review' to test prefix safety against 'code-review-strict').
    manifest = json.loads((kit_dir / "manifest.json").read_text(encoding="utf-8"))
    keep_names = {"gcp-fde-guardrails", "gcp-kaizen-light", "code-review"}
    manifest["skills"] = [s for s in manifest["skills"] if s["name"] in keep_names]
    for s in manifest["skills"]:
        if s["name"] == "code-review":
            s["attach_to_project"] = True
    (kit_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    repo = tmp_path / "repo"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".scion").mkdir(parents=True)
    proj_uuid = "660e8400-e29b-41d4-a716-446655440022"
    (repo / ".scion" / "settings.yaml").write_text(
        yaml.safe_dump({"schema_version": "1", "hub": {"linked": True, "endpoint": "http://127.0.0.1:18080", "project_id": proj_uuid}}),
        encoding="utf-8",
    )
    ov_dir = repo / "skills" / "repo-rules"
    ov_dir.mkdir(parents=True)
    (ov_dir / "SKILL.md").write_text("---\nname: repo-rules\ndescription: v1.\n---\n# v1\n", encoding="utf-8")

    def _write_cfg(*, exclude: list[str] | None = None, overlays: list[dict[str, object]] | None = None) -> None:
        cfg = {
            "schema_version": "2",
            "slug": "skill-loop",
            "pack": "generic",
            "pack_version": "0.12.0",
            "confirmed_by": "Ana Silva",
            "existing_hub": True,
            "mode": "ci-only",
            "deploy_target": "none",
            "diversity_profile": "cross-model",
            "autonomy": "supervised",
            "git_flow": {
                "base_branch": "main",
                "branch_pattern": "feat/<issue>-<slug>",
                "commit_convention": "conventional-commits",
                "ci_platform": "github-actions",
                "ci_gate": "l1-only",
            },
            "commands": {"lint": "ruff check .", "test": "pytest -q"},
            "roster": {"preset": "lean", "enabled_roles": ["coordinator", "developer", "qa-tester"], "disabled_roles": []},
            "exclude_skills": exclude or [],
            "overlay_skills": overlays if overlays is not None else [{"dir": "skills/repo-rules", "version": "1.0.0", "roles": []}],
            "kaizen": {"enabled": False, "coordinator_agent": "sw-coordinator"},
        }
        (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    _write_cfg()

    # Pre-seed operator-added skill AND prefix-sharing 'code-review-strict' on Hub (must NEVER be removed!).
    op_custom_uri = "skill://scion/global/corp-custom@1.0.0"
    prefix_sibling_uri = "skill://scion/global/code-review-strict@1.0.0"
    state_file = tmp_path / "skill_state.json"
    log_file = tmp_path / "scion.log"
    state_file.write_text(
        json.dumps({
            "project_id": proj_uuid,
            "published": [],
            "entries": [
                {"id": "op-1", "skillUri": op_custom_uri, "sortOrder": 1},
                {"id": "op-2", "skillUri": prefix_sibling_uri, "sortOrder": 2},
            ],
            "next_id": 10,
            "fail_remove_count": 0,
            "simulate_add_409": False,
            "fail_skills_list": False,
        }),
        encoding="utf-8",
    )
    bin_dir = tmp_path / "bin"
    _write_stateful_skill_scion(bin_dir, state_file, log_file)
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = {
        **os.environ,
        "HOME": str(fake_home),
        "PATH": f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}",
        "FDE_PYTHON": sys.executable,
    }
    env.pop("SCION_HUB_TOKEN", None)
    env.pop("SCION_HUB_PROJECT_ID", None)

    def _run_apply(bkp_name: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
                "--repo", str(repo), "--harness-image-antigravity", PINNED_AGY,
                "--allow-unpushed-factory", "--no-start-coordinator", "--backup-dir", str(tmp_path / bkp_name),
            ],
            env=env, text=True, capture_output=True, check=False,
        )

    def _live_uris() -> set[str]:
        return {e["skillUri"] for e in json.loads(state_file.read_text(encoding="utf-8"))["entries"]}

    # Cycle 1: fresh install attaches all 3 pack skills + overlay with prerelease versions; operator skills untouched.
    r1 = _run_apply("bkp1")
    assert r1.returncode == 0, r1.stdout + r1.stderr
    uris1 = _live_uris()
    assert {op_custom_uri, prefix_sibling_uri}.issubset(uris1)
    orig_ov_uri = next(u for u in uris1 if "/repo-rules@1.0.0-c" in u)
    orig_guard_uri = next(u for u in uris1 if "/gcp-fde-guardrails@" in u)

    # Cycle 2 & 3 (Rule 11): edit BOTH pack skill AND overlay WITHOUT bumping factory.yaml version (M-F3-c),
    # and fail `project skills remove` twice before succeeding on Cycle 4!
    (kit_dir / "skills" / "gcp-fde-guardrails" / "SKILL.md").write_text("---\nname: gcp-fde-guardrails\ndescription: v2\n---\n# updated\n", encoding="utf-8")
    new_guard_ver, new_guard_hash = derive_content_skill_version("0.4.0", kit_dir / "skills" / "gcp-fde-guardrails")
    for s in manifest["skills"]:
        if s["name"] == "gcp-fde-guardrails":
            s["version"] = new_guard_ver
            s["tree_sha256"] = new_guard_hash
    (kit_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (ov_dir / "SKILL.md").write_text("---\nname: repo-rules\ndescription: v2 without version bump.\n---\n# v2\n", encoding="utf-8")

    st = json.loads(state_file.read_text(encoding="utf-8"))
    st["fail_remove_count"] = 2
    state_file.write_text(json.dumps(st), encoding="utf-8")

    # Run 1 fails loudly on remove AFTER adding @new; Run 2 fails loudly again; Run 3 converges cleanly!
    r2 = _run_apply("bkp2")
    assert r2.returncode != 0 and "Failed to remove stale project skill" in r2.stderr
    assert f"skill://scion/global/gcp-fde-guardrails@{new_guard_ver}" in _live_uris()
    assert orig_guard_uri in _live_uris()  # Still present until remove succeeds

    r3 = _run_apply("bkp3")
    assert r3.returncode != 0 and "Failed to remove stale project skill" in r3.stderr

    r4 = _run_apply("bkp4")
    assert r4.returncode == 0, r4.stdout + r4.stderr
    uris4 = _live_uris()
    assert f"skill://scion/global/gcp-fde-guardrails@{new_guard_ver}" in uris4
    assert orig_guard_uri not in uris4
    new_ov_uri = next(u for u in uris4 if "/repo-rules@1.0.0-c" in u)
    assert new_ov_uri != orig_ov_uri and orig_ov_uri not in uris4
    assert {op_custom_uri, prefix_sibling_uri}.issubset(uris4)

    # Cycle 5: drop 'gcp-kaizen-light' from manifest (M-F3-b i), flip 'code-review' attach_to_project -> false (M-F3-b ii),
    # and add 'gcp-fde-guardrails' to exclude_skills -> all 3 removed cleanly while 'code-review-strict' survives!
    manifest["skills"] = [s for s in manifest["skills"] if s["name"] != "gcp-kaizen-light"]
    for s in manifest["skills"]:
        if s["name"] == "code-review":
            s["attach_to_project"] = False
    (kit_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    _write_cfg(exclude=["gcp-fde-guardrails"], overlays=[{"dir": "skills/repo-rules", "version": "1.0.0", "roles": ["qa-tester"]}])

    r5 = _run_apply("bkp5")
    assert r5.returncode == 0, r5.stdout + r5.stderr
    uris5 = _live_uris()
    assert uris5 == {op_custom_uri, prefix_sibling_uri}, f"Expected only untouched operator skills, got: {uris5}"

    # Cycle 6: overlay roles [qa-tester] -> [] with concurrent HTTP 409 on add -> succeeds idempotently!
    _write_cfg(exclude=["gcp-fde-guardrails"], overlays=[{"dir": "skills/repo-rules", "version": "1.0.0", "roles": []}])
    st = json.loads(state_file.read_text(encoding="utf-8"))
    st["simulate_add_409"] = True
    state_file.write_text(json.dumps(st), encoding="utf-8")
    r6 = _run_apply("bkp6")
    assert r6.returncode == 0, r6.stdout + r6.stderr
    assert new_ov_uri in _live_uris()
    assert "SKIP project skill attach (concurrent peer" in r6.stdout

    # Cycle 7: delete overlay from factory.yaml (M-F3-b iii) -> detached cleanly!
    st = json.loads(state_file.read_text(encoding="utf-8"))
    st["simulate_add_409"] = False
    state_file.write_text(json.dumps(st), encoding="utf-8")
    _write_cfg(exclude=["gcp-fde-guardrails"], overlays=[])
    r7 = _run_apply("bkp7")
    assert r7.returncode == 0, r7.stdout + r7.stderr
    assert _live_uris() == {op_custom_uri, prefix_sibling_uri}

    # Cycle 8 (Rule 11f, R2-M1): managed-skills state lives strictly outside the repo under XDG state,
    # and transient project skills list failure fails closed without wiping it.
    assert not (repo / ".scion" / "managed-skills.json").exists()
    state_files = list((fake_home / ".local" / "state" / "gcp-fde" / "managed-skills").rglob("*.json"))
    assert len(state_files) == 1
    ms_path = state_files[0]
    before_ms = ms_path.read_text(encoding="utf-8")
    st = json.loads(state_file.read_text(encoding="utf-8"))
    st["fail_skills_list"] = True
    state_file.write_text(json.dumps(st), encoding="utf-8")
    r8 = _run_apply("bkp8")
    assert r8.returncode != 0
    assert ms_path.read_text(encoding="utf-8") == before_ms

    # Cycle 9 (R2-M1 defense-in-depth): even if the external state file is poisoned with an
    # operator-added global skill or another project's overlay URI, apply refuses to remove them.
    other_proj_uri = "skill://scion/project/deadbeef-cafe-4b00-8000-abcdef123456/other@1.0.0"
    poisoned = json.loads(ms_path.read_text(encoding="utf-8"))
    proj_bucket = next(iter(poisoned["projects"].values()))
    proj_bucket["pack_skills"] = [op_custom_uri, prefix_sibling_uri]
    proj_bucket["overlay_skills"] = [op_custom_uri, other_proj_uri]
    ms_path.write_text(json.dumps(poisoned, indent=2), encoding="utf-8")
    st = json.loads(state_file.read_text(encoding="utf-8"))
    st["fail_skills_list"] = False
    st["entries"].append({"id": "ent-other-proj", "skillUri": other_proj_uri})
    state_file.write_text(json.dumps(st), encoding="utf-8")
    r9 = _run_apply("bkp9")
    assert r9.returncode == 0, r9.stdout + r9.stderr
    uris9 = _live_uris()
    assert op_custom_uri in uris9
    assert prefix_sibling_uri in uris9
    assert other_proj_uri in uris9


@pytest.mark.regression("ISSUE-110")
def test_issue110_dry_run_overlay_sync_readonly_and_unsupported_actions_fail_closed(tmp_path: pathlib.Path) -> None:
    """Verifies overlay-sync --dry-run performs zero writes and unsupported --dry-run actions exit 2 before side effects."""
    kit_dir = tmp_path / "kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / "generic", kit_dir)

    repo = tmp_path / "repo"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".scion").mkdir(parents=True)
    proj_uuid = "660e8400-e29b-41d4-a716-446655440110"
    hub_url = "http://127.0.0.1:18080"
    (repo / ".scion" / "settings.yaml").write_text(
        yaml.safe_dump({"schema_version": "1", "hub": {"linked": True, "endpoint": hub_url, "project_id": proj_uuid}}),
        encoding="utf-8",
    )
    ov_global = repo / "skills" / "repo-rules"
    ov_global.mkdir(parents=True)
    (ov_global / "SKILL.md").write_text("---\nname: repo-rules\ndescription: global v1.\n---\n# v1\n", encoding="utf-8")
    ov_role = repo / "skills" / "qa-extra"
    ov_role.mkdir(parents=True)
    (ov_role / "SKILL.md").write_text("---\nname: qa-extra\ndescription: qa v1.\n---\n# qa\n", encoding="utf-8")
    qa_ver, _ = derive_content_skill_version("1.0.0", ov_role)
    rules_ver, _ = derive_content_skill_version("1.0.0", ov_global)
    qa_uri = f"skill://scion/project/{proj_uuid}/qa-extra@{qa_ver}"
    rules_uri = f"skill://scion/project/{proj_uuid}/repo-rules@{rules_ver}"
    stale_uri = f"skill://scion/project/{proj_uuid}/repo-rules@1.0.0-c000000000000"

    cfg = {
        "schema_version": "2",
        "slug": "dry-run-ov",
        "pack": "generic",
        "pack_version": "0.12.0",
        "confirmed_by": "Ana Silva",
        "existing_hub": True,
        "mode": "ci-only",
        "deploy_target": "none",
        "diversity_profile": "cross-model",
        "autonomy": "supervised",
        "git_flow": {
            "base_branch": "main",
            "branch_pattern": "feat/<issue>-<slug>",
            "commit_convention": "conventional-commits",
            "ci_platform": "github-actions",
            "ci_gate": "l1-only",
        },
        "commands": {"lint": "ruff check .", "test": "pytest -q"},
        "roster": {"preset": "lean", "enabled_roles": ["coordinator", "developer", "qa-tester"], "disabled_roles": ["security-auditor"]},
        "overlay_skills": [
            {"dir": "skills/repo-rules", "version": "1.0.0", "roles": []},
            {"dir": "skills/qa-extra", "version": "1.0.0", "roles": ["qa-tester"]},
        ],
        "kaizen": {"enabled": False, "coordinator_agent": "sw-coordinator"},
    }
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    state_file = tmp_path / "state.json"
    log_file = tmp_path / "scion.log"
    initial_state = {
        "project_id": proj_uuid,
        "published": [qa_uri],
        "entries": [{"id": "stale-1", "skillUri": stale_uri, "sortOrder": 1}],
        "templates": [
            {"name": "sw-coordinator", "scope": "project"},
            {"name": "sw-developer", "scope": "global"},
        ],
    }
    state_file.write_text(json.dumps(initial_state), encoding="utf-8")
    state_before = state_file.read_text(encoding="utf-8")

    bin_dir = tmp_path / "bin"
    _write_stateful_skill_scion(bin_dir, state_file, log_file)
    gcloud_log = tmp_path / "gcloud.log"
    gcloud_stub = bin_dir / "gcloud"
    gcloud_stub.write_text(f'#!/usr/bin/env bash\necho "$@" >> "{gcloud_log}"\nexit 1\n', encoding="utf-8")
    gcloud_stub.chmod(gcloud_stub.stat().st_mode | stat.S_IXUSR)

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fresh_xdg = tmp_path / "xdg-state"
    env = {
        **os.environ,
        "HOME": str(fake_home),
        "XDG_STATE_HOME": str(fresh_xdg),
        "PATH": f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}",
        "FDE_PYTHON": sys.executable,
    }
    env.pop("SCION_HUB_TOKEN", None)
    env.pop("SCION_HUB_PROJECT_ID", None)

    missing_bkp = tmp_path / "never-created-backup"
    # Unsupported actions must fail closed with exit 2 before mkdir --backup-dir or init_iap_sa_auth_session.
    for action in ("platform-init", "backup", "rollback", "preflight", "plan"):
        res = subprocess.run(
            [
                str(BOOTSTRAP_SH), action, "--dry-run",
                "--kit", str(kit_dir), "--hub", "https://hub.example.invalid",
                "--auth-mode", "iap-sa", "--hub-admin-sa", "hub-admin@demo.iam.gserviceaccount.com",
                "--backup-dir", str(missing_bkp),
            ],
            env=env, text=True, capture_output=True, check=False,
        )
        assert res.returncode == 2, f"{action} --dry-run expected exit 2, got {res.returncode}: {res.stderr}"
        assert "supported only for 'apply' and 'overlay-sync'" in res.stderr
        assert not missing_bkp.exists(), f"{action} --dry-run created --backup-dir"
    assert not log_file.exists(), f"Unsupported --dry-run invoked scion: {log_file.read_text()}"
    assert not gcloud_log.exists(), f"Unsupported --dry-run invoked gcloud: {gcloud_log.read_text()}"

    # overlay-sync --dry-run prints planned actions with zero Hub writes, zero XDG dir creation, and zero backup mkdir.
    ov_res = subprocess.run(
        [
            str(BOOTSTRAP_SH), "overlay-sync", "--dry-run",
            "--kit", str(kit_dir), "--hub", hub_url, "--repo", str(repo),
            "--backup-dir", str(missing_bkp),
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert ov_res.returncode == 0, ov_res.stdout + ov_res.stderr
    assert f"DRY-RUN overlay publish: repo-rules@{rules_ver}" in ov_res.stdout
    assert f"SKIP overlay publish: qa-extra@{qa_ver} already published." in ov_res.stdout
    assert f"DRY-RUN project skill attach: {rules_uri}" in ov_res.stdout
    assert f"DRY-RUN project skill remove: {stale_uri} (stale-1" in ov_res.stdout
    assert "DRY-RUN template sync [update]: sw-coordinator" in ov_res.stdout
    assert "DRY-RUN template sync [create]: sw-developer" in ov_res.stdout
    assert f"DRY-RUN ROLE-SCOPED OVERLAY SKILLS: sw-qa-tester <- [\"{qa_uri}\"]" in ov_res.stdout
    assert "SKIP template (disabled in roster): sw-security-auditor" in ov_res.stdout
    assert "OVERLAY SYNC DRY-RUN COMPLETE (skills_checked=2, no changes applied)." in ov_res.stdout
    assert not missing_bkp.exists()
    assert not fresh_xdg.exists()
    assert state_file.read_text(encoding="utf-8") == state_before

    invoked = log_file.read_text(encoding="utf-8").splitlines()
    assert invoked, "Expected read-only scion calls during overlay-sync --dry-run"
    mutating_tokens = {"publish", "add", "remove", "sync", "set", "create", "delete", "enable", "start", "provision", "verify"}
    for cmd_line in invoked:
        tokens = set(cmd_line.split())
        assert tokens.isdisjoint(mutating_tokens), f"Mutating scion call during dry-run: {cmd_line}"
