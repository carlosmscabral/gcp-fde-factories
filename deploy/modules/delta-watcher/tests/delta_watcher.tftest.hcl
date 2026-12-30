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

run "accepts_prefix_lengths_34_and_35_for_48_and_49_char_job" {
  command = plan
  variables {
    name_prefix                = "a-bcdefgh-ijklmnop-qrstuvwx-yzabcd"
    delta_watcher_state_object = "delta-watcher/api/cursor.json"
    scheduler_paused           = true
  }

  assert {
    condition     = length(output.job_name) == 48 && output.state_object == "delta-watcher/api/cursor.json" && google_cloud_scheduler_job.delta_watcher_tick.paused == true
    error_message = "34-char prefix must produce a 48-char job name, custom state_object, and paused scheduler."
  }
}

run "accepts_prefix_length_35_for_49_char_job" {
  command = plan
  variables {
    name_prefix = "a-bcdefgh-ijklmnop-qrstuvwx-yzabcde"
  }

  assert {
    condition     = length(output.job_name) == 49
    error_message = "35-char prefix must produce a 49-char job name (defensive ceiling for execution-suffix headroom)."
  }
}

run "rejects_prefix_length_36_for_50_char_job" {
  command = plan
  variables {
    name_prefix = "a-bcdefgh-ijklmnop-qrstuvwx-yzabcdef"
  }
  expect_failures = [var.name_prefix]
}

run "rejects_tracker_repo_with_git_suffix" {
  command = plan
  variables {
    delta_watcher_tracker_repo = "acme/payments-service.git"
  }
  expect_failures = [var.delta_watcher_tracker_repo]
}

run "sibling_scope_labels_inject_sorted_env_and_contract_arg" {
  command = plan
  variables {
    delta_watcher_scope_label          = "Scope:B"
    delta_watcher_sibling_scope_labels = ["Scope:B", "scope:a"]
    delta_watcher_scion_project_id     = "11111111-1111-4111-8111-111111111111"
    delta_watcher_coordinator_agent    = "coord-b"
  }

  assert {
    condition     = tolist(google_cloud_run_v2_job.delta_watcher.template[0].template[0].containers[0].command) == tolist(["python3", "/app/watcher.py"])
    error_message = "Sibling mode must set explicit container command so older images fail closed on unknown args."
  }
  assert {
    condition     = tolist(google_cloud_run_v2_job.delta_watcher.template[0].template[0].containers[0].args) == tolist(["--sibling-contract=1"])
    error_message = "Sibling mode must pass --sibling-contract=1."
  }
  assert {
    condition     = anytrue([for e in google_cloud_run_v2_job.delta_watcher.template[0].template[0].containers[0].env : e.name == "DELTA_WATCHER_SIBLING_SCOPE_LABELS" && e.value == "[\"scope:a\",\"scope:b\"]"])
    error_message = "Sibling mode must emit sorted lowercase DELTA_WATCHER_SIBLING_SCOPE_LABELS JSON."
  }
}

run "rejects_single_element_sibling_scope_list" {
  command = plan
  variables {
    delta_watcher_scope_label          = "scope:a"
    delta_watcher_sibling_scope_labels = ["scope:a"]
  }
  expect_failures = [var.delta_watcher_sibling_scope_labels]
}

run "rejects_own_scope_missing_from_sibling_list" {
  command = plan
  variables {
    delta_watcher_scope_label          = "scope:c"
    delta_watcher_sibling_scope_labels = ["scope:a", "scope:b"]
    delta_watcher_scion_project_id     = "11111111-1111-4111-8111-111111111111"
    delta_watcher_coordinator_agent    = "coord-c"
  }
  expect_failures = [google_cloud_run_v2_job.delta_watcher]
}

run "rejects_scoped_destination_without_uuid_project_id" {
  command = plan
  variables {
    delta_watcher_require_scoped_destination = true
    delta_watcher_scion_project_id           = "not-a-uuid"
  }
  expect_failures = [google_cloud_run_v2_job.delta_watcher]
}

run "scheduler_paused_defaults_to_null_preserving_live_state" {
  command = plan

  assert {
    condition     = var.scheduler_paused == null
    error_message = "scheduler_paused must default to null so terraform apply does not resume a scheduler paused via gcloud."
  }
}
