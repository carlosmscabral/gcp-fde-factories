"""Regression tests for Fix 2: shared-Hub template limits, orchestrator exemption, and legacy clamp unset.

Verifies H2 (single renderer across apply, overlay-sync, and rollback), M-F2-a (existing_hub
true -> false -> true), M-F2-b (fail-closed unset and compare-and-unset), M-F2-c (all hub_role=full
orchestrators exempt across every pack), and M-F2-e (plan and post-hub doctor parity).
"""
from __future__ import annotations

import json
import os
import pathlib
import stat
import subprocess
import sys
from typing import Any

import pytest
import yaml

from scripts.lib.doctor import check_shared_hub_project_limit_clamps
from scripts.lib.release_kit import build_release_kit
from tests.helpers.paths import REPO_ROOT

BOOTSTRAP_SH = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "bootstrap-hub-project.sh"
PINNED_AGY = "us-central1-docker.pkg.dev/demo-hub/factory-images/generic-antigravity@sha256:" + ("a" * 64)


def _write_stateful_limit_scion(
    bin_dir: pathlib.Path,
    state_file: pathlib.Path,
    log_file: pathlib.Path,
    captured_tpl_dir: pathlib.Path,
) -> None:
    """Writes a portable stateful fake scion CLI tracking synced templates and project settings."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    captured_tpl_dir.mkdir(parents=True, exist_ok=True)
    helper_py = bin_dir / "fake_scion_impl.py"
    helper_py.write_text(
        """
import json, pathlib, shutil, sys

state_path = pathlib.Path(sys.argv[1])
log_path = pathlib.Path(sys.argv[2])
tpl_out = pathlib.Path(sys.argv[3])
args = sys.argv[4:]

with log_path.open("a", encoding="utf-8") as fh:
    fh.write(" ".join(args) + "\\n")

state = json.loads(state_path.read_text(encoding="utf-8"))
joined = " ".join(args)

if args[:1] == ["version"]:
    print("scion v0.5.0 (commit stub)")
    raise SystemExit(0)
if args[:2] == ["help", "start"]:
    print("  --never-suspend  Keep agent awake")
    raise SystemExit(0)
if "hub status" in joined:
    print("Hub Status: healthy")
    raise SystemExit(0)
if "hub experiments list" in joined:
    print(json.dumps([{"name": "lifecycle.never_suspend", "enabled": True}]))
    raise SystemExit(0)
if "project settings get" in joined:
    if state.get("fail_settings_get"):
        print("Error: unauthorized project settings get", file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(state.get("project_settings", {})))
    raise SystemExit(0)
if "project settings set" in joined:
    if state.get("fail_settings_set"):
        print("Error: forbidden project settings set", file=sys.stderr)
        raise SystemExit(1)
    if state.get("fail_unmeasured_412") and "usageUnmeasuredPolicy" in args:
        print("Error: Runtime Brokers are not enabled on this Hub (experiment tokenomics.token_budgets is off) (experiment_disabled, HTTP 412)", file=sys.stderr)
        raise SystemExit(1)
    if state.get("fail_unmeasured_403") and "usageUnmeasuredPolicy" in args:
        print("Error: permission denied for tokenomics.token_budgets (HTTP 403)", file=sys.stderr)
        raise SystemExit(1)
    ps = dict(state.get("project_settings", {}))
    set_map = {
        "default_harness_config": "defaultHarnessConfig",
        "default_max_duration": "defaultMaxDuration",
        "default_max_turns": "defaultMaxTurns",
        "default_max_model_calls": "defaultMaxModelCalls",
        "usageUnmeasuredPolicy": "usageUnmeasuredPolicy",
        "usage_unmeasured_policy": "usageUnmeasuredPolicy",
    }
    pos = []
    i = args.index("set") + 1
    while i < len(args):
        tok = args[i]
        if tok in ("--project", "--hub"):
            i += 2
            continue
        if tok.startswith("--"):
            i += 1
            continue
        pos.append(tok)
        i += 1
    for j in range(0, len(pos) - 1, 2):
        k, v = pos[j], pos[j + 1]
        canon = set_map.get(k, k)
        if canon in ("defaultMaxTurns", "defaultMaxModelCalls") and v.isdigit():
            ps[canon] = int(v)
        else:
            ps[canon] = v
    state["project_settings"] = ps
    state_path.write_text(json.dumps(state), encoding="utf-8")
    raise SystemExit(0)
if "project settings unset" in joined:
    if state.get("fail_settings_unset"):
        print("Error: forbidden project settings unset", file=sys.stderr)
        raise SystemExit(1)
    if state.get("fail_unmeasured_412") and "usageUnmeasuredPolicy" in args:
        print("Error: experiment tokenomics.token_budgets is off (experiment_disabled, HTTP 412)", file=sys.stderr)
        raise SystemExit(1)
    if state.get("fail_unmeasured_403") and "usageUnmeasuredPolicy" in args:
        print("Error: permission denied for tokenomics.token_budgets (HTTP 403)", file=sys.stderr)
        raise SystemExit(1)
    ps = dict(state.get("project_settings", {}))
    key_map = {
        "default_harness_config": ("defaultHarnessConfig", "default_harness_config"),
        "default_max_duration": ("defaultMaxDuration", "default_max_duration"),
        "default_max_turns": ("defaultMaxTurns", "default_max_turns"),
        "default_max_model_calls": ("defaultMaxModelCalls", "default_max_model_calls"),
        "usageUnmeasuredPolicy": ("usageUnmeasuredPolicy", "usage_unmeasured_policy"),
        "usage_unmeasured_policy": ("usageUnmeasuredPolicy", "usage_unmeasured_policy"),
    }
    for tok in args:
        for alias in key_map.get(tok, ()):
            ps.pop(alias, None)
    state["project_settings"] = ps
    state_path.write_text(json.dumps(state), encoding="utf-8")
    raise SystemExit(0)
