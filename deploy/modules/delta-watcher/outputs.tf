# Outputs for the portable External Delta Watcher Cloud Run v2 Job module.

output "job_name" {
  description = "Cloud Run v2 Job name executing deterministic External Delta Watcher ticks."
  value       = google_cloud_run_v2_job.delta_watcher.name
}

output "scheduler_job_name" {
  description = "Cloud Scheduler job name triggering the External Delta Watcher Cloud Run v2 Job."
  value       = google_cloud_scheduler_job.delta_watcher_tick.name
}
