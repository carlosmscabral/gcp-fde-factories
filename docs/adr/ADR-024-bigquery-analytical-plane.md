# ADR-024: Opt-In BigQuery Analytical Plane for Longitudinal Tokenomics, Evals/Test Analytics, and Multi-Factory Governance

- **Status:** Deferred (Roadmap — Wave 1A Simplification)
- **Date:** 2026-12-03 (Deferred: 2026-12-04)
- **Invariants:** [INV-02](../INVARIANTS.md#inv-02-additive-iam-and-explicit-stage-contracts), [INV-03](../INVARIANTS.md#inv-03-zero-pii-custom-roles-without-wildcards), [INV-04](../INVARIANTS.md#inv-04-split-sa-separation-and-janitor-exclusion), [INV-11](../INVARIANTS.md#inv-11-zero-token-kaizen-collection-and-human-gated-prs), [INV-15](../INVARIANTS.md#inv-15-public-clean-room-sanitization-and-secret-denylist), [INV-23](../INVARIANTS.md#inv-23-deferred-bigquery-analytical-plane-contract-roadmap--wave-1a)
- **Amends:** [ADR-002](ADR-002-three-stage-deployment-and-project-topologies.md), [ADR-003](ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md), [ADR-005](ADR-005-anti-forgery-verdicts-and-janitor-teardown.md), [ADR-007](ADR-007-closed-loop-zero-token-kaizen-engine.md), [ADR-023](ADR-023-work-item-anchoring-and-pr-tokenomics.md)

## Wave 1A Deferral Note

During Wave 1A simplification, the repository removed the active BigQuery Terraform resources, custom role, writer Service Account, exporter CLI, and analytical Python modules from the codebase to reduce operational, IAM, and maintenance surface.
Git JSON artifacts (`.factory/kaizen/` snapshots and proposals) plus per-PR estimated cost Markdown comments (`core-gcp-fde/scripts/pr_unit_economics.py`, `scripts/lib/pr_cost_estimate.py`) remain the active System of Record.
The architectural blueprint below stays preserved as a future roadmap reference when multi-factory fleet scale justifies a dedicated warehouse.

## Context

With [ADR-023](ADR-023-work-item-anchoring-and-pr-tokenomics.md), `gcp-fde-factories` attributes Scion Track 1 usage and model calls to individual work items (`issue-<N>`, `pr-<M>`, `wave-<W>-<K>`) inside PR comments and `.factory/kaizen/snapshots/`.
That local-first design fits single-PR engineering reviews and initial pilots.
Organizations scaling to many concurrent factories on one Hub may eventually require 12-month longitudinal dashboards comparing cost per verified PR, rework ratio, and same-commit test flakiness across repositories.

## Target Blueprint (Deferred to Roadmap)

If a future release activates a BigQuery analytical plane, it must follow five design guardrails:

1. **Opt-in Stage 01 toggle (`enable_bigquery_analytics = false`):** Gate `bigquery.googleapis.com`, core dataset `factory_analytics` (default location equal to `region`, 365-day partition expiration, 168-hour time travel, optional CMEK), and a 1-hour-TTL staging dataset behind an opt-in Stage 01 toggle.
2. **Additive IAM and Split-SA writer boundaries:** Bind dataset and table IAM strictly via additive member resources. Provision a dedicated `<prefix>-bq-writer` Service Account (never registered on Scion Hub) with an explicit 3-permission no-delete custom role (`bigquery.tables.get`, `tables.getData`, `tables.updateData`) on core tables, impersonated only by GitHub Actions WIF or human operator principals. Autonomous agent SAs hold zero BigQuery write rights.
3. **Partitioned core tables and estimated-only views:** Store Zero-PII work-item cost estimates, PR Verdicts, test/eval cases, and Kaizen proposal lifecycles in four date-partitioned tables feeding read-only PO and flakiness views with explicit `public_list_estimate_not_invoice` pricing disclaimers (`INV-25`).
4. **Free batch load plus idempotent `MERGE`:** Ingest Zero-PII sanitized NDJSON through free batch load jobs into the 1-hour staging dataset followed by partition-bounded idempotent `MERGE` with `maximumBytesBilled` caps (zero paid streaming `insertAll`). Exports must degrade non-blockingly so Git JSON stays the System of Record.
5. **Zero-drift tooling parity:** Wire `fde-factory prereqs` and `fde-factory doctor` to emit BigQuery APIs, IAM, CMEK Org Policies, and Split-SA probes strictly when enabled.

## Consequences

- Active pilots and single-factory deployments carry zero BigQuery APIs, zero extra Service Accounts, zero custom warehouse roles, and zero export steps in CI workflows.
- The historical proof from `Q-03` remains preserved in git history (`v0.8.0`) if the team re-enables the warehouse on a future roadmap milestone.

## Enforcement

- `core-gcp-fde/scripts/pr_unit_economics.py`
- `scripts/lib/pr_cost_estimate.py`
- `tests/stage01_terraform/test_iam_and_boundaries.py`
