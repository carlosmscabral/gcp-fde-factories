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
