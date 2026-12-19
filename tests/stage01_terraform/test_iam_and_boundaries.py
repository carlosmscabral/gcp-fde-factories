"""Stage 01 Landing Zone IAM, API dependencies, Split-SA, Coordinator delegation, and WIF boundary tests."""
from __future__ import annotations

import re

import pytest

from tests.helpers.hcl import iter_blocks, load_tf_tree, strip_hcl_comments
from tests.helpers.paths import REPO_ROOT

LZ_DIR = REPO_ROOT / "deploy" / "01-landing-zone"


@pytest.mark.regression("C-09")
def test_stage01_iam_least_privilege_and_zero_pii_guards() -> None:
    """Confirms least-privilege IAM, Artifact Registry pull for CI, scoped WIF, and zero PII roles."""
    code_only = strip_hcl_comments(load_tf_tree(LZ_DIR, "iam*.tf"))
    assert 'role    = "roles/ces.' not in code_only
    assert "ces.conversations." not in code_only
    assert "contactcenterinsights." not in code_only
    assert '".*"' not in code_only

    # ADK-03: sandbox_evaluator must use custom sandboxEvaluatorPredict role, NEVER roles/aiplatform.user.
    eval_blocks = [
        body for _, _, body in iter_blocks(code_only, "resource", "google_project_iam_member")
        if "sandbox_evaluator" in body
    ]
    assert eval_blocks
    assert all("roles/aiplatform.user" not in blk for blk in eval_blocks)
    assert "sandboxEvaluatorPredict" in code_only

    # C-09/C-11/C-22: evaluator AR reader, operator builder actAs + cloudbuild, and scoped GitHub WIF.
    assert "evaluator_ar_reader" in code_only
    assert "operator_builder_act_as" in code_only
    assert "operator_cloudbuild_editor" in code_only
    assert "assertion.repository.lowerAscii() ==" in code_only

    # ADK-17: adkSandboxDeployer custom role must NOT grant project-wide storage.objects.*.
    adk_dep_blocks = [
        body for _, name, body in iter_blocks(code_only, "resource", "google_project_iam_custom_role")
        if name == "adk_sandbox_deployer"
    ]
    assert len(adk_dep_blocks) == 1
    assert "storage.objects." not in adk_dep_blocks[0]

    # W1-2b: kaizen_viewer SA and enable_kaizen_gcp_obs toggle are removed (zero-token Kaizen uses worker SA).
    assert "kaizen_viewer" not in code_only


@pytest.mark.regression("HC-01")
def test_stage01_cross_project_iam_and_apis_hc01_hardening() -> None:
    """Locks in F3, F17, F26, F27, F29, F32, and cross-project Hub/Inf/Sbx bindings."""
    apis_tf = strip_hcl_comments((LZ_DIR / "apis.tf").read_text(encoding="utf-8"))
    finops_tf = strip_hcl_comments((LZ_DIR / "finops.tf").read_text(encoding="utf-8"))
    iam_tf = strip_hcl_comments(load_tf_tree(LZ_DIR, "iam*.tf"))

    assert '"policytroubleshooter.googleapis.com"' in apis_tf
    assert '"container.googleapis.com"' not in apis_tf
    assert 'resource "google_project_service_identity" "ces_service_agent"' in finops_tf
    assert 'resource "google_storage_bucket_iam_member" "builder_staging_rw"' in finops_tf

    # F27 / Issue #41 / ADV-M3: worker, evaluator, adk_runtime, sandbox_janitor, and ALL inference_project_id bindings must NEVER receive roles/aiplatform.user.
    # Only sandbox_deployer on disposable sandbox_project_id may use predefined roles/aiplatform.user when ADK is enabled.
    aiplatform_user_blocks = [
        (name, body) for _, name, body in iter_blocks(iam_tf, "resource", "google_project_iam_member")
        if '"roles/aiplatform.user"' in body
    ]
    assert {name for name, _ in aiplatform_user_blocks} == {"deployer_adk_aiplatform_user"}
    for name, body in aiplatform_user_blocks:
        assert "project = var.sandbox_project_id" in body, f"{name} must target disposable sandbox_project_id only"
        assert "google_service_account.worker" not in body
        assert "google_service_account.sandbox_evaluator" not in body
        assert "google_service_account.sandbox_janitor" not in body
        assert "google_service_account.adk_runtime" not in body
    assert 'role_id     = "vertexInferencePredict"' in iam_tf
    for res_name in (
        "worker_vertex_predict",
        "deployer_inference_vertex_predict",
        "evaluator_inference_vertex_predict",
        "worker_service_usage",
        "deployer_inference_service_usage",
        "evaluator_inference_service_usage",
        "deployer_ar_reader",
        "sandbox_cloudrun_ar_reader",
        "sandbox_aiplatform_ar_reader",
        "sandbox_agent_engine_re_ar_reader",
        "deployer_builder_act_as",
        "deployer_worker_act_as",
        "deployer_sandbox_cloudbuild_editor",
        "sandbox_builder_ar_writer",
    ):
        assert f'"{res_name}"' in iam_tf, f"Missing HC-01 IAM resource {res_name}"
    assert "deployer_hub_cloudbuild_editor" not in iam_tf

    # INV-04: janitor must never be granted Hub token minting.
    mint_blocks = [
        body for _, _, body in iter_blocks(iam_tf, "resource", "google_service_account_iam_member")
        if "serviceAccountTokenCreator" in body
    ]
    assert mint_blocks
    assert all("sandbox_janitor" not in b for b in mint_blocks)


