"""Stage 01 BigQuery Analytical Plane Terraform, Split-SA, prereqs, doctor, and workflow parity tests (ADR-024)."""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any

import pytest
import yaml

from scripts.lib.bq_schema import TABLE_SCHEMAS
from scripts.lib.doctor import run_doctor
from scripts.lib.prereqs_generator import generate_prereqs_plan
from scripts.lib.prereqs_renderer import render_access_request_markdown, write_prereqs_bundle
from scripts.lib.prereqs_tfvars import render_stage01_delta_tfvars, render_stage01_tfvars
from scripts.lib.sanitizer import scan_text_for_leaks
from tests.helpers.fake_cli import create_fake_scion
from tests.helpers.hcl import iter_blocks, load_tf_tree, strip_hcl_comments
from tests.helpers.paths import REPO_ROOT

LZ_DIR = REPO_ROOT / "deploy" / "01-landing-zone"


@pytest.mark.regression("ADR024-H1")
@pytest.mark.regression("ADR024-H2")
@pytest.mark.regression("ADR024-H3")
@pytest.mark.regression("ADR024-M1")
@pytest.mark.regression("ADR024-M2")
@pytest.mark.regression("ADR024-M6")
def test_bigquery_terraform_opt_in_additive_iam_split_sa_and_schema_parity() -> None:
    """Locks opt-in default=false, no-delete Custom Role, staging dataset TTL, Split-SA, SQL guards, and schema parity."""
    vars_tf = strip_hcl_comments((LZ_DIR / "variables.tf").read_text(encoding="utf-8"))
    apis_tf = strip_hcl_comments((LZ_DIR / "apis.tf").read_text(encoding="utf-8"))
    bq_tf = strip_hcl_comments((LZ_DIR / "bigquery_analytics.tf").read_text(encoding="utf-8"))
    out_tf = strip_hcl_comments((LZ_DIR / "outputs.tf").read_text(encoding="utf-8"))
    all_lz = strip_hcl_comments(load_tf_tree(LZ_DIR, "*.tf"))

    # Default opt-in = false and gated API enablement.
    assert re.search(r'variable\s+"enable_bigquery_analytics"\s*\{[^}]*default\s*=\s*false', vars_tf, re.S)
    assert 'var.enable_bigquery_analytics ? ["bigquery.googleapis.com"] : []' in apis_tf
    assert 'output "bigquery_analytics"' in out_tf

    # INV-02: strictly additive IAM (zero authoritative access{} blocks or iam_policy/iam_binding).
    for forbidden in ("google_bigquery_dataset_iam_policy", "google_bigquery_dataset_iam_binding", "google_bigquery_table_iam_policy", "google_bigquery_table_iam_binding"):
        assert iter_blocks(all_lz, "resource", forbidden) == []
    ds_blocks = {name: body for _, name, body in iter_blocks(bq_tf, "resource", "google_bigquery_dataset")}
    assert set(ds_blocks.keys()) == {"factory_analytics", "factory_analytics_staging"}
    for body in ds_blocks.values():
        assert re.search(r"\baccess\s*\{", body) is None
    assert re.search(r'max_time_travel_hours\s*=\s*"168"', ds_blocks["factory_analytics"])
    assert re.search(r"default_table_expiration_ms\s*=\s*3600000", ds_blocks["factory_analytics_staging"])

    # H1: explicit 3-permission no-delete Custom Role on core tables + staging-only dataEditor.
    roles = {name: body for _, name, body in iter_blocks(bq_tf, "resource", "google_project_iam_custom_role")}
    assert "factory_analytics_writer" in roles
    assert "bigquery.tables.delete" not in roles["factory_analytics_writer"]
    assert '"bigquery.tables.update"' not in roles["factory_analytics_writer"]
    assert "google_bigquery_table_iam_member" in bq_tf
    assert "bigquery_wif_workflow_refs" in bq_tf
    assert "analytics_writer_operator_members" in vars_tf

    # 30-char GCP account_id compliance for maximum 14-char name_prefix.
    sa_blocks = iter_blocks(bq_tf, "resource", "google_service_account")
    assert len(sa_blocks) == 1 and sa_blocks[0][1] == "analytics_writer"
    assert 'account_id   = "${var.name_prefix}-bq-writer"' in sa_blocks[0][2]
    assert len("a" * 14 + "-bq-writer") <= 30

    # INV-23 Split-SA boundary: no agent SA or scion_hub ever gets BigQuery write or analytics_writer impersonation.
    for forbidden_principal in ("worker", "coordinator", "sandbox_deployer", "sandbox_evaluator", "sandbox_janitor", "scion_hub", "adk_runtime", "delta_watcher"):
        assert f"google_service_account.{forbidden_principal}" not in bq_tf
    assert "analytics_writer" not in strip_hcl_comments(load_tf_tree(LZ_DIR, "iam*.tf"))

    # M2 CMEK dependency, H3 Authorized View, M1 WHERE TRUE before QUALIFY, M3 same_commit_flips, M6 billing guards.
    assert "google_kms_crypto_key_iam_member.bigquery_cmek" in ds_blocks["factory_analytics"]
    assert "google_bigquery_dataset_access" in bq_tf and "billing_reconciled_authorized_view" in bq_tf
    assert "WHERE TRUE" in bq_tf
    assert "same_commit_flips" in bq_tf
    assert "currency_conversion_rate" in bq_tf and "INTERVAL 400 DAY" in bq_tf and "unattributed_overhead" in bq_tf

    tf_tables = {name: body for _, name, body in iter_blocks(bq_tf, "resource", "google_bigquery_table")}
    for view_name in ("v_po_weekly_summary", "v_flaky_tests_30d", "v_billing_reconciled_pr_cost"):
        assert "deletion_protection = false" in tf_tables[view_name], f"View {view_name} must set deletion_protection=false (M2)"

    # H2: optional server-side query usage caps stay disabled by default and gate on explicit MiB values.
    quota_blocks = {name: body for _, name, body in iter_blocks(bq_tf, "resource", "google_service_usage_consumer_quota_override")}
    assert set(quota_blocks) == {"bigquery_query_per_user_per_day", "bigquery_query_per_project_per_day"}
    assert 'urlencode("/d/project/user")' in quota_blocks["bigquery_query_per_user_per_day"]
    assert "var.bigquery_query_quota_mib_per_user_per_day > 0" in quota_blocks["bigquery_query_per_user_per_day"]
    assert 'urlencode("/d/project")' in quota_blocks["bigquery_query_per_project_per_day"]
    assert re.search(r'variable\s+"bigquery_query_quota_mib_per_user_per_day"\s*\{[^}]*default\s*=\s*0', vars_tf, re.S)

    # Verify 1:1 column name, type, and mode parity between Terraform schema and Python TABLE_SCHEMAS.
    col_re = re.compile(r'\{\s*name\s*=\s*"([^"]+)",\s*type\s*=\s*"([^"]+)",\s*mode\s*=\s*"([^"]+)"\s*\}')
    for table_name, py_fields in TABLE_SCHEMAS.items():
        tf_cols = [{"name": m.group(1), "type": m.group(2), "mode": m.group(3)} for m in col_re.finditer(tf_tables[table_name])]
        assert tf_cols == py_fields, f"Schema drift detected between Terraform and Python for {table_name}"


