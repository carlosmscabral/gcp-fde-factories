---
title: "Invariantes Arquiteturais"
description: "Registro completo de invariantes arquiteturais rastreados a ADRs, código e testes automatizados."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/INVARIANTS.md"
---
This document lists the non-negotiable invariants enforced by `gcp-fde-factories`.
Every invariant traces to an Architecture Decision Record under [docs/adr/](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/README.md), an enforcing code path, and an automated check.
If a change breaks an invariant, fix the code or update the linked ADR before merging.

## Invariant Registry

| ID | Invariant | ADR | Enforcement Code | Automated Test |
| :--- | :--- | :--- | :--- | :--- |
| INV-01 | No upstream Scion fork and self-contained offline kits | [ADR-001](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-001-four-layer-architecture-and-vendoring.md) | `build.sh`, `scripts/lib/release_kit.py` | `tests/catalog_governance/test_release_kit_and_packs.py` |
| INV-02 | Additive IAM only and decoupled stage JSON contracts | [ADR-002](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-002-three-stage-deployment-and-project-topologies.md) | `deploy/01-landing-zone/`, `deploy/02-factory-runtime/` | `tests/stage01_terraform/test_iam_and_boundaries.py`, `tests/stage02_runtime/test_lite_vm_and_gke.py` |
| INV-03 | Zero-PII custom roles and Hub RBAC without wildcards | [ADR-003](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md), [ADR-017](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-017-coordinator-sa-delegation-and-sandbox-builder-isolation.md) | `deploy/01-landing-zone/iam.tf`, `deploy/01-landing-zone/iam_generic.tf`, `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` | `tests/stage01_terraform/test_iam_and_boundaries.py` |
| INV-04 | Split Service Account separation and Janitor exclusion | [ADR-003](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md) | `deploy/01-landing-zone/iam.tf`, `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` | `tests/stage01_terraform/test_iam_and_boundaries.py` |
| INV-05 | Offline Release Kit integrity and SHA-256 checksums | [ADR-004](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-004-offline-release-kits-and-image-separation.md) | `scripts/lib/release_kit.py` | `tests/catalog_governance/test_release_kit_and_packs.py` |
| INV-06 | Digest-pinned runtime, harness, and Delta Watcher images | [ADR-004](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-004-offline-release-kits-and-image-separation.md), [ADR-010](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-010-scion-hardening-and-pinned-supply-chain.md), [ADR-020](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-020-wave1-container-cve-lockdown-and-strict-dockerfile-gate.md) | `deploy/03-hub-bootstrap/stage-release-kit.sh`, `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`, `deploy/02-factory-runtime/lite-vm/variables.tf` | `tests/catalog_governance/test_release_kit_and_packs.py`, `tests/stage02_runtime/test_container_hardening.py` |
| INV-07 | Anti-forgery Verdict readback and commit binding | [ADR-005](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-005-anti-forgery-verdicts-and-janitor-teardown.md) | `scripts/verify-verdict.py`, `schemas/verdict.schema.json` | `tests/pack_runtimes/test_verdict_and_janitors.py` |
| INV-08 | Ephemeral `[CI]` naming prefix and TTL Janitor teardown | [ADR-005](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-005-anti-forgery-verdicts-and-janitor-teardown.md), [ADR-016](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-016-structured-onboarding-knowledge-plane-and-generic-pack.md) | `packs/gecx/scripts/sandbox_janitor.py`, `packs/adk/scripts/sandbox_janitor.py`, `packs/generic/scripts/sandbox_janitor.py` | `tests/pack_runtimes/test_verdict_and_janitors.py`, `tests/pack_runtimes/test_adk_pack_and_agent_engine.py`, `tests/pack_runtimes/test_generic_pack_and_gates.py` |
| INV-09 | Vertex AI default routing and generic model tiers | [ADR-006](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-006-vertex-ai-generic-tiers-and-fail-closed-claude.md) | `scripts/lib/model_routing.py`, `core-gcp-fde/harness-configs/antigravity-vertex.yaml` | `tests/catalog_governance/test_release_kit_and_packs.py`, `tests/stage03_bootstrap/test_bootstrap_and_reconcile.py` |
| INV-10 | Fail-closed Claude on Vertex preflight validation | [ADR-006](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-006-vertex-ai-generic-tiers-and-fail-closed-claude.md) | `deploy/03-hub-bootstrap/parse_hub_project.py`, `scripts/lib/model_routing.py` | `tests/catalog_governance/test_release_kit_and_packs.py` |
| INV-11 | Zero-token Kaizen collection and human-gated PRs | [ADR-007](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-007-closed-loop-zero-token-kaizen-engine.md) | `core-gcp-fde/scripts/kaizen_collect.py`, `scripts/lib/kaizen_verifier.py` | `tests/kaizen/test_kaizen_collector_and_verifier.py` |
| INV-12 | Non-destructive brownfield onboarding and strict Day-0 validators | [ADR-008](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-008-adopt-first-brownfield-onboarding.md), [ADR-015](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-015-cognitive-brownfield-adaptation-and-contract-validators.md), [ADR-019](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-019-wave2-unified-factory-yaml-and-multifactory-hub.md), [ADR-020](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-020-wave1-container-cve-lockdown-and-strict-dockerfile-gate.md) | `core-gcp-fde/scripts/factory_onboard.py`, `scripts/lib/onboard_validator.py`, `scripts/lib/dockerfile_recipes.py`, `schemas/factory.schema.json` | `tests/onboarding/test_brownfield_scan_and_emit.py`, `tests/onboarding/test_factory_yaml_and_grill.py`, `tests/onboarding/test_knowledge_plane_and_dockerfile_lint.py` |
| INV-13 | Native `agents-cli` Dockerfile-first ADK packaging and dual GE export | [ADR-009](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-009-dockerfile-first-adk-and-dual-ge-export.md), [ADR-014](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-014-agents-cli-native-adk-scaffold.md) | `packs/adk/repo-scaffold/Dockerfile`, `packs/adk/repo-scaffold/app/`, `packs/adk/scripts/ge_export.py` | `tests/pack_runtimes/test_adk_pack_and_agent_engine.py` |
| INV-14 | Pinned Scion release and fail-closed Hub IAM | [ADR-010](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-010-scion-hardening-and-pinned-supply-chain.md) | `compat.yaml`, `deploy/02-factory-runtime/lite-vm/cloud-init.tftpl`, `deploy/02-factory-runtime/lite-vm/variables.tf` | `tests/catalog_governance/test_schemas_cli_and_sanitizer.py`, `tests/stage02_runtime/test_lite_vm_and_gke.py`, `tests/stage02_runtime/test_container_hardening.py` |
| INV-15 | Public clean-room sanitization and secret denylist | [ADR-011](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-011-public-clean-room-and-runtime-denylist.md) | `scripts/sanitize-public-check.py`, `scripts/lib/sanitizer.py` | `tests/catalog_governance/test_schemas_cli_and_sanitizer.py` |
| INV-16 | Tiered E2E qualification, shift-left L1 smoke, and verified teardown | [ADR-012](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-012-functional-hillclimbing-e2e-qualification.md), [ADR-022](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-022-tiered-qualification-matrix-and-shift-left-ci.md) | `docs/HILLCLIMBING_CHARTER.md`, `scripts/ci-l1-smoke.sh`, `schemas/qualification-run.schema.json`, `scripts/lib/hillclimbing_matrix.py` | `tests/catalog_governance/test_qualification_dashboard.py`, `tests/stage02_runtime/test_container_hardening.py` |
| INV-17 | Generic pack, Knowledge Plane, and safe Coordinator bootstrap | [ADR-016](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-016-structured-onboarding-knowledge-plane-and-generic-pack.md), [ADR-019](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-019-wave2-unified-factory-yaml-and-multifactory-hub.md) | `scripts/lib/onboard_kp.py`, `scripts/lib/onboard_validator.py`, `packs/generic/`, `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` | `tests/onboarding/test_factory_yaml_and_grill.py`, `tests/onboarding/test_knowledge_plane_and_dockerfile_lint.py`, `tests/pack_runtimes/test_generic_pack_and_gates.py` |
| INV-18 | Zero-Silent-403 runtime audit and predefined observability IAM | [ADR-017](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-017-coordinator-sa-delegation-and-sandbox-builder-isolation.md) | `scripts/audit-silent-403.py`, `deploy/01-landing-zone/iam_adk_bindings.tf` | `tests/pack_runtimes/test_verdict_and_janitors.py`, `tests/stage01_terraform/test_iam_and_boundaries.py` |
| INV-19 | External Delta Watcher least privilege and anti-echo | [ADR-018](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-018-external-delta-watcher-and-hub-rbac.md) | `deploy/01-landing-zone/delta_watcher.tf`, `deploy/02-factory-runtime/lite-vm/delta_watcher.tf`, `scripts/delta-watcher/intake_filter.py` | `tests/delta_watcher/test_delta_watcher_core.py`, `tests/delta_watcher/test_delta_watcher_hardening.py` |
| INV-20 | Coordinator SA delegation and Sandbox Builder isolation | [ADR-017](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-017-coordinator-sa-delegation-and-sandbox-builder-isolation.md) | `deploy/01-landing-zone/iam_inference.tf`, `deploy/01-landing-zone/iam_hub.tf`, `deploy/01-landing-zone/finops.tf`, `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` | `tests/stage01_terraform/test_iam_and_boundaries.py`, `tests/stage03_bootstrap/test_bootstrap_and_reconcile.py` |
| INV-21 | Upstream-first FinOps Tokenomics and scheduled out-of-band Janitor | [ADR-021](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-021-upstream-first-tokenomics-and-scheduled-janitor.md) | `scripts/lib/kaizen_usage.py`, `deploy/01-landing-zone/finops.tf`, `deploy/01-landing-zone/scheduled_janitor.tf`, `deploy/02-factory-runtime/lite-vm/scheduled_janitor.tf` | `tests/stage01_terraform/test_finops_and_scheduled_janitor.py`, `tests/kaizen/test_kaizen_collector_and_verifier.py` |
| INV-22 | Work-item anchoring, deterministic agent labels, and per-PR unit economics | [ADR-023](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-023-work-item-anchoring-and-pr-tokenomics.md) | `core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md`, `scripts/lib/kaizen_usage.py`, `scripts/lib/kaizen_unit_economics.py`, `core-gcp-fde/scripts/pr_unit_economics.py` | `tests/kaizen/test_kaizen_unit_economics.py`, `tests/pack_runtimes/test_verdict_and_janitors.py` |
| INV-23 | Opt-in BigQuery analytical plane, Split-SA writer, Zero-PII, and idempotent MERGE | [ADR-024](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-024-bigquery-analytical-plane.md) | `deploy/01-landing-zone/bigquery_analytics.tf`, `scripts/lib/bq_schema.py`, `scripts/lib/bq_sink.py`, `core-gcp-fde/scripts/bq_export.py` | `tests/stage01_terraform/test_bigquery_analytics.py`, `tests/analytics/test_bq_sink_and_normalizers.py` |
| INV-24 | Cross-model review premise and fail-closed model-family gate | [ADR-025](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-025-cross-model-review-premise.md) | `scripts/lib/model_family.py`, `scripts/lib/model_routing.py`, `deploy/03-hub-bootstrap/lib/hub_project_parser.py`, `deploy/03-hub-bootstrap/lib/harness_renderer.py`, `core-gcp-fde/scripts/factory_onboard.py`, `canaries/scion/check_cli_contract.py` | `tests/onboarding/test_cross_model_family_gate.py` |
| INV-25 | Declarative Scion native token budgets, rate-card parity, and estimated-only FinOps | [ADR-026](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md) | `core-gcp-fde/data/model-pricing.yaml`, `scripts/lib/kaizen_pricing.py`, `schemas/factory.schema.json`, `deploy/03-hub-bootstrap/lib/hub_token_budgets.sh`, `deploy/01-landing-zone/finops.tf`, `deploy/01-landing-zone/bigquery_analytics.tf` | `tests/kaizen/test_kaizen_unit_economics.py`, `tests/onboarding/test_onboarding_tui_and_previews.py`, `tests/stage03_bootstrap/test_token_budgets_reconcile.py`, `tests/stage01_terraform/test_finops_and_scheduled_janitor.py`, `tests/stage01_terraform/test_bigquery_analytics.py` |

