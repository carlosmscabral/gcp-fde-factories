# Optional multi-pack ADK and Gemini Enterprise Sandbox custom IAM roles (explicit, zero wildcards).

# --- Optional Multi-Pack ADK + Gemini Enterprise Sandbox Custom Roles (Explicit, Zero Wildcards) ---

resource "google_project_iam_custom_role" "adk_sandbox_deployer" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project     = var.sandbox_project_id
  role_id     = "adkSandboxDeployer"
  title       = "ADK and Gemini Enterprise Sandbox Ephemeral Deployer"
  description = "Builds ADK Docker images via Cloud Build, deploys ephemeral Agent Engine or Cloud Run runtimes, and registers ephemeral Sandbox agents in Gemini Enterprise."
  permissions = [
    "aiplatform.reasoningEngines.create",
    "aiplatform.reasoningEngines.delete",
    "aiplatform.reasoningEngines.get",
    "aiplatform.reasoningEngines.list",
    "aiplatform.reasoningEngines.query",
    "aiplatform.reasoningEngines.update",
    "cloudbuild.builds.create",
    "cloudbuild.builds.get",
    "cloudbuild.builds.list",
    "discoveryengine.agents.create",
    "discoveryengine.agents.delete",
    "discoveryengine.agents.get",
    "discoveryengine.agents.list",
    "discoveryengine.agents.manage",
    "discoveryengine.agents.update",
    "discoveryengine.licenseConfigs.list",
    "discoveryengine.userStores.get",
    "logging.logEntries.list",
    "run.operations.get",
    "run.revisions.get",
    "run.revisions.list",
    "run.services.create",
    "run.services.delete",
    "run.services.get",
    "run.services.list",
    "run.services.update",
  ]

  depends_on = [google_project_service.enabled]
}

resource "google_project_iam_custom_role" "adk_sandbox_evaluator" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project     = var.sandbox_project_id
  role_id     = "adkSandboxEvaluator"
  title       = "ADK and Gemini Enterprise Sandbox Evaluator"
  description = "Queries ephemeral Vertex AI Agent Engine runtimes, invokes authenticated Cloud Run A2A services, and inspects Gemini Enterprise Sandbox agents without mutating them."
  permissions = [
    "aiplatform.reasoningEngines.get",
    "aiplatform.reasoningEngines.list",
    "aiplatform.reasoningEngines.query",
    "discoveryengine.agents.get",
    "discoveryengine.agents.list",
    "run.routes.invoke",
    "run.services.get",
    "run.services.list",
  ]

  depends_on = [google_project_service.enabled]
}

resource "google_project_iam_custom_role" "adk_sandbox_janitor" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project     = var.sandbox_project_id
  role_id     = "adkSandboxJanitor"
  title       = "ADK and Gemini Enterprise Sandbox Ephemeral Janitor"
  description = "Lists and deletes expired [CI] Vertex AI Agent Engine runtimes, Cloud Run services, and Gemini Enterprise Sandbox registrations."
  permissions = [
    "aiplatform.reasoningEngines.delete",
    "aiplatform.reasoningEngines.get",
    "aiplatform.reasoningEngines.list",
    "discoveryengine.agents.delete",
    "discoveryengine.agents.get",
    "discoveryengine.agents.list",
    "discoveryengine.agents.manage",
    "run.services.delete",
    "run.services.get",
    "run.services.list",
  ]

  depends_on = [google_project_service.enabled]
}

resource "google_project_iam_member" "deployer_adk_custom_role" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.adk_sandbox_deployer[0].id
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

# Allow ADK/Generic Sandbox Deployer to submit PR Dockerfile builds strictly inside sandbox_project_id
# via sandbox_builder (zero write rights in hub_project_id, costela H3) and attach runtime SAs (HC-01 F29).
resource "google_service_account_iam_member" "deployer_builder_act_as" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  service_account_id = google_service_account.sandbox_builder[0].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

# Predefined Logging Viewer on disposable Sandbox so deployer can inspect build and runtime logs without chasing granular log perms.
resource "google_project_iam_member" "deployer_sandbox_logging_viewer" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/logging.viewer"
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_project_iam_member" "deployer_sandbox_cloudbuild_editor" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/cloudbuild.builds.editor"
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_service_account_iam_member" "deployer_worker_act_as" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  service_account_id = google_service_account.worker.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

# Same-project Sandbox ADK Runtime SA for Cloud Run and Agent Engine workloads (HC-02 F10).
# Avoids cross-project SA attachment rejections under constraints/iam.disableCrossProjectServiceAccountUsage
# while holding predict-only rights on inference_project_id and session/telemetry-only rights (zero engine lifecycle or IAM mutations) on sandbox_project_id.

resource "google_project_iam_custom_role" "adk_sandbox_runtime" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project     = var.sandbox_project_id
  role_id     = "adkSandboxRuntime"
  title       = "ADK Sandbox Container Runtime (Sessions, Memory, Telemetry)"
  description = "Allows deployed ADK containers to persist VertexAiSessionService sessions, Memory Bank entries, and OTEL telemetry without engine lifecycle or IAM mutations."
  permissions = [
    "aiplatform.memories.create",
    "aiplatform.memories.generate",
    "aiplatform.memories.get",
    "aiplatform.memories.list",
    "aiplatform.memories.retrieve",
    "aiplatform.sessionEvents.append",
    "aiplatform.sessionEvents.list",
    "aiplatform.sessions.create",
    "aiplatform.sessions.delete",
    "aiplatform.sessions.get",
    "aiplatform.sessions.list",
    "aiplatform.sessions.run",
    "aiplatform.sessions.update",
    "cloudtrace.traces.patch",
    "logging.logEntries.create",
    "monitoring.timeSeries.create",
    "telemetry.traces.write",
  ]

  depends_on = [google_project_service.enabled]
}

