# Behavioral Terraform contract and prereqs.yaml parity tests for Stage 01 (01-landing-zone).
# Uses mock_provider (Terraform >= 1.9.0) to verify real planned SAs, Custom Role permission counts,
# zero-PII boundaries, Split-SA isolation, WIF scoping, and prereqs.yaml parity without GCP quota.

mock_provider "google" {}
mock_provider "google-beta" {}

variables {
  hub_project_id           = "hub-proj-a"
  inference_project_id     = "inf-proj-b"
  sandbox_project_id       = "sbx-proj-c"
  factory_operator_members = ["group:ops@example.com"]
}

run "gecx_sandbox_topology_and_zero_pii" {
  command = plan
  variables {
    enable_sandbox_project = true
    packs                  = ["gecx"]
    enable_github_wif      = true
    github_repository      = "acme/repo"
  }

  assert {
    condition     = length(google_service_account.delta_watcher) == 0
    error_message = "delta_watcher SA must stay absent when enable_delta_watcher=false."
  }
  assert {
    condition     = length(google_service_account.sandbox_deployer) == 1 && length(google_service_account.sandbox_evaluator) == 1 && length(google_service_account.sandbox_janitor) == 1
    error_message = "Sandbox topologies must create deployer, evaluator, and janitor SAs."
  }
  assert {
    condition     = length(google_service_account.adk_runtime) == 0 && length(google_service_account.sandbox_builder) == 0
    error_message = "GECX-only topologies must not provision ADK runtime or sandbox_builder SAs."
  }
  assert {
    condition     = length(google_project_iam_custom_role.gecx_sandbox_deployer[0].permissions) == 65
    error_message = "gecxSandboxDeployer permission count drifted from prereqs.yaml (expected 65)."
  }
  assert {
    condition     = length(google_project_iam_custom_role.gecx_sandbox_evaluator[0].permissions) == 38
    error_message = "gecxSandboxEvaluator permission count drifted from prereqs.yaml (expected 38)."
  }
  assert {
    condition     = length(google_project_iam_custom_role.gecx_sandbox_janitor[0].permissions) == 7
    error_message = "gecxSandboxJanitor permission count drifted from prereqs.yaml (expected 7)."
  }
  assert {
    condition     = !anytrue([for p in google_project_iam_custom_role.gecx_sandbox_deployer[0].permissions : strcontains(p, "conversations") || strcontains(p, "contactcenterinsights") || endswith(p, ".*")])
    error_message = "gecxSandboxDeployer must remain Zero-PII with zero wildcards."
  }
  assert {
    condition     = !anytrue([for p in google_project_iam_custom_role.gecx_sandbox_evaluator[0].permissions : strcontains(p, "conversations") || strcontains(p, "contactcenterinsights") || endswith(p, ".*")])
    error_message = "gecxSandboxEvaluator must remain Zero-PII with zero wildcards."
  }
  assert {
    condition     = toset(google_project_iam_custom_role.hub_admin_jwt_signer.permissions) == toset(["iam.serviceAccounts.signJwt"])
    error_message = "hubAdminJwtSigner must hold strictly iam.serviceAccounts.signJwt."
  }
  assert {
    condition     = toset(google_project_iam_custom_role.inference_vertex_predict[0].permissions) == toset(["aiplatform.endpoints.predict"])
    error_message = "vertexInferencePredict must hold strictly aiplatform.endpoints.predict."
  }
  assert {
    condition     = toset(google_project_iam_custom_role.sandbox_evaluator_predict[0].permissions) == toset(["aiplatform.endpoints.predict"])
    error_message = "sandboxEvaluatorPredict must hold strictly aiplatform.endpoints.predict."
  }
  assert {
    condition     = contains(keys(google_project_service.enabled), "sbx-proj-c/ces.googleapis.com") && !contains(keys(google_project_service.enabled), "sbx-proj-c/discoveryengine.googleapis.com")
    error_message = "GECX must enable ces.googleapis.com without inheriting discoveryengine.googleapis.com."
  }
  assert {
    condition     = length(google_iam_workload_identity_pool.github_actions) == 1 && strcontains(google_iam_workload_identity_pool_provider.github_oidc[0].attribute_condition, "acme/repo")
    error_message = "WIF provider must restrict tokens to the declared github_repository."
  }
}

run "adk_sandbox_topology_and_custom_roles" {
  command = plan
  variables {
    enable_sandbox_project = true
    packs                  = ["adk"]
  }

  assert {
    condition     = length(google_service_account.adk_runtime) == 1 && length(google_service_account.sandbox_builder) == 1
    error_message = "ADK topology must create adk_runtime and sandbox_builder SAs."
  }
  assert {
    condition     = length(google_project_iam_custom_role.gecx_sandbox_deployer) == 0 && !contains(keys(google_project_service.enabled), "sbx-proj-c/ces.googleapis.com")
    error_message = "ADK-only topology must never inherit CES roles or APIs (B-8)."
  }
  assert {
    condition     = length(google_project_iam_custom_role.adk_sandbox_deployer[0].permissions) == 8
    error_message = "adkSandboxDeployer permission count drifted from prereqs.yaml (expected 8)."
  }
  assert {
    condition     = length(google_project_iam_custom_role.sandbox_janitor[0].permissions) == 9
    error_message = "sandboxJanitor permission count drifted from prereqs.yaml (expected 9)."
  }
  assert {
    condition     = !anytrue([for p in google_project_iam_custom_role.adk_sandbox_deployer[0].permissions : strcontains(p, "storage.objects.")])
    error_message = "ADK-17: adkSandboxDeployer must never grant project-wide storage.objects.*."
  }
}

