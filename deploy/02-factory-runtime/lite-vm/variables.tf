# Input variables for Stage 02 (Factory Runtime — Lite Single-VM).
# Consumes outputs exported by Stage 01 (01-landing-zone).

variable "hub_project_id" {
  description = "Google Cloud project ID hosting the Scion Hub VM."
  type        = string
}

variable "region" {
  description = "Region for the Scion Hub subnet."
  type        = string
  default     = "us-central1"
}

variable "zone" {
  description = "Zone for the Lite Single-VM Scion Hub."
  type        = string
  default     = "us-central1-a"
}

variable "name_prefix" {
  description = "Prefix matching Stage 01 network tags and service accounts."
  type        = string
  default     = "gecx-factory"
}

variable "subnet_self_link" {
  description = "Self link of the non-default custom or Shared VPC subnet from Stage 01."
  type        = string
}

variable "hub_sa_email" {
  description = "Service account email for the Scion Hub VM from Stage 01."
  type        = string
}

variable "artifact_registry_url" {
  description = "Artifact Registry repository URL from Stage 01."
  type        = string
}

variable "machine_type" {
  description = "GCE machine type for the Lite Single-VM Scion Hub."
  type        = string
  default     = "e2-standard-8"
}

variable "scion_version" {
  description = "Pinned Scion release tag matching compat.yaml (injected via scion.auto.tfvars.json in Release Kits or stage02.suggested.tfvars)."
  type        = string
}

variable "scion_binary_sha256" {
  description = "Pinned SHA-256 hex digest of scion-linux-amd64.tar.gz matching compat.yaml (injected via scion.auto.tfvars.json or stage02.suggested.tfvars)."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.scion_binary_sha256))
    error_message = "scion_binary_sha256 must be a 64-character lowercase SHA-256 hex digest."
  }
}

variable "hub_public_url" {
  description = "Optional origin-only HTTPS public URL (no path, query, fragment, or credentials) when behind an IAP Cloud Run proxy. When empty and enable_iap_proxy is true, Stage 02 derives the deterministic https://<name_prefix>-iap-proxy-<project_number>.<region>.run.app URL at plan time. When enable_iap_proxy is false, leave empty to use an internal HTTPS base URL with bridge-mode container_hub_endpoint."
  type        = string
  default     = ""

  validation {
    condition = trimspace(var.hub_public_url) == "" || (
      !strcontains(var.hub_public_url, "\n") &&
      !strcontains(var.hub_public_url, "\r") &&
      !strcontains(var.hub_public_url, "\t") &&
      can(regex("^(?i:https)://([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*|\\[[0-9A-Fa-f:]*:[0-9A-Fa-f:]*\\])(:[1-9][0-9]{0,4})?/*$", trimspace(var.hub_public_url))) &&
      (length(regexall("\\[([^\\]]+)\\]", trimspace(var.hub_public_url))) == 0 ? true : can(cidrhost("${regexall("\\[([^\\]]+)\\]", trimspace(var.hub_public_url))[0][0]}/128", 0))) &&
      (length(regexall(":([1-9][0-9]{0,4})/*$", trimspace(var.hub_public_url))) == 0 ? true : tonumber(regexall(":([1-9][0-9]{0,4})/*$", trimspace(var.hub_public_url))[0][0]) <= 65535)
    )
    error_message = "hub_public_url must be empty or a valid origin-only https:// URL (host, optional port 1-65535, no credentials, path, query, fragment, whitespace, or shell metacharacters)."
  }
}

variable "gcp_iam_deny_unknown_policy" {
  description = "Policy Troubleshooter fallback when Allow is GRANTED but org-level Deny is UNKNOWN (fail-open recommended for project-scoped Hub SAs; fail-closed requires org roles/iam.denyReviewer)."
  type        = string
  default     = "fail-open"

  validation {
    condition     = contains(["fail-open", "fail-closed"], var.gcp_iam_deny_unknown_policy)
    error_message = "gcp_iam_deny_unknown_policy must be fail-open or fail-closed."
  }
}

variable "admin_emails" {
  description = "Optional list of Google Workspace or Cloud Identity emails granted Scion Hub admin access."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for e in var.admin_emails : length(trimspace(e)) > 0 && !strcontains(e, "<") && !strcontains(e, ">")])
    error_message = "admin_emails entries must be real email addresses with no '<...>' placeholders."
  }
}

variable "oidc_allowed_domains" {
  description = "Optional list of allowed Google OIDC domains for headless gcloud identity-token authentication over IAP SSH."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for d in var.oidc_allowed_domains : length(trimspace(d)) > 0 && !strcontains(d, "<") && !strcontains(d, ">")])
    error_message = "oidc_allowed_domains entries must be real domain names with no '<...>' placeholders."
  }
}

