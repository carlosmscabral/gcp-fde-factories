# ADR-026: Native Scion Token Budgets, Active Model Rate-Card Parity, and Estimated-Only FinOps

- **Status:** Accepted
- **Date:** 2026-12-04
- **Invariants:** [INV-18](../INVARIANTS.md#inv-18-zero-silent-403-runtime-audit-and-predefined-observability-iam), [INV-21](../INVARIANTS.md#inv-21-upstream-first-finops-tokenomics-and-scheduled-out-of-band-janitor), [INV-22](../INVARIANTS.md#inv-22-work-item-anchoring-deterministic-agent-labels-and-per-pr-unit-economics), [INV-23](../INVARIANTS.md#inv-23-opt-in-bigquery-analytical-plane-split-sa-writer-zero-pii-and-idempotent-merge), [INV-25](../INVARIANTS.md#inv-25-declarative-scion-native-token-budgets-rate-card-parity-and-estimated-only-finops)
- **Amends:** [ADR-021](ADR-021-upstream-first-tokenomics-and-scheduled-janitor.md), [ADR-023](ADR-023-work-item-anchoring-and-pr-tokenomics.md), [ADR-024](ADR-024-bigquery-analytical-plane.md)

## Context

`gcp-fde-factories` previously paired Stage 01 Cloud Billing Budget Alerts (`70%` and `90%` Pub/Sub notifications in `deploy/01-landing-zone/finops.tf`) with an optional BigQuery billing reconciliation view (`v_billing_reconciled_pr_cost` in `deploy/01-landing-zone/bigquery_analytics.tf`).
Live deployments exposed three operational problems with that design:

1. **No real-time enforcement and high Org Policy friction:** Cloud Billing Budget Alerts lag actual spend by hours and take no automated stop action. The alert topic also required `pubsub.googleapis.com`, `billingbudgets.googleapis.com`, and `billing-budget-alert@system.gserviceaccount.com` IAM bindings that clashed with Domain Restricted Sharing (`constraints/iam.allowedPolicyMemberDomains`).
2. **Over-attribution on shared inference projects:** `v_billing_reconciled_pr_cost` allocated all daily Vertex AI spend on `inference_project_id` across factory work items. If non-Scion workloads run in the same inference project on the same day, the view attributes unrelated spend to factory PRs. Native per-principal cost attribution from Vertex AI and Gemini Agent Platform is a safer foundation for future invoiced USD reconciliation.
3. **Rate-card drift and unconfigured native Scion budgets:** `core-gcp-fde/data/model-pricing.yaml` still listed legacy models instead of the active GA models pinned in `compat.yaml`. Meanwhile, pinned Scion `v0.4.0-preview.5` (`ff5fe2d0`) already ships native project-scoped token budgets (`tokenomics.token_budgets`) with real-time enforcement, UTC window resets, and admin break-glass overrides.

Under the Upstream-First Design Gate, we inspected the pinned `scion v0.4.0-preview.5` binary.
Upstream Scion exposes `llm_tokens_per_project_day` and `llm_tokens_per_project_month` over `/api/v1/admin/limits`, `/api/v1/admin/limits/{id}/entitlements`, `/api/v1/admin/entitlements/{id}` (with `If-Match` optimistic concurrency), and `/api/v1/projects/{id}/usage/budgets`, plus `usageUnmeasuredPolicy` (`allow` or `deny`) on `scion project settings set`.
Upstream Scion `v0.4.0-preview.5` does not provide a `scion budget` CLI subcommand yet.

## Decision

1. **Declare project-scoped Scion native token budgets in `factory.yaml` and onboarding (`INV-25`):**
   - `schemas/factory.schema.json` and `schemas/hub-project.schema.json` add an optional `limits.token_budgets` object (`object` or `null`) with `project_daily_tokens` (`integer 0..1,000,000,000,000` or `null`), `project_monthly_tokens` (`integer 0..1,000,000,000,000` or `null`), `action` (`pause_new`, `suspend_and_pause`, or `notify_only`), and `unmeasured_harness_policy` (`allow` or `deny`).
   - Value `0` or `null` represents an unlimited cap. Removing the `token_budgets` block or setting `token_budgets: null` declaratively clears any previously enforced project-scoped caps back to `0` on the next Stage 03 apply when `SCION_HUB_TOKEN` is present.
   - Repository scaffolds (`packs/*/repo-scaffold/.factory/factory.yaml`) ship `action: notify_only` by default so fresh clones alert before pausing runs until the PO calibrates caps. `scripts/lib/onboard_factory_v2.py` suggests preset-scaled defaults during `/grill-me` (`25,000,000` daily and `300,000,000` monthly tokens with `action: pause_new` for `lean`, or `50,000,000` daily and `600,000,000` monthly for `full`).
   - Live qualification (`Q-05` and `Q-06`) confirmed that Scion counts `summable_tokens` (`input + output + cache_read + cache_write`) into `/usage/budgets` `consumed` (`43,564` measured identically across both endpoints in `Q-06`). A full `BM-GENERIC-01` cross-vendor PR review cycle in `Q-05` consumed `841,095` Claude summable tokens, so `25M/day` covers roughly `25` to `30` review cycles per day. Because `antigravity-vertex` (`agy 1.5.20`) emits `calls_only` (`null` tokens), keep `unmeasured_harness_policy: allow` when Gemini harnesses are active.
   - On Day-2 re-onboarding, `scripts/lib/onboard_factory_v2.py` preserves pre-ADR unlimited configs (without injecting caps), treats omitted cap keys as `0` (matching the parser), and protects custom Day-2 values against preset changes unless the PO enters explicit new values.
   - `/grill-me` (`core-gcp-fde/data/grill-questions.yaml`), `core-gcp-fde/skills/factory-onboard/SKILL.md`, `scripts/lib/onboard_tui.py`, and Blueprint Summary (`scripts/lib/onboard_summary.py`, `scripts/lib/onboard_summary_md.py`) present the preset suggestion. They allow `0` (unlimited) and show the `00:00 UTC` (`21:00 BRT`) reset schedule. They also state that all USD figures are public Vertex AI list-price estimates only and are not Cloud Billing invoices.

2. **Reconcile project-scoped token budgets idempotently and fail-closed during Stage 03 `apply`:**
   - `deploy/03-hub-bootstrap/lib/hub_project_parser.py` normalizes `limits.token_budgets` for both Wave 2 `factory.yaml` and legacy v1 `hub-project.yaml`, rejecting booleans, floats, and out-of-range values.
   - `deploy/03-hub-bootstrap/lib/hub_token_budgets.sh` reconciles `usageUnmeasuredPolicy` via `scion project settings set` (`project:update` scope) and reconciles the system-seeded `llm_tokens_per_project_day` and `llm_tokens_per_project_month` entitlements via `hub_api_request` using `subjectType: "system_default"` and `scopeType: "project"` scoped strictly to the target project UUID.
   - Stage 03 never creates reserved `llm_tokens_per_project_*` limit definitions client-side so it cannot race or shadow Hub system seeding. Instead, it polls `GET /api/v1/admin/limits` briefly after enabling `tokenomics.token_budgets`.
   - Reconciliation runs on both dedicated (`existing_hub: false`) and shared (`existing_hub: true`) Hubs without mutating sibling factories.
   - Updates validate Hub-returned IDs and RFC3339 `updatedAt` timestamps, send `If-Match: "<updatedAt>"`, and retry once on HTTP `412` or `428` (re-creating via `POST` if the entitlement disappeared concurrently).
   - Reconciliation fails closed (`exit 1`) whenever active caps (`> 0`), `unmeasured_harness_policy: deny`, or clearing a stale positive cap cannot be enforced (including unset `SCION_HUB_TOKEN`, HTTP `403` missing `quota:read`/`quota:create`/`quota:update`, or missing seeded definitions), unless the operator explicitly passes `--allow-missing-project-limits` (`INV-18`).
   - After reconciliation, Stage 03 reads back `GET /api/v1/projects/{id}/usage/budgets` and prints active states, reset timestamps, and a `TOKEN BUDGETS: ENFORCED|UNLIMITED|UNMANAGED|NOT ENFORCED (override)` banner.
   - `fde-factory doctor --mode post-hub --hub <HUB_URL>` verifies `tokenomics.usage_ledger` and `tokenomics.token_budgets` experiments and probes `/api/v1/admin/limits` when `SCION_HUB_TOKEN` is set.
   - Day-2 operators can grant temporary break-glass capacity via `POST /api/v1/projects/{id}/usage/budgets/{budgetId}:override` or wait for automatic reset at `00:00 UTC` (`21:00 BRT` prior day).

3. **Simplify Stage 01 and BigQuery to estimated-only FinOps (`ADR-021`, `ADR-024` amendment):**
   - Stage 01 removes `google_billing_budget.inference_budget`, `google_pubsub_topic.budget_alerts`, `pubsub.googleapis.com`, `billingbudgets.googleapis.com`, `billing_account_id`, `monthly_budget_usd`, `enable_budget_pubsub_topic`, and the `budget_pubsub_topic` output.
   - `deploy/01-landing-zone/finops.tf` keeps the `sandbox_staging` GCS bucket, CMEK binding, and lifecycle rules intact.
   - Stage 01 BigQuery removes `v_billing_reconciled_pr_cost`, `billing_reconciled_authorized_view`, `billing_export_table_fqn`, `billing_export_location`, and `enable_billing_export_authorized_view`.
   - Stage 01 BigQuery retains all four date-partitioned core tables (`unit_economics_work_items`, `pr_verdicts`, `eval_and_test_cases`, `kaizen_proposals_lifecycle`) and both operational views (`v_po_weekly_summary`, `v_flaky_tests_30d`) for 12-month estimated USD and quality analytics.
   - `fde-factory prereqs` and `fde-factory doctor` remove Billing Budget and Pub/Sub Admin prerequisites and mark `constraints/iam.allowedPolicyMemberDomains` compatible by design.

4. **Refresh the Vertex AI rate card and lock L0 parity with `compat.yaml` (`INV-25`):**
   - `core-gcp-fde/data/model-pricing.yaml` lists verified public Vertex AI Global list prices for all seven active GA models pinned across `compat.yaml` (`gemini-4-hydrogen`, `gemini-4-neon`, `gemini-4-carbon`, `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-fable-5-1`) plus the active `claude-haiku-4-5` harness auxiliary model observed live in `Q-05` and `Q-06` (`Q06-F1`).
   - `scripts/lib/kaizen_pricing.py` extends suffix matching to accept effort-tier suffixes (`-low`, `-medium`, `-high`) with optional date/version suffixes while rejecting unrelated SKU siblings (`-lite`, `-image`).
   - `tests/kaizen/test_kaizen_unit_economics.py` enforces a permanent L0 parity gate checking that every model ID in root `compat.yaml` and all `packs/*/compat.yaml` files resolves through `lookup_model_rates()`.

## Upgrade Note for Existing Terraform Deployments

`deploy/01-landing-zone/finops.tf` includes Terraform `removed` blocks with `lifecycle { destroy = false }` (`required_version >= 1.7.0`) for `google_billing_budget.inference_budget` and `google_pubsub_topic.budget_alerts`.
When an existing deployment runs `terraform apply`, Terraform removes both resources from state without calling `billing.budgets.delete` and without deleting customer Finance alerts or alert topics.
If an operator uses an older Terraform state tool, run `terraform state rm 'google_billing_budget.inference_budget' 'google_pubsub_topic.budget_alerts'` before `terraform plan`.
Remove the retired variables (`billing_account_id`, `monthly_budget_usd`, `enable_budget_pubsub_topic`, `billing_export_table_fqn`, `billing_export_location`, `enable_billing_export_authorized_view`) from local `.tfvars` files before running `terraform plan`.
When `enable_bigquery_analytics = true`, Terraform destroys only the retired `v_billing_reconciled_pr_cost` SQL view while keeping all four core tables and both operational views intact.
This cleanup causes zero downtime for running Scion Hubs, agents, or BigQuery core tables.

## Consequences

- Teams gain native real-time token enforcement (`pause_new`, `suspend_and_pause`, or `notify_only`) managed declaratively in Git without leaving `gcp-fde-factories`.
- Stage 01 drops two GCP APIs, two admin roles (`Pub/Sub Admin`, `Billing Budgets Admin`), and the DRS Org Policy exception previously required by Billing Budget Pub/Sub alerts.
- USD figures stay honest across PR comments, Kaizen snapshots, Blueprint Summaries, and BigQuery views. Every view reports public Vertex AI list-price estimates only until Vertex AI and Gemini Agent Platform provide native per-principal cost attribution.
- Any future model bump in `compat.yaml` fails CI at L0 until `core-gcp-fde/data/model-pricing.yaml` updates its public rate entry.

## Enforcement

- `core-gcp-fde/data/model-pricing.yaml`
- `scripts/lib/kaizen_pricing.py`
- `schemas/factory.schema.json`
- `schemas/hub-project.schema.json`
- `core-gcp-fde/data/grill-questions.yaml`
- `core-gcp-fde/skills/factory-onboard/SKILL.md`
- `scripts/lib/onboard_factory_v2.py`
- `scripts/lib/onboard_questions.py`
- `scripts/lib/onboard_summary.py`
- `scripts/lib/onboard_summary_md.py`
- `scripts/lib/onboard_tui.py`
- `deploy/03-hub-bootstrap/lib/hub_project_parser.py`
- `deploy/03-hub-bootstrap/lib/hub_token_budgets.sh`
- `deploy/03-hub-bootstrap/lib/hub_lifecycle.sh`
- `deploy/01-landing-zone/finops.tf`
- `deploy/01-landing-zone/bigquery_analytics.tf`
- `deploy/01-landing-zone/apis.tf`
- `tests/kaizen/test_kaizen_unit_economics.py`
- `tests/onboarding/test_onboarding_tui_and_previews.py`
- `tests/stage03_bootstrap/test_token_budgets_reconcile.py`
- `tests/stage01_terraform/test_finops_and_scheduled_janitor.py`
- `tests/stage01_terraform/test_bigquery_analytics.py`
