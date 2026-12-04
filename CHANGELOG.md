# Changelog

All notable releases of `gcp-fde-factories` are documented in this file.
Releases use semantic versioning paired with alphabetical Brazilian beef-cut codenames.

## [Unreleased]

### L0–L3 Live Cross-Vendor Qualification (`Q-2026-12-04-05`, `ADR-025` Live Proof)
- **Full `L0`–`L3` live cross-vendor proof (`S1`–`S6` 6/6 `FRESH`):** Verified `ADR-025` / Charter §8.2 live on two parallel topologies sharing one persistent Claude-enabled Inference project (`existing_inference_predict_role_id`), with zero hardcoded model IDs in `.factory/factory.yaml`, `$0` live `fde-factory doctor` Claude preflight, `INV-18` `0` unexpected denials across all 4 projects, and verified `$0` teardown.
  - **`BM-GENERIC-01` (`S1` + `S5`):** Pass@1 in `18.8 min` (`78` calls / `0` errors) — Google `gemini-4-neon-high` (`i1-dev`) opened PR `#2` and Anthropic `claude-opus-5-5` (`i1-rev-1`, `8/8` mutants killed + `i1-sec-1`) approved blind; `pr_unit_economics.py` joined Gemini and Claude rows; `Q04-B-F1`, `Q04-B-F2`, `Q04-B-F4`, and `INV-19` all confirmed live on Attempt 1.
  - **`BM-ADK-01` (`S2` + `S3` + `S4` + `S6`):** Pass@1 in `7.05 min` (`26` calls / `0` errors) — Google `gemini-4-neon-high` (`bm-adk-01-dev`) opened PR `#1` and Anthropic `claude-opus-5-5` (`bm-adk-01-rev`, `4/4` mutants killed) approved blind; unmodified `adk_sandbox_gate.py`, BigQuery 2x idempotent export, `S3` CES `v1beta` (`Q04-A-F1`), `S4` Shielded GKE `1.36.4`, and `Q04-A-F4` (`191` GKE bootstrap denials cleanly separated) all passed.
- **Live escapes fixed & locked with regression tests:**
  - `Q05-F1`: fixed `KeyError: 'project_var'` in `scripts/lib/doctor_gcp.py` (`check_post_hub_readiness`) when Stage 01 reuses `existing_inference_predict_role_id` (`tests/onboarding/test_cross_model_family_gate.py`).
  - `Q05-F2` (**showstopper**): stripped trailing whitespace and rejected embedded CR/LF in `scripts/delta-watcher/adapters/github.py` for Secret Manager `GITHUB_TOKEN`, and added `redact_secrets()` in `scripts/delta-watcher/server.py` so bearer/GitHub/Google tokens never leak into Cloud Logging or HTTP `409`/`502` payloads (`tests/delta_watcher/test_delta_watcher_hardening.py`).
  - `Q05-F3`: replaced stale hardcoded `PACK_DEFAULT_VERSIONS` (`0.5.0`/`0.6.0`) with zero-dependency `default_pack_version()` reading `packs/<pack>/compat.yaml` in `scripts/lib/onboard_roles.py` (`tests/onboarding/test_cross_model_family_gate.py`).
- **Empirical observations documented:** `Q05-N1` (Stage 01 P4SA pre-grants eliminated mid-request `SetIamPolicy` events, yet minimal manual REST `v1beta1` Agent Engine deploys still hit `code 13` before `agentplatform` SDK succeeded — keep retry + SDK guidance in `deploy/ENTERPRISE_PREREQUISITES.md`) and `Q05-N2` (`audit-silent-403.py --principal-filter` shared-project `--allowlist` guidance).

