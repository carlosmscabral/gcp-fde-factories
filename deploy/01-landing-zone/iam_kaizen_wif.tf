# Optional Tier-B read-only Kaizen observability SA and keyless GitHub Actions Workload Identity Federation.

# --- Optional Tier-B Read-Only Kaizen Observability Service Account ---

resource "google_service_account" "kaizen_viewer" {
  count = var.enable_kaizen_gcp_obs ? 1 : 0

  project      = var.inference_project_id
  account_id   = "${var.name_prefix}-kaizen"
  display_name = "Factory Kaizen Read-Only Telemetry Viewer"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account_iam_member" "hub_mint_kaizen_viewer" {
  count = var.enable_kaizen_gcp_obs ? 1 : 0

  service_account_id = google_service_account.kaizen_viewer[0].name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.scion_hub.email}"
}

resource "google_project_iam_member" "kaizen_inference_monitoring" {
  count = var.enable_kaizen_gcp_obs ? 1 : 0

  project = var.inference_project_id
  role    = "roles/monitoring.viewer"
  member  = "serviceAccount:${google_service_account.kaizen_viewer[0].email}"
}

# Allow kaizen_viewer to invoke Vertex AI predict and bill Monitoring calls when kaizen-analyst runs under it (HC-04 F5).
resource "google_project_iam_member" "kaizen_inference_predict" {
  count = var.enable_kaizen_gcp_obs ? 1 : 0

  project = var.inference_project_id
  role    = google_project_iam_custom_role.inference_vertex_predict.id
  member  = "serviceAccount:${google_service_account.kaizen_viewer[0].email}"
}

resource "google_project_iam_member" "kaizen_inference_usage" {
  count = var.enable_kaizen_gcp_obs ? 1 : 0

  project = var.inference_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.kaizen_viewer[0].email}"
}

resource "google_project_iam_member" "kaizen_sandbox_logging" {
  count = var.enable_sandbox_project && var.enable_kaizen_gcp_obs ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/logging.viewer"
  member  = "serviceAccount:${google_service_account.kaizen_viewer[0].email}"
}

# Grant Service Usage Consumer on sandbox_project_id so Cloud Logging clients sending x-goog-user-project avoid HTTP 403 (HC-04 F5).
resource "google_project_iam_member" "kaizen_sandbox_usage" {
  count = var.enable_sandbox_project && var.enable_kaizen_gcp_obs ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.kaizen_viewer[0].email}"
}

# --- Optional Keyless GitHub Actions Workload Identity Federation (for PR Verdict Gate + Janitor) ---

resource "google_iam_workload_identity_pool" "github_actions" {
  count = var.enable_sandbox_project && var.enable_github_wif ? 1 : 0

  project                   = var.sandbox_project_id
  workload_identity_pool_id = "${var.name_prefix}-gh-pool"
  display_name              = "GitHub Actions Verdict Gate Pool"
  description               = "Keyless OIDC federation strictly scoped to authorized customer repositories for PR Verdict verification."

  lifecycle {
    precondition {
      condition     = length(local.wif_repositories) > 0
      error_message = "Set github_repository or github_repositories with at least one 'owner/repo' slug when enable_github_wif is true."
    }
  }

  depends_on = [google_project_service.enabled]
}

resource "google_iam_workload_identity_pool_provider" "github_oidc" {
  count = var.enable_sandbox_project && var.enable_github_wif ? 1 : 0

  project                            = var.sandbox_project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github_actions[0].workload_identity_pool_id
  workload_identity_pool_provider_id = "github-oidc"
  display_name                       = "GitHub Actions OIDC Provider"
  attribute_mapping = {
    "google.subject"             = "assertion.sub"
    "attribute.repository"       = "assertion.repository.lowerAscii()"
    "attribute.actor"            = "assertion.actor"
    "attribute.event_name"       = "assertion.event_name"
    "attribute.job_workflow_ref" = "assertion.job_workflow_ref"
  }
  attribute_condition = local.wif_attribute_condition

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

# Preserve count=[0] resource addresses for primary github_repository so v0.6.0 upgrades need zero state moves (costela M4).
resource "google_service_account_iam_member" "wif_evaluator_impersonation" {
  count = var.enable_sandbox_project && var.enable_github_wif && local.wif_primary_repository != "" ? 1 : 0

  service_account_id = google_service_account.sandbox_evaluator[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_actions[0].name}/attribute.repository/${local.wif_primary_repository}"
}

resource "google_service_account_iam_member" "wif_janitor_impersonation" {
  count = var.enable_sandbox_project && var.enable_github_wif && local.wif_primary_repository != "" ? 1 : 0

  service_account_id = google_service_account.sandbox_janitor[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_actions[0].name}/attribute.repository/${local.wif_primary_repository}"
}

resource "google_service_account_iam_member" "wif_evaluator_impersonation_extra" {
  for_each = var.enable_sandbox_project && var.enable_github_wif ? toset(local.wif_extra_repositories) : toset([])

  service_account_id = google_service_account.sandbox_evaluator[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_actions[0].name}/attribute.repository/${each.value}"
}

resource "google_service_account_iam_member" "wif_janitor_impersonation_extra" {
  for_each = var.enable_sandbox_project && var.enable_github_wif ? toset(local.wif_extra_repositories) : toset([])

  service_account_id = google_service_account.sandbox_janitor[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_actions[0].name}/attribute.repository/${each.value}"
}
