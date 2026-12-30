# Input variables for Stage 01 (Landing Zone).
# Three independent project IDs support 3-project (prod), 2-project (hub==inference + sandbox), or 1-project topologies.

variable "hub_project_id" {
  description = "Google Cloud project ID hosting the Scion Hub and Artifact Registry."
  type        = string
}

variable "inference_project_id" {
  description = "Google Cloud project ID dedicated to Vertex AI inference and FinOps budget controls."
  type        = string
}

variable "existing_inference_predict_role_id" {
  description = "Optional existing custom role ID (for example vertexInferencePredict) on a shared or persistent inference_project_id. When set, Stage 01 binds SAs to that role without creating or destroying it (prevents 409 and 7-day IAM soft-delete collisions across parallel factories)."
  type        = string
  default     = ""

  validation {
    condition     = can(regex("^$|^[a-zA-Z0-9_.]{3,64}$", trimspace(var.existing_inference_predict_role_id)))
    error_message = "existing_inference_predict_role_id must be empty or a valid GCP custom role ID (3-64 letters, digits, underscores, or periods)."
  }
}

variable "enable_sandbox_project" {
  description = "If true (recommended default), provisions disposable Sandbox project SAs, IAM roles, and staging bindings. Set false for exceptional CI-only or deploy_target=none topologies without a Sandbox project."
  type        = bool
  default     = true
}

variable "sandbox_project_id" {
  description = "Disposable Google Cloud project ID hosting ephemeral Sandbox deployments and evaluations. Optional only when enable_sandbox_project is false."
  type        = string
  default     = ""

  validation {
    condition     = !var.enable_sandbox_project || length(trimspace(var.sandbox_project_id)) > 0
    error_message = "Set sandbox_project_id when enable_sandbox_project is true."
  }
}

variable "region" {
  description = "Primary region for networking, Artifact Registry, and Cloud Run services."
  type        = string
  default     = "us-central1"
}

variable "zone" {
  description = "Primary zone for the Lite Single-VM Scion Hub."
  type        = string
  default     = "us-central1-a"
}

variable "name_prefix" {
  description = "Short prefix applied to network, registry, bucket, and service account names."
  type        = string
  default     = "gecx-factory"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,12}[a-z0-9]$", var.name_prefix))
    error_message = "name_prefix must be 4-14 lowercase alphanumeric or hyphen chars so Service Account IDs stay valid."
  }
}

variable "create_custom_vpc" {
  description = "If true, creates a dedicated non-default VPC, subnet, Cloud Router, Cloud NAT, and Lite-VM firewalls. Set false and provide existing_subnet_self_link to reuse an existing Hub-project subnet or customer Shared VPC (no new VPC or Compute Network Admin required)."
  type        = bool
  default     = true
}

variable "existing_subnet_self_link" {
  description = "Existing non-default Hub-project or Shared VPC subnet self_link (or relative path projects/<project>/regions/<region>/subnetworks/<subnet>) required when create_custom_vpc is false."
  type        = string
  default     = ""

  validation {
    condition = var.create_custom_vpc || (
      can(regex("^(https://(www|compute)\\.googleapis\\.com/compute/(v1|beta)/)?projects/[^/\\s]+/regions/[^/\\s]+/subnetworks/[^/\\s]+$", trimspace(var.existing_subnet_self_link))) &&
      try(regex("regions/([^/\\s]+)/subnetworks/", trimspace(var.existing_subnet_self_link))[0], "") == var.region
    )
    error_message = "When create_custom_vpc is false, set existing_subnet_self_link to a valid subnet self_link or relative path (projects/<project>/regions/<region>/subnetworks/<subnet>) whose region matches var.region."
  }
}

variable "subnet_cidr" {
  description = "IPv4 CIDR range for the custom Scion Hub subnet."
  type        = string
  default     = "10.42.0.0/20"
}

variable "staging_bucket_location" {
  description = "GCS location for the ephemeral staging bucket. Defaults to US for zero-replacement upgrades; override to var.region (for example us-central1) when org policies restrict multi-region storage."
  type        = string
  default     = "US"
}

variable "staging_bucket_kms_key_name" {
  description = "Optional Cloud KMS key resource name for CMEK encryption on the staging bucket."
  type        = string
  default     = ""

  validation {
    condition     = var.staging_bucket_kms_key_name == "" || can(regex("^projects/[a-z0-9-]+/locations/[a-z0-9-]+/keyRings/[^/]+/cryptoKeys/[^/]+$", trimspace(var.staging_bucket_kms_key_name)))
    error_message = "staging_bucket_kms_key_name must be empty or a valid Cloud KMS CryptoKey resource name."
  }
}

variable "enable_vpc_flow_logs" {
  description = "If true, enables VPC Flow Logs on the custom Scion Hub subnet."
  type        = bool
  default     = false
}

variable "enable_nat_logging" {
  description = "If true, enables Cloud NAT error logging on the custom Scion Hub router NAT."
  type        = bool
  default     = false
}

variable "factory_operator_members" {
  description = "IAM members (group: or user:) granted roles/iam.serviceAccountUser on the 3 assignable SAs for gcp_iam_check_mode=enforce."
  type        = list(string)
  default     = []
}

