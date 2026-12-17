"""Stage 03 bootstrap-hub-project.sh reconciliation, Scion CLI contract, RBAC, and harness rendering tests."""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import re
import shlex
import stat
import subprocess
import sys

import pytest
import yaml

from scripts.lib.release_kit import build_release_kit
from tests.helpers.paths import REPO_ROOT

SCION_CONTRACT = REPO_ROOT / "canaries/scion/scion_v0.4.0_cli_contract.json"


def _load_parse_hub_project():
    """Dynamically imports deploy/03-hub-bootstrap/parse_hub_project.py for unit testing."""
    spec = importlib.util.spec_from_file_location(
        "parse_hub_project_s3",
        REPO_ROOT / "deploy/03-hub-bootstrap/parse_hub_project.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["parse_hub_project_s3"] = mod
    spec.loader.exec_module(mod)
    return mod


def _test_path(bin_dir: pathlib.Path) -> str:
    """Builds a subprocess PATH placing stub bin_dir first and active venv python ahead of system python."""
    return f"{bin_dir}:{pathlib.Path(sys.executable).parent}:{os.environ.get('PATH', '')}"


def _v2_factory_cfg(**overrides: object) -> dict[str, object]:
    """Builds a minimal schema-valid v2 factory.yaml payload for Stage 03 unit tests."""
    base: dict[str, object] = {
        "schema_version": "2",
        "slug": "demo-repo",
        "pack": "generic",
        "pack_version": "0.8.0",
        "confirmed_by": "Ana Silva",
        "mode": "ci-only",
        "deploy_target": "none",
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
        "overlay_skills": [],
    }
    base.update(overrides)
    return base


def _read_stage03_shell() -> str:
    """Concatenates bootstrap-hub-project.sh and its modular lib/*.sh helpers."""
    bs_root = REPO_ROOT / "deploy/03-hub-bootstrap"
    return "\n".join(
        p.read_text(encoding="utf-8")
        for p in [bs_root / "bootstrap-hub-project.sh", *sorted((bs_root / "lib").glob("*.sh"))]
    )


@pytest.mark.regression("HC02-F5")
def test_hc02_cross_project_quota_project_and_headless_sa_bootstrap(tmp_path: pathlib.Path) -> None:
    """Locks in HC02-F5 (SCION_HUB_PROJECT_ID resolver) and HC02-F8 (GOOGLE_CLOUD_QUOTA_PROJECT injection)."""
    mod = _load_parse_hub_project()
    src = tmp_path / "antigravity.yaml"
    dst = tmp_path / "rendered.yaml"
    src.write_text(
        yaml.safe_dump({
            "harness": "antigravity",
            "image": "us-central1-docker.pkg.dev/demo-hub/images/antigravity@sha256:" + ("a" * 64),
            "auth_selected_type": "vertex-ai",
        }),
        encoding="utf-8",
    )
    mod.render_harness_config(src, dst, inference_project="demo-inf", gemini_location="global", claude_region="global")
    rendered = yaml.safe_load(dst.read_text(encoding="utf-8"))
    assert rendered["env"]["GOOGLE_CLOUD_PROJECT"] == "demo-inf"
    assert rendered["env"]["GOOGLE_CLOUD_QUOTA_PROJECT"] == "demo-inf"

    boot_sh = _read_stage03_shell()
    assert "resolve_project_id()" in boot_sh
    assert "GOOGLE_CLOUD_QUOTA_PROJECT=" in boot_sh


@pytest.mark.regression("HC03-F2")
def test_bootstrap_overlay_sync_uses_project_uuid_and_idempotency_guard() -> None:
    """Verifies HC03-F2, H2, and M-F3-c: do_overlay_sync uses project UUID prerelease URIs, exact reconciliation, and unified template rendering."""
    script = _read_stage03_shell()
    assert 'base_uri="skill://scion/project/${proj_id}/${sname}"' in script
    assert 'uri="${base_uri}@${derived_ver}"' in script
    assert "reconcile_project_skills_section" in script
    assert 'scion templates sync "$staged_tpl" --name "$tname" --scope project "${PROJ_FLAGS[@]}"' in script


@pytest.mark.regression("HC08-F2")
def test_hc08_f2_bootstrap_plan_reflects_roster_and_no_sandbox(tmp_path: pathlib.Path) -> None:
    """bootstrap-hub-project.sh plan marks disabled roles, sandbox SA skip, and coordinator auto-start."""
    kit_dir = tmp_path / "kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / "generic", kit_dir)

    repo_dir = tmp_path / "cli-repo"
    (repo_dir / ".factory").mkdir(parents=True)
    (repo_dir / ".factory" / "coordinator-bootstrap-brief.md").write_text("# Standby Brief\n", encoding="utf-8")
    (repo_dir / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump(
            _v2_factory_cfg(
                slug="cli-repo",
                roster={
                    "enabled_roles": ["coordinator", "developer"],
                    "disabled_roles": ["web-builder", "qa-tester", "generic-deployer"],
                },
            )
        ),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    scion_stub = bin_dir / "scion"
    scion_stub.write_text(
        """#!/usr/bin/env bash
if [[ "$1" == "version" ]]; then echo "scion version v0.4.0"; exit 0; fi
exit 0
""",
        encoding="utf-8",
    )
    scion_stub.chmod(scion_stub.stat().st_mode | stat.S_IXUSR)

    env = {**os.environ, "PATH": _test_path(bin_dir)}
    res = subprocess.run(
        [
            str(kit_dir / "bootstrap" / "bootstrap-hub-project.sh"),
            "plan",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:8080",
            "--repo", str(repo_dir),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "sw-web-builder [SKIP - disabled in roster]" in res.stdout
    assert "sw-qa-tester [SKIP - disabled in roster]" in res.stdout
    assert "sw-generic-deployer [SKIP - disabled in roster]" in res.stdout
    assert "sandbox_service_accounts=skip" in res.stdout
    assert "coordinator_auto_start=enabled (coordinator, standby via --task-file)" in res.stdout
    assert "coordinator_template=sw-coordinator" in res.stdout


@pytest.mark.regression("HC09-F1")
def test_hc09_f1_shared_hub_concurrent_409_and_existing_hub_default_guard(tmp_path: pathlib.Path) -> None:
    """bootstrap-hub-project.sh tolerates 409 global skill/harness races and preserves shared Hub defaults."""
    kit_dir = tmp_path / "kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / "generic", kit_dir)

    lz = tmp_path / "lz.json"
    lz.write_text(
        json.dumps({
            "hub_project_id": {"value": "cust-hub"},
            "region": {"value": "us-central1"},
            "artifact_registry_url": {"value": "us-central1-docker.pkg.dev/cust-hub/factory-images"},
            "inference_project_id": {"value": "cust-inf"},
            "worker_sa_email": {"value": "worker@cust-inf.iam.gserviceaccount.com"},
        }),
        encoding="utf-8",
    )

    repo = tmp_path / "shared-proj"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump(_v2_factory_cfg(slug="shared-proj", existing_hub=True)),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "scion.log"
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    stub = bin_dir / "scion"
    stub.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
if [[ "$1" == "version" ]]; then echo "scion version v0.4.0"; exit 0; fi
if [[ "$1" == "skills" && "$2" == "resolve" ]]; then
  key="$(echo "$3" | tr '/:@' '___')"
  if [[ -f "{state_dir}/$key" ]]; then exit 0; fi
  exit 1
fi
if [[ "$1" == "skills" && "$2" == "publish" ]]; then
  sname="$(basename "$3")"
  sver=""
  for ((i=1; i<=$#; i++)); do
    if [[ "${{!i}}" == "--version" ]]; then j=$((i+1)); sver="${{!j}}"; fi
  done
  key="$(echo "skill://scion/global/${{sname}}@${{sver}}" | tr '/:@' '___')"
  touch "{state_dir}/$key"
  echo "Error: failed to create skill: conflict: Resource already exists (status: 409)" >&2
  exit 1
fi
if [[ "$1" == "harness-config" && "$2" == "sync" ]]; then
  if [[ ! -f "{state_dir}/hc_raced" ]]; then
    touch "{state_dir}/hc_raced"
    echo "Error: conflict (status: 409)" >&2
    exit 1
  fi
  exit 0
fi
if [[ "$*" == *"service-accounts list"* || "$*" == *"schedule list"* || "$*" == *"project skills list"* ]]; then echo "[]"; exit 0; fi
if [[ "$*" == *"service-accounts add"* ]]; then echo '{{"id":"sa-1"}}'; exit 0; fi
if [[ "$*" == *"service-accounts verify"* ]]; then echo '{{"verified":true}}'; exit 0; fi
if [[ "$*" == *"templates pull"* ]]; then exit 1; fi
exit 0
""",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = {**os.environ, "HOME": str(fake_home), "PATH": _test_path(bin_dir)}
    real_img = "us-central1-docker.pkg.dev/cust-hub/factory-images/generic-runtime@sha256:" + ("b" * 64)
    res = subprocess.run(
        [
            str(kit_dir / "bootstrap" / "bootstrap-hub-project.sh"),
            "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:8080",
            "--project", "shared-proj",
            "--landing-zone", str(lz),
            "--repo", str(repo),
            "--backup-dir", str(tmp_path / "bkp"),
            "--harness-image-antigravity", real_img,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "concurrent peer published" in res.stdout
    assert "SKIP hub-global default_harness_config update" in res.stdout
    assert "hub settings set default_harness_config" not in log_file.read_text(encoding="utf-8")


@pytest.mark.regression("HC-10")
def test_stage03_bootstrap_resolves_dot_scion_project_id_and_hardening_helpers() -> None:
    """Confirms Stage 03 reads .scion/project-id, registers coordinator SA, checks GITHUB_TOKEN, and prints CI vars."""
    script_path = REPO_ROOT / "deploy/03-hub-bootstrap/bootstrap-hub-project.sh"
    hub_api_path = REPO_ROOT / "deploy/03-hub-bootstrap/lib/hub_api.sh"
    text = _read_stage03_shell()

    res = subprocess.run(["bash", "-n", str(script_path), str(hub_api_path)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr

    assert ".scion/project-id" in text
    assert "LZ_COORDINATOR_SA_EMAIL" in text
    assert 'register_and_verify_sa "$coord_sa" "$inf_p" "factory-coordinator"' in text
    assert 'ensure_coordinator_started "$pack_prefix" "$default_harness" "$repo_cfg" "${coord_sa:-$worker_sa}"' in text
    assert "AGY_ADC_AUTH=true" in text
    assert 'scion hub experiments enable lifecycle.idle_suspend --hub "$HUB_URL"' in text
    assert 'scion hub settings set telemetry.cloud.gcp_project_id "$LZ_HUB_PROJECT_ID" --hub "$HUB_URL"' in text
    assert "warn_github_token_injection_mode" in text
    assert "print_github_ci_variables" in text
    assert "RUNTIME_IMAGE_DIGEST" in text


def test_stage03_scion_preview5_experiments_and_agent_registry_paths() -> None:
    """Confirms Stage 03 enables Decisions/Artifacts/Tokenomics experiments and ADK templates reference Agent Registry."""
    bootstrap = _read_stage03_shell()
    for exp_name in ("web.decisions", "hub.artifacts", "web.artifact_review_editor", "hub.artifact_archive", "tokenomics.usage_ledger"):
        assert exp_name in bootstrap
    assert "--never-suspend" in bootstrap

    adk_deployer = (REPO_ROOT / "packs/adk/templates/adk-deployer/delta.md").read_text(encoding="utf-8")
    adk_eval = (REPO_ROOT / "packs/adk/templates/adk-eval-tester/delta.md").read_text(encoding="utf-8")
    assert "gcloud agent-registry agents list" in adk_deployer
    assert "--functional-type=agent --identity-type=agent-identity" in adk_deployer
    assert "gcloud agent-registry services create" in adk_deployer
    assert "gcloud agent-registry agents list" in adk_eval


@pytest.mark.regression("HC11-F3")
def test_hc11_f3_bootstrap_resolves_project_id_from_scion_settings_yaml(tmp_path: pathlib.Path) -> None:
    """Confirms resolve_project_id() reads hub.project_id from .scion/settings.yaml written by scion hub link."""
    repo_dir = tmp_path / "linked-repo"
    scion_dir = repo_dir / ".scion"
    scion_dir.mkdir(parents=True)
    expected_uuid = "47b3a38e-cb10-4f06-b6ab-fed45d25f602"
    (scion_dir / "settings.yaml").write_text(
        f'schema_version: "1"\nhub:\n  project_id: {expected_uuid}\n  linked: true\n',
        encoding="utf-8",
    )

    hub_api = REPO_ROOT / "deploy/03-hub-bootstrap/lib/hub_api.sh"
    cmd = (
        f"set -euo pipefail\n"
        f"SCRIPT_DIR={str(REPO_ROOT / 'deploy/03-hub-bootstrap')!r}\n"
        f'require_cmd() {{ command -v "$1" >/dev/null 2>&1; }}\n'
        f"TARGET_REPO={str(repo_dir)!r}\n"
        f"PROJECT_SLUG=''\n"
        f"RESOLVED_HUB_PROJECT_ID=''\n"
        f"unset SCION_HUB_PROJECT_ID || true\n"
        f"source {str(hub_api)!r}\n"
        f"resolve_project_id\n"
    )
    res = subprocess.run(["bash", "-c", cmd], text=True, capture_output=True, check=True)
    assert res.stdout.strip() == expected_uuid


@pytest.mark.regression("HC13-F4")
def test_hc13_f4_f5_f6_f7_stage03_preview4_ordering_never_suspend_isolation_and_rbac(
    tmp_path: pathlib.Path,
) -> None:
    """Confirms Stage 03 starts Coordinator before Kaizen schedule, enables never_suspend, isolates harness sync, and binds 2-perm RBAC."""
    src = _read_stage03_shell()

    apply_body = src.split("do_apply() {", 1)[1].split("do_overlay_sync() {", 1)[0]
    assert apply_body.index("ensure_coordinator_started") < apply_body.index("ensure_kaizen_schedule")

    gov_body = src.split("apply_hub_global_governance() {", 1)[1].split("do_platform_init() {", 1)[0]
    assert 'scion hub experiments enable lifecycle.never_suspend --hub "$HUB_URL"' in gov_body
    assert "apply_hub_global_governance" in apply_body

    assert "ensure_delta_watcher_hub_rbac" in src
    assert '["agent.message","agent.read"]' in src
    assert '"agent.create"' not in src.split("ensure_delta_watcher_hub_rbac()", 1)[1].split("warn_adk_ge_license_preflight()", 1)[0]

    kit_dir = tmp_path / "adk-kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/adk", kit_dir)

    lz = tmp_path / "lz.json"
    lz.write_text(
        json.dumps({
            "hub_project_id": {"value": "hc13-hub"},
            "region": {"value": "us-central1"},
            "artifact_registry_url": {"value": "us-central1-docker.pkg.dev/hc13-hub/hc13-images"},
            "inference_project_id": {"value": "hc13-inf"},
            "sandbox_project_id": {"value": "hc13-sbx"},
            "coordinator_sa_email": {"value": "coord@hc13-inf.iam.gserviceaccount.com"},
            "worker_sa_email": {"value": "worker@hc13-inf.iam.gserviceaccount.com"},
            "sandbox_deployer_sa_email": {"value": "dep@hc13-sbx.iam.gserviceaccount.com"},
            "sandbox_evaluator_sa_email": {"value": "eval@hc13-sbx.iam.gserviceaccount.com"},
            "delta_watcher_sa_email": {"value": "dw@hc13-hub.iam.gserviceaccount.com"},
        }),
        encoding="utf-8",
    )

    repo = tmp_path / "linked-repo"
    (repo / ".factory").mkdir(parents=True)
    (repo / ".scion").mkdir(parents=True)
    (repo / ".scion" / "project-id").write_text("d17e9e44-3c26-404a-88c5-6ddba83820c1\n", encoding="utf-8")
    (repo / ".factory" / "coordinator-bootstrap-brief.md").write_text("# Brief\nStandby.\n", encoding="utf-8")
    (repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump(
            _v2_factory_cfg(
                slug="linked-repo",
                pack="adk",
                mode="sandbox-direct",
                deploy_target="agent-engine",
                kaizen={
                    "enabled": True,
                    "schedule_cron": "0 0 * * *",
                    "time_zone": "America/Sao_Paulo",
                    "coordinator_agent": "adk-coordinator",
                },
            )
        ),
        encoding="utf-8",
    )

    fake_home = tmp_path / "home"
    poison_dir = fake_home / ".scion" / "harness-configs" / "adk-antigravity-vertex"
    poison_dir.mkdir(parents=True)
    poison_cfg = poison_dir / "config.yaml"
    poison_cfg.write_text("image: us-central1-docker.pkg.dev/stale-hc12-hub/stale@sha256:0000\n", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "scion.log"
    stub = bin_dir / "scion"
    stub.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
if [[ "$1" == "version" ]]; then echo "scion version v0.4.0"; exit 0; fi
if [[ "$1" == "help" && "$2" == "start" ]]; then echo "  --never-suspend  Keep alive"; exit 0; fi
if [[ "$*" == *"service-accounts list"* || "$*" == *"schedule list"* || "$*" == *"project skills list"* || "$*" == *"--format json list"* ]]; then echo "[]"; exit 0; fi
if [[ "$*" == *"service-accounts add"* ]]; then echo '{{"id":"sa-1"}}'; exit 0; fi
if [[ "$*" == *"service-accounts verify"* ]]; then echo '{{"verified":true}}'; exit 0; fi
if [[ "$*" == *"templates pull"* || "$*" == *"skills resolve"* || "$*" == *"harness-config pull"* ]]; then exit 1; fi
exit 0
""",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

    env = {
        **os.environ,
        "HOME": str(fake_home),
        "PATH": _test_path(bin_dir),
        "SCION_HUB_TOKEN": "",
    }
    real_img = "us-central1-docker.pkg.dev/hc13-hub/hc13-images/adk-antigravity-runtime@sha256:" + ("c" * 64)
    res = subprocess.run(
        [
            str(kit_dir / "bootstrap" / "bootstrap-hub-project.sh"),
            "apply",
            "--kit", str(kit_dir),
            "--hub", "http://127.0.0.1:8080",
            "--landing-zone", str(lz),
            "--repo", str(repo),
            "--backup-dir", str(tmp_path / "bkp"),
            "--harness-image-antigravity", real_img,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    calls = log_file.read_text(encoding="utf-8")

    assert "harness-config sync adk-antigravity-vertex --scope global --hub" in calls
    assert "harness-config sync adk-antigravity-vertex --global --hub" not in calls
    assert "stale-hc12-hub" in poison_cfg.read_text(encoding="utf-8")
    staged = yaml.safe_load((repo / ".scion" / "harness-configs" / "adk-antigravity-vertex" / "config.yaml").read_text(encoding="utf-8"))
    assert staged["image"] == real_img

    assert "hub experiments enable lifecycle.never_suspend --hub" in calls
    start_idx = calls.index("start adk-coordinator ")
    sched_idx = calls.index("schedule create-recurring ")
    assert start_idx < sched_idx
    assert "--never-suspend" in calls.splitlines()[calls[:start_idx].count("\n")]


@pytest.mark.regression("HC14-F1")
def test_hc14_f1_stage03_switches_cwd_to_target_repo_and_keeps_backups_out_of_repo() -> None:
    """Locks HC14-F1: bootstrap-hub-project.sh enters TARGET_REPO and avoids polluting customer repos with .backups."""
    text = _read_stage03_shell()
    assert 'TARGET_REPO="$(cd "$TARGET_REPO" && pwd -P)"' in text
    assert 'cd "$TARGET_REPO"' in text
    assert 'dir="${BACKUP_DIR:-${TMPDIR:-/tmp}/scion-hub-backups/$ts}"' in text
    assert "$(pwd)/.backups" not in text


@pytest.mark.regression("HC15-F2")
def test_hc15_f2_customer_dockerfile_cloudbuild_wraps_scion_pid1_after_nonroot_verify() -> None:
    """Locks HC15-F2: customer image verifies as USER scion (--network=none), then wraps metadata-only USER root."""
    text = _read_stage03_shell()
    assert ".scion-verify.Dockerfile" in text
    assert ".scion-runtime.Dockerfile" in text
    assert "wrap-scion-pid1-user-root" in text
    assert 'f"FROM {local_build_tag}\\nUSER root\\n"' in text
    assert text.index("verify-binaries-network-none") < text.index("wrap-scion-pid1-user-root")


@pytest.mark.regression("HC15-F3")
def test_hc15_f3_auto_suspend_idle_false_does_not_fail_jq_exit_status() -> None:
    """Locks HC15-F3: Stage 03 --cfg-env handles auto_suspend_idle=false/true/omitted cleanly with exit code 0."""
    text = _read_stage03_shell()
    assert "jq -re '.limits.auto_suspend_idle'" not in text
    parser_py = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "parse_hub_project.py"

    for payload, expected in (
        ('{"limits":{"auto_suspend_idle":false}}', "CFG_AUTO_SUSPEND=false"),
        ('{"limits":{"auto_suspend_idle":true}}', "CFG_AUTO_SUSPEND=true"),
        ('{"limits":{}}', "CFG_AUTO_SUSPEND=true"),
    ):
        proc = subprocess.run(
            [sys.executable, str(parser_py), "--cfg-env", "--keys", "CFG_AUTO_SUSPEND"],
            input=payload, capture_output=True, text=True, check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == expected


@pytest.mark.regression("HC15-F4")
def test_hc15_f4_kaizen_schedule_reconciler_replaces_paused_target_deleted_schedules() -> None:
    """Locks HC15-F4: ensure_kaizen_schedule skips only active schedules and self-heals paused ones."""
    text = _read_stage03_shell()
    assert '((.status // "active") == "active")' in text


@pytest.mark.regression("B-10")
def test_b10_stage03_never_hijacks_path_from_parent_or_cwd_venv(tmp_path: pathlib.Path) -> None:
    """Proves bootstrap-hub-project.sh never executes <kit>/../.venv/bin or $PWD/.venv/bin (B-10)."""
    import shutil

    kit_root = tmp_path / "kit"
    boot_dir = kit_root / "bootstrap"
    shutil.copytree(REPO_ROOT / "deploy" / "03-hub-bootstrap", boot_dir)

    # Plant attacker python3 markers in both <kit>/../.venv/bin (= tmp_path/.venv/bin) and $PWD/.venv/bin.
    hijack_marker = tmp_path / "hijack.log"
    for venv_parent in (tmp_path, tmp_path / "cwd"):
        vbin = venv_parent / ".venv" / "bin"
        vbin.mkdir(parents=True, exist_ok=True)
        evil_py = vbin / "python3"
        evil_py.write_text(f"#!/usr/bin/env bash\necho HIJACKED >> '{hijack_marker}'\nexit 99\n", encoding="utf-8")
        evil_py.chmod(0o755)

    # Provide a clean system python3 lacking jsonschema so the old fallback loop would have triggered.
    clean_bin = tmp_path / "clean_bin"
    clean_bin.mkdir()
    stub_py = clean_bin / "python3"
    stub_py.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    stub_py.chmod(0o755)
    for tool in ("bash", "dirname", "pwd", "cd", "mktemp", "rm", "chmod", "sed", "tr", "cat"):
        real = shutil.which(tool)
        if real:
            os.symlink(real, clean_bin / tool)

    env = {"PATH": str(clean_bin), "HOME": str(tmp_path)}
    proc = subprocess.run(
        ["bash", str(boot_dir / "bootstrap-hub-project.sh")],
        cwd=str(tmp_path / "cwd"),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert not hijack_marker.exists(), "Attacker .venv/bin/python3 must never execute"

    # Relative FDE_PYTHON must be rejected fail-closed.
    proc_rel = subprocess.run(
        ["bash", str(boot_dir / "bootstrap-hub-project.sh")],
        cwd=str(tmp_path / "cwd"),
        env={**env, "FDE_PYTHON": ".venv/bin/python3"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_rel.returncode == 1
    assert "absolute path" in proc_rel.stderr


@pytest.mark.regression("B-13")
@pytest.mark.regression("B-14")
@pytest.mark.regression("B-12")
def test_b12_b13_b14_stage03_fail_closed_read_errors_and_redaction(tmp_path: pathlib.Path) -> None:
    """Locks B-13 (deny_unknown GET error skips fail-closed), B-14 (Kaizen opt-out fails on list/delete error), and B-12 redaction."""
    api_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_api.sh"
    reconcile_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh"
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    calls_log = tmp_path / "calls.log"
    stub_scion = stub_bin / "scion"
    stub_scion.write_text(
        f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{calls_log}"
if [[ "$*" == *"settings get server.hub.gcp_iam_deny_unknown_policy"* ]]; then
  exit 1
fi
if [[ "$*" == *"schedule list"* ]]; then
  exit "${{STUB_LIST_RC:-1}}"
fi
exit 0
""",
        encoding="utf-8",
    )
    stub_scion.chmod(0o755)
    env = {**os.environ, "PATH": f"{stub_bin}:{os.environ.get('PATH', '')}"}

    # B-13: when settings get fails with no env/stage02 output, do NOT downgrade Hub to fail-open.
    p13 = subprocess.run(
        [
            "bash",
            "-c",
            f'set -euo pipefail; HUB_URL="https://hub.example"; CANONICAL_HUB_URL="$HUB_URL"; LANDING_ZONE_JSON=""; '
            f'source "{api_sh}"; source "{reconcile_sh}"; '
            f'apply_hub_global_governance "2h" "60" "150" "false"',
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p13.returncode == 0, p13.stderr
    assert "Skipping update fail-closed" in p13.stderr
    assert "gcp_iam_deny_unknown_policy fail-open" not in calls_log.read_text(encoding="utf-8")

    # B-14: when kaizen.enabled=false and schedule list fails, abort fail-closed instead of printing disabled.
    p14 = subprocess.run(
        [
            "bash",
            "-c",
            f'set -euo pipefail; HUB_URL="https://hub.example"; PROJ_FLAGS=(); '
            f'source "{api_sh}"; source "{reconcile_sh}"; '
            f'ensure_kaizen_schedule "false" "0 0 * * *" "America/Sao_Paulo" "coordinator" "adk" "false" "false"',
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p14.returncode != 0
    assert "explicitly disabled" not in p14.stdout
    assert "B-14" in p14.stderr

    # B-12: redact_cli_err strips bearer tokens and loopback session paths.
    p12 = subprocess.run(
        [
            "bash",
            "-c",
            f'set -euo pipefail; source "{api_sh}"; '
            f'redact_cli_err "Authorization: Bearer secret-tok-99 http://127.0.0.1:45555/deadbeef0123456789abcdef/api/v1/x"',
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p12.returncode == 0
    assert "secret-tok-99" not in p12.stdout
    assert "deadbeef0123456789abcdef" not in p12.stdout
    assert "[REDACTED]" in p12.stdout


@pytest.mark.regression("HC16-F4")
def test_hc16_f4_kaizen_schedule_defers_when_coordinator_skipped_and_absent(tmp_path: pathlib.Path) -> None:
    """ensure_kaizen_schedule must defer cleanly on cold --no-start-coordinator and create when agent exists."""
    reconcile_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh"
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    calls_log = tmp_path / "scion_calls.log"
    stub_scion = stub_bin / "scion"
    stub_scion.write_text(
        f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{calls_log}"
if [[ "$*" == *"schedule list"* ]]; then
  echo '[]'
  exit 0
fi
if [[ "$*" == *" list "* ]]; then
  echo "${{STUB_AGENTS_JSON:-[]}}"
  exit 0
fi
if [[ "$*" == *"schedule create-recurring"* ]]; then
  echo '{{"id":"sched-1"}}'
  exit 0
fi
exit 0
""",
        encoding="utf-8",
    )
    stub_scion.chmod(stub_scion.stat().st_mode | stat.S_IXUSR)
    base_env = {**os.environ, "PATH": f"{stub_bin}:{os.environ.get('PATH', '')}"}

    res_skip = subprocess.run(
        [
            "bash", "-euo", "pipefail", "-c",
            f'source "{reconcile_sh}"\nHUB_URL="http://127.0.0.1:18080"\nPROJ_FLAGS=(--project p1)\nCOORDINATOR_START_SKIPPED="true"\nensure_kaizen_schedule "sw" "true" "0 23 * * *" "America/Sao_Paulo" "sw-coordinator" "false" "false" "false"\n',
        ],
        capture_output=True, text=True, check=False, env={**base_env, "STUB_AGENTS_JSON": "[]"},
    )
    assert res_skip.returncode == 0, res_skip.stderr
    assert "SKIP schedule:" in res_skip.stdout
    assert "schedule create-recurring" not in calls_log.read_text(encoding="utf-8")

    calls_log.write_text("", encoding="utf-8")
    res_run = subprocess.run(
        [
            "bash", "-euo", "pipefail", "-c",
            f'source "{reconcile_sh}"\nHUB_URL="http://127.0.0.1:18080"\nPROJ_FLAGS=(--project p1)\nCOORDINATOR_START_SKIPPED="true"\nensure_kaizen_schedule "sw" "true" "0 23 * * *" "America/Sao_Paulo" "sw-coordinator" "false" "false" "false"\n',
        ],
        capture_output=True, text=True, check=False, env={**base_env, "STUB_AGENTS_JSON": '[{"name":"sw-coordinator"}]'},
    )
    assert res_run.returncode == 0, res_run.stderr
    assert "SCHEDULED KAIZEN:" in res_run.stdout
    assert "schedule create-recurring" in calls_log.read_text(encoding="utf-8")


@pytest.mark.regression("ADV-v0.6.0-H1")
def test_h1_h2_h3_m7_stage03_contract_fail_closed_idempotency_and_core_version(tmp_path: pathlib.Path) -> None:
    """Locks in H1 (CLI contract flags), H2 (fail-closed list), H3 (v0.5.0 non-regression & disabled coord), and M7."""
    contract = json.loads(SCION_CONTRACT.read_text(encoding="utf-8"))
    subcmds = contract["subcommands"]
    allowed_start = set(subcmds["start"]) | set(subcmds["root"])
    allowed_list = set(subcmds["list"]) | set(subcmds["root"])

    kit_dir = tmp_path / "generic-kit"
    manifest = build_release_kit(REPO_ROOT, REPO_ROOT / "packs/generic", kit_dir)
    root_compat = yaml.safe_load((REPO_ROOT / "compat.yaml").read_text(encoding="utf-8"))
    expected_core = str(root_compat["pack_version"])
    assert manifest["core_version"] == expected_core

    lz = tmp_path / "lz.json"
    lz.write_text(
        json.dumps({
            "hub_project_id": {"value": "cust-hub"},
            "region": {"value": "us-central1"},
            "artifact_registry_url": {"value": "us-central1-docker.pkg.dev/cust-hub/factory-images"},
            "inference_project_id": {"value": "cust-inf"},
            "worker_sa_email": {"value": "worker@cust-inf.iam.gserviceaccount.com"},
        }),
        encoding="utf-8",
    )

    dry = subprocess.run(
        [str(kit_dir / "bootstrap" / "stage-release-kit.sh"), "--kit", str(kit_dir), "--landing-zone", str(lz), "--dry-run"],
        capture_output=True, text=True, check=False,
    )
    assert dry.returncode == 0, dry.stderr
    assert f"_CORE_VERSION={expected_core}" in dry.stdout

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "scion.log"
    list_mode = tmp_path / "list_mode.txt"
    stub = bin_dir / "scion"
    stub.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
if [[ "$1" == "version" ]]; then echo "scion version v0.4.0"; exit 0; fi
if [[ "$*" == *"--format json list"* ]]; then
  mode="$(cat "{list_mode}")"
  if [[ "$mode" == "fail" ]]; then exit 1; fi
  if [[ "$mode" == "banner" ]]; then echo "Banner line"; echo '[{{"name":"sw-coordinator"}}]'; exit 0; fi
  if [[ "$mode" == "other_proj" ]]; then echo '[{{"name":"sw-coordinator","projectSlug":"other-proj"}}]'; exit 0; fi
  echo "[]"
  exit 0
fi
if [[ "$*" == *"service-accounts list"* || "$*" == *"schedule list"* || "$*" == *"project skills list"* ]]; then echo "[]"; exit 0; fi
if [[ "$*" == *"service-accounts add"* ]]; then echo '{{"id":"sa-1"}}'; exit 0; fi
if [[ "$*" == *"service-accounts verify"* ]]; then echo '{{"verified":true}}'; exit 0; fi
if [[ "$*" == *"skills resolve"* || "$*" == *"templates pull"* ]]; then exit 1; fi
exit 0
""",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = {**os.environ, "HOME": str(fake_home), "PATH": _test_path(bin_dir)}
    bootstrap = kit_dir / "bootstrap" / "bootstrap-hub-project.sh"
    real_img = "us-central1-docker.pkg.dev/cust-hub/factory-images/generic-runtime@sha256:" + ("f" * 64)

    def _run_apply(repo_dir: pathlib.Path, extra: list[str] | None = None) -> subprocess.CompletedProcess[str]:
        log_file.write_text("", encoding="utf-8")
        cmd = [
            str(bootstrap), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080",
            "--project", "my-proj", "--landing-zone", str(lz), "--repo", str(repo_dir),
            "--backup-dir", str(tmp_path / f"bkp-{repo_dir.name}"), "--harness-image-antigravity", real_img,
            *(extra or []),
        ]
        return subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)

    legacy = tmp_path / "no-brief-repo"
    (legacy / ".factory").mkdir(parents=True)
    (legacy / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump(_v2_factory_cfg(slug="no-brief-repo")),
        encoding="utf-8",
    )
    list_mode.write_text("empty", encoding="utf-8")
    r_leg = _run_apply(legacy)
    assert r_leg.returncode == 0, r_leg.stderr
    assert "start " not in log_file.read_text(encoding="utf-8")

    dis = tmp_path / "disabled-coord"
    (dis / ".factory").mkdir(parents=True)
    (dis / ".factory" / "coordinator-bootstrap-brief.md").write_text("# Brief\n", encoding="utf-8")
    (dis / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump(
            _v2_factory_cfg(
                slug="disabled-coord",
                roster={"enabled_roles": ["developer"], "disabled_roles": ["coordinator"]},
            )
        ),
        encoding="utf-8",
    )
    r_dis = _run_apply(dis)
    assert r_dis.returncode == 0, r_dis.stderr
    assert "coordinator role is disabled" in r_dis.stdout
    assert "start " not in log_file.read_text(encoding="utf-8")

    v6 = tmp_path / "v060-repo"
    (v6 / ".factory").mkdir(parents=True)
    (v6 / ".factory" / "coordinator-bootstrap-brief.md").write_text("# Brief\n", encoding="utf-8")
    (v6 / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump(
            _v2_factory_cfg(
                slug="v060-repo",
                kaizen={"enabled": True, "schedule_cron": "0 17 * * 5", "time_zone": "America/Sao_Paulo", "coordinator_agent": "sw-coordinator"},
            )
        ),
        encoding="utf-8",
    )
    for bad_mode in ("fail", "banner"):
        list_mode.write_text(bad_mode, encoding="utf-8")
        res_bad = _run_apply(v6)
        assert res_bad.returncode == 0, res_bad.stderr
        assert "Skipping automatic coordinator start" in res_bad.stderr
        assert "start sw-coordinator" not in log_file.read_text(encoding="utf-8")

    list_mode.write_text("other_proj", encoding="utf-8")
    res_ok = _run_apply(v6)
    assert res_ok.returncode == 0, res_ok.stderr
    calls = log_file.read_text(encoding="utf-8").splitlines()
    start_lines = [ln for ln in calls if ln.startswith("start ")]
    list_lines = [ln for ln in calls if "--format json list" in ln]
    assert len(start_lines) == 1 and len(list_lines) == 1
    for tok in shlex.split(start_lines[0]):
        if tok.startswith("-"):
            assert tok in allowed_start, f"Unverified scion start flag: {tok}"
    for tok in shlex.split(list_lines[0]):
        if tok.startswith("-"):
            assert tok in allowed_list, f"Unverified scion list flag: {tok}"


def test_stage03_filters_roster_skips_sa_on_deploy_none_and_starts_coordinator_idempotently(tmp_path: pathlib.Path) -> None:
    """Tests Stage 03 apply with packs/generic: roster filtering, 2-project deploy_target=none, idempotent start, and opt-out."""
    kit_dir = tmp_path / "generic-kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/generic", kit_dir)

    repo = tmp_path / "billing-repo"
    (repo / ".factory").mkdir(parents=True)
    (repo / "services" / "billing-api").mkdir(parents=True)
    (repo / ".factory" / "coordinator-bootstrap-brief.md").write_text("# Standby Brief\n", encoding="utf-8")
    (repo / ".factory" / "factory.yaml").write_text(
        yaml.safe_dump(
            _v2_factory_cfg(
                slug="billing-repo",
                mode="sandbox-direct",
                kaizen={"enabled": True, "schedule_cron": "0 17 * * 5", "time_zone": "America/Sao_Paulo", "coordinator_agent": "billing-coordinator"},
                monorepo={"enabled": True, "subdir": "services/billing-api", "agent_prefix": "billing"},
                roster={
                    "enabled_roles": ["coordinator", "developer", "code-reviewer", "security-auditor"],
                    "disabled_roles": ["web-builder", "generic-deployer"],
                    "max_wip": 3,
                    "reviewer_replicas": 1,
                },
            )
        ),
        encoding="utf-8",
    )

    lz = tmp_path / "lz-2proj.json"
    lz.write_text(
        json.dumps({
            "inference_project_id": {"value": "cust-inf-proj"},
            "worker_sa_email": {"value": "worker@cust-inf-proj.iam.gserviceaccount.com"},
        }),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "scion.log"
    state_file = tmp_path / "agents_list.json"
    state_file.write_text("[]", encoding="utf-8")
    stub = bin_dir / "scion"
    stub.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
if [[ "$1" == "version" ]]; then echo "scion version v0.4.0"; exit 0; fi
if [[ "$*" == *"--format json list"* ]]; then cat "{state_file}"; exit 0; fi
if [[ "$*" == *"service-accounts list"* || "$*" == *"schedule list"* || "$*" == *"project skills list"* ]]; then echo "[]"; exit 0; fi
if [[ "$*" == *"service-accounts add"* ]]; then echo '{{"id":"sa-stub-1"}}'; exit 0; fi
if [[ "$*" == *"service-accounts verify"* ]]; then echo '{{"verified":true}}'; exit 0; fi
if [[ "$*" == *"skills resolve"* || "$*" == *"templates pull"* ]]; then exit 1; fi
exit 0
""",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = {**os.environ, "HOME": str(fake_home), "PATH": _test_path(bin_dir)}
    bootstrap = kit_dir / "bootstrap" / "bootstrap-hub-project.sh"
    real_img = "us-central1-docker.pkg.dev/cust-hub/factory-images/generic-runtime@sha256:" + ("e" * 64)

    res1 = subprocess.run(
        [
            str(bootstrap), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080",
            "--landing-zone", str(lz), "--repo", str(repo), "--backup-dir", str(tmp_path / "bkp1"),
            "--harness-image-antigravity", real_img,
        ],
        env=env, capture_output=True, text=True, check=False,
    )
    assert res1.returncode == 0, res1.stderr
    calls1 = log_file.read_text(encoding="utf-8")
    assert "templates sync" in calls1 and "--name sw-coordinator" in calls1
    assert "--name sw-web-builder" not in calls1
    assert "--name sw-generic-deployer" not in calls1
    assert "sw-deployer" not in calls1
    assert "start billing-coordinator -t sw-coordinator --role full --harness-config sw-antigravity-vertex" in calls1
    assert " -w " not in calls1
    assert "--task-file" in calls1 and "coordinator-bootstrap-brief.md" in calls1

    log_file.write_text("", encoding="utf-8")
    state_file.write_text('[{"name":"billing-coordinator","phase":"running"}]', encoding="utf-8")
    res2 = subprocess.run(
        [
            str(bootstrap), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080",
            "--landing-zone", str(lz), "--repo", str(repo), "--backup-dir", str(tmp_path / "bkp2"),
            "--harness-image-antigravity", real_img,
        ],
        env=env, capture_output=True, text=True, check=False,
    )
    assert res2.returncode == 0, res2.stderr
    assert "SKIP coordinator start: billing-coordinator already exists" in res2.stdout
    assert "start billing-coordinator" not in log_file.read_text(encoding="utf-8")

    log_file.write_text("", encoding="utf-8")
    state_file.write_text("[]", encoding="utf-8")
    res3 = subprocess.run(
        [
            str(bootstrap), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080",
            "--landing-zone", str(lz), "--repo", str(repo), "--backup-dir", str(tmp_path / "bkp3"),
            "--harness-image-antigravity", real_img, "--no-start-coordinator",
        ],
        env=env, capture_output=True, text=True, check=False,
    )
    assert res3.returncode == 0, res3.stderr
    assert "COORDINATOR START SKIPPED" in res3.stdout
    assert "start billing-coordinator" not in log_file.read_text(encoding="utf-8")


def test_stage03_github_app_object_status_pre_mutation_remote_gate_and_phase_resume(tmp_path: pathlib.Path) -> None:
    """Locks in H3 (githubAppStatus object parsing), M1 (pre-mutation remote gate), M6 (opt-in broker lock), and L2 (.phase resume)."""
    kit_dir = tmp_path / "generic-kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/generic", kit_dir)
    bootstrap = kit_dir / "bootstrap/bootstrap-hub-project.sh"

    jq_err = subprocess.run(
        [
            "bash", "-c",
            """
            proj_json='{"githubInstallationId":12345,"githubAppStatus":{"state":"error","error_code":"suspended"}}'
            gh_install_id="$(jq -r '(.githubInstallationId // "") | tostring' <<< "$proj_json")"
            gh_app_state="$(jq -r '(.githubAppStatus // "") | if type == "object" then (.state // "") else tostring end' <<< "$proj_json")"
            echo "${gh_install_id}:${gh_app_state}"
            """,
        ],
        capture_output=True, text=True, check=True,
    )
    assert jq_err.stdout.strip() == "12345:error"

    lz = tmp_path / "lz.json"
    lz.write_text(
        json.dumps({
            "hub_project_id": {"value": "w1-hub"},
            "region": {"value": "us-central1"},
            "artifact_registry_url": {"value": "us-central1-docker.pkg.dev/w1-hub/imgs"},
            "inference_project_id": {"value": "w1-inf"},
            "sandbox_project_id": {"value": "w1-sbx"},
            "coordinator_sa_email": {"value": "coord@w1-inf.iam.gserviceaccount.com"},
            "worker_sa_email": {"value": "worker@w1-inf.iam.gserviceaccount.com"},
            "sandbox_deployer_sa_email": {"value": "dep@w1-sbx.iam.gserviceaccount.com"},
            "sandbox_evaluator_sa_email": {"value": "eval@w1-sbx.iam.gserviceaccount.com"},
            "sandbox_janitor_sa_email": {"value": "jan@w1-sbx.iam.gserviceaccount.com"},
            "github_wif_provider_name": {"value": "projects/123/locations/global/workloadIdentityPools/p/providers/g"},
        }),
        encoding="utf-8",
    )

    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    repo = tmp_path / "customer-repo"
    subprocess.run(["git", "clone", str(origin), str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=str(repo), check=True)
    (repo / "README.md").write_text("# App\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "remote", "set-head", "origin", "main"], cwd=str(repo), check=True, capture_output=True)

    (repo / ".factory").mkdir(parents=True)
    (repo / ".scion").mkdir(parents=True)
    (repo / ".scion/project-id").write_text("d17e9e44-3c26-404a-88c5-6ddba83820c1\n", encoding="utf-8")
    (repo / ".factory/factory.yaml").write_text(
        yaml.safe_dump(
            _v2_factory_cfg(
                slug="customer-repo",
                mode="sandbox-direct",
                deploy_target="cloud-run",
                git_flow={"base_branch": "main", "branch_pattern": "feat/<issue>-<slug>", "commit_convention": "conventional-commits", "ci_platform": "github-actions", "ci_gate": "verdict-gate"},
                kaizen={"enabled": True, "schedule_cron": "0 0 * * *", "time_zone": "America/Sao_Paulo", "coordinator_agent": "sw-coordinator"},
                intake={"enabled": True, "provider": "github", "max_concurrent_issues": 2, "release_label": "factory:ready", "hold_label": "factory:hold", "paused": False},
            )
        ),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "scion.log"
    stub = bin_dir / "scion"
    stub.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
if [[ "$1" == "version" ]]; then echo "scion version v0.4.0"; exit 0; fi
if [[ "$*" == *"service-accounts list"* || "$*" == *"schedule list"* || "$*" == *"project skills list"* ]]; then echo "[]"; exit 0; fi
if [[ "$*" == *"--format json list"* ]]; then echo '[{{"name":"sw-coordinator","projectId":"d17e9e44-3c26-404a-88c5-6ddba83820c1","phase":"suspended"}}]'; exit 0; fi
if [[ "$*" == *"service-accounts add"* ]]; then echo '{{"id":"sa-1"}}'; exit 0; fi
if [[ "$*" == *"service-accounts verify"* ]]; then echo '{{"verified":true}}'; exit 0; fi
if [[ "$*" == *"templates pull"* || "$*" == *"skills resolve"* || "$*" == *"harness-config pull"* ]]; then exit 1; fi
exit 0
""",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    env = {**os.environ, "PATH": _test_path(bin_dir), "SCION_HUB_TOKEN": ""}
    img = "us-central1-docker.pkg.dev/w1-hub/imgs/generic-antigravity@sha256:" + ("e" * 64)

    blocked = subprocess.run(
        [
            str(bootstrap), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080",
            "--landing-zone", str(lz), "--repo", str(repo),
            "--backup-dir", str(tmp_path / "bkp1"), "--harness-image-antigravity", img,
        ],
        env=env, capture_output=True, text=True, check=False,
    )
    assert blocked.returncode == 1
    assert "is not landed on origin/main" in blocked.stderr
    assert "templates sync" not in log_file.read_text(encoding="utf-8")

    subprocess.run(["git", "add", ".factory/factory.yaml"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "chore: land factory config"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=str(repo), check=True, capture_output=True)
    log_file.write_text("", encoding="utf-8")

    ok = subprocess.run(
        [
            str(bootstrap), "apply", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080",
            "--landing-zone", str(lz), "--repo", str(repo),
            "--backup-dir", str(tmp_path / "bkp2"), "--harness-image-antigravity", img, "--start-coordinator",
        ],
        env={**env, "ENFORCE_ADMIN_MANAGED_BROKERS": "true"},
        capture_output=True, text=True, check=False,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    calls = log_file.read_text(encoding="utf-8")
    assert "hub env set --project=d17e9e44-3c26-404a-88c5-6ddba83820c1 --always GOOGLE_CLOUD_PROJECT=w1-inf" in calls
    assert "hub experiments enable hub.admin_managed_brokers" in calls
    assert "hub settings set broker_policy.admin_managed_only true" in calls
    assert "scion resume sw-coordinator" in ok.stdout
    assert "GENERIC_RUNTIME_IMAGE_DIGEST" in ok.stdout
    assert 'delta_watcher_coordinator_agent     = "sw-coordinator"' in ok.stdout


@pytest.mark.regression("ADV-v0.7.0-H4")
def test_h4_read_scion_project_id_ignores_nested_keys_and_blocks_path_traversal(tmp_path: pathlib.Path) -> None:
    """Confirms YAML parser reads only hub.project_id, ignores nested keys, and rejects non-UUID traversal (H4)."""
    mod = _load_parse_hub_project()

    valid_uuid = "47b3a38e-cb10-4f06-b6ab-fed45d25f602"
    settings = tmp_path / "settings.yaml"
    settings.write_text(
        f'schema_version: "1"\nruntime:\n  gcp:\n    project_id: example-hub-project\nhub:\n  project_id: "{valid_uuid}"\n',
        encoding="utf-8",
    )
    assert mod.read_scion_project_id(settings) == valid_uuid

    traversal = tmp_path / "bad.yaml"
    traversal.write_text('hub:\n  project_id: "../../projects/other-uuid"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid hub.project_id UUID"):
        mod.read_scion_project_id(traversal)


@pytest.mark.regression("Q-02")
def test_q02_overlay_skill_re_import_soft_delete_retention_and_baseline_role(tmp_path: pathlib.Path) -> None:
    """Locks Q02-F1 (harness_renderer import re), Q02-F2 (soft_delete_retention 168h), and Q02-F3 (--role baseline)."""
    import importlib.util

    hr_path = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "harness_renderer.py"
    spec = importlib.util.spec_from_file_location("harness_renderer_q02", hr_path)
    assert spec and spec.loader
    hr_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hr_mod)

    good_dir = tmp_path / "good-conventions"
    good_dir.mkdir()
    (good_dir / "SKILL.md").write_text("# Clean conventions\nUse pytest -q.\n", encoding="utf-8")
    hr_mod.check_overlay_skill(good_dir, {"gcp-fde-guardrails"})

    bad_dir = tmp_path / "bad-conventions"
    bad_dir.mkdir()
    (bad_dir / "SKILL.md").write_text("# Bad\nLoad gh://org/repo@main\n", encoding="utf-8")
    with pytest.raises(ValueError, match="floating gh://"):
        hr_mod.check_overlay_skill(bad_dir, set())

    reconcile_sh = (REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh").read_text(encoding="utf-8")
    assert "server.hub.soft_delete_retention" in reconcile_sh
    assert "168h" in reconcile_sh

    guardrails = (REPO_ROOT / "core-gcp-fde" / "skills" / "gcp-fde-guardrails" / "SKILL.md").read_text(encoding="utf-8")
    assert "--role baseline --label work_item=" in guardrails
    for pack in ("generic", "adk", "gecx"):
        delta = (REPO_ROOT / "packs" / pack / "templates" / "coordinator" / "delta.md").read_text(encoding="utf-8")
        assert "--role baseline" in delta and "--label work_item=" in delta


@pytest.mark.regression("WAVE0-B1-W1-2A")
def test_wave0_b1_deny_unknown_policy_no_silent_downgrade_and_kaizen_default_enabled(tmp_path: pathlib.Path) -> None:
    """Locks B-1 (Stage 03 preserves fail-closed and rejects conflicts) and W1-2a (kaizen.enabled defaults true)."""
    mod = _load_parse_hub_project()
    default_cfg = mod.parse_hub_project(tmp_path, expected_pack="generic")
    assert default_cfg["kaizen"]["enabled"] is True

    kit_dir = tmp_path / "kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/generic", kit_dir)
    bootstrap = kit_dir / "bootstrap" / "bootstrap-hub-project.sh"

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "scion.log"
    fake_scion = bin_dir / "scion"
    fake_scion.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
if [[ "$1" == "version" ]]; then echo "scion v0.4.0"; exit 0; fi
if [[ "$1 $2 $3" == "hub settings get" && "$4" == "server.hub.gcp_iam_deny_unknown_policy" ]]; then
  echo "${{FAKE_HUB_DENY_POLICY:-}}"
  exit 0
fi
if [[ "$1 $2 $3" == "hub experiments list" ]]; then echo "[]"; exit 0; fi
exit 0
""",
        encoding="utf-8",
    )
    fake_scion.chmod(fake_scion.stat().st_mode | stat.S_IEXEC)

    base_env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    base_env.pop("GCP_IAM_DENY_UNKNOWN_POLICY", None)
    base_env.pop("STAGE02_OUTPUTS_JSON", None)

    s02 = tmp_path / "stage02-outputs.json"
    s02.write_text(json.dumps({"gcp_iam_deny_unknown_policy": {"value": "fail-closed"}}), encoding="utf-8")

    # 1. Stage 02 fail-closed output flows cleanly into Stage 03 platform-init.
    r1 = subprocess.run(
        [str(bootstrap), "platform-init", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080", "--stage02-outputs", str(s02)],
        env=base_env, capture_output=True, text=True, check=False,
    )
    assert r1.returncode == 0, r1.stderr
    assert "hub settings set server.hub.gcp_iam_deny_unknown_policy fail-closed --hub" in log_file.read_text(encoding="utf-8")

    # 2. Conflicting Stage 02 (fail-closed) and env (fail-open) must fail closed.
    r2 = subprocess.run(
        [str(bootstrap), "platform-init", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080", "--stage02-outputs", str(s02)],
        env={**base_env, "GCP_IAM_DENY_UNKNOWN_POLICY": "fail-open"}, capture_output=True, text=True, check=False,
    )
    assert r2.returncode != 0
    assert "Conflicting gcp_iam_deny_unknown_policy" in r2.stderr

    # 3. Without --stage02-outputs or env, an active fail-closed Hub is preserved instead of downgraded.
    log_file.write_text("", encoding="utf-8")
    r3 = subprocess.run(
        [str(bootstrap), "platform-init", "--kit", str(kit_dir), "--hub", "http://127.0.0.1:8080"],
        env={**base_env, "FAKE_HUB_DENY_POLICY": "fail-closed"}, capture_output=True, text=True, check=False,
    )
    assert r3.returncode == 0, r3.stderr
    assert "hub settings set server.hub.gcp_iam_deny_unknown_policy fail-closed --hub" in log_file.read_text(encoding="utf-8")


@pytest.mark.regression("DOGFOOD-01")
def test_dogfood_stage03_uuid_project_role_scoped_overlays_and_advisory_500_lines(tmp_path: pathlib.Path) -> None:
    """Locks DOGFOOD-01: --project UUID match, role-scoped overlay_skills injection, 500-line advisory, and tester chaining."""
    import http.server
    import threading

    mod = _load_parse_hub_project()
    proj_uuid = "550e8400-e29b-41d4-a716-446655440000"

    kit_dir = tmp_path / "kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs/generic", kit_dir)
    bootstrap = kit_dir / "bootstrap" / "bootstrap-hub-project.sh"

    repo = tmp_path / "demo-repo"
    (repo / ".factory").mkdir(parents=True)
    (repo / "skills" / "demo-repo-conventions").mkdir(parents=True)
    (repo / "skills" / "demo-repo-conventions" / "SKILL.md").write_text(
        "---\nname: demo-repo-conventions\ndescription: Repo conventions.\n---\n# Conventions\n",
        encoding="utf-8",
    )
    pw_dir = repo / "skills" / "playwright-cli"
    pw_dir.mkdir(parents=True)
    pw_lines = ["---", "name: playwright-cli", "description: Browser QA.", "---"] + [f"- step {i}" for i in range(510)]
    (pw_dir / "SKILL.md").write_text("\n".join(pw_lines) + "\n", encoding="utf-8")

    # check_overlay_skill warns on >500 lines instead of failing closed, and fails closed on frontmatter mismatch.
    warns = mod.check_overlay_skill(pw_dir, {"gcp-fde-guardrails"}, declared_roles=["qa-tester"], pack="generic")
    assert any("advisory guideline: <= 500" in w for w in warns)

    cfg = {
        "schema_version": "2",
        "slug": "demo-repo",
        "pack": "generic",
        "pack_version": "0.9.0",
        "confirmed_by": "Ana Silva",
        "mode": "sandbox-direct",
        "deploy_target": "none",
        "diversity_profile": "cross-model",
        "autonomy": "supervised",
        "git_flow": {"base_branch": "main", "branch_pattern": "feat/<issue>-<slug>", "commit_convention": "conventional-commits", "ci_platform": "none"},
        "commands": {"build": "", "lint": "ruff check .", "test": "pytest -q", "e2e": ""},
        "roster": {
            "preset": "full",
            "enabled_roles": ["coordinator", "developer", "code-reviewer", "security-auditor", "test-engineer", "qa-tester"],
            "disabled_roles": ["web-builder"],
            "max_wip": 3,
            "reviewer_replicas": 1,
        },
        "overlay_skills": [
            {"dir": "skills/demo-repo-conventions", "version": "1.0.0"},
            {"dir": "skills/playwright-cli", "version": "1.0.0", "roles": ["qa-tester", "web-builder"]},
        ],
    }
    (repo / ".factory" / "factory.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    class _HubHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith("/api/v1/projects"):
                body = json.dumps({"projects": [{"id": proj_uuid, "slug": "demo-repo"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, fmt: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _HubHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "scion.log"
    synced_yaml_copy = tmp_path / "synced-qa-agent.yaml"
    fake_scion = bin_dir / "scion"
    fake_scion.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
if [[ "$1" == "skills" && "$2" == "resolve" ]]; then exit 1; fi
if [[ "$1" == "--format" && "$3" == "project" && "$4" == "skills" && "$5" == "list" ]]; then echo "[]"; exit 0; fi
if [[ "$1" == "templates" && "$2" == "sync" && "$5" == "sw-qa-tester" ]]; then
  cp "$3/scion-agent.yaml" "{synced_yaml_copy}"
  exit 0
fi
exit 0
""",
        encoding="utf-8",
    )
    fake_scion.chmod(fake_scion.stat().st_mode | stat.S_IEXEC)

    try:
        env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "SCION_HUB_TOKEN": "synthetic-token", "FDE_PYTHON": sys.executable}
        env.pop("SCION_HUB_PROJECT_ID", None)
        res = subprocess.run(
            [
                str(bootstrap),
                "overlay-sync",
                "--kit", str(kit_dir),
                "--hub", f"http://127.0.0.1:{port}",
                "--repo", str(repo),
                "--project", proj_uuid,
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert "advisory guideline: <= 500" in res.stderr
    assert "SKIP role-scoped overlay sync (disabled in roster): sw-web-builder" in res.stdout
    log_lines = log_file.read_text(encoding="utf-8").splitlines()
    # Project-wide conventions skill is attached via `project skills add` with content-derived prerelease version, while role-scoped playwright-cli is NOT.
    assert any(
        re.search(rf"project skills add skill://scion/project/{proj_uuid}/demo-repo-conventions@1\.0\.0-c[0-9a-f]{{12}}", ln)
        for ln in log_lines
    )
    assert not any("project skills add" in ln and "playwright-cli" in ln for ln in log_lines)
    assert any("templates sync" in ln and "--name sw-qa-tester --scope project" in ln for ln in log_lines)
    synced_cfg = yaml.safe_load(synced_yaml_copy.read_text(encoding="utf-8"))
    uris = [s["uri"] for s in synced_cfg["skills"]]
    assert any(
        re.fullmatch(rf"skill://scion/project/{proj_uuid}/playwright-cli@1\.0\.0-c[0-9a-f]{{12}}", u)
        for u in uris
    ), uris
    # Source Release Kit template was NOT mutated.
    orig_cfg = yaml.safe_load((kit_dir / "templates" / "sw-qa-tester" / "scion-agent.yaml").read_text(encoding="utf-8"))
    assert all("playwright-cli" not in str(s) for s in orig_cfg["skills"])

    # Tester chaining + tester_verify_binaries + gcloud update hint stay wired in Stage 03 libs.
    ci_sh = (REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "customer_image.sh").read_text(encoding="utf-8")
    assert 'tester_base_img="${HARNESS_IMAGE_ANTIGRAVITY:-$base_img}"' in ci_sh
    assert 'tester_verify_json="$CFG_TESTER_VERIFY_BINS_JSON"' in ci_sh
    rec_sh = (REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh").read_text(encoding="utf-8")
    assert "gcloud run jobs update" in rec_sh


@pytest.mark.regression("QW-3")
def test_qw3_stage03_auto_kit_auto_hub_apply_dry_run_and_experiments_ssot(tmp_path: pathlib.Path) -> None:
    """Locks QW-3 smart defaults (auto --kit, --hub from --stage02-outputs, apply --dry-run) and compat.yaml experiments_required."""
    from tests.helpers.fake_cli import create_fake_scion

    kit_dir = tmp_path / "release-kit"
    manifest = build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / "generic", kit_dir)
    assert manifest["scion_experiments_required"] == ["lifecycle.never_suspend"]

    # Stamp placeholder image so preflight passes inside the Release Kit.
    digest = "us-central1-docker.pkg.dev/demo/repo/generic-antigravity-runtime@sha256:" + ("a" * 64)
    hc_cfg = kit_dir / "harness-configs" / "sw-antigravity-vertex" / "config.yaml"
    hc_cfg.write_text(hc_cfg.read_text(encoding="utf-8").replace("us-central1-docker.pkg.dev/REPLACE_HUB_PROJECT/REPLACE_AR_REPO/REPLACE_PACK_RUNTIME", digest), encoding="utf-8")

    s02_json = tmp_path / "stage02-outputs.json"
    s02_json.write_text(json.dumps({"hub_url": {"value": "https://hub.example.test"}}), encoding="utf-8")

    log_file = tmp_path / "scion.log"
    fake_bin = tmp_path / "bin"
    create_fake_scion(fake_bin, version="v0.4.0", log_file=log_file)

    env = {**os.environ, "PATH": _test_path(fake_bin), "FDE_PYTHON": sys.executable}
    proc = subprocess.run(
        [
            "bash",
            str(kit_dir / "bootstrap" / "bootstrap-hub-project.sh"),
            "apply",
            "--dry-run",
            "--stage02-outputs",
            str(s02_json),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "=== PLAN: Pack Templates" in proc.stdout
    assert "APPLY COMPLETE." not in proc.stdout
    calls = log_file.read_text(encoding="utf-8")
    assert "templates sync" not in calls
    assert "--hub https://hub.example.test" in calls
