# Opt-in BigQuery Analytical Plane for longitudinal tokenomics, PR verdicts, eval/test analytics,
# and Kaizen proposal lifecycle governance (ADR-024, INV-23).
# Strictly gated behind enable_bigquery_analytics = false by default with additive IAM only (INV-02).
# Hardened per cross-vendor adversarial review (H1-H3, M1-M6, L1-L7):
# - Table-level custom role factoryAnalyticsWriter (zero tables.delete / tables.update on core tables).
# - Dedicated staging dataset with 1-hour automatic table expiration for ephemeral MERGE staging tables.
# - Views disable deletion_protection so opt-out and billing view toggles never wedge Terraform destroy.

locals {
  bigquery_effective_location   = length(trimspace(var.bigquery_location)) > 0 ? trimspace(var.bigquery_location) : var.region
  bigquery_kms_key_clean        = trimspace(var.bigquery_kms_key_name)
  bigquery_kms_location         = local.bigquery_kms_key_clean != "" ? element(split("/", local.bigquery_kms_key_clean), 3) : ""
  bigquery_billing_fqn_clean    = trimspace(var.billing_export_table_fqn)
  bigquery_billing_parts        = local.bigquery_billing_fqn_clean != "" ? split(".", local.bigquery_billing_fqn_clean) : []
  bigquery_partition_ttl_ms     = var.bigquery_partition_expiration_days > 0 ? var.bigquery_partition_expiration_days * 86400000 : null
  bigquery_cmek_enabled         = var.enable_bigquery_analytics && length(local.bigquery_kms_key_clean) > 0
  bigquery_billing_view_enabled = var.enable_bigquery_analytics && length(local.bigquery_billing_fqn_clean) > 0
  bigquery_staging_dataset_id   = "${var.bigquery_dataset_id}_staging"

  # Only human user:/group: operators receive TokenCreator on analytics_writer (never serviceAccount:, L7).
  bigquery_writer_operators = (
    length(var.analytics_writer_operator_members) > 0
    ? var.analytics_writer_operator_members
    : [for m in var.factory_operator_members : m if can(regex("^(user|group):[^\\s<>]+$", m))]
  )
  bigquery_use_strict_wif_refs = length(var.bigquery_wif_workflow_refs) > 0
}

# Dedicated Zero-PII writer SA in hub_project_id (account_id <= 30 chars for any 4-14 char name_prefix).
# Never registered on Scion Hub and never granted actAs or TokenCreator to autonomous agent SAs (INV-04, INV-23).
resource "google_service_account" "analytics_writer" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project      = var.hub_project_id
  account_id   = "${var.name_prefix}-bq-writer"
  display_name = "Factory BigQuery Analytical Plane Writer (Zero-PII)"

  depends_on = [google_project_service.enabled]
}

# Explicit non-wildcard Custom Role for core analytical tables: permits MERGE upserts only (zero delete/drop, H1).
resource "google_project_iam_custom_role" "factory_analytics_writer" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project     = var.hub_project_id
  role_id     = "factoryAnalyticsWriter"
  title       = "Factory BigQuery Analytical Table Writer (No Delete)"
  description = "Allows MERGE data writes on the 4 core analytical tables without table delete or schema modification rights (ADR-024 H1)."
  permissions = [
    "bigquery.tables.get",
    "bigquery.tables.getData",
    "bigquery.tables.updateData",
  ]

  depends_on = [google_project_service.enabled]
}

# Materialize BigQuery service agent and bind CMEK key access when bigquery_kms_key_name is set.
data "google_bigquery_default_service_account" "bq_sa" {
  count = local.bigquery_cmek_enabled ? 1 : 0

  project = var.hub_project_id

  depends_on = [google_project_service.enabled]
}

resource "google_kms_crypto_key_iam_member" "bigquery_cmek" {
  count = local.bigquery_cmek_enabled ? 1 : 0

  crypto_key_id = local.bigquery_kms_key_clean
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${data.google_bigquery_default_service_account.bq_sa[0].email}"
}

