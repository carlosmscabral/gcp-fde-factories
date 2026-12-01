"""Behavioral coverage tests for eval-runner scripts, stage-release-kit.sh, audit-silent-403.py, and CLI utilities.

Closes Wave 2 coverage blind spots across all 3 pack eval runners (flock, PR validation, passthrough),
stage-release-kit.sh mirror mode with hc_suffix stamping and digest validation, paginated audit-silent-403.py,
budget-check.py, sanitize-public-check.py, and render-hillclimbing-report.py.
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import stat
import subprocess
import sys
from typing import Any

import pytest

from tests.helpers.fake_cli import write_executable

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
PY_BIN = sys.executable


def _load_script(name: str, rel: str) -> Any:
    """Loads a top-level executable Python script by repository-relative path."""
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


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
            env=env,
            text=True,
            capture_output=True,
            timeout=15,
        )
        assert proc.returncode == 2, f"{rel} should exit 2 on invalid PR, got {proc.returncode}: {proc.stderr}"

    # Verify generic-eval-runner.sh supports both legacy positional repo arg and flag passthrough.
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
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert res_flags.returncode == 0
    assert json.loads(res_flags.stdout) == ["--repo", "/tmp/r2", "--level", "1", "--pr-number", "42", "--teardown"]


def test_audit_silent_403_pagination_classification_and_cli_exit_codes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Confirms audit-silent-403.py follows nextPageToken across pages, honors allowlists, and exits 0/1."""
    mod = _load_script("audit_silent_403_v080", "scripts/audit-silent-403.py")
    seen_tokens: list[str] = []

    class FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def fake_urlopen(req: Any, timeout: float = 30) -> FakeResp:
        body = json.loads(req.data.decode("utf-8"))
        tok = body.get("pageToken", "")
        seen_tokens.append(tok)
        if not tok:
            return FakeResp(
                {
                    "entries": [
                        {"timestamp": "2026-12-01T10:00:00Z", "textPayload": "negative-probe expected 403 Forbidden"}
                    ],
                    "nextPageToken": "PAGE-2",
                }
            )
        return FakeResp(
            {
                "entries": [
                    {
                        "timestamp": "2026-12-01T10:01:00Z",
                        "severity": "ERROR",
                        "textPayload": "Failed to export spans: PERMISSION_DENIED",
                    }
                ]
            }
        )

    raw = mod.fetch_project_denial_entries("demo-hub", "2026-12-01T09:00:00Z", "tok", opener=fake_urlopen)
    assert len(raw) == 2 and seen_tokens == ["", "PAGE-2"]

    findings = mod.classify_log_entries(raw)
    assert len(findings) == 1
    assert "Failed to export spans" in findings[0]["message"]

    # CLI exits 1 on unexpected denials and 0 when clean.
    monkeypatch.setattr(mod, "_resolve_token", lambda _: "tok")
    monkeypatch.setattr(mod, "fetch_project_denial_entries", lambda proj, since, tok: raw)
    assert mod.main(["--projects", "demo-hub"]) == 1
    assert json.loads(capsys.readouterr().out)["total_unexpected_denials"] == 1

    monkeypatch.setattr(mod, "fetch_project_denial_entries", lambda proj, since, tok: [])
    assert mod.main(["--projects", "demo-hub"]) == 0
    assert json.loads(capsys.readouterr().out)["total_unexpected_denials"] == 0


def test_stage_release_kit_mirror_mode_stamps_manifest_and_hc_suffix(
    tmp_path: pathlib.Path, clone_release_kit: Any
) -> None:
    """Confirms stage-release-kit.sh --mode mirror verifies gcrane digests and stamps manifest + harness configs."""
    kit_dir = clone_release_kit("generic", "generic-kit")
    # Replace REPLACE_HUB_PROJECT placeholder in kit manifest so mirror mode proceeds.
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
            "--kit",
            str(kit_dir),
            "--landing-zone",
            str(lz_json),
            "--mode",
            "mirror",
        ],
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    updated = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_ref = f"us-central1-docker.pkg.dev/cust-hub-01/factory-images/generic-runtime@sha256:{src_digest}"
    assert updated["images"]["generic-runtime"] == expected_ref
    hc_cfg = (kit_dir / "harness-configs" / "sw-antigravity-vertex" / "config.yaml").read_text(encoding="utf-8")
    assert f"generic-antigravity-runtime@sha256:{src_digest}" in hc_cfg


def test_utility_cli_scripts_execute_cleanly(tmp_path: pathlib.Path) -> None:
    """Confirms budget-check.py, sanitize-public-check.py, and render-hillclimbing-report.py run cleanly."""
    r1 = subprocess.run(
        [PY_BIN, str(REPO_ROOT / "scripts/budget-check.py"), "--pack", "packs/generic"],
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert r1.returncode == 0, r1.stderr
    assert "roles" in json.loads(r1.stdout)

    r2 = subprocess.run(
        [PY_BIN, str(REPO_ROOT / "scripts/sanitize-public-check.py")],
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert r2.returncode == 0, r2.stderr

    out_html = tmp_path / "hc-dashboard.html"
    r3 = subprocess.run(
        [
            PY_BIN,
            str(REPO_ROOT / "scripts/render-hillclimbing-report.py"),
            "--ledger",
            str(REPO_ROOT / "docs/hillclimbing-runs.jsonl"),
            "--out",
            str(out_html),
        ],
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert r3.returncode == 0, r3.stderr
    assert out_html.is_file() and "HC-" in out_html.read_text(encoding="utf-8")
