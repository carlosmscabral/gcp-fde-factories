---
title: "Platform Hub Setup (1 Hub → N Factories)"
description: "Separação Phase A (platform-init 1x) vs. Phase B (apply Nx) e isolamento entre múltiplas fábricas no mesmo Hub."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/PLATFORM_HUB_SETUP.md"
---
This guide separates one-time platform infrastructure setup (**Phase A**) from repeatable per-repository factory onboarding (**Phase B**).

## 1. Architecture Boundary

| Phase | Cadence | Owner | Artifacts and Actions |
| :--- | :--- | :--- | :--- |
| **Phase A: Platform / Hub Setup** | **1×** per organization or environment | Platform / Cloud Engineer | Stage 01 GCP Landing Zone, Stage 02 Scion Hub (`lite-vm` or `ha-gke`), Hub-wide GitHub App, `hub.admin_managed_brokers`, Hub defaults |
| **Phase B: Factory Onboarding** | **N×** per repository or monorepo subproject | Product Owner + Tech Lead | Tier-A `scan`, 2-block `/grill-me`, `.factory/[<prefix>/]factory.yaml`, optional `Dockerfile.customer`, `validate`, `emit --pr`, Stage 03 `apply` |

NOTE: One Scion Hub safely hosts multiple factories across distinct repositories and distinct monorepo subprojects.

## 2. Phase A — Platform / Hub Setup (Run Once)

1. Run read-only preflight diagnostics (`fde-factory doctor --mode pre-hub --hub-project <HUB> --inference-project <INF> [--sandbox-project <SBX>]`) to check cold-start APIs, caller IAM, and Org Policies before Terraform.
2. Apply Stage 01 Terraform (`deploy/01-landing-zone`) to create the Hub VPC, Artifact Registry, Staging bucket, and least-privilege Service Accounts.
   - Set `enable_sandbox_project = false` when onboarded repositories use `ci-only` or `deploy_target: none`.
   - Set `enable_gecx_sandbox_roles = false` unless onboarding `packs/gecx`.
   - Set `enable_delta_watcher = true` if you want zero-token GitHub Issue polling behind IAP (**Lite Single-VM runtime only**; unsupported on `ha-gke`).
   - Set `enable_scheduled_janitor = true` to run the out-of-band hourly Sandbox Janitor Cloud Run v2 Job (`ADR-021`).
   - Set `enable_bigquery_analytics = true` (default `false`) to provision the opt-in BigQuery Analytical Plane in `hub_project_id` (`ADR-024`, `INV-23`). Stage 01 creates one Hub-wide dataset (`factory_analytics` by default), a `<dataset>_staging` dataset with a 1-hour table TTL, and the dedicated writer SA `<prefix>-bq-writer@`. Every factory on the Hub exports into the same dataset, keyed by `repo_slug`. Pass `--enable-bigquery-analytics` to `fde-factory prereqs` first so the SecOps request includes the BigQuery API, IAM, CMEK, and VPC-SC items.
3. Apply Stage 02 Terraform (`deploy/02-factory-runtime/lite-vm` or `deploy/02-factory-runtime/ha-gke`) to boot Scion Hub `v0.4.0-preview.5`.
4. Configure Hub-global Git authentication once in the Hub Admin UI (`/admin/server-config -> GitHub App`).
   - Recommended (enterprise): Scion GitHub App mints short-lived 1-hour repository-scoped tokens with zero PAT rotation.
   - Fallback (PAT or non-GitHub HTTPS host such as GitLab/ADO): store a project-scoped `GITHUB_TOKEN` secret with `injectionMode=always`.
