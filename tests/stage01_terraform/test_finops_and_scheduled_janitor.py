"""Stage 01 FinOps, DRS Budget Pub/Sub, WIF service dependencies, and Scheduled Sandbox Janitor tests."""
from __future__ import annotations

import importlib.util
import io
import json
from unittest import mock

import pytest

from tests.helpers.hcl import iter_blocks, load_tf_tree
from tests.helpers.paths import REPO_ROOT

LZ_DIR = REPO_ROOT / "deploy" / "01-landing-zone"


def _load_script_module(rel_path: str, name: str):
    """Loads a standalone pack script module by relative path for deterministic unit testing."""
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.regression("ISSUE-36")
def test_finops_removes_billing_budget_and_pubsub_keeps_staging_bucket() -> None:
    """Verifies ADR-026: Stage 01 removes Cloud Billing Budget/Pub/Sub alerts and keeps sandbox_staging intact."""
    vars_tf = (LZ_DIR / "variables.tf").read_text(encoding="utf-8")
    apis_tf = (LZ_DIR / "apis.tf").read_text(encoding="utf-8")
    finops_tf = (LZ_DIR / "finops.tf").read_text(encoding="utf-8")
    outputs_tf = (LZ_DIR / "outputs.tf").read_text(encoding="utf-8")

    for removed_var in ("billing_account_id", "monthly_budget_usd", "enable_budget_pubsub_topic"):
        assert f'variable "{removed_var}"' not in vars_tf
    assert 'resource "google_billing_budget"' not in finops_tf
    assert 'resource "google_pubsub_topic"' not in finops_tf
    assert "pubsub.googleapis.com" not in apis_tf
    assert "billingbudgets.googleapis.com" not in apis_tf
    assert 'output "budget_pubsub_topic"' not in outputs_tf
    assert 'resource "google_storage_bucket" "sandbox_staging"' in finops_tf
    assert "ADR-026" in finops_tf


@pytest.mark.regression("HC07-F1")
def test_hc07_f1_github_wif_pool_depends_on_project_services() -> None:
    """Locks in HC07-F1 (WIF pool service dependency) and HC07-F2 (adkSandboxDeployer revision read permissions)."""
    iam_tf = load_tf_tree(LZ_DIR, "iam*.tf")
    wif_blocks = [
        body for _, name, body in iter_blocks(iam_tf, "resource", "google_iam_workload_identity_pool")
        if name == "github_actions"
    ]
    assert len(wif_blocks) == 1
    assert "depends_on = [google_project_service.enabled]" in wif_blocks[0]

    # Issue #41: Cloud Run revision read/list permissions are now provided by predefined roles/run.developer.
    assert 'resource "google_project_iam_member" "deployer_adk_run_developer"' in iam_tf
    assert 'role    = "roles/run.developer"' in iam_tf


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
    s1_vars = (LZ_DIR / "variables.tf").read_text(encoding="utf-8")
    s1_jan = (LZ_DIR / "scheduled_janitor.tf").read_text(encoding="utf-8")
    s1_finops = (LZ_DIR / "finops.tf").read_text(encoding="utf-8")
    s1_iam_hub = (LZ_DIR / "iam_hub.tf").read_text(encoding="utf-8")
    s1_iam_inf = (LZ_DIR / "iam_inference.tf").read_text(encoding="utf-8")
    s2_vars = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/variables.tf").read_text(encoding="utf-8")
    s2_jan = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/scheduled_janitor.tf").read_text(encoding="utf-8")

    assert 'variable "enable_scheduled_janitor"' in s1_vars
    assert 'variable "enable_scheduled_janitor"' in s2_vars

    assert "google_cloudfunctions" not in s1_finops
    assert "google_cloud_run" not in s1_finops
    assert "ADR-021" in s1_finops

    assert "google_service_account.sandbox_janitor" not in s1_iam_hub
    assert "google_service_account.sandbox_janitor" not in s1_iam_inf
    assert "scion_hub" not in s1_jan
    assert "coordinator" not in s1_jan
    assert "roles/iam.serviceAccountTokenCreator" in s1_jan
    assert "google_service_account.sandbox_janitor[0].name" in s1_jan
    assert "from = google_service_account.sandbox_janitor_invoker" in s1_jan

    assert 'variable "scheduled_janitor_image"' in s2_vars
    assert "@sha256:[0-9a-f]{64}$" in s2_vars
    assert 'resource "google_cloud_run_v2_job" "sandbox_janitor"' in s2_jan
    assert 'resource "google_cloud_run_v2_job_iam_member" "sandbox_janitor_invoker"' in s2_jan
    assert 'role     = "roles/run.invoker"' in s2_jan
    assert 'member   = "serviceAccount:${var.sandbox_janitor_sa_email}"' in s2_jan
    assert "service_account_email = var.sandbox_janitor_sa_email" in s2_jan
    assert 'resource "google_cloud_scheduler_job" "sandbox_janitor_hourly"' in s2_jan
    assert "https://run.googleapis.com/v2/projects/${var.sandbox_project_id}/locations/${var.region}/jobs/" in s2_jan
    assert ":run" in s2_jan
    assert "oauth_token {" in s2_jan

    assert "/opt/gecx-factory/scripts/sandbox_janitor.py" in s2_jan
    assert "/opt/adk-factory/sandbox_janitor.py" in s2_jan
    assert "/opt/generic-factory/sandbox_janitor.py" in s2_jan

    for adr_file in (
        "docs/adr/ADR-005-anti-forgery-verdicts-and-janitor-teardown.md",
        "docs/adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md",
    ):
        adr_text = (REPO_ROOT / adr_file).read_text(encoding="utf-8")
        assert ";" not in adr_text