variable "oidc_allowed_gcp_projects" {
  description = "Optional list of GCP project IDs allowed to authenticate via Google Service Account OIDC identity tokens."
  type        = list(string)
  default     = []
}

variable "oidc_allowed_sa_emails" {
  description = "Optional list of exact emails or '*@domain.tld' suffixes rendered into trusted_issuers[0].allowed_emails. Requires oidc_allowed_gcp_projects or enable_delta_watcher = true (intersects with allowed_gcp_projects for SAs on external-bearer auth, and applies to all callers on X-Scion-Federation-Token auth). When empty and enable_delta_watcher is true with no explicit oidc_allowed_gcp_projects, Stage 02 auto-pins delta_watcher_sa_email (Q10-F7)."
  type        = list(string)
  default     = []

  validation {
    condition = alltrue([
      for e in var.oidc_allowed_sa_emails :
      !strcontains(e, "\n") && !strcontains(e, "\r") &&
      can(regex("^(\\*@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,})$", trimspace(e)))
    ])
    error_message = "oidc_allowed_sa_emails entries must be valid email addresses or '*@domain.tld' suffixes with no control characters, quotes, whitespace, bare '*', or placeholders."
  }
}

variable "boot_image" {
  description = "OS image for the Hub VM boot disk. Override with a customer corporate golden image when compute.trustedImageProjects is enforced."
  type        = string
  default     = "ubuntu-os-cloud/ubuntu-2204-lts"
}

variable "boot_disk_kms_key_self_link" {
  description = "Optional Cloud KMS key self_link for CMEK boot disk encryption when gcp.restrictNonCmekServices is enforced."
  type        = string
  default     = null
}

variable "deletion_protection" {
  description = "If true, enables GCE deletion protection on the Lite Single-VM Hub instance (recommended in production; keep false for ephemeral sandboxes)."
  type        = bool
  default     = false
}

variable "enable_disk_snapshots" {
  description = "If true, attaches a daily GCE disk snapshot schedule (7-day retention) to the Hub VM boot disk."
  type        = bool
  default     = false
}

variable "enable_delta_watcher" {
  description = "If true, deploys the private Cloud Run External Delta Watcher and Cloud Scheduler tick job reaching the Hub VM via Direct VPC Egress (Issue #2)."
  type        = bool
  default     = false
}

variable "delta_watcher_image" {
  description = "Digest-pinned Artifact Registry image built from scripts/delta-watcher/Dockerfile."
  type        = string
  default     = ""

  validation {
    condition     = var.delta_watcher_image == "" || can(regex("^[a-z0-9-]+-docker\\.pkg\\.dev/.+@sha256:[0-9a-f]{64}$", var.delta_watcher_image))
    error_message = "delta_watcher_image must be empty or a digest-pinned Artifact Registry image (<region>-docker.pkg.dev/...@sha256:<64-hex>, INV-06)."
  }
}

variable "delta_watcher_sa_email" {
  description = "Delta Watcher Cloud Run runtime and Cloud Scheduler OIDC invoker Service Account email from Stage 01."
  type        = string
  default     = ""
}

variable "delta_watcher_state_bucket" {
  description = "Hub-project GCS bucket name from Stage 01 for Delta Watcher optimistic-concurrency cursors."
  type        = string
  default     = ""
}

variable "delta_watcher_tracker_repo" {
  description = "Target external tracker repository slug (owner/repo) polled by the Delta Watcher."
  type        = string
  default     = ""
}

variable "delta_watcher_config_path" {
  description = "Repository-relative path to factory.yaml read dynamically via GitHub GraphQL for mutable intake knobs (default .factory/factory.yaml)."
  type        = string
  default     = ".factory/factory.yaml"
}

variable "delta_watcher_token_secret_id" {
  description = "Optional Secret Manager secret ID in hub_project_id mounted as GITHUB_TOKEN. For GitHub fine-grained PATs, grant Read-only repository access to Contents, Issues, Pull requests, and Commit statuses (Q10-F5)."
  type        = string
  default     = ""
}

variable "delta_watcher_scion_project_id" {
  description = "Optional Scion Hub project UUID scoped for coordinator wakeup messages."
  type        = string
  default     = ""
}

variable "delta_watcher_coordinator_agent" {
  description = "Scion coordinator agent slug notified by the External Delta Watcher. Must match kaizen.coordinator_agent in .factory/factory.yaml (for example adk-coordinator, gecx-coordinator, or sw-coordinator)."
  type        = string
  default     = "coordinator"
}