@pytest.mark.regression("HC-02")
def test_hc02_stage01_gke_node_adk_runtime_and_ge_manage_iam() -> None:
    """Locks in HC02-F7 (vpc_name), HC02-F10 (adk_runtime SA), and HC02-F12 (agents.manage)."""
    iam_tf = load_tf_tree(LZ_DIR, "iam*.tf")
    outputs_tf = (LZ_DIR / "outputs.tf").read_text(encoding="utf-8")

    for res_name in (
        'resource "google_service_account" "adk_runtime"',
        'resource "google_service_account_iam_member" "deployer_adk_runtime_act_as"',
        'resource "google_project_iam_member" "adk_runtime_inference_predict"',
        'resource "google_project_iam_member" "adk_runtime_hub_ar_reader"',
    ):
        assert res_name in iam_tf, f"Missing HC-02 IAM block: {res_name}"

    # Q-08 live D-3 proof: discoveryengine.agents.manage belongs solely in adkSandboxDeployer, never in delete-only sandboxJanitor.
    assert iam_tf.count('"discoveryengine.agents.manage"') == 1
    assert 'role    = google_project_iam_custom_role.adk_sandbox_deployer[0].id' in iam_tf

    for out_name in ("vpc_name", "sandbox_project_number", "adk_runtime_sa_email"):
        assert f'output "{out_name}"' in outputs_tf, f"Missing Stage 01 output: {out_name}"


@pytest.mark.regression("HC03-F3")
def test_adk_sandbox_evaluator_role_grants_cloud_run_invoke() -> None:
    """Verifies HC03-F3 / Issue #41: ADK sandbox_evaluator uses predefined read/invoke roles (zero mutate)."""
    iam_tf = strip_hcl_comments(load_tf_tree(LZ_DIR, "iam*.tf"))
    eval_roles = {
        re.search(r'role\s*=\s*"([^"]+)"', body).group(1)
        for _, name, body in iter_blocks(iam_tf, "resource", "google_project_iam_member")
        if name.startswith("evaluator_adk_") and re.search(r'role\s*=\s*"([^"]+)"', body)
    }
    assert eval_roles == {
        "roles/aiplatform.viewer",
        "roles/discoveryengine.viewer",
        "roles/run.invoker",
        "roles/run.viewer",
    }
    assert "roles/run.developer" not in eval_roles
    assert "roles/aiplatform.user" not in eval_roles