# Core analytical dataset omits authoritative access{} blocks so additive dataset/table IAM never drifts (INV-02).
resource "google_bigquery_dataset" "factory_analytics" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project                         = var.hub_project_id
  dataset_id                      = var.bigquery_dataset_id
  friendly_name                   = "GCP FDE Factory Analytical Plane"
  description                     = "Opt-in Zero-PII longitudinal tokenomics, PR verdicts, eval/test analytics, and Kaizen lifecycle (ADR-024)."
  location                        = local.bigquery_effective_location
  default_partition_expiration_ms = local.bigquery_partition_ttl_ms
  max_time_travel_hours           = "168"
  delete_contents_on_destroy      = var.bigquery_force_destroy

  dynamic "default_encryption_configuration" {
    for_each = local.bigquery_cmek_enabled ? [1] : []
    content {
      kms_key_name = local.bigquery_kms_key_clean
    }
  }

  lifecycle {
    precondition {
      condition     = !local.bigquery_cmek_enabled || lower(local.bigquery_kms_location) == lower(local.bigquery_effective_location)
      error_message = "bigquery_kms_key_name location must match bigquery_location (or var.region when empty) so BigQuery CMEK succeeds (ADR-024 L6)."
    }
  }

  depends_on = [
    google_project_service.enabled,
    google_kms_crypto_key_iam_member.bigquery_cmek,
  ]
}

# Isolated staging dataset with automatic 1-hour table TTL so interrupted batch loads leave zero orphans (H1, L1).
resource "google_bigquery_dataset" "factory_analytics_staging" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project                     = var.hub_project_id
  dataset_id                  = local.bigquery_staging_dataset_id
  friendly_name               = "GCP FDE Factory Analytics Staging (1h TTL)"
  description                 = "Ephemeral staging tables for free BigQuery batch load + MERGE ingestion (auto-expires after 1 hour, ADR-024 H1)."
  location                    = local.bigquery_effective_location
  default_table_expiration_ms = 3600000
  delete_contents_on_destroy  = true

  dynamic "default_encryption_configuration" {
    for_each = local.bigquery_cmek_enabled ? [1] : []
    content {
      kms_key_name = local.bigquery_kms_key_clean
    }
  }

  depends_on = [
    google_project_service.enabled,
    google_kms_crypto_key_iam_member.bigquery_cmek,
  ]
}

# --- Additive Project, Dataset, and Table IAM Bindings (INV-02, INV-23, H1) ---

resource "google_project_iam_member" "analytics_writer_bq_job_user" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project = var.hub_project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.analytics_writer[0].email}"
}

resource "google_project_iam_member" "analytics_writer_service_usage" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project = var.hub_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.analytics_writer[0].email}"
}

# Grant dataEditor strictly on the ephemeral staging dataset; core tables receive no-delete factoryAnalyticsWriter (H1).
resource "google_bigquery_dataset_iam_member" "analytics_writer_staging_editor" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project    = var.hub_project_id
  dataset_id = google_bigquery_dataset.factory_analytics_staging[0].dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.analytics_writer[0].email}"
}

# Grant read-only metadata view on the core dataset so analytics_writer can discover dataset location without delete rights.
resource "google_bigquery_dataset_iam_member" "analytics_writer_core_metadata" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project    = var.hub_project_id
  dataset_id = google_bigquery_dataset.factory_analytics[0].dataset_id
  role       = "roles/bigquery.metadataViewer"
  member     = "serviceAccount:${google_service_account.analytics_writer[0].email}"
}

# Permit human operators (user:/group: only) to impersonate analytics_writer via keyless CLI tokens (zero static keys, L7).
resource "google_service_account_iam_member" "operator_analytics_writer_token_creator" {
  for_each = var.enable_bigquery_analytics ? toset(local.bigquery_writer_operators) : toset([])

  service_account_id = google_service_account.analytics_writer[0].name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = each.value
}

# Keyless GitHub Actions WIF bindings for PR Verdict Gate analytics export.
# When bigquery_wif_workflow_refs is configured, restricts WIF strictly to those default-branch workflow refs (H1).
resource "google_service_account_iam_member" "wif_analytics_writer_workflow_ref" {
  for_each = var.enable_bigquery_analytics && var.enable_sandbox_project && var.enable_github_wif && local.bigquery_use_strict_wif_refs ? toset(var.bigquery_wif_workflow_refs) : toset([])

  service_account_id = google_service_account.analytics_writer[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_actions[0].name}/attribute.job_workflow_ref/${each.value}"
}

resource "google_service_account_iam_member" "wif_analytics_writer_impersonation" {
  count = var.enable_bigquery_analytics && var.enable_sandbox_project && var.enable_github_wif && !local.bigquery_use_strict_wif_refs && local.wif_primary_repository != "" ? 1 : 0

  service_account_id = google_service_account.analytics_writer[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_actions[0].name}/attribute.repository/${local.wif_primary_repository}"
}

resource "google_service_account_iam_member" "wif_analytics_writer_impersonation_extra" {
  for_each = var.enable_bigquery_analytics && var.enable_sandbox_project && var.enable_github_wif && !local.bigquery_use_strict_wif_refs ? toset(local.wif_extra_repositories) : toset([])

  service_account_id = google_service_account.analytics_writer[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github_actions[0].name}/attribute.repository/${each.value}"
}