## Detailed Invariant Specifications

### INV-01: No Upstream Scion Fork and Self-Contained Kits

The repository must not vendor or fork upstream Scion Go source code.
`scripts/lib/release_kit.py` must copy every required `vendor/` and `core-gcp-fde/` policy, skill, schema, and script into each Release Kit so the kit runs without network access to this repository.

### INV-02: Additive IAM and Explicit Stage Contracts

Terraform modules under `deploy/` must never use authoritative IAM resources (`google_project_iam_policy`, `google_project_iam_binding`).
Stage 02 and Stage 03 must read explicit Stage 01 JSON outputs instead of relying on implicit `terraform_remote_state` lookups.

### INV-03: Zero-PII Custom Roles Without Wildcards

Every custom role across all `deploy/**/*.tf` files (including `iam.tf` and `iam_generic.tf`) and every Hub RBAC role created by Stage 03 must list explicit permissions only.
No custom role may contain `*`, `contactcenterinsights.*`, or `ces.conversations.*`.
`worker`, `sandbox_deployer`, and `sandbox_evaluator` Service Accounts must use explicit `aiplatform.endpoints.predict` (`vertexInferencePredict`) on `inference_project_id` instead of broad `roles/aiplatform.user`.

### INV-04: Split SA Separation and Janitor Exclusion

