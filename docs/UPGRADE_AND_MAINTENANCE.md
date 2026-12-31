# Upstream Upgrade, Workaround Retirement, and Field-Learning Distillation Guide

This guide defines how maintainers upgrade pinned upstream dependencies, retire tracked workarounds, and promote recurring field lessons into `core-gcp-fde/` and `packs/*`.

---

## 1. Automated Weekly Drift Watch & `fde-factory bump`

`gcp-fde-factories` forbids floating `@main`, `@HEAD`, or `:latest` references across the single root `compat.yaml`, `skills.lock`, `vendor/*/UPSTREAM_PIN.yaml`, and Terraform defaults ([INV-01](INVARIANTS.md)).

1. Run a read-only drift check from the repository root (returns exit code `0` without `--fail-on-drift`, `3` when `--fail-on-drift` detects drift, and `4` on partial fetch failure). `scion`, `agents-cli`, `addyosmani`, and `cxas-scrapi` track strict GA GitHub Release tags (rejecting drafts, `prerelease` flags, and PEP 440 or SemVer prerelease suffixes), while `agent-team` tracks default branch `HEAD`. During `--check`, `fde-factory bump` also prints non-mutating advisory `[INFO]` notices when pinned `pip_version` values for `cxas-scrapi` or `google-adk` differ from their latest GA release tag:
   ```bash
   fde-factory bump --check --component all
   ```
2. Apply updates locally to `compat.yaml` and print impacted `WORKAROUNDS.yaml` `removal_test` entries:
   ```bash
   fde-factory bump --apply --component scion
   ```
3. Run offline checks with `--snapshot <file.json>` to simulate upstream bumps without network access.
4. `.github/workflows/upstream-drift-watch.yml` runs every Monday at `09:00 BRT` (`12:00 UTC`) with minimal permissions (`contents: read`, `issues: write`). It executes `fde-factory bump --check --component all` and opens or updates a single `upstream-drift` alert issue listing drifted components, impacted `WORKAROUNDS.yaml` entries, and the exact local `fde-factory bump --apply` command.

---

## 2. Two-Stage Safe Upgrade and Promotion Gate

Every upstream bump (`scion`, `agent-team`, `agents-cli`, `addyosmani`, or `cxas-scrapi`) must pass two sequential promotion stages before merging into `main`. For vendored repositories (`vendor/agent-team/`, `vendor/agents-cli/`, and `vendor/addyosmani-agent-skills/`), `fde-factory bump --apply` downloads the pinned commit tarball, replaces each tracked skill subtree and template prompt pair (`agents.md` and `system-prompt.md`) atomically (creating new reference files and removing deleted upstream files), refreshes `upstream_skills` in `UPSTREAM_PIN.yaml`, updates `sha256` and `tree_sha256` (computed via `scripts/lib/io_utils.py:sha256_tree`) in `skills.lock`, updates verbatim `LICENSE` files and `NOTICE`, and rolls back completely if full `verify_content=True` lock validation fails. Compiled Release Kits bundle all referenced vendor `LICENSE` files under `licenses/` alongside `NOTICE`.

### Stage 1 — Automated Pull Request CI (`$0`, `L0` + `L1`)

1. Run `./build.sh --check` across `packs/gecx`, `packs/adk`, `packs/generic`, and `packs/_template-pack`.
2. Build offline Release Kits for all four packs to confirm zero external `gh://` URIs remain.
3. Run `./build.sh --test --cov` and verify all domain test packages under `tests/` pass.
4. Run live CLI contract canaries and container probes via `./scripts/ci-l1-smoke.sh --all`:
   - `canaries/scion/check_cli_contract.py --live-scion` verifies the exact SHA-256-checked `scion` binary against `canaries/scion/cli_contract.json`.
   - The same canary seeds the embedded harness-configs in a throwaway `HOME` and compares their `model_aliases` with `compat.yaml` `models.tier_aliases` (`ADR-025`). If the canary reports drift, update `models.tier_aliases` in the root `compat.yaml` and in the CLI snapshot. Then verify that `cross-model` (`extra-large` vs `medium`) and `cross-vendor` (`antigravity` vs `claude`) still resolve to distinct model families or vendors.
   - Container smoke probes validate non-root execution, read-only `/opt/*` permissions, login shell `PATH`, and `FINAL_USER=root` compatibility.
5. Verify context budgets (`scripts/lib/budget_engine.py`), `WORKAROUNDS.yaml` 90-day TTLs, `scripts/sanitize-public-check.py`, and Terraform validation across Stage 01 and Stage 02.

> [!NOTE]
> **Supplemental PR review cadence (complements `vendor/agent-team/`):**
> - Rebase onto the latest base branch **before** running final review or mutation checks so checks inspect the merge candidate.
> - Cite the exact staged remote `HEAD` commit SHA together with its green CI run when requesting sign-off (matching `vendor/agent-team/skills/software-engineering-process/SKILL.md`).
> - Bound targeted single-fix mutation checks (`vendor/agent-team/skills/code-review/SKILL.md`) to `8–12` mutants or `10 min` per PR.

### Stage 2 — Live GCP Qualification Gate (`L2` / `L3`)

Before merging a `scion` or runtime toolchain bump into `main`:

