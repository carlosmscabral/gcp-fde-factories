# Platform and Hub Setup Guide (`1 Hub → N Factories`)

This guide separates one-time platform infrastructure setup (**Phase A**) from repeatable per-repository factory onboarding (**Phase B**).

## 1. Architecture Boundary

| Phase | Cadence | Owner | Artifacts and Actions |
| :--- | :--- | :--- | :--- |
| **Phase A: Platform / Hub Setup** | **1×** per organization or environment | Platform / Cloud Engineer | Stage 01 GCP Landing Zone, Stage 02 Scion Hub (`lite-vm` or upstream Scion GKE stack), Hub-wide GitHub App, `hub.admin_managed_brokers`, Hub defaults |
| **Phase B: Factory Onboarding** | **N×** per repository or monorepo subproject | Product Owner + Tech Lead | Tier-A `scan`, 2-block `/grill-me`, `.factory/[<prefix>/]factory.yaml`, optional `Dockerfile.customer`, `validate`, `emit --pr`, Stage 03 `apply` |

NOTE: One Scion Hub safely hosts multiple factories across distinct repositories and distinct monorepo subprojects.

## 2. Phase A — Platform / Hub Setup (Run Once)

1. Run read-only preflight diagnostics (`fde-factory doctor --mode pre-hub --hub-project <HUB> --inference-project <INF> [--sandbox-project <SBX>] [--existing-subnet] [--runtime lite-vm|ha-gke]`) to check cold-start APIs, caller IAM, and Org Policies before Terraform.
2. Apply Stage 01 Terraform (`deploy/01-landing-zone`) to provision the Artifact Registry, Staging bucket, least-privilege Service Accounts, and optional Hub VPC.
   - **Existing / Shared VPC subnet (optional — new VPC is NOT required):** Set `create_custom_vpc = false` and pass `existing_subnet_self_link` to reuse an existing Hub-project or Shared VPC subnet (skips VPC/Router/NAT/firewall creation and removes the `Compute Network Admin` requirement). Generate the exact network checklist for `lite-vm` or `ha-gke` via `fde-factory prereqs --existing-subnet [--runtime ha-gke]` and review [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md §5](CUSTOMER_LANDING_ZONE_REQUIREMENTS.md#5-rede-acesso-entrega-de-imagens-github-e-modelos-vertex-ai).
   - Set `enable_sandbox_project = false` when onboarded repositories use `ci-only` or `deploy_target: none`.
   - Set `packs = ["gecx"]`, `["adk"]`, `["generic"]`, or `[]` explicitly (`packs` has no default so non-GECX deployments never inherit CES roles/APIs).
   - Set `enable_delta_watcher = true` if you want zero-token GitHub Issue polling behind IAP (**portable Cloud Run v2 Job `deploy/modules/delta-watcher/` for both Lite VM and HA GKE**, singleton limit: at most 1 intake-enabled factory per Stage 02 Hub deployment).
   - `enable_scheduled_janitor` defaults to `true` whenever `enable_sandbox_project = true` to run the out-of-band hourly Sandbox Janitor Cloud Run v2 Job (`ADR-005`, set `false` to opt out).
3. Apply Stage 02 Terraform (`deploy/02-factory-runtime/lite-vm`, or the upstream Scion GKE Helm/Terraform stack in `deploy/README.md`) to boot Scion Hub `v0.5.0`, and save `terraform output -json > stage02-outputs.json`.
   - Optional HTTPS Web UI behind IAP (`enable_iap_proxy = true`): builds the upstream `GoogleCloudPlatform/scion` `extras/cloudrun-iap-proxy` image (pinned to `compat.yaml` `scion.tested`, rebuild from `v0.5.0` so `PRESERVE_HOST=true` is honored) into your Hub Artifact Registry (`iap_proxy_image`), deploys Cloud Run v2 with native `iap_enabled = true` (zero `allUsers`), `PRESERVE_HOST=true`, Direct VPC Egress to the private Hub VM, explicit `iap_proxy_members`, deterministic `.run.app` public URL (`https://<name_prefix>-iap-proxy-<project_number>.<region>.run.app` when `hub_public_url` is empty, matching `SCION_SERVER_BASE_URL` and `server.hub.public_url`), zero-project-role `hub_admin_sa_email` (`<prefix>-hub-admin@`, bounded by `hubAdminJwtSigner` `iam.serviceAccounts.signJwt`) bound strictly to `roles/iap.httpsResourceAccessor` + Hub `admin_emails` (admission-only for service accounts in `v0.5.0`, see step 4), and `server.auth` IAP JWT verification. Generate starter variables via `fde-factory prereqs --enable-iap-proxy`.
   - **Day-2 IAP upgrades or `enable_iap_proxy: true -> false` toggles on an existing VM (`B-11`, `ADV-M2`):** `cloud-init.tftpl` writes `/home/scion/.scion/hub.env` and `/home/scion/.scion/settings.yaml` (including layer-1 read-only `server.auth.mode` and IAP audience) only on first boot. Changing `enable_iap_proxy` triggers VM replacement (`replace_triggered_by = [terraform_data.iap_mode]`) so `cloud-init` writes the new auth posture cleanly. **Before applying a Day-2 `enable_iap_proxy` toggle**, back up Hub state (`bootstrap-hub-project.sh backup` or verify `enable_disk_snapshots = true`). For `true -> false` opt-out, confirm another human `super-admin` has interactive session access and downgrade the SA via `PATCH /api/v1/users/{id}` (`{"role":"viewer"}`) first (removes `super-admin` bindings and syncs grants in one transaction, see [UPGRADE_AND_MAINTENANCE.md §10.2](UPGRADE_AND_MAINTENANCE.md#102-preflight-hub_admin-sa-admission-vs-promotion-and-opt-out)), then apply Stage 02, re-run Stage 03 `platform-init` and `apply`, and verify over the human SSH tunnel session (not `--auth-mode iap-sa`). When `enable_iap_proxy = true`, verify effective admin role and public URL via `fde-factory doctor --mode post-hub --landing-zone <lz-outputs.json> --stage02-outputs <stage02-outputs.json> --profile <factory.yaml> --auth-mode iap-sa`.
4. **Promote `hub_admin_sa_email` once (fresh `enable_iap_proxy = true` installs only):** In Scion `v0.5.0`, `server.hub.admin_emails` admits the SA with `default_user_role` without auto-promoting it. Run `fde-factory doctor --mode post-hub --landing-zone <lz-outputs.json> --stage02-outputs <stage02-outputs.json> --profile <factory.yaml> --auth-mode iap-sa` once (triggers `GET /api/v1/auth/me` and expectedly prints the promote command), run `sudo -u scion -H /opt/scion/current/scion admin promote --email "${HUB_ADMIN_SA}" --config /home/scion/.scion/settings.yaml` on the Hub VM, wait up to `60 s` for the identity cache to expire (or restart `scion-hub.service`), and re-run `doctor` ([UPGRADE_AND_MAINTENANCE.md §10.2](UPGRADE_AND_MAINTENANCE.md#102-preflight-hub_admin-sa-admission-vs-promotion-and-opt-out)).
5. Configure Hub-global Git authentication once in the Hub Admin UI (`/admin/server-config -> GitHub App`).
   - Recommended (enterprise): Scion GitHub App mints short-lived 1-hour repository-scoped tokens with zero PAT rotation.
   - Fallback (PAT or non-GitHub HTTPS host such as GitLab/ADO): store a project-scoped `GITHUB_TOKEN` secret with `injectionMode=always`.
6. Lock Hub-wide governance, lifecycle, Tokenomics, and telemetry defaults **once** using Phase A `platform-init` (see exact commands in [HANDS_ON_WALKTHROUGH.md §Etapa F](HANDS_ON_WALKTHROUGH.md#etapa-f--reconciliar-o-scion-hub-no-stage-03-bootstrap-hub-projectsh). For headless Cloud Run IAP, pass `--auth-mode iap-sa --stage02-outputs <stage02-outputs.json>` and omit `--hub` unless overriding Stage 02 `hub_public_url`).
   - Sets `gcp_iam_check_mode=enforce`, `default_gcp_identity_mode=block`, Hub-global limits, `server.hub.soft_delete_retention=168h` (retaining deleted worker `work_item`/`work_phase` labels for `ADR-026` per-PR cost estimation), `lifecycle.idle_suspend`, `lifecycle.never_suspend`, Decisions/Artifact Archive experiments (`hub.artifacts` and `web.artifact_review_editor` are built-in on `v0.5.0`), `tokenomics.usage_ledger`, `tokenomics.token_budgets`, `agent_policy.limit_ceilings`, `hub.admin_managed_brokers`, and GCP telemetry once.
   - Set `ENFORCE_ADMIN_MANAGED_BROKERS=true` on dedicated Hubs to block unmanaged developer laptops from registering as brokers.
   - `federation.project_visitors` (enabled) and `hub.chat_retention` (`90` days) stay on upstream `v0.5.0` defaults and take effect at first boot before `platform-init`. Disable either explicitly via `scion hub experiments disable <name> --hub <HUB_URL>` if required.
   - Subsequent factories attaching with `existing_hub: true` never overwrite these Hub-global settings.
7. Stage the desired Factory Pack Release Kit (`stage-release-kit.sh --mode rebuild`) into your Hub Artifact Registry so `@sha256` digests are immutable.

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
   - Choose `roster.preset: lean` (default: 5 delivery roles plus ephemeral daily `kaizen-analyst` at zero idle cost; set `kaizen.enabled: false` to opt out) or `roster.preset: full` (full `agent-team` hierarchy for complex multi-stream repositories; can be upgraded on Day 2).
   - On Day-2 re-runs, `scan --emit-draft` automatically seeds from root `.factory/factory.yaml` (or explicit `--config .factory/<prefix>/factory.yaml` in monorepos) and `emit` fails closed on accidental `slug` renames unless `--replace-existing` is passed.
   - If you are attaching a second or subsequent factory to a shared Hub initialized in Phase A, set `existing_hub: true` in `.factory/[<prefix>/]factory.yaml` so Stage 03 `apply` never overwrites Hub-global limits or experiments, then run:
     ```bash
     fde-factory doctor --mode delta \
       --landing-zone <lz-outputs.json> \
       --profile /tmp/factory-draft.yaml \
       --repo /path/to/repo
     ```
     to inspect incremental Stage 01/02 permissions, WIF repo additions, or prefix collisions (and run `fde-factory prereqs --profile /tmp/factory-draft.yaml --out-dir /tmp/prereqs` for any new SecOps request).
   - In monorepos with multiple factories, set `monorepo.enabled: true`, `monorepo.subdir`, and a unique `monorepo.agent_prefix`. Config emits to `.factory/<prefix>/factory.yaml`, Stage 03 isolates sibling Hub projects without modifying another factory's root `.scion/settings.yaml` (pass `--project <slug>` on Day-2 re-runs of non-root siblings to confirm linking per `H2`), and at most one factory per Stage 02 deployment may set `intake.enabled: true`.
3. If the repository requires runtimes outside the pack base image, author `.factory/[<prefix>/]Dockerfile.customer` inheriting `ARG BASE_IMAGE` and list every required command in `toolchain.verify_binaries`.
4. Render the PO Blueprint Summary (`summary --profile "$DRAFT" --repo /path/to/repo`), record `SIGNED_SHA`, preview unified diffs (`emit --dry-run`), open the onboarding PR (`emit --expect-sha "$SIGNED_SHA" --pr`), and verify with one fail-closed command:
   ```bash
   python3 core-gcp-fde/scripts/factory_onboard.py validate \
     --repo /path/to/repo \
     [--config .factory/<prefix>/factory.yaml]
   ```
5. Merge the onboarding PR into `origin/<base_branch>`, then link the repository to the Hub and reconcile Stage 03 `apply` following [HANDS_ON_WALKTHROUGH.md §Etapa F](HANDS_ON_WALKTHROUGH.md#etapa-f--reconciliar-o-scion-hub-no-stage-03-bootstrap-hub-projectsh) (default Day-1 human path uses the IAP SSH tunnel + `SCION_HUB_TOKEN`. Headless Cloud Run IAP passes `--auth-mode iap-sa --stage02-outputs <stage02-outputs.json>` and omits `--hub` unless overriding Stage 02 `hub_public_url`).
   - When `--auth-mode iap-sa` is passed against an `https://` Cloud Run IAP Hub URL, Stage 03 resolves `hub_admin_sa_email` from `--hub-admin-sa`, `--stage02-outputs`, or `--landing-zone`, clears inherited `SCION_*` auth variables, exports `SCION_TRANSPORT_MODE=iap` and a single-quoted `SCION_TRANSPORT_TOKEN_CMD` (`scripts/lib/iap_sa_auth.py mint`, 600 s TTL, zero JWT files on disk) for `scion` CLI calls, pipes `Proxy-Authorization: Bearer <jwt>` through `curl -q -K -` (never `-L`) for Hub REST calls, writes the canonical `https://` Hub URL to `.scion/settings.yaml`, and reconciles token budgets without requiring `SCION_HUB_TOKEN`, ADC, or SSH tunnels.
   - Stage 03 reconciles per-project `limits.token_budgets` (system-seeded `llm_tokens_per_project_day`, `llm_tokens_per_project_month`, and `usageUnmeasuredPolicy`) onto the target project UUID on both dedicated and shared Hubs (`ADR-026`, `INV-25`), reading back `/api/v1/projects/{id}/usage/budgets`. Reconciling active caps fails closed unless `SCION_HUB_TOKEN` carries `quota:read`, `quota:create`, `quota:update`, and `project:update` scopes or `--auth-mode iap-sa` authenticates as Hub admin (or the operator passes `--allow-missing-project-limits` when Platform Hub Admins manage budgets centrally). Removing or nulling `limits.token_budgets` declaratively clears previously enforced caps back to `0` when Hub API auth is active.
   - Stage 03 resolves `--project` by either exact slug or Hub project UUID, writes `hub.linked: true` in Dockerless `.scion/settings.yaml`, normalizes SSH/HTTPS `gitRemote` identities on Day-2 links, syncs all templates explicitly with `--scope project` via the unified renderer (stamping per-factory worker `default_max_*` limits onto non-exempt worker templates on `existing_hub: true` while keeping `hub_role: full` orchestrators `coordinator` and `eng-manager` exempt at `0s/400/800`, and compare-and-unsetting legacy `defaultMax*` project clamps on both shared and dedicated Hubs per `ADR-019`), binds `delta-watcher-messenger` RBAC strictly when `intake.enabled: true` (revoking stale bindings on opt-out), publishes pack skills and `overlay_skills` with content-derived SemVer prerelease versions (`<base>-c<tree_sha256[:12]>`), reconciles project-attached skills via exact `SkillBaseURI` add-before-remove and `.scion/managed-skills.json` (re-rendering all enabled templates on `overlay-sync` so role-scoped changes clear stale URIs without dropping worker limits), lints `.factory/[<prefix>/]Dockerfile.customer` and chained `Dockerfile.customer-tester` (`toolchain.tester_verify_binaries`, including Debian 13 Trixie Playwright `>= 1.55`), archives only committed files from `origin/<base_branch>`, builds via the isolated Sandbox Cloud Build SA (`sandbox_builder` -> `sandbox_images` AR when `enable_sandbox_project = true`), verifies every binary as non-root `scion` inside `docker build --network=none`, and pins the resulting `@sha256` digest into a factory-isolated harness-config.
   - Preflight validates unstamped `REPLACE_HUB_PROJECT` placeholders, `gcloud` authentication when a customer Dockerfile is declared, and monorepo `.scion` ownership before mutating the Hub. Passing `--skip-customer-image-build` while `toolchain.dockerfile` is declared fails closed unless a distinct pre-built custom `--harness-image-antigravity` `@sha256` digest is supplied.
   - On 2-project Hubs (`enable_sandbox_project = false`), building a custom customer Dockerfile into Hub Artifact Registry fails closed unless the operator explicitly passes `--allow-hub-customer-image-build`.

## 4. Honest Boundaries (`best_effort` and Tier-C Escape Hatch)

- **GitHub.com and GHES (`native_github`):** Full support for Scion GitHub App, `gh` PR creation, GitHub Actions WIF Verdict Gates, and External Delta Watcher.
- **GitLab, Azure DevOps, Bitbucket (`best_effort`):** HTTPS clone/push works via Scion's project-scoped `GITHUB_TOKEN` secret. PR automation and Delta Watcher polling are not native; keep `intake.enabled: false` and trigger runs via Scion Web Chat or CLI.
- **Tier-C Build Systems (Bazel, Nix flakes, Xcode, CUDA/GPU, external Jenkins `@Library`):** Detected early during Tier-A scan. Supply an explicit custom `.factory/Dockerfile.customer` or select `mode: ci-only` instead of relying on automatic container heuristics.

For Day-2 upstream version upgrades (`fde-factory bump`), two-stage qualification promotion (`L0`–`L3`), and `[CATALOG-CANDIDATE]` distillation from Kaizen, see [UPGRADE_AND_MAINTENANCE.md](UPGRADE_AND_MAINTENANCE.md).
