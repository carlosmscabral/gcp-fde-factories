# Ephemeral staging bucket with 1-day auto-delete lifecycle and least-privilege staging IAM.
# Real-time run and token cost enforcement runs natively in Scion (default_max_* and tokenomics.token_budgets, ADR-021/ADR-026).
# Cloud Billing Budgets stay under customer FinOps governance on the Billing Account instead of Stage 01 Terraform (ADR-026).
# Places the staging bucket on sandbox_project_id by default, or on hub_project_id when enable_sandbox_project=false.

locals {
  staging_project_id      = var.enable_sandbox_project ? var.sandbox_project_id : var.hub_project_id
  staging_bucket_location = length(trimspace(var.staging_bucket_location)) > 0 ? trimspace(var.staging_bucket_location) : "US"
}

data "google_storage_project_service_account" "staging_gcs_account" {
  count = length(trimspace(var.staging_bucket_kms_key_name)) > 0 ? 1 : 0

  project    = local.staging_project_id
  depends_on = [google_project_service.enabled]
}

resource "google_kms_crypto_key_iam_member" "staging_bucket_kms" {
  count = length(trimspace(var.staging_bucket_kms_key_name)) > 0 ? 1 : 0

  crypto_key_id = trimspace(var.staging_bucket_kms_key_name)
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${data.google_storage_project_service_account.staging_gcs_account[0].email_address}"
}

data "google_project" "sandbox" {
  count = var.enable_sandbox_project ? 1 : 0

  project_id = var.sandbox_project_id
}

resource "google_storage_bucket" "sandbox_staging" {
  project                     = local.staging_project_id
  name                        = "${local.staging_project_id}-${var.name_prefix}-staging"
  location                    = local.staging_bucket_location
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true

  dynamic "encryption" {
    for_each = length(trimspace(var.staging_bucket_kms_key_name)) > 0 ? [1] : []
    content {
      default_kms_key_name = trimspace(var.staging_bucket_kms_key_name)
    }
  }

  # Remove ephemeral export, import, and Cloud Build source staging files automatically after 1 day.
  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age = 1
    }
  }

  depends_on = [
    google_project_service.enabled,
    google_kms_crypto_key_iam_member.staging_bucket_kms,
  ]
}

resource "google_storage_bucket_iam_member" "deployer_staging_rw" {
  count = var.enable_sandbox_project ? 1 : 0

  bucket = google_storage_bucket.sandbox_staging.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"

  lifecycle {
    replace_triggered_by = [google_storage_bucket.sandbox_staging.location]
  }
}

resource "google_storage_bucket_iam_member" "deployer_staging_bucket_view" {
  count = var.enable_sandbox_project ? 1 : 0

  bucket = google_storage_bucket.sandbox_staging.name
  role   = "roles/storage.bucketViewer"
  member = "serviceAccount:${google_service_account.sandbox_deployer[0].email}"

  lifecycle {
    replace_triggered_by = [google_storage_bucket.sandbox_staging.location]
  }
}

resource "google_storage_bucket_iam_member" "evaluator_staging_ro" {
  count = var.enable_sandbox_project ? 1 : 0

  bucket = google_storage_bucket.sandbox_staging.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.sandbox_evaluator[0].email}"

  lifecycle {
    replace_triggered_by = [google_storage_bucket.sandbox_staging.location]
  }
}

# Cloud Build SA needs staging read/write access when --gcs-source-staging-dir targets this bucket.
resource "google_storage_bucket_iam_member" "builder_staging_rw" {
  bucket = google_storage_bucket.sandbox_staging.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.release_builder.email}"

  lifecycle {
    replace_triggered_by = [google_storage_bucket.sandbox_staging.location]
  }
}

resource "google_storage_bucket_iam_member" "builder_staging_bucket_view" {
  bucket = google_storage_bucket.sandbox_staging.name
  role   = "roles/storage.bucketViewer"
  member = "serviceAccount:${google_service_account.release_builder.email}"

  lifecycle {
    replace_triggered_by = [google_storage_bucket.sandbox_staging.location]
  }
}

resource "google_storage_bucket_iam_member" "sandbox_builder_staging_rw" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  bucket = google_storage_bucket.sandbox_staging.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.sandbox_builder[0].email}"

  lifecycle {
    replace_triggered_by = [google_storage_bucket.sandbox_staging.location]
  }
}

resource "google_storage_bucket_iam_member" "sandbox_builder_staging_bucket_view" {
  count = var.enable_sandbox_project && (local.enable_adk_sandbox_roles || local.enable_generic_sandbox_roles) ? 1 : 0

  bucket = google_storage_bucket.sandbox_staging.name
  role   = "roles/storage.bucketViewer"
  member = "serviceAccount:${google_service_account.sandbox_builder[0].email}"

  lifecycle {
    replace_triggered_by = [google_storage_bucket.sandbox_staging.location]
  }
}

# Explicitly materialize the CES Service Agent on brand-new projects before binding staging IAM (HC-01 F3).
resource "google_project_service_identity" "ces_service_agent" {
  provider = google-beta
  count    = var.enable_sandbox_project && local.enable_gecx_sandbox_roles ? 1 : 0

  project = var.sandbox_project_id
  service = "ces.googleapis.com"

  depends_on = [google_project_service.enabled]
}

resource "google_storage_bucket_iam_member" "ces_service_agent_staging" {
  count = var.enable_sandbox_project && local.enable_gecx_sandbox_roles ? 1 : 0

  bucket = google_storage_bucket.sandbox_staging.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_project_service_identity.ces_service_agent[0].email}"

  lifecycle {
    replace_triggered_by = [google_storage_bucket.sandbox_staging.location]
  }

  depends_on = [google_project_service_identity.ces_service_agent]
}

# Hand over pre-ADR-026 Cloud Billing Budgets and alert topics to customer FinOps without destroying them or requiring billing.budgets.delete.
removed {
  from = google_billing_budget.inference_budget

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_pubsub_topic.budget_alerts

  lifecycle {
    destroy = false
  }
}