# Read-only longitudinal query grants for kaizen_viewer when Tier-B observability is enabled (ADR-013, INV-18).
resource "google_project_iam_member" "kaizen_viewer_bq_job_user" {
  count = var.enable_bigquery_analytics && var.enable_kaizen_gcp_obs ? 1 : 0

  project = var.hub_project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.kaizen_viewer[0].email}"
}

resource "google_project_iam_member" "kaizen_viewer_hub_service_usage" {
  count = var.enable_bigquery_analytics && var.enable_kaizen_gcp_obs ? 1 : 0

  project = var.hub_project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.kaizen_viewer[0].email}"
}

resource "google_bigquery_dataset_iam_member" "kaizen_viewer_data_viewer" {
  count = var.enable_bigquery_analytics && var.enable_kaizen_gcp_obs ? 1 : 0

  project    = var.hub_project_id
  dataset_id = google_bigquery_dataset.factory_analytics[0].dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = "serviceAccount:${google_service_account.kaizen_viewer[0].email}"
}

# Read-only BI grants for Product Owners, Looker Studio, Connected Sheets, and Conversational Analytics.
resource "google_project_iam_member" "analytics_viewer_bq_job_user" {
  for_each = var.enable_bigquery_analytics ? toset(var.analytics_viewer_members) : toset([])

  project = var.hub_project_id
  role    = "roles/bigquery.jobUser"
  member  = each.value
}

resource "google_bigquery_dataset_iam_member" "analytics_viewer_data_viewer" {
  for_each = var.enable_bigquery_analytics ? toset(var.analytics_viewer_members) : toset([])

  project    = var.hub_project_id
  dataset_id = google_bigquery_dataset.factory_analytics[0].dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = each.value
}

# Optional server-side query usage caps. Every jobUser holder (analytics_writer, kaizen_viewer, viewers)
# can bill on-demand scans to hub_project_id, so operators can bound daily scanned MiB (ADR-024 H2).
resource "google_service_usage_consumer_quota_override" "bigquery_query_per_user_per_day" {
  provider = google-beta
  count    = var.enable_bigquery_analytics && var.bigquery_query_quota_mib_per_user_per_day > 0 ? 1 : 0

  project        = var.hub_project_id
  service        = "bigquery.googleapis.com"
  metric         = urlencode("bigquery.googleapis.com/quota/query/usage")
  limit          = urlencode("/d/project/user")
  override_value = tostring(var.bigquery_query_quota_mib_per_user_per_day)
  force          = true

  depends_on = [google_project_service.enabled]
}

resource "google_service_usage_consumer_quota_override" "bigquery_query_per_project_per_day" {
  provider = google-beta
  count    = var.enable_bigquery_analytics && var.bigquery_query_quota_mib_per_project_per_day > 0 ? 1 : 0

  project        = var.hub_project_id
  service        = "bigquery.googleapis.com"
  metric         = urlencode("bigquery.googleapis.com/quota/query/usage")
  limit          = urlencode("/d/project")
  override_value = tostring(var.bigquery_query_quota_mib_per_project_per_day)
  force          = true

  depends_on = [google_project_service.enabled]
}

# --- Core Analytical Tables (Date-Partitioned, Clustered, Idempotent MERGE Targets) ---

