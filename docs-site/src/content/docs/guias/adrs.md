---
title: "Índice de Architecture Decision Records (ADRs)"
description: "Mapa de dependências, terminologia canônica e índice completo dos ADRs do projeto."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/adr/README.md"
---
This directory records the formal architecture decisions for `gcp-fde-factories`.
Each record states the context, the decision, the consequences, and the enforcing code and tests.
Every accepted decision maps to one or more invariants in [INVARIANTS.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/INVARIANTS.md).

## Decision Dependency Map

```mermaid
flowchart TB
  ADR001["ADR-001<br/>Four-Layer Architecture"]
  ADR002["ADR-002<br/>3-Stage Deploy & Topologies"]
  ADR003["ADR-003<br/>Zero-PII Custom Roles"]
  ADR004["ADR-004<br/>Offline Kits & Image Split"]
  ADR005["ADR-005<br/>Anti-Forgery Verdicts"]
  ADR006["ADR-006<br/>Vertex AI & Model Tiers"]
  ADR007["ADR-007<br/>Zero-Token Kaizen Loop"]
  ADR008["ADR-008<br/>Adopt-First Brownfield"]
  ADR009["ADR-009<br/>Dockerfile-First ADK & GE"]
  ADR010["ADR-010<br/>Scion Hardening & Pins"]
  ADR011["ADR-011<br/>Public Clean-Room Gate"]
  ADR012["ADR-012<br/>Functional Hillclimbing"]
  ADR013["ADR-013<br/>Cross-Project Quota & ADK SA"]
  ADR014["ADR-014<br/>Native agents-cli ADK Layout"]
  ADR015["ADR-015<br/>Cognitive Brownfield & Validators"]
  ADR016["ADR-016<br/>Onboarding, KP & Generic Pack"]
  ADR017["ADR-017<br/>Coordinator SA, Builder & 403"]
  ADR018["ADR-018<br/>External Delta Watcher & RBAC"]
  ADR019["ADR-019<br/>Wave 2 factory.yaml & 1->N Hub"]
  ADR020["ADR-020<br/>Wave 1 CVE & Strict Dockerfile"]
  ADR021["ADR-021<br/>Upstream Tokenomics & Janitor"]
  ADR022["ADR-022<br/>Tiered QA Matrix & Shift-Left CI"]
  ADR023["ADR-023<br/>Work-Item Anchor & PR Tokenomics"]
  ADR024["ADR-024<br/>Opt-In BigQuery Analytical Plane"]
  ADR025["ADR-025<br/>Cross-Model Review Premise"]
  ADR026["ADR-026<br/>Native Token Budgets & Est. FinOps"]

  ADR001 --> ADR004
  ADR001 --> ADR008
  ADR001 --> ADR009
  ADR001 --> ADR016
  ADR002 --> ADR003
  ADR002 --> ADR010
  ADR002 --> ADR013
  ADR003 --> ADR005
  ADR003 --> ADR013
  ADR003 --> ADR017
  ADR003 --> ADR018
  ADR004 --> ADR010
  ADR006 --> ADR010
  ADR006 --> ADR013
  ADR007 --> ADR012
  ADR005 --> ADR012
  ADR010 --> ADR012
  ADR011 --> ADR004
  ADR012 --> ADR013
  ADR013 --> ADR017
  ADR009 --> ADR014
  ADR012 --> ADR014
  ADR008 --> ADR015
  ADR012 --> ADR015
  ADR015 --> ADR016
  ADR015 --> ADR020
  ADR016 --> ADR019
  ADR008 --> ADR019
  ADR001 --> ADR021
  ADR005 --> ADR021
  ADR007 --> ADR021
  ADR012 --> ADR022
  ADR010 --> ADR022
  ADR005 --> ADR023
  ADR007 --> ADR023
  ADR021 --> ADR023
  ADR002 --> ADR024
  ADR003 --> ADR024
  ADR023 --> ADR024
  ADR006 --> ADR025
  ADR022 --> ADR025
  ADR021 --> ADR026
  ADR023 --> ADR026
  ADR024 --> ADR026
```

