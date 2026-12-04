# GECX Sandbox custom roles, Sandbox service-agent AR readers, and split Sandbox project IAM bindings.

# --- Custom IAM Roles on Sandbox Project ---

resource "google_project_iam_custom_role" "gecx_sandbox_deployer" {
  count = var.enable_sandbox_project && local.enable_gecx_sandbox_roles ? 1 : 0

  project     = var.sandbox_project_id
  role_id     = "gecxSandboxDeployer"
  title       = "GECX Sandbox Ephemeral Deployer"
  description = "Creates, updates, and deletes ephemeral GECX apps in Sandbox without Insights or conversation read access."
  permissions = distinct(concat(local.ces_metadata_read_perms, local.ces_deployer_write_perms))

  depends_on = [google_project_service.enabled]
}

resource "google_project_iam_custom_role" "gecx_sandbox_evaluator" {
  count = var.enable_sandbox_project && local.enable_gecx_sandbox_roles ? 1 : 0

  project     = var.sandbox_project_id
  role_id     = "gecxSandboxEvaluator"
  title       = "GECX Sandbox Evaluator"
  description = "Runs GECX evaluations and synthetic sessions in Sandbox without mutating apps or reading Insights."
  permissions = distinct(concat(local.ces_metadata_read_perms, local.ces_evaluator_exec_perms))

  depends_on = [google_project_service.enabled]
}

resource "google_project_iam_custom_role" "gecx_sandbox_janitor" {
  count = var.enable_sandbox_project && local.enable_gecx_sandbox_roles ? 1 : 0

  project     = var.sandbox_project_id
  role_id     = "gecxSandboxJanitor"
  title       = "GECX Sandbox Ephemeral Janitor"
  description = "Lists and deletes expired ephemeral GECX apps in Sandbox."
  permissions = [
    "ces.apps.delete",
    "ces.apps.get",
    "ces.apps.list",
    "ces.locations.get",
    "ces.locations.list",
    "ces.operations.get",
    "ces.operations.list",
  ]

  depends_on = [google_project_service.enabled]
}

# Explicit predict-only Vertex AI role on Inference Project shared by worker, deployer, and eval SAs.
# Replaces roles/aiplatform.user on worker (HC-01 F26/F27: prevents worker from creating ReasoningEngines
# while enabling Vertex AI harness inference across all 3 assignable agent SAs).

# Materialize Sandbox Cloud Run and Vertex AI service agents so ADK/Generic/Scheduled-Janitor containers pull from Hub Artifact Registry.
resource "google_project_service_identity" "sandbox_cloudrun_agent" {
  provider = google-beta
  count    = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles || var.enable_scheduled_janitor) ? 1 : 0

  project = var.sandbox_project_id
  service = "run.googleapis.com"

  depends_on = [google_project_service.enabled]
}

resource "google_project_iam_member" "sandbox_cloudrun_ar_reader" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles || var.enable_scheduled_janitor) ? 1 : 0

  project = var.hub_project_id
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:${google_project_service_identity.sandbox_cloudrun_agent[0].email}"

  depends_on = [google_project_service_identity.sandbox_cloudrun_agent]
}

resource "google_project_service_identity" "sandbox_aiplatform_agent" {
  provider = google-beta
  count    = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  service = "aiplatform.googleapis.com"

  depends_on = [google_project_service.enabled]
}

resource "google_project_iam_member" "sandbox_aiplatform_ar_reader" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.hub_project_id
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:${google_project_service_identity.sandbox_aiplatform_agent[0].email}"

  depends_on = [google_project_service_identity.sandbox_aiplatform_agent]
}

# Pre-grants the Vertex AI service agent roles before the first CreateReasoningEngine call (Q04-A-F3).
# Without these bindings, the first call makes service-agent-manager add both roles mid-request.
# Q-01 and Q-04 saw that race fail the first Agent Engine deploy with code 13 on a new Sandbox.
resource "google_project_iam_member" "sandbox_aiplatform_service_agent_role" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/aiplatform.serviceAgent"
  member  = "serviceAccount:${google_project_service_identity.sandbox_aiplatform_agent[0].email}"

  depends_on = [google_project_service_identity.sandbox_aiplatform_agent]
}

