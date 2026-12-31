# Factory Qualification Charter: Tiered Regression Pyramid (`L0`–`L3`) & Live E2E Matrix

**Status:** Active under Ledger Schema v2 per [ADR-022](adr/ADR-022-tiered-qualification-matrix-and-shift-left-ci.md) and [ADR-026](adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md). Check live freshness in [`docs/QUALIFICATION_STATUS.md`](QUALIFICATION_STATUS.md).  
**Ledger:** [`docs/hillclimbing-runs.jsonl`](hillclimbing-runs.jsonl) (`schemas/qualification-run.schema.json` v2)  
**Qualification Status Matrix:** [`docs/QUALIFICATION_STATUS.md`](QUALIFICATION_STATUS.md) (generated deterministically by `scripts/render-hillclimbing-report.py`)  
**Legacy Archive:** Legacy `HC-01`–`HC-16` (`core_v1`) runs and gate snapshots remain archived in GitHub Releases (`v0.8.0`)  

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
| **`S1`** | Generic / Shared-Hub | `packs/generic` (`deploy_target: none`) + Lite VM + onboard (2-project `hub` + `inf`, or shared 3-project Hub with split evidence below) | `ci-l1` | `FRESH` if verified on `compat.yaml` Scion pin within 3 rounds and not regressed |
| **`S2`** | ADK / Agent Engine | `packs/adk` + 3-project (`hub` + `inf` + `sbx`) + Agent Engine / Cloud Run + `ge_export` | `remote-smoke`, `verdict` | `STALE` after Scion upgrade or after 3 rounds without live pass (`REGRESSED` on `FAIL`/`PARTIAL`) |
| **`S3`** | GECX / CES | `packs/gecx` + 3-project (`hub` + `inf` + `sbx`) + `cxas` deploy + CES `runSession` | `ces` | `STALE` after Scion upgrade or after 3 rounds without live pass (`REGRESSED` on `FAIL`/`PARTIAL`) |
| **`S4`** | HA GKE / WI Substrate | External HA GKE Standard substrate fixture: Workload Identity 4-KSA, Filestore CSI/CRD, flat-broker RBAC, CEL prefix (optional Helm Hub pod and RWX mount) | `gke` | `STALE` after Scion upgrade or after 3 rounds without live pass (`REGRESSED` on `FAIL`/`PARTIAL`) |
| **`S5`** | Delta Watcher / Kaizen | Portable Cloud Run v2 Job Delta Watcher + Cloud Scheduler OAuth2 + Kaizen + `INV-18` audit | `delta-watcher`, `kaizen` | `FRESH` if verified on `compat.yaml` Scion pin within 3 rounds and not regressed |
| **`S6`** | Security / 403 / PT | Negative IAM boundary probes (`403`), zero-PII custom roles, and Split-SA PT harness | `403` | `FRESH` if verified on `compat.yaml` Scion pin within 3 rounds and not regressed |

### 3.1 Scope & Split-Evidence Rules

- **`S1` shared-Hub split evidence:** During a multi-suite `L3` round, the operator may run `packs/generic` (`deploy_target: none`) on the shared 3-project Hub (`hub` + `inf` + `sbx`) if Stage 01 Terraform tests and the latest prior live run for those toggles cover `create_custom_vpc=false` and `enable_sandbox_project=false`. Set `proofs.shared_hub_split_evidence: true` in the `S1` ledger entry (or `false` on a dedicated 2-project run) and record the split evidence in the release notes. This split-evidence rule exempts the unchanged 2-project and BYO-VPC toggles from the 3-round live refresh requirement. If a PR changes Stage 01 `enable_sandbox_project` or `create_custom_vpc`, run a live apply that exercises the changed toggle directly (`enable_sandbox_project=false` or `create_custom_vpc=false`).
- **`S4` substrate-only scope:** This repository maintains no Stage 02 HA GKE module. `S4` therefore qualifies an external HA GKE Standard substrate fixture (Workload Identity 4-KSA STS, Filestore CSI and CRD, flat-broker RBAC, and Secret Manager CEL prefix). A Helm-installed Scion Hub pod and a live RWX PVC mount stay optional unless a PR changes Helm or PVC integration. Set `proofs.substrate_only: true` when you omit them (matching `Q-01`, `Q-04`, `Q-09`, and `Q-11`), or `proofs.substrate_only: false` when you run a full Helm Hub pod and live RWX mount.

---

## 4. Mandatory Live Invocation Rule (No Metadata-Only Proof)

