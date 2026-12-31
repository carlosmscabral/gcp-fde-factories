# Architectural Invariants

This document lists the 12 non-negotiable platform invariants enforced by `gcp-fde-factories`.
Every active invariant traces to an Architecture Decision Record under [docs/adr/](adr/README.md), an enforcing code path, and an automated test.
Canonical invariant IDs are never reassigned. If a change breaks an active invariant, fix the code or update the linked ADR before merging.

## Active Platform Invariant Registry (12 Invariants)

| ID | Invariant | ADR | Enforcement Code | Automated Test |
| :--- | :--- | :--- | :--- | :--- |
| INV-01 | Offline self-contained kits, digest-pinned images, and pinned fail-closed Hub | [ADR-001](adr/ADR-001-four-layer-architecture-and-vendoring.md) | `compat.yaml`, `scripts/lib/release_kit.py`, `deploy/02-factory-runtime/lite-vm/cloud-init.tftpl`, `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` | `tests/catalog_governance/test_release_kit_and_packs.py`, `tests/stage02_runtime/test_container_hardening.py`, `tests/stage03_bootstrap/test_skill_versioning_and_reconcile.py` |
| INV-03 | Additive IAM only, Zero-PII explicit custom roles, and decoupled stage contracts | [ADR-002](adr/ADR-002-three-stage-deployment-and-project-topologies.md), [ADR-003](adr/ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md) | `deploy/01-landing-zone/iam.tf`, `deploy/01-landing-zone/iam_generic.tf`, `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` | `tests/stage01_terraform/test_iam_and_boundaries.py`, `tests/stage02_runtime/test_lite_vm_and_gke.py` |
| INV-04 | Split-SA isolation, Coordinator delegation, and Janitor exclusion | [ADR-003](adr/ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md) | `deploy/01-landing-zone/iam_inference.tf`, `deploy/01-landing-zone/iam_hub.tf`, `deploy/01-landing-zone/iam_adk_roles.tf`, `deploy/01-landing-zone/scheduled_janitor.tf`, `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` | `tests/stage01_terraform/test_iam_and_boundaries.py`, `tests/stage03_bootstrap/test_bootstrap_and_reconcile.py`, `tests/stage03_bootstrap/test_iap_sa_auth.py` |
| INV-07 | Anti-forgery Verdict readback, commit binding, and ephemeral `[CI]` Janitor | [ADR-005](adr/ADR-005-anti-forgery-verdicts-and-janitor-teardown.md) | `scripts/verify-verdict.py`, `scripts/lib/ci_gate.py`, `schemas/verdict.schema.json`, `packs/gecx/scripts/sandbox_janitor.py`, `packs/adk/scripts/sandbox_janitor.py`, `packs/generic/scripts/sandbox_janitor.py`, `deploy/01-landing-zone/scheduled_janitor.tf` | `tests/pack_runtimes/test_verdict_and_janitors.py`, `tests/onboarding/test_ci_gate_and_bootstrap_guard.py`, `tests/stage01_terraform/test_finops_and_scheduled_janitor.py` |
| INV-11 | Zero-token Kaizen collection and human-gated PRs | [ADR-007](adr/ADR-007-closed-loop-zero-token-kaizen-engine.md) | `core-gcp-fde/scripts/kaizen_collect.py`, `scripts/lib/kaizen_verifier.py` | `tests/kaizen/test_kaizen_collector_and_verifier.py` |
| INV-12 | Non-destructive brownfield onboarding, unified `factory.yaml`, and strict Day-0 validators | [ADR-019](adr/ADR-019-wave2-unified-factory-yaml-and-multifactory-hub.md) | `core-gcp-fde/scripts/factory_onboard.py`, `scripts/lib/onboard_validator.py`, `scripts/lib/dockerfile_linter.py`, `schemas/factory.schema.json`, `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` | `tests/onboarding/test_brownfield_scan_and_emit.py`, `tests/onboarding/test_factory_yaml_and_grill.py`, `tests/onboarding/test_knowledge_plane_and_dockerfile_lint.py`, `tests/stage03_bootstrap/test_shared_hub_template_limits.py` |
| INV-15 | Public clean-room sanitization and runtime secret denylist | [ADR-011](adr/ADR-011-public-clean-room-and-runtime-denylist.md) | `scripts/sanitize-public-check.py`, `scripts/lib/sanitizer.py`, `scripts/delta-watcher/watcher.py` | `tests/catalog_governance/test_schemas_cli_and_sanitizer.py`, `tests/delta_watcher/test_delta_watcher_hardening.py` |
| INV-16 | Tiered qualification (`L0`-`L3`), shift-left L1 smoke, and verified teardown | [ADR-022](adr/ADR-022-tiered-qualification-matrix-and-shift-left-ci.md) | `docs/HILLCLIMBING_CHARTER.md`, `scripts/ci-l1-smoke.sh`, `schemas/qualification-run.schema.json`, `scripts/lib/hillclimbing_matrix.py` | `tests/catalog_governance/test_qualification_dashboard.py`, `tests/stage02_runtime/test_container_hardening.py` |
| INV-18 | Zero-Silent-403 runtime audit and predefined observability IAM | [ADR-003](adr/ADR-003-zero-pii-custom-roles-and-split-sa-isolation.md) | `scripts/audit-silent-403.py`, `deploy/01-landing-zone/iam_adk_bindings.tf` | `tests/pack_runtimes/test_verdict_and_janitors.py`, `tests/stage01_terraform/test_iam_and_boundaries.py` |
| INV-19 | External Delta Watcher least privilege and anti-echo | [ADR-018](adr/ADR-018-external-delta-watcher-and-hub-rbac.md) | `deploy/01-landing-zone/delta_watcher.tf`, `deploy/modules/delta-watcher/main.tf`, `deploy/02-factory-runtime/lite-vm/delta_watcher.tf`, `scripts/delta-watcher/intake_filter.py` | `tests/delta_watcher/test_delta_watcher_core.py`, `tests/delta_watcher/test_delta_watcher_hardening.py` |
| INV-24 | Vertex AI default routing, zero-hardcode tiers, and fail-closed cross-model gate | [ADR-025](adr/ADR-025-cross-model-review-premise.md) | `scripts/lib/model_family.py`, `scripts/lib/model_routing.py`, `scripts/lib/doctor_gcp.py`, `deploy/03-hub-bootstrap/lib/hub_project_parser.py`, `core-gcp-fde/scripts/factory_onboard.py` | `tests/onboarding/test_cross_model_family_gate.py`, `tests/catalog_governance/test_release_kit_and_packs.py` |
| INV-25 | Declarative Scion native token budgets, rate-card parity, and estimated-only FinOps | [ADR-026](adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md) | `core-gcp-fde/data/model-pricing.yaml`, `scripts/lib/pr_cost_estimate.py`, `schemas/factory.schema.json`, `deploy/03-hub-bootstrap/lib/hub_token_budgets.sh`, `deploy/01-landing-zone/finops.tf` | `tests/kaizen/test_kaizen_unit_economics.py`, `tests/stage03_bootstrap/test_token_budgets_reconcile.py`, `tests/stage01_terraform/test_finops_and_scheduled_janitor.py` |