1. Inspect the `S1`–`S6` Freshness Matrix in `docs/QUALIFICATION_STATUS.md` (or `scripts/lib/hillclimbing_matrix.py`).
2. Execute a live ephemeral GCP qualification run (`L2` for targeted pack bumps or `L3` for `scion` bumps and release cuts) following [HILLCLIMBING_CHARTER.md](HILLCLIMBING_CHARTER.md).
3. Verify Gate `M2.6` (`backup -> apply -> rollback` with zero lost project templates, restored Stage 03-managed project settings, and intact schedules) whenever `scion` changes. Hub-wide `gcp_iam.txt` and `agent_defaults.txt` stay audit-only so single-project rollback never overwrites shared-Hub state.
4. Verify zero unexpected IAM denials (`scripts/audit-silent-403.py`, [INV-18](INVARIANTS.md)) and `$0` residual teardown ([INV-07](INVARIANTS.md), [INV-16](INVARIANTS.md)).
5. Verify the cross-model premise live ([INV-24](INVARIANTS.md)). `scion usage --by agent,model --json` must show a reviewer model family that differs from the author model family for every benchmark work item.
6. Append a validated `schema_version: "2"` entry to `docs/hillclimbing-runs.jsonl`, regenerate `docs/QUALIFICATION_STATUS.md`, update `canary:` metadata and `pack_version` in `compat.yaml`, and publish structured upgrade notes in `CHANGELOG.md` for already-deployed customer Hubs.

---

## 3. `WORKAROUNDS.yaml` 90-Day TTL and Retirement Workflow

`WORKAROUNDS.yaml` tracks temporary platform or SDK mitigations with a strict 90-day ceiling enforced by `./build.sh --check`.

1. When `fde-factory bump` detects drift for a component (such as `scion` or `cxas-scrapi`), it prints every matching `WORKAROUNDS.yaml` `removal_test` item in the alert issue and terminal output.
2. During Stage 2 live qualification, execute each listed `removal_test` against the upgraded version.
3. If the upstream defect is fixed, delete the workaround code path, remove the entry from `WORKAROUNDS.yaml`, and record the retirement in `CHANGELOG.md` and the `WORKAROUNDS.yaml` header comment.
4. If the upstream defect remains open, record the verification result in `reason`, keep `added_date` unchanged, update `component`, and set `last_verified_date` and `expires_date` within a new 90-day window. Keep the regression test active.

---

## 4. Weekly FDE Field-Learning Distillation Loop (Layer 3 -> Layer 1 / 2)

Field engineers solve recurring cloud and harness failure modes inside customer repositories (Layer 3). To prevent lessons from staying isolated in one customer overlay, maintainers run a weekly distillation pass from local workstations.

### Trigger Rule

If a structural guardrail, prompt fix, Dockerfile rule, or verification check recurs across **two or more** customer engagements, promote a sanitized catalog rule into `core-gcp-fde/` (Layer 1) or `packs/<pack>/` (Layer 2).

### Distillation Steps

1. Review recent Kaizen reports (`kaizen-reports/*.md`) and `[CATALOG-CANDIDATE]` entries emitted by `gcp-kaizen-analyst`.
2. Create a branch named `kaizen/field-digest-YYYY-WW` (for example `kaizen/field-digest-2026-49`).
3. Prefer deterministic code or linter checks first (Step 1 of the Kaizen ladder), harness config defaults second (Step 2), and concise skill/delta prose third (Step 3).
4. Pass all three mandatory promotion gates before opening the pull request:
   - **Public Clean-Room Gate ([ADR-011](adr/ADR-011-public-clean-room-and-runtime-denylist.md)):** Run `python3 scripts/sanitize-public-check.py` to confirm zero internal links, corporate emails, billing IDs, project numbers, or customer identifiers.
   - **Public Provenance Gate:** Attach an explicit `source:` field (public documentation URL or reproducible `canaries/` test path) to every normative H2 skill section.
   - **Context Budget & Skill Closure Gate:** Run `./build.sh --check` across all packs to verify `max_lines_per_pack_skill`, `max_delta_rules`, `max_eager_bytes_per_role`, G1 skill-name closure, G2 reference-path closure, and F-08 authored trigger phrases.
5. Add a deterministic regression test under `tests/<domain>/test_*.py` tagged with `@pytest.mark.regression("<ID>")` and open a review-gated pull request.

---

## 5. Upgrading to Native Scion Token Budgets and Estimated-Only FinOps (`ADR-026`, `INV-25`)

Upgrading an existing Stage 01 deployment from pre-`ADR-026` releases requires zero downtime for running Scion Hubs or agents.

1. **Preserve existing Cloud Billing Budgets without `billing.budgets.delete`:** `deploy/01-landing-zone/finops.tf` declares `removed` blocks with `lifecycle { destroy = false }` (`Terraform >= 1.7.0`) for `google_billing_budget.inference_budget` and `google_pubsub_topic.budget_alerts`. Terraform forgets both resources from state without deleting Finance's existing Billing alert and without requiring Billing Budgets Admin permissions. If your state runner uses an older Terraform binary, run `terraform state rm 'google_billing_budget.inference_budget' 'google_pubsub_topic.budget_alerts'` before `terraform plan`.
2. **Clean retired `.tfvars` variables:** Delete `billing_account_id`, `monthly_budget_usd`, `enable_budget_pubsub_topic`, `billing_export_table_fqn`, `billing_export_location`, `enable_billing_export_authorized_view`, `enable_kaizen_gcp_obs`, and any `bigquery_*` / `enable_bigquery_analytics` variables from local Stage 01 `.tfvars` files before running `terraform apply`.
3. **Reconcile project-scoped `limits.token_budgets` in Stage 03:** Export `SCION_HUB_TOKEN` with `quota:read`, `quota:create`, `quota:update`, `quota:delete` (needed to clear project agent quotas via `null`), and `project:update` scopes (or pass `--allow-missing-project-limits` on a shared Hub where Platform Hub Admins manage budgets) before running `bootstrap-hub-project.sh apply`. Verify active budgets via `fde-factory doctor --mode post-hub --hub <HUB_URL>`.
4. **Keep rate-card parity on model bumps:** When updating active models in `compat.yaml`, also update `core-gcp-fde/data/model-pricing.yaml` with verified public Vertex AI list prices so the L0 rate-card parity test (`INV-25`) passes.

---