5. Lock Hub-wide governance, lifecycle, Tokenomics, and telemetry defaults **once** using Phase A `platform-init`:
   ```bash
   <kit>/bootstrap/bootstrap-hub-project.sh platform-init \
     --kit <kit> \
     --hub <HUB_URL> \
     --landing-zone <lz-outputs.json>
   ```
   - Sets `gcp_iam_check_mode=enforce`, `default_gcp_identity_mode=block`, Hub-global limits, `server.hub.soft_delete_retention=168h` (retaining deleted worker `work_item`/`work_phase` labels for `ADR-023` per-PR Tokenomics), `lifecycle.idle_suspend`, `lifecycle.never_suspend`, Decisions/Artifacts experiments, `tokenomics.usage_ledger`, `tokenomics.token_budgets`, `agent_policy.limit_ceilings`, `hub.admin_managed_brokers`, and GCP telemetry once.
   - Set `ENFORCE_ADMIN_MANAGED_BROKERS=true` on dedicated Hubs to block unmanaged developer laptops from registering as brokers.
   - Subsequent factories attaching with `existing_hub: true` never overwrite these Hub-global settings.
6. Stage the desired Factory Pack Release Kit (`stage-release-kit.sh --mode rebuild`) into your Hub Artifact Registry so `@sha256` digests are immutable.

## 3. Phase B — Per-Factory Onboarding (Repeat N× on the Same Hub)

1. Run the zero-dependency `<2s` Tier-A scan on the target repository:
   ```bash
   python3 core-gcp-fde/scripts/factory_onboard.py scan \
     --repo /path/to/repo \
     --pack generic \
     --roster-preset lean \
     --emit-draft /tmp/factory-draft.yaml
   ```
2. Complete the 2-block `/grill-me` interview (4 PO questions + 4 Engineering questions pre-filled from real CI workflows).
   - Set `confirmed_by` to the human approver's name.
   - Choose `roster.preset: lean` (default 5 roles: fastest setup, lowest token cost) or `roster.preset: full` (full `agent-team` hierarchy for complex multi-stream repositories; can be upgraded on Day 2).
   - If you are attaching a second or subsequent factory to a shared Hub initialized in Phase A, set `existing_hub: true` in `.factory/[<prefix>/]factory.yaml` so Stage 03 `apply` never overwrites Hub-global limits or experiments, then run:
     ```bash
     fde-factory doctor --mode delta \
       --landing-zone <lz-outputs.json> \
       --profile /tmp/factory-draft.yaml \
       --repo /path/to/repo
     ```
     to inspect incremental Stage 01/02 permissions, WIF repo additions, or prefix collisions (and run `fde-factory prereqs --profile /tmp/factory-draft.yaml --out-dir /tmp/prereqs` for any new SecOps request).
   - In monorepos with multiple factories, set `monorepo.enabled: true`, `monorepo.subdir`, and a unique `monorepo.agent_prefix`. Config emits to `.factory/<prefix>/factory.yaml` without colliding with sibling factories.
3. If the repository requires runtimes outside the pack base image, author `.factory/[<prefix>/]Dockerfile.customer` inheriting `ARG BASE_IMAGE` and list every required command in `toolchain.verify_binaries`.
4. Preview rendered unified diffs (`emit --dry-run --preview`) or run the interactive TUI (`factory_onboard.py wizard --repo /path/to/repo`), open the onboarding PR (`emit --pr` or `emit --interactive`), and verify with one fail-closed command:
   ```bash
   python3 core-gcp-fde/scripts/factory_onboard.py validate \
     --repo /path/to/repo \
     [--config .factory/<prefix>/factory.yaml]
   ```
