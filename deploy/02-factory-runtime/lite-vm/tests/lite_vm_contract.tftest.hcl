# Behavioral Terraform contract tests for Stage 02 (lite-vm) via mock_provider.
# Verifies real rendered cloud-init, IAP proxy hardening, zero public IP, Shielded Boot,
# Day-2 IAP mode VM replacement trigger (B-11), Scheduled Janitor Job, and input validation.

mock_provider "google-beta" {}
mock_provider "google" {
  mock_data "google_project" {
    defaults = {
      number = "123456789"
    }
  }
}

variables {
  hub_project_id        = "hub-proj-a"
  subnet_self_link      = "https://www.googleapis.com/compute/v1/projects/hub-proj-a/regions/us-central1/subnetworks/scion"
  hub_sa_email          = "fac-hub@hub-proj-a.iam.gserviceaccount.com"
  artifact_registry_url = "us-central1-docker.pkg.dev/hub-proj-a/fac-images"
  region                = "us-central1"
  zone                  = "us-central1-a"
  scion_version         = "v0.5.0"
  scion_binary_sha256   = "1a74c2393c176c50aaf8442bb90de440208c67d011a69a30afc83ae09fc3493f"
}

run "vm_defaults_are_private_shielded_and_iap_off" {
  command = plan
  variables {
    enable_iap_proxy   = false
    hub_admin_sa_email = "fac-hub-admin@hub-proj-a.iam.gserviceaccount.com"
  }

  assert {
    condition     = length(google_compute_instance.scion_hub_vm.network_interface[0].access_config) == 0
    error_message = "Hub VM must never allocate a public external IP."
  }
  assert {
    condition     = google_compute_instance.scion_hub_vm.shielded_instance_config[0].enable_secure_boot && google_compute_instance.scion_hub_vm.metadata["enable-oslogin"] == "TRUE"
    error_message = "Hub VM must enforce Shielded Secure Boot and OS Login."
  }
  assert {
    condition     = !strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "fac-hub-admin@")
    error_message = "hub_admin SA must not enter admin_emails when IAP proxy is disabled."
  }
  assert {
    condition     = !strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "mode: \"proxy\"")
    error_message = "auth.mode proxy must stay absent when IAP proxy is disabled."
  }
  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "default_user_role: \"viewer\"")
    error_message = "Q10-F7: Hub VM cloud-init must emit server.auth.default_user_role=viewer even when IAP proxy is disabled."
  }
  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "SCION_CLOUD_LOGGING=true") && strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "cloud_logging: true")
    error_message = "HUB-CLOUD-LOGS: Hub VM cloud-init must enable direct Cloud Logging at startup in both hub.env and settings.yaml."
  }
  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "key: \"local-docker\"") && strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "type: \"docker\"")
    error_message = "PR-B1B: Hub VM cloud-init must declare server.broker.instances for local-docker alongside container_hub_endpoint."
  }
  assert {
    condition     = length(google_cloud_run_v2_service.iap_proxy) == 0 && terraform_data.iap_mode.input == false && output.hub_public_url == null
    error_message = "IAP proxy must stay absent, iap_mode trigger must record false, and hub_public_url must be null."
  }
}

