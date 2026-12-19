# Scion Hub server IAM, sandbox builder and GKE node SAs, operator actAs, and Artifact Registry pull bindings.

resource "google_service_account" "sandbox_builder" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project      = var.sandbox_project_id
  account_id   = "${var.name_prefix}-sbx-builder"
  display_name = "Factory Sandbox Ephemeral PR Cloud Build SA"

  depends_on = [google_project_service.enabled]
}

resource "google_artifact_registry_repository_iam_member" "sandbox_builder_ar_writer" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project    = var.sandbox_project_id
  location   = var.region
  repository = google_artifact_registry_repository.sandbox_images[0].repository_id
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.sandbox_builder[0].email}"
}

resource "google_project_iam_member" "sandbox_builder_logging" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.sandbox_builder[0].email}"
}

resource "google_project_iam_member" "sandbox_builder_usage" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.sandbox_builder[0].email}"
}

resource "google_artifact_registry_repository_iam_member" "deployer_sandbox_ar_reader" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project    = var.sandbox_project_id
  location   = var.region
  repository = google_artifact_registry_repository.sandbox_images[0].repository_id
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

# Read-only cross-project AR bindings so sandbox_builder pulls pack base images from Hub AR
# (with zero write access on Hub AR) and Hub/GKE brokers pull built customer images from Sandbox AR (Wave 2 C1).
resource "google_artifact_registry_repository_iam_member" "sandbox_builder_hub_ar_reader" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project    = var.hub_project_id
  location   = var.region
  repository = google_artifact_registry_repository.scion_images.repository_id
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.sandbox_builder[0].email}"
}

resource "google_artifact_registry_repository_iam_member" "hub_sa_sandbox_ar_reader" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project    = var.sandbox_project_id
  location   = var.region
  repository = google_artifact_registry_repository.sandbox_images[0].repository_id
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.scion_hub.email}"
}

resource "google_project_iam_member" "builder_logging" {
  project = var.hub_project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.release_builder.email}"
}

resource "google_project_iam_member" "builder_storage_viewer" {
  project = var.hub_project_id
  role    = "roles/storage.objectViewer"
  member  = "serviceAccount:${google_service_account.release_builder.email}"
}

# --- Scion Hub Server IAM (required by gcp_iam_check_mode=enforce + assign SA minting) ---

resource "google_project_iam_member" "hub_security_reviewer" {
  for_each = local.unique_target_projects

  project = each.value
  role    = "roles/iam.securityReviewer"
  member  = "serviceAccount:${google_service_account.scion_hub.email}"
}

resource "google_project_iam_member" "hub_ar_reader" {
  project = var.hub_project_id
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:${google_service_account.scion_hub.email}"
}

resource "google_project_iam_member" "hub_logging" {
  project = var.hub_project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.scion_hub.email}"
}

# Native Scion Metrics Dashboard and Cloud Log Query read/write observability roles on hub_project_id.
resource "google_project_iam_member" "hub_monitoring_viewer" {
  project = var.hub_project_id
  role    = "roles/monitoring.viewer"
  member  = "serviceAccount:${google_service_account.scion_hub.email}"
}

resource "google_project_iam_member" "hub_logging_viewer" {
  project = var.hub_project_id
  role    = "roles/logging.viewer"
  member  = "serviceAccount:${google_service_account.scion_hub.email}"
}

resource "google_project_iam_member" "hub_monitoring_metric_writer" {
  project = var.hub_project_id
  role    = "roles/monitoring.metricWriter"
  member  = "serviceAccount:${google_service_account.scion_hub.email}"
}

resource "google_project_iam_member" "hub_cloudtrace_agent" {
  project = var.hub_project_id
  role    = "roles/cloudtrace.agent"
  member  = "serviceAccount:${google_service_account.scion_hub.email}"
}

# Native Scion sciontool GCP telemetry export roles (keyless ADC) for assignable agent SAs on hub_project_id.
locals {
  scion_telemetry_roles = {
    metric_writer = "roles/monitoring.metricWriter"
    trace_agent   = "roles/cloudtrace.agent"
    log_writer    = "roles/logging.logWriter"
  }

  scion_telemetry_agent_sas = merge(
    {
      coordinator = google_service_account.coordinator.email
      worker      = google_service_account.worker.email
    },
    var.enable_sandbox_project ? {
      deployer  = google_service_account.sandbox_deployer[0].email
      evaluator = google_service_account.sandbox_evaluator[0].email
    } : {},
  )

  scion_telemetry_agent_bindings = merge([
    for slot, sa_email in local.scion_telemetry_agent_sas : {
      for rkey, role in local.scion_telemetry_roles :
      "${slot}/${rkey}" => {
        member = "serviceAccount:${sa_email}"
        role   = role
      }
    }
  ]...)
}