@pytest.mark.regression("ISSUE-36")
def test_stage01_removed_blocks_and_doctor_hub_token_budgets_readiness() -> None:
    """Locks M4 Terraform removed handover blocks and L6 doctor post-hub token budget diagnostics."""
    from scripts.lib.doctor import check_hub_token_budgets_readiness

    finops_tf = (REPO_ROOT / "deploy/01-landing-zone/finops.tf").read_text(encoding="utf-8")
    assert "from = google_billing_budget.inference_budget" in finops_tf
    assert "from = google_pubsub_topic.budget_alerts" in finops_tf
    assert "destroy = false" in finops_tf

    # L6: Enabled experiments + seeded limits (`items` envelope) pass; HTTP 403 with active caps fails (INV-18).
    exps_ok = '[{"key":"tokenomics.usage_ledger","enabled":true},{"key":"tokenomics.token_budgets","enabled":true}]'
    profile_capped = {"limits": {"token_budgets": {"project_daily_tokens": 25_000_000}}}

    checks_ok = check_hub_token_budgets_readiness(
        "scion",
        "http://127.0.0.1:18080",
        profile=profile_capped,
        run_fn=lambda _cmd: (0, exps_ok, ""),
        http_get_fn=lambda _u, _t: (200, {"items": [{"name": "llm_tokens_per_project_day"}, {"name": "llm_tokens_per_project_month"}]}),
        hub_token="tok",
    )
    ok_by_name = {c["name"]: c["status"] for c in checks_ok}
    assert ok_by_name["post_hub_token_budget_experiments"] == "pass"
    assert ok_by_name["post_hub_token_budget_limits"] == "pass"
    assert ok_by_name["post_hub_agent_quotas"] == "pass"

    checks_403 = check_hub_token_budgets_readiness(
        "scion",
        "http://127.0.0.1:18080",
        profile=profile_capped,
        run_fn=lambda _cmd: (0, "[]", ""),
        http_get_fn=lambda _u, _t: (403, {"error": "forbidden"}),
        hub_token="tok",
    )
    by_name = {c["name"]: c for c in checks_403}
    assert by_name["post_hub_token_budget_experiments"]["status"] == "fail"
    assert by_name["post_hub_token_budget_limits"]["status"] == "fail"
    assert "quota:read" in by_name["post_hub_token_budget_limits"]["detail"]
