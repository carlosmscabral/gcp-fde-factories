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
  description = "If true, creates a dedicated non-default VPC and Cloud NAT. Set false for customer Shared VPC."
  type        = bool
  default     = true
}

variable "existing_subnet_self_link" {
  description = "Existing custom or Shared VPC subnet self_link required when create_custom_vpc is false."
  type        = string
  default     = ""

  validation {
    condition     = var.create_custom_vpc || length(trimspace(var.existing_subnet_self_link)) > 0
    error_message = "Set existing_subnet_self_link when create_custom_vpc is false."
  }
}

variable "subnet_cidr" {
  description = "IPv4 CIDR range for the custom Scion Hub subnet."
  type        = string
  default     = "10.42.0.0/20"
}

variable "billing_account_id" {
  description = "Billing account ID used to attach the Inference Project budget alert."
  type        = string
}

variable "monthly_budget_usd" {
  description = "Monthly CFO budget alert threshold in USD for the Inference Project (70% and 90% alerts; real-time run/token enforcement is handled natively by Scion per ADR-021)."
  type        = number
  default     = 500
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

variable "enable_budget_pubsub_topic" {
  description = "If true, attaches the Hub Pub/Sub topic to the Billing Budget. Set false in orgs enforcing Domain Restricted Sharing (constraints/iam.allowedPolicyMemberDomains) until billing-budget-alert@system.gserviceaccount.com is permitted (HC-04 F2)."
  type        = bool
  default     = true
}

variable "factory_operator_members" {
  description = "IAM members (group: or user:) granted roles/iam.serviceAccountUser on the 3 assignable SAs for gcp_iam_check_mode=enforce."
  type        = list(string)
  default     = []
}

variable "enable_gecx_sandbox_roles" {
  description = "If true (backward-compatible default for packs/gecx), enables CES and TTS APIs and provisions explicit non-wildcard GECX Sandbox custom roles. Set false for packs/adk and packs/generic (automated by fde-factory prereqs)."
  type        = bool
  default     = true
}

variable "enable_adk_sandbox_roles" {
  description = "If true, enables Discovery Engine and Cloud Run APIs and adds explicit non-wildcard ADK Agent Engine, Cloud Run, and Gemini Enterprise Sandbox custom roles."
  type        = bool
  default     = false
}

variable "enable_generic_sandbox_roles" {
  description = "If true (with enable_sandbox_project=true), enables narrow non-wildcard Cloud Run and Cloud Build Sandbox custom roles for packs/generic without ADK or CES permissions."
  type        = bool
  default     = false
}

variable "enable_agent_engine_re_ar_reader" {
  description = "If true, grants roles/artifactregistry.reader on hub_project_id to the sandbox Reasoning Engine service agent (gcp-sa-aiplatform-re) once materialized."
  type        = bool
  default     = false
}

variable "enable_gke_api" {
  description = "If true, enables container.googleapis.com on hub_project_id for the HA GKE runtime profile."
  type        = bool
  default     = false
}

variable "enable_kaizen_gcp_obs" {
  description = "If true, creates an optional read-only Kaizen telemetry Service Account with Monitoring and Logging Viewer roles (Tier B)."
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
  description = "Optional Secret Manager secret ID in hub_project_id storing the tracker token accessed by the Delta Watcher SA."
  type        = string
  default     = ""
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
  description = "If true (with enable_sandbox_project=true), enables Cloud Scheduler and Cloud Run APIs in sandbox_project_id and provisions least-privilege invoker IAM for the hourly out-of-band Sandbox Janitor Job (ADR-021)."
  type        = bool
  default     = false
}