The factory must separate `worker`, `sandbox_deployer`, `sandbox_evaluator`, and `sandbox_janitor` duties across distinct Service Accounts.
The Scion Hub Service Account must never receive `roles/iam.serviceAccountTokenCreator` or GKE `roles/iam.workloadIdentityUser` on `sandbox_janitor`.
`deploy/03-hub-bootstrap/bootstrap-hub-project.sh` must never register `sandbox_janitor` as an assignable Hub identity.

### INV-05: Offline Release Kit Integrity and SHA-256 Checksums

Every built Release Kit must contain a valid `manifest.json` with embedded per-file SHA-256 hashes and a verifiable `skills.lock`.
Every kit must pass `./build.sh --check` without missing templates, skills, or schemas.

### INV-06: Digest-Pinned Runtime and Harness Images

`deploy/03-hub-bootstrap/bootstrap-hub-project.sh` must reject placeholder image refs, unpinned tags without `@sha256:`, and mixed lean CI images when agent harness images are required.
`deploy/03-hub-bootstrap/stage-release-kit.sh` must stamp verified `@sha256:` digests into `manifest.json` and `harness-configs/*/config.yaml`.
Every Terraform-managed container image reference (including `delta_watcher_image` in `deploy/02-factory-runtime/lite-vm/variables.tf`) must pin an immutable `@sha256:` digest.