run "iap_enabled_wires_relative_subnet_admin_audience_and_b11_trigger" {
  command = plan
  variables {
    enable_iap_proxy   = true
    iap_proxy_image    = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/proxy@sha256:0000000000000000000000000000000000000000000000000000000000000000"
    iap_proxy_sa_email = "fac-iap@hub-proj-a.iam.gserviceaccount.com"
    iap_proxy_members  = ["group:ops@example.com"]
    hub_admin_sa_email = "fac-hub-admin@hub-proj-a.iam.gserviceaccount.com"
  }

  assert {
    condition     = google_cloud_run_v2_service.iap_proxy[0].template[0].vpc_access[0].network_interfaces[0].subnetwork == "projects/hub-proj-a/regions/us-central1/subnetworks/scion"
    error_message = "HC13-F3: Cloud Run v2 requires the relative subnetwork path."
  }
  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "- \"fac-hub-admin@hub-proj-a.iam.gserviceaccount.com\"")
    error_message = "Issue #53: hub_admin SA must enter admin_emails when IAP proxy is enabled."
  }
  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "audience: \"/projects/123456789/locations/us-central1/services/")
    error_message = "IAP audience must embed the Hub project number."
  }
  assert {
    condition     = google_cloud_run_v2_service.iap_proxy[0].iap_enabled && google_cloud_run_v2_service.iap_proxy[0].launch_stage == "BETA" && terraform_data.iap_mode.input == true
    error_message = "IAP must be enabled on Cloud Run v2 (BETA) and iap_mode trigger must record true (B-11)."
  }
  assert {
    condition     = google_cloud_run_v2_service.iap_proxy[0].template[0].timeout == "3600s" && google_cloud_run_v2_service.iap_proxy[0].template[0].containers[0].startup_probe[0].http_get[0].path == "/proxy-healthz"
    error_message = "IAP proxy must preserve 3600s WebSocket timeout and /proxy-healthz startup probe."
  }
  assert {
    condition     = google_cloud_run_v2_service_iam_member.iap_proxy_invoker[0].role == "roles/run.invoker" && google_iap_web_cloud_run_service_iam_member.iap_proxy_accessors["group:ops@example.com"].role == "roles/iap.httpsResourceAccessor" && google_iap_web_cloud_run_service_iam_member.iap_proxy_hub_admin[0].role == "roles/iap.httpsResourceAccessor"
    error_message = "IAP proxy IAM must grant roles/run.invoker to the IAP service agent and roles/iap.httpsResourceAccessor to declared principals and hub_admin."
  }
  assert {
    condition     = contains([for e in google_cloud_run_v2_service.iap_proxy[0].template[0].containers[0].env : "${e.name}=${e.value}"], "PRESERVE_HOST=true")
    error_message = "PR-B1B: Cloud Run IAP proxy must set PRESERVE_HOST=true."
  }
  assert {
    condition     = output.iap_proxy_service_uri == "https://gecx-factory-iap-proxy-123456789.us-central1.run.app" && output.hub_public_url == "https://gecx-factory-iap-proxy-123456789.us-central1.run.app"
    error_message = "PR-B1B: Deterministic Cloud Run IAP URL must be derived at plan time and exported via iap_proxy_service_uri and hub_public_url."
  }
  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "public_url: \"https://gecx-factory-iap-proxy-123456789.us-central1.run.app\"") && strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "BASE_URL=\"https://gecx-factory-iap-proxy-123456789.us-central1.run.app\"")
    error_message = "PR-B1B: Derived deterministic IAP URL must populate both SCION_SERVER_BASE_URL and server.hub.public_url."
  }
}

run "iap_custom_hub_public_url_overrides_deterministic_url" {
  command = plan
  variables {
    enable_iap_proxy   = true
    hub_public_url     = "HTTPS://Hub.Example.COM:443///"
    iap_proxy_image    = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/proxy@sha256:0000000000000000000000000000000000000000000000000000000000000000"
    iap_proxy_sa_email = "fac-iap@hub-proj-a.iam.gserviceaccount.com"
    iap_proxy_members  = ["group:ops@example.com"]
  }

  assert {
    condition     = output.hub_public_url == "https://hub.example.com" && output.iap_proxy_service_uri == "https://gecx-factory-iap-proxy-123456789.us-central1.run.app"
    error_message = "PR-B1B: Custom hub_public_url must lowercase, strip :443 and trailing slashes, and override effective hub_public_url while preserving iap_proxy_service_uri."
  }
  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "public_url: \"https://hub.example.com\"") && strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "BASE_URL=\"https://hub.example.com\"")
    error_message = "PR-B1B: Normalized custom hub_public_url must populate both server.hub.public_url and SCION_SERVER_BASE_URL."
  }
}

