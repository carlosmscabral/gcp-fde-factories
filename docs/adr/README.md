# Architecture Decision Records (ADRs)

This directory records the 12 active Architecture Decision Records for `gcp-fde-factories`.
Each record states the context, the decision, the consequences, and the enforcing code and tests.
Every accepted decision maps to one or more platform invariants in [INVARIANTS.md](../INVARIANTS.md).

## Decision Dependency Map

```mermaid
flowchart TB
  ADR001["ADR-001<br/>4-Layer Kits & Supply Chain"]
  ADR002["ADR-002<br/>3-Stage Deploy & Topologies"]
  ADR003["ADR-003<br/>Zero-PII Roles, Split-SA & 403"]
  ADR005["ADR-005<br/>Anti-Forgery Verdicts & Janitor"]
  ADR007["ADR-007<br/>Zero-Token Kaizen Loop"]
  ADR011["ADR-011<br/>Public Clean-Room Gate"]
  ADR014["ADR-014<br/>Native agents-cli ADK Pack"]
  ADR018["ADR-018<br/>External Delta Watcher"]
  ADR019["ADR-019<br/>Onboarding, factory.yaml & 1->N"]
  ADR022["ADR-022<br/>Tiered QA L0-L3 & Shift-Left"]
  ADR025["ADR-025<br/>Vertex Routing & Cross-Vendor"]
  ADR026["ADR-026<br/>Token Budgets & Est. FinOps"]

  ADR011 --> ADR001
  ADR001 --> ADR014
  ADR001 --> ADR019
  ADR001 --> ADR022
  ADR002 --> ADR003
  ADR003 --> ADR005
  ADR003 --> ADR018
  ADR003 --> ADR025
  ADR005 --> ADR022
  ADR007 --> ADR026
  ADR019 --> ADR025
  ADR025 --> ADR026
```

## Active Decision Index (12 Active ADRs)

| ID | Title | Status | Invariants | Primary Enforcement |
| :--- | :--- | :--- | :--- | :--- |
| [ADR-001](ADR-001-four-layer-architecture-and-vendoring.md) | Four-Layer Catalog, Offline Release Kits, and Pinned Supply Chain | Accepted | INV-01 | `compat.yaml`, `scripts/lib/release_kit.py`, `deploy/03-hub-bootstrap/stage-release-kit.sh` |
| [ADR-002](ADR-002-three-stage-deployment-and-project-topologies.md) | Three-Stage Deployment and Multi-Project Topologies | Accepted | INV-03 | `deploy/01-landing-zone/`, `deploy/02-factory-runtime/lite-vm/`, `deploy/03-hub-bootstrap/` |
| [ADR-003](ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md) | Zero-PII Custom Roles, Split-SA Isolation, Coordinator Delegation, and Zero-Silent-403 IAM | Accepted | INV-03, INV-04, INV-18 | `deploy/01-landing-zone/iam*.tf`, `scripts/audit-silent-403.py` |
| [ADR-005](ADR-005-anti-forgery-verdicts-and-janitor-teardown.md) | Anti-Forgery Verdicts, Container CI Checks, and Ephemeral / Scheduled Janitor Teardown | Accepted | INV-07 | `scripts/verify-verdict.py`, `core-gcp-fde/scripts/ci_verdict_checks.py`, `packs/*/scripts/sandbox_janitor.py` |
| [ADR-007](ADR-007-closed-loop-zero-token-kaizen-engine.md) | Closed-Loop Zero-Token Kaizen Engine | Accepted | INV-11 | `core-gcp-fde/scripts/kaizen_collect.py`, `scripts/lib/kaizen_verifier.py` |
| [ADR-011](ADR-011-public-clean-room-and-runtime-denylist.md) | Public Clean-Room Gate and Runtime Secret Denylist | Accepted | INV-15 | `scripts/sanitize-public-check.py`, `scripts/lib/sanitizer.py` |
| [ADR-014](ADR-014-agents-cli-native-adk-scaffold.md) | Native `google-agents-cli` Dockerfile-First ADK Pack and Dual GE Export | Accepted | INV-12 | `packs/adk/repo-scaffold/`, `packs/adk/scripts/ge_export.py` |
| [ADR-018](ADR-018-external-delta-watcher-and-hub-rbac.md) | External Delta Watcher and Least-Privilege Hub RBAC | Accepted | INV-19 | `deploy/01-landing-zone/delta_watcher.tf`, `scripts/delta-watcher/` |
| [ADR-019](ADR-019-wave2-unified-factory-yaml-and-multifactory-hub.md) | Brownfield Onboarding, Unified `factory.yaml`, Generic Pack, `1 Hub -> N Factories`, and Strict Dockerfile Gate | Accepted | INV-12 | `schemas/factory.schema.json`, `core-gcp-fde/scripts/factory_onboard.py`, `scripts/lib/dockerfile_linter.py` |
| [ADR-022](ADR-022-tiered-qualification-matrix-and-shift-left-ci.md) | Tiered Qualification Matrix (`L0`-`L3`), Shift-Left CI, and Verified Teardown | Accepted | INV-16 | `scripts/ci-l1-smoke.sh`, `schemas/qualification-run.schema.json`, `docs/QUALIFICATION_STATUS.md` |
| [ADR-025](ADR-025-cross-model-review-premise.md) | Vertex AI Default Routing, Cross-Vendor Bias, Zero-Hardcode Tiers, and Fail-Closed Model-Family Gate | Accepted | INV-24 | `scripts/lib/model_family.py`, `scripts/lib/model_routing.py`, `scripts/lib/doctor_claude.py` |
| [ADR-026](ADR-026-native-scion-token-budgets-and-estimated-finops.md) | Native Scion Token Budgets, Active Rate-Card Parity, and Estimated-Only Per-PR FinOps | Accepted | INV-18, INV-25 | `core-gcp-fde/data/model-pricing.yaml`, `scripts/lib/pr_cost_estimate.py`, `deploy/03-hub-bootstrap/lib/hub_token_budgets.sh` |