### INV-07: Anti-Forgery Verdict Readback and Commit Binding

`scripts/verify-verdict.py` must reject any Verdict whose `commit_sha` does not match the pull request HEAD commit.
When verifying `live-gcp-verified` Verdicts, the verifier must read back the live GCP evaluation run or `ReasoningEngine` resource under the read-only `sandbox_evaluator` SA.

### INV-08: Ephemeral `[CI]` Naming and Janitor Teardown

Every Sandbox app, `ReasoningEngine`, Cloud Run service, or Gemini Enterprise registration created by factory automation must carry the `[CI]` display-name prefix or `factory_ci=true` label.
Janitor scripts (`packs/gecx/scripts/sandbox_janitor.py`, `packs/adk/scripts/sandbox_janitor.py`, and `packs/generic/scripts/sandbox_janitor.py`) must delete only `[CI]` resources older than the configured TTL.
Janitor scripts must never delete non-`[CI]` customer resources.

### INV-09: Vertex AI Default and Generic Model Tiers

All default harness configurations (`core-gcp-fde/harness-configs/antigravity-vertex.yaml`, `core-gcp-fde/harness-configs/claude-vertex.yaml`) must route inference through Vertex AI (`GOOGLE_GENAI_USE_VERTEXAI=true`, `CLAUDE_CODE_USE_VERTEX=1`, `CLOUD_ML_REGION=global`).
Templates, skills, built-in routing presets, repo scaffolds, and operational runbooks must reference generic model tiers (`extra-large`, `large`, `medium`, `small`). They must contain zero hardcoded model version strings.