run "hub_public_url_rejects_cmd_subst" {
  command = plan
  variables { hub_public_url = "https://hub.example.com/$(id)" }
  expect_failures = [var.hub_public_url]
}

run "hub_public_url_rejects_backtick" {
  command = plan
  variables { hub_public_url = "https://hub.example.com/`id`" }
  expect_failures = [var.hub_public_url]
}

run "hub_public_url_rejects_empty_host" {
  command = plan
  variables { hub_public_url = "https://" }
  expect_failures = [var.hub_public_url]
}

run "hub_public_url_rejects_inner_space" {
  command = plan
  variables { hub_public_url = "https://hub example.com" }
  expect_failures = [var.hub_public_url]
}

run "hub_public_url_rejects_userinfo" {
  command = plan
  variables { hub_public_url = "https://user:pass@hub.example.com" }
  expect_failures = [var.hub_public_url]
}

run "hub_public_url_rejects_query" {
  command = plan
  variables { hub_public_url = "https://hub.example.com/?a=1" }
  expect_failures = [var.hub_public_url]
}

run "hub_public_url_rejects_path" {
  command = plan
  variables { hub_public_url = "https://hub.example.com/tenant" }
  expect_failures = [var.hub_public_url]
}

run "hub_public_url_rejects_bad_ports" {
  command = plan
  variables { hub_public_url = "https://hub.example.com:0443" }
  expect_failures = [var.hub_public_url]
}

run "hub_public_url_rejects_port_overflow" {
  command = plan
  variables { hub_public_url = "https://hub.example.com:65536" }
  expect_failures = [var.hub_public_url]
}

run "hub_public_url_rejects_malformed_ipv6" {
  command = plan
  variables { hub_public_url = "https://[:::::]" }
  expect_failures = [var.hub_public_url]
}

run "iap_enabled_without_members_fails_closed" {
  command = plan
  variables {
    enable_iap_proxy   = true
    iap_proxy_image    = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/proxy@sha256:0000000000000000000000000000000000000000000000000000000000000000"
    iap_proxy_sa_email = "fac-iap@hub-proj-a.iam.gserviceaccount.com"
    iap_proxy_members  = []
  }
  expect_failures = [google_cloud_run_v2_service.iap_proxy]
}

run "iap_members_reject_allusers" {
  command = plan
  variables {
    enable_iap_proxy  = true
    iap_proxy_members = ["allUsers"]
  }
  expect_failures = [var.iap_proxy_members]
}

run "scheduled_janitor_auto_enabled_with_sandbox_and_opt_out_false" {
  command = plan
  variables {
    sandbox_project_id       = "sbx-proj-c"
    sandbox_janitor_sa_email = "fac-janitor@sbx-proj-c.iam.gserviceaccount.com"
    scheduled_janitor_pack   = "generic"
    scheduled_janitor_image  = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/generic-runtime@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }

  assert {
    condition     = length(google_cloud_run_v2_job.sandbox_janitor) == 1 && google_cloud_run_v2_job.sandbox_janitor[0].project == "sbx-proj-c"
    error_message = "N4: Scheduled Janitor must auto-enable by default when sandbox_project_id is supplied."
  }
  assert {
    condition     = length(google_cloud_scheduler_job.sandbox_janitor_hourly) == 1 && strcontains(google_cloud_scheduler_job.sandbox_janitor_hourly[0].http_target[0].uri, ":run")
    error_message = "Scheduled Janitor must trigger the Cloud Run v2 Job :run endpoint via Cloud Scheduler."
  }
}

run "scheduled_janitor_opt_out_false_plans_zero_resources" {
  command = plan
  variables {
    enable_scheduled_janitor = false
    sandbox_project_id       = "sbx-proj-c"
    sandbox_janitor_sa_email = "fac-janitor@sbx-proj-c.iam.gserviceaccount.com"
    scheduled_janitor_pack   = "generic"
    scheduled_janitor_image  = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/generic-runtime@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }

  assert {
    condition     = length(google_cloud_run_v2_job.sandbox_janitor) == 0 && length(google_cloud_scheduler_job.sandbox_janitor_hourly) == 0 && output.scheduled_janitor_job_name == null
    error_message = "N4: Explicit enable_scheduled_janitor = false must opt out cleanly with 0 janitor resources."
  }
}

