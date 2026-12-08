# ADR-018: External Delta Watcher and Least-Privilege Hub RBAC

- **Status:** Accepted
- **Date:** 2026-11-28 (Updated: 2026-12-08)
- **Invariants:** [INV-19](../INVARIANTS.md#inv-19-external-delta-watcher-least-privilege-and-anti-echo)

## Context

Enterprise Scion Hubs deployed inside private VPCs behind Identity-Aware Proxy (IAP) cannot receive direct public GitHub webhooks.
Polling GitHub from an LLM agent wastes inference tokens.
Exposing an ingress path from untrusted GitHub issue text to an autonomous Coordinator also introduces prompt-injection, echo-loop, token-leakage, and privilege-escalation risks.

## Decision

1. **Deploy a Private Cloud Run External Delta Watcher (`enable_delta_watcher = false` opt-in):**
   - Stage 01 (`deploy/01-landing-zone/delta_watcher.tf`) provisions a single `delta_watcher` SA serving both the Cloud Run runtime and resource-scoped Cloud Scheduler OIDC invocation (`roles/iam.serviceAccountOpenIdTokenCreator` + service-scoped `roles/run.invoker`), plus a dedicated GCS cursor bucket and Secret Manager GitHub token secret.
   - Stage 02 (`deploy/02-factory-runtime/lite-vm/delta_watcher.tf`) deploys one singleton Cloud Run service per Hub deployment with `INGRESS_TRAFFIC_INTERNAL_ONLY`, Direct VPC Egress to the Hub VPC, `max_instance_request_concurrency = 1`, a digest-pinned `@sha256:` container image (`scripts/delta-watcher/Dockerfile`), and Cloud Scheduler polling. `scripts/lib/onboard_validator.py`, `scripts/lib/onboard_emitter.py`, and `scripts/lib/doctor_delta.py` fail closed when sibling factories inside one repository declare multiple `intake.enabled: true` targets, and `doctor --mode delta` warns on shared-Hub singleton contention across separate repositories.
   - Strip surrounding whitespace, reject embedded CR/LF in `GITHUB_TOKEN`, and pass error logs and HTTP `409`/`502` responses through `redact_secrets()` (`Q05-F2`).
2. **Restrict Hub authorization to a 2-permission custom RBAC role:**
   - `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` creates the Hub-side custom RBAC role `delta-watcher-messenger` with strictly two permissions: `agent.message` and `agent.read`.
   - `deploy/03-hub-bootstrap/lib/hub_reconcile.sh` binds `delta-watcher-messenger` to a project strictly when `intake.enabled` is `true` and revokes any stale project binding via `DELETE /api/v1/admin/role-bindings/{id}` when `intake.enabled` is `false`.
   - `delta_watcher` authenticates to the Hub using its GCP Service Account OIDC bearer token and holds zero `agent.create`, `secret`, or `template` permissions.
3. **Enforce atomic cursor locking, explicit opt-in, sanitization, and active-slot preservation:**
   - `scripts/delta-watcher/state_store.py` writes cursor state to GCS using `ifGenerationMatch` optimistic concurrency so overlapping ticks never emit duplicate wakes.
   - `scripts/delta-watcher/intake_filter.py` dispatches new issues only when the issue carries `factory:ready` and omits `factory:hold`, fails closed on empty `author_association`, strips HTML comments and invisible Unicode characters, and ignores any comment containing `<!-- scion-factory -->`.
   - If an operator removes `factory:ready` from an already-dispatched open issue (`H2`), `scripts/delta-watcher/adapters/github.py` preserves that active slot via `get_open_items_by_numbers` so follow-up human comments still reach the Coordinator.

## Consequences

- GitHub issues and human replies wake the Coordinator inside a private VPC at zero LLM token cost while idle.
- A compromised `delta_watcher` container cannot spawn agents, read Hub secrets, modify templates, or mutate Sandbox projects.
- Hidden HTML prompt injections, bearer token leaks, and echo loops are blocked deterministically before reaching the Coordinator inbox.

## Enforcement

- `deploy/01-landing-zone/delta_watcher.tf`
- `deploy/02-factory-runtime/lite-vm/delta_watcher.tf`
- `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`
- `scripts/delta-watcher/watcher.py`
- `scripts/delta-watcher/server.py`
- `scripts/delta-watcher/intake_filter.py`
- `scripts/delta-watcher/state_store.py`
- `scripts/delta-watcher/hub_notifier.py`
- `scripts/delta-watcher/adapters/github.py`
- `tests/delta_watcher/test_delta_watcher_core.py`
- `tests/delta_watcher/test_delta_watcher_hardening.py`
- `tests/stage03_bootstrap/test_bootstrap_and_reconcile.py`
