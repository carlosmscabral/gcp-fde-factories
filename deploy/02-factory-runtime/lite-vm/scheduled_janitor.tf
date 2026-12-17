# Optional Scheduled Out-of-Band Hourly Sandbox Janitor Cloud Run v2 Job + Cloud Scheduler (ADR-021, INV-21).
# Runs strictly inside sandbox_project_id under sandbox_janitor SA with a digest-pinned @sha256: pack runtime image,
# deleting expired [CI] / factory_ci=true resources even when CI workflows crash before if: always() teardown.

locals {
  # Auto-enable the hourly Scheduled Janitor whenever a Sandbox project is supplied unless opted out via false (ADR-005, N4).
  effective_enable_scheduled_janitor = (
    var.enable_scheduled_janitor != null
    ? var.enable_scheduled_janitor
    : length(trimspace(var.sandbox_project_id)) > 0
  )

  scheduled_janitor_args = (
    var.scheduled_janitor_pack == "gecx" ? [
      "/opt/gecx-factory/scripts/sandbox_janitor.py",
      "--sandbox-project", var.sandbox_project_id,
      "--location", var.scheduled_janitor_gecx_location,
      "--max-age-hours", tostring(var.scheduled_janitor_max_age_hours),
      "--use-metadata-token",
      "--apply",
    ] :
    var.scheduled_janitor_pack == "adk" ? concat(
      [
        "/opt/adk-factory/sandbox_janitor.py",
        "--project", var.sandbox_project_id,
        "--regions", join(",", var.scheduled_janitor_regions),
        "--max-age-hours", tostring(var.scheduled_janitor_max_age_hours),
        "--use-metadata-token",
        "--apply",
      ],
      length(trimspace(var.scheduled_janitor_ge_app)) > 0 ? [
        "--ge-app", trimspace(var.scheduled_janitor_ge_app),
        "--ge-location", var.scheduled_janitor_ge_location,
      ] : [],
      flatten([for agent in var.scheduled_janitor_skip_ge_agents : ["--skip-ge-agent", agent]]),
    ) :
    [
      "/opt/generic-factory/sandbox_janitor.py",
      "--project", var.sandbox_project_id,
      "--regions", join(",", var.scheduled_janitor_regions),
      "--ttl-hours", tostring(var.scheduled_janitor_max_age_hours),
      "--use-metadata-token",
      "--apply",
    ]
  )
}

resource "google_cloud_run_v2_job" "sandbox_janitor" {
  count = local.effective_enable_scheduled_janitor ? 1 : 0

  project             = var.sandbox_project_id
  name                = "${var.name_prefix}-${var.scheduled_janitor_pack}-janitor"
  location            = var.region
  deletion_protection = false

  template {
    task_count = 1

    template {
      service_account = var.sandbox_janitor_sa_email
      max_retries     = 1
      timeout         = "300s"

      containers {
        image   = var.scheduled_janitor_image
        command = ["/opt/gcp-fde/.venv/bin/python"]
        args    = local.scheduled_janitor_args
      }
    }
  }

  lifecycle {
    precondition {
      condition     = length(trimspace(var.sandbox_project_id)) > 0 && length(trimspace(var.sandbox_janitor_sa_email)) > 0 && length(trimspace(var.scheduled_janitor_image)) > 0
      error_message = "Set sandbox_project_id, sandbox_janitor_sa_email, and scheduled_janitor_image when enable_scheduled_janitor is enabled (or set enable_scheduled_janitor = false to opt out)."
    }
  }
}

resource "google_cloud_run_v2_job_iam_member" "sandbox_janitor_invoker" {
  count = local.effective_enable_scheduled_janitor ? 1 : 0

  project  = var.sandbox_project_id
  location = var.region
  name     = google_cloud_run_v2_job.sandbox_janitor[0].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.sandbox_janitor_sa_email}"
}

resource "google_cloud_scheduler_job" "sandbox_janitor_hourly" {
  count = local.effective_enable_scheduled_janitor ? 1 : 0

  project          = var.sandbox_project_id
  region           = var.region
  name             = "${var.name_prefix}-${var.scheduled_janitor_pack}-janitor-hourly"
  description      = "Triggers hourly out-of-band Sandbox Janitor sweeps deleting expired [CI] resources (ADR-021)."
  schedule         = var.scheduled_janitor_cron
  time_zone        = var.scheduled_janitor_time_zone
  attempt_deadline = "320s"

  retry_config {
    retry_count = 1
  }

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.sandbox_project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.sandbox_janitor[0].name}:run"
    body        = base64encode("{}")
    headers = {
      "Content-Type" = "application/json"
    }

    oauth_token {
      service_account_email = var.sandbox_janitor_sa_email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [
    google_cloud_run_v2_job_iam_member.sandbox_janitor_invoker,
    google_cloud_run_v2_job.sandbox_janitor,
  ]
}