### INV-10: Fail-Closed Claude on Vertex Preflight

If `cross-vendor` or any `claude-vertex` role is configured while `harnesses.claude_model_garden_enabled` is `false`, `deploy/03-hub-bootstrap/parse_hub_project.py` and `scripts/lib/model_routing.py` must fail closed.
`deploy/03-hub-bootstrap/parse_hub_project.py` must derive `ANTHROPIC_VERTEX_PROJECT_ID` deterministically from `inference_project_id` and must never emit an empty Vertex Claude project value.

### INV-11: Zero-Token Kaizen Collection and Human-Gated PRs

`core-gcp-fde/scripts/kaizen_collect.py` must run with zero LLM calls and report explicit `sources_status` values (`ok`, `skipped`, `error`) for each telemetry source.
The `kaizen-analyst` agent must open pull requests for human review and must never push directly to `main`.

### INV-12: Non-Destructive Brownfield Onboarding and Strict Day-0 Validators

`core-gcp-fde/scripts/factory_onboard.py` must never move, rename, or delete existing customer source files.
Unified Wave 2 `.factory/[<prefix>/]factory.yaml` configs must validate against `schemas/factory.schema.json`.
Legacy v1 `.factory/factory-profile.yaml` and `.factory/hub-project.yaml` configs must validate against `schemas/factory-profile.schema.json` and `schemas/hub-project.schema.json`.
`factory_onboard.py validate` and Stage 03 `apply` must enforce the 4-rule Dockerfile linter fail-closed unless `--advisory-dockerfile` is passed, and must enforce `AGENTS.md <= 6 KB`.

### INV-13: Dockerfile-First ADK Packaging and Dual GE Export

`packs/adk` must package agents via a non-root `Dockerfile` following the native `google-agents-cli` (`adk_python`) layout (`app/`, `agents-cli-manifest.yaml`, `pyproject.toml`, `uvicorn app.fast_api_app:app`) and must not default to `cloudpickle` serialization.
`packs/adk/scripts/ge_export.py` must emit `ge_export_manifest.json` (with `dry_run_curl` and SHA-256 digest) and `ge_registration_payload.json` targeting Discovery Engine `v1alpha`.

### INV-14: Pinned Scion Release and Fail-Closed Hub IAM

Every `scion.tested` entry in `compat.yaml` must pin a SHA-256 checksum, and Stage 02 default Scion versions must equal `scion.tested[0]`.
Every Hub runtime must enable `policytroubleshooter.googleapis.com` and configure `default_gcp_identity_mode=block`, `default_agent_role=baseline`, `gcp_iam_check_mode=enforce`, and `gcp_iam_deny_unknown_policy=fail-open` for project-scoped Hub SAs (or `fail-closed` with org-level `roles/iam.denyReviewer`).

### INV-15: Public Clean-Room Sanitization and Secret Denylist

`scripts/sanitize-public-check.py` must exit `0` across all tracked files on every commit.
No customer names, personal project IDs, billing IDs, corporate email domains, or internal links may appear in tracked repository files.

### INV-16: Tiered E2E Qualification, Shift-Left L1 Smoke, and Clean Teardown

