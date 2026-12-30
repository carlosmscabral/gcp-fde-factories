# Optional Provider-Agnostic External Delta Watcher IAM and GCS cursor state (Issue #2).
# Strictly additive (enable_delta_watcher = false by default) with zero Vertex AI or Sandbox grants.

resource "google_service_account" "delta_watcher" {
  count = var.enable_delta_watcher ? 1 : 0

  project      = var.hub_project_id
  account_id   = "${var.name_prefix}-delta-watcher"
  display_name = "External Delta Watcher Cloud Run Runtime"

  depends_on = [google_project_service.enabled]
}

data "google_storage_project_service_account" "hub_gcs_account" {
  count = var.enable_delta_watcher && length(trimspace(var.delta_watcher_bucket_kms_key_name)) > 0 ? 1 : 0

  project    = var.hub_project_id
  depends_on = [google_project_service.enabled]
}

resource "google_kms_crypto_key_iam_member" "delta_watcher_bucket_kms" {
  count = var.enable_delta_watcher && length(trimspace(var.delta_watcher_bucket_kms_key_name)) > 0 ? 1 : 0

  crypto_key_id = trimspace(var.delta_watcher_bucket_kms_key_name)
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${data.google_storage_project_service_account.hub_gcs_account[0].email_address}"
}

resource "google_storage_bucket" "delta_watcher_state" {
  count = var.enable_delta_watcher ? 1 : 0

  project                     = var.hub_project_id
  name                        = "${var.hub_project_id}-${var.name_prefix}-dw-state"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.delta_watcher_bucket_force_destroy

  dynamic "encryption" {
    for_each = length(trimspace(var.delta_watcher_bucket_kms_key_name)) > 0 ? [1] : []
    content {
      default_kms_key_name = trimspace(var.delta_watcher_bucket_kms_key_name)
    }
  }

  versioning {
    enabled = true
  }

  depends_on = [
    google_project_service.enabled,
    google_kms_crypto_key_iam_member.delta_watcher_bucket_kms,
  ]
}

# Scope cursor writes strictly to the delta-watcher/ prefix via IAM Condition (ifGenerationMatch optimistic locking).
resource "google_storage_bucket_iam_member" "delta_watcher_cursor_rw" {
  count = var.enable_delta_watcher ? 1 : 0

  bucket = google_storage_bucket.delta_watcher_state[0].name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.delta_watcher[0].email}"

  condition {
    title       = "delta_watcher_cursor_prefix_only"
    description = "Restrict Delta Watcher object read/write strictly to delta-watcher/ cursor objects."
    expression  = "resource.name.startsWith(\"projects/_/buckets/${google_storage_bucket.delta_watcher_state[0].name}/objects/delta-watcher/\")"
  }
}

resource "google_project_iam_member" "delta_watcher_logging" {
  count = var.enable_delta_watcher ? 1 : 0

  project = var.hub_project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.delta_watcher[0].email}"
}

# Provision the empty Secret Manager metadata container cold-start so IAM binding never hits 404 (HC13-F2).
# Operators add secret versions out-of-band via `gcloud secrets versions add` so no token enters Terraform state.
resource "google_secret_manager_secret" "delta_watcher_tracker_token" {
  count = var.enable_delta_watcher && length(trimspace(var.delta_watcher_token_secret_id)) > 0 ? 1 : 0

  project   = var.hub_project_id
  secret_id = trimspace(var.delta_watcher_token_secret_id)

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled]
}

# Materialize the Cloud Scheduler service agent and allow it to mint OAuth2 tokens directly for delta_watcher (Issue #41, P-7).
# Prevents cold-start projects from stalling on Cloud Scheduler status.code = -1 after enabling cloudscheduler.googleapis.com.
resource "google_project_service_identity" "delta_watcher_scheduler_agent" {
  provider = google-beta
  count    = var.enable_delta_watcher ? 1 : 0

  project = var.hub_project_id
  service = "cloudscheduler.googleapis.com"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account_iam_member" "delta_watcher_scheduler_token_creator" {
  count = var.enable_delta_watcher ? 1 : 0

  service_account_id = google_service_account.delta_watcher[0].name
  # Cloud Run Jobs :run API authenticates via OAuth2 access tokens minted directly for delta_watcher by Cloud Scheduler (matches scheduled_janitor.tf).
  role   = "roles/iam.serviceAccountTokenCreator"
  member = "serviceAccount:${google_project_service_identity.delta_watcher_scheduler_agent[0].email}"

  depends_on = [google_project_service_identity.delta_watcher_scheduler_agent]
}

resource "google_secret_manager_secret_iam_member" "delta_watcher_tracker_token" {
  count = var.enable_delta_watcher && length(trimspace(var.delta_watcher_token_secret_id)) > 0 ? 1 : 0

  project   = var.hub_project_id
  secret_id = google_secret_manager_secret.delta_watcher_tracker_token[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.delta_watcher[0].email}"
}

# Separate for_each secret containers for multi-project delta_watchers so the singular count[0] secret never recreates.
resource "google_secret_manager_secret" "delta_watcher_tracker_tokens" {
  for_each = var.enable_delta_watcher ? toset([for id in var.delta_watcher_token_secret_ids : trimspace(id)]) : toset([])

  project   = var.hub_project_id
  secret_id = each.value

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled]
}

resource "google_secret_manager_secret_iam_member" "delta_watcher_tracker_tokens" {
  for_each = var.enable_delta_watcher ? toset([for id in var.delta_watcher_token_secret_ids : trimspace(id)]) : toset([])

  project   = var.hub_project_id
  secret_id = google_secret_manager_secret.delta_watcher_tracker_tokens[each.key].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.delta_watcher[0].email}"
}

# Forget retired single-purpose invoker SA from state cleanly on upgrades (Issue #41).
removed {
  from = google_service_account.delta_watcher_invoker

  lifecycle {
    destroy = false
  }
}