### Cross-Vendor Default Bias, Zero-Hardcode Tiers & Fail-Closed Model-Family Gate (`ADR-025`, `INV-24`, `Q04-B-F3`)
- **Zero hardcoded model strings in presets & scaffolds:** `cross-vendor` (Gemini `extra-large` writes + Anthropic Claude `large` on Vertex AI Model Garden reviews) is now the recommended platform profile in `/grill-me`, `factory_onboard.py wizard`, Blueprint Summary, and docs. Customers restricted to 1P Gemini get an explicit zero-hardcode fallback to `cross-model` (`extra-large` author vs `medium` reviewer across distinct Gemini families) or `single-family`.
- **Guided Claude enablement + zero-token `$0` live preflight:** interactive onboarding pauses with an explicit 3-step Model Garden + Org Policy checklist (`constraints/vertexai.allowedModels`, `allowedPartnerModelFeatures`) when Claude is not yet enabled, or lets the operator switch to 1P Gemini cleanly. `fde-factory doctor --mode pre-hub` / `post-hub` (`scripts/lib/doctor_claude.py`) now verifies Claude availability live at zero tokens (`$0`) alongside v1/v2 Org Policy allowlist evaluation.
- **Fail-closed model-family gate & spawn resolver:** `scripts/lib/model_family.py` resolves tiers via `compat.yaml` `models.tier_aliases` (verified against the pinned Scion binary in L1 CI) and blocks collisions across onboarding, `validate`, Stage 03 parser/renderer, and the new `factory_onboard.py routing --role <role>` spawn resolver called by coordinators before every `scion start`. The runtime image ships `/opt/gcp-fde/compat.yaml`.
- **Shared persistent Inference project support:** Stage 01 adds optional `existing_inference_predict_role_id` so multiple factories or live qualification runs can safely share one persistent Inference project with Claude already enabled (zero `409` or 7-day IAM soft-delete collisions), paired with `scripts/audit-silent-403.py --principal-filter`.
- **Upgrade note for deployed Hubs:** pre-ADR-025 `cross-model` configs with `code-reviewer: large` now fail `validate` and Stage 03 `apply`. Re-run `factory_onboard.py emit` (upgrades untouched presets to `medium`) or switch to recommended `cross-vendor`, then re-run Stage 03.

### L0–L3 Release Matrix (`Q-2026-12-03-04`, PR `#34`)
- Full `L0`–`L3` qualification on 2 parallel ephemeral topologies: 6/6 Capability Suites `S1`–`S6` `FRESH`, `BM-ADK-01` and `BM-GENERIC-01` Pass@1, live GitHub Actions WIF BigQuery export, `INV-18` 0 unexpected denials, and `$0` teardown.
- Fixed 9 live escapes with regression tests: CES `errorCount` fail-closed verdicts (`Q04-A-F1`), `INV-18` GKE bootstrap RBAC denials reported separately (`Q04-A-F4`), Vertex AI service-agent pre-grants (`Q04-A-F3`), Delta Watcher `scaling` drift (`Q04-B-F1`), coordinator spawns outside the Git checkout (`Q04-B-F2`, `WK-007`), the gh 2.46 `run_gh_json` shim (`Q04-B-F4`), and documentation fixes (`Q04-A-F2`, `Q04-B-F5`).

### Opt-In BigQuery Analytical Plane (`ADR-024`, `INV-23`, Issue `#30`, `Q-2026-12-03-03`, PR `#33`)
- Added the opt-in Stage 01 BigQuery dataset, tables, and views with a dedicated no-delete `analytics_writer` Service Account, Zero-PII column allowlists, idempotent `MERGE` loads, `bq_export.py`, and `--export-bq` on `kaizen_collect.py` and `verify-verdict.py`, plus `prereqs` and `doctor` parity. Qualified live in `Q-2026-12-03-03`.