@pytest.mark.regression("HC10-F6")
def test_hc10_discoveryengine_identity_and_adk_runtime_permissions() -> None:
    """Confirms Discovery Engine identity and predefined adk_runtime session/memory/observability grants (Issue #41)."""
    iam_tf = strip_hcl_comments(load_tf_tree(LZ_DIR, "iam*.tf"))
    assert 'resource "google_project_service_identity" "sandbox_discoveryengine_agent"' in iam_tf
    assert 'service = "discoveryengine.googleapis.com"' in iam_tf

    rt_roles = {
        re.search(r'role\s*=\s*"([^"]+)"', body).group(1)
        for _, name, body in iter_blocks(iam_tf, "resource", "google_project_iam_member")
        if name.startswith("adk_runtime_sandbox_") and re.search(r'role\s*=\s*"([^"]+)"', body)
    }
    for required_role in (
        "roles/aiplatform.sessionUser",
        "roles/aiplatform.memoryUser",
        "roles/cloudtrace.agent",
        "roles/logging.logWriter",
        "roles/monitoring.metricWriter",
        "roles/browser",
    ):
        assert required_role in rt_roles
    for forbidden_role in ("roles/aiplatform.user", "roles/aiplatform.admin", "roles/run.developer"):
        assert forbidden_role not in rt_roles

    assert 'resource "google_project_iam_member" "deployer_sandbox_logging_viewer"' in iam_tf
    assert 'role    = "roles/logging.viewer"' in iam_tf


@pytest.mark.regression("HC11-F2")
def test_hc11_f2_landing_zone_supports_multi_repo_github_wif() -> None:
    """Confirms Stage 01 Landing Zone supports both single github_repository and multi-pack github_repositories."""
    vars_tf = (LZ_DIR / "variables.tf").read_text(encoding="utf-8")
    iam_tf = load_tf_tree(LZ_DIR, "iam*.tf")

    assert 'variable "github_repositories"' in vars_tf
    assert "wif_repositories = distinct(compact(concat(" in iam_tf
    assert "assertion.repository.lowerAscii() in [" in iam_tf
    assert "wif_evaluator_impersonation_extra" in iam_tf
    assert "wif_janitor_impersonation_extra" in iam_tf


@pytest.mark.regression("HC13-F1")
def test_hc13_f1_all_stage01_service_accounts_depend_on_enabled_apis() -> None:
    """Confirms every Stage 01 google_service_account declares depends_on = [google_project_service.enabled]."""
    all_tf = load_tf_tree(LZ_DIR, "*.tf")
    sa_blocks = iter_blocks(all_tf, "resource", "google_service_account")
    assert len(sa_blocks) >= 10, f"Expected >= 10 google_service_account resources, got {len(sa_blocks)}"
    for _, name, body in sa_blocks:
        assert "depends_on = [google_project_service.enabled]" in body, (
            f"HC13-F1 regression: google_service_account.{name} lacks depends_on = [google_project_service.enabled]"
        )


@pytest.mark.regression("HC13-F2")
def test_hc13_f2_delta_watcher_provisions_empty_secret_container_with_no_state_value() -> None:
    """Confirms Stage 01 creates the empty Secret Manager shell cold-start without embedding secret versions."""
    dw_tf = strip_hcl_comments((LZ_DIR / "delta_watcher.tf").read_text(encoding="utf-8"))
    assert 'resource "google_secret_manager_secret" "delta_watcher_tracker_token"' in dw_tf
    assert "google_secret_manager_secret_version" not in dw_tf
    assert "secret_id = google_secret_manager_secret.delta_watcher_tracker_token[0].secret_id" in dw_tf
    assert "depends_on = [google_project_service.enabled]" in dw_tf