resource "google_project_iam_member" "agent_scion_telemetry_writers" {
  for_each = local.scion_telemetry_agent_bindings

  project = var.hub_project_id
  role    = each.value.role
  member  = each.value.member
}

# Grant token minting strictly on the assignable agent SAs (never on sandbox_janitor).
resource "google_service_account_iam_member" "hub_mint_coordinator" {
  service_account_id = google_service_account.coordinator.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.scion_hub.email}"
}

resource "google_service_account_iam_member" "hub_mint_worker" {
  service_account_id = google_service_account.worker.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.scion_hub.email}"
}

resource "google_service_account_iam_member" "hub_mint_deployer" {
  count = var.enable_sandbox_project ? 1 : 0

  service_account_id = google_service_account.sandbox_deployer[0].name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.scion_hub.email}"
}

resource "google_service_account_iam_member" "hub_mint_evaluator" {
  count = var.enable_sandbox_project ? 1 : 0

  service_account_id = google_service_account.sandbox_evaluator[0].name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.scion_hub.email}"
}

# Grant actAs on the assignable SAs and Cloud Build submission rights to customer operators without Editor/Owner.
resource "google_service_account_iam_member" "operator_act_as" {
  for_each = local.operator_sa_pairs

  service_account_id = each.value.sa_name
  role               = "roles/iam.serviceAccountUser"
  member             = each.value.member
}

resource "google_service_account_iam_member" "operator_builder_act_as" {
  for_each = toset(var.factory_operator_members)

  service_account_id = google_service_account.release_builder.name
  role               = "roles/iam.serviceAccountUser"
  member             = each.value
}

# Narrow custom role granting strictly iam.serviceAccounts.signJwt (omits getAccessToken/signBlob/implicitDelegation, Trade-off #3A).
# Wait for iam.googleapis.com activation so the first Stage 01 apply does not race (Q10-F1).
resource "google_project_iam_custom_role" "hub_admin_jwt_signer" {
  project     = var.hub_project_id
  role_id     = "hubAdminJwtSigner"
  title       = "Scion Hub Admin IAP JWT Signer (signJwt Only)"
  description = "Allows explicit factory operators to sign short-lived IAP JWTs for hub_admin without getAccessToken or project roles."
  permissions = ["iam.serviceAccounts.signJwt"]
  depends_on  = [google_project_service.enabled]
}

# Allow explicit customer operators to mint short-lived IAP JWTs via signJwt only (Issue #53, ADV-L8, Wave 2A).
# hub_admin holds zero GCP project roles, holds no self-signing grant, and is never registered as a Scion agent SA (INV-03, INV-04).
resource "google_service_account_iam_member" "operator_hub_admin_sign_jwt" {
  for_each = toset(var.factory_operator_members)

  service_account_id = google_service_account.hub_admin.name
  role               = google_project_iam_custom_role.hub_admin_jwt_signer.id
  member             = each.value
}

# Grant actAs on the assignable agent SAs (coordinator, worker, and optional deployer/evaluator — never janitor or builder)
# so headless Stage 03 (--auth-mode iap-sa) passes Scion Policy Troubleshooter actAs checks on scion start (Q07-F7).
resource "google_service_account_iam_member" "hub_admin_act_as" {
  for_each = local.assignable_sa_map

  service_account_id = each.value
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.hub_admin.email}"
}

resource "google_project_iam_member" "operator_cloudbuild_editor" {
  for_each = toset(var.factory_operator_members)

  project = var.hub_project_id
  role    = "roles/cloudbuild.builds.editor"
  member  = each.value
}

# Allow CI Evaluator and Sandbox Deployer SAs to pull digest-pinned images from the Hub Artifact Registry.
resource "google_project_iam_member" "evaluator_ar_reader" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.hub_project_id
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

resource "google_project_iam_member" "deployer_ar_reader" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.hub_project_id
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