## Detailed Invariant Specifications

### INV-01: Offline Self-Contained Kits, Digest-Pinned Images, and Pinned Fail-Closed Hub

The repository must not vendor or fork upstream Scion Go source code.
`scripts/lib/release_kit.py` must copy every required `vendor/` and `core-gcp-fde/` policy, skill, schema, and script into each Release Kit with embedded per-file SHA-256 hashes in `manifest.json`, deterministic SemVer prerelease skill versions (`<base>-c<tree_sha256[:12]>`), pinned template role-skill URIs (`@<version>`), and a verifiable `skills.lock`.
Every `scion.tested` entry in root `compat.yaml` must pin a SHA-256 checksum, and Stage 02 default Scion versions must equal `scion.tested[0]`.
`deploy/03-hub-bootstrap/stage-release-kit.sh` and `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` must reject placeholder image refs, unpinned tags without `@sha256:`, and mixed lean CI images when harness images are required.
Every Terraform-managed container image (`iap_proxy_image`, `delta_watcher_image`, `scheduled_janitor_image`) must pin an immutable `@sha256:` digest.
Every Hub runtime must enable `policytroubleshooter.googleapis.com` and configure `default_gcp_identity_mode=block`, `default_agent_role=baseline`, `gcp_iam_check_mode=enforce`, and explicit Stage 02-to-Stage 03 `gcp_iam_deny_unknown_policy` propagation.

### INV-03: Additive IAM Only, Zero-PII Explicit Custom Roles, and Decoupled Stage Contracts