## 6. Upgrading Stage 01/02 Across Split-SA Simplification (`#41`, `ADV-L12`) and Headless IAP (`#53`, `ADV-M2`)

1. **Apply Stage 01 and Stage 02 together when Scheduled Janitor or External Delta Watcher is enabled:** Stage 01 consolidates Cloud Scheduler invocation directly onto `<prefix>-delta-watcher@` and `<prefix>-janitor@` while forgetting the retired `-dw-invoker` and `-jan-invoker` SAs via `removed { lifecycle { destroy = false } }`. Apply Stage 02 immediately after Stage 01 in the same maintenance window so Cloud Scheduler jobs switch from the retired invoker SAs with minimal tick disruption.
2. **Optional manual cleanup of forgotten legacy resources:** Because `removed { destroy = false }` avoids 7-day IAM soft-delete collisions during upgrades, delete retired invoker SAs (`gcloud iam service-accounts delete <prefix>-dw-invoker@<HUB>.iam.gserviceaccount.com` and `<prefix>-jan-invoker@<SBX>.iam.gserviceaccount.com`) and removed Stage 02 `.tfvars` keys (`delta_watcher_invoker_sa_email`, `sandbox_janitor_invoker_sa_email`) after Stage 02 succeeds.
3. **Enabling or disabling headless IAP (`enable_iap_proxy`) on an existing Hub VM (`B-11`, `ADV-M2`):** Because `cloud-init.tftpl` writes layer-1 `server.auth` (`mode: proxy` + audience) only on first boot and the Hub API treats layer-1 auth settings as read-only, toggling `enable_iap_proxy` triggers VM replacement via `replace_triggered_by = [terraform_data.iap_mode]`. Run `bootstrap-hub-project.sh backup` (or verify `enable_disk_snapshots = true`) **before** `terraform apply`, then re-run Stage 03 `platform-init` and `apply` to restore projects/templates from Git and confirm `post_hub_iap_admin_role` passes in `fde-factory doctor --mode post-hub --auth-mode iap-sa`. (If only `hub_admin_sa_email` changed without toggling `enable_iap_proxy`, running `platform-init --stage02-outputs ... --landing-zone ...` reconciles `server.hub.admin_emails` in place.)

---

## 7. Day-2 Notes for `git_flow.ci_gate`, Shared-Hub Limits, and Content-Derived Skill Versions

1. **Upgrading pre-marker Verdict Gate workflows (`R2-H2`):** `scripts/lib/ci_gate.py` recognizes unmodified historical `packs/*/repo-scaffold/.github/workflows/*-verdict-gate.yml` scaffolds by frozen SHA-256 digest. Re-running `factory_onboard.py emit` upgrades legacy Verdict Gates in place with the hardened onboarding bootstrap guard and managed SHA-256 header, or emits `generic-l1-ci.yml` with an explicit `git rm` command for the superseded legacy Verdict Gate. If a human edited the legacy workflow file, `emit` preserves it untouched (`INV-12`) and prints a manual migration warning.
2. **Rolling back after adding `git_flow.ci_gate`:** `schemas/factory.schema.json` enforces `additionalProperties: false` on `git_flow`. If you roll back to an older Release Kit that predates `git_flow.ci_gate`, remove the `git_flow.ci_gate` line from `.factory/[<prefix>/]factory.yaml` before running the older validator.
3. **Upgrading shared-Hub projects from legacy `defaultMax*` clamps (`ADR-019`, `R2-H1`, `R3-M1`):** Stage 03 `apply` automatically stamps worker limits onto `--scope project` worker templates (keeping `coordinator` and `eng-manager` exempt) and unsets all present project-level `defaultMax*` clamps on both `existing_hub=true` and `existing_hub=false` projects (logging an audit note whenever a cleared clamp differed from `factory.yaml`). Pre-existing Coordinator, `eng-manager`, and worker agents created under legacy project clamps retain their creation-time `InlineConfig` across `scion resume`, so migrate them with `scion reincarnate <agent> --dry-run` followed by `scion reincarnate <agent>` to re-resolve limits against the updated project templates. To intentionally keep project-level clamps untouched, pass `--preserve-project-limit-clamps`. When active clamps are preserved, Stage 03 refuses to start the Coordinator unless `--no-start-coordinator` is passed, because Scion `v0.4.0+` project defaults override orchestrator template limits.
4. **Hub Skill Bank version growth and external managed-skills state (`ADR-001`, `R2-M1`):** Pack skills and overlays publish under deterministic SemVer prerelease versions (`<base>-c<tree_sha256[:12]>`). Each content edit adds one immutable version in the Skill Bank without affecting older sibling factories. Stage 03 tracks managed attachments outside the Git repository under `${XDG_STATE_HOME:-$HOME/.local/state}/gcp-fde/managed-skills/<hub-hash>/<project-key>.json` and scope-constrains removals to known catalog global skills and this project's overlay URI prefix. Running `apply` from a different workstation still upgrades every currently declared skill safely and loses history only for skills deleted from `factory.yaml` on another machine. Platform Hub Admins can optionally deprecate retired global skill versions with `scion skills deprecate <name>@<version> --hub <HUB_URL>` once all sibling factories have migrated.
5. **Migrating custom out-of-tree `pack.yaml` manifests from `max_total_lines_per_role` to `max_eager_bytes_per_role`:** `schemas/pack.schema.json` replaces `context_budget.max_total_lines_per_role` with required `context_budget.max_eager_bytes_per_role` (recommended `45000` bytes). Eager bytes count the role's upstream base prompts, core/pack deltas, and mounted skill frontmatter descriptions (`always_read_guardrail_bytes` and lazy `SKILL.md`/`references/` totals are reported separately). If you maintain a custom pack outside `packs/`, replace `max_total_lines_per_role` with `max_eager_bytes_per_role: 45000` before running `./build.sh --check`.
6. **Migrating custom out-of-tree `pack.yaml` manifests off `strip_hardcoded_model` (`F-09`, `F-18`):** `schemas/pack.schema.json` removes the dead `strip_hardcoded_model` boolean on `specialist_templates[]` and adds `include_upstream_base` (boolean, default `true`). Delete any `strip_hardcoded_model` lines from custom `pack.yaml` files. Set `include_upstream_base: false` on standalone roles (such as domain deployers or `kaizen-analyst`) so Release Kit compilation uses only core and pack `delta.md` / `system-prompt.md` files without upstream `agent-team` role bleed.