@pytest.mark.regression("ADR024-M8")
@pytest.mark.regression("ADR024-L6")
def test_prereqs_and_tfvars_parity_bigquery_disabled_vs_enabled(tmp_path: pathlib.Path) -> None:
    """Confirms prereqs emits zero BQ footprint when disabled, CMEK policy only when CMEK active, and valid viewer list."""
    base_prof = {
        "schema_version": "2", "slug": "bq-demo", "pack": "adk", "mode": "sandbox-direct",
        "deploy_target": "agent-engine", "kaizen": {"enable_gcp_obs": True},
    }
    plan_off = generate_prereqs_plan(REPO_ROOT, base_prof, github_repo="acme/bq-demo")
    assert plan_off["stage01_toggles"]["enable_bigquery_analytics"] is False
    assert "bigquery.googleapis.com" not in plan_off["apis_by_project"]["hub"]
    assert all(sa["resource_name"] != "analytics_writer" for sa in plan_off["service_accounts"])
    assert all(r["role_id"] != "factoryAnalyticsWriter" for r in plan_off["custom_roles"])
    assert all(p["constraint"] != "gcp.restrictCmekCryptoKeyProjects" for p in plan_off["org_policies"])
    assert "enable_bigquery_analytics" not in render_stage01_tfvars(plan_off)

    # Without CMEK, gcp.restrictCmekCryptoKeyProjects must NOT fire (L6).
    plan_no_cmek = generate_prereqs_plan(REPO_ROOT, {**base_prof, "analytics": {"enabled": True}}, github_repo="acme/bq-demo")
    assert all(p["constraint"] != "gcp.restrictCmekCryptoKeyProjects" for p in plan_no_cmek["org_policies"])
    assert any(r["role_id"] == "factoryAnalyticsWriter" for r in plan_no_cmek["custom_roles"])

    # With CMEK enforced + domain-scoped billing project (L6), restrictCmekCryptoKeyProjects fires and tfvars stay valid (M8).
    cmek_probe = {"checks": [{"name": "org_policy:hub-1:gcp.restrictNonCmekServices", "status": "warn", "detail": "Enforced on hub-1."}]}
    plan_on = generate_prereqs_plan(
        REPO_ROOT, {**base_prof, "analytics": {"enabled": True, "billing_export_table_fqn": "example.com:bill-proj.billing.gcp_billing_export_v1_01"}},
        github_repo="acme/bq-demo", live_probe=cmek_probe,
    )
    assert any(p["constraint"] == "gcp.restrictCmekCryptoKeyProjects" for p in plan_on["org_policies"])
    assert {"FACTORY_BQ_PROJECT", "FACTORY_BQ_DATASET", "FACTORY_BQ_WRITER_SA_EMAIL"}.issubset(set(plan_on["github_ci"]["optional_variables"]))

    md_on = render_access_request_markdown(plan_on)
    assert ";" not in md_on and "BigQuery Analytical Plane (Opt-In, ADR-024)" in md_on
    assert scan_text_for_leaks(md_on, "gcp-access-request.md") == []

    tf_on = render_stage01_tfvars(plan_on)
    assert "analytics_viewer_members           = []" in tf_on  # M8: zero invalid <...> IAM placeholder.
    assert 'bigquery_kms_key_name              = "<KMS_KEY_NAME>"' in tf_on

    # no-sandbox + bq=true matrix (M10).
    plan_nosbx = generate_prereqs_plan(REPO_ROOT, {"slug": "nosbx-bq", "pack": "generic", "mode": "ci-only", "deploy_target": "none", "analytics": {"enabled": True}})
    assert plan_nosbx["stage01_toggles"]["enable_sandbox_project"] is False
    assert plan_nosbx["stage01_toggles"]["enable_bigquery_analytics"] is True
    assert any(sa["resource_name"] == "analytics_writer" for sa in plan_nosbx["service_accounts"])

    shared_on = generate_prereqs_plan(REPO_ROOT, {**base_prof, "existing_hub": True, "analytics": {"enabled": True, "location": "US"}}, github_repo="acme/bq-demo")
    write_prereqs_bundle(shared_on, tmp_path / "shared")
    delta_txt = (tmp_path / "shared" / "stage01.delta.tfvars").read_text(encoding="utf-8")
    assert 'bigquery_location = "US"' in delta_txt and "= false" not in delta_txt


