# ADR-002: Three-Stage Deployment and Multi-Project Topologies

- **Status:** Accepted
- **Date:** 2026-11-22 (Updated: 2026-12-30)
- **Invariants:** [INV-03](../INVARIANTS.md#inv-03-additive-iam-only-zero-pii-explicit-custom-roles-and-decoupled-stage-contracts)

## Context

Enterprise cloud security teams govern IAM, networking, and APIs separately from application delivery teams.
A monolithic Terraform root mixes Landing Zone controls with runtime deployment and Hub configuration.
Customers also vary in project availability: production deployments isolate three projects (`hub`, `inference`, `sandbox`), while pilots use two or one project.

## Decision

1. **Split infrastructure delivery into three decoupled stages under `deploy/`:**
   - **Stage 01 (`deploy/01-landing-zone`):** APIs, optional custom VPC and Cloud NAT, Artifact Registry, `sandbox_staging` GCS bucket, custom IAM roles, Service Accounts, and optional GitHub WIF. Require explicit `var.packs` selection (no default) so non-GECX deployments never inherit 65 CES permissions.
   - **Stage 02 (`deploy/02-factory-runtime/lite-vm`):** Private Shielded VM Scion Hub behind IAP with optional Cloud Run v2 IAP Proxy (`iap_proxy.tf`, native `iap_enabled = true`, `PRESERVE_HOST=true`, zero `allUsers`, reusing upstream `GoogleCloudPlatform/scion` `extras/cloudrun-iap-proxy`), optional External Delta Watcher, and optional Scheduled Janitor. Fresh `lite-vm` boots configure one co-located flat Runtime Broker instance (`local-docker`, `runtime_target.type: docker`, currently marked experimental in Scion `v0.5.0`) alongside `container_hub_endpoint` to adopt the native broker identity model. Existing Hubs and restores of legacy `hub.db` files keep their legacy embedded broker until operators migrate deliberately with `scion runtime-broker convert --plan` and `--apply --host-mode colocated`. For HA GKE deployments, operators install the pinned upstream `GoogleCloudPlatform/scion` Helm chart or Terraform directly (documented in `deploy/README.md`).
   - **Stage 03 (`deploy/03-hub-bootstrap`):** Image staging (`deploy/03-hub-bootstrap/stage-release-kit.sh`) and idempotent Hub reconciliation (`deploy/03-hub-bootstrap/bootstrap-hub-project.sh`) separated into Phase A (`platform-init`) and Phase B (`apply`).
2. **Exchange state through explicit JSON contracts only:**
   - Stage 02 and Stage 03 read explicit Stage 01 JSON outputs (`landing-zone-outputs.json`) and Stage 02 outputs (`--stage02-outputs`) instead of implicit `terraform_remote_state` coupling.
3. **Deduplicate project topologies automatically:**
   - Accept three independent variables (`hub_project_id`, `inference_project_id`, `sandbox_project_id`) plus `enable_sandbox_project` and deduplicate API and IAM targets automatically across 3-project, 2-project, and 1-project topologies.
   - Support shared persistent Inference projects through optional `existing_inference_predict_role_id`.
4. **Use additive IAM resources exclusively:**
   - Bind IAM strictly with `google_project_iam_member`, `google_service_account_iam_member`, and `google_storage_bucket_iam_member`. Never use authoritative `*_iam_policy` or `*_iam_binding` resources.

## Consequences

- Security teams review and apply Stage 01 once, then hand `landing-zone-outputs.json` to delivery engineers.
- One Terraform module supports 3-project, 2-project, 1-project, and CI-only (`enable_sandbox_project = false`) topologies without forks.
- Additive IAM prevents Terraform from overwriting existing customer bindings.

## Enforcement

- `deploy/01-landing-zone/`
- `deploy/02-factory-runtime/lite-vm/`
- `deploy/03-hub-bootstrap/stage-release-kit.sh`
- `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`
- `scripts/lib/prereqs_generator.py`
- `tests/stage01_terraform/test_iam_and_boundaries.py`
- `tests/stage01_terraform/test_enterprise_prereqs_and_docs_parity.py`