A `GET 200` metadata readback on a deployed runtime never satisfies `L2` or `L3` qualification.
Every qualified deployment target (`Cloud Run`, `Vertex AI Agent Engine`, `CES`, or `Gemini Enterprise`) must pass an authenticated conversational turn executed by the real `sandbox_evaluator` SA.
For Vertex AI Agent Engine, `packs/adk/scripts/adk_sandbox_gate.py` enforces `l2:agent-engine-remote-smoke` (`async_create_session` plus `async_stream_query` returning non-empty model or tool output) before emitting `live-gcp-verified`.

---

## 5. Schema v2 Honest `NOT_RUN`, Ledger Validation & Regression Rule

1. Every qualification entry in `docs/hillclimbing-runs.jsonl` must validate against `schemas/qualification-run.schema.json` (`schema_version: "2"`), enforced automatically by `load_ledger()` in `scripts/lib/hillclimbing_matrix.py` (using `executed_suites_count` and `not_run_suites_count`). Legacy v1 `HC-01`–`HC-16` history stays archived in GitHub Releases (`v0.8.0`).
2. Never mark unexecuted suites as implicit passes. Record skipped suites as `NOT_RUN` (and failures as `FAIL` or `PARTIAL`) with an explicit non-empty `reason` string.
3. Every defect discovered during an `L2` or `L3` live campaign must add an `L0` or `L1` regression test inside the matching domain package (`tests/<domain>/test_*.py`) tagged with `@pytest.mark.regression("<ID>")` before advancing.
4. Every `L2` and `L3` campaign must pass `scripts/audit-silent-403.py` (`INV-18`), delete all ephemeral cloud projects to `$0` residual cost, and delete or archive ephemeral test repositories (`INV-07`, `INV-16`). Never hide raw denial counts or relax the global classifier to pass a run. The sole exception to a zero-unexpected-denial exit is `S4` when transient Workload Identity propagation `k8s_container` `stderr` entries occur only in probe pods before they reach `TOKEN_OK=yes` with `0` Cloud Audit Log denials. In that case, disclose the exact raw count, the time window, and a ledger finding, and score `S4` as `PASS_WITH_FRICTION` (never `PASS`).

---

## 6. Qualification Phase 2: Agent Quality Benchmark

With functional plumbing stabilized across `HC-01`–`HC-16` (`ADR-022` superseding `ADR-012` deferral), Phase 2 measures autonomous software delivery quality inside live sandboxes using standardized benchmark tasks in [`canaries/benchmarks/tasks.yaml`](../canaries/benchmarks/tasks.yaml) (`BM-GENERIC-01`, `BM-ADK-01`, `BM-GECX-01`, verified by `canaries/benchmarks/check_benchmark_catalog.py`) and `quality_metrics` in `schemas/qualification-run.schema.json` (executed live on `BM-ADK-01` in `Q-2026-12-03-01`: `Pass@1`, `4.1 min`, `0` review rounds, `live-gcp-verified`, and on `BM-GENERIC-01` in `Q-2026-12-03-02`: `Pass@1`, `10.5 min`, `1` cross-model review round, `4/4` mutation probes killed, `offline-verified`):

- **Single-Attempt Success (`pass@1`):** Boolean indicator of whether a canary agent resolves the benchmark task without human intervention.
- **First-Pass Verdict Rate (`first_pass_verdict_rate_pct`):** Target `>= 85%` of PRs achieving `live-gcp-verified` (or `offline-verified` for `deploy_target: none`) on first Verdict submission.
- **Review Rounds (`review_rounds`):** Target `<= 2` cross-model review cycles from initial PR to merge readiness. A review counts only if the reviewer model family differs from the author model family (`INV-24`).
- **Wall-Clock & Estimated Cost (`wall_clock_min`, `tokens_total`, `cost_usd`):** Captured zero-token from Scion `usage --by agent,model --json` + `list --deleted` via `core-gcp-fde/scripts/pr_unit_economics.py`, omitting `tokens_total`/`cost_usd` when `measurement_status` is `calls_only`.

---

## 7. Program Ledger (Single Source of Truth)

All Schema v2 qualification campaigns are recorded append-only in [`docs/hillclimbing-runs.jsonl`](hillclimbing-runs.jsonl) and rendered deterministically into [`docs/QUALIFICATION_STATUS.md`](QUALIFICATION_STATUS.md) by `scripts/render-hillclimbing-report.py` (enforced by CI via `--check`). Do not duplicate per-campaign summary rows or run counts in hand-written Markdown files.

---

## 8. Feature-Specific `L2` Live Checks

### 8.1 Cross-Model Review Premise (`ADR-025`, `INV-24`)

