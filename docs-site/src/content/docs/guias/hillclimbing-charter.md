---
title: "Hillclimbing Qualification Charter"
description: "Carta de qualificação E2E live no GCP, scorecard e disciplina de teardown até $0."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/HILLCLIMBING_CHARTER.md"
---
**Status:** Active (Ledger Baseline: `HC-01` through `HC-16` immutable v1, Ledger Schema v2 live since `Q-2026-12-03-01`, **6/6 `S1`–`S6` `FRESH`** through `Q-2026-12-03-02` on `scion v0.4.0-preview.5` per [ADR-022](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-022-tiered-qualification-matrix-and-shift-left-ci.md) and [ADR-023](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/adr/ADR-023-work-item-anchoring-and-pr-tokenomics.md))  
**Ledger:** [`docs/hillclimbing-runs.jsonl`](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/hillclimbing-runs.jsonl) (`schema_version: "1"` historical + `schemas/qualification-run.schema.json` v2)  
**Interactive Dashboard:** [`docs/hillclimbing-dashboard.html`](/gcp-fde-factories/interactive/hillclimbing-dashboard.html) (generated deterministically by `scripts/render-hillclimbing-report.py`)  
**Historical Gate Reference:** [core_v1_gates.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/qualification/core_v1_gates.md) (`M0.1`–`M5.3` immutable baseline)  

---

## 1. Strategic Objective

After 16 live Google Cloud campaigns (`HC-01` through `HC-16`), core factory infrastructure improved cold-start first-pass reliability from `33.3%` to `83.3%` (`18/18` end-of-round pass rate and `$0` residual cloud cost).
Live rounds `HC-13` through `HC-16` proved that remaining live defects are mainly **shift-left packaging and contract escapes** rather than unknown GCP IAM topologies.
This charter evolves qualification from monolithic full-stack runs into a **Four-Layer Qualification Pyramid (`L0`–`L3`)** and a **Six-Suite Capability Matrix (`S1`–`S6`)** with explicit `NOT_RUN` honesty and freshness tracking.

---

## 2. Four-Layer Qualification Pyramid (`L0`–`L3`)

| Layer | Trigger | Cost | Scope & Enforcement |
| :--- | :--- | :--- | :--- |
| **L0 — Unit & Governance** | Every commit / PR | `$0` | Domain suites under `tests/<domain>/`, schema validation, clean-room sanitizer, and `render-hillclimbing-report.py --check` via `./build.sh --test --cov` |
| **L1 — Shift-Left Containers & Live Scion** | Every PR | `$0` | Real `scion` binary CLI contract against `compat.yaml` and non-root Docker build + read-only `/opt/*` + login `PATH` probes via `scripts/ci-l1-smoke.sh` |
| **L2 — Targeted Live GCP Smoke** | Feature PR merge | Low ephemeral GCP | Run only the `S1`–`S6` suites touched by the PR and record partial coverage honestly with `NOT_RUN` |
| **L3 — Release Matrix & Quality Benchmark** | Release cut or Scion upgrade | Ephemeral GCP matrix | Re-qualify every `STALE` or `REGRESSED` suite in `S1`–`S6` and run Phase 2 agent outcome benchmarks (`pass@1` and first-pass Verdict rate) |