## Decision Index

| ID | Title | Status | Invariants | Primary Enforcement |
| :--- | :--- | :--- | :--- | :--- |
| [ADR-001](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-001-four-layer-architecture-and-vendoring.md) | Four-Layer Architecture and Vendored Core | Accepted | INV-01 | `build.sh`, `scripts/build.py`, `scripts/lib/release_kit.py` |
| [ADR-002](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-002-three-stage-deployment-and-project-topologies.md) | Three-Stage Deployment and Project Topologies | Accepted | INV-02 | `deploy/01-landing-zone/`, `deploy/02-factory-runtime/`, `deploy/03-hub-bootstrap/` |
| [ADR-003](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md) | Zero-PII Custom Roles and Split Service Accounts | Accepted (amended by ADR-013, ADR-017, ADR-018) | INV-03, INV-04 | `deploy/01-landing-zone/iam.tf` |
| [ADR-004](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-004-offline-release-kits-and-image-separation.md) | Offline Release Kits and Image Separation | Accepted | INV-05, INV-06 | `scripts/lib/release_kit.py`, `deploy/03-hub-bootstrap/stage-release-kit.sh` |
| [ADR-005](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-005-anti-forgery-verdicts-and-janitor-teardown.md) | Anti-Forgery Verdicts and Janitor Teardown | Accepted | INV-07, INV-08 | `scripts/verify-verdict.py`, `packs/gecx/scripts/sandbox_janitor.py`, `packs/adk/scripts/sandbox_janitor.py`, `packs/generic/scripts/sandbox_janitor.py` |
| [ADR-006](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-006-vertex-ai-generic-tiers-and-fail-closed-claude.md) | Vertex AI Default, Generic Tiers, and Fail-Closed Claude | Accepted | INV-09, INV-10 | `scripts/lib/model_routing.py`, `deploy/03-hub-bootstrap/parse_hub_project.py` |
| [ADR-007](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-007-closed-loop-zero-token-kaizen-engine.md) | Closed-Loop Zero-Token Kaizen Engine | Accepted | INV-11 | `core-gcp-fde/scripts/kaizen_collect.py`, `scripts/lib/kaizen_verifier.py` |
| [ADR-008](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-008-adopt-first-brownfield-onboarding.md) | Adopt-First Brownfield Onboarding | Accepted (amended by ADR-015, ADR-016, ADR-019) | INV-12 | `core-gcp-fde/scripts/factory_onboard.py`, `schemas/factory-profile.schema.json` |
| [ADR-009](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-009-dockerfile-first-adk-and-dual-ge-export.md) | Dockerfile-First ADK and Dual Gemini Enterprise Export | Accepted (amended by ADR-014) | INV-13 | `packs/adk/repo-scaffold/Dockerfile`, `packs/adk/scripts/ge_export.py` |
| [ADR-010](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-010-scion-hardening-and-pinned-supply-chain.md) | Scion Hub Hardening and Pinned Supply Chain | Accepted | INV-06, INV-14 | `compat.yaml`, `deploy/02-factory-runtime/lite-vm/cloud-init.tftpl` |
| [ADR-011](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-011-public-clean-room-and-runtime-denylist.md) | Public Clean-Room Gate and Runtime Denylist | Accepted | INV-15 | `scripts/sanitize-public-check.py`, `scripts/lib/sanitizer.py` |
| [ADR-012](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-012-functional-hillclimbing-e2e-qualification.md) | Functional-First Live Hillclimbing Qualification | Accepted (amended by ADR-022) | INV-16 | [HILLCLIMBING_CHARTER.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/HILLCLIMBING_CHARTER.md) |
| [ADR-013](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-013-cross-project-adc-quota-and-sandbox-runtime-sa.md) | Cross-Project ADC Quota Routing and Same-Project ADK Runtime SA | Accepted (amends ADR-003; amended by ADR-017) | INV-02, INV-03, INV-09, INV-13 | `deploy/01-landing-zone/iam.tf`, `deploy/03-hub-bootstrap/parse_hub_project.py`, `packs/adk/scripts/lib/ge_payload.py` |
| [ADR-014](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-014-agents-cli-native-adk-scaffold.md) | Native `google-agents-cli` (`adk_python`) Layout for `packs/adk` | Accepted (amends ADR-009) | INV-12, INV-13 | `packs/adk/repo-scaffold/app/`, `packs/adk/repo-scaffold/agents-cli-manifest.yaml`, `packs/adk/repo-scaffold/Dockerfile` |
| [ADR-015](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-015-cognitive-brownfield-adaptation-and-contract-validators.md) | Cognitive Brownfield Adaptation and Advisory Day-0 Contract Validators | Accepted (amends ADR-008; amended by ADR-016, ADR-020) | INV-12 | `core-gcp-fde/skills/factory-onboard/SKILL.md`, `core-gcp-fde/scripts/factory_onboard.py`, `scripts/lib/dockerfile_recipes.py` |
| [ADR-016](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-016-structured-onboarding-knowledge-plane-and-generic-pack.md) | Structured Onboarding, Knowledge Plane, and Generic Software Pack | Accepted (amends ADR-008, ADR-015; amended by ADR-019, ADR-020) | INV-12, INV-17 | `packs/generic/`, `core-gcp-fde/data/grill-questions.yaml`, `scripts/lib/onboard_kp.py` |
| [ADR-017](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-017-coordinator-sa-delegation-and-sandbox-builder-isolation.md) | Coordinator SA Delegation, Sandbox Builder Isolation, and Zero-Silent-403 IAM | Accepted (amends ADR-003, ADR-013) | INV-18, INV-20 | `deploy/01-landing-zone/iam.tf`, `deploy/01-landing-zone/finops.tf`, `scripts/audit-silent-403.py` |
| [ADR-018](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-018-external-delta-watcher-and-hub-rbac.md) | External Delta Watcher and Least-Privilege Hub RBAC | Accepted | INV-19 | `deploy/01-landing-zone/delta_watcher.tf`, `deploy/02-factory-runtime/lite-vm/delta_watcher.tf`, `scripts/delta-watcher/watcher.py` |
| [ADR-019](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-019-wave2-unified-factory-yaml-and-multifactory-hub.md) | Wave 2 Unified `factory.yaml`, Lean Onboarding, and `1 Hub -> N Factories` | Accepted (amends ADR-008, ADR-016) | INV-12, INV-17 | `schemas/factory.schema.json`, `scripts/lib/onboard_factory_v2.py`, `scripts/lib/onboard_validator.py` |
| [ADR-020](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-020-wave1-container-cve-lockdown-and-strict-dockerfile-gate.md) | Wave 1 Container CVE Lockdown and Strict Dockerfile Gate | Accepted (amends ADR-015) | INV-06, INV-12 | `core-gcp-fde/images/base.Dockerfile`, `scripts/lib/onboard_security.py`, `scripts/lib/dockerfile_recipes.py` |
| [ADR-021](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-021-upstream-first-tokenomics-and-scheduled-janitor.md) | Upstream-First Tokenomics and Scheduled Out-of-Band Sandbox Janitor | Accepted (amends ADR-001, ADR-005, ADR-007) | INV-04, INV-06, INV-08, INV-21 | `scripts/lib/kaizen_usage.py`, `deploy/01-landing-zone/scheduled_janitor.tf`, `deploy/02-factory-runtime/lite-vm/scheduled_janitor.tf` |
| [ADR-022](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-022-tiered-qualification-matrix-and-shift-left-ci.md) | Tiered Qualification Matrix (`L0`-`L3`) and Shift-Left CI | Accepted (amends ADR-012) | INV-16 | `scripts/ci-l1-smoke.sh`, `schemas/qualification-run.schema.json`, `scripts/lib/hillclimbing_matrix.py` |
| [ADR-023](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-023-work-item-anchoring-and-pr-tokenomics.md) | Mandatory Work-Item Anchoring and Upstream-First Per-PR Tokenomics | Accepted (amends ADR-005, ADR-007, ADR-021) | INV-11, INV-19, INV-21, INV-22 | `core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md`, `scripts/lib/kaizen_usage.py`, `scripts/lib/kaizen_unit_economics.py`, `schemas/kaizen-snapshot.schema.json` |
| [ADR-024](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-024-bigquery-analytical-plane.md) | Opt-In BigQuery Analytical Plane for Longitudinal Tokenomics, Evals/Test Analytics, and Multi-Factory Governance | Accepted (amends ADR-002, ADR-003, ADR-005, ADR-007, ADR-023) | INV-02, INV-03, INV-04, INV-11, INV-15, INV-22, INV-23 | `deploy/01-landing-zone/bigquery_analytics.tf`, `scripts/lib/bq_sink.py`, `core-gcp-fde/scripts/bq_export.py` |
| [ADR-025](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-025-cross-model-review-premise.md) | Cross-Vendor Default Bias, Zero-Hardcode Tiers, and Fail-Closed Model-Family Gate | Accepted (amends ADR-006) | INV-09, INV-10, INV-24 | `scripts/lib/model_family.py`, `scripts/lib/model_routing.py`, `scripts/lib/doctor_claude.py`, `core-gcp-fde/scripts/factory_onboard.py` |
| [ADR-026](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md) | Native Scion Token Budgets, Active Model Rate-Card Parity, and Estimated-Only FinOps | Accepted (amends ADR-021, ADR-023, ADR-024) | INV-18, INV-21, INV-22, INV-23, INV-25 | `core-gcp-fde/data/model-pricing.yaml`, `deploy/03-hub-bootstrap/lib/hub_token_budgets.sh`, `schemas/factory.schema.json`, `deploy/01-landing-zone/finops.tf` |