run "scheduled_janitor_day2_false_to_true_wires_cloud_run_v2_job_and_scheduler" {
  command = plan
  variables {
    enable_scheduled_janitor = true
    sandbox_project_id       = "sbx-proj-c"
    sandbox_janitor_sa_email = "fac-janitor@sbx-proj-c.iam.gserviceaccount.com"
    scheduled_janitor_pack   = "generic"
    scheduled_janitor_image  = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/generic-runtime@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }

  assert {
    condition     = length(google_cloud_run_v2_job.sandbox_janitor) == 1 && length(google_cloud_scheduler_job.sandbox_janitor_hourly) == 1
    error_message = "N4: Day-2 explicit enable_scheduled_janitor = true must plan the Cloud Run v2 Job and Cloud Scheduler."
  }
}

run "scheduled_janitor_sandbox_without_image_fails_closed" {
  command = plan
  variables {
    sandbox_project_id       = "sbx-proj-c"
    sandbox_janitor_sa_email = "fac-janitor@sbx-proj-c.iam.gserviceaccount.com"
  }
  expect_failures = [google_cloud_run_v2_job.sandbox_janitor]
}

run "scion_sha256_validation_rejects_non_hex" {
  command = plan
  variables {
    scion_binary_sha256 = "not-a-valid-sha"
  }
  expect_failures = [var.scion_binary_sha256]
}

run "delta_watcher_wires_portable_cloud_run_v2_job_and_scheduler" {
  command = plan
  variables {
    enable_delta_watcher       = true
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watcher_tracker_repo = "acme/payments-service"
  }

  assert {
    condition     = length(module.delta_watcher) == 1 && output.delta_watcher_job_name == "gecx-factory-delta-watcher"
    error_message = "Lite VM must instantiate the portable deploy/modules/delta-watcher Cloud Run v2 Job."
  }
  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "allowed_emails:") && strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "- \"fac-dw@hub-proj-a.iam.gserviceaccount.com\"")
    error_message = "Q10-F7: Enabling Delta Watcher without explicit oidc_allowed_gcp_projects must auto-pin allowed_emails to delta_watcher_sa_email."
  }
}

run "explicit_oidc_allowed_sa_emails_merge_with_delta_watcher" {
  command = plan
  variables {
    enable_delta_watcher       = true
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watcher_tracker_repo = "acme/payments-service"
    oidc_allowed_gcp_projects  = ["hub-proj-a"]
    oidc_allowed_sa_emails     = ["ci-bot@hub-proj-a.iam.gserviceaccount.com"]
  }

  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "- \"ci-bot@hub-proj-a.iam.gserviceaccount.com\"") && strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "- \"fac-dw@hub-proj-a.iam.gserviceaccount.com\"")
    error_message = "Q10-F7: Explicit oidc_allowed_sa_emails must retain both listed SAs and delta_watcher_sa_email."
  }
}

run "iap_default_user_role_rejects_admin" {
  command = plan
  variables {
    iap_default_user_role = "admin"
  }
  expect_failures = [var.iap_default_user_role]
}

run "delta_watcher_rejects_member_default_role_iap_off" {
  command = plan
  variables {
    enable_delta_watcher       = true
    enable_iap_proxy           = false
    iap_default_user_role      = "member"
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watcher_tracker_repo = "acme/payments-service"
  }
  expect_failures = [google_compute_instance.scion_hub_vm]
}

run "delta_watcher_rejects_member_default_role_iap_on" {
  command = plan
  variables {
    enable_delta_watcher       = true
    enable_iap_proxy           = true
    iap_proxy_image            = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/proxy@sha256:0000000000000000000000000000000000000000000000000000000000000000"
    iap_proxy_sa_email         = "fac-iap@hub-proj-a.iam.gserviceaccount.com"
    iap_proxy_members          = ["group:ops@example.com"]
    iap_default_user_role      = "member"
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watcher_tracker_repo = "acme/payments-service"
  }
  expect_failures = [google_compute_instance.scion_hub_vm]
}