### Work-Item Anchoring & Upstream-First Per-PR Tokenomics (`ADR-023`, `INV-22`, Issue `#22`, `Q-2026-12-03-02`)
- **Mandatory Work-Item Anchoring (`INV-22`):** Enforced canonical `work_item` (`issue-<N>`, `pr-<M>`, or `wave-<W>-<K>`) anchoring across Delta Watcher (`[work_item=issue-<N>]` wakeup lines), Scion Web Chat (creating/requiring tracking Issues without `factory:ready` to prevent double-dispatch), and Wave-1 with an explicit pure Q&A carve-out, `Closes #<N>` PR linking, and `--role baseline --label work_item=... --label work_phase=...` on every non-orchestrator worker `scion start`.
- **Zero-Token Per-PR Unit Economics (`pr_unit_economics.py` & `kaizen_collect.py`):** Added upstream-first rollup joining `scion usage --by agent,model --limit 500 --json` with `scion --format json list --deleted --count 500 --sort created --reverse` and open/merged GitHub PRs into `unit_economics.by_work_item[]` (`build`/`review`/`rework`/`eval_deploy` phases vs. `unattributed_overhead`), clean-room public Vertex AI GA rate card (`core-gcp-fde/data/model-pricing.yaml`, `pricing_basis: "public_list_estimate_not_invoice"`), honest `null` preservation for `calls_only`/unpriced models, optional non-blocking `issue_number` + `tokenomics_summary` in `schemas/verdict.schema.json` across all 3 pack gates, and `<!-- scion-factory -->` PR Markdown summaries (`INV-19` safe).
- **Cross-Vendor Adversarial Audit & Live Qualification (`Q-2026-12-03-02`):** Completed adversarial review (`Gemini` author -> `Claude Opus 5.5 High` reviewer; 100% of `2 Critical / 8 High / 9 Medium / 8 Low` remediated, closing `C2` with sanitized `v0.4.0-preview.5` golden fixtures under `canaries/scion/fixtures/`). Executed live `L2_pr_merge` qualification `Q-2026-12-03-02` refreshing `S1` (`packs/generic` + autonomous `BM-GENERIC-01` Pass@1 in `10.5 min`, `1` cross-model review round, `4/4` mutation probes killed, Verdict PASS + forged SHA rejected), `S5` (private Cloud Run Delta Watcher `[work_item=issue-1]` wakeup + `INV-19` zero echo loop + live host & in-container `--role baseline` `usage`/`list --deleted` join), and `S6` (`--role baseline` `HTTP 403` on `project:agent:create`, `10/10` Policy Troubleshooter checks, `/opt/*` read-only immutability, `INV-18` `0` unexpected denials) with `$0` residual teardown (**6/6 suites `FRESH`**). Locked 4 live escapes (`Q02-F1` `harness_renderer.py` missing `import re`, `Q02-F2` `server.hub.soft_delete_retention 168h` in `platform-init`, `Q02-F3` explicit `--role baseline` on non-orchestrator workers, `Q02-F4` `max(github_reviews, review_phase_agents)` + `--project` forwarding in `collect_control_plane`).

### Qualification & Benchmarks (`ADR-022`, `Q-2026-12-03-01`)
- Implemented tiered GCP qualification (`L0`–`L3`), permanent Capability Suites (`S1`–`S6`), Ledger Schema v2 (`schemas/qualification-run.schema.json`), and live Freshness Matrix in `docs/hillclimbing-dashboard.html`.
- Standardized reproducible Phase 2 Agent Quality Benchmarks (`canaries/benchmarks/tasks.yaml`: `BM-GENERIC-01`, `BM-ADK-01`, `BM-GECX-01`) with `canaries/benchmarks/check_benchmark_catalog.py` and ledger `task_id` validation.
- Debuted Ledger Schema v2 with live `L3_quality_benchmark` qualification **`Q-2026-12-03-01`** on `scion v0.4.0-preview.5`, refreshing `S2` (ADK / Agent Engine + live `BM-ADK-01` Pass@1 in `4.1 min`, `0` review rounds, `7/7` pytest, H3 `sandbox_builder`, Agent Registry, `VERDICT PASS`, Janitor sweep to `0`), `S3` (GECX / CES `v1beta` `runSession` + `GOLDEN` `evaluationRuns` + split-SA `403` + `VERDICT PASS` + Janitor sweep to `0`), `S4` (Shielded HA GKE `1.36.4`, custom-VPC Filestore CSI RWX, `4/4` WI STS pods), and `S6` (`8/8` `403` probes, `8/8` Policy Troubleshooter `actAs`, `INV-18` `0` unexpected denials), bringing all **6/6 suites to `FRESH`** with `$0` residual teardown.

