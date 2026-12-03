# ADR-018: External Delta Watcher and Least-Privilege Hub RBAC

- **Status:** Accepted
- **Date:** 2026-11-28
- **Invariants:** [INV-19](../INVARIANTS.md#inv-19-external-delta-watcher-least-privilege-and-anti-echo)

## Context

Enterprise Scion Hubs deployed inside private VPCs behind Identity-Aware Proxy (IAP) cannot receive direct public GitHub webhooks.
Operators previously had to ping the Coordinator manually in Scion Web Chat whenever a new issue or review comment arrived.
Polling GitHub from an LLM agent wastes inference tokens.
Exposing an ingress path from untrusted GitHub issue text to an autonomous Coordinator also introduces prompt-injection, echo-loop, and privilege-escalation risks.

## Decision

1. **Deploy a Private Cloud Run External Delta Watcher on Lite Single-VM Hubs only:**
   - Stage 01 (`deploy/01-landing-zone/delta_watcher.tf`) provisions two dedicated Service Accounts: `delta-watcher` (runtime identity) and `dw-invoker` (Cloud Scheduler invoker), plus a dedicated GCS cursor bucket and Secret Manager GitHub token secret.
   - Stage 02 (`deploy/02-factory-runtime/lite-vm/delta_watcher.tf`) deploys Cloud Run with `INGRESS_TRAFFIC_INTERNAL_ONLY`, Direct VPC Egress to the Hub VPC, a digest-pinned `@sha256:` container image (`scripts/delta-watcher/Dockerfile`), and Cloud Scheduler polling.
   - The External Delta Watcher is supported on the Lite Single-VM runtime topology only. It is unsupported on `ha-gke`.
2. **Restrict Hub authorization to a 2-permission custom RBAC role:**
   - `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` creates the Hub-side custom RBAC role `delta-watcher-messenger` with strictly two permissions: `agent.message` and `agent.read`.
   - `delta-watcher` authenticates to the Hub using its GCP Service Account OIDC bearer token and holds zero `agent.create`, `secret`, or `template` permissions.
3. **Enforce atomic cursor locking, explicit opt-in, sanitization, and active-slot preservation:**
   - `scripts/delta-watcher/state_store.py` writes cursor state to GCS using `ifGenerationMatch` optimistic concurrency so overlapping ticks never emit duplicate wakes.
   - `scripts/delta-watcher/intake_filter.py` dispatches new issues only when the issue carries the `factory:ready` label and does not carry `factory:hold`.
   - `scripts/delta-watcher/intake_filter.py` strips HTML comments and invisible Unicode control characters from untrusted titles and comment bodies before forwarding messages or saving cursor entries.
   - Any comment containing the `<!-- scion-factory -->` marker is ignored to prevent self-triggering echo loops.
   - If an operator removes `factory:ready` from an already-dispatched open issue (`H2`), `scripts/delta-watcher/adapters/github.py` preserves that active slot via `get_open_items_by_numbers` so follow-up human comments still reach the Coordinator.

## Consequences

- GitHub issues and human replies wake the Coordinator inside a private VPC at zero LLM token cost while idle.
- A compromised `delta-watcher` container cannot spawn agents, read Hub secrets, modify templates, or mutate Sandbox projects.
- Hidden HTML prompt injections and echo loops are blocked deterministically before reaching the Coordinator inbox.

## Enforcement

- `deploy/01-landing-zone/delta_watcher.tf`
- `deploy/02-factory-runtime/lite-vm/delta_watcher.tf`
- `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`
- `scripts/delta-watcher/watcher.py`
- `scripts/delta-watcher/intake_filter.py`
- `scripts/delta-watcher/state_store.py`
- `scripts/delta-watcher/hub_notifier.py`
- `tests/delta_watcher/test_delta_watcher_core.py`
- `tests/stage03_bootstrap/test_bootstrap_and_reconcile.py`
- `tests/delta_watcher/test_delta_watcher_hardening.py`