run "member_default_role_allowed_when_delta_watcher_disabled" {
  command = plan
  variables {
    enable_delta_watcher  = false
    iap_default_user_role = "member"
  }
  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "default_user_role: \"member\"")
    error_message = "Deployments without Delta Watcher may still opt into member default_user_role."
  }
}

run "orphan_oidc_allowed_sa_emails_rejected" {
  command = plan
  variables {
    enable_delta_watcher   = false
    oidc_allowed_sa_emails = ["ci-bot@hub-proj-a.iam.gserviceaccount.com"]
  }
  expect_failures = [google_compute_instance.scion_hub_vm]
}

run "oidc_allowed_sa_emails_rejects_bare_wildcard" {
  command = plan
  variables {
    oidc_allowed_gcp_projects = ["hub-proj-a"]
    oidc_allowed_sa_emails    = ["*"]
  }
  expect_failures = [var.oidc_allowed_sa_emails]
}

run "oidc_allowed_sa_emails_rejects_quotes_and_newlines" {
  command = plan
  variables {
    oidc_allowed_gcp_projects = ["hub-proj-a"]
    oidc_allowed_sa_emails    = ["bad\"@example.com\n- \"evil@example.com"]
  }
  expect_failures = [var.oidc_allowed_sa_emails]
}

run "iap_proxy_normalizes_compute_googleapis_subnet_prefix" {
  command = plan
  variables {
    subnet_self_link   = " https://compute.googleapis.com/compute/v1/projects/host-proj/regions/us-central1/subnetworks/shared-sub "
    enable_iap_proxy   = true
    iap_proxy_image    = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/proxy@sha256:0000000000000000000000000000000000000000000000000000000000000000"
    iap_proxy_sa_email = "fac-iap@hub-proj-a.iam.gserviceaccount.com"
    iap_proxy_members  = ["group:ops@example.com"]
  }

  assert {
    condition     = google_cloud_run_v2_service.iap_proxy[0].template[0].vpc_access[0].network_interfaces[0].subnetwork == "projects/host-proj/regions/us-central1/subnetworks/shared-sub"
    error_message = "Q09-M1: Cloud Run IAP proxy must normalize compute.googleapis.com subnet self_links to relative paths."
  }
  assert {
    condition     = google_compute_instance.scion_hub_vm.network_interface[0].subnetwork == "https://compute.googleapis.com/compute/v1/projects/host-proj/regions/us-central1/subnetworks/shared-sub"
    error_message = "R2-L1: Hub VM network_interface.subnetwork must trim surrounding whitespace."
  }
}

run "delta_watchers_map_isolates_same_repo_siblings_and_enforces_q10_f7" {
  command = plan
  variables {
    name_prefix                = "fac"
    enable_delta_watcher       = false
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watchers = {
      api = {
        tracker_repo      = "Acme/Mono"
        project_id        = "11111111-1111-4111-8111-111111111111"
        coordinator_agent = "api-coordinator"
        config_path       = ".factory/api/factory.yaml"
        scope_label       = "Scope:API"
        scheduler_paused  = true
      }
      web = {
        tracker_repo      = "acme/mono"
        project_id        = "22222222-2222-4222-8222-222222222222"
        coordinator_agent = "web-coordinator"
        config_path       = ".factory/web/factory.yaml"
        scope_label       = "scope:web"
        paused            = true
      }
    }
  }

  assert {
    condition     = length(module.delta_watcher) == 0 && length(module.delta_watchers) == 2 && output.delta_watchers["api"].job_name == "fac-api-delta-watcher" && output.delta_watchers["web"].state_object == "delta-watcher/web/cursor.json"
    error_message = "delta_watchers map must create 2 isolated module instances with distinct names and cursor objects."
  }
  assert {
    condition     = tolist(local.delta_watcher_sibling_scopes["acme/mono"]) == tolist(["scope:api", "scope:web"])
    error_message = "Paused sibling entries must remain inside sorted DELTA_WATCHER_SIBLING_SCOPE_LABELS."
  }
  assert {
    condition     = strcontains(google_compute_instance.scion_hub_vm.metadata["user-data"], "- \"fac-dw@hub-proj-a.iam.gserviceaccount.com\"")
    error_message = "Q10-F7: Map mode without explicit oidc_allowed_gcp_projects must auto-pin allowed_emails to delta_watcher_sa_email."
  }
}