---

## 8. Enabling Direct Cloud Logging on Pre-Existing Lite-VM Hubs (`HUB-CLOUD-LOGS`)

`cloud-init.tftpl` writes `/home/scion/.scion/hub.env` and `/home/scion/.scion/settings.yaml` only on first boot. Scion reads `SCION_CLOUD_LOGGING` at startup and rejects a changed API value for `telemetry.cloud.cloud_logging` with HTTP 422 (`startup_only_key_rejected`).

Pre-existing Lite-VM Hubs without `SCION_CLOUD_LOGGING=true` stay in query-only mode (`cloudLogging: true` with zero Hub-emitted entries). Enabling `SCION_CLOUD_LOGGING=true` writes `scion-server`, `scion-messages`, `scion-artifacts`, `scion_request_log`, and `scion-analytics` to Cloud Logging in `hub_project_id` (standard GCP Cloud Logging ingestion charges apply).

> **WARNING:** Restarting `scion-hub` also restarts the co-located Runtime Broker (`--enable-runtime-broker`) and drops open Web UI SSE and PTY terminal sessions. Run this procedure in a maintenance window.

1. Connect to the Hub VM via IAP SSH.
2. Add `SCION_CLOUD_LOGGING=true` idempotently to `/home/scion/.scion/hub.env` (`hub.env` takes precedence over `settings.yaml`, so editing `settings.yaml` is optional):
   ```bash
   sudo grep -q '^SCION_CLOUD_LOGGING=' /home/scion/.scion/hub.env \
     || echo 'SCION_CLOUD_LOGGING=true' | sudo tee -a /home/scion/.scion/hub.env >/dev/null
   ```
3. Restart the Hub service:
   ```bash
   sudo systemctl restart scion-hub
   ```
4. For direct container logs from the Runtime Broker via CLI, run `scion logs <agent> -n 200`.

---

## 9. Post-`granito` Upgrade Notes: GECX WIF Scope, Scheduled Janitor, Schema Compatibility, and Sunsets