variable "packs" {
  description = "Target factory packs enabled on this Landing Zone (subset of gecx, adk, generic; use [] when enable_sandbox_project = false). Required with no default so non-GECX deployments never inherit CES roles or APIs by omission (B-8)."
  type        = list(string)

  validation {
    condition     = alltrue([for p in var.packs : contains(["gecx", "adk", "generic"], p)])
    error_message = "Every entry in packs must be one of: gecx, adk, generic."
  }
}

locals {
  enable_gecx_sandbox_roles    = contains(var.packs, "gecx")
  enable_adk_sandbox_roles     = contains(var.packs, "adk")
  enable_generic_sandbox_roles = contains(var.packs, "generic")
}

variable "enable_agent_engine_re_ar_reader" {
  description = "If true, grants roles/artifactregistry.reader on hub_project_id to the sandbox Reasoning Engine service agent (gcp-sa-aiplatform-re) once materialized."
  type        = bool
  default     = false
}

variable "enable_github_wif" {
  description = "If true, provisions a keyless GitHub Actions Workload Identity Federation pool and provider scoped strictly to github_repository and github_repositories."
  type        = bool
  default     = false
}

variable "github_repository" {
  description = "Primary GitHub repository slug (owner/repo) authorized to impersonate Sandbox Evaluator and Janitor SAs via WIF when enable_github_wif is true."
  type        = string
  default     = ""

  validation {
    condition     = var.github_repository == "" || can(regex("^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$", var.github_repository))
    error_message = "Set github_repository to 'owner/repo' (or leave empty when using github_repositories)."
  }
}

variable "github_repositories" {
  description = "Optional list of GitHub repository slugs (owner/repo) authorized on a shared multi-pack Hub WIF pool when enable_github_wif is true (HC-11 F2)."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for repo in var.github_repositories : can(regex("^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$", repo))])
    error_message = "Every entry in github_repositories must match 'owner/repo'."
  }
}

variable "enable_delta_watcher" {
  description = "If true, enables Cloud Scheduler API and provisions least-privilege Delta Watcher SAs and Hub cursor bucket in hub_project_id (Issue #2)."
  type        = bool
  default     = false
}

variable "delta_watcher_token_secret_id" {
  description = "Optional Secret Manager secret ID in hub_project_id storing the tracker token accessed by the Delta Watcher SA. For GitHub fine-grained PATs, grant Read-only repository access to Contents, Issues, Pull requests, and Commit statuses (Q10-F5)."
  type        = string
  default     = ""

  validation {
    condition     = var.delta_watcher_token_secret_id == "" || (var.delta_watcher_token_secret_id == trimspace(var.delta_watcher_token_secret_id) && can(regex("^[A-Za-z0-9_-]{1,255}$", var.delta_watcher_token_secret_id)))
    error_message = "delta_watcher_token_secret_id must be empty or match ^[A-Za-z0-9_-]{1,255}$ without surrounding whitespace."
  }
}

variable "delta_watcher_token_secret_ids" {
  description = "Additional Secret Manager secret IDs in hub_project_id for multi-project delta_watchers (separate for_each resources so the singular count resource stays untouched). Must not overlap delta_watcher_token_secret_id."
  type        = set(string)
  default     = []

  validation {
    condition = (
      alltrue([for id in var.delta_watcher_token_secret_ids : can(regex("^[A-Za-z0-9_-]{1,255}$", trimspace(id)))]) &&
      length(distinct([for id in var.delta_watcher_token_secret_ids : lower(trimspace(id))])) == length(var.delta_watcher_token_secret_ids) &&
      (
        length(trimspace(var.delta_watcher_token_secret_id)) == 0 ||
        !contains([for id in var.delta_watcher_token_secret_ids : lower(trimspace(id))], lower(trimspace(var.delta_watcher_token_secret_id)))
      )
    )
    error_message = "delta_watcher_token_secret_ids must contain distinct non-empty IDs matching ^[A-Za-z0-9_-]{1,255}$ (case-insensitive) and must not duplicate delta_watcher_token_secret_id."
  }
}

variable "delta_watcher_bucket_kms_key_name" {
  description = "Optional Cloud KMS key resource name for CMEK encryption on the Delta Watcher cursor bucket."
  type        = string
  default     = ""

  validation {
    condition     = var.delta_watcher_bucket_kms_key_name == "" || can(regex("^projects/[a-z0-9-]+/locations/[a-z0-9-]+/keyRings/[^/]+/cryptoKeys/[^/]+$", trimspace(var.delta_watcher_bucket_kms_key_name)))
    error_message = "delta_watcher_bucket_kms_key_name must be empty or a valid Cloud KMS CryptoKey resource name."
  }
}

variable "delta_watcher_bucket_force_destroy" {
  description = "If true, allows terraform destroy to remove the Delta Watcher cursor bucket even with objects (set false in production)."
  type        = bool
  default     = true
}

variable "enable_scheduled_janitor" {
  description = "If true (default when enable_sandbox_project=true), enables Cloud Scheduler and Cloud Run APIs in sandbox_project_id and provisions least-privilege invoker IAM for the hourly out-of-band Sandbox Janitor Job (ADR-005). Set false to opt out explicitly."
  type        = bool
  default     = true
}