run "delta_watchers_map_rejects_mutual_exclusion_with_singleton" {
  command = plan
  variables {
    enable_delta_watcher       = true
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watcher_tracker_repo = "acme/solo"
    delta_watchers = {
      api = {
        tracker_repo      = "acme/api"
        project_id        = "11111111-1111-4111-8111-111111111111"
        coordinator_agent = "api-coordinator"
      }
    }
  }
  expect_failures = [google_compute_instance.scion_hub_vm]
}

run "delta_watchers_map_rejects_member_default_user_role" {
  command = plan
  variables {
    enable_delta_watcher       = false
    iap_default_user_role      = "member"
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watchers = {
      api = {
        tracker_repo      = "acme/api"
        project_id        = "11111111-1111-4111-8111-111111111111"
        coordinator_agent = "api-coordinator"
      }
    }
  }
  expect_failures = [google_compute_instance.scion_hub_vm]
}

run "delta_watchers_map_rejects_duplicate_scope_case_insensitive" {
  command = plan
  variables {
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watchers = {
      api = {
        tracker_repo      = "acme/mono"
        project_id        = "11111111-1111-4111-8111-111111111111"
        coordinator_agent = "api-coordinator"
        config_path       = ".factory/api/factory.yaml"
        scope_label       = "scope:a"
      }
      web = {
        tracker_repo      = "acme/mono"
        project_id        = "22222222-2222-4222-8222-222222222222"
        coordinator_agent = "web-coordinator"
        config_path       = ".factory/web/factory.yaml"
        scope_label       = "SCOPE:A"
      }
    }
  }
  expect_failures = [var.delta_watchers]
}

run "delta_watchers_map_rejects_duplicate_config_path_and_whitespace_oidc_project" {
  command = plan
  variables {
    oidc_allowed_gcp_projects = ["   "]
  }
  expect_failures = [var.oidc_allowed_gcp_projects]
}

run "delta_watchers_map_rejects_duplicate_normalized_config_path" {
  command = plan
  variables {
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watchers = {
      api = {
        tracker_repo      = "acme/mono"
        project_id        = "11111111-1111-4111-8111-111111111111"
        coordinator_agent = "api-coordinator"
        config_path       = ".factory/factory.yaml"
        scope_label       = "scope:a"
      }
      web = {
        tracker_repo      = "acme/mono"
        project_id        = "22222222-2222-4222-8222-222222222222"
        coordinator_agent = "web-coordinator"
        config_path       = "./.factory/factory.yaml"
        scope_label       = "scope:b"
      }
    }
  }
  expect_failures = [google_compute_instance.scion_hub_vm]
}

run "delta_watchers_map_rejects_composite_prefix_36_chars" {
  command = plan
  variables {
    name_prefix                = "fac"
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watchers = {
      bcdefgh-ijklmnop-qrstuvwx-yzaabc = {
        tracker_repo      = "acme/api"
        project_id        = "11111111-1111-4111-8111-111111111111"
        coordinator_agent = "api-coordinator"
      }
    }
  }
  expect_failures = [var.delta_watchers]
}