Terraform modules under `deploy/` must never use authoritative IAM resources (`google_project_iam_policy`, `google_project_iam_binding`).
Stage 02 and Stage 03 must consume explicit Stage 01 JSON outputs (`landing-zone-outputs.json`) instead of implicit `terraform_remote_state` lookups.
Every custom role across all `deploy/**/*.tf` files and every Hub RBAC role created by Stage 03 must list explicit permissions only.
No custom role may contain `*`, `contactcenterinsights.*`, or `ces.conversations.*`.
`worker`, `sandbox_deployer`, and `sandbox_evaluator` must use explicit `aiplatform.endpoints.predict` (`vertexInferencePredict`) on `inference_project_id` instead of broad `roles/aiplatform.user`.

### INV-04: Split-SA Isolation, Coordinator Delegation, and Janitor Exclusion

The factory must separate `worker`, `sandbox_deployer`, `sandbox_evaluator`, `sandbox_builder`, and `sandbox_janitor` duties across distinct Service Accounts.
Stage 01 (`deploy/01-landing-zone/iam_inference.tf` and `deploy/01-landing-zone/iam_hub.tf`) must restrict `coordinator` `roles/iam.serviceAccountUser` grants strictly to `{worker, sandbox_deployer, sandbox_evaluator}` and never grant it on `sandbox_janitor`, `release_builder`, or `sandbox_builder`.
The Scion Hub Service Account must never receive `roles/iam.serviceAccountTokenCreator` or GKE `roles/iam.workloadIdentityUser` on `sandbox_janitor`, and `bootstrap-hub-project.sh` must never register `sandbox_janitor` or `DEV`/`HML`/`PRD` identities on the Hub.
`hub_admin` must hold zero GCP project-level IAM roles, hold zero self-signing `roles/iam.serviceAccountTokenCreator` grants, never register as a Scion agent SA, and restrict its `roles/iam.serviceAccountUser` grants strictly to `local.assignable_sa_map`.
When `enable_sandbox_project` is `true`, `sandbox_builder` must write only to `sandbox_images` AR inside `sandbox_project_id` and hold zero write permissions on `hub_project_id` AR.

### INV-07: CI-Executed Anti-Forgery Gates, Full-SHA Binding, and Ephemeral `[CI]` Janitor

`INV-07` defaults `git_flow.ci_gate: auto` across all three packs (`generic`, `adk`, and `gecx`) to lightweight zero-WIF `l1-only` CI (`<pack>-l1-ci.yml`) and permits `l1-only`, `verdict-gate`, or `none` freely (`scripts/lib/ci_gate.py`). Opting into `verdict-gate` activates CI-executed Sandbox L2 verification (`verify-verdict`, `l2-adk-eval`, `l2-ces-eval`) whenever evals or `commands.e2e` exist, skipping L2 cleanly with a notice on early spikes that have zero eval files while enforcing SHA-bound anti-tamper protection once evals land on `main`.
Every 2-job gate workflow must isolate untrusted build and unit-test commands in Job 1 (`l1-ci`) with zero cloud WIF credentials and re-evaluate `detect-bootstrap` independently inside Job 2 before any PR code runs.
Protected edits to `.github/workflows/`, `.github/CODEOWNERS`, `.factory/factory.yaml`, `.factory/Dockerfile.customer`, `gecx-config.json`, or existing `evals/` files require SHA-bound maintainer approval (`verify-review --head-sha`), and break-glass labels (`no-verdict-approved`) refuse `--allow-same-author-admin` unconditionally.
`scripts/verify-verdict.py` and `core-gcp-fde/scripts/janitor_common.py` must bind ephemeral `[CI]` resources to the full 40-character `commit_sha`, verify all CES evaluation runs under an ephemeral app, and enforce `not_verifiable_in_sandbox` allowlists from the base branch.
Verdict Gate workflows may skip initial onboarding bootstrap PRs strictly when `vars.<PACK>_RUNTIME_IMAGE_DIGEST` is empty, base commit history is present with zero existing `factory.yaml` files, and the PR adds `factory.yaml` plus the exact pack gate workflow with onboarding-only files (including `.github/CODEOWNERS`).
Every ephemeral Sandbox app, optional `ReasoningEngine`, Cloud Run service, or optional Gemini Enterprise registration created by factory automation must carry the `[CI]` display-name prefix or `factory_ci=true` label, and Janitor scripts must delete only PR-bound or expired `[CI]` resources.
Stage 01 enables `enable_scheduled_janitor` by default whenever `enable_sandbox_project` is `true` (opt-out via `false`), executing a digest-pinned `@sha256:` Cloud Run v2 Job under `sandbox_janitor` while keeping `sandbox_janitor` excluded from Scion Hub registration (`INV-04`).

