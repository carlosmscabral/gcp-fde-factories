"""Stage 03 stage-release-kit.sh staging, mirror digests, serviceusage retries, and pack eval-runner tests."""
from __future__ import annotations

import json
import os
import pathlib
import stat
import subprocess
from typing import Any

import pytest

from scripts.lib.release_kit import build_release_kit
from tests.helpers.fake_cli import write_executable
from tests.helpers.paths import REPO_ROOT


def test_all_three_eval_runners_reject_bad_pr_and_delegate_under_flock(tmp_path: pathlib.Path) -> None:
    """Confirms adk, gecx, and generic eval runners validate --pr-number and forward args under flock."""
    for rel, bad_args in (
        ("packs/adk/scripts/adk-eval-runner.sh", ["--pr-number", "abc;rm"]),
        ("packs/gecx/scripts/gecx-eval-runner.sh", ["--pr-number=notanint"]),
        ("packs/generic/scripts/generic-eval-runner.sh", ["--pr-number", "../1"]),
    ):
        env = dict(os.environ)
        env["ADK_LOCK_DIR"] = str(tmp_path / "locks")
        env["SCION_SCRATCHPAD_DIR"] = str(tmp_path / "scratch")
        env["GENERIC_LOCK_DIR"] = str(tmp_path / "locks")
        proc = subprocess.run(
            ["bash", str(REPO_ROOT / rel), *bad_args],
            env=env, text=True, capture_output=True, timeout=15,
        )
        assert proc.returncode == 2, f"{rel} should exit 2 on invalid PR, got {proc.returncode}: {proc.stderr}"

    fake_dir = tmp_path / "generic-scripts"
    fake_dir.mkdir()
    runner_copy = fake_dir / "generic-eval-runner.sh"
    runner_copy.write_text((REPO_ROOT / "packs/generic/scripts/generic-eval-runner.sh").read_text(encoding="utf-8"), encoding="utf-8")
    runner_copy.chmod(runner_copy.stat().st_mode | stat.S_IXUSR)
    write_executable(
        fake_dir / "generic_sandbox_gate.py",
        "#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n",
    )
    env = dict(os.environ, GENERIC_LOCK_DIR=str(tmp_path / "glocks"))
    res_pos = subprocess.run(["bash", str(runner_copy), "/tmp/my-repo"], env=env, text=True, capture_output=True, timeout=15)
    assert res_pos.returncode == 0
    assert json.loads(res_pos.stdout) == ["--repo", "/tmp/my-repo", "--level", "2"]

    res_flags = subprocess.run(
        ["bash", str(runner_copy), "--repo", "/tmp/r2", "--level", "1", "--pr-number", "42", "--teardown"],
        env=env, text=True, capture_output=True, timeout=15,
    )
    assert res_flags.returncode == 0
    assert json.loads(res_flags.stdout) == ["--repo", "/tmp/r2", "--level", "1", "--pr-number", "42", "--teardown"]