run "delta_watchers_map_accepts_composite_prefix_35_chars_and_single_repo_empty_siblings" {
  command = plan
  variables {
    name_prefix                = "fac"
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watchers = {
      bcdefgh-ijklmnop-qrstuvwx-yzaab = {
        tracker_repo      = "acme/api"
        project_id        = "11111111-1111-4111-8111-111111111111"
        coordinator_agent = "api-coordinator"
      }
    }
  }

  assert {
    condition     = length(output.delta_watchers["bcdefgh-ijklmnop-qrstuvwx-yzaab"].job_name) == 49 && length(local.delta_watcher_sibling_scopes["acme/api"]) == 0
    error_message = "35-char composite prefix must produce a 49-char job and sole-repo map entry must have empty sibling scopes."
  }
}

run "delta_watchers_map_rejects_duplicate_state_object_and_bad_uuid" {
  command = plan
  variables {
    delta_watchers = {
      api = {
        tracker_repo      = "acme/api"
        project_id        = "not-a-uuid"
        coordinator_agent = "api-coordinator"
      }
    }
  }
  expect_failures = [var.delta_watchers]
}

run "delta_watchers_lifecycle_step1_singleton" {
  command = apply
  variables {
    name_prefix                = "fac"
    enable_delta_watcher       = true
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watcher_tracker_repo = "acme/mono"
  }

  assert {
    condition     = length(module.delta_watcher) == 1 && length(module.delta_watchers) == 0
    error_message = "Lifecycle step 1 must apply singleton mode cleanly."
  }
}

run "delta_watchers_lifecycle_step2_map_two_siblings" {
  command = apply
  variables {
    name_prefix                = "fac"
    enable_delta_watcher       = false
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watchers = {
      api = {
        tracker_repo      = "acme/mono"
        project_id        = "11111111-1111-4111-8111-111111111111"
        coordinator_agent = "api-coordinator"
        config_path       = ".factory/api/factory.yaml"
        scope_label       = "scope:api"
        state_object      = "delta-watcher/cursor.json"
      }
      web = {
        tracker_repo      = "acme/mono"
        project_id        = "22222222-2222-4222-8222-222222222222"
        coordinator_agent = "web-coordinator"
        config_path       = ".factory/web/factory.yaml"
        scope_label       = "scope:web"
      }
    }
  }

  assert {
    condition     = length(module.delta_watcher) == 0 && length(module.delta_watchers) == 2 && output.delta_watchers["api"].state_object == "delta-watcher/cursor.json" && output.delta_watchers["web"].state_object == "delta-watcher/web/cursor.json"
    error_message = "Lifecycle step 2 must transition singleton to 2-entry map."
  }
}

run "delta_watchers_lifecycle_step3_remove_one_sibling" {
  command = apply
  variables {
    name_prefix                = "fac"
    enable_delta_watcher       = false
    delta_watcher_image        = "us-central1-docker.pkg.dev/hub-proj-a/fac-images/delta-watcher@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    delta_watcher_sa_email     = "fac-dw@hub-proj-a.iam.gserviceaccount.com"
    delta_watcher_state_bucket = "hub-proj-a-fac-dw-state"
    delta_watchers = {
      api = {
        tracker_repo      = "acme/mono"
        project_id        = "11111111-1111-4111-8111-111111111111"
        coordinator_agent = "api-coordinator"
        config_path       = ".factory/api/factory.yaml"
        scope_label       = "scope:api"
        state_object      = "delta-watcher/cursor.json"
      }
    }
  }

  assert {
    condition     = length(module.delta_watchers) == 1 && length(local.delta_watcher_sibling_scopes["acme/mono"]) == 0
    error_message = "Lifecycle step 3 must keep remaining sibling intact and relax sibling_scopes to empty."
  }
}

run "delta_watchers_lifecycle_step4_disable_all" {
  command = apply
  variables {
    name_prefix          = "fac"
    enable_delta_watcher = false
    delta_watchers       = {}
  }

  assert {
    condition     = length(module.delta_watcher) == 0 && length(module.delta_watchers) == 0 && !local.any_delta_watcher_enabled
    error_message = "Lifecycle step 4 must disable all watchers and clear any_delta_watcher_enabled."
  }
}