### INV-11: Zero-Token Kaizen Collection and Human-Gated PRs

`core-gcp-fde/scripts/kaizen_collect.py` must run with zero LLM calls and report explicit `sources_status` values (`ok`, `skipped`, `error`) for each telemetry source.
`scripts/lib/kaizen_verifier.py` must verify prior proposals against `schemas/kaizen-proposal.schema.json`.
The `kaizen-analyst` agent must open pull requests for human review and must never push directly to `main`.

### INV-12: Non-Destructive Brownfield Onboarding, Unified `factory.yaml`, and Strict Day-0 Validators

`core-gcp-fde/scripts/factory_onboard.py` must never move, rename, or delete existing customer files, and emitters must refuse symlink escapes, preserve existing `.factory/Dockerfile.customer*`, `.factory/knowledge/*`, `.factory/waves/wave-1.yaml`, and unmanaged or human-edited `.github/workflows/*` files, and print exact `git rm` commands for superseded factory-managed workflows instead of silent deletion.
All factories must validate unified `.factory/[<prefix>/]factory.yaml` against `schemas/factory.schema.json`, reject `${{` expressions in `commands.*`, and fail closed on retired v1 `.factory/hub-project.yaml` configs with explicit migration guidance.
`factory_onboard.py validate` and Stage 03 `apply` must enforce the 4-rule Dockerfile linter fail-closed unless `--advisory-dockerfile` is passed, enforce `AGENTS.md <= 6 KB`, and reject broken Knowledge Plane links, duplicate task IDs, or orphan `REQ-NNN` references.
Stage 03 `apply`, `overlay-sync`, and `rollback` must route project-scoped template sync through one unified renderer (stamping worker `max_*` limits on `existing_hub: true` while keeping `hub_role: full` orchestrators exempt). Stage 03 `apply` unsets legacy `defaultMax*` project clamps, while `rollback` restores the five Stage 03-managed project settings captured in `project_settings.json` (emitting a warning if a pre-backup `defaultMax*` clamp is restored, because `fde-factory doctor` fails shared-Hub projects with active clamps). Stage 03 must also filter synced templates by `roster.disabled_roles`, skip Sandbox SAs when `deploy_target` is `none`, omit `-w` on Coordinator start, and verify idempotency fail-closed via `scion --format json list`.

### INV-15: Public Clean-Room Sanitization and Runtime Secret Denylist

`scripts/sanitize-public-check.py` must exit `0` across all tracked files on every commit.
No customer names, personal project IDs, billing IDs, corporate email domains, or internal links may appear in tracked repository files.
Secret readers and HTTP adapters must strip whitespace, reject embedded CR/LF characters, and redact tokens before logging or returning HTTP errors.

### INV-16: Tiered Qualification (`L0`-`L3`), Shift-Left L1 Smoke, and Verified Teardown

Every change must pass `L0` domain unit suites and `L1` container and live Scion CLI checks (`scripts/ci-l1-smoke.sh`) before cloud spending.
Live GCP rounds (`L2` and `L3`) must qualify changed or stale Capability Suites (`S1`-`S6`) under [HILLCLIMBING_CHARTER.md](HILLCLIMBING_CHARTER.md), append a valid `schemas/qualification-run.schema.json` record to `docs/hillclimbing-runs.jsonl` with explicit `NOT_RUN` reasons, and sync `docs/QUALIFICATION_STATUS.md` via `scripts/render-hillclimbing-report.py`.
Every qualification run must delete all ephemeral cloud projects and containers after collecting evidence. It must delete or archive all ephemeral test repositories (tokens without `delete_repo` archive instead).

### INV-18: Zero-Silent-403 Runtime Audit and Predefined Observability IAM

Every live qualification round must run `scripts/audit-silent-403.py` across Hub, Inference, and Sandbox Cloud Logging streams to catch background `PERMISSION_DENIED` errors hidden behind HTTP `200` responses.
`scripts/audit-silent-403.py` must count gRPC status code `7` as a denial even when message text omits `PERMISSION_DENIED`, report intentional `--probe-principal` checks separately, and separate GKE bootstrap platform denials (`kubelet-nodepool-bootstrap`, `kube-system`, `gmp-system`) from workload namespace denials.
Stage 01 Terraform (`deploy/01-landing-zone/iam_adk_bindings.tf`) must bind official Google Cloud predefined observability roles (`roles/cloudtrace.agent`, `roles/logging.logWriter`, `roles/monitoring.metricWriter`, `roles/browser` on `adk_runtime`, plus `roles/logging.viewer` on `sandbox_deployer`).

