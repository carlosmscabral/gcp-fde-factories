# Vertex AI predict-only custom roles, Coordinator orchestration IAM, and Inference project bindings.

resource "google_project_iam_custom_role" "inference_vertex_predict" {
  count = !(length(trimspace(var.existing_inference_predict_role_id)) > 0) ? 1 : 0

  project     = var.inference_project_id
  role_id     = "vertexInferencePredict"
  title       = "Factory Vertex AI Predict-Only"
  description = "Allows Vertex AI model prediction calls for factory agents without ReasoningEngine or endpoint write rights."
  permissions = [
    "aiplatform.endpoints.predict",
  ]

  depends_on = [google_project_service.enabled]
}

locals {
  inference_vertex_predict_role_id = (
    length(trimspace(var.existing_inference_predict_role_id)) > 0
    ? "projects/${var.inference_project_id}/roles/${trimspace(var.existing_inference_predict_role_id)}"
    : google_project_iam_custom_role.inference_vertex_predict[0].id
  )
}

# Explicit predict-only Vertex AI role for Sandbox Evaluator when sandbox_project_id differs from inference_project_id.
resource "google_project_iam_custom_role" "sandbox_evaluator_predict" {
  count = var.enable_sandbox_project ? 1 : 0

  project     = var.sandbox_project_id
  role_id     = "sandboxEvaluatorPredict"
  title       = "Sandbox Evaluator Predict-Only"
  description = "Allows model prediction calls during Sandbox evaluation without creating, updating, or deleting ReasoningEngines."
  permissions = [
    "aiplatform.endpoints.predict",
  ]

  depends_on = [google_project_service.enabled]
}


# --- Coordinator Least-Privilege Orchestration IAM (HC-10: Autonomous Split-SA Spawn) ---
# Scion Hub enforces Policy Troubleshooter actAs checks on the calling agent's assigned SA
# when a coordinator spawns child agents under a different SA (deployer, evaluator, kaizen).
# Keeping coordinator separate from worker preserves ADR-003: leaf workers hold zero actAs grants.
# Coordinator receives roles/iam.serviceAccountUser (actAs only, never TokenCreator, never janitor).

resource "google_project_iam_member" "coordinator_vertex_predict" {
  project = var.inference_project_id
  role    = local.inference_vertex_predict_role_id
  member  = "serviceAccount:${google_service_account.coordinator.email}"
}

resource "google_project_iam_member" "coordinator_service_usage" {
  project = var.inference_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.coordinator.email}"
}

resource "google_project_iam_member" "coordinator_logging" {
  project = var.inference_project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.coordinator.email}"
}

resource "google_project_iam_member" "coordinator_monitoring" {
  project = var.inference_project_id
  role    = "roles/monitoring.metricWriter"
  member  = "serviceAccount:${google_service_account.coordinator.email}"
}

resource "google_service_account_iam_member" "coordinator_act_as_worker" {
  service_account_id = google_service_account.worker.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.coordinator.email}"
}

resource "google_service_account_iam_member" "coordinator_act_as_deployer" {
  count = var.enable_sandbox_project ? 1 : 0

  service_account_id = google_service_account.sandbox_deployer[0].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.coordinator.email}"
}

resource "google_service_account_iam_member" "coordinator_act_as_evaluator" {
  count = var.enable_sandbox_project ? 1 : 0

  service_account_id = google_service_account.sandbox_evaluator[0].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.coordinator.email}"
}

resource "google_service_account_iam_member" "coordinator_act_as_kaizen" {
  count = var.enable_kaizen_gcp_obs ? 1 : 0

  service_account_id = google_service_account.kaizen_viewer[0].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.coordinator.email}"
}

# --- Inference Project Least-Privilege Predict-Only IAM (Worker, Deployer, Evaluator — HC-01 F26/F27) ---

resource "google_project_iam_member" "worker_vertex_predict" {
  project = var.inference_project_id
  role    = local.inference_vertex_predict_role_id
  member  = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_project_iam_member" "deployer_inference_vertex_predict" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.inference_project_id
  role    = local.inference_vertex_predict_role_id
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_project_iam_member" "evaluator_inference_vertex_predict" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.inference_project_id
  role    = local.inference_vertex_predict_role_id
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

resource "google_project_iam_member" "worker_service_usage" {
  project = var.inference_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_project_iam_member" "deployer_inference_service_usage" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.inference_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_project_iam_member" "evaluator_inference_service_usage" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.inference_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

resource "google_project_iam_member" "worker_logging" {
  project = var.inference_project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_project_iam_member" "worker_monitoring" {
  project = var.inference_project_id
  role    = "roles/monitoring.metricWriter"
  member  = "serviceAccount:${google_service_account.worker.email}"
}

