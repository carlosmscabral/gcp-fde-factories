---
title: "Upgrades, Workarounds & Destilação"
description: "Sincronização semanal de upstreams, gate de promoção em 2 etapas, TTL de workarounds e destilação de campo."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/UPGRADE_AND_MAINTENANCE.md"
---
This guide defines how maintainers upgrade pinned upstream dependencies, retire tracked workarounds, and promote recurring field lessons into `core-gcp-fde/` and `packs/*`.

---

## 1. Automated Upstream Drift Watch (`scripts/sync-upstreams.py`)

`gcp-fde-factories` forbids floating `@main`, `@HEAD`, or `:latest` references across `compat.yaml`, `packs/*/compat.yaml`, `skills.lock`, `vendor/*/UPSTREAM_PIN.yaml`, and Terraform defaults ([INV-05](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/INVARIANTS.md)).

1. Run a read-only drift check from the repository root and freeze the exact upstream snapshot:
   ```bash
   python3 scripts/sync-upstreams.py --check --component all --snapshot-out /tmp/upstream-snapshot.json
   ```
2. Apply updates transactionally to local pin files (preserving YAML comments, updating Dockerfiles/Terraform/NOTICE/vendored templates, and rolling back on validation failure):
   ```bash
   python3 scripts/sync-upstreams.py --apply --component all --snapshot /tmp/upstream-snapshot.json --pr-body-out /tmp/upstream-pr.md
   ```
3. Run offline tests with `--snapshot <file.json>` to simulate upstream bumps without network access.
4. `.github/workflows/upstream-drift-watch.yml` runs every Monday at `09:00 BRT` (`12:00 UTC`). Job `detect-and-validate` runs read-only (`contents: read`, `persist-credentials: false`), executes the full Stage 1 gate (`4/4` pack checks, Release Kits, `pytest --cov`, canaries, `--live-scion` and dashboard regeneration on Scion bumps, sanitizer, and Terraform validation), and uploads a validated patch artifact. Job `publish-pr-or-alert` applies the patch, pushes branch `bot/upstream-drift`, opens or updates a review-gated pull request without auto-merge, and triggers `ci.yml` via `workflow_dispatch`. If any step fails, `publish-pr-or-alert` opens or comments on an alert issue linking to the workflow run.
5. **Required GitHub repository setting:** Enable **Settings -> Actions -> General -> Workflow permissions -> Allow GitHub Actions to create and approve pull requests** so `publish-pr-or-alert` can open `bot/upstream-drift` PRs.

---

## 2. Two-Stage Safe Upgrade and Promotion Gate

Every upstream bump (`scion`, `agent-team`, `agents-cli`, `cxas-scrapi`, or external skills) must pass two sequential promotion stages before merging into `main`.

### Stage 1 — Automated Pull Request CI (`$0`, `L0` + `L1`)

1. Run `./build.sh --check` across `packs/gecx`, `packs/adk`, `packs/generic`, and `packs/_template-pack`.
2. Build offline Release Kits for all four packs to confirm zero external `gh://` URIs remain.
3. Run `./build.sh --test --cov` and verify all domain test packages under `tests/` pass.
4. Run live CLI contract canaries and container probes via `./scripts/ci-l1-smoke.sh --all`:
   - `canaries/scion/check_cli_contract.py --live-scion` verifies the exact SHA-256-checked `scion` binary against `canaries/scion/cli_contract.json`.
   - The same canary seeds the embedded harness-configs in a throwaway `HOME` and compares their `model_aliases` with `compat.yaml` `models.tier_aliases` (`ADR-025`). If the canary reports drift, update `models.tier_aliases` in every `compat.yaml` file and in the CLI snapshot. Then verify that `cross-model` (`extra-large` vs `medium`) and `cross-vendor` (`antigravity` vs `claude`) still resolve to distinct model families or vendors.
   - Container smoke probes validate non-root execution, read-only `/opt/*` permissions, login shell `PATH`, and `FINAL_USER=root` compatibility.
5. Verify context budgets (`scripts/lib/budget_engine.py`), `WORKAROUNDS.yaml` 90-day TTLs, `scripts/sanitize-public-check.py`, and Terraform validation across Stage 01 and Stage 02.

