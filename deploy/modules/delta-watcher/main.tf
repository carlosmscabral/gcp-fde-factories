# Portable Cloud Run v2 Job + Cloud Scheduler trigger for the External Delta Watcher (ADR-018, P-7).
# Executes one zero-token poll-filter-persist-wake tick per schedule without exposing an HTTP server
# or port, reaching either a Lite Single-VM Hub or a GKE Hub Internal Load Balancer over Direct VPC Egress.

resource "google_cloud_run_v2_job" "delta_watcher" {
  project             = var.hub_project_id
  name                = "${var.name_prefix}-delta-watcher"
  location            = var.region
  deletion_protection = false

  template {
    task_count = 1

    template {
      service_account = var.delta_watcher_sa_email
      max_retries     = 0
      timeout         = "180s"

      vpc_access {
        egress = "PRIVATE_RANGES_ONLY"
        network_interfaces {
          # Cloud Run v2 requires a relative subnetwork path regardless of www/compute self_link host prefix (HC13-F3, Q09-M1).
          subnetwork = try(regex("projects/[^/\\s]+/regions/[^/\\s]+/subnetworks/[^/\\s]+$", trimspace(var.subnet_self_link)), trimspace(var.subnet_self_link))
        }
      }

      containers {
        image = var.delta_watcher_image
        # Fail closed on older watcher images (no --sibling-contract flag) whenever sibling scope isolation is active.
        command = length(var.delta_watcher_sibling_scope_labels) > 0 ? ["python3", "/app/watcher.py"] : null
        args    = length(var.delta_watcher_sibling_scope_labels) > 0 ? ["--sibling-contract=1"] : null

        env {
          name  = "DELTA_WATCHER_PROVIDER"
          value = "github"
        }
        env {
          name  = "DELTA_WATCHER_REPO"
          value = var.delta_watcher_tracker_repo
        }
        env {
          name  = "DELTA_WATCHER_CONFIG_PATH"
          value = var.delta_watcher_config_path
        }
        env {
          name  = "DELTA_WATCHER_STATE_BUCKET"
          value = var.delta_watcher_state_bucket
        }
        env {
          name  = "DELTA_WATCHER_STATE_OBJECT"
          value = trimspace(var.delta_watcher_state_object)
        }
        env {
          name  = "SCION_HUB_URL"
          value = var.hub_internal_url
        }
        env {
          name  = "SCION_HUB_PROJECT_ID"
          value = var.delta_watcher_scion_project_id
        }
        env {
          name  = "DELTA_WATCHER_COORDINATOR_AGENT"
          value = var.delta_watcher_coordinator_agent
        }
        env {
          name  = "DELTA_WATCHER_RELEASE_LABEL"
          value = var.delta_watcher_release_label
        }
        env {
          name  = "DELTA_WATCHER_HOLD_LABEL"
          value = var.delta_watcher_hold_label
        }
        env {
          name  = "DELTA_WATCHER_SCOPE_LABEL"
          value = var.delta_watcher_scope_label
        }
        env {
          name  = "DELTA_WATCHER_VETO_LABELS"
          value = jsonencode(var.delta_watcher_veto_labels)
        }
        env {
          name  = "DELTA_WATCHER_MAX_CONCURRENT_ISSUES"
          value = tostring(var.delta_watcher_max_concurrent_issues)
        }
        env {
          name  = "DELTA_WATCHER_PAUSED"
          value = tostring(var.delta_watcher_paused)
        }

        dynamic "env" {
          for_each = (var.delta_watcher_require_scoped_destination || length(var.delta_watcher_sibling_scope_labels) > 0) ? [1] : []
          content {
            name  = "DELTA_WATCHER_REQUIRE_SCOPED_DESTINATION"
            value = "true"
          }
        }
        dynamic "env" {
          for_each = length(var.delta_watcher_sibling_scope_labels) > 0 ? [1] : []
          content {
            name  = "DELTA_WATCHER_SIBLING_SCOPE_LABELS"
            value = jsonencode(sort([for s in var.delta_watcher_sibling_scope_labels : lower(trimspace(s))]))
          }
        }
        dynamic "env" {
          for_each = length(trimspace(var.delta_watcher_github_graphql_url)) > 0 ? [1] : []
          content {
            name  = "DELTA_WATCHER_GITHUB_GRAPHQL_URL"
            value = var.delta_watcher_github_graphql_url
          }
        }
        dynamic "env" {
          for_each = length(trimspace(var.delta_watcher_allowed_associations)) > 0 ? [1] : []
          content {
            name  = "DELTA_WATCHER_ALLOWED_ASSOCIATIONS"
            value = var.delta_watcher_allowed_associations
          }
        }

        dynamic "env" {
          for_each = length(trimspace(var.delta_watcher_token_secret_id)) > 0 ? [1] : []
          content {
            name = "GITHUB_TOKEN"
            value_source {
              secret_key_ref {
                secret  = trimspace(var.delta_watcher_token_secret_id)
                version = "latest"
              }
            }
          }
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = length(trimspace(var.delta_watcher_image)) > 0 && length(trimspace(var.delta_watcher_sa_email)) > 0 && length(trimspace(var.delta_watcher_state_bucket)) > 0 && length(trimspace(var.delta_watcher_tracker_repo)) > 0
      error_message = "Set delta_watcher_image, delta_watcher_sa_email, delta_watcher_state_bucket, and delta_watcher_tracker_repo."
    }
    precondition {
      condition = (
        length(var.delta_watcher_sibling_scope_labels) == 0 ||
        (
          length(trimspace(var.delta_watcher_scope_label)) > 0 &&
          contains([for s in var.delta_watcher_sibling_scope_labels : lower(trimspace(s))], lower(trimspace(var.delta_watcher_scope_label)))
        )
      )
      error_message = "When delta_watcher_sibling_scope_labels is non-empty, delta_watcher_scope_label must be non-empty and included in the sibling list (case-insensitive)."
    }
    precondition {
      condition = (
        !(var.delta_watcher_require_scoped_destination || length(var.delta_watcher_sibling_scope_labels) > 0) ||
        (
          can(regex("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", trimspace(var.delta_watcher_scion_project_id))) &&
          length(trimspace(var.delta_watcher_coordinator_agent)) > 0
        )
      )
      error_message = "When delta_watcher_require_scoped_destination is true or sibling scope labels are set, delta_watcher_scion_project_id must be a valid UUID and delta_watcher_coordinator_agent must be non-empty."
    }
  }
}

resource "google_cloud_run_v2_job_iam_member" "delta_watcher_invoker" {
  project  = var.hub_project_id
  location = var.region
  name     = google_cloud_run_v2_job.delta_watcher.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.delta_watcher_sa_email}"
}

resource "google_cloud_scheduler_job" "delta_watcher_tick" {
  project          = var.hub_project_id
  region           = var.region
  name             = "${var.name_prefix}-delta-watcher-tick"
  description      = "Triggers deterministic zero-token External Delta Watcher Cloud Run v2 Job executions against the private Scion Hub."
  schedule         = var.delta_watcher_cadence_cron
  time_zone        = var.delta_watcher_time_zone
  paused           = var.scheduler_paused
  attempt_deadline = "180s"

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.hub_project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.delta_watcher.name}:run"
    body        = base64encode("{}")
    headers = {
      "Content-Type" = "application/json"
    }

    oauth_token {
      service_account_email = var.delta_watcher_sa_email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [
    google_cloud_run_v2_job_iam_member.delta_watcher_invoker,
    google_cloud_run_v2_job.delta_watcher,
  ]
}
