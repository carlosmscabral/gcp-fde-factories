# Optional multi-pack ADK and Gemini Enterprise Sandbox IAM (Issue #41, ADR-003).
# Uses verified Google Cloud predefined roles for Vertex AI Agent Engine, Cloud Run, and Sessions/Memory,
# while keeping a single 8-permission Zero-PII Custom Role (adkSandboxDeployer) strictly for Gemini Enterprise
# Discovery Engine agent registration so predefined roles/discoveryengine.editor never leaks userStores.listUserLicenses.

resource "google_project_iam_custom_role" "adk_sandbox_deployer" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project     = var.sandbox_project_id
  role_id     = "adkSandboxDeployer"
  title       = "ADK Gemini Enterprise Sandbox Agent Lifecycle (Zero-PII)"
  description = "Registers, inspects, and cleans up ephemeral Sandbox agents in Gemini Enterprise without listing user licenses or reading conversations."
  permissions = [
    "discoveryengine.agents.create",
    "discoveryengine.agents.delete",
    "discoveryengine.agents.get",
    "discoveryengine.agents.list",
    "discoveryengine.agents.manage",
    "discoveryengine.agents.update",
    "discoveryengine.licenseConfigs.list",
    "discoveryengine.userStores.get",
  ]

  depends_on = [google_project_service.enabled]
}

resource "google_project_iam_member" "deployer_adk_custom_role" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.adk_sandbox_deployer[0].id
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

# Predefined Vertex AI User and Cloud Run Developer on disposable Sandbox only (never on inference_project_id, worker, or evaluator, INV-03).
resource "google_project_iam_member" "deployer_adk_aiplatform_user" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_project_iam_member" "deployer_adk_run_developer" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/run.developer"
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

# Delete-only least-privilege Custom Role for ADK and Generic Sandbox Janitor (INV-04, ADV-M3).
# Grants strictly list/get/delete permissions with zero create, update, predict, or customJobs rights.
resource "google_project_iam_custom_role" "sandbox_janitor" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project     = var.sandbox_project_id
  role_id     = "sandboxJanitor"
  title       = "Sandbox Ephemeral CI Resource Janitor (Delete-Only)"
  description = "Lists and deletes expired [CI] Vertex AI ReasoningEngines, Gemini Enterprise agents, and Cloud Run services without create, update, or predict rights."
  permissions = [
    "aiplatform.operations.get",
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

resource "google_project_iam_member" "janitor_sandbox_custom_role" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.sandbox_janitor[0].id
  member  = "serviceAccount:${google_service_account.sandbox_janitor[0].email}"
}

# Forget retired ADK Custom Roles from Terraform state without triggering 7-day IAM soft-delete collisions (Issue #41).
removed {
  from = google_project_iam_custom_role.adk_sandbox_evaluator

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_custom_role.adk_sandbox_janitor

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_custom_role.adk_sandbox_runtime

  lifecycle {
    destroy = false
  }
}