## Canonical Terminology Glossary

| Canonical Term | Scope / Resource Mapping | Do Not Substitute With |
| :--- | :--- | :--- |
| `sandbox_evaluator` | Read-only GCP Service Account (`deploy/01-landing-zone/iam.tf`) for Verdict verification and live eval execution | `eval`, `evaluator`, `Evaluator SA` |
| `<prefix>-eval-tester` | Scion agent template role inside a pack (such as `adk-eval-tester` or `gecx-eval-tester`) | `sandbox_evaluator` |
| **Qualification Phase 1 / Phase 2** | Hillclimbing program horizons in [HILLCLIMBING_CHARTER.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/HILLCLIMBING_CHARTER.md) (Phase 1: Functional, Phase 2: Efficiency) | Product Release Wave 1 / Wave 2 |
| **Release Wave 1 / Wave 2** | Shipped product engineering milestones (Wave 1: CVE & Dockerfile lockdown; Wave 2: `factory.yaml` & `1 Hub -> N Factories`) | Hillclimbing Phase 1 / Phase 2 |
| `factory.yaml` (v2) | Unified Wave 2 config at `.factory/[<prefix>/]factory.yaml` validated by `schemas/factory.schema.json` | v1 overlay pair |
| v1 compat shim | Legacy `.factory/factory-profile.yaml` plus `.factory/hub-project.yaml` validated by `schemas/factory-profile.schema.json` and `schemas/hub-project.schema.json` | Wave 2 v2 config |

## Lifecycle Rules

1. Create a new file `ADR-NNN-<short-slug>.md` for every structural decision that changes security boundaries, runtime contracts, or pack interfaces.
2. Mark superseded records as `Superseded by ADR-NNN` or `Amended by ADR-NNN` instead of deleting them.
3. Update [INVARIANTS.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/INVARIANTS.md) whenever an ADR adds, modifies, or retires an automated check.
