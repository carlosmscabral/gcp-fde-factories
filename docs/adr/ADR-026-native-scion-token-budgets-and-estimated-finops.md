# ADR-026: Native Scion Token Budgets, Active Rate-Card Parity, and Estimated-Only Per-PR FinOps

- **Status:** Accepted (consolidates tokenomics from former ADR-021, per-PR cost estimation from ADR-023, and deferred roadmap note from ADR-024)
- **Date:** 2026-12-04
- **Invariants:** [INV-18](../INVARIANTS.md#inv-18-zero-silent-403-runtime-audit-and-predefined-observability-iam), [INV-25](../INVARIANTS.md#inv-25-declarative-scion-native-token-budgets-rate-card-parity-and-estimated-only-finops)

## Context

Cloud Billing Budget Pub/Sub alerts lag actual Vertex AI spend by hours, take no automated stop action, and clash with Domain Restricted Sharing (`constraints/iam.allowedPolicyMemberDomains`).
Meanwhile, pinned Scion `v0.4.0` natively ships real-time project-scoped token budgets (`tokenomics.token_budgets`) and canonical Track 1 usage ledgers (`scion usage --by agent,model --json` plus `scion --format json list --deleted`).
Operators need real-time declarative token caps, zero-token per-PR estimated cost visibility in Git, and honest pricing disclosures without maintaining custom Cloud Billing IAM revokers or an active BigQuery data warehouse during pilots.

## Decision

1. **Declare and reconcile native Scion project token budgets (`limits.token_budgets`):**
   - `schemas/factory.schema.json` supports optional `limits.token_budgets` (`project_daily_tokens`, `project_monthly_tokens`, `action: pause_new|suspend_and_pause|notify_only`, `unmeasured_harness_policy: allow|deny`, where `0` or `null` means unlimited).
   - Repo scaffolds default to `action: notify_only`. `/grill-me` suggests preset-scaled defaults (`25M/day` and `300M/month` for `lean`, `50M/day` and `600M/month` for `full`), preserves custom or unlimited Day-2 values, and discloses the `00:00 UTC` (`21:00 BRT`) reset schedule.
   - Stage 03 (`deploy/03-hub-bootstrap/lib/hub_token_budgets.sh`) reconciles system-seeded `llm_tokens_per_project_day`, `llm_tokens_per_project_month`, and `usageUnmeasuredPolicy` idempotently onto the target project UUID on dedicated and shared Hubs with `If-Match` retry on HTTP `412`/`428`, `/usage/budgets` readback, and fail-closed `INV-18` HTTP `403` diagnostics (overridable with `--allow-missing-project-limits`).
   - `fde-factory doctor --mode post-hub` (`scripts/lib/doctor.py`) verifies `tokenomics.usage_ledger` and `tokenomics.token_budgets` readiness.
2. **Keep Stage 01 FinOps lean with zero Cloud Billing Budget Pub/Sub alerts:**
   - Stage 01 (`deploy/01-landing-zone/finops.tf`) provisions only the `sandbox_staging` GCS bucket, CMEK binding, and lifecycle rules, with Terraform `removed { lifecycle { destroy = false } }` blocks for clean upgrade handover of retired billing budgets and alert topics.
   - Stage 01 never deploys custom billing-triggered IAM revocation services or Pub/Sub billing alert topics, keeping `constraints/iam.allowedPolicyMemberDomains` compatible by design.
3. **Provide zero-token per-PR estimated cost summaries with L0 rate-card parity:**
   - `core-gcp-fde/data/model-pricing.yaml` maintains verified public Vertex AI Global list prices for every active model pinned in root `compat.yaml` plus auxiliary harness models (`claude-haiku-4-5`, `Q06-F1`), enforced by an L0 parity test in `tests/kaizen/test_kaizen_unit_economics.py`.
   - `scripts/lib/pr_cost_estimate.py` consolidates rate-card matching (exact keys, aliases, effort-tier suffixes `-low`/`-medium`/`-high`, and version/date suffixes while rejecting unrelated SKU siblings like `-lite` or `-image`), deterministic `agent_id` join against `scion list --deleted` (`server.hub.soft_delete_retention 168h`), honest `null` preservation for `calls_only` or unpriced models (such as legacy pre-`v0.5.0` Antigravity `agy >= 1.5.20`, formerly tracked as `WK-008` and retired in `v0.13.0` via native OTLP telemetry), and Markdown PR comment rendering carrying `<!-- scion-factory -->` (`INV-19`).
   - `core-gcp-fde/scripts/pr_unit_economics.py` and `core-gcp-fde/scripts/kaizen_collect.py` stamp every USD estimate with `pricing_basis: "public_list_estimate_not_invoice"`. Work-item anchoring (`--label work_item=`/`work_phase=`, formerly `INV-22`) is documented as an optional recommended convention for per-PR attribution and never blocks Verdicts or pull requests.

## Deferred Roadmap: BigQuery Analytical Plane (`ADR-024`)

Wave 1A deferred the optional Stage 01 BigQuery analytical warehouse (`ADR-024`, `INV-23`) to the future roadmap and removed all BigQuery Terraform resources, `bigquery_writer` SA, `factoryAnalyticsWriter` custom role, and exporters from the active catalog.
Git JSON artifacts (`.factory/kaizen/` snapshots and proposals) plus per-PR estimated cost Markdown comments remain the single System of Record.
If future multi-factory scale justifies reintroducing a BigQuery analytical plane, the implementation must keep five guardrails: opt-in Stage 01 toggle (`enable_bigquery_analytics = false`), additive IAM with a dedicated no-delete `bigquery_writer` SA never registered on Scion Hub, Zero-PII date-partitioned core tables with estimated-only views, free batch loads plus partition-bounded idempotent `MERGE` (zero paid streaming `insertAll`), and full `prereqs`/`doctor` parity.

## Amendment (`v0.13.0`): Project-Scoped Native Agent Quotas

Stage 03 `apply` also reconciles `limits.max_agents_per_project` and `limits.max_never_suspend_agents_per_project` onto the target project UUID through `reconcile_project_agent_quotas` (`deploy/03-hub-bootstrap/lib/hub_token_budgets.sh`).

- **No `tokenAction` field:** Scion `v0.5.0` returns HTTP 400 when agent quota entitlements include `tokenAction`. Stage 03 omits `tokenAction` during creation, update, and idempotency checks.
- **Three explicit states:**
  - **Omitted:** Stage 03 leaves existing Hub entitlements unchanged and sends no API request.
  - **Explicit `null`:** Stage 03 verifies `system_default` project ownership before `DELETE /api/v1/admin/entitlements/{id}` and verifies absence afterward because `DELETE` accepts no `If-Match` header.
  - **Explicit `0`:** Stage 03 writes `value: 0` (unlimited), which overrides a lower global cap under Scion most-generous-wins evaluation.
- **Most-generous-wins direction:** Scion merges matching system-scoped and project-scoped bindings by keeping the highest value, or unlimited when any matching value is `<= 0`. A project grant can raise a Hub-wide `system_default` grant, but it cannot lower one (unlike the limit definition `defaultValue`, which applies only when no binding matches). User and group grants can also raise the cap for their subjects. When a positive project cap is defeated by a more generous system-scoped `system_default` grant, Stage 03 logs a warning and reports `AGENT QUOTAS: RECONCILED (OVERRIDDEN BY SYSTEM GRANT)` instead of `ENFORCED`, and `doctor` reports `warn` with the effective value.
- **Counting semantics:** `max_agents_per_project` counts active agents, including the coordinator and `kaizen-analyst`. `max_never_suspend_agents_per_project` counts rows with `suspend_policy='never' AND deleted_at IS NULL`, including stopped agents. Overflow returns `ErrQuotaExceeded` without queueing. Operators configure `max_agents_per_broker` in broker settings, not as a project entitlement.
- **Legacy clamp cleanup:** Stage 03 permanently removes legacy `defaultMax*` project clamps unless `--preserve-project-limit-clamps` is passed, matching the permanent upstream precedence `request > project > template > hub` (`GoogleCloudPlatform/scion#7421`). `fde-factory doctor --mode post-hub` reports `post_hub_agent_quotas` status.

## Consequences

- Teams enforce real-time token caps declaratively in Git without leaving `gcp-fde-factories` and without DRS Org Policy friction.
- Any future model bump in `compat.yaml` fails CI at L0 until `core-gcp-fde/data/model-pricing.yaml` updates its public rate entry.
- Active pilots carry zero BigQuery APIs, zero Billing Budget Pub/Sub topics, and zero extra warehouse SAs while preserving honest per-PR estimated cost visibility.

## Enforcement

- `core-gcp-fde/data/model-pricing.yaml`
- `core-gcp-fde/scripts/pr_unit_economics.py`
- `scripts/lib/pr_cost_estimate.py`
- `scripts/lib/kaizen_usage.py`
- `scripts/lib/doctor.py`
- `schemas/factory.schema.json`
- `deploy/03-hub-bootstrap/lib/hub_project_parser.py`
- `deploy/03-hub-bootstrap/lib/hub_token_budgets.sh`
- `deploy/03-hub-bootstrap/lib/hub_reconcile.sh`
- `deploy/01-landing-zone/finops.tf`
- `tests/kaizen/test_kaizen_unit_economics.py`
- `tests/onboarding/test_factory_yaml_and_grill.py`
- `tests/stage03_bootstrap/test_token_budgets_reconcile.py`
- `tests/stage01_terraform/test_finops_and_scheduled_janitor.py`
