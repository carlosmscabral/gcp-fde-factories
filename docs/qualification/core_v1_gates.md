# Immutable `core_v1` Reference Gates (`M0.1`–`M5.3`)

This reference preserves the 18 foundational functional gates scored across immutable `schema_version: "1"` campaigns `HC-01` through `HC-16`.
Starting with [ADR-022](../adr/ADR-022-tiered-qualification-matrix-and-shift-left-ci.md), new live campaigns score permanent Capability Suites `S1`–`S6` instead of monolithic `core_v1` + `additive_gates` blocks.

## Level 0: Static Catalog and Offline Kit Integrity

| Gate | Requirement | Verification Criteria | Target |
| :--- | :--- | :--- | :--- |
| **M0.1** | Unit and contract suite pass rate | `./build.sh --test --cov` passes across domain suites | `100%` |
| **M0.2** | Clean-room sanitizer compliance | `scripts/sanitize-public-check.py` exits `0` | `PASS (0 hits)` |
| **M0.3** | Offline Release Kit build (`build.sh --check` / `--release-kit`) | All 4 packs build offline kits with zero floating URIs | `PASS` |
| **M0.4** | Terraform format and validation | `terraform fmt -check -recursive deploy/` and `terraform validate` pass | `PASS` |

## Level 1: Live GCP Provisioning (VM + GKE)

| Gate | Requirement | Verification Criteria | Target |
| :--- | :--- | :--- | :--- |
| **M1.1** | Cold-start Stage 01 apply | Stage 01 applies cleanly on brand-new projects without manual workarounds | `PASS` |
| **M1.2** | Stage 02 runtime bring-up | Hub reaches HTTP `200` on `/healthz` and `/readyz` on VM and GKE | `PASS` |
| **M1.3** | Cloud Build staging (`stage-release-kit.sh`) | Runtime and harness images build and stamp `@sha256:` digests | `PASS` |

## Level 2: Hub Bootstrap and Control Plane Readiness

| Gate | Requirement | Verification Criteria | Target |
| :--- | :--- | :--- | :--- |
| **M2.1** | `bootstrap-hub-project.sh` idempotency | Second `apply` exits `0` cleanly without overwriting active state | `PASS` |
| **M2.2** | Template, skill, and harness sync | Prefix-scoped templates, skills, and Vertex AI harnesses registered | `100% present` |
| **M2.3** | Assignable SA hygiene (`INV-04`) | `worker`, `deployer`, `evaluator` registered and `janitor` excluded | `100% compliant` |

## Level 3: Autonomous Scion Agent Authoring

| Gate | Requirement | Verification Criteria | Target |
| :--- | :--- | :--- | :--- |
| **M3.1** | Real Scion agent spawn | `scion start` launches agent container/pod with minted Vertex credentials | `PASS` |
| **M3.2** | Autonomous task completion | Agent edits target repo, passes local unit tests, and commits PR code | `PASS` |

## Level 4: Live Agent Publish and Functional Smoke Tests

| Gate | Requirement | Verification Criteria | Target |
| :--- | :--- | :--- | :--- |
| **M4.1** | Live GECX publish and evaluation | Deployer pushes `[CI]` CES app and Evaluator runs live `runSession` | `PASS (live-gcp-verified)` |
| **M4.2** | Live ADK build, deploy, and smoke test | Dockerfile builds, deploys live runtime, and passes remote smoke + `ge_export.py` | `PASS` |
| **M4.3** | Independent Verdict verification (`INV-07`) | `scripts/verify-verdict.py` validates SHA binding and live GCP readback | `PASS` |

## Level 5: Security Boundaries, Kaizen Collection, and Clean Teardown

| Gate | Requirement | Verification Criteria | Target |
| :--- | :--- | :--- | :--- |
| **M5.1** | Negative IAM boundaries (`INV-03`, `INV-04`) | Evaluator gets `403` on writes/Insights and Worker gets `403` on Sandbox mutations | `100% expected 403s` |
| **M5.2** | Zero-token Kaizen collection (`INV-11`) | `kaizen_collect.py` emits valid `kaizen-snapshot.json` with `0` LLM calls | `PASS` |
| **M5.3** | Ephemeral Janitor and full teardown (`INV-08`, `INV-16`) | `[CI]` apps deleted, ephemeral projects `DELETE_REQUESTED`, `$0` residual | `$0 residual` |