### INV-19: External Delta Watcher Least Privilege and Anti-Echo

The Hub-side `delta-watcher-messenger` custom RBAC role created by `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` must grant strictly `agent.message` and `agent.read`.
Stage 02 (`deploy/02-factory-runtime/lite-vm/`) must emit `server.auth.default_user_role` defaulting to `viewer` (in both IAP and non-IAP modes, required to be `viewer` when `enable_delta_watcher` is `true` or `delta_watchers` is non-empty), reject orphan `oidc_allowed_sa_emails` without `oidc_allowed_gcp_projects` or an enabled Delta Watcher, and pin `allowed_emails` to `delta_watcher_sa_email` when any Delta Watcher is enabled and `oidc_allowed_gcp_projects` is empty. Stage 03 (`deploy/03-hub-bootstrap/lib/hub_reconcile.sh`) must idempotently demote active `*.gserviceaccount.com` Delta Watcher users from `member` to `viewer` fail-closed before binding `delta-watcher-messenger` and during `intake.enabled = false` opt-out (`Q10-F7`).
The External Delta Watcher portable Cloud Run v2 Job (`deploy/modules/delta-watcher/main.tf`, instantiated by `deploy/02-factory-runtime/lite-vm/delta_watcher.tf` in singleton or mutually exclusive `delta_watchers` `for_each` mode and reusable on HA GKE) must route Hub wakes through private VPC egress (`PRIVATE_RANGES_ONLY`), expose zero inbound HTTP listener, and run a digest-pinned `@sha256:` container image. Multiple watchers on one Hub share `delta_watcher_sa_email` (logical isolation across cursors and scopes, not IAM isolation). When `2` or more watchers share one repository (including paused entries), every watcher must declare a distinct non-empty ASCII `scope_label` and `config_path`, pass `--sibling-contract=1`, and enforce exact-one sibling scope matching and cross-scope PR gating fail-closed.
`scripts/delta-watcher/intake_filter.py` must dispatch new issues only on explicit `factory:ready` opt-in, normalize untrusted text with NFKC before stripping invisible Unicode characters and HTML comments, fail closed on truncated label pages, ignore `HEAD` overrides of a pinned env `scope_label`, and suppress comments carrying `<!-- scion-factory -->` (including spacing, casing, NFKC, and HTML-escaped variants) at zero LLM tokens.

### INV-24: Vertex AI Default Routing, Zero-Hardcode Tiers, and Fail-Closed Cross-Model Gate

All default harness configurations (`core-gcp-fde/harness-configs/antigravity-vertex.yaml`, `core-gcp-fde/harness-configs/claude-vertex.yaml`) must route inference through Vertex AI with generic model tiers (`extra-large`, `large`, `medium`, `small`) and zero hardcoded model version strings in presets, templates, or scaffolds.
If `cross-vendor` or any `claude-vertex` role is configured while `harnesses.claude_model_garden_enabled` is `false`, `scripts/lib/model_routing.py` and `deploy/03-hub-bootstrap/parse_hub_project.py` must fail closed, and `ANTHROPIC_VERTEX_PROJECT_ID` must derive deterministically from `inference_project_id`.
If `diversity_profile` is `cross-vendor`, every reviewer role (`code-reviewer`, `security-auditor`) must resolve to another vendor than every author role (`default`, `developer`, `architect`, `test-engineer`). If `diversity_profile` is `cross-model`, every reviewer role must resolve to another model family.
`scripts/lib/model_family.py` must resolve tiers strictly through root `compat.yaml` `models.tier_aliases`, `scripts/lib/doctor_gcp.py` must verify Claude readiness at `$0`, and Coordinators must take every spawn model from `factory_onboard.py routing` (blocking on non-zero exit).

### INV-25: Declarative Scion Native Token Budgets, Rate-Card Parity, and Estimated-Only FinOps

