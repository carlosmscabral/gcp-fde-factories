# Predefined Cloud Run Sandbox IAM bindings for packs/generic (Issue #41, ADR-003).
# Uses verified Google Cloud predefined roles with zero setIamPolicy or PII permissions instead of custom roles.
# Enabled strictly when both enable_sandbox_project and enable_generic_sandbox_roles are true.

resource "google_project_iam_member" "deployer_generic_run_developer" {
  count = var.enable_sandbox_project && local.enable_generic_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/run.developer"
  member  = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"
}

resource "google_project_iam_member" "evaluator_generic_run_invoker" {
  count = var.enable_sandbox_project && local.enable_generic_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/run.invoker"
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

resource "google_project_iam_member" "evaluator_generic_run_viewer" {
  count = var.enable_sandbox_project && local.enable_generic_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/run.viewer"
  member  = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"
}

# sandbox_janitor stays excluded from Scion Hub and Coordinator delegation (INV-04).
resource "google_project_iam_member" "janitor_generic_run_developer" {
  count = var.enable_sandbox_project && local.enable_generic_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  role    = "roles/run.developer"
  member  = "serviceAccount:${google_service_account.sandbox_janitor[0].email}"
}

# Forget retired Generic Custom Roles from Terraform state without triggering 7-day IAM soft-delete collisions (Issue #41).
removed {
  from = google_project_iam_custom_role.generic_sandbox_deployer

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_custom_role.generic_sandbox_evaluator

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_custom_role.generic_sandbox_janitor

  lifecycle {
    destroy = false
  }
}