@pytest.mark.regression("ADR024-M8")
@pytest.mark.regression("Q03-F1")
@pytest.mark.regression("Q03-F2")
def test_doctor_pre_post_and_delta_bigquery_parity(tmp_path: pathlib.Path) -> None:
    """Locks pre-hub BQ perms, exhaustive Split-SA (dataset + project IAM + projectWriters), staging TTL, and delta parity."""
    fake_scion = create_fake_scion(tmp_path / "bin", version="v0.4.0-preview.5")
    prof = tmp_path / "bq-prof.yaml"
    prof.write_text(
        "schema_version: '2'\nslug: bq-svc\npack: generic\nmode: ci-only\ndeploy_target: none\n"
        "analytics:\n  enabled: true\n  location: US\n  billing_export_table_fqn: bill-proj-01.billing.gcp_billing_export_v1_01\n",
        encoding="utf-8",
    )
    seen_perms: list[str] = []

    def fake_run(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[-1] == "version":
            return 0, "scion v0.4.0-preview.5", ""
        if "auth" in cmd and "list" in cmd:
            return 0, "ops@example.com\n", ""
        if "auth" in cmd and "print-access-token" in cmd:
            return 0, "dummy-token\n", ""
        if "services" in cmd and "list" in cmd:
            return 0, "\n".join([
                "compute.googleapis.com", "oslogin.googleapis.com", "run.googleapis.com", "iap.googleapis.com",
                "artifactregistry.googleapis.com", "secretmanager.googleapis.com", "cloudbuild.googleapis.com",
                "storage.googleapis.com", "pubsub.googleapis.com", "billingbudgets.googleapis.com", "iam.googleapis.com",
                "policytroubleshooter.googleapis.com", "cloudresourcemanager.googleapis.com", "iamcredentials.googleapis.com",
                "logging.googleapis.com", "monitoring.googleapis.com", "cloudtrace.googleapis.com", "telemetry.googleapis.com",
                "apphub.googleapis.com", "bigquery.googleapis.com", "aiplatform.googleapis.com", "serviceusage.googleapis.com",
            ]), ""
        if "service-accounts" in cmd:
            return 0, "\n".join([
                "bq-svc-hub@hub-p1.iam.gserviceaccount.com", "bq-svc-iap@hub-p1.iam.gserviceaccount.com",
                "bq-svc-builder@hub-p1.iam.gserviceaccount.com", "bq-svc-bq-writer@hub-p1.iam.gserviceaccount.com",
                "bq-svc-coordinator@inf-p1.iam.gserviceaccount.com", "bq-svc-worker@inf-p1.iam.gserviceaccount.com",
            ]), ""
        if "roles" in cmd:
            return 0, "projects/inf-p1/roles/vertexInferencePredict\nprojects/hub-p1/roles/factoryAnalyticsWriter\n", ""
        if "org-policies" in cmd:
            return 0, json.dumps({}), ""
        return 0, "", ""

    def fake_post(url: str, _h: dict[str, str], payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if "testIamPermissions" in url and "hub-p1" in url:
            seen_perms.extend(payload.get("permissions") or [])
            return 200, {"permissions": list(payload.get("permissions") or [])}
        if "getIamPolicy" in url:
            return 200, {"bindings": []}
        return 200, {}

    run_doctor(REPO_ROOT, mode="pre-hub", hub_project="hub-p1", inference_project="inf-p1", profile_path=prof, scion_bin=str(fake_scion), run_fn=fake_run, http_post_fn=fake_post)
    for req_perm in ("bigquery.datasets.create", "bigquery.datasets.update", "bigquery.datasets.setIamPolicy", "bigquery.tables.create", "iam.serviceAccounts.setIamPolicy", "serviceusage.services.use"):
        assert req_perm in seen_perms

    lz = tmp_path / "lz.json"
    lz.write_text(json.dumps({
        "hub_project_id": {"value": "hub-p1"}, "inference_project_id": {"value": "inf-p1"},
        "sandbox_project_id": {"value": None}, "name_prefix": {"value": "bq-svc"},
        "bigquery_analytics": {"value": {"enabled": True, "project_id": "hub-p1", "dataset_id": "factory_analytics", "staging_dataset_id": "factory_analytics_staging", "location": "US", "writer_sa_email": "bq-svc-bq-writer@hub-p1.iam.gserviceaccount.com"}},
    }), encoding="utf-8")

    def ok_get(url: str, _h: dict[str, str]) -> tuple[int, dict[str, Any]]:
        if url.endswith("/datasets/factory_analytics_staging"):
            return 200, {"location": "US", "defaultTableExpirationMs": "3600000"}
        if url.endswith("/tables/v_billing_reconciled_pr_cost"):
            return 200, {"tableReference": {"tableId": "v_billing_reconciled_pr_cost"}}
        return 200, {"location": "US", "access": [{"role": "WRITER", "userByEmail": "bq-svc-bq-writer@hub-p1.iam.gserviceaccount.com"}]}

    rep_post = run_doctor(REPO_ROOT, mode="post-hub", landing_zone_path=lz, profile_path=prof, scion_bin=str(fake_scion), run_fn=fake_run, http_get_fn=ok_get, http_post_fn=fake_post)
    by_post = {c["name"]: c for c in rep_post["checks"]}
    for chk in ("post_hub_bq_outputs", "post_hub_bq_dataset", "post_hub_bq_split_sa", "post_hub_bq_staging_dataset", "post_hub_bq_quota_advisory", "post_hub_bq_billing_view"):
        assert by_post[chk]["status"] == "pass", f"{chk}: {by_post[chk]}"

    # Negative Split-SA via project-level IAM on -hub@ SA must FAIL (M8)!
    rep_proj_leak = run_doctor(
        REPO_ROOT, mode="post-hub", landing_zone_path=lz, profile_path=prof, scion_bin=str(fake_scion), run_fn=fake_run, http_get_fn=ok_get,
        http_post_fn=lambda url, _h, _p: (200, {"bindings": [{"role": "roles/bigquery.dataEditor", "members": ["serviceAccount:bq-svc-hub@hub-p1.iam.gserviceaccount.com"]}]} if "getIamPolicy" in url else {}),
    )
    assert {c["name"]: c for c in rep_proj_leak["checks"]}["post_hub_bq_split_sa"]["status"] == "fail"

    # specialGroup=projectWriters passes when project IAM proves zero agent Editors and warns when IAM is unreadable (M8, Q03-F2).
    pw_get = lambda url, _h: (200, {"location": "US", "access": [{"role": "WRITER", "specialGroup": "projectWriters"}]})  # noqa: E731
    rep_pw = run_doctor(REPO_ROOT, mode="post-hub", landing_zone_path=lz, profile_path=prof, scion_bin=str(fake_scion), run_fn=fake_run, http_get_fn=pw_get, http_post_fn=fake_post)
    pw_chk = {c["name"]: c for c in rep_pw["checks"]}["post_hub_bq_split_sa"]
    assert pw_chk["status"] == "pass" and "projectWriters" in pw_chk["detail"]
    rep_pw_blind = run_doctor(
        REPO_ROOT, mode="post-hub", landing_zone_path=lz, profile_path=prof, scion_bin=str(fake_scion), run_fn=fake_run, http_get_fn=pw_get,
        http_post_fn=lambda url, _h, _p: (403, {"error": "denied"}) if "getIamPolicy" in url else (200, {}),
    )
    assert {c["name"]: c for c in rep_pw_blind["checks"]}["post_hub_bq_split_sa"]["status"] == "warn"

    # Delta mode emits full BQ vars matching render_stage01_delta_tfvars (M8).
    lz_off = tmp_path / "lz-off.json"
    lz_off.write_text(json.dumps({"hub_project_id": {"value": "hub-p1"}, "inference_project_id": {"value": "inf-p1"}, "bigquery_analytics": {"value": {"enabled": False}}}), encoding="utf-8")
    rep_delta = run_doctor(REPO_ROOT, mode="delta", landing_zone_path=lz_off, profile_path=prof, scion_bin=str(fake_scion), run_fn=fake_run)
    inc_tf = rep_delta["shared_hub_delta"]["incremental_tfvars"]
    assert "enable_bigquery_analytics = true" in inc_tf and 'bigquery_location = "US"' in inc_tf and "bill-proj-01.billing.gcp_billing_export_v1_01" in inc_tf


@pytest.mark.regression("ADR024-M4")
@pytest.mark.regression("ADR024-M7")
def test_verdict_gate_workflows_bigquery_export_parity() -> None:
    """Locks identical non-blocking BigQuery export flags, timeouts, and INV-18 warning annotations across all 3 packs."""
    for pack, wf_rel in (
        ("adk", "packs/adk/repo-scaffold/.github/workflows/adk-verdict-gate.yml"),
        ("gecx", "packs/gecx/repo-scaffold/.github/workflows/gecx-verdict-gate.yml"),
        ("generic", "packs/generic/repo-scaffold/.github/workflows/generic-verdict-gate.yml"),
    ):
        raw = (REPO_ROOT / wf_rel).read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw)
        assert isinstance(parsed, dict) and "jobs" in parsed
        assert f"--pack {pack}" in raw
        assert "--run-attempt" in raw and "--strict-bq" in raw
        assert "timeout-minutes: 5" in raw
        assert "::warning title=BigQuery export::" in raw
        assert "$GITHUB_STEP_SUMMARY" in raw
