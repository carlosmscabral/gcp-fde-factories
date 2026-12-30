# Outputs for the portable External Delta Watcher Cloud Run v2 Job module.

output "job_name" {
  description = "Cloud Run v2 Job name executing deterministic External Delta Watcher ticks."
  value       = google_cloud_run_v2_job.delta_watcher.name
}

output "scheduler_job_name" {
  description = "Cloud Scheduler job name triggering the External Delta Watcher Cloud Run v2 Job."
  value       = google_cloud_scheduler_job.delta_watcher_tick.name
}

output "state_object" {
  description = "GCS cursor object key assigned to this External Delta Watcher instance."
  value       = trimspace(var.delta_watcher_state_object)
}

output "config_path" {
  description = "Repository-relative factory.yaml path polled by this External Delta Watcher instance."
  value       = var.delta_watcher_config_path
}

output "tracker_repo" {
  description = "Normalized GitHub repository slug polled by this External Delta Watcher instance."
  value       = lower(trimspace(var.delta_watcher_tracker_repo))
}

output "project_id" {
  description = "Scion Hub project UUID targeted by this External Delta Watcher instance."
  value       = trimspace(var.delta_watcher_scion_project_id)
}

output "coordinator_agent" {
  description = "Coordinator agent slug notified by this External Delta Watcher instance."
  value       = trimspace(var.delta_watcher_coordinator_agent)
}

output "scope_label" {
  description = "Normalized trusted ASCII scope label configured on this External Delta Watcher instance."
  value       = lower(trimspace(var.delta_watcher_scope_label))
}

output "sibling_scope_labels" {
  description = "Sorted normalized sibling scope labels enforced by this External Delta Watcher instance."
  value       = length(var.delta_watcher_sibling_scope_labels) > 0 ? sort([for s in var.delta_watcher_sibling_scope_labels : lower(trimspace(s))]) : []
}

output "token_secret_id" {
  description = "Secret Manager secret ID mounted as GITHUB_TOKEN (ID only, no version or value)."
  value       = trimspace(var.delta_watcher_token_secret_id)
}
