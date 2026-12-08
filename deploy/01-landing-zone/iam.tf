# Core IAM permission sets and primary factory Service Accounts (additive bindings only, zero static JSON keys).
# Split across iam*.tf by domain (Hub, Inference, GECX, ADK, Kaizen/WIF) while keeping identical Terraform addresses.

locals {
  unique_target_projects = toset(compact([
    var.hub_project_id,
    var.inference_project_id,
    var.enable_sandbox_project ? var.sandbox_project_id : "",
  ]))

  # Explicit read permissions for CES metadata without conversations or Insights.
  ces_metadata_read_perms = [
    "ces.agents.get",
    "ces.agents.list",
    "ces.appVersions.get",
    "ces.appVersions.list",
    "ces.apps.get",
    "ces.apps.list",
    "ces.changelogs.get",
    "ces.changelogs.list",
    "ces.deployments.get",
    "ces.deployments.list",
    "ces.evaluationDatasets.get",
    "ces.evaluationDatasets.list",
    "ces.evaluationExpectations.get",
    "ces.evaluationExpectations.list",
    "ces.evaluationResults.get",
    "ces.evaluationResults.list",
    "ces.evaluationRuns.get",
    "ces.evaluationRuns.list",
    "ces.evaluations.get",
    "ces.evaluations.list",
    "ces.examples.get",
    "ces.examples.list",
    "ces.guardrails.get",
    "ces.guardrails.list",
    "ces.locations.get",
    "ces.locations.list",
    "ces.operations.get",
    "ces.operations.list",
    "ces.securitySettings.get",
    "ces.tools.get",
    "ces.tools.list",
    "ces.toolsets.get",
    "ces.toolsets.list",
  ]

  # Deployer write permissions for ephemeral app lifecycle in Sandbox only.
  ces_deployer_write_perms = [
    "ces.agents.create",
    "ces.agents.delete",
    "ces.agents.update",
    "ces.appVersions.create",
    "ces.appVersions.delete",
    "ces.apps.create",
    "ces.apps.delete",
    "ces.apps.export",
    "ces.apps.import",
    "ces.apps.update",
    "ces.evaluationDatasets.create",
    "ces.evaluationDatasets.delete",
    "ces.evaluationDatasets.update",
    "ces.evaluationExpectations.create",
    "ces.evaluationExpectations.delete",
    "ces.evaluationExpectations.update",
    "ces.evaluations.create",
    "ces.evaluations.delete",
    "ces.evaluations.export",
    "ces.evaluations.update",
    "ces.examples.create",
    "ces.examples.delete",
    "ces.examples.update",
    "ces.guardrails.create",
    "ces.guardrails.delete",
    "ces.guardrails.update",
    "ces.tools.create",
    "ces.tools.delete",
    "ces.tools.update",
    "ces.toolsets.create",
    "ces.toolsets.delete",
    "ces.toolsets.update",
  ]

  # Evaluator execution permissions without app or agent write rights.
  ces_evaluator_exec_perms = [
    "ces.apps.runEvaluation",
    "ces.evaluations.export",
    "ces.sessions.bidiRunSession",
    "ces.sessions.runSession",
    "ces.tools.execute",
  ]

  # Assignable agent SAs eligible for human operator actAs grants under gcp_iam_check_mode=enforce.
  assignable_sa_map = merge(
    {
      coordinator = google_service_account.coordinator.name
      worker      = google_service_account.worker.name
    },
    var.enable_sandbox_project ? {
      deployer  = google_service_account.sandbox_deployer[0].name
      evaluator = google_service_account.sandbox_evaluator[0].name
    } : {},
  )

  operator_sa_pairs = merge([
    for member in var.factory_operator_members : {
      for slot, sa_name in local.assignable_sa_map :
      "${slot}/${member}" => { sa_name = sa_name, member = member }
    }
  ]...)

  # Deduplicated, lowercase-normalized GitHub repositories authorized for keyless WIF (HC-11 F2, costela M3/M4).
  # Keeps primary github_repository on count=[0] bindings so v0.6.0 upgrades never suffer count->for_each address moves.
  wif_primary_repository = lower(trimspace(var.github_repository))

  wif_repositories = distinct(compact(concat(
    local.wif_primary_repository != "" ? [local.wif_primary_repository] : [],
    [for repo in var.github_repositories : lower(trimspace(repo))],
  )))

  wif_extra_repositories = [
    for repo in local.wif_repositories : repo
    if repo != local.wif_primary_repository
  ]

  wif_attribute_condition = (
    length(local.wif_repositories) == 1
    ? "assertion.repository.lowerAscii() == '${local.wif_repositories[0]}' && assertion.event_name == 'pull_request'"
    : "assertion.repository.lowerAscii() in [${join(", ", [for repo in local.wif_repositories : "'${repo}'"])}] && assertion.event_name == 'pull_request'"
  )
}


# --- Service Accounts (Additive bindings only, zero static JSON keys) ---

resource "google_service_account" "scion_hub" {
  project      = var.hub_project_id
  account_id   = "${var.name_prefix}-hub"
  display_name = "Scion Hub Server Runtime"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account" "iap_proxy" {
  project      = var.hub_project_id
  account_id   = "${var.name_prefix}-iap"
  display_name = "Scion Cloud Run IAP Proxy (Zero Project Roles)"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account" "hub_admin" {
  project      = var.hub_project_id
  account_id   = "${var.name_prefix}-hub-admin"
  display_name = "Scion Headless Hub Admin Behind Cloud Run IAP (Zero Project Roles)"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account" "coordinator" {
  project      = var.inference_project_id
  account_id   = "${var.name_prefix}-coordinator"
  display_name = "Scion Factory Coordinator (Predict and Child-SA Assign Only)"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account" "worker" {
  project      = var.inference_project_id
  account_id   = "${var.name_prefix}-worker"
  display_name = "Scion SEP Workers (Inference Only)"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account" "sandbox_deployer" {
  count = var.enable_sandbox_project ? 1 : 0

  project      = var.sandbox_project_id
  account_id   = "${var.name_prefix}-deployer"
  display_name = "Factory Sandbox Ephemeral Deployer"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account" "sandbox_evaluator" {
  count = var.enable_sandbox_project ? 1 : 0

  project      = var.sandbox_project_id
  account_id   = "${var.name_prefix}-eval"
  display_name = "Factory Sandbox Evaluator"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account" "sandbox_janitor" {
  count = var.enable_sandbox_project ? 1 : 0

  project      = var.sandbox_project_id
  account_id   = "${var.name_prefix}-janitor"
  display_name = "Factory Sandbox Hourly Janitor"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account" "release_builder" {
  project      = var.hub_project_id
  account_id   = "${var.name_prefix}-builder"
  display_name = "Factory Release Kit Cloud Build SA (Rebuild Mode)"

  depends_on = [google_project_service.enabled]
}

resource "google_artifact_registry_repository_iam_member" "builder_ar_writer" {
  project    = var.hub_project_id
  location   = var.region
  repository = google_artifact_registry_repository.scion_images.repository_id
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.release_builder.email}"
}

# Dedicated Sandbox Cloud Build SA isolated inside sandbox_project_id (costela H3).
# Prevents autonomous coordinator -> deployer chains from writing into hub_project_id Artifact Registry.