resource "google_bigquery_table" "unit_economics_work_items" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project             = var.hub_project_id
  dataset_id          = google_bigquery_dataset.factory_analytics[0].dataset_id
  table_id            = "unit_economics_work_items"
  description         = "Point-in-time rolling-window Scion tokenomics rollups per work item and overhead (deduplicate by snapshot_date, ADR-023/ADR-024)."
  deletion_protection = !var.bigquery_force_destroy

  time_partitioning {
    type          = "DAY"
    field         = "snapshot_date"
    expiration_ms = local.bigquery_partition_ttl_ms
  }

  clustering = ["repo_slug", "pack", "work_item"]

  schema = jsonencode([
    { name = "snapshot_date", type = "DATE", mode = "REQUIRED" },
    { name = "collected_at_utc", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "window_label", type = "STRING", mode = "NULLABLE" },
    { name = "hub_project_id", type = "STRING", mode = "REQUIRED" },
    { name = "inference_project_id", type = "STRING", mode = "NULLABLE" },
    { name = "repo_slug", type = "STRING", mode = "REQUIRED" },
    { name = "pack", type = "STRING", mode = "REQUIRED" },
    { name = "record_type", type = "STRING", mode = "REQUIRED" },
    { name = "work_item", type = "STRING", mode = "NULLABLE" },
    { name = "issue_number", type = "INTEGER", mode = "NULLABLE" },
    { name = "pr_numbers", type = "INTEGER", mode = "REPEATED" },
    { name = "measurement_status", type = "STRING", mode = "REQUIRED" },
    { name = "tokens_complete", type = "BOOLEAN", mode = "REQUIRED" },
    { name = "build_tokens", type = "INTEGER", mode = "NULLABLE" },
    { name = "review_tokens", type = "INTEGER", mode = "NULLABLE" },
    { name = "rework_tokens", type = "INTEGER", mode = "NULLABLE" },
    { name = "eval_deploy_tokens", type = "INTEGER", mode = "NULLABLE" },
    { name = "other_phase_tokens", type = "INTEGER", mode = "NULLABLE" },
    { name = "total_tokens", type = "INTEGER", mode = "NULLABLE" },
    { name = "model_calls", type = "INTEGER", mode = "REQUIRED" },
    { name = "error_calls", type = "INTEGER", mode = "REQUIRED" },
    { name = "phase_calls_build", type = "INTEGER", mode = "REQUIRED" },
    { name = "phase_calls_review", type = "INTEGER", mode = "REQUIRED" },
    { name = "phase_calls_rework", type = "INTEGER", mode = "REQUIRED" },
    { name = "phase_calls_eval_deploy", type = "INTEGER", mode = "REQUIRED" },
    { name = "review_rounds", type = "INTEGER", mode = "NULLABLE" },
    { name = "rework_ratio", type = "FLOAT", mode = "NULLABLE" },
    { name = "rework_call_ratio", type = "FLOAT", mode = "NULLABLE" },
    { name = "pricing_basis", type = "STRING", mode = "REQUIRED" },
    { name = "pricing_completeness", type = "STRING", mode = "REQUIRED" },
    { name = "pricing_effective_date", type = "DATE", mode = "NULLABLE" },
    { name = "estimated_cost_usd", type = "NUMERIC", mode = "NULLABLE" },
    { name = "agent_count", type = "INTEGER", mode = "REQUIRED" },
    { name = "models", type = "STRING", mode = "REPEATED" },
  ])
}

resource "google_bigquery_table" "pr_verdicts" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project             = var.hub_project_id
  dataset_id          = google_bigquery_dataset.factory_analytics[0].dataset_id
  table_id            = "pr_verdicts"
  description         = "Verified Contract 5 PR Verdict outcomes and optional tokenomics summaries (ADR-005, ADR-024)."
  deletion_protection = !var.bigquery_force_destroy

  time_partitioning {
    type          = "DAY"
    field         = "created_at_utc"
    expiration_ms = local.bigquery_partition_ttl_ms
  }

  clustering = ["repo_slug", "pack", "verdict"]

  schema = jsonencode([
    { name = "created_at_utc", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "repo_slug", type = "STRING", mode = "REQUIRED" },
    { name = "pack", type = "STRING", mode = "REQUIRED" },
    { name = "pr_number", type = "INTEGER", mode = "REQUIRED" },
    { name = "issue_number", type = "INTEGER", mode = "NULLABLE" },
    { name = "commit_sha", type = "STRING", mode = "REQUIRED" },
    { name = "verdict", type = "STRING", mode = "REQUIRED" },
    { name = "diversity_profile", type = "STRING", mode = "REQUIRED" },
    { name = "evals_tree_sha256", type = "STRING", mode = "REQUIRED" },
    { name = "gates_executed", type = "STRING", mode = "REPEATED" },
    { name = "gates_skipped", type = "STRING", mode = "REPEATED" },
    { name = "evaluation_run_count", type = "INTEGER", mode = "REQUIRED" },
    { name = "wall_clock_sec", type = "INTEGER", mode = "NULLABLE" },
    { name = "first_pass", type = "BOOLEAN", mode = "NULLABLE" },
    { name = "work_item", type = "STRING", mode = "NULLABLE" },
    { name = "tokenomics_measurement_status", type = "STRING", mode = "NULLABLE" },
    { name = "tokenomics_total_tokens", type = "INTEGER", mode = "NULLABLE" },
    { name = "tokenomics_model_calls", type = "INTEGER", mode = "NULLABLE" },
    { name = "tokenomics_estimated_cost_usd", type = "NUMERIC", mode = "NULLABLE" },
  ])
}

