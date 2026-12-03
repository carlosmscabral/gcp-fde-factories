# ADR-024: Opt-In BigQuery Analytical Plane for Longitudinal Tokenomics, Evals/Test Analytics, and Multi-Factory Governance

- **Status:** Accepted
- **Date:** 2026-12-03
- **Invariants:** [INV-02](../INVARIANTS.md#inv-02-additive-iam-and-explicit-stage-contracts), [INV-03](../INVARIANTS.md#inv-03-zero-pii-custom-roles-without-wildcards), [INV-04](../INVARIANTS.md#inv-04-split-sa-separation-and-janitor-exclusion), [INV-11](../INVARIANTS.md#inv-11-zero-token-kaizen-collection-and-human-gated-prs), [INV-15](../INVARIANTS.md#inv-15-public-clean-room-sanitization-and-secret-denylist), [INV-22](../INVARIANTS.md#inv-22-work-item-anchoring-deterministic-agent-labels-and-per-pr-unit-economics), [INV-23](../INVARIANTS.md#inv-23-opt-in-bigquery-analytical-plane-split-sa-writer-zero-pii-and-idempotent-merge)
- **Amends:** [ADR-002](ADR-002-three-stage-deployment-and-project-topologies.md), [ADR-003](ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md), [ADR-005](ADR-005-anti-forgery-verdicts-and-janitor-teardown.md), [ADR-007](ADR-007-closed-loop-zero-token-kaizen-engine.md), [ADR-023](ADR-023-work-item-anchoring-and-pr-tokenomics.md)

## Context

With [ADR-023](ADR-023-work-item-anchoring-and-pr-tokenomics.md), `gcp-fde-factories` attributes Scion Track 1 tokenomics and model calls to individual work items (`issue-<N>`, `pr-<M>`, `wave-<W>-<K>`) inside PR comments, `.factory/verdicts/`, and `.factory/kaizen/snapshots/`.
That local-first design fits single-PR engineering reviews, yet organizations scaling to `1 Hub -> N Factories` ([ADR-019](ADR-019-wave2-unified-factory-yaml-and-multifactory-hub.md)) face four longitudinal limits:

1. **Cross-repository Product Owner visibility:** Git JSON snapshots stay isolated per repository, so Product Owners cannot compare weekly cost per verified PR, `rework_ratio`, or first-pass Verdict rates across factories without custom scripts.
2. **Short control-plane retention:** Upstream Scion operational tables (`scion usage`, soft-deleted agent rows under `168h` retention) serve short-window control-plane needs rather than 12-month historical audits.
3. **Longitudinal test and eval analytics:** Unit tests, ADK evaluations, CES `GOLDEN` runs, and smoke suites emit point-in-time pass/fail Verdicts without same-commit flake detection or score-drift trending.
4. **Invoice reconciliation:** `unit_economics` intentionally stamps `pricing_basis: "public_list_estimate_not_invoice"` from `core-gcp-fde/data/model-pricing.yaml`. Enterprise FinOps teams need an optional SQL join against Cloud Billing BigQuery Export on `inference_project_id` to allocate actual net invoiced Vertex AI spend back to each `work_item`.

Under the Upstream-First Design Gate, we inspected pinned Scion `v0.4.0-preview.5` (`compat.yaml`).
Upstream Scion provides native `scion usage --by agent,model --json`, `168h` soft-deleted metadata retention, and Cloud Monitoring/Logging telemetry export.
Upstream Scion does not provide a multi-repository BigQuery analytical warehouse, eval/test flakiness history, Kaizen proposal lifecycle tables, or Cloud Billing Export reconciliation views.

## Decision

1. **Gate all BigQuery infrastructure behind an opt-in Stage 01 toggle (`enable_bigquery_analytics = false`):**
   - `deploy/01-landing-zone/bigquery_analytics.tf` provisions all BigQuery resources strictly when `var.enable_bigquery_analytics` is `true`.
   - `deploy/01-landing-zone/apis.tf` enables `bigquery.googleapis.com` in `hub_project_id` only when `var.enable_bigquery_analytics` is `true`.
   - `var.bigquery_location` defaults to `var.region` when empty so regional deployments satisfy `constraints/gcp.resourceLocations` by default.
   - `var.bigquery_kms_key_name` attaches optional CMEK via `google_bigquery_default_service_account`, `roles/cloudkms.cryptoKeyEncrypterDecrypter`, and a location precondition validating that the KMS key region matches `bigquery_location`.
   - `var.bigquery_partition_expiration_days` defaults to `365` (`0` disables expiration), core dataset time travel uses `max_time_travel_hours = "168"` (7-day recovery window), and `var.bigquery_force_destroy` defaults to `false`. Views set `deletion_protection = false` because views store no data, while physical tables require a two-step opt-out (`bigquery_force_destroy = true`, apply, then disable) to prevent accidental history loss.
   - `deploy/01-landing-zone/outputs.tf` exposes a `bigquery_analytics` object (`enabled`, `project_id`, `dataset_id`, `staging_dataset_id`, `location`, `writer_sa_email`).

2. **Enforce additive IAM, no-delete table Custom Role, isolated staging dataset, and Split-SA writer boundaries (`INV-02`, `INV-03`, `INV-04`, `INV-23`):**
   - `deploy/01-landing-zone/bigquery_analytics.tf` binds IAM exclusively through additive `google_bigquery_dataset_iam_member` and `google_bigquery_table_iam_member` resources and never defines authoritative `access` blocks on `google_bigquery_dataset`.
   - A dedicated `analytics_writer` Service Account in `hub_project_id` uses account ID `${var.name_prefix}-bq-writer` so the ID stays under the 30-character Google Cloud Service Account limit for every valid 4-to-14-character `name_prefix`.
   - Instead of dataset-wide `roles/bigquery.dataEditor`, Stage 01 creates an explicit 3-permission Custom Role `factoryAnalyticsWriter` (`bigquery.tables.get`, `bigquery.tables.getData`, `bigquery.tables.updateData` — zero `tables.delete` and zero `tables.update`) bound via `google_bigquery_table_iam_member` on the four core tables, plus `roles/bigquery.metadataViewer` on the core dataset.
   - Temporary batch load staging tables live exclusively in a separate `${var.bigquery_dataset_id}_staging` dataset with `default_table_expiration_ms = 3600000` (1-hour server-side TTL), where `analytics_writer` holds `roles/bigquery.dataEditor`.
   - Only GitHub Actions WIF (when `enable_sandbox_project` and `enable_github_wif` are `true`, optionally pinned to default-branch `job_workflow_ref` values via `var.bigquery_wif_workflow_refs`) and human operators (`var.analytics_writer_operator_members`, validated strictly as `user:`/`group:` principals) can impersonate `analytics_writer`. Consequently, `kaizen_collect.py --export-bq` is an operator-side or CI workflow operation and is never executed under autonomous agent SAs.
   - If operators set `var.bigquery_wif_workflow_refs`, PR-time Verdict Gate exports stop, because `pull_request` runs carry `refs/pull/<N>/merge`. The gate then shows the non-blocking export warning. In that case, operators run the export from a default-branch `push` or `workflow_run` workflow.
   - Autonomous agent Service Accounts (`worker`, `coordinator`, `sandbox_deployer`, `sandbox_evaluator`, `sandbox_janitor`, `adk_runtime`, `delta_watcher`, `kaizen_viewer`) and `scion_hub` hold zero BigQuery write permissions and zero impersonation rights on `analytics_writer`.
   - When `enable_kaizen_gcp_obs` is `true`, `kaizen_viewer` receives read-only `roles/bigquery.dataViewer` on the core dataset plus `roles/bigquery.jobUser` and `roles/serviceusage.serviceUsageConsumer` on `hub_project_id` (`INV-18`). In a shared `1 Hub -> N Factories` deployment, this intentionally grants cross-factory read visibility across Zero-PII analytical metrics so Kaizen compares patterns across repositories. Customers requiring strict per-repository read isolation can replace dataset-wide `dataViewer` with per-repo Authorized Views filtered by `repo_slug`.
   - `var.analytics_viewer_members` receive `roles/bigquery.jobUser` on `hub_project_id` and `roles/bigquery.dataViewer` on the core dataset for zero-frontend consumption via Looker Studio, Connected Sheets, or BigQuery Conversational Analytics.
   - To prevent runaway on-demand scans by `jobUser` holders, `scripts/lib/bq_sink.py` sets explicit `maximumBytesBilled` caps on every MERGE job. Operators can also set `var.bigquery_query_quota_mib_per_user_per_day` and `var.bigquery_query_quota_mib_per_project_per_day`, which create server-side `google_service_usage_consumer_quota_override` caps on `hub_project_id`.

3. **Provision four date-partitioned core tables and three canonical SQL views:**
   - `unit_economics_work_items` (`PARTITION BY snapshot_date`, `CLUSTER BY repo_slug, pack, work_item`, idempotent `MERGE` key `(snapshot_date, hub_project_id, repo_slug, record_type, COALESCE(work_item, '__unattributed__'))`, storing BRT-aligned `snapshot_date` and explicit `window_label` such as `1d` or `7d` so analysts never double-sum rolling windows).
   - `pr_verdicts` (`PARTITION BY DATE(created_at_utc)`, `CLUSTER BY repo_slug, pack, verdict`, idempotent `MERGE` key `(repo_slug, pr_number, commit_sha)`).
   - `eval_and_test_cases` (`PARTITION BY DATE(executed_at_utc)`, `CLUSTER BY repo_slug, pack, suite_name, case_id`, idempotent `MERGE` key `(repo_slug, pr_number, commit_sha, gate_layer, test_kind, suite_name, case_id, run_attempt)` so same-commit CI reruns are preserved independently).
   - `kaizen_proposals_lifecycle` (`PARTITION BY DATE(proposed_at_utc)`, `CLUSTER BY repo_slug, status, target_metric`, idempotent `MERGE` key `(repo_slug, proposal_id)`, maintaining latest proposal state while preserving the first `verified_at_utc` via `COALESCE(T.verified_at_utc, S.verified_at_utc)`).
   - `v_po_weekly_summary` aggregates deduplicated weekly verified PR counts (`verified_prs`, aliased as `merged_prs` for compatibility), first-pass rates, median and P90 `review_rounds`, rework ratios, token totals, model calls, public-list USD estimates, and unattributed overhead share per `(week_start, repo_slug, pack)`.
   - `v_flaky_tests_30d` aggregates rolling 30-day run counts, pass rates, same-commit rerun pass/fail flips (`same_commit_flips`, proving true nondeterministic flakiness rather than code fixes), sequential `flip_count`, P95 durations, and 30-day `avg_judge_score` deltas against the prior 30-day window.
   - `v_billing_reconciled_pr_cost` (provisioned only when `var.billing_export_table_fqn != ""`, with location validation via `var.billing_export_location` and optional Authorized View wiring via `var.enable_billing_export_authorized_view = true`) joins 400-day partition-bounded Cloud Billing Export Vertex AI and Model Garden partner rows on `inference_project_id`, reports `billing_currency` alongside USD conversion via `currency_conversion_rate`, and allocates net invoiced spend across both `work_item` and `unattributed_overhead` rows.

4. **Ingest Zero-PII metrics with stdlib batch load jobs plus idempotent `MERGE` (`INV-01`, `INV-15`):**
   - `scripts/lib/bq_pii.py` and `scripts/lib/bq_schema.py` enforce per-column allowlist regexes, value enums, parameter-bracket hashing before truncation, Brazilian CPF (mod-11)/CNPJ/phone and secret detection, and per-row quarantine (`rows_rejected`) so one malformed test case never aborts an entire PR export.
   - `scripts/lib/bq_eval_parsers.py` and `scripts/lib/bq_normalizers.py` normalize Kaizen snapshots, Verdicts, Kaizen proposal lifecycles, JUnit XML (XXE-hardened with pre-read size cap), pytest JSON, ADK eval reports, and CES `evaluationRuns` JSON into sanitized table rows.
   - `scripts/lib/bq_sink.py` uses Python stdlib `urllib` against BigQuery REST API v2 to run free `NEWLINE_DELIMITED_JSON` batch load jobs into `${dataset_id}_staging`, execute partition-bounded idempotent `MERGE` SQL with `maximumBytesBilled` and 429/5xx/concurrent-update retries, and delete staging tables in a `finally` block. It never calls paid `tabledata.insertAll` streaming inserts.
   - `core-gcp-fde/scripts/bq_export.py` delegates to `scripts/lib/bq_hooks.py`, and `core-gcp-fde/scripts/kaizen_collect.py` plus `scripts/verify-verdict.py` lazy-import `bq_hooks` only when `--export-bq` is requested.
   - Git JSON artifacts remain the system of record. Verdict Gate workflows run BigQuery export under `timeout-minutes: 5` and `continue-on-error: true`, while emitting visible `::warning title=BigQuery export::` annotations and `$GITHUB_STEP_SUMMARY` lines on failure (`INV-18`).

5. **Maintain zero-drift parity across `prereqs`, `doctor`, Org Policies, and documentation:**
   - `scripts/lib/prereqs_bq.py`, `scripts/lib/prereqs_generator.py`, `scripts/lib/prereqs_tfvars.py`, `scripts/lib/prereqs_renderer.py`, `scripts/lib/gcp_org_policies.py`, `scripts/lib/doctor_bq.py`, `scripts/lib/doctor_gcp.py`, `scripts/lib/doctor_probes.py`, and `scripts/lib/doctor_delta.py` emit BigQuery APIs, `analytics_writer`, `factoryAnalyticsWriter`, CMEK Org Policies (gated when CMEK is active), VPC-SC notes, and exhaustive dataset/project Split-SA health probes strictly when BigQuery analytics is enabled.

## Consequences

- Multi-factory Product Owners and FinOps teams gain 12-month longitudinal visibility across all repositories using native Google Cloud BI tools with zero custom frontend maintenance.
- Fast pilots, `no-sandbox` topologies, and strict Org Policy environments retain zero BigQuery overhead when `enable_bigquery_analytics` stays `false`.
- Batch load into an isolated TTL staging dataset plus table-level no-delete `factoryAnalyticsWriter` MERGE prevents accidental or malicious table drops while keeping idle storage and query spend within the BigQuery free tier.
- Because GitHub WIF currently lives inside `sandbox_project_id` (`enable_sandbox_project = true`), `no-sandbox` deployments export to BigQuery via `analytics_writer_operator_members` impersonation or self-hosted CI runners.

## Enforcement

- `deploy/01-landing-zone/bigquery_analytics.tf`
- `deploy/01-landing-zone/variables.tf`
- `deploy/01-landing-zone/apis.tf`
- `deploy/01-landing-zone/iam_kaizen_wif.tf`
- `deploy/01-landing-zone/outputs.tf`
- `scripts/lib/bq_pii.py`
- `scripts/lib/bq_schema.py`
- `scripts/lib/bq_eval_parsers.py`
- `scripts/lib/bq_normalizers.py`
- `scripts/lib/bq_sink.py`
- `scripts/lib/bq_hooks.py`
- `core-gcp-fde/scripts/bq_export.py`
- `core-gcp-fde/scripts/kaizen_collect.py`
- `scripts/verify-verdict.py`
- `scripts/lib/prereqs_bq.py`
- `scripts/lib/prereqs_generator.py`
- `scripts/lib/prereqs_tfvars.py`
- `scripts/lib/prereqs_renderer.py`
- `scripts/lib/gcp_org_policies.py`
- `scripts/lib/doctor_bq.py`
- `scripts/lib/doctor_gcp.py`
- `scripts/lib/doctor_probes.py`
- `scripts/lib/doctor_delta.py`
- `tests/analytics/test_bq_sink_and_normalizers.py`
- `tests/stage01_terraform/test_bigquery_analytics.py`