Every change must pass `L0` domain unit suites and `L1` container and live Scion CLI checks (`scripts/ci-l1-smoke.sh`) before cloud spending.
Live GCP rounds (`L2` and `L3`) must qualify changed or stale Capability Suites (`S1`–`S6`) under [HILLCLIMBING_CHARTER.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/HILLCLIMBING_CHARTER.md), append a valid `schemas/qualification-run.schema.json` record to `docs/hillclimbing-runs.jsonl` with explicit `NOT_RUN` reasons, and compute freshness via `scripts/lib/hillclimbing_matrix.py`.
Every qualification run must delete all ephemeral projects, containers, and test repositories after collecting evidence.

### INV-17: Generic Pack, Knowledge Plane, and Safe Coordinator Bootstrap

- **Generic pack reuse:** `packs/generic` (`sw-*`) must reuse `schemas/pack.schema.json`, `scripts/lib/release_kit.py`, and `vendor/agent-team/` without duplicating the pack engine.
- **Symlink safety and zero-clobber:** `scripts/lib/onboard_emitter.py` and `scripts/lib/onboard_kp.py` must refuse symlink escapes before writing any file. They must preserve existing `.factory/Dockerfile.customer*`, `.factory/knowledge/*`, and `.factory/waves/wave-1.yaml` files unless `--force-knowledge` is passed.
- **Unified validation:** `core-gcp-fde/scripts/factory_onboard.py validate` (and `kp-check`) must fail closed on broken Knowledge Plane links, duplicate task IDs, or orphan `REQ-NNN` references.
- **Roster and SA filtering:** `deploy/03-hub-bootstrap/bootstrap-hub-project.sh apply` must filter synced templates by `roster.disabled_roles` and skip `sandbox_deployer` and `sandbox_evaluator` registration when `deploy_target` is `none`.
- **Safe Coordinator start:** Stage 03 `apply` must omit `-w` on Coordinator start and verify idempotency fail-closed via `scion --format json list`. It starts the lead Coordinator in PO-gated standby mode only when `.factory/[<prefix>/]coordinator-bootstrap-brief.md` exists (or `--start-coordinator` is passed) unless `--no-start-coordinator` is set.

### INV-18: Zero-Silent-403 Runtime Audit and Predefined Observability IAM

Every Hillclimbing qualification round must run `scripts/audit-silent-403.py` across Hub, Inference, and Sandbox Cloud Logging streams after live agent execution to catch background `PERMISSION_DENIED` errors hidden behind HTTP `200` responses.
The audit (`scripts/lib/silent_403.py`) must treat gRPC status code `7` as a denial even when the service message omits the literal `PERMISSION_DENIED` text, because BigQuery writes `Access Denied: ... Permission ... denied` (`Q03-F3`). Operators must declare negative-probe principals with `--probe-principal` so the audit reports intentional denials separately and never hides them. The audit counts status code `7` RBAC denials from GKE-managed identities (`kubelet-nodepool-bootstrap`, `kube-system`, `gmp-system`) under `gke_platform_denials` because a new cluster raises them while it bootstraps. Denials in workload namespaces such as `scion` stay unexpected (`Q04-A-F4`).
Stage 01 Terraform (`deploy/01-landing-zone/iam_adk_bindings.tf` and `deploy/01-landing-zone/iam_adk_roles.tf`) must bind official Google Cloud predefined observability roles (`roles/cloudtrace.agent`, `roles/logging.logWriter`, `roles/monitoring.metricWriter`, and `roles/browser` on `adk_runtime`, plus `roles/logging.viewer` on `sandbox_deployer`) instead of hand-maintained telemetry custom-role subsets.

### INV-19: External Delta Watcher Least Privilege and Anti-Echo