resource "google_bigquery_table" "eval_and_test_cases" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project             = var.hub_project_id
  dataset_id          = google_bigquery_dataset.factory_analytics[0].dataset_id
  table_id            = "eval_and_test_cases"
  description         = "Normalized Zero-PII unit, integration, ADK eval, CES GOLDEN, and smoke test case outcomes per run_attempt (ADR-024)."
  deletion_protection = !var.bigquery_force_destroy

  time_partitioning {
    type          = "DAY"
    field         = "executed_at_utc"
    expiration_ms = local.bigquery_partition_ttl_ms
  }

  clustering = ["repo_slug", "pack", "suite_name", "case_id"]

  schema = jsonencode([
    { name = "executed_at_utc", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "repo_slug", type = "STRING", mode = "REQUIRED" },
    { name = "pack", type = "STRING", mode = "REQUIRED" },
    { name = "pr_number", type = "INTEGER", mode = "REQUIRED" },
    { name = "commit_sha", type = "STRING", mode = "REQUIRED" },
    { name = "evals_tree_sha256", type = "STRING", mode = "NULLABLE" },
    { name = "gate_layer", type = "STRING", mode = "REQUIRED" },
    { name = "test_kind", type = "STRING", mode = "REQUIRED" },
    { name = "suite_name", type = "STRING", mode = "REQUIRED" },
    { name = "case_id", type = "STRING", mode = "REQUIRED" },
    { name = "run_attempt", type = "INTEGER", mode = "REQUIRED" },
    { name = "passed", type = "BOOLEAN", mode = "REQUIRED" },
    { name = "skipped", type = "BOOLEAN", mode = "REQUIRED" },
    { name = "duration_ms", type = "INTEGER", mode = "NULLABLE" },
    { name = "judge_score", type = "FLOAT", mode = "NULLABLE" },
    { name = "model_id", type = "STRING", mode = "NULLABLE" },
    { name = "failure_category", type = "STRING", mode = "NULLABLE" },
  ])
}

resource "google_bigquery_table" "kaizen_proposals_lifecycle" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project             = var.hub_project_id
  dataset_id          = google_bigquery_dataset.factory_analytics[0].dataset_id
  table_id            = "kaizen_proposals_lifecycle"
  description         = "Latest closed-loop Kaizen proposal lifecycle state and post-merge metric verifications (ADR-007, ADR-024)."
  deletion_protection = !var.bigquery_force_destroy

  time_partitioning {
    type          = "DAY"
    field         = "proposed_at_utc"
    expiration_ms = local.bigquery_partition_ttl_ms
  }

  clustering = ["repo_slug", "status", "target_metric"]

  schema = jsonencode([
    { name = "repo_slug", type = "STRING", mode = "REQUIRED" },
    { name = "proposal_id", type = "STRING", mode = "REQUIRED" },
    { name = "proposed_at_utc", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "ladder_step", type = "INTEGER", mode = "REQUIRED" },
    { name = "upstream_candidate", type = "BOOLEAN", mode = "REQUIRED" },
    { name = "target_metric", type = "STRING", mode = "REQUIRED" },
    { name = "baseline_value", type = "FLOAT", mode = "NULLABLE" },
    { name = "target_value", type = "FLOAT", mode = "NULLABLE" },
    { name = "measured_value", type = "FLOAT", mode = "NULLABLE" },
    { name = "status", type = "STRING", mode = "REQUIRED" },
    { name = "implemented_pr_number", type = "INTEGER", mode = "NULLABLE" },
    { name = "merged_at_utc", type = "TIMESTAMP", mode = "NULLABLE" },
    { name = "verified_at_utc", type = "TIMESTAMP", mode = "NULLABLE" },
  ])
}

# Bind no-delete factoryAnalyticsWriter strictly on the 4 core tables (H1).
locals {
  bigquery_core_table_ids = var.enable_bigquery_analytics ? {
    unit_economics_work_items  = google_bigquery_table.unit_economics_work_items[0].table_id
    pr_verdicts                = google_bigquery_table.pr_verdicts[0].table_id
    eval_and_test_cases        = google_bigquery_table.eval_and_test_cases[0].table_id
    kaizen_proposals_lifecycle = google_bigquery_table.kaizen_proposals_lifecycle[0].table_id
  } : {}
}

resource "google_bigquery_table_iam_member" "analytics_writer_core_tables" {
  for_each = local.bigquery_core_table_ids

  project    = var.hub_project_id
  dataset_id = google_bigquery_dataset.factory_analytics[0].dataset_id
  table_id   = each.value
  role       = google_project_iam_custom_role.factory_analytics_writer[0].id
  member     = "serviceAccount:${google_service_account.analytics_writer[0].email}"
}

# --- Canonical SQL Views for Zero-Frontend PO and FinOps Consumption ---
# Views hold zero state so deletion_protection = false prevents Terraform opt-out deadlocks (M2).

