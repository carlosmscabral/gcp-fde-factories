# Stage 02 Lite Single-VM outputs for IAP SSH access and Stage 03 Hub bootstrap.

output "hub_vm_name" {
  value = google_compute_instance.scion_hub_vm.name
}

output "hub_internal_ip" {
  value = google_compute_instance.scion_hub_vm.network_interface[0].network_ip
}

output "gcp_iam_deny_unknown_policy" {
  description = "Active Scion Hub Policy Troubleshooter deny-unknown posture configured on Stage 02 (single source for Stage 03, B-1)."
  value       = var.gcp_iam_deny_unknown_policy
}

output "ssh_iap_command" {
  value = "gcloud compute ssh ${google_compute_instance.scion_hub_vm.name} --zone=${var.zone} --project=${var.hub_project_id} --tunnel-through-iap"
}

output "tunnel_command" {
  value = "gcloud compute ssh ${google_compute_instance.scion_hub_vm.name} --zone=${var.zone} --project=${var.hub_project_id} --tunnel-through-iap -- -N -L 8080:localhost:8080"
}

output "delta_watcher_job_name" {
  description = "Cloud Run v2 Job name executing External Delta Watcher ticks when enabled (P-7)."
  value       = var.enable_delta_watcher ? module.delta_watcher[0].job_name : null
}

output "delta_watcher_scheduler_job" {
  description = "Cloud Scheduler job name driving External Delta Watcher ticks when enabled."
  value       = var.enable_delta_watcher ? module.delta_watcher[0].scheduler_job_name : null
}

output "delta_watchers" {
  description = "Map of deployed per-project External Delta Watcher instances and expected non-secret configuration for doctor parity checks."
  value = {
    for k, m in module.delta_watchers : k => {
      job_name                   = m.job_name
      scheduler_job_name         = m.scheduler_job_name
      tracker_repo               = m.tracker_repo
      project_id                 = m.project_id
      coordinator_agent          = m.coordinator_agent
      config_path                = m.config_path
      state_object               = m.state_object
      scope_label                = m.scope_label
      sibling_scope_labels       = m.sibling_scope_labels
      token_secret_id            = m.token_secret_id
      require_scoped_destination = true
    }
  }
}

output "scheduled_janitor_job_name" {
  description = "Cloud Run v2 Job name running out-of-band hourly Sandbox Janitor sweeps when enabled (ADR-005)."
  value       = local.effective_enable_scheduled_janitor ? google_cloud_run_v2_job.sandbox_janitor[0].name : null
}

output "scheduled_janitor_scheduler_job" {
  description = "Cloud Scheduler job name invoking the hourly Sandbox Janitor Cloud Run Job when enabled."
  value       = local.effective_enable_scheduled_janitor ? google_cloud_scheduler_job.sandbox_janitor_hourly[0].name : null
}

output "iap_proxy_service_uri" {
  description = "Deterministic HTTPS URI of the IAP-protected Cloud Run Web UI proxy when enable_iap_proxy is true (matches SCION_SERVER_BASE_URL and server.hub.public_url when hub_public_url is empty)."
  value       = var.enable_iap_proxy ? local.iap_proxy_deterministic_url : null
}

output "hub_public_url" {
  description = "Effective HTTPS public URL written to SCION_SERVER_BASE_URL and server.hub.public_url on first boot (custom hub_public_url or deterministic IAP proxy URL)."
  value       = length(local.effective_hub_public_url) > 0 ? local.effective_hub_public_url : null
}

output "iap_proxy_audience" {
  description = "Deterministic Cloud Run IAP JWT audience configured in Scion Hub server.auth.proxy.iap.audience when enable_iap_proxy is true."
  value       = var.enable_iap_proxy ? "/projects/${data.google_project.hub[0].number}/locations/${var.region}/services/${var.name_prefix}-iap-proxy" : null
}

output "hub_admin_sa_email" {
  description = "Headless Hub admin Service Account email wired into Cloud Run IAP and Scion admin_emails when enable_iap_proxy is true (Issue #53)."
  value       = var.enable_iap_proxy && length(trimspace(var.hub_admin_sa_email)) > 0 ? trimspace(var.hub_admin_sa_email) : null
}