Every `L2` or `L3` round that runs a Phase 2 benchmark checks the cross-model premise live.
The operator records the evidence under the suite that runs the benchmark (`S1` or `S2`).

| Check | Procedure | Pass Criterion |
| :--- | :--- | :--- |
| **Spawn resolver** | Run `python3 /opt/gcp-fde/factory_onboard.py routing --repo . --role code-reviewer` inside the coordinator container. | The command exits `0`. The `family` value differs from the `family` value for `developer`. |
| **Live model families** | After the benchmark, run `scion usage --by agent,model --json` and match agents to `work_phase` labels. | Every `review` and `security` agent ran on a model family that differs from every `build` and `rework` agent. |
| **Claude preflight (`cross-vendor`)** | Run `fde-factory doctor --mode pre-hub --inference-project <INF>` against the Inference project. | `org_policy:vertexai.allowedModels`, `org_policy:vertexai.allowedPartnerModelFeatures`, and `pre_hub_claude_model_garden` report `pass` at zero token cost (`$0`). |
| **Negative gate** | Set `model_routing.code-reviewer.model` to `large` in a scratch copy of `.factory/factory.yaml`. Run `factory_onboard.py validate` on the copy. | The command exits non-zero with a `same family` error that cites `ADR-025`. |

Live campaigns may share one persistent Inference project with Claude already enabled in Model Garden. Pass `existing_inference_predict_role_id = "vertexInferencePredict"` in Stage 01 and `--principal-filter <prefix>` to `scripts/audit-silent-403.py`. Hub and Sandbox projects stay 100% ephemeral (`$0` residual). If the live model families collide, the operator records the benchmark suite as `FAIL` and opens a finding with layer `factory-runtime`.

### 8.2 Optional Stage 02 Cloud Run IAP Proxy (`enable_iap_proxy = true`)

Standard `S1`–`S6` suites validate private IAP TCP/SSH tunneling (`35.235.240.0/20`) on the Hub VM. When a campaign or customer enables the additive Stage 02 Cloud Run HTTPS Web UI proxy (`deploy/02-factory-runtime/lite-vm/iap_proxy.tf`), verify these live checks:

| Check | Procedure | Pass Criterion |
| :--- | :--- | :--- |
| **Zero `allUsers` exposure** | Run `gcloud run services get-iam-policy <prefix>-iap-proxy --region <REG> --project <HUB>`. | Only `service-<HUB_NUM>@gcp-sa-iap.iam.gserviceaccount.com` holds `roles/run.invoker`. Neither `allUsers` nor `allAuthenticatedUsers` appears. |
| **Native IAP gate** | Request `GET https://<iap_proxy_service_uri>/` without credentials, then with an authorized principal's IAP identity token. | Unauthenticated call returns `302`/`401`/`403` from IAP. Authorized principal reaches Scion Hub and resolves identity via `server.auth.proxy.iap.audience`. |
| **Direct VPC Egress reachability** | Check `/proxy-healthz` and Web UI login/WebSocket session. | Proxy reaches `http://<hub_internal_ip>:8080` through Stage 01 `allow_proxy_hub` firewall with zero public IP on the VM. |
| **Headless `--auth-mode iap-sa` & `/api/v1/auth/me`** | On a fresh Scion `v0.5.0` Hub, run `fde-factory doctor --mode post-hub --landing-zone <lz.json> --stage02-outputs <s02.json> --profile <factory.yaml> --auth-mode iap-sa` once to register the SA, run `scion admin promote` on the Hub VM, and wait up to `60 s` (or restart `scion-hub.service`). Then re-run `doctor` plus headless Stage 03 (`platform-init`, `apply`, `M2.6` `backup`/`rollback`). | `signJwt` + `Proxy-Authorization` passes `post_hub_iap_admin_role` (`/api/v1/auth/me` HTTP `200` `role=admin`, `Q07-F3`), `post_hub_iap_cli_auth_source`, and `post_hub_public_url`. `SCION_TRANSPORT_TOKEN_CMD` + `curl -q -K -` authenticate CLI and REST calls directly without a loopback proxy (sending `Content-Length: 0` on empty `POST`/`PUT`/`PATCH` and refusing `3xx` redirects, `Q07-F5`). External HTTPS transfer URLs (`Q07-F4`, `Q07-F6`) are no longer rewritten client-side and require `PRESERVE_HOST=true` on a Scion `v0.5.0` `cloudrun-iap-proxy` image plus `server.hub.public_url` and `SCION_SERVER_BASE_URL` (or `server.trusted_proxies`). `hub_admin_act_as` (`Q07-F7`) permits headless `scion start` while keeping zero project roles on `hub_admin`. |

