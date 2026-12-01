"""Tests for ADR-021 / INV-21: Upstream-first FinOps Tokenomics and Scheduled Sandbox Janitor.

Covers native `scion usage --json` Kaizen collection, clean degradation when disabled,
GCE Metadata Server ADC token resolution across all 3 pack Janitor scripts, and Stage 01/02
Terraform invariants (`INV-04`, `INV-06`, `INV-21`).
"""
from __future__ import annotations

import importlib.util
import io
import json
import pathlib
from unittest import mock

import pytest

from scripts.lib.kaizen_collector import build_kaizen_snapshot, write_validated_snapshot
from scripts.lib.kaizen_usage import collect_tokenomics_usage

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SNAPSHOT_SCHEMA = REPO_ROOT / "schemas" / "kaizen-snapshot.schema.json"


def _load_script_module(rel_path: str, name: str):
    """Loads a standalone pack script module by relative path for deterministic unit testing."""
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_kaizen_collects_native_scion_tokenomics_usage_and_validates(tmp_path: pathlib.Path) -> None:
    """Confirms `scion usage --since 7d --by model --json` populates hub_metrics.tokenomics_usage."""
    seen_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], cwd: pathlib.Path | None) -> tuple[int, str, str]:
        seen_cmds.append(cmd)
        if cmd[:2] == ["scion", "usage"]:
            return 0, json.dumps({
                "window": "7d",
                "totals": {"inputTokens": 45000, "outputTokens": 12000, "apiCalls": 18},
                "rows": [{"model": "gemini-2.5-pro", "inputTokens": 45000, "outputTokens": 12000}],
            }), ""
        if cmd[:4] == ["scion", "--format", "json", "list"]:
            return 0, "[]", ""
        return 127, "", "not found"

    def fake_http(url: str, headers: dict[str, str]) -> tuple[int, dict]:
        return 200, {"totalTokens": 57000, "mostUsedTools": []}

    snap = build_kaizen_snapshot(
        hub_url="http://127.0.0.1:8080",
        project_id="proj-alpha",
        agent_token="tok-abc",
        include_drift=False,
        http_get=fake_http,
        run_cmd=fake_run,
    )
    out = tmp_path / "snapshot.json"
    assert write_validated_snapshot(snap, out, SNAPSHOT_SCHEMA) == []
    assert snap["hub_metrics"]["tokenomics_usage"]["totals"]["apiCalls"] == 18
    assert any(
        c[:7] == ["scion", "usage", "--since", "7d", "--by", "model", "--json"]
        and "--project" in c
        and "proj-alpha" in c
        for c in seen_cmds
    )


def test_kaizen_tokenomics_degrades_cleanly_when_disabled_or_missing() -> None:
    """Confirms disabled `tokenomics.usage_ledger` or missing `scion` returns None with 0 errors."""
    status_off, data_off, errs_off = collect_tokenomics_usage(
        "http://127.0.0.1:8080",
        "proj-1",
        run_cmd=lambda cmd, cwd: (1, "", "Error: tokenomics.usage_ledger experiment is not enabled on Hub"),
    )
    assert status_off == "skipped"
    assert data_off is None
    assert errs_off == []

    status_missing, data_missing, errs_missing = collect_tokenomics_usage(
        "http://127.0.0.1:8080",
        run_cmd=lambda cmd, cwd: (127, "", "scion not found"),
    )
    assert status_missing == "skipped"
    assert data_missing is None
    assert errs_missing == []