resource "google_bigquery_table" "v_po_weekly_summary" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project             = var.hub_project_id
  dataset_id          = google_bigquery_dataset.factory_analytics[0].dataset_id
  table_id            = "v_po_weekly_summary"
  description         = "Weekly Product Owner rollup of passing PR verdicts, first-pass rate, review rounds, rework, tokens, and public-list cost estimates."
  deletion_protection = false

  view {
    use_legacy_sql = false
    query          = <<-SQL
      WITH latest_verdicts AS (
        SELECT
          DATE_TRUNC(DATE(created_at_utc), WEEK(MONDAY)) AS week_start,
          repo_slug,
          pack,
          pr_number,
          verdict,
          first_pass
        FROM `${var.hub_project_id}.${google_bigquery_dataset.factory_analytics[0].dataset_id}.pr_verdicts`
        WHERE TRUE
        QUALIFY ROW_NUMBER() OVER (
          PARTITION BY repo_slug, pack, pr_number
          ORDER BY created_at_utc DESC
        ) = 1
      ),
      weekly_verdicts AS (
        SELECT
          week_start,
          repo_slug,
          pack,
          COUNTIF(verdict IN ('live-gcp-verified', 'unit-test-verified', 'static-check-only', 'not-verifiable-in-sandbox')) AS merged_prs,
          SAFE_DIVIDE(COUNTIF(first_pass = TRUE), NULLIF(COUNTIF(first_pass IS NOT NULL), 0)) AS first_pass_rate
        FROM latest_verdicts
        GROUP BY week_start, repo_slug, pack
      ),
      latest_work_items AS (
        SELECT
          DATE_TRUNC(snapshot_date, WEEK(MONDAY)) AS week_start,
          repo_slug,
          pack,
          record_type,
          work_item,
          review_rounds,
          rework_ratio,
          rework_call_ratio,
          total_tokens,
          model_calls,
          estimated_cost_usd
        FROM `${var.hub_project_id}.${google_bigquery_dataset.factory_analytics[0].dataset_id}.unit_economics_work_items`
        WHERE TRUE
        QUALIFY ROW_NUMBER() OVER (
          PARTITION BY DATE_TRUNC(snapshot_date, WEEK(MONDAY)), hub_project_id, repo_slug, pack, record_type, COALESCE(work_item, '__unattributed__')
          ORDER BY snapshot_date DESC, collected_at_utc DESC
        ) = 1
      ),
      weekly_ue AS (
        SELECT
          week_start,
          repo_slug,
          pack,
          APPROX_QUANTILES(IF(record_type = 'work_item', review_rounds, NULL), 100)[SAFE_OFFSET(50)] AS median_review_rounds,
          APPROX_QUANTILES(IF(record_type = 'work_item', review_rounds, NULL), 100)[SAFE_OFFSET(90)] AS p90_review_rounds,
          AVG(IF(record_type = 'work_item', rework_ratio, NULL)) AS avg_rework_ratio,
          AVG(IF(record_type = 'work_item', rework_call_ratio, NULL)) AS avg_rework_call_ratio,
          SUM(total_tokens) AS total_tokens,
          SUM(model_calls) AS model_calls,
          SUM(estimated_cost_usd) AS estimated_cost_usd,
          CASE
            WHEN SUM(total_tokens) > 0 THEN SAFE_DIVIDE(
              SUM(IF(record_type = 'unattributed_overhead', total_tokens, 0)),
              SUM(total_tokens)
            )
            ELSE SAFE_DIVIDE(
              SUM(IF(record_type = 'unattributed_overhead', model_calls, 0)),
              SUM(model_calls)
            )
          END AS unattributed_overhead_share
        FROM latest_work_items
        GROUP BY week_start, repo_slug, pack
      )
      SELECT
        COALESCE(v.week_start, u.week_start) AS week_start,
        COALESCE(v.repo_slug, u.repo_slug) AS repo_slug,
        COALESCE(v.pack, u.pack) AS pack,
        COALESCE(v.merged_prs, 0) AS merged_prs,
        COALESCE(v.merged_prs, 0) AS verified_prs,
        v.first_pass_rate,
        u.median_review_rounds,
        u.p90_review_rounds,
        u.avg_rework_ratio,
        u.avg_rework_call_ratio,
        u.total_tokens,
        COALESCE(u.model_calls, 0) AS model_calls,
        u.estimated_cost_usd,
        'public_list_estimate_not_invoice' AS pricing_basis,
        u.unattributed_overhead_share
      FROM weekly_verdicts v
      FULL OUTER JOIN weekly_ue u
        ON v.week_start = u.week_start
       AND v.repo_slug = u.repo_slug
       AND v.pack = u.pack
    SQL
  }

  depends_on = [
    google_bigquery_table.unit_economics_work_items,
    google_bigquery_table.pr_verdicts,
  ]
}

