# Optional Portable Cloud Run v2 Job + Cloud Scheduler External Delta Watcher (ADR-018, P-7).
# Instantiates the host-agnostic deploy/modules/delta-watcher module targeting the Lite Single-VM
# private IP over Direct VPC Egress. HA GKE deployments instantiate the same module with their
# GKE Internal Load Balancer hub_internal_url.

locals {
  any_delta_watcher_enabled = var.enable_delta_watcher || length(var.delta_watchers) > 0

  delta_watcher_repo_groups = {
    for repo in distinct([for _, w in var.delta_watchers : lower(trimspace(w.tracker_repo))]) :
    repo => {
      for k, w in var.delta_watchers : k => w
      if lower(trimspace(w.tracker_repo)) == repo
    }
  }

  # Include paused entries in repo groups so unpausing cannot introduce missing or duplicate scope labels.
  delta_watcher_sibling_scopes = {
    for repo, members in local.delta_watcher_repo_groups :
    repo => (
      length(members) >= 2
      ? sort([for _, w in members : lower(trimspace(w.scope_label))])
      : []
    )
  }

  delta_watcher_sibling_scopes_valid = alltrue([
    for _, members in local.delta_watcher_repo_groups : (
      length(members) < 2 ||
      (
        alltrue([for _, w in members : length(trimspace(w.scope_label)) > 0]) &&
        length(distinct([for _, w in members : lower(trimspace(w.scope_label))])) == length(members)
      )
    )
  ])

  delta_watcher_sibling_configs_valid = alltrue([
    for _, members in local.delta_watcher_repo_groups : (
      length(members) < 2 ||
      length(distinct([for _, w in members : trimprefix(trimspace(w.config_path), "./")])) == length(members)
    )
  ])
}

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
  delta_watcher_state_object          = var.delta_watcher_state_object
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
  scheduler_paused                    = var.delta_watcher_scheduler_paused
  delta_watcher_github_graphql_url    = var.delta_watcher_github_graphql_url
  delta_watcher_allowed_associations  = var.delta_watcher_allowed_associations
}

module "delta_watchers" {
  source   = "../../modules/delta-watcher"
  for_each = var.delta_watchers

  hub_project_id                           = var.hub_project_id
  region                                   = var.region
  name_prefix                              = "${var.name_prefix}-${each.key}"
  subnet_self_link                         = var.subnet_self_link
  hub_internal_url                         = "http://${google_compute_instance.scion_hub_vm.network_interface[0].network_ip}:8080"
  delta_watcher_image                      = length(trimspace(each.value.image)) > 0 ? trimspace(each.value.image) : var.delta_watcher_image
  delta_watcher_sa_email                   = var.delta_watcher_sa_email
  delta_watcher_state_bucket               = var.delta_watcher_state_bucket
  delta_watcher_state_object               = length(trimspace(each.value.state_object)) > 0 ? trimspace(each.value.state_object) : "delta-watcher/${each.key}/cursor.json"
  delta_watcher_tracker_repo               = trimspace(each.value.tracker_repo)
  delta_watcher_config_path                = trimprefix(trimspace(each.value.config_path), "./")
  delta_watcher_token_secret_id            = length(trimspace(each.value.token_secret_id)) > 0 ? trimspace(each.value.token_secret_id) : trimspace(var.delta_watcher_token_secret_id)
  delta_watcher_scion_project_id           = trimspace(each.value.project_id)
  delta_watcher_coordinator_agent          = trimspace(each.value.coordinator_agent)
  delta_watcher_require_scoped_destination = true
  delta_watcher_cadence_cron               = each.value.cadence_cron
  delta_watcher_time_zone                  = each.value.time_zone
  delta_watcher_release_label              = each.value.release_label
  delta_watcher_hold_label                 = each.value.hold_label
  delta_watcher_scope_label                = trimspace(each.value.scope_label)
  delta_watcher_veto_labels                = each.value.veto_labels
  delta_watcher_sibling_scope_labels       = local.delta_watcher_sibling_scopes[lower(trimspace(each.value.tracker_repo))]
  delta_watcher_max_concurrent_issues      = each.value.max_concurrent_issues
  delta_watcher_paused                     = each.value.paused
  scheduler_paused                         = each.value.scheduler_paused
  delta_watcher_github_graphql_url         = each.value.github_graphql_url
  delta_watcher_allowed_associations       = length(trimspace(each.value.allowed_associations)) > 0 ? trimspace(each.value.allowed_associations) : var.delta_watcher_allowed_associations
}