@pytest.mark.regression("ADV-v0.6.0-H7")
def test_h7_m8_stage01_optional_sandbox_and_generic_custom_roles() -> None:
    """Locks in Stage 01 enable_sandbox_project=false support and predefined Generic Cloud Run IAM (Issue #41)."""
    vars_tf = (LZ_DIR / "variables.tf").read_text(encoding="utf-8")
    gen_tf = strip_hcl_comments((LZ_DIR / "iam_generic.tf").read_text(encoding="utf-8"))
    finops_tf = (LZ_DIR / "finops.tf").read_text(encoding="utf-8")

    assert 'variable "enable_sandbox_project"' in vars_tf
    assert 'variable "packs"' in vars_tf
    assert 'variable "enable_gecx_sandbox_roles"' not in vars_tf
    assert 'variable "enable_generic_sandbox_roles"' not in vars_tf
    packs_block = vars_tf.split('variable "packs"', 1)[1].split("locals {", 1)[0]
    assert not re.search(r"^\s*default\s*=", packs_block, re.M), "var.packs must have no default so non-GECX deploys never inherit CES roles (B-8)."
    assert re.search(
        r"staging_project_id\s+=\s+var\.enable_sandbox_project \? var\.sandbox_project_id : var\.hub_project_id",
        finops_tf,
    )
    assert iter_blocks(gen_tf, "resource", "google_project_iam_custom_role") == []
    assert '"roles/run.developer"' in gen_tf
    assert '"roles/run.invoker"' in gen_tf
    assert '"roles/run.viewer"' in gen_tf
    assert '"aiplatform.' not in gen_tf
    assert '"discoveryengine.' not in gen_tf
    assert '"ces.' not in gen_tf
    assert '".*"' not in gen_tf


@pytest.mark.regression("ADV-v0.7.0-H3")
def test_h3_m2_m3_m4_landing_zone_isolates_sandbox_builder_trims_runtime_and_preserves_wif_count() -> None:
    """Confirms Hub AR isolation (H3), trimmed adkSandboxRuntime (M2), and upgrade-safe multi-repo WIF (M3/M4)."""
    iam_tf = load_tf_tree(LZ_DIR, "iam*.tf")
    net_tf = (LZ_DIR / "network.tf").read_text(encoding="utf-8")
    out_tf = (LZ_DIR / "outputs.tf").read_text(encoding="utf-8")

    assert 'resource "google_artifact_registry_repository" "sandbox_images"' in net_tf
    assert 'resource "google_service_account" "sandbox_builder"' in iam_tf
    assert 'resource "google_artifact_registry_repository_iam_member" "builder_ar_writer"' in iam_tf
    assert 'resource "google_project_iam_member" "builder_ar_writer"' not in iam_tf
    assert "deployer_hub_cloudbuild_editor" not in iam_tf
    assert "service_account_id = google_service_account.sandbox_builder[0].name" in iam_tf
    assert 'resource "google_project_service_identity" "sandbox_aiplatform_agent"' in iam_tf
    assert 'resource "google_artifact_registry_repository_iam_member" "sandbox_agent_engine_re_sandbox_ar_reader"' in iam_tf
    assert 'resource "google_artifact_registry_repository_iam_member" "adk_runtime_sandbox_ar_reader"' in iam_tf
    assert 'output "sandbox_artifact_registry_url"' in out_tf
    assert 'output "sandbox_builder_sa_email"' in out_tf

    for predefined_role in (
        '"roles/aiplatform.sessionUser"',
        '"roles/aiplatform.memoryUser"',
        '"roles/cloudtrace.agent"',
        '"roles/logging.logWriter"',
        '"roles/monitoring.metricWriter"',
        '"roles/logging.viewer"',
        '"roles/browser"',
    ):
        assert predefined_role in iam_tf
    apis_tf = (LZ_DIR / "apis.tf").read_text(encoding="utf-8")
    for otlp_api in ('"telemetry.googleapis.com"', '"cloudtrace.googleapis.com"', '"monitoring.googleapis.com"'):
        assert otlp_api in apis_tf

    assert "assertion.repository.lowerAscii()" in iam_tf
    assert 'resource "google_service_account_iam_member" "wif_evaluator_impersonation" {\n  count =' in iam_tf
    assert 'resource "google_service_account_iam_member" "wif_evaluator_impersonation_extra" {\n  for_each =' in iam_tf