resource "google_bigquery_table" "v_flaky_tests_30d" {
  count = var.enable_bigquery_analytics ? 1 : 0

  project             = var.hub_project_id
  dataset_id          = google_bigquery_dataset.factory_analytics[0].dataset_id
  table_id            = "v_flaky_tests_30d"
  description         = "Rolling 30-day test and eval flake diagnostics (same-commit rerun flips plus same-eval-tree flips), P95 latency, and GOLDEN judge-score drift."
  deletion_protection = false

  view {
    use_legacy_sql = false
    query          = <<-SQL
      WITH windowed AS (
        SELECT
          executed_at_utc,
          repo_slug,
          pack,
          commit_sha,
          suite_name,
          case_id,
          run_attempt,
          evals_tree_sha256,
          passed,
          skipped,
          duration_ms,
          judge_score,
          CASE
            WHEN executed_at_utc >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY) THEN 'current_30d'
            ELSE 'prior_30d'
          END AS period_bucket
        FROM `${var.hub_project_id}.${google_bigquery_dataset.factory_analytics[0].dataset_id}.eval_and_test_cases`
        WHERE executed_at_utc >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 60 DAY)
          AND NOT skipped
      ),
      ordered_current AS (
        SELECT
          repo_slug,
          pack,
          commit_sha,
          suite_name,
          case_id,
          evals_tree_sha256,
          passed,
          duration_ms,
          judge_score,
          LAG(passed) OVER (
            PARTITION BY repo_slug, pack, suite_name, case_id, commit_sha
            ORDER BY run_attempt ASC, executed_at_utc ASC
          ) AS prev_same_commit_passed,
          CASE
            WHEN evals_tree_sha256 IS NOT NULL THEN LAG(passed) OVER (
              PARTITION BY repo_slug, pack, suite_name, case_id, evals_tree_sha256
              ORDER BY executed_at_utc ASC, run_attempt ASC
            )
            ELSE NULL
          END AS prev_eval_tree_passed
        FROM windowed
        WHERE period_bucket = 'current_30d'
      ),
      current_agg AS (
        SELECT
          repo_slug,
          pack,
          suite_name,
          case_id,
          COUNT(*) AS run_count,
          SAFE_DIVIDE(COUNTIF(passed), COUNT(*)) AS pass_rate,
          COUNTIF(prev_same_commit_passed IS NOT NULL AND passed != prev_same_commit_passed) AS same_commit_flips,
          COUNTIF(prev_eval_tree_passed IS NOT NULL AND passed != prev_eval_tree_passed) AS flip_count,
          APPROX_QUANTILES(duration_ms, 100)[SAFE_OFFSET(95)] AS p95_duration_ms,
          AVG(judge_score) AS avg_judge_score
        FROM ordered_current
        GROUP BY repo_slug, pack, suite_name, case_id
      ),
      prior_agg AS (
        SELECT
          repo_slug,
          pack,
          suite_name,
          case_id,
          AVG(judge_score) AS prev_30d_avg_judge_score
        FROM windowed
        WHERE period_bucket = 'prior_30d'
        GROUP BY repo_slug, pack, suite_name, case_id
      )
      SELECT
        c.repo_slug,
        c.pack,
        c.suite_name,
        c.case_id,
        c.run_count,
        c.pass_rate,
        c.same_commit_flips,
        c.flip_count,
        c.p95_duration_ms,
        c.avg_judge_score,
        p.prev_30d_avg_judge_score,
        c.avg_judge_score - p.prev_30d_avg_judge_score AS judge_score_delta,
        (c.same_commit_flips > 0 OR c.flip_count > 0) AS is_flaky
      FROM current_agg c
      LEFT JOIN prior_agg p
        ON c.repo_slug = p.repo_slug
       AND c.pack = p.pack
       AND c.suite_name = p.suite_name
       AND c.case_id = p.case_id
    SQL
  }

  depends_on = [
    google_bigquery_table.eval_and_test_cases,
  ]
}