### Enterprise Prerequisites, Automated Upstream Sync & Onboarding UX (Issues `#1`, `#6`, `#19`)
- **Issue `#6`:** Added `fde-factory prereqs` (least-privilege Customer Access Request + `stage01.suggested.tfvars` generator) and multi-mode `fde-factory doctor` (`pre-hub`, `post-hub`, `delta`); verified live in `Q-01` and locked live escapes `Q01-F1` (skip localhost `scion doctor` in cloud modes without `--hub`) and `Q01-F2` (downgrade remote-Hub local-only `runtime.docker` fail to `warn` when remote Hub `platformHealth` passes).
- **Issue `#1`:** Added `scripts/sync-upstreams.py` / `fde-factory sync-upstreams`, weekly `.github/workflows/upstream-drift-watch.yml`, two-stage upgrade runbook (`docs/UPGRADE_AND_MAINTENANCE.md`), and `[CATALOG-CANDIDATE]` distillation in `gcp-kaizen-analyst`.
- **Issue `#19`:** Added post-onboarding interactive TUI (`factory_onboard.py wizard`), unified diff preview (`emit --dry-run --preview`), and interactive confirmation (`emit --interactive`) with zero third-party dependencies.
- Bumped `packs/adk/repo-scaffold/agents-cli-manifest.yaml` `acli_version` from `1.15.0` to `1.16.0` to match `packs/adk/Dockerfile`.

## [0.8.0] — 2026-12-01 (`cupim`)

### Upstream & Compatibility
- Bumped **Scion** pin to `v0.4.0-preview.5` (`sha256:156b3fe2...`, `downgrade_floor: nightly-20261129`, retaining `v0.4.0-preview.4` in `scion.tested` and retiring `v0.4.0-preview.3` + `WK-005`).
- Synced `vendor/agent-team/` to `94e41614c8a679b4e59b1967f7a5c53229506556` (+24 upstream commits, Rounds 10–11 SEP & code-review updates).
- Synced `vendor/agents-cli/` and `packs/adk/Dockerfile` to `google/agents-cli v1.16.0` (`ea7a3c9003d11514c5ba5a46a7ceaffb333e5b76`).
- Reclaimed `+336` lines of context headroom on `adk-coordinator` (`1,060 / 1,800` lines).

### Security & Reliability
- Replaced raw workflow `curl -X DELETE` teardown calls with SSRF-safe, `[CI]`/`factory_ci=true`-verified `sandbox_janitor.py --apply` across `gecx`, `adk`, and `generic`.
- Implemented live Cloud Run v2 provenance verification for `packs/generic` (`verify_generic_live`) and safe resource path validation across all packs.
- Hardened `packs/{adk,gecx}/Dockerfile` (`/opt/*` root-owned `a+rX,go-w` + `0555`), pinned `base.Dockerfile` and `delta-watcher/Dockerfile` base images by `@sha256` digest, and pinned all GitHub Actions workflows to 40-char commit SHAs.
- Hardened `lite-vm/cloud-init.tftpl` (`set -eu`, `mktemp -d`, daily SQLite backup timer, weekly Docker prune timer) and `delta-watcher` (`max_instance_request_concurrency = 1`, `409 tick_in_progress` lock, thread-local caches, stdlib 429/5xx HTTP retry, fail-closed empty `author_association`).
- Added 3-tier `packs/generic` `deploy_target` (`none` default, `cloud-run`, `custom` with optional `commands.teardown`).

