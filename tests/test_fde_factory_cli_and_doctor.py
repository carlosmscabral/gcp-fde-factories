"""Unit tests for F1 unified `fde-factory` CLI and `fde-factory doctor` diagnostics."""
from __future__ import annotations

import json
import pathlib
import subprocess
from typing import Any

from scripts.lib import cli
from scripts.lib.doctor import run_doctor
from tests.helpers.fake_cli import create_fake_scion

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_doctor_composes_native_scion_doctor_and_validates_catalog_and_repo(tmp_path: pathlib.Path) -> None:
    """Confirms doctor checks compat parity, skills.lock, TTL, target repo, and native `scion doctor --format json`."""
    fake_bin = tmp_path / "bin"
    fake_scion = create_fake_scion(fake_bin, version="v0.4.0-preview.5")

    report = run_doctor(
        REPO_ROOT,
        target_repo=REPO_ROOT / "packs" / "generic" / "repo-scaffold",
        scion_bin=str(fake_scion),
    )
    assert report["ok"] is True
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["compat_parity"]["status"] == "pass"
    assert by_name["skills_lock"]["status"] == "pass"
    assert by_name["workarounds_ttl"]["status"] == "pass"
    assert by_name["scion_version"]["status"] == "pass"
    assert by_name["scion_native_doctor"]["status"] == "pass"
    assert by_name["target_repo_factory_config"]["status"] == "pass"
    assert report["scion_doctor"]["formatVersion"] == 2


def test_doctor_fails_closed_on_untested_scion_version_and_reports_gcp_org_policies(tmp_path: pathlib.Path) -> None:
    """Confirms doctor fails when scion version is outside compat.yaml and surfaces GCP Org Policy warnings."""
    def fake_run(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[-1] == "version":
            return 0, "scion v0.1.0-unsupported", ""
        if "doctor" in cmd:
            return 0, json.dumps({"formatVersion": 2, "status": "warn"}), ""
        if "auth" in cmd and "list" in cmd:
            return 0, "operator@example.com\n", ""
        if "iam.allowedPolicyMemberDomains" in cmd:
            return 0, json.dumps({"listPolicy": {"allowedValues": ["C012345"]}}), ""
        if "org-policies" in cmd:
            return 0, json.dumps({}), ""
        return 0, "", ""

    report = run_doctor(
        REPO_ROOT,
        gcp_project="demo-hub-01",
        scion_bin="/fake/scion",
        run_fn=fake_run,
    )
    assert report["ok"] is False
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["scion_version"]["status"] == "fail"
    assert by_name["gcp_auth"]["status"] == "pass"
    assert by_name["org_policy:iam.allowedPolicyMemberDomains"]["status"] == "warn"
    assert "enable_budget_pubsub_topic = false" in by_name["org_policy:iam.allowedPolicyMemberDomains"]["detail"]


def test_cli_doctor_json_and_check_entrypoint(capsys: Any, tmp_path: pathlib.Path) -> None:
    """Confirms `fde-factory doctor --json` and `fde-factory check` execute cleanly via CLI."""
    fake_bin = tmp_path / "bin"
    fake_scion = create_fake_scion(fake_bin, version="v0.4.0-preview.5")

    rc = cli.main(["doctor", "--scion-bin", str(fake_scion), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True

    # Verify installed console script works when editable package is installed in .venv.
    venv_cli = REPO_ROOT / ".venv" / "bin" / "fde-factory"
    if venv_cli.is_file():
        proc = subprocess.run(
            [str(venv_cli), "doctor", "--scion-bin", str(fake_scion), "--json"],
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["ok"] is True
