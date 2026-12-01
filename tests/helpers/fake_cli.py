"""Shared fake CLI builders for Scion and gcloud subprocess tests.

Centralizes contract-backed mock executables so individual test files avoid duplicating brittle
shell-script stubs across Stage 03, Kaizen, and onboarding suites.
"""
from __future__ import annotations

import pathlib
import stat


def write_executable(path: pathlib.Path, script: str) -> pathlib.Path:
    """Writes a UTF-8 executable script with 0755 permissions and returns its path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def create_fake_scion(
    bin_dir: pathlib.Path,
    *,
    version: str = "v0.4.0-preview.5",
    experiments_json: str = '[{"name": "lifecycle.never_suspend", "enabled": true}]',
    usage_json: str = '{"totals": {"input_tokens": 1200, "output_tokens": 300, "api_calls": 4}}',
    doctor_json: str = '{"formatVersion": 2, "status": "pass", "hub": {"version": "v0.4.0-preview.5"}}',
    log_file: pathlib.Path | None = None,
) -> pathlib.Path:
    """Creates a contract-compliant fake `scion` binary in bin_dir for offline subprocess tests."""
    log_line = f'printf "%s\\n" "$*" >> "{log_file}"\n' if log_file else ""
    script = f"""#!/usr/bin/env bash
set -euo pipefail
{log_line}
if [[ "${{1:-}}" == "version" ]]; then
  echo "scion {version}"
  exit 0
fi
if [[ "${{1:-}}" == "help" && "${{2:-}}" == "start" ]]; then
  echo "Flags: --never-suspend --service-account --harness-config -t"
  exit 0
fi
if [[ "${{1:-}}" == "hub" && "${{2:-}}" == "experiments" && "${{3:-}}" == "list" ]]; then
  echo '{experiments_json}'
  exit 0
fi
if [[ "${{1:-}}" == "usage" ]]; then
  echo '{usage_json}'
  exit 0
fi
if [[ "${{1:-}}" == "doctor" ]]; then
  echo '{doctor_json}'
  exit 0
fi
echo "{{}}"
"""
    return write_executable(bin_dir / "scion", script)
