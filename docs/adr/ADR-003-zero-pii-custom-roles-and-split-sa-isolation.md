# ADR-003: Zero-PII Custom Roles, Split-SA Isolation, Coordinator Delegation, and Zero-Silent-403 IAM

- **Status:** Accepted (consolidates former ADR-013 and ADR-017)
- **Date:** 2026-11-22 (Consolidated: 2026-12-04, Amended: 2026-12-10)
- **Invariants:** [INV-03](../INVARIANTS.md#inv-03-additive-iam-only-zero-pii-explicit-custom-roles-and-decoupled-stage-contracts), [INV-04](../INVARIANTS.md#inv-04-split-sa-isolation-coordinator-delegation-and-janitor-exclusion), [INV-18](../INVARIANTS.md#inv-18-zero-silent-403-runtime-audit-and-predefined-observability-iam)

## Context

Live IAM audits proved that all eleven predefined `roles/ces.*` roles inherit 79 `contactcenterinsights.*` and `ces.conversations.*` permissions that expose customer call transcripts.
Giving one identity code editing, deployment, evaluation, and deletion rights violates separation of duties.
Enterprise organizations also enforce `constraints/iam.disableCrossProjectServiceAccountUsage`, require explicit `GOOGLE_CLOUD_QUOTA_PROJECT` routing in 3-project topologies, and can hide background `403 PERMISSION_DENIED` telemetry errors behind HTTP `200` foreground responses.

## Decision

1. **Define explicit non-wildcard Custom Roles strictly for PII or escalation gaps (`8` max in Stage 01, zero PII):**
   - `hubAdminJwtSigner` (`iam.serviceAccounts.signJwt` only on `hub_project_id`, `1` permission, replacing broad `roles/iam.serviceAccountTokenCreator` for `factory_operator_members` on `hub_admin`).
   - `vertexInferencePredict` (`aiplatform.endpoints.predict` only on `inference_project_id`, replacing broad `roles/aiplatform.user`) plus `sandboxEvaluatorPredict` when `sandbox_project_id` differs.
   - Pack-gated explicit roles strictly where Google predefined roles carry PII or privilege-escalation risk: `gecxSandboxDeployer`, `gecxSandboxEvaluator`, `gecxSandboxJanitor` (blocking 79 `contactcenterinsights.*` and `ces.conversations.*` permissions), `adkSandboxDeployer` (`8` Discovery Engine permissions only, blocking `discoveryengine.userStores.listUserLicenses`, `batchUpdateUserLicenses`, and `conversations.*`), and delete-only `sandboxJanitor` (`9` list/get/delete permissions across ReasoningEngines, Discovery Engine agents, and Cloud Run services with zero create, update, manage, predict, or `customJobs` rights).
   - Prefer verified Google predefined roles on disposable non-PII Sandboxes: `roles/run.developer` (on `sandbox_deployer` only), `roles/run.invoker`, `roles/run.viewer`, `roles/aiplatform.user` (on `sandbox_deployer` in `sandbox_project_id` only), `roles/aiplatform.viewer`, `roles/discoveryengine.viewer`, `roles/aiplatform.sessionUser`, and `roles/aiplatform.memoryUser`.
   - Forbid `*`, `contactcenterinsights.*`, `ces.conversations.*`, and `discoveryengine.userStores.listUserLicenses` across every custom role and Hub RBAC role.
2. **Isolate duties across dedicated Split Service Accounts (`12` max in Stage 01):**
   - Separate `scion_hub`, optional `iap_proxy`, zero-project-role `hub_admin` (for headless Cloud Run IAP `signJwt` Stage 03 and `doctor` automation under `--auth-mode iap-sa`, holding zero project IAM roles, zero self-signing bindings, resource-scoped `roles/iam.serviceAccountUser` strictly on `assignable_sa_map` so Scion Policy Troubleshooter authorizes headless `scion start`, and never granted to `scion_hub` or `coordinator`, formerly tracked as `WK-009` and retired in `v0.13.0` after `Q-11` verified `SCION_TRANSPORT_TOKEN_CMD`), `coordinator`, `worker`, `sandbox_deployer`, `sandbox_evaluator`, `sandbox_janitor`, `release_builder`, `sandbox_builder`, `adk_runtime`, and `delta_watcher`.
   - Consolidate Cloud Scheduler invocation directly onto the owning runtime SA (`delta_watcher` and `sandbox_janitor` via Cloud Scheduler `roles/iam.serviceAccountTokenCreator` for OAuth Cloud Run v2 Job `:run`) with resource-scoped `roles/run.invoker` on the single target Cloud Run v2 Job.
   - Provision `adk_runtime` inside `sandbox_project_id` so Cloud Run and Agent Engine runtime attachment stays compliant with `constraints/iam.disableCrossProjectServiceAccountUsage`.
   - Route cross-project Vertex AI quota explicitly through `GOOGLE_CLOUD_QUOTA_PROJECT=<inference_project_id>` (`roles/serviceusage.serviceUsageConsumer`).
   - Never grant `scion_hub` `roles/iam.serviceAccountTokenCreator` or GKE `roles/iam.workloadIdentityUser` on `sandbox_janitor`, and never register `sandbox_janitor` or `DEV`/`HML`/`PRD` identities on the Hub.
3. **Restrict Coordinator delegation (`3-SA` boundary) and isolate PR image builds:**
   - Grant `coordinator` `roles/iam.serviceAccountUser` strictly on `{worker, sandbox_deployer, sandbox_evaluator}` and never on `sandbox_janitor`, `release_builder`, or `sandbox_builder`.
   - Build untrusted customer PR images (`Dockerfile.customer`) inside `sandbox_project_id` using `sandbox_builder` writing only to `sandbox_images` AR with zero write permissions on `hub_project_id` AR. If `enable_sandbox_project` is `false`, fail closed unless `--allow-hub-customer-image-build` is passed.
   - Materialize service agents (`ces`, `run`, `aiplatform`) via `google_project_service_identity` before binding IAM.
4. **Bind official predefined observability roles and enforce Zero-Silent-403 audits (`INV-18`):**
   - Bind official predefined observability roles (`roles/cloudtrace.agent`, `roles/logging.logWriter`, `roles/monitoring.metricWriter`, and `roles/browser` on `adk_runtime`, plus `roles/logging.viewer` on `sandbox_deployer`).
   - Run `scripts/audit-silent-403.py` across Hub, Inference, and Sandbox Cloud Logging streams during live qualification. Count gRPC status code `7` denials even when text omits `PERMISSION_DENIED`, report intentional `--probe-principal` checks separately, and separate GKE bootstrap platform denials (`kubelet-nodepool-bootstrap`, `kube-system`, `gmp-system`) from workload namespace denials.

## Consequences

- Coding agents (`worker`) cannot deploy to or read Sandbox projects, and evaluators cannot mutate apps or forge evaluations.
- No factory identity can read customer call recordings or Contact Center Insights PII.
- Untrusted PR Dockerfiles never build with Hub `release_builder` credentials in 3-project topologies.
- Background telemetry and session-cleanup `403` errors surface deterministically before releases.

## Enforcement

- `deploy/01-landing-zone/iam.tf`
- `deploy/01-landing-zone/iam_hub.tf`
- `deploy/01-landing-zone/iam_inference.tf`
- `deploy/01-landing-zone/iam_adk_roles.tf`
- `deploy/01-landing-zone/iam_adk_bindings.tf`
- `deploy/01-landing-zone/iam_generic.tf`
- `deploy/01-landing-zone/finops.tf`
- `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`
- `scripts/audit-silent-403.py`
- `tests/stage01_terraform/test_iam_and_boundaries.py`
- `tests/pack_runtimes/test_verdict_and_janitors.py`