variable "delta_watcher_paused" {
  description = "If true, pauses new issue dispatches while still forwarding human replies and PR action signals."
  type        = bool
  default     = false
}

variable "delta_watcher_github_graphql_url" {
  description = "Optional custom GitHub GraphQL endpoint for GitHub Enterprise Server or GHEC data residency."
  type        = string
  default     = ""
}

variable "delta_watcher_allowed_associations" {
  description = "Optional comma-separated GitHub authorAssociation allowlist for Delta Watcher comments and PR signals (defaults to OWNER,MEMBER,COLLABORATOR)."
  type        = string
  default     = ""
}

variable "delta_watcher_cadence_cron" {
  description = "Cloud Scheduler cron schedule triggering POST /tick on the private Delta Watcher service."
  type        = string
  default     = "*/5 * * * *"
}

variable "delta_watcher_time_zone" {
  description = "IANA time zone applied to the Delta Watcher Cloud Scheduler job."
  type        = string
  default     = "America/Sao_Paulo"
}

variable "delta_watcher_release_label" {
  description = "Explicit opt-in tracker label releasing open issues to the factory."
  type        = string
  default     = "factory:ready"
}

variable "delta_watcher_hold_label" {
  description = "Veto tracker label suppressing new issue dispatches."
  type        = string
  default     = "factory:hold"
}

variable "delta_watcher_scope_label" {
  description = "Optional multi-factory scope label required alongside the release label."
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
  description = "Portfolio capacity cap for simultaneously dispatched open issues (integer 1 to 20, default 4). Terraform type = number natively coerces numeric strings such as \"4\" and whole-number floats before validation."
  type        = number
  default     = 4

  validation {
    condition     = var.delta_watcher_max_concurrent_issues >= 1 && var.delta_watcher_max_concurrent_issues <= 20 && floor(var.delta_watcher_max_concurrent_issues) == var.delta_watcher_max_concurrent_issues
    error_message = "delta_watcher_max_concurrent_issues must be an integer between 1 and 20."
  }
}

variable "enable_scheduled_janitor" {
  description = "Controls the hourly out-of-band Cloud Run v2 Job and Cloud Scheduler trigger in sandbox_project_id (ADR-005). Defaults to null (auto-enabled whenever sandbox_project_id is non-empty). Set false to opt out."
  type        = bool
  default     = null
}

variable "sandbox_project_id" {
  description = "Disposable Sandbox Google Cloud project ID from Stage 01 hosting the Scheduled Sandbox Janitor Job."
  type        = string
  default     = ""
}

variable "sandbox_janitor_sa_email" {
  description = "Least-privilege Sandbox Janitor runtime and Cloud Scheduler OAuth invoker Service Account email from Stage 01 (never registered on Scion Hub, INV-04)."
  type        = string
  default     = ""
}

variable "scheduled_janitor_pack" {
  description = "Factory pack swept by the Scheduled Sandbox Janitor Job (gecx, adk, or generic)."
  type        = string
  default     = "generic"

  validation {
    condition     = contains(["gecx", "adk", "generic"], var.scheduled_janitor_pack)
    error_message = "scheduled_janitor_pack must be gecx, adk, or generic."
  }
}

variable "scheduled_janitor_image" {
  description = "Digest-pinned Artifact Registry pack runtime image (@sha256:...) running sandbox_janitor.py (INV-06)."
  type        = string
  default     = ""

  validation {
    condition     = var.scheduled_janitor_image == "" || can(regex("^[a-z0-9-]+-docker\\.pkg\\.dev/.+@sha256:[0-9a-f]{64}$", var.scheduled_janitor_image))
    error_message = "scheduled_janitor_image must be empty or a digest-pinned Artifact Registry image (<region>-docker.pkg.dev/...@sha256:<64-hex>, INV-06)."
  }
}

variable "scheduled_janitor_cron" {
  description = "Cloud Scheduler cron expression for the hourly Sandbox Janitor sweep."
  type        = string
  default     = "0 * * * *"
}

variable "scheduled_janitor_time_zone" {
  description = "IANA time zone applied to the Scheduled Sandbox Janitor Cloud Scheduler job."
  type        = string
  default     = "America/Sao_Paulo"
}

variable "scheduled_janitor_max_age_hours" {
  description = "TTL threshold in hours before [CI] / factory_ci=true Sandbox resources are deleted (minimum 2h to protect in-flight CI runs)."
  type        = number
  default     = 4

  validation {
    condition     = var.scheduled_janitor_max_age_hours >= 2 && var.scheduled_janitor_max_age_hours <= 168
    error_message = "scheduled_janitor_max_age_hours must be between 2 and 168 hours."
  }
}

