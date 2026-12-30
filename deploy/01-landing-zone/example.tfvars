# Example Stage 01 variables for a 3-project production topology.
# For a 2-project pilot, set inference_project_id equal to hub_project_id.
# For a 1-project pilot, set all three project IDs to the same project.

hub_project_id       = "customer-scion-hub"
inference_project_id = "customer-scion-inference"
sandbox_project_id   = "customer-gecx-sandbox"
# Optional: when reusing a shared/persistent inference_project_id across multiple factories,
# create the 1-permission custom role once and pass its role ID here so Stage 01 binds to it without recreating/destroying it.
# existing_inference_predict_role_id = "vertexInferencePredict"

region      = "us-central1"
zone        = "us-central1-a"
name_prefix = "gecx-fac"

# Optional: set create_custom_vpc = false and provide existing_subnet_self_link to reuse an existing Hub-project or Shared VPC subnet (no new VPC, Cloud NAT, or Compute Network Admin needed).
create_custom_vpc = true
subnet_cidr       = "10.42.0.0/20"
# existing_subnet_self_link = "projects/<hub-or-host-project>/regions/us-central1/subnetworks/<subnet>"

# Customer operators who start coordinator and assign factory SAs under gcp_iam_check_mode=enforce.
factory_operator_members = [
  "group:gecx-factory-operators@example.com",
]

# Explicit target packs (required with no default — prevents non-GECX projects from inheriting CES roles/APIs).
# Valid entries: "gecx", "adk", "generic". Use [] when enable_sandbox_project = false (CI-only / deploy_target: none).
enable_sandbox_project = true
packs                  = ["gecx"]

# Optional extras (GitHub WIF requires enable_sandbox_project = true; use github_repositories for multi-repo Hubs).
enable_github_wif = false
github_repository = ""
# github_repositories = ["org/repo-a", "org/repo-b"]

# Optional portable Cloud Run v2 Job External Delta Watcher (ADR-018) and hourly Scheduled Sandbox Janitor (ADR-005, default true with sandbox).
# enable_delta_watcher               = false
# delta_watcher_token_secret_id      = "delta-watcher-github-token"
# delta_watcher_token_secret_ids     = ["delta-watcher-repo-b-token"]
# delta_watcher_bucket_force_destroy = true
# enable_scheduled_janitor           = true
# enable_agent_engine_re_ar_reader   = false

# Optional enterprise CMEK and network observability toggles (when org policies require KMS or flow/NAT logs).
# staging_bucket_location            = "US"
# staging_bucket_kms_key_name        = "projects/<project>/locations/<region>/keyRings/<ring>/cryptoKeys/<key>"
# delta_watcher_bucket_kms_key_name  = "projects/<project>/locations/<region>/keyRings/<ring>/cryptoKeys/<key>"
# enable_vpc_flow_logs               = false
# enable_nat_logging                 = false