1. **GECX Sandbox WIF impersonation scope (`GECX-A`):** When `"gecx"` is in `var.packs` with `enable_sandbox_project = true` and `enable_github_wif = true`, Stage 01 (`deploy/01-landing-zone/iam_kaizen_wif.tf`) grants `sandbox_deployer` impersonation to every repository in `local.wif_repositories` (`var.github_repository` plus `var.github_repositories`). Do not mix unrelated non-GECX repositories into the same GECX Sandbox WIF list when strict deployer isolation is required. Provision a dedicated Sandbox project for GECX factories and grant the factory GitHub App no `workflows: write` permission.
2. **Scheduled Sandbox Janitor default flip (`false -> true`):** `enable_scheduled_janitor` now defaults to `true` whenever `enable_sandbox_project = true` (Stage 01 enables `cloudscheduler.googleapis.com` and binds the janitor token creator, and Stage 02 auto-enables the hourly sweep when `sandbox_project_id` is set). If an existing deployment must stay without the hourly sweep, set `enable_scheduled_janitor = false` explicitly before running `terraform apply`.
3. **Release Kit `additionalProperties: false` upgrade compatibility (`pack_version: 0.12.0` / `0.13.0`):** `schemas/factory.schema.json` enforces `additionalProperties: false` across `git_flow`, `commands`, `intake`, `kaizen`, and the root object. Before running Stage 03 `apply` or `overlay-sync` on any repository that adds `git_flow.ci_gate`, `git_flow.github_preset`, `commands.install`, `intake.post_issue_updates`, `intake.veto_labels`, `intake.max_concurrent_issues` above `3` (including fresh `v0.13.0` drafts defaulting to `4`), `kaizen.operator_senders`, `limits.max_agents_per_project`, `limits.max_never_suspend_agents_per_project`, or top-level `sdd`, rebuild and restage an updated Release Kit first. Repositories remain compatible with an older `granito` Release Kit only when none of those post-`granito` keys or raised caps are materialized in `.factory/[<prefix>/]factory.yaml` (note Day-2 re-emit writes `intake.post_issue_updates` whenever `intake` is present on `native_github`).
4. **Permanent upstream limit-precedence contract (`GoogleCloudPlatform/scion#7421`):** Upstream Scion resolves agent limits with the permanent precedence order `request > project > template > hub`. Stage 03's behavior (stamping worker limits onto `--scope project` templates and unsetting project-level `defaultMax*` clamps unless `--preserve-project-limit-clamps` is passed) is therefore permanent rather than a temporary `v0.4.0` workaround.
5. **Planned sunset for legacy frozen digests and verdict JSON:** `LEGACY_MANAGED_WORKFLOW_SHA256S` (`31` frozen pre-marker SHA-256 digests in `scripts/lib/ci_gate.py`) and legacy committed `.factory/verdicts/pr-N.json` compatibility remain supported through `v0.13.0`. Maintainers plan to remove both after `v0.13.0` once `0` active dogfood factories rely on them.
6. **Delta Watcher Hub system-role hardening & fine-grained PAT scope (`Q10-F5`, `Q10-F7`):** Stage 02 now always renders `server.auth.default_user_role` defaulting to `"viewer"` (even when `enable_iap_proxy = false`), requires `iap_default_user_role = "viewer"` via precondition whenever `enable_delta_watcher = true` (non-admin humans also default to `"viewer"` and can be promoted explicitly via Hub UI/API. Deployments with `enable_delta_watcher = false` may still opt into `"member"`), and auto-pins `trusted_issuers[0].allowed_emails` to `delta_watcher_sa_email` when `enable_delta_watcher = true` and `oidc_allowed_gcp_projects` is empty (set `oidc_allowed_sa_emails` when additional Hub-project SAs must authenticate, noting it intersects with `oidc_allowed_gcp_projects` on external-bearer auth and applies to all callers on `X-Scion-Federation-Token` auth — if legacy federated users also authenticate via `X-Scion-Federation-Token`, include their emails or `'*@domain.tld'` alongside the SA email to preserve access). Because `cloud-init` writes `/home/scion/.scion/settings.yaml` only at VM creation, for two-pass deployments pre-configure `oidc_allowed_gcp_projects` and `oidc_allowed_sa_emails` on Pass 1, and for pre-existing Lite-VM Hubs edit `/home/scion/.scion/settings.yaml` to set `server.auth.default_user_role: "viewer"` and `allowed_emails` (or remove stale entries when disabling Delta Watcher), restart the service (`sudo systemctl restart scion-hub.service`) during a maintenance window, verify `/healthz` before the first tick, and re-run Stage 03 `apply` so `hub_reconcile.sh` demotes any active `member` Delta Watcher SA to `viewer` (including on `intake.enabled = false` opt-out). On upstream HA GKE Hubs, apply the same `server.auth.default_user_role: viewer` and `allowed_emails` values in the Scion Hub Helm configuration. GitHub fine-grained PATs stored in `delta_watcher_token_secret_id` require **Read-only** `Contents`, `Issues`, `Pull requests`, and `Commit statuses` (`statusCheckRollup`).
7. **Removal of `roster.max_wip` (`v0.13.0` breaking change):** `v0.13.0` removes `roster.max_wip` from `schemas/factory.schema.json`, all pack scaffolds, `hub_project_parser.py`, and onboarding emitters without automatic conversion. Before running Stage 03 with a `v0.13.0` Release Kit, delete `roster.max_wip` from `.factory/[<prefix>/]factory.yaml` and configure `limits.max_agents_per_project` (active Hub containers, where `0` is unlimited and `null` deletes the project `system_default` grant using `quota:delete`) and `intake.max_concurrent_issues` (issue concurrency) separately.
8. **Re-running Stage 03 `apply` after deleting or recreating a Coordinator (`Q10-F11`):** Upstream Scion pauses the `daily-kaizen` schedule with `statusReason=target_deleted` whenever its target Coordinator agent is manually deleted. Re-run Stage 03 `apply --no-start-coordinator` (or full `apply`) after recreating a Coordinator to replace the paused schedule with a new `active` schedule. `fde-factory doctor --mode post-hub` now surfaces native `platformHealth` warnings inside `scion_native_doctor` even when local Docker is absent.
9. **Delta Watcher concurrency ceiling `20` (default `4`) and `veto_labels` floor (`v0.13.0`):** Rebuild and pin the `scripts/delta-watcher/` container image by `@sha256:` digest before applying Stage 02 updates because older images ignore `DELTA_WATCHER_VETO_LABELS` and clamp `max_concurrent_issues` to `3`. Restage the `v0.13.0` Release Kit before running Stage 03 whenever `intake.veto_labels` is present or `intake.max_concurrent_issues` exceeds `3` (including new drafts). On Day-2 upgrades, factories with `intake.enabled: true` and no explicit `intake.max_concurrent_issues` move from `2` to `4` concurrent issues (roughly `8` to `9` containers on `e2-standard-8`). Set `intake.max_concurrent_issues: 2` explicitly to preserve the previous cap. Both `fde-factory prereqs` and Stage 03 emit the union of the 5 default veto labels (`type:epic`, `owner:human`, `epic`, `type/epic`, `kind/epic`) and the repository list so `[]` or `["spike"]` never shrinks the Terraform floor. Edit `delta_watcher_veto_labels` directly in Stage 02 Terraform if you must reduce the floor intentionally.

---

## 10. Upgrading to Scion `v0.5.0` GA (`downgrade_floor` and Default Policies)

- **Minimum safe downgrade floor:** `downgrade_floor: nightly-20261222` (verified against `pkg/version/downgrade_floor.go:152` at commit `34e6741a880a858e96c22f8b9e12acd39fb53e0b`, up from `nightly-20261204` in `v0.4.0`). `scion version --format json` omits this field.
- **Full-disk backup required before upgrading:** Starting `Scion v0.5.0` migrates the broker workspace layout (`broker-workspaces/<slug>`), notification secrets, and nested SQLite databases. Restoring `hub.db` alone does not revert the Hub. Capture a consistent VM boot-disk snapshot and run online `sqlite3 .backup` for every `/home/scion/.scion/*.db` and `/home/scion/.scion/*/*.db` file before starting `v0.5.0` or running `scion admin promote`.
- **Graduated vs. retained experiments:** `hub.artifacts` and `web.artifact_review_editor` are always-on and removed from the experiment registry in `v0.5.0`. Stage 03 no longer enables them. `web.decisions`, `hub.artifact_archive`, `lifecycle.never_suspend`, and `lifecycle.idle_suspend` remain `stage: alpha, default: true` and still accept `disable`, so Stage 03 keeps their idempotent `enable` calls to guard against persisted overrides.
- **New default policies active at first boot:** This catalog keeps `federation.project_visitors` (enabled by default) and `hub.chat_retention` (`90` days retention by default) on upstream `v0.5.0` defaults without overriding them in `platform-init`. Both take effect at first `v0.5.0` boot before `platform-init` runs. If your organization requires disabling either policy, run:
  ```bash
  scion hub experiments disable federation.project_visitors --hub <HUB_URL>
  scion hub experiments disable hub.chat_retention --hub <HUB_URL>
  ```