The Hub-side `delta-watcher-messenger` custom RBAC role created by `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` must grant strictly `agent.message` and `agent.read`.
The External Delta Watcher Cloud Run service (`deploy/02-factory-runtime/lite-vm/delta_watcher.tf`) must set `INGRESS_TRAFFIC_INTERNAL_ONLY` and run a digest-pinned `@sha256:` container image.
`scripts/delta-watcher/intake_filter.py` must dispatch new issues only on explicit `factory:ready` opt-in, strip HTML comments and invisible Unicode characters, and suppress comments containing `<!-- scion-factory -->`.

### INV-20: Coordinator SA Delegation and Sandbox Builder Isolation

Stage 01 (`deploy/01-landing-zone/iam_inference.tf` and `deploy/01-landing-zone/iam_hub.tf`) must restrict `coordinator` `roles/iam.serviceAccountUser` grants strictly to `{worker, sandbox_deployer, sandbox_evaluator, kaizen}`.
`coordinator` must never hold `roles/iam.serviceAccountUser` on `sandbox_janitor`, `release_builder`, or `sandbox_builder`.
When `enable_sandbox_project` is `true`, `sandbox_builder` must write only to `sandbox_images` AR in `sandbox_project_id` and must hold zero write permissions on `hub_project_id` Artifact Registry.

### INV-21: Upstream-First FinOps Tokenomics and Scheduled Out-of-Band Janitor

Stage 01 (`deploy/01-landing-zone/finops.tf`) must not deploy custom billing-triggered IAM revocation services or Cloud Billing Budget Pub/Sub alert topics (`ADR-026`). Real-time token enforcement lives in native Scion `tokenomics.token_budgets` (`INV-25`).
`core-gcp-fde/scripts/kaizen_collect.py` must collect optional native `scion usage --since 7d --by model --json` telemetry under `hub_metrics.tokenomics_usage` and degrade cleanly to `null` when `tokenomics.usage_ledger` is disabled or `scion` is absent.
When `enable_scheduled_janitor` is `true`, Stage 01 (`deploy/01-landing-zone/scheduled_janitor.tf`) and Stage 02 (`deploy/02-factory-runtime/lite-vm/scheduled_janitor.tf`) must run a digest-pinned `@sha256:` Cloud Run v2 Job (`INV-06`) in `sandbox_project_id` under `sandbox_janitor` while keeping `sandbox_janitor` excluded from Scion Hub registration and Coordinator `actAs` (`INV-04`).

### INV-22: Work-Item Anchoring, Deterministic Agent Labels, and Per-PR Unit Economics

Coordinators and Engineering Managers across `packs/generic`, `packs/adk`, and `packs/gecx` must anchor every non-trivial code task to a tracked work item (`issue-<N>`, `pr-<M>`, or `wave-<W>-<K>`) and pass `--label work_item=<id>` plus `--label work_phase=<build|review|rework|security|qa|eval|deploy>` on every child `scion start`.
`scripts/lib/kaizen_usage.py` and `scripts/lib/kaizen_unit_economics.py` must join `scion usage --by agent,model --json` against `scion --format json list --deleted` strictly by `agent_id` (zero transcript regex scraping), route unlabeled agents to `unattributed_overhead`, preserve `null` for unmeasured token buckets or unpriced models, and tag every USD estimate with `pricing_basis: "public_list_estimate_not_invoice"`.
Optional `issue_number` and `tokenomics_summary` fields in `schemas/verdict.schema.json` remain informational and non-blocking for `scripts/verify-verdict.py`, and PR Unit Economics Markdown summaries must carry `<!-- scion-factory -->` (`INV-19`). Stage 03 `platform-init` sets `server.hub.soft_delete_retention 168h` so deleted workers keep attribution labels in `scion list --deleted`, and non-orchestrator workers pass explicit `--role baseline`.

### INV-23: Opt-In BigQuery Analytical Plane, Split-SA Writer, Zero-PII, and Idempotent MERGE

