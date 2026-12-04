# Optional multi-pack ADK runtime Service Account and Sandbox IAM bindings.

resource "google_service_account" "adk_runtime" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project      = var.sandbox_project_id
  account_id   = "${var.name_prefix}-adk-runtime"
  display_name = "ADK Sandbox Container Runtime (Predict-Only)"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account_iam_member" "deployer_adk_runtime_act_as" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  service_account_id = google_service_account.adk_runtime[0].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_project_iam_member" "adk_runtime_inference_predict" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.inference_project_id
  role    = local.inference_vertex_predict_role_id
  member  = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

resource "google_project_iam_member" "adk_runtime_inference_usage" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.inference_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

resource "google_project_iam_member" "adk_runtime_sandbox_predict" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.sandbox_evaluator_predict[0].id
  member  = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

resource "google_project_iam_member" "adk_runtime_sandbox_usage" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

resource "google_project_iam_member" "adk_runtime_hub_ar_reader" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.hub_project_id
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

# Least-privilege Vertex AI Agent Engine session, memory, and OTEL telemetry role for adk_runtime (HC-11 F1).
# Grants session/memory CRUD and telemetry writes inside sandbox_project_id without reasoningEngines create/delete or IAM rights.

resource "google_project_iam_member" "adk_runtime_sandbox_sessions" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.adk_sandbox_runtime[0].id
  member  = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

# Predefined observability roles on disposable Sandbox prevent SDK drift (e.g. OTLP telemetry.traces.write)
# while adkSandboxRuntime enforces M2 session/memory boundaries without engine lifecycle rights.
resource "google_project_iam_member" "adk_runtime_sandbox_trace_agent" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/cloudtrace.agent"
  member  = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

resource "google_project_iam_member" "adk_runtime_sandbox_log_writer" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

resource "google_project_iam_member" "adk_runtime_sandbox_metric_writer" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/monitoring.metricWriter"
  member  = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

# Predefined Browser role (resourcemanager.projects.get) so OTLP resource detection resolves project metadata without silent 403 (HC12-F3).
resource "google_project_iam_member" "adk_runtime_sandbox_browser" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/browser"
  member  = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

resource "google_project_iam_member" "evaluator_adk_custom_role" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.adk_sandbox_evaluator[0].id
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

resource "google_project_iam_member" "janitor_adk_custom_role" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.adk_sandbox_janitor[0].id
  member  = "serviceAccount:${google_service_account.sandbox_janitor[0].email}"
}

# Predefined Agent Registry and App Hub roles on disposable Sandbox for agent registration, readback, and cleanup.
resource "google_project_iam_member" "deployer_sandbox_agentregistry_editor" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/agentregistry.editor"
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_project_iam_member" "deployer_sandbox_apphub_editor" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/apphub.editor"
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_project_iam_member" "evaluator_sandbox_agentregistry_viewer" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/agentregistry.viewer"
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

resource "google_project_iam_member" "evaluator_sandbox_apphub_viewer" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/apphub.viewer"
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

resource "google_project_iam_member" "janitor_sandbox_agentregistry_editor" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/agentregistry.editor"
  member  = "serviceAccount:${google_service_account.sandbox_janitor[0].email}"
}

resource "google_project_iam_member" "janitor_sandbox_apphub_editor" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/apphub.editor"
  member  = "serviceAccount:${google_service_account.sandbox_janitor[0].email}"
}