### Stage 2 — Live GCP Qualification Gate (`L2` / `L3`)

Before merging a `scion` or runtime toolchain bump into `main`:

1. Inspect the `S1`–`S6` Freshness Matrix in `docs/hillclimbing-dashboard.html` (or `scripts/lib/hillclimbing_matrix.py`).
2. Execute a live ephemeral GCP qualification run (`L2` for targeted pack bumps or `L3` for `scion` bumps and release cuts) following [HILLCLIMBING_CHARTER.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/HILLCLIMBING_CHARTER.md).
3. Verify Gate `M2.6` (`backup -> apply -> rollback` with zero lost project templates or schedules) whenever `scion` changes.
4. Verify zero unexpected IAM denials (`scripts/audit-silent-403.py`, [INV-18](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/INVARIANTS.md)) and `$0` residual teardown ([INV-08](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/INVARIANTS.md)).
5. Verify the cross-model premise live ([INV-24](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/INVARIANTS.md)). `scion usage --by agent,model --json` must show a reviewer model family that differs from the author model family for every benchmark work item.
6. Append a validated `schema_version: "2"` entry to `docs/hillclimbing-runs.jsonl`, regenerate `docs/hillclimbing-dashboard.html`, update `canary:` metadata and `pack_version` in `compat.yaml`, and publish structured upgrade notes in `CHANGELOG.md` for already-deployed customer Hubs.

---

## 3. `WORKAROUNDS.yaml` 90-Day TTL and Retirement Workflow

`WORKAROUNDS.yaml` tracks temporary platform or SDK mitigations with a strict 90-day ceiling enforced by `./build.sh --check`.

1. When `scripts/sync-upstreams.py` detects drift for a component (such as `scion` or `cxas-scrapi`), it appends every matching `WORKAROUNDS.yaml` `removal_test` item to the pull request checklist.
2. During Stage 2 live qualification, execute each listed `removal_test` against the upgraded version.
3. If the upstream defect is fixed, delete the workaround code path, remove the entry from `WORKAROUNDS.yaml`, and record the retirement in `CHANGELOG.md` and the `WORKAROUNDS.yaml` header comment.
4. If the upstream defect remains open, document the live verification result, update `component` and `expires_date` within a new 90-day window, and keep the regression test active.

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
   - **Public Clean-Room Gate ([ADR-011](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-011-public-clean-room-and-runtime-denylist.md)):** Run `python3 scripts/sanitize-public-check.py` to confirm zero internal links, corporate emails, billing IDs, project numbers, or customer identifiers.
   - **Public Provenance Gate:** Attach an explicit `source:` field (public documentation URL or reproducible `canaries/` test path) to every normative H2 skill section.
   - **Context Budget Gate:** Run `./build.sh --check` across all packs to verify `max_lines_per_pack_skill`, `max_delta_rules`, and `max_total_lines_per_role`.
5. Add a deterministic regression test under `tests/<domain>/test_*.py` tagged with `@pytest.mark.regression("<ID>")` and open a review-gated pull request.

---

## 5. Opt-In BigQuery Analytical Plane Maintenance (`ADR-024`, `INV-23`)

These steps apply only to Hubs with `enable_bigquery_analytics = true`. Git JSON artifacts stay the system of record, so a BigQuery problem never blocks a PR or a Kaizen cycle.

### 5.1 Runtime Image Digest Bump

1. Re-run `stage-release-kit.sh --mode rebuild` after the upgrade so every `<pack>-runtime` image contains `/opt/gcp-fde/bq_export.py`. The base image build runs `bq_export.py --help` as a smoke check.
2. Update the digest repository variable of each factory (`GENERIC_RUNTIME_IMAGE_DIGEST`, `ADK_RUNTIME_IMAGE_DIGEST`, or `GECX_RUNTIME_IMAGE_DIGEST`) to the new `@sha256:` digest.
3. If a Verdict Gate run still uses an older digest, the export step emits `::warning title=BigQuery export::` and the PR continues.

### 5.2 Two-Step Opt-Out