- **Legacy `settings.yaml` keys:** `scion server preflight --settings-only --hosted` requires the literal filename `settings.yaml` (other names fall back to the legacy parser) and does not reject `active_profile`, `profiles`, or `runtimes`. Remove those keys before upgrading.

### 10.1 Day-2 Matrix for `hub.env`, `settings.yaml`, and IAP Proxy

`cloud-init.tftpl` writes `/home/scion/.scion/hub.env` and `/home/scion/.scion/settings.yaml` only on first boot (`if [ ! -f ... ]`). On an existing VM, a second `terraform apply` or an isolated YAML edit does not change the effective public URL without restarting `scion-hub.service`. Hub public URL precedence in Scion `v0.5.0` has three levels: (1) a database-stored `server.hub.public_url` wins for the Hub operator endpoint and `/api/v1/auth/me` `hubPublicUrl`, (2) `SCION_SERVER_BASE_URL` (env or flag) overrides YAML and governs the Web base URL, and (3) `server.hub.public_url` in `settings.yaml` is the fallback. Update **both** `hub.env` and `scion hub settings set server.hub.public_url <url>`, then restart `scion-hub.service` (a passing `post_hub_public_url` check alone does not confirm `SCION_SERVER_BASE_URL` for the Web base URL or that the proxy preserves `Host`). Because `--auth-mode iap-sa` no longer rewrites private-IP or `.internal` `/api/v1/` transfer URLs client-side, rebuild `iap_proxy_image` from `v0.5.0` with `PRESERVE_HOST=true` and update both URL settings (or set `server.trusted_proxies`) before running `templates sync`, `skills publish`, or `harness-config sync`.

- **Stateless headless IAP transport (`PR #128`, retired `IAPLoopbackProxy`):** Stage 03 and `doctor --mode post-hub` replace `IAPLoopbackProxy`, the `proxy` subcommand, and the Bash `scion()` wrapper with native `SCION_TRANSPORT_MODE=iap` plus `SCION_TRANSPORT_TOKEN_CMD` (`scripts/lib/iap_sa_auth.py mint`, verified live in `Q-11`, retiring `WK-009`) and `curl -q -K -` without `-L`. If `~/.scion/credentials.json` or `~/.scion/scion-token` overrides `transport` auth, the check fails closed. Run `scion hub auth logout --hub <URL>` (or isolate `HOME`) before retrying. Note that `iap_sa_auth.py` uses `urllib` and honors standard `HTTPS_PROXY` and `SSL_CERT_FILE` instead of `gcloud` `proxy/*` or `core/custom_ca_certs_file`.

| Key / setting | Fresh install (this release) | In-place upgrade (from Scion `v0.4.0`) or legacy-DB restore | VM replacement (fresh DB) |
| :--- | :--- | :--- | :--- |
| `PRESERVE_HOST=true` (`iap_proxy.tf`) | Applied by Terraform | Applied by Terraform on Cloud Run (rebuild `iap_proxy_image` from `v0.5.0`) | Applied by Terraform |
| `SCION_SERVER_BASE_URL` (`/home/scion/.scion/hub.env`) | Derived at plan time (or normalized `hub_public_url`) on first boot | Edit `hub.env` when still internal **and** restart `scion-hub.service` | Derived at plan time (or normalized `hub_public_url`) |
| `server.hub.public_url` (`settings.yaml` / DB) | Derived at plan time (or normalized `hub_public_url`) on first boot | Run `scion hub settings set server.hub.public_url <url>` **and** restart `scion-hub.service` | Derived at plan time (or normalized `hub_public_url`) |
| `server.broker.instances` | Written by `cloud-init.tftpl` (`local-docker`, experimental in `v0.5.0`) | **Keep the existing legacy embedded broker.** Do not hand-add `server.broker.instances` while legacy agents or projects exist (on a VM replacement restoring a legacy `hub.db`, keep the newly rendered `settings.yaml` so updated `server.auth` stays intact and remove only `server.broker.instances`). To migrate later, inspect `scion runtime-broker convert --plan`, then run the co-located `--apply --host-mode colocated` sequence from the pinned `--help` (required for `--foreground` systemd hosts): drain agents and run the first `--apply` pass while the Hub is running, stop `scion-hub.service` for the second `--apply` pass, then restart it for the third cleanup pass. Verify the online broker ID, project providers, defaults, and an existing agent afterward | Written by `cloud-init.tftpl` (`local-docker`) |
| `server.hub.admin_emails` (SA admission) | Written by `vm.tf` | Reconciled by `hub_reconcile.sh` | Written by `vm.tf` |

### 10.2 Preflight, `hub_admin` SA Admission vs. Promotion, and Opt-Out

1. **Run `scion server preflight` as user `scion` (after updating `settings.yaml` and `hub.env`):**
   ```bash
   sudo -u scion -H bash -lc 'set -a && source /home/scion/.scion/hub.env && set +a && /opt/scion/releases/v0.5.0/scion server preflight --config /home/scion/.scion/settings.yaml --hosted'
   ```
   Manual `preflight` checks settings and confirms the database opens read-only, without running the legacy co-located profile check. To run the legacy co-located profile check, pass `SCION_PREFLIGHT_DB=<dsn>` in the `scion` user environment together with `--colocated-broker-id "<broker-id>"` (an empty ID or flat broker returns not applicable).
