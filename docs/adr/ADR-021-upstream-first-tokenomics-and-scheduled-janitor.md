# ADR-021: Upstream-First Tokenomics and Scheduled Out-of-Band Sandbox Janitor

- **Status:** Accepted
- **Date:** 2026-12-01
- **Invariants:** [INV-04](../INVARIANTS.md#inv-04-split-sa-separation-and-janitor-exclusion), [INV-06](../INVARIANTS.md#inv-06-digest-pinned-runtime-and-harness-images), [INV-08](../INVARIANTS.md#inv-08-ephemeral-ci-naming-and-janitor-teardown), [INV-21](../INVARIANTS.md#inv-21-upstream-first-finops-tokenomics-and-scheduled-out-of-band-janitor)
- **Amends:** [ADR-001](ADR-001-four-layer-architecture-and-vendoring.md), [ADR-005](ADR-005-anti-forgery-verdicts-and-janitor-teardown.md), [ADR-007](ADR-007-closed-loop-zero-token-kaizen-engine.md)

## Context

Autonomous software factories need two independent cost controls.
First, the control plane must bound LLM runtime duration, model calls, and token usage in real time.
Second, the Sandbox project must remove orphaned `[CI]` apps and Cloud Run services when CI workflows terminate before teardown completes.

Google Cloud Billing Budgets report spend with 15 to 60 minutes of delay.
A custom Cloud Run subscriber that revokes Vertex AI IAM permissions after a billing alert cannot stop a runaway agent loop in real time.
Such revocation also risks interrupting unrelated workloads or stalling active recovery runs.

In parallel, Scion `v0.4.0-preview.5` introduces native Track 1 token telemetry via `tokenomics.usage_ledger` (`scion usage --json`), forward-compatible budget controls, and deterministic per-agent limits (`default_max_duration`, `default_max_turns`, `default_max_model_calls`).
Under `ADR-001`, this repository avoids duplicating controls that Scion provides natively.

## Decision

1. **Delegate real-time run and token controls to Scion upstream:**
   - Stage 01 `deploy/01-landing-zone/finops.tf` remains scoped strictly to CFO USD billing alerts (70% and 90% thresholds with optional Pub/Sub notifications) and Vertex AI TPM quotas.
   - This repository does not ship a custom billing-driven IAM revocation service.
   - Stage 03 `deploy/03-hub-bootstrap/lib/hub_lifecycle.sh` applies native Scion limits and enables `tokenomics.usage_ledger` when supported by the Hub version.
2. **Collect native Track 1 tokenomics in the 0-token Kaizen collector (`scripts/lib/kaizen_usage.py`):**
   - `core-gcp-fde/scripts/kaizen_collect.py` runs `scion usage --since 7d --by model --json` against the configured Hub.
   - The collector stores the parsed payload under `hub_metrics.tokenomics_usage` in the snapshot validated by `schemas/kaizen-snapshot.schema.json`.
   - If `scion` is unavailable or `tokenomics.usage_ledger` is disabled on the Hub, the collector records `null` cleanly without failing the snapshot.
3. **Ship an opt-in Scheduled Out-of-Band Sandbox Janitor (`enable_scheduled_janitor = false`):**
   - Stage 01 `deploy/01-landing-zone/scheduled_janitor.tf` enables `cloudscheduler.googleapis.com` and `run.googleapis.com` in `sandbox_project_id` when both `enable_scheduled_janitor` and `enable_sandbox_project` are `true`.
   - Stage 01 provisions a least-privilege `sandbox_janitor_invoker` Service Account and grants `roles/iam.serviceAccountTokenCreator` on it to the Sandbox Cloud Scheduler service agent.
   - Stage 02 `deploy/02-factory-runtime/lite-vm/scheduled_janitor.tf` deploys a Cloud Run v2 Job running a digest-pinned `@sha256:` pack runtime image (`INV-06`) as `sandbox_janitor`, triggered hourly by Cloud Scheduler via OAuth2.
   - `sandbox_janitor` remains excluded from Scion Hub registration and never receives Coordinator `actAs` grants (`INV-04`).
   - All three pack Janitor scripts (`packs/gecx/scripts/sandbox_janitor.py`, `packs/adk/scripts/sandbox_janitor.py`, `packs/generic/scripts/sandbox_janitor.py`) fall back to the GCE Metadata Server ADC token when `--use-metadata-token` or `CLOUD_RUN_JOB` is set and no environment token is provided.

## Consequences

- Real-time LLM cost bounds follow Scion upstream without custom billing-revocation drift.
- Kaizen operators see native per-model token usage directly inside zero-token daily snapshots.
- Orphaned `[CI]` Sandbox resources are removed within the configured TTL (4 hours by default) plus one hourly sweep interval even when GitHub Actions runners crash before `if: always()` runs.
- Existing deployments keep `enable_scheduled_janitor = false` by default with zero breaking Terraform diffs.

## Enforcement

- `scripts/lib/kaizen_usage.py`
- `scripts/lib/kaizen_collector.py`
- `schemas/kaizen-snapshot.schema.json`
- `deploy/01-landing-zone/finops.tf`
- `deploy/01-landing-zone/scheduled_janitor.tf`
- `deploy/02-factory-runtime/lite-vm/scheduled_janitor.tf`
- `packs/gecx/scripts/sandbox_janitor.py`
- `packs/adk/scripts/sandbox_janitor.py`
- `packs/generic/scripts/sandbox_janitor.py`
- `tests/stage01_terraform/test_finops_and_scheduled_janitor.py`