5. Merge the onboarding PR into `origin/<base_branch>`.
6. Link the repository to the Hub (`scion hub link`) and reconcile Stage 03:
   ```bash
   <kit>/bootstrap/bootstrap-hub-project.sh apply \
     --kit <kit> \
     --hub <HUB_URL> \
     --landing-zone <lz-outputs.json> \
     --repo /path/to/repo \
     [--config .factory/<prefix>/factory.yaml]
   ```
   - Stage 03 reconciles per-project `limits.token_budgets` (system-seeded `llm_tokens_per_project_day`, `llm_tokens_per_project_month`, and `usageUnmeasuredPolicy`) onto the target project UUID on both dedicated and shared Hubs (`ADR-026`, `INV-25`), reading back `/api/v1/projects/{id}/usage/budgets`. Reconciling active caps fails closed unless `SCION_HUB_TOKEN` carries `quota:read`, `quota:create`, `quota:update`, and `project:update` scopes (or the operator passes `--allow-missing-project-limits` when Platform Hub Admins manage budgets centrally). Removing or nulling `limits.token_budgets` declaratively clears previously enforced caps back to `0` when `SCION_HUB_TOKEN` is set.
   - Stage 03 lints `.factory/[<prefix>/]Dockerfile.customer` (and optional `Dockerfile.customer-tester`), archives only committed files from `origin/<base_branch>`, builds via the isolated Sandbox Cloud Build SA (`sandbox_builder` -> `sandbox_images` AR when `enable_sandbox_project = true`), verifies every `toolchain.verify_binaries` command as non-root `scion` inside `docker build --network=none`, and pins the resulting `@sha256` digest into a factory-isolated harness-config.
   - On 2-project Hubs (`enable_sandbox_project = false`), building a custom customer Dockerfile into Hub Artifact Registry fails closed unless the operator explicitly passes `--allow-hub-customer-image-build`.
7. If the Hub enables the BigQuery Analytical Plane, connect the repository to it:
   - Add the repository to `github_repository` / `github_repositories` in Stage 01 so GitHub Actions WIF can impersonate `<prefix>-bq-writer@` (WIF requires `enable_sandbox_project = true`).
   - Set the GitHub repository variables `FACTORY_BQ_PROJECT`, `FACTORY_BQ_DATASET`, and `FACTORY_BQ_WRITER_SA_EMAIL` from the Stage 01 `bigquery_analytics` output. The pack Verdict Gate then exports each verified PR Verdict without blocking the PR.
   - On `no-sandbox` Hubs, export from an operator workstation through `analytics_writer_operator_members` impersonation (or from a self-hosted CI runner).
   - `fde-factory doctor --mode delta` warns when a factory requests `analytics.enabled: true` but the Landing Zone lacks the `bigquery_analytics` output, and it prints the Stage 01 tfvars delta.

## 4. Honest Boundaries (`best_effort` and Tier-C Escape Hatch)

- **GitHub.com and GHES (`native_github`):** Full support for Scion GitHub App, `gh` PR creation, GitHub Actions WIF Verdict Gates, and External Delta Watcher.
- **GitLab, Azure DevOps, Bitbucket (`best_effort`):** HTTPS clone/push works via Scion's project-scoped `GITHUB_TOKEN` secret. PR automation and Delta Watcher polling are not native; keep `intake.enabled: false` and trigger runs via Scion Web Chat or CLI.
- **Tier-C Build Systems (Bazel, Nix flakes, Xcode, CUDA/GPU, external Jenkins `@Library`):** Detected early during Tier-A scan. Supply an explicit custom `.factory/Dockerfile.customer` or select `mode: ci-only` instead of relying on automatic container heuristics.
- **Shared-Hub analytics read scope (`ADR-024`):** The analytical dataset is Hub-wide. `kaizen_viewer` (when `enable_kaizen_gcp_obs = true`) and every `analytics_viewer_members` principal read the Zero-PII metrics of all factories on the Hub. If a customer requires per-repository read isolation, replace dataset-wide `roles/bigquery.dataViewer` with per-repository Authorized Views filtered by `repo_slug`.

For Day-2 upstream version upgrades (`fde-factory sync-upstreams`), two-stage qualification promotion (`L0`–`L3`), and `[CATALOG-CANDIDATE]` distillation from Kaizen, see [UPGRADE_AND_MAINTENANCE.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/UPGRADE_AND_MAINTENANCE.md).
