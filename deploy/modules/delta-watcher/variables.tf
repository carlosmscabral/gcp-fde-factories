# Input variables for the portable External Delta Watcher Cloud Run v2 Job module (ADR-018).
# Works identically across Lite Single-VM and HA GKE Scion Hubs by accepting any private hub_internal_url.

variable "hub_project_id" {
  description = "Google Cloud project ID hosting the Delta Watcher Cloud Run v2 Job and Cloud Scheduler trigger."
  type        = string
}

variable "region" {
  description = "Google Cloud region for the Cloud Run v2 Job and Cloud Scheduler trigger."
  type        = string
}

variable "name_prefix" {
  description = "Resource name prefix matching Stage 01 naming conventions."
  type        = string
}

variable "subnet_self_link" {
  description = "Self link or relative path of the private Hub VPC subnet for Direct VPC Egress."
  type        = string
}

variable "hub_internal_url" {
  description = "Private Scion Hub base URL reachable inside the Hub VPC (Lite VM internal IP or GKE Internal Load Balancer)."
  type        = string

  validation {
    condition     = can(regex("^https?://[^[:space:]]+$", trimspace(var.hub_internal_url)))
    error_message = "hub_internal_url must be a valid http:// or https:// internal Hub URL."
  }
}

variable "delta_watcher_image" {
  description = "Digest-pinned Artifact Registry image built from scripts/delta-watcher/Dockerfile (INV-06)."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9-]+-docker\\.pkg\\.dev/.+@sha256:[0-9a-f]{64}$", var.delta_watcher_image))
    error_message = "delta_watcher_image must be a digest-pinned Artifact Registry image (<region>-docker.pkg.dev/...@sha256:<64-hex>, INV-06)."
  }
}

variable "delta_watcher_sa_email" {
  description = "Least-privilege Delta Watcher runtime and Cloud Scheduler OAuth invoker Service Account email from Stage 01."
  type        = string
}

variable "delta_watcher_state_bucket" {
  description = "Hub-project GCS bucket name from Stage 01 storing optimistic-concurrency cursor state."
  type        = string
}

variable "delta_watcher_tracker_repo" {
  description = "Target GitHub repository slug (owner/repo) polled by the External Delta Watcher."
  type        = string
}

variable "delta_watcher_config_path" {
  description = "Repository-relative path to factory.yaml read via GitHub GraphQL for dynamic mutable intake overrides (default .factory/factory.yaml)."
  type        = string
  default     = ".factory/factory.yaml"
}

variable "delta_watcher_token_secret_id" {
  description = "Optional Secret Manager secret ID in hub_project_id mounted as GITHUB_TOKEN. For GitHub fine-grained PATs, grant Read-only repository access to Contents, Issues, Pull requests, and Commit statuses (Q10-F5)."
  type        = string
  default     = ""
}

variable "delta_watcher_scion_project_id" {
  description = "Optional Scion Hub project UUID scoping coordinator wakeup messages."
  type        = string
  default     = ""
}

variable "delta_watcher_coordinator_agent" {
  description = "Scion coordinator agent slug notified by the External Delta Watcher."
  type        = string
  default     = "coordinator"
}

variable "delta_watcher_cadence_cron" {
  description = "Cloud Scheduler cron schedule invoking the Delta Watcher Cloud Run v2 Job :run endpoint."
  type        = string
  default     = "*/5 * * * *"
}

variable "delta_watcher_time_zone" {
  description = "IANA time zone applied to the Delta Watcher Cloud Scheduler job."
  type        = string
  default     = "America/Sao_Paulo"
}

variable "delta_watcher_release_label" {
  description = "Fallback opt-in tracker label when .factory/factory.yaml is unavailable."
  type        = string
  default     = "factory:ready"
}

variable "delta_watcher_hold_label" {
  description = "Fallback veto tracker label when .factory/factory.yaml is unavailable."
  type        = string
  default     = "factory:hold"
}

variable "delta_watcher_scope_label" {
  description = "Fallback multi-factory scope label when .factory/factory.yaml is unavailable."
  type        = string
  default     = ""
}

variable "delta_watcher_veto_labels" {
  description = "Immutable floor of case-insensitive boundary labels excluded from automatic dispatch (prereqs and Stage 03 emit the union with the 5 defaults, and repository veto_labels overrides are additive-only at runtime. Edit this variable directly in Terraform to reduce the floor)."
  type        = list(string)
  default     = ["type:epic", "owner:human", "epic", "type/epic", "kind/epic"]

  validation {
    condition     = alltrue([for lbl in var.delta_watcher_veto_labels : length(trimspace(lbl)) > 0 && length(lbl) <= 64])
    error_message = "Each delta_watcher_veto_labels entry must be a non-empty string of at most 64 characters."
  }
}

variable "delta_watcher_max_concurrent_issues" {
  description = "Fallback portfolio capacity cap (integer 1 to 20, default 4) when .factory/factory.yaml is unavailable. Terraform type = number natively coerces numeric strings such as \"4\" and whole-number floats before validation."
  type        = number
  default     = 4

  validation {
    condition     = var.delta_watcher_max_concurrent_issues >= 1 && var.delta_watcher_max_concurrent_issues <= 20 && floor(var.delta_watcher_max_concurrent_issues) == var.delta_watcher_max_concurrent_issues
    error_message = "delta_watcher_max_concurrent_issues must be an integer between 1 and 20."
  }
}

variable "delta_watcher_paused" {
  description = "Fallback pause flag when .factory/factory.yaml is unavailable."
  type        = bool
  default     = false
}

variable "delta_watcher_github_graphql_url" {
  description = "Optional custom GitHub GraphQL endpoint for GitHub Enterprise Server or GHEC data residency (never overridden from customer repo)."
  type        = string
  default     = ""
}

variable "delta_watcher_allowed_associations" {
  description = "Optional comma-separated GitHub authorAssociation allowlist (never overridden from customer repo; defaults to OWNER,MEMBER,COLLABORATOR)."
  type        = string
  default     = ""
}
