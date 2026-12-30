# Optional Portable Cloud Run v2 Job + Cloud Scheduler External Delta Watcher (ADR-018, P-7).
# Instantiates the host-agnostic deploy/modules/delta-watcher module targeting the Lite Single-VM
# private IP over Direct VPC Egress. HA GKE deployments instantiate the same module with their
# GKE Internal Load Balancer hub_internal_url.

module "delta_watcher" {
  source = "../../modules/delta-watcher"
  count  = var.enable_delta_watcher ? 1 : 0

  hub_project_id                      = var.hub_project_id
  region                              = var.region
  name_prefix                         = var.name_prefix
  subnet_self_link                    = var.subnet_self_link
  hub_internal_url                    = "http://${google_compute_instance.scion_hub_vm.network_interface[0].network_ip}:8080"
  delta_watcher_image                 = var.delta_watcher_image
  delta_watcher_sa_email              = var.delta_watcher_sa_email
  delta_watcher_state_bucket          = var.delta_watcher_state_bucket
  delta_watcher_tracker_repo          = var.delta_watcher_tracker_repo
  delta_watcher_config_path           = var.delta_watcher_config_path
  delta_watcher_token_secret_id       = var.delta_watcher_token_secret_id
  delta_watcher_scion_project_id      = var.delta_watcher_scion_project_id
  delta_watcher_coordinator_agent     = var.delta_watcher_coordinator_agent
  delta_watcher_cadence_cron          = var.delta_watcher_cadence_cron
  delta_watcher_time_zone             = var.delta_watcher_time_zone
  delta_watcher_release_label         = var.delta_watcher_release_label
  delta_watcher_hold_label            = var.delta_watcher_hold_label
  delta_watcher_scope_label           = var.delta_watcher_scope_label
  delta_watcher_veto_labels           = var.delta_watcher_veto_labels
  delta_watcher_max_concurrent_issues = var.delta_watcher_max_concurrent_issues
  delta_watcher_paused                = var.delta_watcher_paused
  delta_watcher_github_graphql_url    = var.delta_watcher_github_graphql_url
  delta_watcher_allowed_associations  = var.delta_watcher_allowed_associations
}