resource "google_project_iam_member" "sandbox_reasoning_engine_service_agent_role" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/aiplatform.reasoningEngineServiceAgent"
  member  = "serviceAccount:service-${data.google_project.sandbox[0].number}@gcp-sa-aiplatform-re.iam.gserviceaccount.com"

  depends_on = [google_project_service_identity.sandbox_aiplatform_agent]
}

# Materialize the Discovery Engine service identity so immediate GE App creation succeeds on new projects (HC-10 F6, L10).
resource "google_project_service_identity" "sandbox_discoveryengine_agent" {
  provider = google-beta
  count    = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_gecx_sandbox_roles) ? 1 : 0

  project = var.sandbox_project_id
  service = "discoveryengine.googleapis.com"

  depends_on = [google_project_service.enabled]
}

# Unconditional cold-start Artifact Registry Reader bindings on sandbox_images (HC12-F2).
# Grants Vertex AI Reasoning Engine Service Agent (gcp-sa-aiplatform-re), Vertex AI Service Agent
# (gcp-sa-aiplatform), and adk_runtime read rights on PR images in sandbox_images on Attempt 1.
resource "google_artifact_registry_repository_iam_member" "sandbox_agent_engine_re_sandbox_ar_reader" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project    = var.sandbox_project_id
  location   = var.region
  repository = google_artifact_registry_repository.sandbox_images[0].repository_id
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:service-${data.google_project.sandbox[0].number}@gcp-sa-aiplatform-re.iam.gserviceaccount.com"

  depends_on = [google_project_service_identity.sandbox_aiplatform_agent]
}

resource "google_artifact_registry_repository_iam_member" "sandbox_aiplatform_sandbox_ar_reader" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project    = var.sandbox_project_id
  location   = var.region
  repository = google_artifact_registry_repository.sandbox_images[0].repository_id
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_project_service_identity.sandbox_aiplatform_agent[0].email}"

  depends_on = [google_project_service_identity.sandbox_aiplatform_agent]
}

resource "google_artifact_registry_repository_iam_member" "adk_runtime_sandbox_ar_reader" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles ? 1 : 0

  project    = var.sandbox_project_id
  location   = var.region
  repository = google_artifact_registry_repository.sandbox_images[0].repository_id
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.adk_runtime[0].email}"
}

# Optional cross-project binding on hub_project_id for legacy deployments pulling PR images from Hub AR.
resource "google_project_iam_member" "sandbox_agent_engine_re_ar_reader" {
  count = var.enable_sandbox_project && local.enable_adk_sandbox_roles && var.enable_agent_engine_re_ar_reader ? 1 : 0

  project = var.hub_project_id
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:service-${data.google_project.sandbox[0].number}@gcp-sa-aiplatform-re.iam.gserviceaccount.com"
}


# --- Sandbox Project Split IAM ---

resource "google_project_iam_member" "deployer_custom_role" {
  count = var.enable_sandbox_project && local.enable_gecx_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.gecx_sandbox_deployer[0].id
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_project_iam_member" "deployer_service_usage" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_project_iam_member" "evaluator_custom_role" {
  count = var.enable_sandbox_project && local.enable_gecx_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.gecx_sandbox_evaluator[0].id
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

resource "google_project_iam_member" "evaluator_vertex_predict" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.sandbox_evaluator_predict[0].id
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

resource "google_project_iam_member" "evaluator_service_usage" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

resource "google_project_iam_member" "janitor_custom_role" {
  count = var.enable_sandbox_project && local.enable_gecx_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = google_project_iam_custom_role.gecx_sandbox_janitor[0].id
  member  = "serviceAccount:${google_service_account.sandbox_janitor[0].email}"
}

resource "google_project_iam_member" "janitor_service_usage" {
  count = var.enable_sandbox_project ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.sandbox_janitor[0].email}"
}