@pytest.mark.parametrize(
    ("script_rel", "env_key"),
    [
        ("packs/gecx/scripts/sandbox_janitor.py", "GECX_JANITOR_OAUTH_TOKEN"),
        ("packs/adk/scripts/sandbox_janitor.py", "ADK_JANITOR_OAUTH_TOKEN"),
        ("packs/generic/scripts/sandbox_janitor.py", "GENERIC_JANITOR_OAUTH_TOKEN"),
    ],
)
def test_sandbox_janitors_fail_closed_without_token_and_support_cloud_run_metadata(
    monkeypatch: pytest.MonkeyPatch,
    script_rel: str,
    env_key: str,
) -> None:
    """Confirms Janitor scripts never touch metadata locally unless --use-metadata-token or CLOUD_RUN_JOB is set."""
    mod = _load_script_module(script_rel, f"janitor_{env_key.lower()}")
    monkeypatch.delenv(env_key, raising=False)
    monkeypatch.delenv("JANITOR_TOKEN", raising=False)
    monkeypatch.delenv("CLOUD_RUN_JOB", raising=False)

    with mock.patch.object(mod, "fetch_metadata_token", side_effect=AssertionError("must not call metadata locally")):
        assert mod._resolve_token(use_metadata=False) == ""

    def fake_urlopen(req, timeout=5):
        assert req.get_header("Metadata-flavor") == "Google"
        resp = mock.MagicMock()
        resp.__enter__.return_value = io.BytesIO(json.dumps({"access_token": "meta-adc-token"}).encode("utf-8"))
        resp.__exit__.return_value = False
        return resp

    with mock.patch.object(mod._jc.urllib.request, "urlopen", side_effect=fake_urlopen):
        assert mod._resolve_token(use_metadata=True) == "meta-adc-token"
        monkeypatch.setenv("CLOUD_RUN_JOB", "hc16-generic-janitor")
        assert mod._resolve_token(use_metadata=False) == "meta-adc-token"


def test_scheduled_janitor_terraform_and_adr021_invariants() -> None:
    """Verifies INV-04, INV-06, and INV-21 across Stage 01/02 Terraform and ADR-021."""
    s1_vars = (REPO_ROOT / "deploy/01-landing-zone/variables.tf").read_text(encoding="utf-8")
    s1_jan = (REPO_ROOT / "deploy/01-landing-zone/scheduled_janitor.tf").read_text(encoding="utf-8")
    s1_finops = (REPO_ROOT / "deploy/01-landing-zone/finops.tf").read_text(encoding="utf-8")
    s1_iam_hub = (REPO_ROOT / "deploy/01-landing-zone/iam_hub.tf").read_text(encoding="utf-8")
    s1_iam_inf = (REPO_ROOT / "deploy/01-landing-zone/iam_inference.tf").read_text(encoding="utf-8")
    s2_vars = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/variables.tf").read_text(encoding="utf-8")
    s2_jan = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/scheduled_janitor.tf").read_text(encoding="utf-8")

    # Opt-in default false in both stages.
    assert 'variable "enable_scheduled_janitor"' in s1_vars
    assert 'variable "enable_scheduled_janitor"' in s2_vars

    # INV-21: Stage 01 finops.tf stays scoped to CFO USD alerts (no billing-driven IAM kill-switch).
    assert "google_cloudfunctions" not in s1_finops
    assert "google_cloud_run" not in s1_finops
    assert "ADR-021" in s1_finops

    # INV-04: sandbox_janitor stays outside Hub token minting and Coordinator actAs.
    assert "google_service_account.sandbox_janitor" not in s1_iam_hub
    assert "google_service_account.sandbox_janitor" not in s1_iam_inf
    assert "scion_hub" not in s1_jan
    assert "coordinator" not in s1_jan
    assert "roles/iam.serviceAccountTokenCreator" in s1_jan
    assert "sandbox_janitor_invoker" in s1_jan

    # INV-06 + Cloud Run v2 Job + Cloud Scheduler OAuth2 :run endpoint.
    assert 'variable "scheduled_janitor_image"' in s2_vars
    assert "@sha256:[0-9a-f]{64}$" in s2_vars
    assert 'resource "google_cloud_run_v2_job" "sandbox_janitor"' in s2_jan
    assert 'resource "google_cloud_run_v2_job_iam_member" "sandbox_janitor_invoker"' in s2_jan
    assert 'role     = "roles/run.invoker"' in s2_jan
    assert 'resource "google_cloud_scheduler_job" "sandbox_janitor_hourly"' in s2_jan
    assert "https://run.googleapis.com/v2/projects/${var.sandbox_project_id}/locations/${var.region}/jobs/" in s2_jan
    assert ":run" in s2_jan
    assert "oauth_token {" in s2_jan

    # Exact container script paths match all 3 pack Dockerfiles.
    assert "/opt/gecx-factory/scripts/sandbox_janitor.py" in s2_jan
    assert "/opt/adk-factory/sandbox_janitor.py" in s2_jan
    assert "/opt/generic-factory/sandbox_janitor.py" in s2_jan

    # ASD-STE100: zero semicolons in ADR-021 prose.
    adr_text = (REPO_ROOT / "docs/adr/ADR-021-upstream-first-tokenomics-and-scheduled-janitor.md").read_text(
        encoding="utf-8"
    )
    assert ";" not in adr_text