@pytest.mark.regression("HC-10")
def test_coordinator_sa_split_preserves_least_privilege_and_blocks_worker_escalation() -> None:
    """Confirms dedicated coordinator SA holds actAs only (never TokenCreator, never janitor) and worker holds zero actAs."""
    code_only = strip_hcl_comments(load_tf_tree(LZ_DIR, "iam*.tf"))
    outputs_tf = (LZ_DIR / "outputs.tf").read_text(encoding="utf-8")

    assert 'resource "google_service_account" "coordinator"' in code_only
    assert 'account_id   = "${var.name_prefix}-coordinator"' in code_only
    assert 'resource "google_service_account_iam_member" "hub_mint_coordinator"' in code_only
    assert "coordinator = google_service_account.coordinator.name" in code_only
    assert 'output "coordinator_sa_email"' in outputs_tf

    assert 'resource "google_project_iam_member" "coordinator_vertex_predict"' in code_only
    for expected in (
        "coordinator_act_as_worker",
        "coordinator_act_as_deployer",
        "coordinator_act_as_evaluator",
    ):
        assert f'resource "google_service_account_iam_member" "{expected}"' in code_only

    sa_blocks = [body for _, _, body in iter_blocks(code_only, "resource", "google_service_account_iam_member")]
    coord_member_blocks = [
        blk for blk in sa_blocks
        if "google_service_account.coordinator.email" in blk and "hub_mint_coordinator" not in blk
    ]
    assert len(coord_member_blocks) == 3
    for blk in coord_member_blocks:
        assert 'role               = "roles/iam.serviceAccountUser"' in blk
        assert "serviceAccountTokenCreator" not in blk
        assert "sandbox_janitor" not in blk

    worker_member_blocks = [
        blk for blk in sa_blocks
        if "member" in blk and "google_service_account.worker.email" in blk.split("member", 1)[1]
    ]
    assert worker_member_blocks == []


def test_native_scion_telemetry_defaults_across_stage01_and_stage02() -> None:
    """Confirms Stage 01 IAM/APIs and Stage 02 templates enable native Scion GCP telemetry and Metrics Dashboard by default."""
    apis_tf = (LZ_DIR / "apis.tf").read_text(encoding="utf-8")
    iam_tf = load_tf_tree(LZ_DIR, "iam*.tf")
    cloud_init = (REPO_ROOT / "deploy/02-factory-runtime/lite-vm/cloud-init.tftpl").read_text(encoding="utf-8")

    assert '"cloudtrace.googleapis.com"' in apis_tf
    assert '"telemetry.googleapis.com"' in apis_tf
    assert '"apphub.googleapis.com"' in apis_tf
    assert '"agentregistry.googleapis.com"' in apis_tf
    for res_name in (
        "hub_monitoring_viewer",
        "hub_logging_viewer",
        "hub_monitoring_metric_writer",
        "hub_cloudtrace_agent",
        "agent_scion_telemetry_writers",
        "deployer_sandbox_agentregistry_editor",
        "deployer_sandbox_apphub_editor",
        "evaluator_sandbox_agentregistry_viewer",
        "evaluator_sandbox_apphub_viewer",
        "janitor_sandbox_agentregistry_editor",
        "janitor_sandbox_apphub_editor",
    ):
        assert f'"{res_name}"' in iam_tf, f"Missing telemetry/registry IAM resource {res_name}"

    assert 'provider: "gcp"' in cloud_init
    assert 'gcp_project_id: "${hub_project_id}"' in cloud_init


def test_stage01_hcl_structural_invariants() -> None:
    """Verifies additive-only IAM across deploy/ and zero wildcards/PII across all Stage 01 custom roles."""
    all_deploy = load_tf_tree(REPO_ROOT / "deploy", "**/*.tf")
    for forbidden_res in ("google_project_iam_policy", "google_project_iam_binding"):
        assert iter_blocks(all_deploy, "resource", forbidden_res) == [], f"Authoritative {forbidden_res} forbidden (INV-02)"

    all_lz = load_tf_tree(LZ_DIR, "*.tf")
    custom_roles = iter_blocks(all_lz, "resource", "google_project_iam_custom_role")
    assert len(custom_roles) == 8
    for _, role_name, body in custom_roles:
        assert '".*"' not in body and '"*"' not in body, f"Wildcard permission forbidden in custom role {role_name}"
        assert "ces.conversations." not in body and "contactcenterinsights." not in body, f"PII perm in {role_name}"
        assert "discoveryengine.userStores.listUserLicenses" not in body, f"PII perm in {role_name}"