run "generic_cloudrun_topology_uses_predefined_roles" {
  command = plan
  variables {
    enable_sandbox_project = true
    packs                  = ["generic"]
  }

  assert {
    condition     = length(google_service_account.sandbox_builder) == 1 && length(google_service_account.adk_runtime) == 0
    error_message = "Generic topology creates sandbox_builder but omits adk_runtime."
  }
  assert {
    condition     = length(google_project_iam_custom_role.sandbox_janitor) == 1 && length(google_project_iam_custom_role.adk_sandbox_deployer) == 0 && length(google_project_iam_custom_role.gecx_sandbox_deployer) == 0
    error_message = "Generic topology uses sandboxJanitor without ADK or GECX custom roles."
  }
  assert {
    condition     = contains(keys(google_project_service.enabled), "sbx-proj-c/run.googleapis.com") && !contains(keys(google_project_service.enabled), "sbx-proj-c/ces.googleapis.com")
    error_message = "Generic topology enables Cloud Run without CES APIs."
  }
}

run "no_sandbox_topology_keeps_staging_in_hub" {
  command = plan
  variables {
    enable_sandbox_project = false
    packs                  = []
  }

  assert {
    condition     = length(google_service_account.sandbox_deployer) == 0 && length(google_service_account.sandbox_evaluator) == 0 && length(google_service_account.sandbox_janitor) == 0
    error_message = "No-sandbox topology must not create Sandbox SAs."
  }
  assert {
    condition     = length(google_project_iam_custom_role.sandbox_evaluator_predict) == 0
    error_message = "No-sandbox topology must not create sandboxEvaluatorPredict."
  }
  assert {
    condition     = google_storage_bucket.sandbox_staging.project == "hub-proj-a"
    error_message = "No-sandbox topology must place the staging bucket in hub_project_id."
  }
  assert {
    condition     = !anytrue([for k in keys(google_project_service.enabled) : startswith(k, "sbx-proj-c/")])
    error_message = "No-sandbox topology must enable zero APIs on sandbox_project_id."
  }
}

run "shared_inference_role_skips_recreation_and_dw_janitor_toggle" {
  command = plan
  variables {
    enable_sandbox_project             = true
    packs                              = ["adk", "generic"]
    existing_inference_predict_role_id = "vertexInferencePredict"
    enable_delta_watcher               = true
    delta_watcher_token_secret_id      = "dw-gh-token"
    enable_scheduled_janitor           = true
  }

  assert {
    condition     = length(google_project_iam_custom_role.inference_vertex_predict) == 0
    error_message = "existing_inference_predict_role_id must skip creating a duplicate vertexInferencePredict role."
  }
  assert {
    condition     = length(google_service_account.delta_watcher) == 1 && contains(keys(google_project_service.enabled), "hub-proj-a/cloudscheduler.googleapis.com")
    error_message = "enable_delta_watcher=true must create delta_watcher SA and enable Hub cloudscheduler API."
  }
  assert {
    condition     = length(google_secret_manager_secret.delta_watcher_tracker_token) == 1
    error_message = "enable_delta_watcher=true must provision the empty Secret Manager container."
  }
  assert {
    condition     = contains(keys(google_project_service.enabled), "sbx-proj-c/cloudscheduler.googleapis.com") && length(google_service_account_iam_member.sandbox_janitor_scheduler_token_creator) == 1
    error_message = "enable_scheduled_janitor=true must enable Sandbox cloudscheduler API and bind janitor token creator."
  }
}

run "scheduled_janitor_opt_out_creates_zero_scheduler_resources" {
  command = plan
  variables {
    enable_sandbox_project   = true
    packs                    = ["gecx"]
    enable_scheduled_janitor = false
  }

  assert {
    condition     = length(google_project_service_identity.sandbox_scheduler_agent) == 0 && length(google_service_account_iam_member.sandbox_janitor_scheduler_token_creator) == 0
    error_message = "enable_scheduled_janitor=false must create zero Sandbox scheduler identities or token creator bindings."
  }
  assert {
    condition     = !contains(keys(google_project_service.enabled), "sbx-proj-c/cloudscheduler.googleapis.com") && output.scheduled_janitor_enabled == false
    error_message = "enable_scheduled_janitor=false must omit Sandbox cloudscheduler API and export scheduled_janitor_enabled=false."
  }
}