Stage 01 (`deploy/01-landing-zone/bigquery_analytics.tf`) must keep `enable_bigquery_analytics = false` by default and must bind dataset and table permissions strictly through additive `google_bigquery_dataset_iam_member` and `google_bigquery_table_iam_member` resources (never authoritative `access` blocks or `google_bigquery_dataset_iam_policy`).
Only the dedicated `analytics_writer` Service Account (`${var.name_prefix}-bq-writer`, impersonated via GitHub Actions WIF or human `analytics_writer_operator_members`) may write to core tables using the explicit 3-permission `factoryAnalyticsWriter` Custom Role (zero `tables.delete` or `tables.update`) and stage batches in the separate 1-hour-TTL `${var.bigquery_dataset_id}_staging` dataset. Autonomous agent Service Accounts (`worker`, `coordinator`, `sandbox_deployer`, `sandbox_evaluator`, `sandbox_janitor`, `adk_runtime`, `delta_watcher`, `kaizen_viewer`) and `scion_hub` must hold zero BigQuery write permissions and zero impersonation grants on `analytics_writer`.
`scripts/lib/bq_pii.py`, `scripts/lib/bq_schema.py`, and `scripts/lib/bq_sink.py` must enforce strict column allowlists and Zero-PII filtering with per-row quarantine before upload, ingest via free `NEWLINE_DELIMITED_JSON` batch load jobs plus partition-bounded idempotent `MERGE` SQL with `maximumBytesBilled` caps (never `tabledata.insertAll`), clean up temporary staging tables, and degrade non-blockingly unless `--strict-bq` is set while emitting visible CI warnings on failure (`INV-18`).

### INV-24: Cross-Model Review Premise and Fail-Closed Model-Family Gate

If `diversity_profile` is `cross-vendor` (recommended default), every reviewer role must resolve to another vendor than every author role. If `diversity_profile` is `cross-model` (first-party Gemini fallback), every reviewer role must resolve to a model family that differs from every author role. The reviewer roles are `code-reviewer` and `security-auditor`. The author roles are `default`, `developer`, `architect`, and `test-engineer`.
`scripts/lib/model_family.py` must resolve tier aliases only through `compat.yaml` `models.tier_aliases`. It must fail closed when a tier has no pinned mapping or a model vendor contradicts its harness.
`scripts/lib/model_routing.py`, `factory_onboard.py validate`, the Stage 03 parser, and `factory_onboard.py routing` must reject a collision. The Stage 03 harness renderer must reject an upstream base whose `model_aliases` differ from the pinned table. `scripts/lib/doctor_claude.py` must verify Claude Model Garden readiness at zero token cost before provisioning `cross-vendor` factories.
Coordinators and eng-managers must take every spawn model from `factory_onboard.py routing` and must spawn nothing when it exits non-zero. `single-family` stays the explicit opt-out with a mandatory human review warning.

### INV-25: Declarative Scion Native Token Budgets, Rate-Card Parity, and Estimated-Only FinOps

Every active model ID pinned in root `compat.yaml` and `packs/*/compat.yaml` (`models.*` and `models.tier_aliases.*`) must resolve through `scripts/lib/kaizen_pricing.py` against `core-gcp-fde/data/model-pricing.yaml`.
`scripts/lib/kaizen_pricing.py` may match exact keys, aliases, effort-tier suffixes (`-low`, `-medium`, `-high`), and version/date suffixes only. It must leave unrelated SKU siblings (`-lite`, `-image`) unpriced (`null`).
If a repository defines `limits.token_budgets`, Stage 03 (`deploy/03-hub-bootstrap/lib/hub_token_budgets.sh`) must reconcile `llm_tokens_per_project_day`, `llm_tokens_per_project_month`, and `usageUnmeasuredPolicy` onto the target project UUID. Reconciliation runs idempotently on dedicated and shared Hubs with `If-Match` HTTP `412` retry and visible HTTP `403` diagnostics (`INV-18`).
Stage 01 Terraform (`deploy/01-landing-zone/finops.tf` and `bigquery_analytics.tf`) must not provision `google_billing_budget`, orphan Pub/Sub budget alert topics, or heuristic Cloud Billing reconciliation views. Onboarding summaries, PR comments, and BigQuery views must state that all USD figures are public Vertex AI list-price estimates only.
