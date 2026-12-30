# Optional Cloud Run v2 IAP Proxy fronting the private Lite Single-VM Scion Hub Web UI.
# Reuses upstream GoogleCloudPlatform/scion extras/cloudrun-iap-proxy over Direct VPC Egress
# with native Cloud Run IAP (iap_enabled = true) and zero allUsers/allAuthenticatedUsers exposure.

locals {
  # Derive the deterministic Cloud Run v2 URL at plan time so cloud-init avoids a cycle with the service resource.
  iap_proxy_deterministic_url = var.enable_iap_proxy ? "https://${var.name_prefix}-iap-proxy-${data.google_project.hub[0].number}.${var.region}.run.app" : ""
  normalized_hub_public_url   = length(trimspace(var.hub_public_url)) > 0 ? trimsuffix(trim(lower(trimspace(var.hub_public_url)), "/"), ":443") : ""
  effective_hub_public_url    = length(local.normalized_hub_public_url) > 0 ? local.normalized_hub_public_url : local.iap_proxy_deterministic_url
}

data "google_project" "hub" {
  count = var.enable_iap_proxy ? 1 : 0

  project_id = var.hub_project_id
}

resource "google_project_service_identity" "iap_sa" {
  count = var.enable_iap_proxy ? 1 : 0

  provider = google-beta
  project  = var.hub_project_id
  service  = "iap.googleapis.com"
}

resource "google_cloud_run_v2_service" "iap_proxy" {
  count = var.enable_iap_proxy ? 1 : 0

  provider            = google-beta
  project             = var.hub_project_id
  name                = "${var.name_prefix}-iap-proxy"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  launch_stage        = "BETA"
  iap_enabled         = true
  deletion_protection = false

  template {
    service_account = var.iap_proxy_sa_email
    # Preserve long-lived WebSocket and SSE streams for Scion Web UI terminals and live chat.
    timeout = "3600s"

    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }

    vpc_access {
      egress = "PRIVATE_RANGES_ONLY"
      network_interfaces {
        # Cloud Run v2 requires a relative subnetwork path regardless of www/compute self_link host prefix (HC13-F3, Q09-M1).
        subnetwork = try(regex("projects/[^/\\s]+/regions/[^/\\s]+/subnetworks/[^/\\s]+$", trimspace(var.subnet_self_link)), trimspace(var.subnet_self_link))
      }
    }

    containers {
      image = var.iap_proxy_image

      ports {
        container_port = 8080
      }

      env {
        name  = "TARGET_URL"
        value = "http://${google_compute_instance.scion_hub_vm.network_interface[0].network_ip}:8080"
      }

      env {
        name  = "PRESERVE_HOST"
        value = "true"
      }

      startup_probe {
        http_get {
          path = "/proxy-healthz"
          port = 8080
        }
        initial_delay_seconds = 2
        period_seconds        = 5
        failure_threshold     = 6
      }
    }
  }

  lifecycle {
    # Ignore API-populated scaling zeroes (Q04-B-F1) and GA promotion of launch_stage (P1-14) so plans stay clean.
    ignore_changes = [scaling, launch_stage]

    precondition {
      condition     = length(trimspace(var.iap_proxy_image)) > 0 && length(trimspace(var.iap_proxy_sa_email)) > 0 && length(var.iap_proxy_members) > 0
      error_message = "Set iap_proxy_image, iap_proxy_sa_email, and at least one iap_proxy_members principal when enable_iap_proxy is true."
    }
  }
}

# Authorize only the Google-managed IAP service agent to invoke Cloud Run (zero allUsers window).
resource "google_cloud_run_v2_service_iam_member" "iap_proxy_invoker" {
  count = var.enable_iap_proxy ? 1 : 0

  provider = google-beta
  project  = google_cloud_run_v2_service.iap_proxy[0].project
  location = google_cloud_run_v2_service.iap_proxy[0].location
  name     = google_cloud_run_v2_service.iap_proxy[0].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_project_service_identity.iap_sa[0].email}"
}

# Grant IAP web access strictly to explicit principals (compliant with iam.allowedPolicyMemberDomains).
resource "google_iap_web_cloud_run_service_iam_member" "iap_proxy_accessors" {
  for_each = var.enable_iap_proxy ? toset(var.iap_proxy_members) : toset([])

  provider               = google-beta
  project                = google_cloud_run_v2_service.iap_proxy[0].project
  location               = google_cloud_run_v2_service.iap_proxy[0].location
  cloud_run_service_name = google_cloud_run_v2_service.iap_proxy[0].name
  role                   = "roles/iap.httpsResourceAccessor"
  member                 = each.value
}

# Optionally authorize the zero-project-role headless Hub admin SA strictly on this IAP proxy (Issue #53).
resource "google_iap_web_cloud_run_service_iam_member" "iap_proxy_hub_admin" {
  count = var.enable_iap_proxy && length(trimspace(var.hub_admin_sa_email)) > 0 ? 1 : 0

  provider               = google-beta
  project                = google_cloud_run_v2_service.iap_proxy[0].project
  location               = google_cloud_run_v2_service.iap_proxy[0].location
  cloud_run_service_name = google_cloud_run_v2_service.iap_proxy[0].name
  role                   = "roles/iap.httpsResourceAccessor"
  member                 = "serviceAccount:${trimspace(var.hub_admin_sa_email)}"
}
