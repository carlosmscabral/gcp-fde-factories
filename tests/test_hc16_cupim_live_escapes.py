"""Regression tests locking all live GCP HC-16 (cupim v0.8.0) escapes.

Locks HC16-F1 (shallow-path container import in sandbox_janitor.py),
HC16-F2 (HTTPS SCION_SERVER_BASE_URL required by Scion v0.4.0-preview.5),
HC16-F3 (automatic factory virtualenv resolution in bootstrap-hub-project.sh),
and HC16-F4 (deferred Kaizen schedule when --no-start-coordinator skips cold coordinator).
"""
from __future__ import annotations

import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


class TestHC16CupimLiveEscapes(unittest.TestCase):
    """Verifies every HC-16 live mock-to-reality escape remains locked against regression."""

    def test_hc16_f1_sandbox_janitors_guard_shallow_container_parents(self) -> None:
        """All three pack sandbox_janitor.py scripts must guard parents[3] for /opt/<pack>/ layout."""
        janitors = [
            REPO_ROOT / "packs" / "generic" / "scripts" / "sandbox_janitor.py",
            REPO_ROOT / "packs" / "adk" / "scripts" / "sandbox_janitor.py",
            REPO_ROOT / "packs" / "gecx" / "scripts" / "sandbox_janitor.py",
        ]
        for script_path in janitors:
            src = script_path.read_text(encoding="utf-8")
            self.assertNotIn(
                "parents[3]",
                src.replace("_PARENTS[3]", ""),
                f"{script_path} must guard parents[3] with len(_PARENTS) > 3",
            )
            self.assertIn("len(_PARENTS) > 3", src, f"{script_path} must check len(_PARENTS) > 3")

        # Also assert every pack Dockerfile smoke-tests its sandbox_janitor.py during docker build.
        for pack in ("generic", "adk", "gecx"):
            df = (REPO_ROOT / "packs" / pack / "Dockerfile").read_text(encoding="utf-8")
            self.assertIn("sandbox_janitor.py --help", df, f"packs/{pack}/Dockerfile must smoke-test sandbox_janitor.py")

    def test_hc16_f1_janitor_runs_from_shallow_tmp_dir(self) -> None:
        """Copied sandbox_janitor.py + janitor_common.py must execute --help from a depth-2 temp directory."""
        common_src = REPO_ROOT / "core-gcp-fde" / "scripts" / "janitor_common.py"
        with tempfile.TemporaryDirectory(prefix="hc16j_", dir="/tmp") as tmp:
            tmp_dir = pathlib.Path(tmp)
            (tmp_dir / "janitor_common.py").write_text(common_src.read_text(encoding="utf-8"), encoding="utf-8")
            for pack in ("generic", "adk", "gecx"):
                src = REPO_ROOT / "packs" / pack / "scripts" / "sandbox_janitor.py"
                dst = tmp_dir / f"{pack}_janitor.py"
                dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
                res = subprocess.run(
                    [sys.executable, str(dst), "--help"],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=15,
                    env={**os.environ, "PYTHONPATH": str(tmp_dir)},
                )
                self.assertEqual(res.returncode, 0, f"{pack} janitor failed at shallow depth: {res.stderr}")

    def test_hc16_f2_cloud_init_uses_https_base_url(self) -> None:
        """Lite-VM cloud-init must default SCION_SERVER_BASE_URL to https:// for Scion v0.4.0-preview.5+."""
        tpl = (REPO_ROOT / "deploy" / "02-factory-runtime" / "lite-vm" / "cloud-init.tftpl").read_text(encoding="utf-8")
        self.assertIn('https://${name_prefix}-hub-vm.internal:8080', tpl)
        self.assertNotIn('http://${name_prefix}-hub-vm.internal:8080', tpl)

    def test_hc16_f3_stage03_prefers_factory_venv(self) -> None:
        """bootstrap-hub-project.sh must resolve .venv or /opt/gcp-fde/.venv when system python3 lacks deps."""
        script = (REPO_ROOT / "deploy" / "03-hub-bootstrap" / "bootstrap-hub-project.sh").read_text(encoding="utf-8")
        self.assertIn("import yaml, jsonschema", script)
        self.assertIn(".venv/bin", script)
        self.assertIn("/opt/gcp-fde/.venv/bin", script)

    def test_hc16_f4_kaizen_schedule_defers_when_coordinator_skipped_and_absent(self) -> None:
        """ensure_kaizen_schedule must defer cleanly on cold --no-start-coordinator and create when agent exists."""
        reconcile_sh = REPO_ROOT / "deploy" / "03-hub-bootstrap" / "lib" / "hub_reconcile.sh"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = pathlib.Path(tmp)
            stub_bin = tmp_dir / "bin"
            stub_bin.mkdir()
            calls_log = tmp_dir / "scion_calls.log"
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

            # Case 1: coordinator skipped AND absent -> must defer without calling schedule create-recurring.
            res_skip = subprocess.run(
                [
                    "bash",
                    "-euo",
                    "pipefail",
                    "-c",
                    f"""
source "{reconcile_sh}"
HUB_URL="http://127.0.0.1:18080"
PROJ_FLAGS=(--project p1)
COORDINATOR_START_SKIPPED="true"
ensure_kaizen_schedule "sw" "true" "0 23 * * *" "America/Sao_Paulo" "sw-coordinator" "false" "false" "false"
""",
                ],
                capture_output=True,
                text=True,
                check=False,
                env={**base_env, "STUB_AGENTS_JSON": "[]"},
            )
            self.assertEqual(res_skip.returncode, 0, res_skip.stderr)
            self.assertIn("SKIP schedule:", res_skip.stdout)
            self.assertNotIn("schedule create-recurring", calls_log.read_text(encoding="utf-8"))

            # Case 2: coordinator skipped BUT already exists on Hub -> must still reconcile schedule.
            calls_log.write_text("", encoding="utf-8")
            res_run = subprocess.run(
                [
                    "bash",
                    "-euo",
                    "pipefail",
                    "-c",
                    f"""
source "{reconcile_sh}"
HUB_URL="http://127.0.0.1:18080"
PROJ_FLAGS=(--project p1)
COORDINATOR_START_SKIPPED="true"
ensure_kaizen_schedule "sw" "true" "0 23 * * *" "America/Sao_Paulo" "sw-coordinator" "false" "false" "false"
""",
                ],
                capture_output=True,
                text=True,
                check=False,
                env={**base_env, "STUB_AGENTS_JSON": '[{"name":"sw-coordinator"}]'},
            )
            self.assertEqual(res_run.returncode, 0, res_run.stderr)
            self.assertIn("SCHEDULED KAIZEN:", res_run.stdout)
            self.assertIn("schedule create-recurring", calls_log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