Every active model ID pinned in root `compat.yaml` (`models.*` and `models.tier_aliases.*`) must resolve through `scripts/lib/pr_cost_estimate.py` against `core-gcp-fde/data/model-pricing.yaml`, leaving unrelated SKU siblings (`-lite`, `-image`) unpriced (`null`).
If a repository defines `limits.token_budgets`, Stage 03 (`deploy/03-hub-bootstrap/lib/hub_token_budgets.sh`) must reconcile `llm_tokens_per_project_day`, `llm_tokens_per_project_month`, and `usageUnmeasuredPolicy` idempotently onto the target project UUID with `If-Match` retry and visible HTTP `403` diagnostics (`INV-18`).
Stage 01 (`deploy/01-landing-zone/finops.tf`) must not provision `google_billing_budget`, orphan Pub/Sub budget alert topics, or billing-triggered IAM revokers.
`core-gcp-fde/scripts/kaizen_collect.py` and `core-gcp-fde/scripts/pr_unit_economics.py` must collect optional native `scion usage` telemetry cleanly, degrade to `null` when unavailable, and state explicitly that all USD figures are public Vertex AI list-price estimates only (`public_list_estimate_not_invoice`).

## Optional Conventions & Pack-Specific Contracts

Items below are intentionally not cross-platform invariants. They remain supported conventions, pack contracts, or deferred roadmap records:

- **Structured GitHub Issue Commentary (Default-On Convention, Opt-Out via `intake.post_issue_updates: false`):** On `native_github` repositories, Coordinators and delegated Depth-3 issue owners follow `core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md` Rule 8 (1 deduplicated kickoff comment plus bounded milestone updates with `<!-- scion-factory -->`), re-reading `intake.post_issue_updates` from `.factory/[<prefix>/]factory.yaml` before posting and degrading silently on `false`, `best_effort`, Q&A-only turns, or denied `gh` scope ([ADR-018](adr/ADR-018-external-delta-watcher-and-hub-rbac.md)).
- **Work-Item Anchoring & Per-PR Cost Breakdown (Optional Convention, formerly `INV-22`):** Teams that want per-Issue and per-PR token breakdowns can anchor code tasks to `issue-<N>`, `pr-<M>`, or `wave-<W>-<K>` and pass `--role baseline --label work_item=<id> --label work_phase=<phase>` on child spawns (`core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md` Rule 7, `ADR-026`). Unlabeled agents roll cleanly into `unattributed_overhead`, optional `issue_number` fields in Verdicts never block passing PRs, and PR cost comments always carry `<!-- scion-factory -->` (`INV-19`).
- **ADK Pack Packaging & Optional GE / Agent Engine Export (Pack Contract, formerly `INV-13`):** Enforced specifically for `packs/adk` by [ADR-014](adr/ADR-014-agents-cli-native-adk-scaffold.md) and `tests/pack_runtimes/test_adk_pack_and_agent_engine.py` (non-root `agents-cli` Dockerfile layout, zero `cloudpickle`, CI-executed `agents-cli eval run` with legacy `adk eval` Day-2 fallback, and 100% optional Vertex AI Agent Engine or Discovery Engine `v1alpha` Gemini Enterprise export when `ge_manifest.json` is present).
- **BigQuery Analytical Plane (Deferred Roadmap, formerly `INV-23`):** Deferred to the future roadmap in Wave 1A. Guardrails are preserved in [ADR-026 §Deferred Roadmap](adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md#deferred-roadmap-bigquery-analytical-plane-adr-024).

## Consolidated Invariant Lineage

| Historical ID | Disposition | Current Home |
| :--- | :--- | :--- |
| `INV-02` | Consolidated | `INV-03` (additive IAM and explicit JSON stage contracts) |
| `INV-05`, `INV-06`, `INV-14` | Consolidated | `INV-01` (offline kit checksums, `@sha256:` image pinning, pinned fail-closed Hub) |
| `INV-08` | Consolidated | `INV-07` (`[CI]` naming prefix and Janitor TTL teardown) |
| `INV-09`, `INV-10` | Consolidated | `INV-24` (Vertex AI default routing, zero-hardcode tiers, fail-closed Claude preflight) |
| `INV-13` | Reclassified | Pack-specific contract for `packs/adk` ([ADR-014](adr/ADR-014-agents-cli-native-adk-scaffold.md)) |
| `INV-17` | Consolidated | `INV-12` (`packs/generic`, symlink/zero-clobber safety, roster filtering, safe Coordinator start) |
| `INV-20` | Consolidated | `INV-04` (3-SA Coordinator delegation and `sandbox_builder` isolation) |
| `INV-21` | Consolidated | `INV-07` (scheduled out-of-band Janitor) and `INV-25` (upstream-first FinOps tokenomics) |
| `INV-22` | Demoted | Optional Convention above (work-item anchoring and per-PR cost breakdown, [ADR-026](adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md)) |
| `INV-23` | Deferred | Deferred Roadmap in [ADR-026](adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md#deferred-roadmap-bigquery-analytical-plane-adr-024) (BigQuery analytical plane) |