2. **Admit and promote `hub_admin_sa_email` (fresh install):** In Scion `v0.5.0`, `server.hub.admin_emails` still auto-promotes eligible human emails, but it **never** auto-promotes service account emails (under either `domain_restricted` or `open`). The first request admits the SA with `server.auth.default_user_role` (`viewer` by default. Operators can set `iap_default_user_role = "member"` only when `enable_delta_watcher = false`). Stage 02 keeps `hub_admin_sa_email` in `server.hub.admin_emails` strictly as an admission exception under `domain_restricted` (never add `iam.gserviceaccount.com` to `authorized_domains`). If customer policy forbids that exception, block headless mode and use a human admin.
   - Run the full post-hub doctor check (omit `--hub` so Stage 02 `hub_public_url` applies, and supply `--profile` or `--repo` for your factory). The first run triggers `GET /api/v1/auth/me`, creates the SA record with `default_user_role`, and expectedly fails `post_hub_iap_admin_role` with the exact promote command:
     ```bash
     fde-factory doctor --mode post-hub \
       --landing-zone <lz-outputs.json> \
       --stage02-outputs <stage02-outputs.json> \
       --profile <factory.yaml> \
       --repo <TARGET_REPO> \
       --auth-mode iap-sa
     ```
   - Back up any existing Hub first, then promote the SA on the Hub VM as user `scion` (grants a system-scope `super-admin` binding with `createdBy: admin-api`):
     ```bash
     sudo -u scion -H /opt/scion/current/scion admin promote --email "${HUB_ADMIN_SA}" --config /home/scion/.scion/settings.yaml
     ```
   - Wait up to `60 s` for the Hub process identity cache to expire (or restart `scion-hub.service`), then re-run the same `fde-factory doctor` command and confirm both `post_hub_iap_admin_role` and `post_hub_public_url` pass.
3. **Revoke on opt-out (`enable_iap_proxy: true -> false`):** Removing `hub_admin_sa_email` from `server.hub.admin_emails` does not revoke its `admin-api` `super-admin` binding, and `scion admin` has no `demote` subcommand.
   - Before disabling the proxy, confirm a **separate human `super-admin`** has interactive session access (Scion rejects self-demotion and removing the last active `super-admin`, and requires an interactive session credential).
   - From that human `super-admin`'s interactive session, run `PATCH /api/v1/users/{id}` with `{"role":"viewer"}`. That handler removes all `super-admin` bindings and synchronizes Hub role grants inside one transaction.
   - Verify both the user's `role` and `GET /api/v1/admin/role-bindings`, and repeat that verification after any Hub restore. Only then apply `enable_iap_proxy = false` and verify over the human SSH tunnel session (not `--auth-mode iap-sa`).

### 10.3 Pre-Destroy `purpose=SERVERLESS` Subnet Sweep (Disposable Projects Only)

Cloud Run Direct VPC Egress can leave `RESERVED` `purpose=SERVERLESS` regional addresses attached to the subnet after service teardown, blocking Stage 01 subnet deletion. On **disposable ephemeral projects only** (never on a Shared VPC host project shared with other service projects or on production subnets), list `RESERVED` `purpose=SERVERLESS` addresses attached to the target subnet URI and delete them manually only after confirming the subnet belongs exclusively to the disposable project:

```bash
SUBNET_URI="https://www.googleapis.com/compute/v1/projects/${NETWORK_PROJECT_ID}/regions/${REGION}/subnetworks/${SUBNET_NAME}"
gcloud compute addresses list \
  --project="${NETWORK_PROJECT_ID}" \
  --regions="${REGION}" \
  --filter="purpose=SERVERLESS AND status=RESERVED AND subnetwork=\"${SUBNET_URI}\"" \
  --format='value(name)'
# Delete only after verifying the subnet is exclusive to the disposable project:
# gcloud compute addresses delete <ADDRESS_NAME> --region="${REGION}" --project="${NETWORK_PROJECT_ID}"
```

---

## 11. Multi-Project External Delta Watcher (`delta_watchers`) Cutover and Day-2 Operations

Stage 02 supports both singleton mode (`enable_delta_watcher = true`) and multi-project map mode (`delta_watchers = { ... }`, mutually exclusive with `enable_delta_watcher = true`). Always keep `enable_delta_watcher = true` in Stage 01 while Stage 02 uses `delta_watchers` so the shared SA and GCS cursor bucket persist. In `v0.13.0` (`PR #132`), `extract_linked_issues` in `scripts/delta-watcher/github.py` strips closed HTML comments, fenced code blocks, and inline code spans in both singleton and `delta_watchers` map deployments.

> [!NOTE]
> All Delta Watcher jobs in one Hub share `delta_watcher_sa_email`. This provides logical isolation across cursors, scopes, and Hub wakes, not IAM isolation. See [ADR-018](adr/ADR-018-external-delta-watcher-and-hub-rbac.md).

