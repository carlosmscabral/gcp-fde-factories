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
   - Container smoke probes validate non-root execution, read-only `/opt/*` permissions, login shell `PATH`, and `FINAL_USER=root` compatibility.
5. Verify context budgets (`scripts/lib/budget_engine.py`), `WORKAROUNDS.yaml` 90-day TTLs, `scripts/sanitize-public-check.py`, and Terraform validation across Stage 01 and Stage 02.

### Stage 2 — Live GCP Qualification Gate (`L2` / `L3`)

Before merging a `scion` or runtime toolchain bump into `main`:

1. Inspect the `S1`–`S6` Freshness Matrix in `docs/hillclimbing-dashboard.html` (or `scripts/lib/hillclimbing_matrix.py`).
2. Execute a live ephemeral GCP qualification run (`L2` for targeted pack bumps or `L3` for `scion` bumps and release cuts) following [HILLCLIMBING_CHARTER.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/HILLCLIMBING_CHARTER.md).
3. Verify Gate `M2.6` (`backup -> apply -> rollback` with zero lost project templates or schedules) whenever `scion` changes.
4. Verify zero unexpected IAM denials (`scripts/audit-silent-403.py`, [INV-18](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/INVARIANTS.md)) and `$0` residual teardown ([INV-08](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/INVARIANTS.md)).
5. Append a validated `schema_version: "2"` entry to `docs/hillclimbing-runs.jsonl`, regenerate `docs/hillclimbing-dashboard.html`, update `canary:` metadata and `pack_version` in `compat.yaml`, and publish structured upgrade notes in `CHANGELOG.md` for already-deployed customer Hubs.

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