resource "google_bigquery_table" "v_billing_reconciled_pr_cost" {
  count = local.bigquery_billing_view_enabled ? 1 : 0

  project             = var.hub_project_id
  dataset_id          = google_bigquery_dataset.factory_analytics[0].dataset_id
  table_id            = "v_billing_reconciled_pr_cost"
  description         = "Allocates daily net invoiced Vertex AI and partner model spend (currency-normalized, partition-pruned, including overhead) to work items."
  deletion_protection = false

  lifecycle {
    precondition {
      condition     = trimspace(var.billing_export_location) == "" || upper(trimspace(var.billing_export_location)) == upper(local.bigquery_effective_location)
      error_message = "bigquery_location must equal billing_export_location (for example US or EU) when billing_export_table_fqn is set (ADR-024 H3)."
    }
  }

  view {
    use_legacy_sql = false
    query          = <<-SQL
      WITH daily_ue AS (
        SELECT
          snapshot_date,
          hub_project_id,
          inference_project_id,
          repo_slug,
          pack,
          record_type,
          work_item,
          pr_numbers,
          estimated_cost_usd,
          model_calls,
          SUM(COALESCE(estimated_cost_usd, NUMERIC '0')) OVER (
            PARTITION BY snapshot_date, inference_project_id
          ) AS day_est_cost_total,
          SUM(model_calls) OVER (
            PARTITION BY snapshot_date, inference_project_id
          ) AS day_calls_total
        FROM `${var.hub_project_id}.${google_bigquery_dataset.factory_analytics[0].dataset_id}.unit_economics_work_items`
        WHERE inference_project_id IS NOT NULL
      ),
      daily_billing AS (
        SELECT
          DATE(usage_start_time) AS usage_date,
          project.id AS inference_project_id,
          ANY_VALUE(currency) AS billing_currency,
          SUM(cost) + SUM(IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) AS c), 0)) AS daily_invoiced_vertex_ccy,
          SUM(SAFE_DIVIDE(cost + IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) AS c), 0), NULLIF(currency_conversion_rate, 0))) AS daily_invoiced_vertex_usd
        FROM `${local.bigquery_billing_fqn_clean}`
        WHERE usage_start_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 400 DAY)
          AND project.id IN (
            SELECT DISTINCT inference_project_id
            FROM `${var.hub_project_id}.${google_bigquery_dataset.factory_analytics[0].dataset_id}.unit_economics_work_items`
            WHERE inference_project_id IS NOT NULL
          )
          AND (
            LOWER(service.description) LIKE '%vertex ai%'
            OR service.id = 'C7E2-9256-1C43'
            OR LOWER(service.description) LIKE '%anthropic%'
            OR LOWER(sku.description) LIKE '%claude%'
          )
        GROUP BY usage_date, inference_project_id
      )
      SELECT
        u.snapshot_date,
        u.hub_project_id,
        u.inference_project_id,
        u.repo_slug,
        u.pack,
        u.record_type,
        u.work_item,
        u.pr_numbers,
        u.estimated_cost_usd,
        CASE
          WHEN u.day_est_cost_total > 0 THEN 'estimated_cost_share'
          ELSE 'model_calls_share'
        END AS allocation_basis,
        CASE
          WHEN u.day_est_cost_total > 0 THEN SAFE_DIVIDE(CAST(COALESCE(u.estimated_cost_usd, NUMERIC '0') AS FLOAT64), CAST(u.day_est_cost_total AS FLOAT64))
          ELSE SAFE_DIVIDE(CAST(u.model_calls AS FLOAT64), CAST(u.day_calls_total AS FLOAT64))
        END AS allocation_share,
        b.billing_currency,
        b.daily_invoiced_vertex_ccy,
        b.daily_invoiced_vertex_usd,
        ROUND(
          b.daily_invoiced_vertex_usd * CASE
            WHEN u.day_est_cost_total > 0 THEN SAFE_DIVIDE(CAST(COALESCE(u.estimated_cost_usd, NUMERIC '0') AS FLOAT64), CAST(u.day_est_cost_total AS FLOAT64))
            ELSE SAFE_DIVIDE(CAST(u.model_calls AS FLOAT64), CAST(u.day_calls_total AS FLOAT64))
          END,
          6
        ) AS reconciled_invoiced_usd
      FROM daily_ue u
      INNER JOIN daily_billing b
        ON u.snapshot_date = b.usage_date
       AND u.inference_project_id = b.inference_project_id
    SQL
  }

  depends_on = [
    google_bigquery_table.unit_economics_work_items,
  ]
}

# Optional Authorized View binding on customer Cloud Billing Export dataset so POs never need raw billing table access (H3).
resource "google_bigquery_dataset_access" "billing_reconciled_authorized_view" {
  count = local.bigquery_billing_view_enabled && var.enable_billing_export_authorized_view ? 1 : 0

  project    = local.bigquery_billing_parts[0]
  dataset_id = local.bigquery_billing_parts[1]

  view {
    project_id = var.hub_project_id
    dataset_id = google_bigquery_dataset.factory_analytics[0].dataset_id
    table_id   = google_bigquery_table.v_billing_reconciled_pr_cost[0].table_id
  }
}