1. **Operational stop vs. intake pause:** Setting `intake.paused = true` only blocks new dispatches and can be overridden from `HEAD:.factory/[<prefix>/]factory.yaml`. Before every cutover, sibling addition or removal, owner migration, or rollback, perform an **operational stop**: pause every affected Cloud Scheduler job (`gcloud scheduler jobs pause`), wait up to `180 s` until zero Cloud Run Job executions remain running, set `scheduler_paused = true` on **every affected entry** (both existing and replacement entries, noting that `scheduler_paused` defaults to `null` so an omitted value preserves live `gcloud` pause state without resuming a paused job), verify a single writer per cursor, then resume (by setting `scheduler_paused = false` or running `gcloud scheduler jobs resume`).
2. **Fresh install (`NONE -> MAP`, two-pass flow):** Because Hub `project_id` UUIDs exist only after Stage 03, run Pass 1 with `delta_watchers = {}`, `iap_default_user_role = "viewer"`, and the OIDC allowlists. Run Stage 03 to create projects, then run Pass 2 with `delta_watchers` and `scheduler_paused = true`. Reconcile live `/home/scion/.scion/settings.yaml` if needed, confirm the SA role is `viewer` and per-project RBAC bindings exist, then resume schedulers.
3. **Two-apply rule when adding a same-repo sibling:** Whenever a previously unscoped watcher (`scope_label = ""`) gains a sibling on the same repository, run Apply 1 first to pin `scope_label` on the existing watcher, drain cross-scope active issues, and label **both the backlog and every issue in `active_dispatched`** with the watcher's own scope label. Run Apply 2 to add the second entry (enabling `DELTA_WATCHER_SIBLING_SCOPE_LABELS` and `--sibling-contract=1`).
4. **Migrating singleton to map (`SINGLETON -> MAP`), backups, and rollback point of no return:** Perform an operational stop first and record a generation-pinned backup of the cursor before any copy or migration (`gcloud storage ls -a "gs://${DW_STATE_BUCKET}/delta-watcher/cursor.json"` followed by `gcloud storage cp "gs://${DW_STATE_BUCKET}/delta-watcher/cursor.json#<GEN>" /tmp/cursor-backup.json`). Either point the migrated map entry's `state_object` to `"delta-watcher/cursor.json"` (option A) or copy the cursor safely to the per-project path (option B):
   ```bash
   gcloud storage cp --if-generation-match=0 \
     "gs://${DW_STATE_BUCKET}/delta-watcher/cursor.json" \
     "gs://${DW_STATE_BUCKET}/delta-watcher/<key>/cursor.json"
   ```
   Keep the original `delta-watcher/cursor.json` until the first green tick on the new path. Reverse cutover (`MAP(k1) -> SINGLETON`) follows the same operational stop and must point singleton `delta_watcher_state_object` to the **latest** committed cursor (never a stale pre-cutover snapshot after `k1` has dispatched an issue), keep `delta_watcher_scion_project_id` and `delta_watcher_coordinator_agent` aligned with `k1` (or run `--migrate-owner` with `--clear-owner-*` before dropping them), and set `delta_watcher_scheduler_paused = true` until verified. **Point of no return without reconciliation:** once a second watcher (`k2`) dispatches its first issue, restoring a singleton without merging `k2`'s `dispatched_issues` into the active cursor will re-dispatch every in-flight issue stored only in `k2`'s cursor.
5. **Updating cursor owner metadata (`--migrate-owner`):** The watcher aborts on any `owner_repo` mismatch, any non-empty `X -> Y` change, and any implicit non-empty `X -> empty` clear on `owner_project_id`, `owner_coordinator`, or `owner_scope_label` (initial `"" -> non-empty` stamps log `cursor_owner_initialized`, and `owner_coordinator` is stamped only when `SCION_HUB_PROJECT_ID` is non-empty. `owner_scope_label` tracks only trusted env `DELTA_WATCHER_SCOPE_LABEL`, never `HEAD`). During an operational stop, first deploy the updated Cloud Run Job environment with `scheduler_paused = true`, then execute `--migrate-owner` as a one-off Cloud Run Job run using optimistic concurrency (`ifGenerationMatch`). Because Terraform sets `command = ["python3", "/app/watcher.py"]` only on sibling-group jobs, use the matching `--args` form:
   ```bash
   # Sibling-group job (DELTA_WATCHER_SIBLING_SCOPE_LABELS non-empty, container command is set):
   gcloud run jobs execute "<JOB_NAME>" --project="<HUB_PROJECT_ID>" --region="<REGION>" --wait \
     --args="--migrate-owner,--expect-owner-project-id=<OLD_UUID>,--expect-owner-coordinator=<OLD_COORD>,--expect-owner-scope-label=<OLD_SCOPE>"

   # Singleton or sole-repo map job (container command is unset, image uses CMD):
   gcloud run jobs execute "<JOB_NAME>" --project="<HUB_PROJECT_ID>" --region="<REGION>" --wait \
     --args="python3,/app/watcher.py,--migrate-owner,--expect-owner-project-id=<OLD_UUID>,--expect-owner-coordinator=<OLD_COORD>,--expect-owner-scope-label=<OLD_SCOPE>"
   ```
   When intentionally clearing a previously stamped field (for example returning to an unscoped singleton after emptying the matching environment variable), append `--clear-owner-scope-label`, `--clear-owner-project-id`, or `--clear-owner-coordinator` alongside the matching `--expect-owner-*` flag. If a scope label contains a comma, switch the `gcloud` list delimiter (for example `--args="^|^--migrate-owner|..."`).
6. **Removing one sibling vs. disabling all watchers:** Pause and drain affected schedulers before relaxing `DELTA_WATCHER_SIBLING_SCOPE_LABELS`. When removing `k2`, revoke and verify **only** `k2`'s Hub project role-binding (keep `k1`'s binding). When removing the last watcher (`MAP(k1) -> NONE`), revoke remaining Hub project role-bindings **before** disabling `enable_delta_watcher` in Stage 01 so the SA email lookup still succeeds. Note that setting `enable_delta_watcher = false` in Stage 01 deletes **both** the singular and `for_each` tracker-token secret resources (and deletes the GCS cursor bucket when `delta_watcher_bucket_force_destroy = true`). On an existing Lite-VM Hub, edit live `/home/scion/.scion/settings.yaml` to remove only the auto-pinned `delta_watcher_sa_email` entry without deleting explicitly configured `oidc_allowed_sa_emails` or `oidc_allowed_gcp_projects`, then restart `scion-hub.service`.
7. **Stage 01 secret preservation (`count[0]` vs. `for_each`):** Map entries may keep referencing the singular `delta_watcher_token_secret_id` without moving it. Add extra secrets via `var.delta_watcher_token_secret_ids` (distinct and disjoint from `delta_watcher_token_secret_id`). Removing a key from `delta_watcher_token_secret_ids` permanently destroys that Secret Manager secret and all of its versions. Moving a secret ID between `count[0]` and `for_each["id"]` requires explicit `terraform state mv` for both `google_secret_manager_secret` and `google_secret_manager_secret_iam_member`, with zero destroy or replace actions in `terraform plan`.
