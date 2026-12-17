# Out-of-Band Hourly Scheduled Sandbox Janitor IAM in sandbox_project_id (ADR-005, INV-07, Issue #41).
# Defaults to enabled whenever enable_sandbox_project = true (set enable_scheduled_janitor = false to opt out)
# and preserves INV-04: sandbox_janitor is never registered on Scion Hub and never receives Coordinator actAs grants.
# Note: Image pulls from Hub AR are executed by sandbox_cloudrun_agent (iam_gecx.tf), so sandbox_janitor
# receives zero Artifact Registry or Hub permissions (ADV-L15 least-privilege).

# Materialize the Sandbox Cloud Scheduler service agent on cold-start projects before binding token minting.
resource "google_project_service_identity" "sandbox_scheduler_agent" {
  provider = google-beta
  count    = var.enable_sandbox_project && var.enable_scheduled_janitor ? 1 : 0

  project = var.sandbox_project_id
  service = "cloudscheduler.googleapis.com"

  depends_on = [google_project_service.enabled]
}

resource "google_service_account_iam_member" "sandbox_janitor_scheduler_token_creator" {
  count = var.enable_sandbox_project && var.enable_scheduled_janitor ? 1 : 0

  service_account_id = google_service_account.sandbox_janitor[0].name
  # Cloud Run Jobs :run API authenticates via OAuth2 access tokens minted directly for sandbox_janitor by Sandbox Cloud Scheduler (Issue #41).
  role   = "roles/iam.serviceAccountTokenCreator"
  member = "serviceAccount:${google_project_service_identity.sandbox_scheduler_agent[0].email}"

  depends_on = [google_project_service_identity.sandbox_scheduler_agent]
}

# Forget retired single-purpose invoker SA from state cleanly on upgrades (Issue #41).
removed {
  from = google_service_account.sandbox_janitor_invoker

  lifecycle {
    destroy = false
  }
}
