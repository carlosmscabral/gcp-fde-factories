# Hardened Shielded GCE VM running the Lite Single-VM Scion Hub on a non-default subnet.
# Assigns no public external IP so all outbound traffic flows through Stage 01 Cloud NAT.

# Trigger clean VM replacement whenever enable_iap_proxy changes so cloud-init rewrites layer-1 server.auth settings (B-11).
resource "terraform_data" "iap_mode" {
  input = var.enable_iap_proxy
}

resource "google_compute_instance" "scion_hub_vm" {
  project             = var.hub_project_id
  name                = "${var.name_prefix}-hub-vm"
  machine_type        = var.machine_type
  zone                = var.zone
  tags                = ["${var.name_prefix}-hub"]
  deletion_protection = var.deletion_protection

  boot_disk {
    initialize_params {
      image = var.boot_image
      size  = 100
      type  = "pd-balanced"
    }
    kms_key_self_link = var.boot_disk_kms_key_self_link
  }

  network_interface {
    subnetwork = trimspace(var.subnet_self_link)
    # Omit access_config intentionally: enterprise VMs carry no public IP.
  }

  service_account {
    email  = var.hub_sa_email
    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot          = true
    enable_vtpm                 = true
    enable_integrity_monitoring = true
  }

  metadata = {
    enable-oslogin = "TRUE"
    user-data = templatefile("${path.module}/cloud-init.tftpl", {
      scion_version               = var.scion_version
      scion_binary_sha256         = var.scion_binary_sha256
      hub_project_id              = var.hub_project_id
      region                      = var.region
      name_prefix                 = var.name_prefix
      artifact_registry_url       = var.artifact_registry_url
      hub_public_url              = local.effective_hub_public_url
      gcp_iam_deny_unknown_policy = var.gcp_iam_deny_unknown_policy
      # Keep hub_admin_sa_email in admin_emails: in Scion v0.5.0 domain_restricted checks admission before user lookup (promote separately via scion admin promote).
      admin_emails              = distinct(concat(var.admin_emails, var.enable_iap_proxy && length(trimspace(var.hub_admin_sa_email)) > 0 ? [trimspace(var.hub_admin_sa_email)] : []))
      oidc_allowed_domains      = var.oidc_allowed_domains
      oidc_allowed_gcp_projects = distinct(concat(var.oidc_allowed_gcp_projects, local.any_delta_watcher_enabled ? [var.hub_project_id] : []))
      oidc_allowed_sa_emails    = length(var.oidc_allowed_sa_emails) > 0 ? distinct(concat([for e in var.oidc_allowed_sa_emails : trimspace(e)], local.any_delta_watcher_enabled && length(trimspace(var.delta_watcher_sa_email)) > 0 ? [trimspace(var.delta_watcher_sa_email)] : [])) : (local.any_delta_watcher_enabled && length(trimspace(var.delta_watcher_sa_email)) > 0 && length(var.oidc_allowed_gcp_projects) == 0 ? [trimspace(var.delta_watcher_sa_email)] : [])
      enable_iap_proxy          = var.enable_iap_proxy
      iap_proxy_audience        = var.enable_iap_proxy ? "/projects/${data.google_project.hub[0].number}/locations/${var.region}/services/${var.name_prefix}-iap-proxy" : ""
      iap_authorized_domains    = var.iap_authorized_domains
      iap_default_user_role     = var.iap_default_user_role
    })
  }

  labels = {
    managed-by = "gcp-fde-factories"
    component  = "scion-hub"
    profile    = "lite-vm"
  }

  lifecycle {
    replace_triggered_by = [terraform_data.iap_mode]

    precondition {
      condition     = startswith(var.zone, "${var.region}-")
      error_message = "var.zone must belong to var.region."
    }

    precondition {
      condition     = !(var.enable_delta_watcher && length(var.delta_watchers) > 0)
      error_message = "enable_delta_watcher = true cannot be combined with a non-empty delta_watchers map."
    }

    precondition {
      condition     = !local.any_delta_watcher_enabled || var.iap_default_user_role == "viewer"
      error_message = "Q10-F7: iap_default_user_role must be \"viewer\" when any Delta Watcher is enabled so the Delta Watcher SA cannot receive member (project.create/broker.create) at first sign-in."
    }

    precondition {
      condition     = length(var.oidc_allowed_sa_emails) == 0 || local.any_delta_watcher_enabled || length([for p in var.oidc_allowed_gcp_projects : p if length(trimspace(p)) > 0]) > 0
      error_message = "Q10-F7: oidc_allowed_sa_emails requires oidc_allowed_gcp_projects or an enabled Delta Watcher so the allowlist is never silently dropped."
    }

    precondition {
      condition     = !local.any_delta_watcher_enabled || can(regex("^[a-z0-9-]+@[a-z0-9-]+(\\.[a-z0-9-]+)*\\.iam\\.gserviceaccount\\.com$", trimspace(var.delta_watcher_sa_email)))
      error_message = "delta_watcher_sa_email must be a valid IAM service account email when enable_delta_watcher or delta_watchers is configured."
    }

    precondition {
      condition     = alltrue([for k, _ in var.delta_watchers : can(regex("^[a-z]([a-z0-9-]*[a-z0-9])?$", "${var.name_prefix}-${k}")) && length("${var.name_prefix}-${k}-delta-watcher") <= 49])
      error_message = "Each delta_watchers composite prefix '${var.name_prefix}-<key>' must match ^[a-z]([a-z0-9-]*[a-z0-9])?$ and keep '${var.name_prefix}-<key>-delta-watcher' at most 49 characters (composite prefix <= 35 chars)."
    }

    precondition {
      condition     = local.delta_watcher_sibling_scopes_valid
      error_message = "When 2 or more delta_watchers entries share a repository (including paused entries), every entry must declare a distinct non-empty ASCII scope_label (case-insensitive)."
    }

    precondition {
      condition     = local.delta_watcher_sibling_configs_valid
      error_message = "When 2 or more delta_watchers entries share a repository (including paused entries), every entry must declare a distinct normalized config_path."
    }
  }
}

resource "google_compute_resource_policy" "hub_daily_snapshots" {
  count = var.enable_disk_snapshots ? 1 : 0

  project = var.hub_project_id
  name    = "${var.name_prefix}-hub-daily-snapshots"
  region  = var.region

  snapshot_schedule_policy {
    schedule {
      daily_schedule {
        days_in_cycle = 1
        start_time    = "04:00"
      }
    }
    retention_policy {
      max_retention_days    = 7
      on_source_disk_delete = "KEEP_AUTO_SNAPSHOTS"
    }
    snapshot_properties {
      storage_locations = [var.region]
    }
  }
}

resource "google_compute_disk_resource_policy_attachment" "hub_boot_snapshots" {
  count = var.enable_disk_snapshots ? 1 : 0

  project = var.hub_project_id
  name    = google_compute_resource_policy.hub_daily_snapshots[0].name
  disk    = google_compute_instance.scion_hub_vm.name
  zone    = var.zone
}