def test_stage_release_kit_mirror_mode_stamps_manifest_and_hc_suffix(
    tmp_path: pathlib.Path, clone_release_kit: Any
) -> None:
    """Confirms stage-release-kit.sh --mode mirror verifies gcrane digests and stamps manifest + harness configs."""
    kit_dir = clone_release_kit("generic", "generic-kit")
    manifest_path = kit_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    src_digest = "a" * 64
    for img_key in list(manifest["images"]):
        manifest["images"][img_key] = f"us-central1-docker.pkg.dev/source-hub/factory-images/{img_key}@sha256:{src_digest}"
    manifest["images"]["generic-antigravity-runtime"] = (
        f"us-central1-docker.pkg.dev/source-hub/factory-images/generic-antigravity-runtime@sha256:{src_digest}"
    )
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    fake_bin = tmp_path / "bin"
    write_executable(
        fake_bin / "gcrane",
        f"""#!/usr/bin/env bash
set -euo pipefail
if [[ "${{1:-}}" == "cp" || "${{1:-}}" == "copy" ]]; then
  exit 0
fi
if [[ "${{1:-}}" == "digest" ]]; then
  echo "sha256:{src_digest}"
  exit 0
fi
exit 1
""",
    )
    lz_json = tmp_path / "landing-zone.json"
    lz_json.write_text(
        json.dumps(
            {
                "hub_project_id": {"value": "cust-hub-01"},
                "artifact_registry_url": {"value": "us-central1-docker.pkg.dev/cust-hub-01/factory-images"},
                "region": {"value": "us-central1"},
            }
        ),
        encoding="utf-8",
    )
    env = dict(os.environ, PATH=f"{fake_bin}:{os.environ.get('PATH', '')}")
    proc = subprocess.run(
        [
            "bash",
            str(REPO_ROOT / "deploy/03-hub-bootstrap/stage-release-kit.sh"),
            "--kit", str(kit_dir),
            "--landing-zone", str(lz_json),
            "--mode", "mirror",
        ],
        env=env, text=True, capture_output=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    updated = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_ref = f"us-central1-docker.pkg.dev/cust-hub-01/factory-images/generic-runtime@sha256:{src_digest}"
    assert updated["images"]["generic-runtime"] == expected_ref
    hc_cfg = (kit_dir / "harness-configs" / "sw-antigravity-vertex" / "config.yaml").read_text(encoding="utf-8")
    assert f"generic-antigravity-runtime@sha256:{src_digest}" in hc_cfg


@pytest.mark.regression("HC03-F1")
def test_stage_release_kit_routes_staging_and_avoids_cloud_logging_only_conflict() -> None:
    """Verifies HC03-F1 and HC04-F4: stage-release-kit.sh routes --gcs-source-staging-dir without conflicting --gcs-log-dir."""
    cb_yaml = (REPO_ROOT / "deploy/03-hub-bootstrap/cloudbuild.yaml").read_text(encoding="utf-8")
    script = (REPO_ROOT / "deploy/03-hub-bootstrap/stage-release-kit.sh").read_text(encoding="utf-8")
    assert "CLOUD_LOGGING_ONLY" in cb_yaml
    assert "sandbox_staging_bucket" in script
    assert "--gcs-source-staging-dir=" in script
    assert "--gcs-log-dir=" not in script


@pytest.mark.regression("HC08-F1")
def test_hc08_f1_stage_release_kit_retries_transient_serviceusage_only(tmp_path: pathlib.Path) -> None:
    """stage-release-kit.sh retries transient serviceusage propagation errors and fails fast on real errors."""
    kit_dir = tmp_path / "kit"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / "generic", kit_dir)
    lz = tmp_path / "lz.json"
    lz.write_text(
        json.dumps({
            "hub_project_id": {"value": "cust-hub"},
            "region": {"value": "us-central1"},
            "artifact_registry_url": {"value": "us-central1-docker.pkg.dev/cust-hub/factory-images"},
            "release_builder_sa_email": {"value": "builder@cust-hub.iam.gserviceaccount.com"},
            "sandbox_staging_bucket": {"value": "cust-hub-staging"},
        }),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    count_file = tmp_path / "gcloud_calls.txt"
    mode_file = tmp_path / "gcloud_mode.txt"

    gcloud_stub = bin_dir / "gcloud"
    gcloud_stub.write_text(
        f"""#!/usr/bin/env bash
if [[ "$*" == *"builds submit"* ]]; then
  n=0
  [[ -f "{count_file}" ]] && n="$(cat "{count_file}")"
  n=$((n + 1))
  echo "$n" > "{count_file}"
  mode="$(cat "{mode_file}")"
  if [[ "$mode" == "transient" && "$n" -eq 1 ]]; then
    echo "ERROR: (gcloud.builds.submit) PERMISSION_DENIED: serviceusage.services.use Propagation of the new permission" >&2
    exit 1
  fi
  if [[ "$mode" == "hard_fail" ]]; then
    echo "ERROR: Dockerfile syntax error" >&2
    exit 1
  fi
  exit 0
fi
if [[ "$*" == *"artifacts docker images describe"* ]]; then
  echo "sha256:{'a' * 64}"
  exit 0
fi
exit 0
""",
        encoding="utf-8",
    )
    gcloud_stub.chmod(gcloud_stub.stat().st_mode | stat.S_IXUSR)

    sleep_stub = bin_dir / "sleep"
    sleep_stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    sleep_stub.chmod(sleep_stub.stat().st_mode | stat.S_IXUSR)

    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    stage_sh = str(kit_dir / "bootstrap" / "stage-release-kit.sh")

    mode_file.write_text("transient", encoding="utf-8")
    res_ok = subprocess.run(
        [stage_sh, "--mode", "rebuild", "--ci-only", "--kit", str(kit_dir), "--landing-zone", str(lz)],
        env=env, capture_output=True, text=True, check=False,
    )
    assert res_ok.returncode == 0, res_ok.stderr
    assert count_file.read_text(encoding="utf-8").strip() == "2"
    assert "Transient Service Usage" in res_ok.stderr

    count_file.write_text("0", encoding="utf-8")
    mode_file.write_text("hard_fail", encoding="utf-8")
    res_fail = subprocess.run(
        [stage_sh, "--mode", "rebuild", "--ci-only", "--kit", str(kit_dir), "--landing-zone", str(lz)],
        env=env, capture_output=True, text=True, check=False,
    )
    assert res_fail.returncode != 0
    assert count_file.read_text(encoding="utf-8").strip() == "1"

    # Q07-F2 / INV-24: default rebuild auto-loads pinned GHCR antigravity digest from kit compat.yaml (--with-claude loads claude).
    dry = subprocess.run(
        [stage_sh, "--mode", "rebuild", "--with-claude", "--kit", str(kit_dir), "--landing-zone", str(lz), "--dry-run"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert dry.returncode == 0, dry.stderr
    assert "ghcr.io/homebrew-scion/scion-antigravity@sha256:" in dry.stdout
    assert "ghcr.io/homebrew-scion/scion-claude@sha256:" in dry.stdout


@pytest.mark.regression("Q10-GA2")
def test_release_kit_bundles_deploy_modules_for_offline_stage02_init(tmp_path: pathlib.Path) -> None:
    """Ensures Release Kits bundle deploy/modules so Stage 02 lite-vm resolves ../../modules/delta-watcher."""
    from scripts.lib.release_kit import build_release_kit

    kit_dir = tmp_path / "kit-generic"
    build_release_kit(REPO_ROOT, REPO_ROOT / "packs" / "generic", kit_dir)
    assert (kit_dir / "deploy" / "modules" / "delta-watcher" / "main.tf").is_file()
    assert (kit_dir / "deploy" / "02-factory-runtime" / "lite-vm" / "delta_watcher.tf").is_file()