@pytest.mark.regression("ISSUE-41")
@pytest.mark.regression("ADV-M3")
@pytest.mark.regression("Q07-F1")
@pytest.mark.regression("Q08-D3")
def test_issue41_simplified_split_sa_custom_roles_and_retired_invoker_sas() -> None:
    """Locks Issue #41 + ADV-M3 + Q07-F1 + Q08-D3: 8 max Custom Roles (incl. 9-perm delete-only sandboxJanitor), 12 max SAs, zero invoker SAs."""
    all_lz = load_tf_tree(LZ_DIR, "*.tf")
    code_lz = strip_hcl_comments(all_lz)

    custom_roles = [name for _, name, _ in iter_blocks(code_lz, "resource", "google_project_iam_custom_role")]
    assert set(custom_roles) == {
        "hub_admin_jwt_signer",
        "inference_vertex_predict",
        "sandbox_evaluator_predict",
        "gecx_sandbox_deployer",
        "gecx_sandbox_evaluator",
        "gecx_sandbox_janitor",
        "adk_sandbox_deployer",
        "sandbox_janitor",
    }
    assert len(custom_roles) <= 8
    jwt_role = [body for _, name, body in iter_blocks(code_lz, "resource", "google_project_iam_custom_role") if name == "hub_admin_jwt_signer"][0]
    jwt_perms = re.findall(r'"([a-z0-9_]+\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+)"', jwt_role)
    assert jwt_perms == ["iam.serviceAccounts.signJwt"]

    # ADV-M3 + Q07-F1 + Q08-D3: sandboxJanitor stays strictly 9 live-valid delete/get/list perms (zero manage, zero invalid aiplatform.operations.get).
    jan_role = [body for _, name, body in iter_blocks(code_lz, "resource", "google_project_iam_custom_role") if name == "sandbox_janitor"][0]
    jan_perms = re.findall(r'"([a-z0-9_]+\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+)"', jan_role)
    assert len(jan_perms) == 9
    assert "aiplatform.operations.get" not in code_lz
    for p in jan_perms:
        verb = p.rsplit(".", 1)[-1]
        assert verb in ("delete", "get", "list"), f"Forbidden non-delete/read verb in sandboxJanitor: {p}"
        assert "predict" not in p and "customJobs" not in p and "userStores" not in p
    for _, res_name, body in iter_blocks(code_lz, "resource", "google_project_iam_member"):
        if "google_service_account.sandbox_janitor" in body:
            assert '"roles/aiplatform.user"' not in body, f"sandbox_janitor must not hold aiplatform.user ({res_name})"
            assert '"roles/run.developer"' not in body, f"sandbox_janitor must not hold run.developer ({res_name})"
            assert "adk_sandbox_deployer" not in body, f"sandbox_janitor must not hold adkSandboxDeployer ({res_name})"

    sas = [name for _, name, _ in iter_blocks(code_lz, "resource", "google_service_account")]
    assert "delta_watcher_invoker" not in sas
    assert "sandbox_janitor_invoker" not in sas
    assert "hub_admin" in sas
    assert len(sas) == 12

    # Issue #53: hub_admin holds zero GCP project roles and is never impersonated by scion_hub or coordinator.
    for _, res_name, body in iter_blocks(code_lz, "resource", "google_project_iam_member"):
        assert "google_service_account.hub_admin" not in body, f"hub_admin must hold zero project IAM roles ({res_name})"
    for _, res_name, body in iter_blocks(code_lz, "resource", "google_service_account_iam_member"):
        if "google_service_account.hub_admin" in body:
            assert "google_service_account.scion_hub" not in body, f"scion_hub must not sign for hub_admin ({res_name})"
            assert "google_service_account.coordinator" not in body, f"coordinator must not actAs hub_admin ({res_name})"

    # Upgrade safety: retired Custom Roles and invoker SAs use removed { destroy = false } handover blocks.
    for retired in (
        "google_project_iam_custom_role.generic_sandbox_deployer",
        "google_project_iam_custom_role.generic_sandbox_evaluator",
        "google_project_iam_custom_role.generic_sandbox_janitor",
        "google_project_iam_custom_role.adk_sandbox_evaluator",
        "google_project_iam_custom_role.adk_sandbox_janitor",
        "google_project_iam_custom_role.adk_sandbox_runtime",
        "google_service_account.delta_watcher_invoker",
        "google_service_account.sandbox_janitor_invoker",
    ):
        assert f"from = {retired}" in code_lz, f"Missing upgrade-safe removed block for {retired}"

    # INV-03: adkSandboxDeployer stays strictly narrowed to 8 Zero-PII Discovery Engine permissions.
    adk_dep = [body for _, name, body in iter_blocks(code_lz, "resource", "google_project_iam_custom_role") if name == "adk_sandbox_deployer"][0]
    perms = re.findall(r'"([a-z0-9_]+\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+)"', adk_dep)
    assert len(perms) == 8
    assert all(p.startswith("discoveryengine.") for p in perms)
    assert "discoveryengine.userStores.listUserLicenses" not in perms

    # Outputs expose scheduled_janitor_enabled and drop retired invoker SA email outputs.
    outputs_tf = (LZ_DIR / "outputs.tf").read_text(encoding="utf-8")
    assert 'output "scheduled_janitor_enabled"' in outputs_tf
    assert 'output "delta_watcher_invoker_sa_email"' not in outputs_tf
    assert 'output "sandbox_janitor_invoker_sa_email"' not in outputs_tf