if args[:2] == ["templates", "sync"]:
    src_dir = pathlib.Path(args[2])
    name_idx = args.index("--name") + 1
    tname = args[name_idx]
    dst = tpl_out / tname
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src_dir, dst)
    raise SystemExit(0)
if args[:2] == ["templates", "pull"]:
    tname = args[2]
    to_idx = args.index("--to") + 1
    dst = pathlib.Path(args[to_idx])
    src = tpl_out / tname
    if src.is_dir():
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        raise SystemExit(0)
    raise SystemExit(1)
if "--format json list" in joined:
    print(json.dumps(state.get("agents", [])))
    raise SystemExit(0)
if "project skills list" in joined or "schedule list" in joined or "service-accounts list" in joined:
    print("[]")
    raise SystemExit(0)
if "skills resolve" in joined:
    raise SystemExit(0)
raise SystemExit(0)
""",
        encoding="utf-8",
    )
    stub = bin_dir / "scion"
    stub.write_text(
        f'#!/usr/bin/env bash\nexec "{sys.executable}" "{helper_py}" "{state_file}" "{log_file}" "{captured_tpl_dir}" "$@"\n',
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)


@pytest.mark.regression("DOGFOOD-FIX2")
@pytest.mark.parametrize(("pack", "prefix"), [("generic", "sw"), ("adk", "adk"), ("gecx", "gecx")])
def test_m_f2_c_every_pack_exempts_all_full_role_orchestrators(
    tmp_path: pathlib.Path,
    pack: str,
    prefix: str,
) -> None:
    """Locks M-F2-c: coordinator and eng-manager (all hub_role=full templates) receive 0s/400/800 in every pack."""
    kit_dir = tmp_path / f"{pack}-kit"
    manifest = build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / pack, kit_dir)
    full_roles = [t["name"] for t in manifest["templates"] if t["hub_role"] == "full"]
    assert f"{prefix}-coordinator" in full_roles
    assert f"{prefix}-eng-manager" in full_roles

    for tpl_meta in manifest["templates"]:
        tname = tpl_meta["name"]
        cfg = yaml.safe_load((kit_dir / "templates" / tname / "scion-agent.yaml").read_text(encoding="utf-8"))
        if tpl_meta["hub_role"] == "full":
            assert cfg["max_duration"] == "0s"
            assert cfg["max_turns"] == 400
            assert cfg["max_model_calls"] == 800
        else:
            assert "max_duration" not in cfg
            assert "max_turns" not in cfg
            assert "max_model_calls" not in cfg


@pytest.mark.regression("DOGFOOD-FIX2")
def test_h2_m_f2_multi_cycle_apply_overlay_sync_rollback_and_existing_hub_flip(tmp_path: pathlib.Path) -> None:
    """Locks H2, M-F2-a/b/e, and LOW-F2-d across apply -> overlay-sync -> flip -> rollback cycles."""
    kit_dir = tmp_path / "generic-kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / "generic", kit_dir)

    repo = tmp_path / "shared-app"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".scion").mkdir(parents=True)
    proj_uuid = "550e8400-e29b-41d4-a716-446655440011"
    (repo / ".scion" / "settings.yaml").write_text(
        yaml.safe_dump({"schema_version": "1", "hub": {"linked": True, "endpoint": "http://127.0.0.1:18080", "project_id": proj_uuid}}),
        encoding="utf-8",
    )
    ov_dir = repo / "skills" / "qa-extra"
    ov_dir.mkdir(parents=True)
    (ov_dir / "SKILL.md").write_text("---\nname: qa-extra\ndescription: QA rules.\n---\n# QA\n", encoding="utf-8")

    def _write_factory_yaml(*, existing_hub: bool, ov_roles: list[str], dur: str = "45m", turns: int = 35, calls: int = 90) -> None:
        cfg: dict[str, Any] = {
            "schema_version": "2",
            "slug": "shared-app",
            "pack": "generic",
            "pack_version": "0.12.0",
            "confirmed_by": "Ana Silva",
            "existing_hub": existing_hub,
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
            "roster": {
                "preset": "full",
                "enabled_roles": ["coordinator", "eng-manager", "developer", "qa-tester"],
                "disabled_roles": ["architect", "investigator", "doc-writer", "researcher", "release-notes", "web-builder"],
                "reviewer_replicas": 1,
            },
            "limits": {
                "default_max_duration": dur,
                "default_max_turns": turns,
                "default_max_model_calls": calls,
                "auto_suspend_idle": True,
            },
            "overlay_skills": [{"dir": "skills/qa-extra", "version": "1.0.0", "roles": ov_roles}],
            "kaizen": {"enabled": False, "coordinator_agent": "sw-coordinator"},
        }
        (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    _write_factory_yaml(existing_hub=True, ov_roles=["qa-tester"])

    state_file = tmp_path / "hub_state.json"
    log_file = tmp_path / "scion.log"
    captured_tpls = tmp_path / "captured-tpls"
    state_file.write_text(
        json.dumps({
            # Simulate Go duration normalization (45m0s == 45m), matching turns (35), and hand-set operator override (999 != 90).
            "project_settings": {
                "defaultMaxDuration": "45m0s",
                "defaultMaxTurns": 35,
                "defaultMaxModelCalls": 999,
            },
            "fail_settings_get": False,
            "fail_settings_unset": False,
        }),
        encoding="utf-8",
    )
    bin_dir = tmp_path / "bin"
    _write_stateful_limit_scion(bin_dir, state_file, log_file, captured_tpls)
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

    # 0. Plan shows effective limits and exempt hub_role=full orchestrators (M-F2-e).
    r_plan = subprocess.run(
        [
            str(BOOTSTRAP_SH), "plan", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo), "--harness-image-antigravity", PINNED_AGY,
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_plan.returncode == 0, r_plan.stdout + r_plan.stderr
    assert "sw-coordinator [max_duration=0s max_turns=400 max_model_calls=800 (exempt: hub_role=full)]" in r_plan.stdout
    assert "sw-eng-manager [max_duration=0s max_turns=400 max_model_calls=800 (exempt: hub_role=full)]" in r_plan.stdout
    assert "sw-developer [max_duration=45m max_turns=35 max_model_calls=90 (template-stamped)]" in r_plan.stdout

    # 1. Cycle 1 (R2-H1): apply on existing_hub=true unsets ALL present defaultMax* clamps by default
    # (even when live values differ from factory.yaml after operator limit tuning!) and prints audit notes.
    r_apply = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo), "--harness-image-antigravity", PINNED_AGY,
            "--allow-unpushed-factory", "--no-start-coordinator", "--backup-dir", str(tmp_path / "bkp1"),
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_apply.returncode == 0, r_apply.stdout + r_apply.stderr
    assert "NOTE: Clearing legacy project clamp default_max_model_calls=999" in r_apply.stdout
    after_ps = json.loads(state_file.read_text(encoding="utf-8"))["project_settings"]
    assert after_ps == {}

    for worker in ("sw-developer", "sw-qa-tester"):
        wcfg = yaml.safe_load((captured_tpls / worker / "scion-agent.yaml").read_text(encoding="utf-8"))
        assert (wcfg["max_duration"], wcfg["max_turns"], wcfg["max_model_calls"]) == ("45m", 35, 90)
    for orch in ("sw-coordinator", "sw-eng-manager"):
        ocfg = yaml.safe_load((captured_tpls / orch / "scion-agent.yaml").read_text(encoding="utf-8"))
        assert (ocfg["max_duration"], ocfg["max_turns"], ocfg["max_model_calls"]) == ("0s", 400, 800)
    qa_uris_1 = [s["uri"] for s in yaml.safe_load((captured_tpls / "sw-qa-tester" / "scion-agent.yaml").read_text(encoding="utf-8"))["skills"]]
    assert any("qa-extra@1.0.0-c" in u for u in qa_uris_1)

    # 1b. Cycle 1b (R2-H1 opt-in preservation): --preserve-project-limit-clamps preserves active clamps,
    # refuses to start Coordinator when --start-coordinator is active, and succeeds with --no-start-coordinator.
    st = json.loads(state_file.read_text(encoding="utf-8"))
    st["project_settings"] = {"defaultMaxDuration": "2h", "defaultMaxTurns": 60, "defaultMaxModelCalls": 150}
    state_file.write_text(json.dumps(st), encoding="utf-8")
    r_pres_block = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo), "--harness-image-antigravity", PINNED_AGY,
            "--allow-unpushed-factory", "--preserve-project-limit-clamps", "--start-coordinator",
            "--backup-dir", str(tmp_path / "bkp1b"),
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_pres_block.returncode != 0
    assert "Refusing to start Coordinator while --preserve-project-limit-clamps" in r_pres_block.stderr
    assert json.loads(state_file.read_text(encoding="utf-8"))["project_settings"]["defaultMaxTurns"] == 60

    r_pres_nostart = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo), "--harness-image-antigravity", PINNED_AGY,
            "--allow-unpushed-factory", "--preserve-project-limit-clamps", "--no-start-coordinator",
            "--backup-dir", str(tmp_path / "bkp1c"),
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_pres_nostart.returncode == 0, r_pres_nostart.stdout + r_pres_nostart.stderr
    assert json.loads(state_file.read_text(encoding="utf-8"))["project_settings"]["defaultMaxTurns"] == 60

    # Clear back via default apply (live 2h/60/150 vs factory.yaml 45m/35/90 -> all 3 unset cleanly!).
    r_clear_all = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo), "--harness-image-antigravity", PINNED_AGY,
            "--allow-unpushed-factory", "--no-start-coordinator", "--backup-dir", str(tmp_path / "bkp1d"),
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_clear_all.returncode == 0, r_clear_all.stdout + r_clear_all.stderr
    assert json.loads(state_file.read_text(encoding="utf-8"))["project_settings"] == {}

    # 2. Cycle 2 (standalone overlay-sync): roles: [qa-tester] -> [] clears stale role URI AND keeps stamped worker limits (H2).
    _write_factory_yaml(existing_hub=True, ov_roles=[])
    r_ov = subprocess.run(
        [str(BOOTSTRAP_SH), "overlay-sync", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080", "--repo", str(repo)],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_ov.returncode == 0, r_ov.stdout + r_ov.stderr
    qa_cfg_2 = yaml.safe_load((captured_tpls / "sw-qa-tester" / "scion-agent.yaml").read_text(encoding="utf-8"))
    assert not any("qa-extra" in s["uri"] for s in qa_cfg_2["skills"])
    assert (qa_cfg_2["max_duration"], qa_cfg_2["max_turns"], qa_cfg_2["max_model_calls"]) == ("45m", 35, 90)

    # 3. Cycle 3 (rollback of pre-fix unstamped backup): re-stamps workers, keeps eng-manager exempt (H2).
    prefx_bkp = tmp_path / "prefx-bkp"
    (prefx_bkp / "templates" / "sw-developer").mkdir(parents=True)
    (prefx_bkp / "templates" / "sw-developer" / "scion-agent.yaml").write_text("schema_version: '1'\ndescription: dev\nskills: []\n", encoding="utf-8")
    (prefx_bkp / "templates" / "sw-eng-manager").mkdir(parents=True)
    (prefx_bkp / "templates" / "sw-eng-manager" / "scion-agent.yaml").write_text("schema_version: '1'\ndescription: em\nskills: []\n", encoding="utf-8")
    (prefx_bkp / "backup-manifest.json").write_text(json.dumps({"project_id": proj_uuid, "existing_hub": True}), encoding="utf-8")

    # Without --repo and without limits in backup-manifest, shared-Hub rollback fails closed (H2).
    r_rb_fail = subprocess.run(
        [str(BOOTSTRAP_SH), "rollback", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080", "--backup-dir", str(prefx_bkp)],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_rb_fail.returncode != 0
    assert "Shared-Hub rollback requires worker limits" in r_rb_fail.stderr

    # With --repo, rollback re-stamps sw-developer and leaves sw-eng-manager exempt.
    r_rb_ok = subprocess.run(
        [str(BOOTSTRAP_SH), "rollback", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080", "--repo", str(repo), "--backup-dir", str(prefx_bkp)],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_rb_ok.returncode == 0, r_rb_ok.stdout + r_rb_ok.stderr
    dev_rb = yaml.safe_load((captured_tpls / "sw-developer" / "scion-agent.yaml").read_text(encoding="utf-8"))
    em_rb = yaml.safe_load((captured_tpls / "sw-eng-manager" / "scion-agent.yaml").read_text(encoding="utf-8"))
    assert (dev_rb["max_duration"], dev_rb["max_turns"], dev_rb["max_model_calls"]) == ("45m", 35, 90)
    assert "max_turns" not in em_rb  # Pre-fix eng-manager backup stays exempt from worker stamping!

    # 4. Cycle 4 (M-F2-a): existing_hub true -> false still clears legacy matching project defaultMax* clamps.
    _write_factory_yaml(existing_hub=False, ov_roles=[])
    st = json.loads(state_file.read_text(encoding="utf-8"))
    st["project_settings"] = {"defaultMaxDuration": "45m", "defaultMaxTurns": 35, "defaultMaxModelCalls": 90}
    state_file.write_text(json.dumps(st), encoding="utf-8")
    r_flip = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo), "--harness-image-antigravity", PINNED_AGY,
            "--allow-unpushed-factory", "--no-start-coordinator", "--backup-dir", str(tmp_path / "bkp2"),
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_flip.returncode == 0, r_flip.stdout + r_flip.stderr
    assert json.loads(state_file.read_text(encoding="utf-8"))["project_settings"] == {}

    # 5. Cycle 5 (M-F2-b): unset failure fails closed even with --allow-missing-project-limits.
    _write_factory_yaml(existing_hub=True, ov_roles=[])
    st = json.loads(state_file.read_text(encoding="utf-8"))
    st["project_settings"] = {"defaultMaxTurns": 35}
    st["fail_settings_unset"] = True
    state_file.write_text(json.dumps(st), encoding="utf-8")
    r_unset_fail = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo), "--harness-image-antigravity", PINNED_AGY,
            "--allow-unpushed-factory", "--no-start-coordinator", "--allow-missing-project-limits",
            "--backup-dir", str(tmp_path / "bkp3"),
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_unset_fail.returncode != 0
    assert "Failed to unset legacy project limit clamp" in r_unset_fail.stderr


    # 6. Cycle 6 (R3-M1): existing stopped Coordinator when legacy clamps are cleared prints `scion reincarnate`
    # (never `scion resume`), because creation-time InlineConfig persists across resume in Scion v0.4.0.
    st = json.loads(state_file.read_text(encoding="utf-8"))
    st["fail_settings_unset"] = False
    st["project_settings"] = {"defaultMaxDuration": "2h", "defaultMaxTurns": 60, "defaultMaxModelCalls": 150}
    st["agents"] = [{"name": "sw-coordinator", "slug": "sw-coordinator", "projectId": proj_uuid, "phase": "stopped"}]
    state_file.write_text(json.dumps(st), encoding="utf-8")
    r_reinc = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo), "--harness-image-antigravity", PINNED_AGY,
            "--allow-unpushed-factory", "--start-coordinator", "--backup-dir", str(tmp_path / "bkp6"),
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_reinc.returncode == 0, r_reinc.stdout + r_reinc.stderr
    assert "scion reincarnate sw-coordinator --dry-run" in r_reinc.stdout
    assert "scion reincarnate sw-coordinator" in r_reinc.stdout
    assert "scion resume" not in r_reinc.stdout

    # When no clamps were cleared on a subsequent apply, stopped Coordinator falls back to normal `scion resume`.
    r_res = subprocess.run(
        [
            str(BOOTSTRAP_SH), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080",
            "--repo", str(repo), "--harness-image-antigravity", PINNED_AGY,
            "--allow-unpushed-factory", "--start-coordinator", "--backup-dir", str(tmp_path / "bkp7"),
        ],
        env=env, text=True, capture_output=True, check=False,
    )
    assert r_res.returncode == 0, r_res.stdout + r_res.stderr
    assert "scion resume sw-coordinator" in r_res.stdout


@pytest.mark.regression("DOGFOOD-FIX2")
def test_m_f2_e_doctor_post_hub_detects_stale_shared_hub_project_limit_clamps() -> None:
    """Locks M-F2-e, R2-L4, and R3-L1: doctor post-hub fails on clamps, warns on 0/0s Unlimited, passes when unset."""
    for existing in (True, False):
        profile = {"slug": "demo-shared", "existing_hub": existing}

        clamped = check_shared_hub_project_limit_clamps(
            "scion",
            "https://hub.example.test",
            profile=profile,
            run_fn=lambda _cmd: (0, json.dumps({"defaultMaxTurns": 20, "revision": 2}), ""),
        )
        assert len(clamped) == 1 and clamped[0]["status"] == "fail"
        assert "default_max_turns=20" in clamped[0]["detail"]

        unlimited = check_shared_hub_project_limit_clamps(
            "scion",
            "https://hub.example.test",
            profile=profile,
            run_fn=lambda _cmd: (0, json.dumps({"defaultMaxTurns": 0, "defaultMaxDuration": "0s", "revision": 2}), ""),
        )
        assert len(unlimited) == 1 and unlimited[0]["status"] == "warn"
        assert "default_max_turns=0" in unlimited[0]["detail"]

        clean = check_shared_hub_project_limit_clamps(
            "scion",
            "https://hub.example.test",
            profile=profile,
            run_fn=lambda _cmd: (0, json.dumps({"revision": 3}), ""),
        )
        assert len(clean) == 1 and clean[0]["status"] == "pass"


@pytest.mark.regression("A-12")
def test_render_cfg_shell_env_resolves_prefixed_coordinator_routing_and_defaults() -> None:
    """Normalizes prefixed coordinator keys while preserving literal coordinator precedence and --defaults."""
    import importlib.util
    import subprocess
    import sys

    from tests.helpers.paths import REPO_ROOT

    script_path = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py"
    spec = importlib.util.spec_from_file_location("parse_hub_project_a12", script_path)
    assert spec is not None and spec.loader is not None
    parser = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parser)

    keys = ["CFG_COORD_HARNESS", "CFG_COORD_MODEL", "CFG_COORD_THINKING"]
    sw_env = parser.render_cfg_shell_env(
        {"pack": "generic", "model_routing": {"sw-coordinator": {"harness": "claude-vertex", "model": "tier-a", "thinking_level": "high"}}},
        pack_prefix="sw",
        keys=keys,
    )
    assert "CFG_COORD_HARNESS=claude-vertex" in sw_env and "CFG_COORD_MODEL=tier-a" in sw_env and "CFG_COORD_THINKING=high" in sw_env

    adk_env = parser.render_cfg_shell_env(
        {"pack": "adk", "model_routing": {"adk-coordinator": {"harness": "antigravity-vertex", "model": "tier-b"}}},
        pack_prefix="adk",
        keys=keys,
    )
    assert "CFG_COORD_MODEL=tier-b" in adk_env

    both_env = parser.render_cfg_shell_env(
        {
            "pack": "generic",
            "model_routing": {
                "coordinator": {"harness": "antigravity-vertex", "model": "literal-wins"},
                "sw-coordinator": {"harness": "claude-vertex", "model": "prefixed-loses"},
            },
        },
        pack_prefix="sw",
        keys=keys,
    )
    assert "CFG_COORD_MODEL=literal-wins" in both_env

    proc = subprocess.run([sys.executable, str(script_path), "--defaults"], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["schema_version"] == "2"


@pytest.mark.regression("Q11-N6")
def test_q11_n6_backup_and_rollback_restore_managed_project_settings(tmp_path: pathlib.Path) -> None:
    """Locks Q11-N6: backup snapshots project settings and rollback restores only Stage 03-managed keys."""
    kit_dir = tmp_path / "generic-kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / "generic", kit_dir)

    proj_uuid = "550e8400-e29b-41d4-a716-446655440099"
    state_file = tmp_path / "hub_state.json"
    log_file = tmp_path / "scion.log"
    captured_tpls = tmp_path / "captured-tpls"
    seed_tpl = captured_tpls / "sw-developer"
    seed_tpl.mkdir(parents=True)
    (seed_tpl / "scion-agent.yaml").write_text("schema_version: '1'\ndescription: dev\n", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    _write_stateful_limit_scion(bin_dir, state_file, log_file, captured_tpls)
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

    def _run_bs(*bs_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(BOOTSTRAP_SH), *bs_args, "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080"],
            env=env, capture_output=True, text=True, check=False,
        )

    # 1. Backup records managed and unmanaged project settings; rollback unsets a mutated defaultMaxTurns=42
    # while leaving equivalent Go durations (2h vs 2h0m0s) and unrelated defaultResources untouched.
    state_file.write_text(json.dumps({
        "project_settings": {
            "defaultHarnessConfig": "sw-orig",
            "defaultMaxDuration": "2h",
            "defaultMaxModelCalls": 0,
            "usageUnmeasuredPolicy": "allow",
            "defaultResources": {"limits": {"cpu": "4"}},
        },
        "fail_settings_get": False,
        "fail_settings_set": False,
        "fail_settings_unset": False,
    }), encoding="utf-8")
    bkp1 = tmp_path / "bkp-1"
    r_bkp = _run_bs("backup", "--project", proj_uuid, "--backup-dir", str(bkp1))
    assert r_bkp.returncode == 0, r_bkp.stderr
    assert (bkp1 / "project_settings.json").is_file()
    manifest1 = json.loads((bkp1 / "backup-manifest.json").read_text(encoding="utf-8"))
    assert manifest1["project_settings_saved"] is True

    state_file.write_text(json.dumps({
        "project_settings": {
            "defaultHarnessConfig": "sw-mutated",
            "defaultMaxDuration": "2h0m0s",
            "defaultMaxTurns": 42,
            "defaultMaxModelCalls": 99,
            "usageUnmeasuredPolicy": "deny",
            "defaultResources": {"limits": {"cpu": "8"}},
        },
        "fail_settings_get": False,
        "fail_settings_set": False,
        "fail_settings_unset": False,
    }), encoding="utf-8")
    log_file.write_text("", encoding="utf-8")
    r_rb = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(bkp1))
    assert r_rb.returncode == 0, r_rb.stderr
    assert "settings_restored=4" in r_rb.stdout
    assert "Restored pre-backup project limit clamp default_max_model_calls=0" in r_rb.stderr
    restored_ps = json.loads(state_file.read_text(encoding="utf-8"))["project_settings"]
    assert restored_ps["defaultHarnessConfig"] == "sw-orig"
    assert restored_ps["defaultMaxModelCalls"] == 0
    assert restored_ps["usageUnmeasuredPolicy"] == "allow"
    assert "defaultMaxTurns" not in restored_ps
    assert restored_ps["defaultMaxDuration"] == "2h0m0s"
    assert restored_ps["defaultResources"] == {"limits": {"cpu": "8"}}

    # 2. Legacy backup without project_settings.json restores templates with a warning.
    legacy_bkp = tmp_path / "bkp-legacy"
    (legacy_bkp / "templates" / "sw-developer").mkdir(parents=True)
    (legacy_bkp / "templates" / "sw-developer" / "scion-agent.yaml").write_text("schema_version: '1'\n", encoding="utf-8")
    (legacy_bkp / "backup-manifest.json").write_text(json.dumps({"project_id": proj_uuid, "existing_hub": False}), encoding="utf-8")
    r_leg = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(legacy_bkp))
    assert r_leg.returncode == 0, r_leg.stderr
    assert "Backup lacks project_settings.json" in r_leg.stderr
    assert "settings_restored=skipped" in r_leg.stdout

    # 3. Missing file when manifest claims saved, symlinked file, and unsafe value all fail closed.
    missing_bkp = tmp_path / "bkp-missing"
    (missing_bkp / "templates" / "sw-developer").mkdir(parents=True)
    (missing_bkp / "backup-manifest.json").write_text(json.dumps({"project_id": proj_uuid, "existing_hub": False, "project_settings_saved": True}), encoding="utf-8")
    log_file.write_text("", encoding="utf-8")
    r_miss = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(missing_bkp))
    assert r_miss.returncode != 0
    assert "templates sync" not in log_file.read_text(encoding="utf-8")

    sym_bkp = tmp_path / "bkp-sym"
    (sym_bkp / "templates" / "sw-developer").mkdir(parents=True)
    (sym_bkp / "backup-manifest.json").write_text(json.dumps({"project_id": proj_uuid, "existing_hub": False}), encoding="utf-8")
    (sym_bkp / "project_settings.json").symlink_to(bkp1 / "project_settings.json")
    log_file.write_text("", encoding="utf-8")
    r_sym = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(sym_bkp))
    assert r_sym.returncode != 0
    assert "symlinked" in r_sym.stderr
    assert "templates sync" not in log_file.read_text(encoding="utf-8")

    bad_bkp = tmp_path / "bkp-bad"
    (bad_bkp / "templates" / "sw-developer").mkdir(parents=True)
    (bad_bkp / "templates" / "sw-developer" / "scion-agent.yaml").write_text("schema_version: '1'\n", encoding="utf-8")
    (bad_bkp / "backup-manifest.json").write_text(json.dumps({"project_id": proj_uuid, "existing_hub": False, "project_settings_saved": True}), encoding="utf-8")
    (bad_bkp / "project_settings.json").write_text(json.dumps({"defaultHarnessConfig": "--inject"}), encoding="utf-8")
    log_file.write_text("", encoding="utf-8")
    r_bad = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(bad_bkp))
    assert r_bad.returncode != 0
    assert "leading hyphen" in r_bad.stderr
    assert "templates sync" not in log_file.read_text(encoding="utf-8")

    # 4. Backup records explicit --project UUID without --repo, blocking cross-project rollback and unverified slugs (F3/GPT#1).
    assert manifest1["project_id"] == proj_uuid
    assert stat.S_IMODE((bkp1 / "project_settings.json").stat().st_mode) == 0o600
    other_uuid = "550e8400-e29b-41d4-a716-446655440088"
    r_cross = _run_bs("rollback", "--project", other_uuid, "--backup-dir", str(bkp1))
    assert r_cross.returncode != 0
    assert "conflicts with target project" in r_cross.stderr

    r_slug = _run_bs("rollback", "--project", "some-slug", "--backup-dir", str(bkp1))
    assert r_slug.returncode != 0
    assert "cannot verify target project UUID" in r_slug.stderr

    # Backup with unresolved slug (no API auth) skips project_settings.json snapshot rather than creating an unverified one.
    bkp_noid = tmp_path / "bkp-noid"
    r_noid = _run_bs("backup", "--project", "some-slug", "--backup-dir", str(bkp_noid))
    assert r_noid.returncode == 0, r_noid.stderr
    assert not (bkp_noid / "project_settings.json").exists()
    assert json.loads((bkp_noid / "backup-manifest.json").read_text(encoding="utf-8"))["project_settings_saved"] is False

    # 5. Re-running backup into the same dir when get fails wipes stale project_settings.json, and rollback ignores
    # stale files when project_settings_saved is false, and rejects corrupt or symlinked manifests (F1/GPT#2).
    state_file.write_text(json.dumps({"project_settings": {"defaultMaxTurns": 77}, "fail_settings_get": True}), encoding="utf-8")
    r_bkp_fail = _run_bs("backup", "--project", proj_uuid, "--backup-dir", str(bkp1))
    assert r_bkp_fail.returncode == 0, r_bkp_fail.stderr
    assert not (bkp1 / "project_settings.json").exists()
    assert json.loads((bkp1 / "backup-manifest.json").read_text(encoding="utf-8"))["project_settings_saved"] is False

    (bkp1 / "project_settings.json").write_text(json.dumps({"defaultMaxTurns": 11}), encoding="utf-8")
    state_file.write_text(json.dumps({"project_settings": {"defaultMaxTurns": 77}}), encoding="utf-8")
    r_stale = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(bkp1))
    assert r_stale.returncode == 0, r_stale.stderr
    assert "Ignoring unrecorded or stale project_settings.json" in r_stale.stderr
    assert json.loads(state_file.read_text(encoding="utf-8"))["project_settings"]["defaultMaxTurns"] == 77

    corrupt_bkp = tmp_path / "bkp-corrupt-mf"
    (corrupt_bkp / "templates" / "sw-developer").mkdir(parents=True)
    (corrupt_bkp / "backup-manifest.json").write_text("{broken", encoding="utf-8")
    r_corrupt = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(corrupt_bkp))
    assert r_corrupt.returncode != 0
    assert "corrupt" in r_corrupt.stderr

    # 6. Backup refuses pre-existing symlinks without mutating their target (F7/GPT#3).
    victim = tmp_path / "victim.txt"
    victim.write_text("keep-me", encoding="utf-8")
    sym_dir = tmp_path / "bkp-sym-out"
    sym_dir.mkdir()
    (sym_dir / "project_settings.json").symlink_to(victim)
    r_sym_bkp = _run_bs("backup", "--project", proj_uuid, "--backup-dir", str(sym_dir))
    assert r_sym_bkp.returncode != 0
    assert victim.read_text(encoding="utf-8") == "keep-me"

    # 7. When tokenomics.token_budgets is disabled (HTTP 412), usageUnmeasuredPolicy warns and core keys still restore (F2).
    bkp_412 = tmp_path / "bkp-412"
    state_file.write_text(json.dumps({
        "project_settings": {"defaultHarnessConfig": "sw-orig", "defaultMaxTurns": 5, "usageUnmeasuredPolicy": "deny"},
    }), encoding="utf-8")
    assert _run_bs("backup", "--project", proj_uuid, "--backup-dir", str(bkp_412)).returncode == 0
    state_file.write_text(json.dumps({
        "project_settings": {"defaultHarnessConfig": "sw-mut", "defaultMaxTurns": 6},
        "fail_unmeasured_412": True,
    }), encoding="utf-8")
    r_412 = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(bkp_412))
    assert r_412.returncode == 0, r_412.stderr
    assert "Skipped restoring usageUnmeasuredPolicy" in r_412.stderr
    assert "settings_restored=2" in r_412.stdout
    ps_412 = json.loads(state_file.read_text(encoding="utf-8"))["project_settings"]
    assert ps_412["defaultHarnessConfig"] == "sw-orig" and ps_412["defaultMaxTurns"] == 5

    # 8. Set failure logs only key names (not raw values) and names the completed template phase (GPT#7).
    state_file.write_text(json.dumps({
        "project_settings": {"defaultHarnessConfig": "sw-other", "defaultMaxTurns": 5, "usageUnmeasuredPolicy": "deny"},
        "fail_settings_set": True,
    }), encoding="utf-8")
    r_sf = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(bkp_412))
    assert r_sf.returncode != 0
    assert "default_harness_config" in r_sf.stderr
    assert "sw-orig" not in r_sf.stderr
    assert "templates restored=1" in r_sf.stderr

    # 9. Noisy stderr from FDE_PYTHON does not corrupt the restore plan, and live get failure aborts before sync (F4/F6).
    noisy_py = bin_dir / "noisy_py"
    noisy_py.write_text(f'#!/usr/bin/env bash\necho "warning: interpreter notice" >&2\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    noisy_py.chmod(noisy_py.stat().st_mode | stat.S_IXUSR)
    state_file.write_text(json.dumps({
        "project_settings": {"defaultHarnessConfig": "sw-other", "defaultMaxTurns": 5, "usageUnmeasuredPolicy": "deny"},
    }), encoding="utf-8")
    noisy_env = {**env, "FDE_PYTHON": str(noisy_py)}
    r_noisy = subprocess.run(
        [str(BOOTSTRAP_SH), "rollback", "--project", proj_uuid, "--backup-dir", str(bkp_412), "--kit", str(kit_dir), "--hub", "http://127.0.0.1:18080"],
        env=noisy_env, capture_output=True, text=True, check=False,
    )
    assert r_noisy.returncode == 0, r_noisy.stderr
    assert "settings_restored=1" in r_noisy.stdout
    assert json.loads(state_file.read_text(encoding="utf-8"))["project_settings"]["defaultHarnessConfig"] == "sw-orig"

    state_file.write_text(json.dumps({"project_settings": {}, "fail_settings_get": True}), encoding="utf-8")
    log_file.write_text("", encoding="utf-8")
    r_gf = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(bkp_412))
    assert r_gf.returncode != 0
    assert "templates sync" not in log_file.read_text(encoding="utf-8")

    # 10. Planner rejects invalid wrappers, unknown envelopes, wrong scalar types, backslashes, whitespace-only, bad policy, and conflicting aliases.
    import importlib.util

    spec = importlib.util.spec_from_file_location("parse_hub_project_q11n6", REPO_ROOT / "deploy/03-hub-bootstrap/parse_hub_project.py")
    assert spec is not None and spec.loader is not None
    php = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(php)
    for bad_payload in (
        {"settings": []},
        {"settings": None},
        {"error": "x"},
        {"defaultMaxDuration": 1.5},
        {"defaultMaxTurns": "   "},
        {"usageUnmeasuredPolicy": 12},
        {"usageUnmeasuredPolicy": "unsupported"},
        {"defaultHarnessConfig": "demo\\name"},
        {"defaultMaxTurns": 12, "default_max_turns": 13},
    ):
        with pytest.raises(ValueError):
            php.plan_project_settings_restore(json.dumps(bad_payload), "{}")

    # Fractional Go durations (1.5h == 5400000ms), microsecond units, telemetryEnabled, and unparseable live values (N2/GPT#F).
    eq_plan = php.plan_project_settings_restore(
        json.dumps({"defaultMaxDuration": "1.5h", "telemetryEnabled": True}),
        json.dumps({"defaultMaxDuration": "5400000ms"}),
    )
    assert eq_plan["set_pairs"] == [] and eq_plan["unset_keys"] == []
    assert php.plan_project_settings_restore(json.dumps({"defaultMaxDuration": "100us"}), "{}")["set_pairs"][0]["value"] == "100us"
    live_weird = php.plan_project_settings_restore(json.dumps({"defaultMaxDuration": "2h"}), json.dumps({"defaultMaxDuration": "future-unit"}))
    assert live_weird["set_pairs"][0]["value"] == "2h"

    # 11. HTTP 403 mentioning tokenomics.token_budgets MUST fail closed (never degrade to 412 warning, GPT#C).
    state_file.write_text(json.dumps({
        "project_settings": {"defaultHarnessConfig": "sw-orig", "defaultMaxTurns": 5, "usageUnmeasuredPolicy": "allow"},
        "fail_unmeasured_403": True,
    }), encoding="utf-8")
    r_403 = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(bkp_412))
    assert r_403.returncode != 0
    assert "usageUnmeasuredPolicy set failed" in r_403.stderr

    # 12. Interrupted backup marker, cross-project backup-dir reuse, multi-object manifest, and existing dir mode (GPT#A/E, N3).
    state_file.write_text(json.dumps({"project_settings": {"defaultMaxTurns": 9}}), encoding="utf-8")
    r_reuse = _run_bs("backup", "--project", other_uuid, "--backup-dir", str(bkp_412))
    assert r_reuse.returncode != 0
    assert "refusing to reuse backup directory" in r_reuse.stderr

    (bkp_412 / ".backup-in-progress").write_text("20261231T000000Z\n", encoding="utf-8")
    r_inc = _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(bkp_412))
    assert r_inc.returncode != 0
    assert "incomplete" in r_inc.stderr
    (bkp_412 / ".backup-in-progress").unlink()

    dbl_bkp = tmp_path / "bkp-dbl"
    (dbl_bkp / "templates" / "sw-developer").mkdir(parents=True)
    (dbl_bkp / "backup-manifest.json").write_text('{"project_settings_saved":true}{}\n', encoding="utf-8")
    assert _run_bs("rollback", "--project", proj_uuid, "--backup-dir", str(dbl_bkp)).returncode != 0

    pre_dir = tmp_path / "pre-0755"
    pre_dir.mkdir(mode=0o755)
    pre_dir.chmod(0o755)
    assert _run_bs("backup", "--project", proj_uuid, "--backup-dir", str(pre_dir)).returncode == 0
    assert stat.S_IMODE(pre_dir.stat().st_mode) == 0o755

    # 13. apply --repo on a linked repo without --project saves project_settings.json (N1), and explicit --project UUID
    # differing from the linked repo fails closed without a token (GPT#B).
    linked_repo = tmp_path / "linked-repo"
    (linked_repo / ".factory").mkdir(parents=True)
    (linked_repo / ".scion").mkdir(parents=True)
    (linked_repo / ".scion" / "settings.yaml").write_text(
        yaml.safe_dump({"schema_version": "1", "hub": {"linked": True, "endpoint": "http://127.0.0.1:18080", "project_id": proj_uuid}}),
        encoding="utf-8",
    )
    (linked_repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump({
            "schema_version": "2", "slug": "linked-repo", "pack": "generic", "pack_version": "0.13.0",
            "confirmed_by": "Ana Silva", "existing_hub": False, "mode": "ci-only", "deploy_target": "none",
            "diversity_profile": "cross-model", "autonomy": "supervised",
            "git_flow": {"base_branch": "main", "branch_pattern": "feat/<issue>-<slug>", "commit_convention": "conventional-commits", "ci_platform": "github-actions", "ci_gate": "l1-only"},
            "commands": {"lint": "ruff check .", "test": "pytest -q"},
            "roster": {"preset": "lean", "enabled_roles": ["coordinator", "developer"], "disabled_roles": ["architect", "investigator", "doc-writer", "researcher", "release-notes", "web-builder", "eng-manager", "qa-tester", "code-reviewer", "test-engineer", "security-auditor", "generic-deployer", "kaizen-analyst"], "reviewer_replicas": 1},
            "limits": {"default_max_duration": "1h", "default_max_turns": 30, "default_max_model_calls": 60, "auto_suspend_idle": True},
            "kaizen": {"enabled": False, "coordinator_agent": "sw-coordinator"},
        }, sort_keys=False),
        encoding="utf-8",
    )
    state_file.write_text(json.dumps({"project_settings": {"defaultHarnessConfig": "sw-orig", "defaultMaxTurns": 35}}), encoding="utf-8")
    bkp_apply = tmp_path / "bkp-apply"
    r_app = _run_bs("apply", "--repo", str(linked_repo), "--backup-dir", str(bkp_apply), "--no-start-coordinator", "--harness-image-antigravity", PINNED_AGY)
    assert r_app.returncode == 0, r_app.stdout + r_app.stderr
    assert json.loads((bkp_apply / "backup-manifest.json").read_text(encoding="utf-8"))["project_settings_saved"] is True
    assert json.loads((bkp_apply / "backup-manifest.json").read_text(encoding="utf-8"))["project_id"] == proj_uuid

    r_mis_rb = _run_bs("rollback", "--repo", str(linked_repo), "--project", other_uuid, "--backup-dir", str(bkp_apply))
    assert r_mis_rb.returncode != 0
    assert "conflicts with resolved repository project" in r_mis_rb.stderr

    r_app_rb = _run_bs("rollback", "--repo", str(linked_repo), "--backup-dir", str(bkp_apply))
    assert r_app_rb.returncode == 0, r_app_rb.stderr
    assert json.loads(state_file.read_text(encoding="utf-8"))["project_settings"]["defaultMaxTurns"] == 35

    # 14. apply/backup with --repo and an unverified non-UUID --project slug (no API auth) must not bind the slug's
    # settings to the linked repo's UUID (R3-B1 / L1).
    state_file.write_text(json.dumps({"project_settings": {"defaultMaxTurns": 88}}), encoding="utf-8")
    bkp_slug_apply = tmp_path / "bkp-slug-apply"
    r_sa = _run_bs("apply", "--repo", str(linked_repo), "--project", "other-project", "--backup-dir", str(bkp_slug_apply), "--no-start-coordinator", "--harness-image-antigravity", PINNED_AGY)
    assert r_sa.returncode == 0, r_sa.stdout + r_sa.stderr
    mf_sa = json.loads((bkp_slug_apply / "backup-manifest.json").read_text(encoding="utf-8"))
    assert mf_sa["project_settings_saved"] is False
    assert mf_sa["project_id"] == ""
    assert not (bkp_slug_apply / "project_settings.json").exists()
    state_file.write_text(json.dumps({"project_settings": {"defaultMaxTurns": 35}}), encoding="utf-8")
    assert _run_bs("rollback", "--repo", str(linked_repo), "--backup-dir", str(bkp_slug_apply)).returncode == 0
    assert json.loads(state_file.read_text(encoding="utf-8"))["project_settings"]["defaultMaxTurns"] == 35