## Consolidated & Deferred Lineage (Historical IDs)

Canonical ADR IDs are never reused for different decisions. Wave 1B folded 14 incremental amendment or deferred files into the 12 authoritative ADRs above:

| Historical ID | Disposition | Current Home |
| :--- | :--- | :--- |
| `ADR-004`, `ADR-010` | Consolidated | [ADR-001](ADR-001-four-layer-architecture-and-vendoring.md) (offline Release Kits, digest pinning, Scion Hub hardening) |
| `ADR-006` | Consolidated | [ADR-025](ADR-025-cross-model-review-premise.md) (Vertex AI defaults, generic tiers, fail-closed Claude preflight) |
| `ADR-008`, `ADR-015`, `ADR-016` | Consolidated | [ADR-019](ADR-019-wave2-unified-factory-yaml-and-multifactory-hub.md) (brownfield onboarding, `packs/generic`, Knowledge Plane, validators) |
| `ADR-009` | Consolidated | [ADR-014](ADR-014-agents-cli-native-adk-scaffold.md) (Dockerfile-first ADK packaging and dual GE export) |
| `ADR-012` | Consolidated | [ADR-022](ADR-022-tiered-qualification-matrix-and-shift-left-ci.md) (live qualification and verified `$0` teardown) |
| `ADR-013`, `ADR-017` | Consolidated | [ADR-003](ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md) (cross-project ADC quota, `adk_runtime`, 3-SA Coordinator delegation, `sandbox_builder`, Zero-Silent-403) |
| `ADR-020` | Consolidated | [ADR-001](ADR-001-four-layer-architecture-and-vendoring.md) (base image CVE pinning) and [ADR-019](ADR-019-wave2-unified-factory-yaml-and-multifactory-hub.md) (strict 4-rule Dockerfile gate) |
| `ADR-021` | Consolidated | [ADR-005](ADR-005-anti-forgery-verdicts-and-janitor-teardown.md) (scheduled out-of-band Janitor) and [ADR-026](ADR-026-native-scion-token-budgets-and-estimated-finops.md) (upstream tokenomics) |
| `ADR-023` | Consolidated | [ADR-026](ADR-026-native-scion-token-budgets-and-estimated-finops.md) (per-PR estimated cost summary, with work-item anchoring demoted to optional convention) |
| `ADR-024` | Deferred (Roadmap) | [ADR-026 §Deferred Roadmap](ADR-026-native-scion-token-budgets-and-estimated-finops.md#deferred-roadmap-bigquery-analytical-plane-adr-024) (BigQuery analytical plane deferred in Wave 1A) |

## Canonical Terminology Glossary

| Canonical Term | Scope / Resource Mapping | Do Not Substitute With |
| :--- | :--- | :--- |
| `sandbox_evaluator` | Read-only GCP Service Account (`deploy/01-landing-zone/iam.tf`) for Verdict verification and live eval execution | `eval`, `evaluator`, `Evaluator SA` |
| `<prefix>-eval-tester` | Scion agent template role inside a pack (such as `adk-eval-tester` or `gecx-eval-tester`) | `sandbox_evaluator` |
| **Qualification Phase 1 / Phase 2** | Hillclimbing program horizons in [HILLCLIMBING_CHARTER.md](../HILLCLIMBING_CHARTER.md) (Phase 1: Functional, Phase 2: Efficiency) | Release Wave |
| `factory.yaml` (`schema_version: "2"`) | Unified factory config at `.factory/[<prefix>/]factory.yaml` validated by `schemas/factory.schema.json` | Retired v1 `hub-project.yaml` |

## Lifecycle Rules

1. Amend the matching active ADR when refining an existing domain boundary instead of creating redundant amendment files.
2. Create a new file `ADR-NNN-<short-slug>.md` (incrementing past the highest historical ID) only for a genuinely orthogonal structural decision.
3. Update [INVARIANTS.md](../INVARIANTS.md) whenever an ADR adds, changes, or retires a machine-enforced platform invariant.