run "prereqs_yaml_matches_stage01_declared_inventory" {
  command = plan
  variables {
    enable_sandbox_project = true
    packs                  = ["gecx", "adk", "generic"]
    enable_delta_watcher   = true
  }

  assert {
    condition     = length(yamldecode(file("${path.module}/prereqs.yaml")).service_accounts) == 12
    error_message = "prereqs.yaml must declare all 12 Stage 01 Service Accounts."
  }
  assert {
    condition     = length(yamldecode(file("${path.module}/prereqs.yaml")).custom_roles) == 8
    error_message = "prereqs.yaml must declare all 8 Stage 01 Custom Roles."
  }
  assert {
    condition     = yamldecode(file("${path.module}/prereqs.yaml")).defaults.subnet_cidr == var.subnet_cidr
    error_message = "prereqs.yaml subnet_cidr default drifted from Stage 01 variables.tf."
  }
}

run "existing_subnet_skips_vpc_router_nat_and_firewalls" {
  command = plan
  variables {
    enable_sandbox_project    = true
    packs                     = ["generic"]
    create_custom_vpc         = false
    existing_subnet_self_link = " projects/host-net-proj/regions/us-central1/subnetworks/hub-sub "
  }

  assert {
    condition     = length(google_compute_network.scion_vpc) == 0 && length(google_compute_subnetwork.scion_subnet) == 0
    error_message = "create_custom_vpc=false must create zero VPC or subnet resources."
  }
  assert {
    condition     = length(google_compute_router.scion_router) == 0 && length(google_compute_router_nat.scion_nat) == 0
    error_message = "create_custom_vpc=false must create zero Cloud Router or Cloud NAT resources."
  }
  assert {
    condition     = length(google_compute_firewall.allow_iap_ssh) == 0 && length(google_compute_firewall.allow_proxy_hub) == 0
    error_message = "create_custom_vpc=false must create zero firewall resources."
  }
  assert {
    condition     = output.vpc_name == null && output.vpc_self_link == null && output.subnet_self_link == "projects/host-net-proj/regions/us-central1/subnetworks/hub-sub"
    error_message = "create_custom_vpc=false must export null vpc_name/vpc_self_link and pass through existing_subnet_self_link."
  }
}

run "existing_subnet_rejects_malformed_bare_name" {
  command = plan
  variables {
    enable_sandbox_project    = true
    packs                     = ["generic"]
    create_custom_vpc         = false
    existing_subnet_self_link = "default"
  }
  expect_failures = [var.existing_subnet_self_link]
}

run "existing_subnet_rejects_cross_region_self_link" {
  command = plan
  variables {
    enable_sandbox_project    = true
    packs                     = ["generic"]
    region                    = "us-central1"
    create_custom_vpc         = false
    existing_subnet_self_link = "https://compute.googleapis.com/compute/v1/projects/host-net-proj/regions/europe-west1/subnetworks/hub-sub"
  }
  expect_failures = [var.existing_subnet_self_link]
}

run "delta_watcher_plural_secrets_preserve_singular_count_resource" {
  command = plan
  variables {
    enable_sandbox_project         = false
    packs                          = []
    enable_delta_watcher           = true
    delta_watcher_token_secret_id  = "dw-gh-token"
    delta_watcher_token_secret_ids = ["dw-repo-b-token", "dw-repo-c-token"]
  }

  assert {
    condition     = length(google_secret_manager_secret.delta_watcher_tracker_token) == 1 && google_secret_manager_secret.delta_watcher_tracker_token[0].secret_id == "dw-gh-token"
    error_message = "Singular count[0] secret must remain intact alongside delta_watcher_token_secret_ids."
  }
  assert {
    condition     = length(google_secret_manager_secret.delta_watcher_tracker_tokens) == 2 && length(google_secret_manager_secret_iam_member.delta_watcher_tracker_tokens) == 2
    error_message = "Each delta_watcher_token_secret_ids entry must create its own secret and IAM binding."
  }
}

run "delta_watcher_disabled_creates_zero_plural_secrets" {
  command = plan
  variables {
    enable_sandbox_project         = false
    packs                          = []
    enable_delta_watcher           = false
    delta_watcher_token_secret_ids = ["dw-repo-b-token"]
  }

  assert {
    condition     = length(google_secret_manager_secret.delta_watcher_tracker_token) == 0 && length(google_secret_manager_secret.delta_watcher_tracker_tokens) == 0 && length(google_secret_manager_secret_iam_member.delta_watcher_tracker_tokens) == 0
    error_message = "enable_delta_watcher=false must create zero Delta Watcher secret containers or IAM bindings."
  }
}

run "delta_watcher_plural_secrets_reject_singular_overlap_case_insensitive" {
  command = plan
  variables {
    enable_sandbox_project         = false
    packs                          = []
    enable_delta_watcher           = true
    delta_watcher_token_secret_id  = "dw-gh-token"
    delta_watcher_token_secret_ids = ["DW-GH-TOKEN"]
  }
  expect_failures = [var.delta_watcher_token_secret_ids]
}

run "delta_watcher_plural_secrets_reject_case_insensitive_duplicates" {
  command = plan
  variables {
    enable_sandbox_project         = false
    packs                          = []
    enable_delta_watcher           = true
    delta_watcher_token_secret_ids = ["dw-extra", "DW-EXTRA"]
  }
  expect_failures = [var.delta_watcher_token_secret_ids]
}