### Features & Architecture
- **F1:** Added installable `fde-factory` CLI (`pyproject.toml`) with `fde-factory doctor` composing native `scion doctor --format json` plus factory contract/GCP Org Policy diagnostics.
- **F2 (`ADR-021`, `INV-21`):** Reconstructed FinOps upstream-first — delegated real-time run/token controls to Scion native limits and `tokenomics.usage_ledger` (`scion usage --json` in Kaizen), kept Stage 01 `finops.tf` strictly as CFO USD alerts, and added opt-in **Scheduled Out-of-Band Hourly Sandbox Janitor** Terraform (`enable_scheduled_janitor = false`, Cloud Run Job + Cloud Scheduler under `sandbox_janitor` SA).
- Modularized `deploy/01-landing-zone/iam.tf` into 7 domain files (100% resource address parity), `bootstrap-hub-project.sh` (`1,352L -> 149L`), `parse_hub_project.py` (`507L -> 87L`), broke all `scripts/lib/` circular imports, added `canaries/scion/check_cli_contract.py`, and migrated scaffolds to Wave 2 `.factory/factory.yaml`.
- Added root Apache-2.0 `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, GitHub templates, `CODEOWNERS`, `dependabot.yml`, and official Google unofficial-product & VRP disclaimers.

### Adversarial Audit & Live Qualification (`HC-16`)
- Completed full cross-vendor adversarial review (`Gemini` author -> `Claude Opus 5.5 High` reviewer): remediated 100% of `0 Critical / 5 High / 20 Medium` plus high-value `Low` findings across CI verdict gates, live Cloud Run/CES provenance checks, Delta Watcher non-GET retry & monotonic budget, Terraform upgrade safety (`staging_bucket_location = "US"` + `replace_triggered_by`), WIF PR-only CEL, CMEK KMS grants, container image-only prune, shared `janitor_common.py`, and Stage 03 fail-closed slug/cleanup hardening.
- Completed 3-project live GCP qualification (`HC-16`, `cupim`): 201 Stage 01 + 9 Stage 02 resources, `Scion v0.4.0-preview.5` Hub + real Vertex AI turn (`HC16_VERTEX_OK`, native `2h` duration backstop & `60/150` limits), Track 1 `scion usage --json` captured into `kaizen_collect.py` (`collection_errors: null`), live `packs/generic` Cloud Run verdict PASS + forged PR-1/non-CI verdict rejection, Cloud Scheduler OAuth2 -> Cloud Run v2 Job Scheduled Janitor keyless sweep deleting expired `[CI]` services while preserving non-CI workloads, `fde-factory doctor --json` live checks, `INV-18` `0` unexpected denials across all 3 projects, `$0` residual teardown, and locked 4 live mock-to-reality escapes (`HC16-F1`–`HC16-F4`).

## [0.7.0] — 2026-11-30 (`costela`)
- Unified Wave 2 `.factory/[<prefix>/]factory.yaml`, lean 5-role default onboarding, `1 Hub -> N Factories` Phase A/Phase B split, Wave 1 CVE & strict Dockerfile 4-rule gate, External Delta Watcher (`ADR-018`), and live `HC-11`–`HC-15` qualification.

## [0.6.0] — 2026-11-26 (`contrafile`)
- Added `packs/generic` (`sw-*`), structured Knowledge Plane onboarding (`ADR-016`), Coordinator SA delegation + Sandbox Builder isolation (`ADR-017`), Zero-Silent-403 audit (`INV-18`), and `HC-06`–`HC-10` qualification.

## [0.5.0] — 2026-11-25 (`bife`)
- Migrated `packs/adk` to native `google-agents-cli` (`adk_python`) layout (`ADR-014`), cognitive brownfield validators (`ADR-015`), and `HC-03`–`HC-05` qualification.

## [0.4.0] — 2026-11-24 (`acem`)
- Added `packs/adk`, closed-loop 0-token Kaizen engine (`ADR-007`), dynamic brownfield onboarding (`ADR-008`), cross-project ADC quota routing (`ADR-013`), and `HC-01`–`HC-02` qualification.

## [0.2.0] — 2026-11-22
- Initial clean-room release of `core-gcp-fde`, `packs/gecx`, 3-stage Terraform Landing Zone/Lite VM/Hub Bootstrap, and live GECX E2E verification.
