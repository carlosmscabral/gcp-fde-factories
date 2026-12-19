# Keyless GitHub Actions Workload Identity Federation (for PR Verdict Gate + Janitor).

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

# Grants sandbox_deployer impersonation to all wif_repositories whenever "gecx" is in var.packs (GECX-A).
# CI-executed CES L2 uses this binding to push declarative JSON/YAML apps while keeping INV-04 Split-SA separation (ADR-005).
# For strict isolation, pair GECX with a dedicated Sandbox project and a GitHub App without workflows: write.
resource "google_service_account_iam_member" "wif_gecx_deployer_impersonation" {
  count = var.enable_sandbox_project && var.enable_github_wif && local.enable_gecx_sandbox_roles && local.wif_primary_repository != "" ? 1 : 0

  service_account_id = google_service_account.sandbox_deployer[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_actions[0].name}/attribute.repository/${local.wif_primary_repository}"
}

resource "google_service_account_iam_member" "wif_gecx_deployer_impersonation_extra" {
  for_each = var.enable_sandbox_project && var.enable_github_wif && local.enable_gecx_sandbox_roles ? toset(local.wif_extra_repositories) : toset([])

  service_account_id = google_service_account.sandbox_deployer[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_actions[0].name}/attribute.repository/${each.value}"
}