While `bigquery_force_destroy = false`, the 4 core tables keep `deletion_protection` and Terraform refuses to delete the non-empty core dataset. To delete the analytical plane:

1. Set `bigquery_force_destroy = true` and run `terraform apply` on Stage 01.
2. Set `enable_bigquery_analytics = false` and run `terraform apply` again.

Ephemeral qualification tfvars set `bigquery_force_destroy = true` from the first apply so teardown reaches `$0` in one destroy.

### 5.3 Data Recovery (7-Day Time Travel)

The core dataset sets `max_time_travel_hours = "168"`. A dataset administrator (never `analytics_writer`, which has no `tables.create` or `tables.delete`) can read or preserve a table state from the last 7 days:

```sql
-- Inspect the table state from 24 hours ago
SELECT COUNT(*) AS rows_before
FROM `<HUB_PROJECT_ID>.factory_analytics.pr_verdicts`
  FOR SYSTEM_TIME AS OF TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR);

-- Preserve that state as a table snapshot before any repair
CREATE SNAPSHOT TABLE `<HUB_PROJECT_ID>.factory_analytics.pr_verdicts_snap_20261202`
CLONE `<HUB_PROJECT_ID>.factory_analytics.pr_verdicts`
  FOR SYSTEM_TIME AS OF TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR);
```

For losses older than 7 days, re-export the JSON artifacts kept in the customer repository (`.factory/verdicts/`, `.factory/kaizen/snapshots/`) with `bq_export.py`. The idempotent `MERGE` never duplicates rows. JUnit and eval case rows come back only if the CI reports still exist.

---

## 6. Upgrading to Native Scion Token Budgets and Estimated-Only FinOps (`ADR-026`, `INV-25`)

Upgrading an existing Stage 01 deployment from pre-`ADR-026` releases requires zero downtime for running Scion Hubs, agents, or BigQuery core tables.

1. **Preserve existing Cloud Billing Budgets without `billing.budgets.delete`:** `deploy/01-landing-zone/finops.tf` declares `removed` blocks with `lifecycle { destroy = false }` (`Terraform >= 1.7.0`) for `google_billing_budget.inference_budget` and `google_pubsub_topic.budget_alerts`. Terraform forgets both resources from state without deleting Finance's existing Billing alert and without requiring Billing Budgets Admin permissions. If your state runner uses an older Terraform binary, run `terraform state rm 'google_billing_budget.inference_budget' 'google_pubsub_topic.budget_alerts'` before `terraform plan`.
2. **Clean retired `.tfvars` variables:** Delete `billing_account_id`, `monthly_budget_usd`, `enable_budget_pubsub_topic`, `billing_export_table_fqn`, `billing_export_location`, and `enable_billing_export_authorized_view` from local Stage 01 `.tfvars` files before running `terraform apply`. When `enable_bigquery_analytics = true`, Terraform removes only the retired `v_billing_reconciled_pr_cost` SQL view and leaves all four core tables and both operational views untouched.
3. **Reconcile project-scoped `limits.token_budgets` in Stage 03:** Export `SCION_HUB_TOKEN` with `quota:read`, `quota:create`, `quota:update`, and `project:update` scopes (or pass `--allow-missing-project-limits` on a shared Hub where Platform Hub Admins manage budgets) before running `bootstrap-hub-project.sh apply`. Verify active budgets via `fde-factory doctor --mode post-hub --hub <HUB_URL>`.

### 5.4 CMEK and Location Gotchas

- If the operator sets `bigquery_kms_key_name`, Stage 01 grants `roles/cloudkms.cryptoKeyEncrypterDecrypter` to the BigQuery service agent. IAM propagation can take about 60 seconds. If the first `terraform apply` fails to create a dataset with a Cloud KMS permission error, wait and run `terraform apply` once more.
- The KMS key location must equal the dataset location (`bigquery_location`, or `region` when empty). A Terraform precondition stops the plan when they differ.
- When updating active models in `compat.yaml` or `packs/*/compat.yaml`, also update `core-gcp-fde/data/model-pricing.yaml` with verified public Vertex AI list prices so the L0 rate-card parity test (`INV-25`) passes.