If a feature PR adds opt-in infrastructure, the operator also runs the matching feature-specific checks in [section 8](#8-feature-specific-l2-live-checks).

---

## 3. Permanent Capability Matrix (`S1`–`S6`) & Freshness Rule

Instead of appending open-ended `additive_gates` per release, every qualification round maps into six permanent suites tracked by `scripts/lib/hillclimbing_matrix.py`:

| Suite | Capability Target | Primary Topology & Verification Surface | Required Live Check Tokens | Freshness Check (`compat.yaml`) |
| :--- | :--- | :--- | :--- | :--- |
| **`S1`** | Generic / No-Sandbox | `packs/generic` + 2-project (`hub` + `inf`) + Lite VM + brownfield onboard | `ci-l1` | `FRESH` if verified on `compat.yaml` Scion pin within 3 rounds and not regressed |
| **`S2`** | ADK / Agent Engine | `packs/adk` + 3-project (`hub` + `inf` + `sbx`) + Agent Engine / Cloud Run + `ge_export` | `remote-smoke`, `verdict` | `STALE` after Scion upgrade or after 3 rounds without live pass (`REGRESSED` on `FAIL`/`PARTIAL`) |
| **`S3`** | GECX / CES | `packs/gecx` + 3-project (`hub` + `inf` + `sbx`) + `cxas` deploy + CES `runSession` | `ces` | `STALE` after Scion upgrade or after 3 rounds without live pass (`REGRESSED` on `FAIL`/`PARTIAL`) |
| **`S4`** | HA GKE / WI | `deploy/02-factory-runtime/ha-gke` + Workload Identity 4-KSA + Filestore RWX | `gke` | `STALE` after Scion upgrade or after 3 rounds without live pass (`REGRESSED` on `FAIL`/`PARTIAL`) |
| **`S5`** | Delta Watcher / Kaizen | Private Cloud Run Delta Watcher + Cloud Scheduler OIDC + Kaizen + `INV-18` audit | `delta-watcher`, `kaizen` | `FRESH` if verified on `compat.yaml` Scion pin within 3 rounds and not regressed |
| **`S6`** | Security / 403 / PT | Negative IAM boundary probes (`403`), zero-PII custom roles, and 9-SA PT harness | `403` | `FRESH` if verified on `compat.yaml` Scion pin within 3 rounds and not regressed |

---

## 4. Mandatory Live Invocation Rule (No Metadata-Only Proof)

A `GET 200` metadata readback on a deployed runtime never satisfies `L2` or `L3` qualification.
Every qualified deployment target (`Cloud Run`, `Vertex AI Agent Engine`, `CES`, or `Gemini Enterprise`) must pass an authenticated conversational turn executed by the real `sandbox_evaluator` SA.
For Vertex AI Agent Engine, `packs/adk/scripts/adk_sandbox_gate.py` enforces `l2:agent-engine-remote-smoke` (`async_create_session` plus `async_stream_query` returning non-empty model or tool output) before emitting `live-gcp-verified`.

---

## 5. Schema v2 Honest `NOT_RUN`, Ledger Validation & Regression Rule

1. Historical entries `HC-2026-11-24-01` through `HC-2026-12-01-16` remain immutable `schema_version: "1"` records inside `docs/hillclimbing-runs.jsonl`.
2. Every new qualification entry must validate against `schemas/qualification-run.schema.json` (`schema_version: "2"`), enforced automatically by `load_ledger()` in `scripts/lib/hillclimbing_renderer.py` (using `executed_suites_count` and `not_run_suites_count`).
3. Never mark unexecuted suites as implicit passes. Record skipped suites as `NOT_RUN` (and failures as `FAIL` or `PARTIAL`) with an explicit non-empty `reason` string.
4. Every defect discovered during an `L2` or `L3` live campaign must add an `L0` or `L1` regression test inside the matching domain package (`tests/<domain>/test_*.py`) tagged with `@pytest.mark.regression("<ID>")` before advancing.
5. Every `L2` and `L3` campaign must pass `scripts/audit-silent-403.py` (`INV-18`) and delete all ephemeral cloud projects and test repositories to `$0` residual cost (`INV-08`).

---

## 6. Qualification Phase 2: Agent Quality Benchmark

With functional plumbing stabilized across `HC-01`–`HC-16` (`ADR-022` superseding `ADR-012` deferral), Phase 2 measures autonomous software delivery quality inside live sandboxes using standardized benchmark tasks in [`canaries/benchmarks/tasks.yaml`](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/canaries/benchmarks/tasks.yaml) (`BM-GENERIC-01`, `BM-ADK-01`, `BM-GECX-01`, verified by `canaries/benchmarks/check_benchmark_catalog.py`) and `quality_metrics` in `schemas/qualification-run.schema.json` (executed live on `BM-ADK-01` in `Q-2026-12-03-01`: `Pass@1`, `4.1 min`, `0` review rounds, `live-gcp-verified`, and on `BM-GENERIC-01` in `Q-2026-12-03-02`: `Pass@1`, `10.5 min`, `1` cross-model review round, `4/4` mutation probes killed, `offline-verified`):

- **Single-Attempt Success (`pass@1`):** Boolean indicator of whether a canary agent resolves the benchmark task without human intervention.
- **First-Pass Verdict Rate (`first_pass_verdict_rate_pct`):** Target `>= 85%` of PRs achieving `live-gcp-verified` (or `offline-verified` for `deploy_target: none`) on first Verdict submission.
- **Review Rounds (`review_rounds`):** Target `<= 2` cross-model review cycles from initial PR to merge readiness. A review counts only if the reviewer model family differs from the author model family (`INV-24`).
- **Wall-Clock & Tokenomics (`wall_clock_min`, `tokens_total`, `cost_usd`):** Captured zero-token from Scion `usage --by agent,model --json` + `list --deleted` via `core-gcp-fde/scripts/pr_unit_economics.py --out-quality-metrics` (`INV-21`, `INV-22`), omitting `tokens_total`/`cost_usd` when `measurement_status` is `calls_only`.

---

## 7. Program Ledger (`HC-01`–`HC-16` & `Q-01`–`Q-06`)

All 22 qualification campaigns remain queryable in `docs/hillclimbing-runs.jsonl` and rendered in [`docs/hillclimbing-dashboard.html`](/gcp-fde-factories/interactive/hillclimbing-dashboard.html):

| Round Group | Release | Primary Scope Verified | End-of-Round Teardown |
| :--- | :--- | :--- | :--- |
| `HC-01`–`HC-03` | `acém v0.4.0` | Cross-project 3-project LZ, ADC quota routing (`ADR-013`), CES & ADK live runs, WIF | `$0` residual |
| `HC-04`–`HC-06` | `acém v0.4.0` | Day-2 upgrade/rollback, DRS FinOps toggle, `google-agents-cli`, 11.7h soak | `$0` residual |
| `HC-07` | `bife v0.5.0` | Dual-runtime cold-start release gate (`0` showstoppers across Lite VM + GKE) | `$0` residual |
| `HC-08`–`HC-09` | `contra-filé v0.6.0` | 2-project no-Sandbox + `packs/generic`, Knowledge Plane, 5 OSS repos on 1 Hub | `$0` residual |
| `HC-10`–`HC-12` | `costela v0.7.0` | 4-SA autonomous delegation, GKE multi-pack, Sandbox Builder, `INV-18` audit | `$0` residual |
| `HC-13`–`HC-15` | `costela` Wave 1–2 | Scion `preview.4`, External Delta Watcher, CVE container lockdown, `factory.yaml` | `$0` residual |
| `HC-16` | `cupim v0.8.0` | Scion `preview.5`, `fde-factory doctor`, scheduled Janitor (`ADR-021`), `INV-18` | `$0` residual |
| `Q-2026-12-03-01` | `cupim v0.8.0+q01` | Ledger v2 debut (`S2` ADK + `BM-ADK-01` Pass@1, `S3` GECX/CES, `S4` HA GKE `1.36.4` WI, `S6` 403/PT/`INV-18`), `6/6` `FRESH`, `Q01-F1`/`Q01-F2` fixed | `$0` residual |
| `Q-2026-12-03-02` | `cupim v0.8.0+q02` | Issue #22 Work-Item Anchoring & Per-PR Unit Economics (`S1` Generic + `BM-GENERIC-01` Pass@1 autonomous labeled pipeline, `S5` Delta Watcher `[work_item=issue-1]` + `INV-19` zero echo + live `usage`/`list --deleted` golden fixtures, `S6` baseline `403` + `10/10` PT + `/opt/*` RO + `INV-18` `0` denials), `6/6` `FRESH`, `Q02-F1`–`Q02-F4` fixed | `$0` residual |
| `Q-2026-12-03-03` | `cupim v0.8.0+q03` | Issue #30 opt-in BigQuery Analytical Plane (`ADR-024`, `INV-23`): Stage 01 + 0 drift, double-ingestion idempotency (0 duplicate `MERGE` keys), `kaizen_viewer` views, `6/6` Split-SA `403` probes, `S6` + `INV-18` with `Q03-F1`..`Q03-F3` fixed (audit now counts status code `7`) | `$0` residual |
| `Q-2026-12-03-04` | `cupim v0.8.0+q04` | L0–L3 full matrix on 2 parallel topologies: `S1`–`S6` all re-qualified with the fixed `INV-18` audit, `BM-ADK-01` (Pass@1, 1.6 min) and `BM-GENERIC-01` (Pass@1, 14.6 min), BigQuery track + live CI WIF export, `Q04-A-F1`..`F4` and `Q04-B-F1`..`F5` fixed, `Q04-B-F3` open | `$0` residual |
| `Q-2026-12-04-05` | `cupim v0.8.0+q05` | Live `ADR-025` cross-vendor matrix (`S1`–`S6` 6/6 `FRESH`) on 2 topologies sharing a persistent Claude Inference project. `BM-GENERIC-01` (18.8 min) and `BM-ADK-01` (7.05 min) passed Pass@1 with Gemini authors and Claude Opus 5.5 reviewers. Zero hardcoded model IDs, `$0` Claude `doctor` probes, `INV-18` `0` denials, and `Q05-F1`..`Q05-F3` fixed | `$0` residual |
| `Q-2026-12-04-06` | `cupim v0.8.0+q06` | Live `ADR-026` (`L2`) native Scion token budgets and estimated-only FinOps on `<q06-hub>` + `<shared-inf>` (`S1` + `S6`, `6/6` `FRESH`). Verified Stage 01 without Billing Budgets (`90` resources, `0` diff, retired billing view HTTP `404`), Hub system seeding (`5 -> 13`), fail-closed `H1` + `If-Match` update + `M1` declarative clear, sibling isolation (`consumed=0`), empirical `/usage/budgets` metering (`consumed=43564 == summable_tokens`), 2x idempotent BigQuery `MERGE`, `doctor --mode post-hub`, `INV-18` `0` denials, and `Q06-F1` (`claude-haiku-4-5` auxiliary pricing) fixed | `$0` residual |

---

## 8. Feature-Specific `L2` Live Checks

### 8.1 Opt-In BigQuery Analytical Plane (`ADR-024`, `INV-23`)

If an `L2` campaign sets `enable_bigquery_analytics = true`, the operator runs these checks in the ephemeral Hub project.
The operator records ingestion evidence under suite `S5` and negative IAM evidence under suite `S6`.

| Check | Procedure | Pass Criterion |
| :--- | :--- | :--- |
| **Teardown setting** | Set `bigquery_force_destroy = true` in the ephemeral Stage 01 tfvars before the first apply. | One `terraform destroy` deletes both datasets, the core tables, and the views with `$0` residual cost (`INV-08`). |
| **Doctor probes** | Run `fde-factory doctor --mode post-hub` with the Stage 01 outputs. | No `post_hub_bq_*` check reports `fail` or `warn`. The default `projectWriters` dataset ACL passes when project IAM proves zero factory Editors (`Q03-F2`). If project IAM is unreadable, the operator records the `warn`. |
| **Double-ingestion idempotency** | Export the same Verdict, JUnit XML, and Kaizen snapshot twice with `core-gcp-fde/scripts/bq_export.py` and the same `--run-attempt` value. | Each core table holds zero duplicate `MERGE` keys after the second export. |
| **Read-only view queries** | Query `v_po_weekly_summary` and `v_flaky_tests_30d` as `kaizen_viewer` (requires `enable_kaizen_gcp_obs = true`). | Both queries succeed. `kaizen_viewer` performs zero writes. |
| **Negative Split-SA probes** | Attempt a table write as `worker` and as `kaizen_viewer`. Attempt a table delete and a schema update as `analytics_writer`. | Every attempt returns HTTP `403`. |
| **Staging cleanup** | List the tables in `<dataset>_staging` after all exports. | The table count is `0`. |
| **Silent denial audit** | Wait about 3 minutes after the last probe. Run `scripts/audit-silent-403.py` with one `--probe-principal` per probe service account (`INV-18`). | The audit reports zero unexpected denials. Probe denials appear under `probe_findings` because the audit counts status code `7` (`Q03-F3`). GKE bootstrap RBAC denials appear under `gke_platform_denials` (`Q04-A-F4`). |

The duplicate-key query below checks `pr_verdicts`.
The operator applies the same pattern to the other core tables with their `MERGE` keys from `scripts/lib/bq_schema.py`.

```sql
SELECT repo_slug, pr_number, commit_sha, COUNT(*) AS copies
FROM `<HUB_PROJECT_ID>.factory_analytics.pr_verdicts`
GROUP BY repo_slug, pr_number, commit_sha
HAVING COUNT(*) > 1
```

If the operator skips a check, the operator records the affected suite as `NOT_RUN` with an explicit `reason` (section 5).

### 8.2 Cross-Model Review Premise (`ADR-025`, `INV-24`)

Every `L2` or `L3` round that runs a Phase 2 benchmark checks the cross-model premise live.
The operator records the evidence under the suite that runs the benchmark (`S1` or `S2`).

| Check | Procedure | Pass Criterion |
| :--- | :--- | :--- |
| **Spawn resolver** | Run `python3 /opt/gcp-fde/factory_onboard.py routing --repo . --role code-reviewer` inside the coordinator container. | The command exits `0`. The `family` value differs from the `family` value for `developer`. |
| **Live model families** | After the benchmark, run `scion usage --by agent,model --json` and match agents to `work_phase` labels. | Every `review` and `security` agent ran on a model family that differs from every `build` and `rework` agent. |
| **Claude preflight (`cross-vendor`)** | Run `fde-factory doctor --mode pre-hub --inference-project <INF>` against the Inference project. | `org_policy:vertexai.allowedModels`, `org_policy:vertexai.allowedPartnerModelFeatures`, and `pre_hub_claude_model_garden` report `pass` at zero token cost (`$0`). |
| **Negative gate** | Set `model_routing.code-reviewer.model` to `large` in a scratch copy of `.factory/factory.yaml`. Run `factory_onboard.py validate` on the copy. | The command exits non-zero with a `same family` error that cites `ADR-025`. |

Live campaigns may share one persistent Inference project with Claude already enabled in Model Garden. Pass `existing_inference_predict_role_id = "vertexInferencePredict"` in Stage 01 and `--principal-filter <prefix>` to `scripts/audit-silent-403.py`. Hub and Sandbox projects stay 100% ephemeral (`$0` residual). If the live model families collide, the operator records the benchmark suite as `FAIL` and opens a finding with layer `factory-runtime`.
