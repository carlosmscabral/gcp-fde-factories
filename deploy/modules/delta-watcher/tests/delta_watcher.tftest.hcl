# Behavioral Terraform contract tests for the portable External Delta Watcher module (Lite VM and HA GKE).

mock_provider "google" {}

variables {
  hub_project_id             = "hub-proj-a"
  region                     = "us-central1"
  name_prefix                = "fac-dw"
  subnet_self_link           = "https://www.googleapis.com/compute/v1/projects/hub-proj-a/regions/us-central1/subnetworks/scion"
  hub_internal_url           = "http://10.42.0.15:8080"
  delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  delta_watcher_sa_email     = "fac-dw-delta-watcher@hub-proj-a.iam.gserviceaccount.com"
  delta_watcher_state_bucket = "hub-proj-a-fac-dw-dw-state"
  delta_watcher_tracker_repo = "acme/payments-service"
}

run "creates_private_job_and_oauth_scheduler_for_lite_vm_and_gke" {
  command = plan

  assert {
    condition     = google_cloud_run_v2_job.delta_watcher.template[0].task_count == 1 && google_cloud_run_v2_job.delta_watcher.template[0].template[0].max_retries == 0
    error_message = "Delta Watcher must run as a single-task non-retrying Cloud Run v2 Job."
  }
  assert {
    condition     = google_cloud_run_v2_job.delta_watcher.template[0].template[0].vpc_access[0].network_interfaces[0].subnetwork == "projects/hub-proj-a/regions/us-central1/subnetworks/scion"
    error_message = "HC13-F3: Cloud Run v2 Direct VPC Egress requires a relative subnetwork path."
  }
  assert {
    condition     = google_cloud_run_v2_job_iam_member.delta_watcher_invoker.role == "roles/run.invoker"
    error_message = "Delta Watcher SA must hold job-scoped roles/run.invoker."
  }
  assert {
    condition     = strcontains(google_cloud_scheduler_job.delta_watcher_tick.http_target[0].uri, ":run") && google_cloud_scheduler_job.delta_watcher_tick.http_target[0].oauth_token[0].service_account_email == var.delta_watcher_sa_email
    error_message = "Cloud Scheduler must trigger the Cloud Run v2 Job :run endpoint via OAuth2 token."
  }
}

run "supports_gke_internal_load_balancer_hub_url" {
  command = plan
  variables {
    hub_internal_url = "https://scion-hub-ilb.internal:443"
  }

  assert {
    condition     = anytrue([for e in google_cloud_run_v2_job.delta_watcher.template[0].template[0].containers[0].env : e.name == "SCION_HUB_URL" && e.value == "https://scion-hub-ilb.internal:443"])
    error_message = "Delta Watcher module must accept GKE internal load balancer URLs cleanly."
  }
}

run "rejects_unpinned_image" {
  command = plan
  variables {
    delta_watcher_image = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher:latest"
  }
  expect_failures = [var.delta_watcher_image]
}

run "normalizes_compute_googleapis_subnet_prefix" {
  command = plan
  variables {
    subnet_self_link = "https://compute.googleapis.com/compute/v1/projects/host-proj/regions/us-central1/subnetworks/shared-sub"
  }

  assert {
    condition     = google_cloud_run_v2_job.delta_watcher.template[0].template[0].vpc_access[0].network_interfaces[0].subnetwork == "projects/host-proj/regions/us-central1/subnetworks/shared-sub"
    error_message = "Q09-M1: Delta Watcher must normalize compute.googleapis.com subnet self_links to relative paths."
  }
}