@pytest.mark.regression("Q04-A-F3")
def test_q04_a_f3_sandbox_vertex_service_agent_roles_pre_granted() -> None:
    """Locks Q04-A-F3: Stage 01 pre-grants both Vertex AI service agent roles before the first Agent Engine deploy.

    Q-01 and Q-04 saw the first CreateReasoningEngine on a new Sandbox add these roles mid-request
    (service-agent-manager SetIamPolicy) and fail the deploy with code 13.
    """
    code_only = strip_hcl_comments((LZ_DIR / "iam_gecx.tf").read_text(encoding="utf-8"))
    blocks = {name: body for _, name, body in iter_blocks(code_only, "resource", "google_project_iam_member")}
    re_role = blocks["sandbox_reasoning_engine_service_agent_role"]
    assert 'role    = "roles/aiplatform.reasoningEngineServiceAgent"' in re_role
    assert "@gcp-sa-aiplatform-re.iam.gserviceaccount.com" in re_role
    assert "project = var.sandbox_project_id" in re_role
    assert "var.enable_sandbox_project && local.enable_adk_sandbox_roles" in re_role
    sa_role = blocks["sandbox_aiplatform_service_agent_role"]
    assert 'role    = "roles/aiplatform.serviceAgent"' in sa_role
    assert "google_project_service_identity.sandbox_aiplatform_agent[0].email" in sa_role
    assert "project = var.sandbox_project_id" in sa_role


@pytest.mark.regression("Q10-F1")
def test_q10_f1_all_stage01_custom_roles_depend_on_enabled_services() -> None:
    """Locks Q10-F1: every Stage 01 custom IAM role waits for google_project_service.enabled."""
    for tf_path in sorted(LZ_DIR.glob("*.tf")):
        code_only = strip_hcl_comments(tf_path.read_text(encoding="utf-8"))
        for _, name, body in iter_blocks(code_only, "resource", "google_project_iam_custom_role"):
            if name == "inference_vertex_predict":
                assert "google_project_service.enabled" in body or "depends_on" in body, f"{tf_path.name}:{name} lacks depends_on"
            else:
                assert "google_project_service.enabled" in body, f"{tf_path.name}:{name} must depend_on google_project_service.enabled"