variable "scheduled_janitor_regions" {
  description = "Vertex AI and Cloud Run regions swept by adk or generic Scheduled Sandbox Janitor Jobs."
  type        = list(string)
  default     = ["us-central1"]

  validation {
    condition     = length(var.scheduled_janitor_regions) >= 1
    error_message = "scheduled_janitor_regions must contain at least one region."
  }
}

variable "scheduled_janitor_gecx_location" {
  description = "CES location swept when scheduled_janitor_pack is gecx."
  type        = string
  default     = "us"
}

variable "scheduled_janitor_ge_app" {
  description = "Optional Gemini Enterprise Sandbox app ID swept when scheduled_janitor_pack is adk."
  type        = string
  default     = ""
}

variable "scheduled_janitor_ge_location" {
  description = "Gemini Enterprise Sandbox location (global, us, or eu) when scheduled_janitor_ge_app is set."
  type        = string
  default     = "global"

  validation {
    condition     = contains(["global", "us", "eu"], var.scheduled_janitor_ge_location)
    error_message = "scheduled_janitor_ge_location must be global, us, or eu."
  }
}

variable "scheduled_janitor_skip_ge_agents" {
  description = "Optional list of shared Gemini Enterprise agent resource names preserved by the scheduled ADK Janitor sweep."
  type        = list(string)
  default     = []
}

variable "enable_iap_proxy" {
  description = "If true, deploys the upstream Scion Cloud Run v2 IAP Proxy (iap_enabled = true, zero allUsers) fronting the private Lite Single-VM Scion Hub Web UI."
  type        = bool
  default     = false
}

variable "iap_proxy_image" {
  description = "Digest-pinned Artifact Registry image built from upstream GoogleCloudPlatform/scion extras/cloudrun-iap-proxy (rebuild from Scion v0.5.0 so PRESERVE_HOST=true is honored, INV-06)."
  type        = string
  default     = ""

  validation {
    condition     = var.iap_proxy_image == "" || can(regex("^[a-z0-9-]+-docker\\.pkg\\.dev/.+@sha256:[0-9a-f]{64}$", var.iap_proxy_image))
    error_message = "iap_proxy_image must be empty or a digest-pinned Artifact Registry image (<region>-docker.pkg.dev/...@sha256:<64-hex>, INV-06)."
  }
}

variable "iap_proxy_sa_email" {
  description = "Zero-project-role IAP Proxy Cloud Run runtime Service Account email from Stage 01 (output iap_proxy_sa_email)."
  type        = string
  default     = ""
}

variable "hub_admin_sa_email" {
  description = "Optional zero-project-role headless Hub admin Service Account email from Stage 01 (output hub_admin_sa_email) granted IAP access and Scion admin_emails when enable_iap_proxy is true (Issue #53)."
  type        = string
  default     = ""

  validation {
    condition     = trimspace(var.hub_admin_sa_email) == "" || can(regex("^[a-z][a-z0-9-]{4,29}@[a-z][a-z0-9-]{4,28}[a-z0-9]\\.iam\\.gserviceaccount\\.com$", trimspace(var.hub_admin_sa_email)))
    error_message = "hub_admin_sa_email must be empty or a canonical GCP Service Account email (<id>@<project>.iam.gserviceaccount.com)."
  }
}

variable "iap_proxy_members" {
  description = "Explicit IAM principals (user:, group:, serviceAccount:, or domain:) granted roles/iap.httpsResourceAccessor on the Cloud Run IAP Proxy. Never accepts allUsers or allAuthenticatedUsers."
  type        = list(string)
  default     = []

  validation {
    condition = alltrue([
      for m in var.iap_proxy_members :
      m != "allUsers" && m != "allAuthenticatedUsers" && can(regex("^(user|group|serviceAccount|domain):[^[:space:]]+$", m))
    ])
    error_message = "iap_proxy_members entries must use user:, group:, serviceAccount:, or domain: prefixes and never allUsers or allAuthenticatedUsers."
  }
}

variable "iap_authorized_domains" {
  description = "Optional list of Google Workspace or Cloud Identity domains accepted by Scion Hub server.auth when enable_iap_proxy is true. Leave empty only for single-user testing."
  type        = list(string)
  default     = []
}

variable "iap_default_user_role" {
  description = "Default Scion Hub server.auth.default_user_role assigned to newly authenticated users and Service Accounts not listed in admin_emails (viewer or member; emitted in both IAP and non-IAP modes, Q10-F7)."
  type        = string
  default     = "viewer"

  validation {
    condition     = contains(["viewer", "member"], var.iap_default_user_role)
    error_message = "iap_default_user_role must be viewer or member (Scion v0.4.0 blocks admin as default_user_role)."
  }
}
