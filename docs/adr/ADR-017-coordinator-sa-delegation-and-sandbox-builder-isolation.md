# ADR-017: Coordinator SA Delegation, Sandbox Builder Isolation, and Zero-Silent-403 IAM

- **Status:** Accepted
- **Date:** 2026-11-26
- **Invariants:** [INV-18](../INVARIANTS.md#inv-18-zero-silent-403-runtime-audit-and-predefined-observability-iam), [INV-20](../INVARIANTS.md#inv-20-coordinator-sa-delegation-and-sandbox-builder-isolation)
- **Amends:** [ADR-003](ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md), [ADR-013](ADR-013-cross-project-adc-quota-and-sandbox-runtime-sa.md)

## Context

Autonomous multi-agent factories require the lead Coordinator to spawn specialized child agents across separate Google Cloud projects without human intervention.
Granting `roles/iam.serviceAccountUser` to `worker` would let coding agents impersonate deployment identities.
In addition, building untrusted PR Dockerfiles with `release_builder` inside `hub_project_id` lets a compromised build write directly into the Hub Artifact Registry.
Finally, live qualification (`HC-11` and `HC-12`) proved that HTTP `200` foreground responses can hide background `403 PERMISSION_DENIED` telemetry and session-cleanup errors inside container stderr.

## Decision

1. **Provision a dedicated `coordinator` Service Account with a strict 4-SA delegation boundary:**
   - Stage 01 (`deploy/01-landing-zone/iam.tf`) provisions `<prefix>-coordinator@<inference_project_id>` and grants the Scion Hub `roles/iam.serviceAccountTokenCreator` on it.
   - Stage 01 grants `coordinator` `roles/iam.serviceAccountUser` strictly on `{worker, deployer, sandbox_evaluator, kaizen}` (`worker`, `sandbox_deployer`, `sandbox_evaluator`, `kaizen_viewer`).
   - Stage 01 never grants `coordinator` `roles/iam.serviceAccountUser` on `sandbox_janitor`, `release_builder`, or `sandbox_builder`.
   - Accepted residual risk: `coordinator` delegates to `sandbox_deployer` during autonomous waves, so Stage 01 isolates `sandbox_deployer` from `hub_project_id` Artifact Registry writes.
2. **Isolate PR and custom image builds via `sandbox_builder` and `sandbox_images` AR (`costela H3`):**
   - When `enable_sandbox_project` is `true`, Stage 01 (`deploy/01-landing-zone/iam.tf` and `deploy/01-landing-zone/finops.tf`) creates `<prefix>-sbx-builder@<sandbox_project_id>` and a dedicated `sandbox_images` Artifact Registry repository inside `sandbox_project_id`.
   - `sandbox_builder` holds `roles/artifactregistry.reader` on `hub_project_id` and `roles/artifactregistry.writer` strictly on `sandbox_images` inside `sandbox_project_id`.
   - `sandbox_deployer` holds `roles/iam.serviceAccountUser` on `sandbox_builder` and zero write roles on `hub_project_id` Artifact Registry.
   - If `enable_sandbox_project` is `false` (2-project Hub), `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` fails closed on custom `Dockerfile.customer` builds unless the operator explicitly passes `--allow-hub-customer-image-build`.
3. **Define `adkSandboxRuntime` and bind predefined observability IAM (`INV-18`):**
   - Stage 01 (`deploy/01-landing-zone/iam.tf`) defines the explicit non-wildcard `adkSandboxRuntime` custom role (`17` session and memory permissions) for `adk_runtime` in `sandbox_project_id`.
   - Stage 01 binds official Google Cloud predefined observability roles (`roles/cloudtrace.agent`, `roles/logging.logWriter`, `roles/monitoring.metricWriter`, and `roles/browser` on `adk_runtime`, plus `roles/logging.viewer` on `sandbox_deployer`) instead of hand-maintained telemetry custom-role subsets.
   - Every Hillclimbing qualification round runs `scripts/audit-silent-403.py` across Hub, Inference, and Sandbox Cloud Logging streams to enforce Zero-Silent-403 (`INV-18`).

## Consequences

- Lead Coordinators run full autonomous multi-agent waves across 3-project topologies with zero manual child spawns.
- Untrusted PR Dockerfiles never build with Hub `release_builder` credentials in 3-project topologies.
- Background OpenTelemetry OTLP and session-cleanup errors surface deterministically before release tags are cut.

## Enforcement

- `deploy/01-landing-zone/iam.tf`
- `deploy/01-landing-zone/finops.tf`
- `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`
- `scripts/audit-silent-403.py`
- `tests/test_coordinator_sa_and_stage03_hardening.py`
- `tests/test_costela_adversarial_fixes.py`
- `tests/test_hc10_autonomous_cross_sa.py`
