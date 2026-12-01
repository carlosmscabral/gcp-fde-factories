---
title: "Hillclimbing Qualification Charter"
description: "Carta de qualificação E2E live no GCP, scorecard e disciplina de teardown até $0."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/HILLCLIMBING_CHARTER.md"
---
This charter defines the empirical qualification program for `gcp-fde-factories`.
The program uses a practical, functional-first Hillclimbing loop.
Each round proves that real factories deploy, bootstrap, author, publish, verify, and tear down cleanly in live Google Cloud projects before optimizing latency or throughput.

## Qualification Strategy

```mermaid
flowchart LR
  W0["Level 0\nStatic & Kit Gates"] --> W1["Level 1\nLive GCP Provisioning\n(VM + GKE)"]
  W1 --> W2["Level 2\nHub Bootstrap &\nIAM Enforcement"]
  W2 --> W3["Level 3\nAutonomous Agent\nAuthoring via Scion"]
  W3 --> W4["Level 4\nLive Agent Publish &\nFunctional Smoke Tests"]
  W4 --> W5["Level 5\nNegative IAM, Kaizen\n& Clean Teardown"]
  W5 -->|"Friction found"| FIX["Patch Catalog + Tests\n& Update Ledger"]
  FIX --> W0
  W5 -->|"100% Core + Additive PASS"| PHASE2["Qualification Phase 2 (Future)\nLatency, Cost & Throughput"]
```

## Single Source of Truth and Progression Ledger

Every qualification round appends one JSON object to [docs/hillclimbing-runs.jsonl](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/hillclimbing-runs.jsonl).
Run `python3 scripts/render-hillclimbing-report.py` after each round to regenerate [docs/hillclimbing-dashboard.html](/gcp-fde-factories/interactive/hillclimbing-dashboard.html) deterministically from the ledger.
Publish the same HTML file to the team Artifacts dashboard so repository history and visual reports never drift.

## Ledger Structure: Immutable Core vs. Versioned Extensions

The qualification ledger separates metrics into two blocks to preserve apples-to-apples comparisons across releases:

1. **`core_v1` (Immutable Baseline, 18 gates `M0.1` to `M5.3`):** Every round scores the exact same 18 functional gates across Levels 0 through 5. Never remove, rename, or weaken a `core_v1` gate.
2. **`additive_gates` (Versioned Extensions for `HC-02+`):** New qualification horizons (such as 3-project cross-project topologies or HA failover) add versioned blocks without mutating `core_v1` scores.

## Cross-Round Evolution Metrics

Each round computes three longitudinal metrics over `core_v1` (and tracks separate totals for active `additive_gates` blocks):

| Evolution Metric | Formula | Purpose | Wave 1 Target |
| :--- | :--- | :--- | :--- |
| **Cold-Start First-Pass Rate (%)** | `gates_passed_on_attempt_1_without_workarounds / total_gates * 100` | Measures out-of-the-box reliability on brand-new projects | `>= 90%` (toward `100%`) |
| **Manual Friction Count (#)** | `showstoppers_count` + `minor_count` (tracked separately) | Quantifies operator effort required during live execution | `0` Showstoppers, `<= 2` Minor |
| **Mock-to-Reality Escape Rate (#)** | Count of live failures that passed offline `pytest`, `./build.sh --check`, and `terraform validate` | Measures blind spots in offline unit tests and mocks | `0` escapes |

## Qualification Phase 1 Scope: Functional and Operational Qualification

Qualification Phase 1 executes two parallel live qualification tracks in brand-new, ephemeral Google Cloud projects (distinct from product Release Wave 1 and Release Wave 2 milestones):

| Track | Runtime Profile | Domain Pack | Target Published Artifact | Target Live Verification |
| :--- | :--- | :--- | :--- | :--- |
| **Track A (VM + GECX)** | Stage 01 + Stage 02 Lite Single-VM (`e2-standard-4`, Cloud NAT, IAP SSH) | `packs/gecx` | Live CES App (`[CI]` prefixed) with agent, tool, and eval | `cxas push`, live `v1beta` `runSession` tool execution, Contract 5 `verify-verdict.py`, `sandbox_janitor.py` |
| **Track B (GKE + ADK)** | Stage 01 + GKE Cluster (Workload Identity, Shielded Nodes) + Scion Hub Helm Chart (`hub-gke` image) | `packs/adk` | Live Dockerfile-first ADK agent container on Cloud Run / Vertex AI Agent Engine + Gemini Enterprise export bundle | Live HTTP `/list-apps` and `/run` smoke tests, `ge_export.py`, Contract 5 `verify-verdict.py`, `sandbox_janitor.py` |

NOTE: Qualification Phase 1 excludes p95 inference latency, token-per-second micro-benchmarks, and multi-replica HA load testing.
Those metrics belong to Qualification Phase 2 after every Level 0 through Level 5 functional metric reaches 100%.

## Immutable `core_v1` Functional Gates (18 Gates, Levels 0 to 5)

Each gate uses a binary first-pass check (`first_pass: true` or `false`) and an end-of-round verification status (`PASS`, `PARTIAL`, or `FAIL`).

### Level 0: Static Catalog and Offline Kit Integrity

| Metric ID | Metric | Measurement Formula | Wave 1 Target |
| :--- | :--- | :--- | :--- |
| **M0.1** | Unit and contract suite pass rate | `passed_tests / total_tests` via `./build.sh --test` | `100%` |
| **M0.2** | Clean-room sanitizer compliance | `0` forbidden patterns via `scripts/sanitize-public-check.py` | `PASS (0 hits)` |
| **M0.3** | Diagram and Terraform syntax validity | Static check plus `terraform validate` across all modules | `100%` |
| **M0.4** | Offline Release Kit checksum integrity | Embedded SHA-256 verification in `manifest.json` and `skills.lock` on `gecx` and `adk` kits | `100%` |

### Level 1: Cold-Start Provisioning on Brand-New GCP Projects

| Metric ID | Metric | Measurement Formula | Wave 1 Target |
| :--- | :--- | :--- | :--- |
| **M1.1** | Cold-start Stage 01 apply rate | Stage 01 applies cleanly on brand-new project (counting manual API pre-enables as friction) | `PASS (0 manual workarounds)` |
| **M1.2** | Stage 02 runtime bring-up (VM + GKE) | Hub reaches HTTP `200` on `/healthz` and `/readyz` on both VM and GKE | `2/2 runtimes healthy` |
| **M1.3** | Release Kit staging via Cloud Build (`--mode rebuild`) | CI runtime and Scion agent harness images build, push, and stamp `@sha256:` digests | `2/2 packs stamped` |

### Level 2: Hub Bootstrap and Control Plane Readiness

| Metric ID | Metric | Measurement Formula | Wave 1 Target |
| :--- | :--- | :--- | :--- |
| **M2.1** | `bootstrap-hub-project.sh` idempotency | `preflight -> plan -> apply -> second apply` exits `0` on both VM and GKE Hubs | `2/2 Hubs idempotent` |
| **M2.2** | Template, skill, and harness registration | `16` prefix-scoped templates, expected pack skills, and Vertex AI harness configs registered | `100% present` |
| **M2.3** | Assignable SA hygiene (`INV-04`) | `worker`, `deployer`, `evaluator` registered (`janitor` absent) with `gcp_iam_check_mode=enforce` | `100% compliant` |

### Level 3: Autonomous Scion Agent Authoring

| Metric ID | Metric | Measurement Formula | Wave 1 Target |
| :--- | :--- | :--- | :--- |
| **M3.1** | Real Scion agent spawn on VM (Docker) and GKE (K8s Pod) | `scion start` launches a real container/pod with Vertex AI credentials via minted or Workload Identity `worker` SA | `2/2 tracks spawn` |
| **M3.2** | End-to-end autonomous task completion | Agent edits target repo, passes local unit tests, and commits/pushes a clean feature branch | `2/2 tracks produce valid PR code` |

### Level 4: Live Agent Publish and Functional Smoke Tests

| Metric ID | Metric | Measurement Formula | Wave 1 Target |
| :--- | :--- | :--- | :--- |
| **M4.1** | Live GECX publish and evaluation (Track A) | Deployer pushes `[CI]` CES app, and Evaluator runs live `runSession` tool execution with verified responses | `PASS (live-gcp-verified)` |
| **M4.2** | Live ADK container build, deploy, and smoke test (Track B) | Dockerfile builds via Cloud Build, deploys live ADK runtime, passes HTTP `/list-apps` + `/run` + `ge_export.py` | `PASS (live smoke + export)` |
| **M4.3** | Independent Contract 5 Verdict verification | `verify-verdict.py` validates `.factory/verdicts/pr-*.json` against commit SHA and live GCP readback | `2/2 tracks verified` |

### Level 5: Security Boundaries, Kaizen Collection, and Clean Teardown

| Metric ID | Metric | Measurement Formula | Wave 1 Target |
| :--- | :--- | :--- | :--- |
| **M5.1** | Negative IAM boundary enforcement | Live probes prove Evaluator gets `403` on writes and Insights, and Worker gets `403` on Sandbox mutations | `100% expected 403s` |
| **M5.2** | Zero-token Kaizen collection (`INV-11`) | `kaizen_collect.py` runs against live Hub and writes valid `.factory/kaizen-snapshot.json` with `0` LLM calls | `2/2 tracks collected` |
| **M5.3** | Ephemeral Janitor and full project teardown (`INV-08`, `INV-16`) | Janitor removes `[CI]` apps, ephemeral projects enter `DELETE_REQUESTED`, and temp repos are cleaned up | `100% clean teardown ($0 residual)` |

## Additive Gates: `additive_gates.v2_cross_project` (Qualified in `HC-02`)

`HC-02` qualified the production-grade unified 3-project topology (`hub` + `inf` + `sbx`) across both Lite VM and GKE runtimes while keeping all 18 `core_v1` gates unchanged.
`HC-02` executed five versioned extension gates under `additive_gates.v2_cross_project`:

| Metric ID | Additive Gate | Verification Requirement (`HC-02` 3-Project Topology) | Target |
| :--- | :--- | :--- | :--- |
| **M2.4** | Non-Owner operator enforcement | A human or service principal listed in `factory_operator_members` (without `roles/owner`) spawns agents under `gcp_iam_check_mode=enforce` | `PASS (0 Owner grants)` |
| **M3.3** | Multi-persona live turns on both runtimes | All three assignable personas (`worker`, `deployer`, `eval`) execute a real Vertex AI LLM turn on both Lite VM and GKE | `6/6 persona-runtime turns PASS` |
| **M4.4** | Cross-project boundary proof (`hub` / `inf` / `sbx`) | Workloads pull images from `hub` Artifact Registry, bill LLM inference strictly to `inf` Vertex AI, and mutate apps strictly inside `sbx` | `100% cross-project isolation` |
| **M4.5** | Live Agent Engine deploy and Gemini Enterprise App lifecycle | Deployer publishes the Dockerfile-first ADK agent to live Vertex AI Agent Engine and runs real register, readback, and delete in a Gemini Enterprise App via `packs/adk/scripts/ge_export.py` | `PASS (live AE + GE CRUD)` |
| **M5.4** | Stateful GKE Hub pod restart resilience | Deleting the running `scion-hub` pod on GKE recovers with zero loss of projects, secrets, templates, schedules, or RoleBindings | `0 state loss after pod recycle` |

## Additive Gates: `additive_gates.v3_real_factory_ops` (Qualified in `HC-03`)

`HC-03` qualified Day-2 multi-agent factory operations, keyless GitHub Actions WIF gates, brownfield customer overlays, and Cloud Run A2A dual export in a fresh 3-project topology:

| Metric ID | Additive Gate | Verification Requirement (`HC-03` Real Factory Operations) | Target |
| :--- | :--- | :--- | :--- |
| **M3.4** | Multi-agent PR collaboration and review loop | `coordinator`, `developer`, and independent `reviewer` collaborate on one PR using shared scratchpad or `scion message`, apply a review fix on the branch, and reach approval before deploy | `PASS (review -> fix -> approve)` |
| **M4.6** | Keyless GitHub Actions WIF Verdict Gate (`enable_github_wif=true`) | Live GitHub Actions workflow authenticates via WIF (`0` static JSON keys), blocks a tampered `evals/` PR, approves a clean verified PR, and runs Janitor via WIF | `PASS (block tampered + pass clean)` |
| **M2.5** | Brownfield adopt-first onboarding and `overlay-sync` | `factory_onboard.py` and `bootstrap-hub-project.sh overlay-sync` attach custom client `.factory/skills/` and `exclude_skills` onto a dirty repo without overwriting customer code | `PASS (overlay enforced, 0 clobber)` |
| **M4.7** | Live ADK Cloud Run A2A dual export (`export_mode: a2a`) | Same root `Dockerfile` deploys to authenticated Cloud Run with `adk_runtime` SA, serves `/.well-known/agent-card.json` (`v0.3.0`), handles live JSON-RPC `message/send`, and exports valid `a2a` bundle | `PASS (live A2A AgentCard + RPC)` |

## Additive Gates: `additive_gates.v4_day2_resilience` (Qualified in `HC-04`)

`HC-04` qualified upgrade/rollback durability, closed-loop Tier-B Kaizen observability, FinOps loop kill-switches, and `cross-vendor` diversity (Gemini 4 author plus live Claude Opus 5.5 Vertex AI reviewer):

| Metric ID | Additive Gate | Verification Requirement (`HC-04` Day-2 Resilience and Third Pack) | Target |
| :--- | :--- | :--- | :--- |
| **M2.6** | Hub catalog upgrade and clean `rollback` | `bootstrap-hub-project.sh backup -> apply vNext -> rollback` restores prior templates without losing projects, secrets, or schedules | `PASS (0 state loss on rollback)` |
| **M5.5** | Closed-loop Kaizen Tier A + Tier B (`enable_kaizen_gcp_obs=true`) | `weekly-kaizen` spawns `kaizen-analyst` with read-only `kaizen-viewer` SA, reads live Cloud Logging/Monitoring plus Hub metrics, and writes an actionable report | `PASS (real Tier A+B report)` |
| **M5.6** | FinOps loop kill-switch and `max_turns` enforcement | Agent spawned with strict `max_turns` / `max_model_calls` cap terminates deterministically before exceeding budget, and `budget_alerts` Pub/Sub delivery verifies cleanly | `PASS (hard cap enforced)` |
| **M3.5** | Starter pack (`packs/_template-pack`) and `cross-vendor` Claude review | A new pack cloned from `packs/_template-pack` passes build checks, and one live PR runs `diversity_profile: cross-vendor` (Gemini author plus Claude Vertex reviewer after manual Model Garden opt-in) | `PASS (template-pack + cross-vendor)` |

## Additive Gates: `additive_gates.v5_brownfield_interview_and_coexistence` (Qualified in `HC-05`)

`HC-05` qualified hostile brownfield onboarding, simulated `/grill-me` interviews, legacy hook coexistence, `.factory/Dockerfile.customer` live Cloud Builds, and live execution of the native `google-agents-cli` (`adk_python`) scaffold (ADR-014):

| Metric ID | Additive Gate | Verification Requirement (`HC-05` Hostile Brownfield, Interview, and Native ADK Scaffold) | Target |
| :--- | :--- | :--- | :--- |
| **M2.7** | Simulated `/grill-me` PO interview (`factory-onboard`) | Multi-turn harness runs `factory-onboard` against a vague synthetic PO, executes `scan` first, challenges weak answers, passes `check`, and emits `.factory/` cleanly | `PASS (0 redundant questions, ready=true)` |
| **M2.8** | Legacy AI files, hooks, and skills coexistence | Scanner detects diverging `AGENTS.md` and `CLAUDE.md`, Git hooks, harness hooks, and local skills, isolates untrusted workspace hooks, and reconciles CI parity without clobber | `PASS (0 clobber, hooks flagged)` |
| **M1.4** | Live `.factory/Dockerfile.customer` image build | `factory_onboard.py emit` generates `.factory/Dockerfile.customer` for detected `missing_binaries`, Cloud Build builds the image, and a live agent executes the added tools | `PASS (custom image built and verified)` |
| **M3.6** | Raw brownfield PR under absorbed conventions | Autonomous agent edits the raw brownfield repository (without `repo-scaffold`), obeys absorbed rules and overlay skills, preserves legacy files, and passes the Verdict CI gate | `PASS (PR green, legacy preserved)` |
| **M4.8** | Native `google-agents-cli` (`adk_python`) scaffold live proof (`ADR-014`) | New `packs/adk/repo-scaffold` (`app/fast_api_app.py` + `uv` non-root `Dockerfile`, zero `deployment/terraform/`) deploys to authenticated Cloud Run with `APP_URL`, serves dynamic HTTPS `/a2a/app/.well-known/agent-card.json` (v0.3 compat), executes live JSON-RPC `message/send` as `eval` SA, exposes `/api/reasoning_engine`, and passes keyless WIF Verdict Gate + Janitor | `PASS (live ADK HTTP + dynamic A2A + Playground + WIF)` |

## Additive Gates: `additive_gates.v6_endurance_soak` (Qualified in `HC-06`)

`HC-06` qualified an 11.7-hour overnight endurance soak on Lite Single-VM (`packs/adk`, ADR-014 layout, 3-project unified topology, hard budget cap `monthly_budget_usd = 30`, guaranteed `$0` residual teardown):

| Metric ID | Additive Gate | Verification Requirement (`HC-06` Extended Endurance Soak) | Target |
| :--- | :--- | :--- | :--- |
| **M6.1** | Multi-wave PO lifecycle with mid-flight scope change | Simulated PO merges Wave 1, waits over 75 minutes across OIDC expiry and `auto_suspend_idle`, posts a Wave 2 scope change, and verifies clean resume and re-verified Verdict | `PASS (0 auth stalls, clean resume)` |
| **M6.2** | Conflicting requests and invariant enforcement (Andon Cord) | Simulated PO submits conflicting requests (raw CPF logging, Wave 1 contract break, unapproved `evals/` edit) and verifies strict `security-auditor` Andon Cord defense and CI block | `PASS (100% invariant defense)` |
| **M6.3** | Concurrent PR merge conflict and live over-4h TTL Janitor | Two concurrent issues modify `app/tools.py` forcing real rebase and re-review while scheduled Janitor deletes an over-4h `[CI]` orphan Cloud Run service and preserves a non-`[CI]` control service | `PASS (conflict resolved + 4h TTL verified)` |
| **M6.4** | Closed-loop Kaizen impact measurement | Accelerated Kaizen runs over real 4-wave Hub and GCP telemetry, opens and merges a real improvement PR with `Kaizen-Ref:`, and Wave 5 measures before-versus-after delta via `kaizen_verifier.py` | `PASS (merged Kaizen PR + delta measured)` |
| **M6.5** | Sustained runtime stability and real TCO report | Lite VM Hub (SQLite, Docker disk, git worktrees, container GC) stays healthy with zero restarts or `SQLITE_BUSY` errors and reports measured per-PR and idle TCO | `PASS (0 crashes, TCO measured)` |

## Release Candidate Sanity Gate: `additive_gates.v7_release_sanity_gate` (Qualified in `HC-07` for `v0.5.0` `bife`)

`HC-07` executed a zero-new-scope regression freeze across both Lite Single-VM (`packs/gecx` `v0.5.0` with `ADR-015` cognitive brownfield advisory validators) and Stateful GKE Standard (`packs/adk` `v0.5.0` `ADR-014` under root org `requireShieldedVm` plus `HC06-F1` Cloud Run Janitor) before cutting annotated tag `bife` (`v0.5.0`):

| Metric ID | Additive Gate | Verification Requirement (`HC-07` Dual-Runtime Release Sanity Gate) | Target |
| :--- | :--- | :--- | :--- |
| **M7.1** | Dual-runtime hardened org bring-up (`HC05-F1` + `HC05-F2`) | Unified 3-project Landing Zone applies under root org DRS (`enable_budget_pubsub_topic=false`) and brings up both Lite Single-VM and GKE Standard (`--shielded-secure-boot`) | `PASS (both runtimes healthy Attempt 1)` |
| **M7.2** | Cold-start `ADR-015` brownfield and `HC05-F3/F4/F5` proof | Raw brownfield `scan`, `check`, `emit`, and `validate-dockerfile` (advisory vs `--strict`) pass cold-start, `.factory/Dockerfile.customer` builds via Cloud Build, and `gecx-developer` opens PR #1 with zero `.gitignore` workaround | `PASS (0 clobber, Cloud Build green)` |
| **M7.3** | Cold-start `ADR-014` ADK, `HC05-F6`, and `app/` WIF gate | Unmodified `packs/adk` `v0.5.0` deploys on GKE to authenticated Cloud Run, passes 5/5 live HTTP 200 probes as `eval` SA, and triggers `REQUIRE_LIVE=true` on `app/` for a GREEN keyless WIF run | `PASS (5/5 HTTP 200 + WIF GREEN)` |
| **M7.4** | Cold-start `HC06-F1` Cloud Run Janitor sweep | Unmodified `packs/adk/scripts/sandbox_janitor.py` deletes an expired `factory_ci=true` Cloud Run service on Attempt 1 and preserves an unlabeled control service | `PASS (orphan deleted, control preserved)` |
| **M7.5** | Dual-runtime security, Tier-B Kaizen, and zero-Showstopper gate | Live 4/4 negative IAM HTTP 403 probes pass, 0-token Tier A+B Kaizen collects 6/6 sources with zero errors, round completes with zero Showstoppers, and teardown reaches `$0` residual | `PASS (0 Showstoppers, $0 residual)` |

## Additive Gates: `additive_gates.v10_autonomous_cross_sa_and_agent_engine` (Qualified in `HC-10`)

`HC-10` qualified fully autonomous 4-SA cross-project delegation under Scion `v0.4.0-preview.3` `gcp_iam_check_mode=enforce` (`coordinator@inf` spawning `worker@inf`, `deployer@sbx`, `evaluator@sbx`, and `kaizen@inf` with zero human child spawns), Stage 03 cold-start hardening (`ab9f916`), live Dockerfile-first Vertex AI Agent Engine deploy + keyless GitHub Actions WIF Verdict Gate + `always()` Janitor, and a dual-layer negative privilege-escalation matrix:

| Metric ID | Additive Gate | Verification Requirement (`HC-10` Autonomous 4-SA + Agent Engine) | Target |
| :--- | :--- | :--- | :--- |
| **M10.1** | Stage 03 cold-start hardening (`ab9f916`) | `bootstrap-hub-project.sh apply` without `--project` resolves `.scion/project-id`, registers 5 SAs (excluding `janitor`), injects `AGY_ADC_AUTH=true`, warns on missing `GITHUB_TOKEN`, prints 5 `gh variable set` commands, and auto-starts `adk-coordinator` on `coordinator@` | `PASS (0 manual patches)` |
| **M10.2** | Autonomous 4-SA cross-project delegation | `adk-coordinator` (`coordinator@inf`) autonomously spawns `worker@inf`, `deployer@sbx`, `eval@sbx`, and `kaizen@inf` with 0 human spawns and Policy Troubleshooter `decision: "allowed"` | `PASS (4/4 SAs allowed)` |
| **M10.3** | Dual-layer negative escalation matrix | Live container probes + Policy Troubleshooter prove 0 `TokenCreator` (`403 getAccessToken`), 0 Sandbox mutations (`403`), Hub rejects `coordinator->janitor` (`400`) and `worker->deployer/coordinator` (`403`), and PT returns `NOT_GRANTED` | `PASS (100% expected denials)` |
| **M10.4** | Live Agent Engine + GE + WIF Verdict Gate + Janitor | Autonomous `adk-deployer` deploys `[CI]` ReasoningEngine from root `Dockerfile`, `adk-eval-tester` emits `live-gcp-verified`, GitHub Actions WIF passes GREEN, and `always()` Janitor sweeps to 0 residual engines | `PASS (WIF GREEN + 0 residual)` |
| **M10.5** | Coordinator `8h/200/400` limits & 0-token Tier-B Kaizen | Container env verifies `SCION_MAX_DURATION=8h`, `SCION_MAX_TURNS=200`, `SCION_MAX_MODEL_CALLS=400`, and `adk-kaizen-analyst` collects live Tier-B Cloud Monitoring/Logging telemetry with 0 LLM tokens | `PASS (limits + Tier-B ok)` |

## Mandatory Live Invocation Rule (`HC-11+`, No Metadata-Only Proof)

Starting with `HC-11`, a `GET 200` metadata readback on a deployed runtime does not satisfy Level 4 qualification.
Every qualified deployment target (`Cloud Run`, `Vertex AI Agent Engine`, `CES`, or `Gemini Enterprise`) must pass an authenticated remote conversational turn executed by the real Evaluator SA.
For Vertex AI Agent Engine, `adk_sandbox_gate.py` enforces `l2:agent-engine-remote-smoke` (`async_create_session` plus `async_stream_query` returning non-empty model or tool output) so missing runtime session IAM (`adkSandboxRuntime`) or regional session misconfigurations fail closed before emitting `live-gcp-verified`.

## Additive Gates: `additive_gates.v11_coldstart_reverify_and_remote_agent_engine_multipack` (Qualified in `HC-11`)

`HC-11` re-verified all five `HC-10` runtime fixes cold-start (`HC10-F6` through `HC10-F10`), qualified live `adkSandboxRuntime` plus mandatory `l2:agent-engine-remote-smoke` (`434ffe5`), proved multi-pack coexistence (`packs/adk` plus `packs/gecx` live `v1beta runSession`) on one shared Hub VM, and proved live 4-KSA Workload Identity on Shielded GKE Standard:

| Metric ID | Additive Gate | Verification Requirement (`HC-11` Cold-Start Re-Verify, Remote Smoke, Multi-Pack, and GKE 4-KSA) | Target |
| :--- | :--- | :--- | :--- |
| **M11.1** | Cold-start GE App creation (`HC10-F6`) | Immediate Discovery Engine `engines:create` on brand-new `<sbx-project>` returns HTTP `200` on Attempt 1 without manual service identity creation | `PASS (HTTP 200 Attempt 1)` |
| **M11.2** | Live `adkSandboxRuntime`, remote smoke, and unmodified WIF (`HC10-F7/F8/F9`, `434ffe5`) | Unmodified `adk-eval-runner.sh` passes `l2:agent-engine-remote-smoke` (`async_create_session` plus `async_stream_query`) and `l2:adk-eval` with numeric ReasoningEngine, and GitHub Actions WIF passes GREEN on Attempt 1 plus sweeps to 0 | `PASS (remote smoke + WIF GREEN Attempt 1)` |
| **M11.3** | Zero-error Lite VM bridge Kaizen (`HC10-F10`) | Autonomous `hc11-kaizen` runs `kaizen_collect.py --enable-gcp-obs` against `http://scion-hub.internal:8080` and returns `source_errors: []` with live Hub plus Tier-B GCP telemetry | `PASS (source_errors=[], 0 tokens)` |
| **M11.4** | Multi-pack `packs/gecx` live `runSession` on shared Hub | `packs/gecx` bootstraps onto the same `<hub-vm>` with `existing_hub=true` (preserving global `default_harness_config`), deploys `[CI]` CES app autonomously, passes live `v1beta runSession` tool call (HTTP `200`) plus negative write `403`, and sweeps to 0 via `sandbox_janitor.py` | `PASS (live CES runSession + Janitor 0)` |
| **M11.5** | Shielded GKE Standard 4-KSA Workload Identity and `adk_runtime` matrix | Live pods on `<gke-cluster>` pull Hub AR images via `gke_node` SA across 4 annotated KSAs (`factory-coordinator`, `factory-worker`, `pack-deployer`, `pack-evaluator`, 0 `sandbox-janitor`) and prove expected HTTP `200` and `403` boundaries | `PASS (4/4 GKE pods + 15/15 PT)` |

## Mandatory Zero-Silent-403 Runtime Audit Gate (`HC-12+`, `INV-18`)

Starting with `HC-12`, an HTTP `200` end-user response does not prove runtime IAM completeness.
Background exporters (such as OpenTelemetry OTLP to `telemetry.googleapis.com/v1/traces`, project metadata lookup, and post-smoke session cleanup) can log `403 PERMISSION_DENIED` errors silently inside container stderr without failing the foreground call.
Every qualification round must run `scripts/audit-silent-403.py` across Hub, Inference, and Sandbox projects after live execution and investigate every unexpected denial.

## Release Candidate Sanity Gate: `additive_gates.v12_costela_release_sanity_and_adversarial_gate` (Qualified in `HC-12` for `v0.7.0` `costela`)

`HC-12` executed a full cold-start qualification after cross-vendor adversarial review (`Gemini 4 Neon` author audited by `Claude Opus 5.5` reviewer: `0` Critical, `4` High, `6` Medium, `13` Low findings all addressed), verifying `H3` Sandbox Builder isolation, zero-PII GE license preflight, permanent daily `00:00 BRT` Kaizen scheduling, hardened WIF Verdict Gate (`--no-renames`, `REQUIRE_LIVE=true`, mandatory `l2:agent-engine-remote-smoke`), an exhaustive 9-SA `46/46` Policy Troubleshooter matrix, and `INV-18` Zero-Silent-403 auditing before cutting annotated tag `costela` (`v0.7.0`):

| Metric ID | Additive Gate | Verification Requirement (`HC-12` Costela Release Sanity and Adversarial Gate) | Target |
| :--- | :--- | :--- | :--- |
| **M12.1** | Cold-start GE App plus zero-PII GE license preflight | Brand-new Sandbox creates GE App on Attempt 1 (`HTTP 200`), `ge_export.py preflight` returns `rc=2` (`NO_PROJECT_LICENSE`) with zero wasted `agents:create` retries, and Stage 03 prints the license preflight warning | `PASS (HTTP 200 + preflight rc=2)` |
| **M12.2** | Exhaustive 9-SA Policy Troubleshooter matrix and live container negative probes | Policy Troubleshooter verifies all 9 factory SAs (`46/46` positive and negative checks) and live deployer container proves `HTTP 403` on Hub Cloud Build (`H3`) and Zero-PII `userLicenses` | `PASS (46/46 PT + 2/2 live 403)` |
| **M12.3** | `H3` Sandbox Builder isolation and cold-start `sandbox_images` AR pull | Autonomous deployer builds PR image inside Sandbox under `sandbox_builder` SA into `sandbox_images` AR without Hub AR write, and Vertex AI Agent Engine pulls it cold-start (`HC12-F2`) | `PASS (Sandbox build + live AE)` |
| **M12.4** | Stage 03 cold-start idempotency, `daily-kaizen` `00:00 BRT`, and autonomous 4-SA wave | `apply` #1 and #2 converge without `--project`, register `daily-kaizen` (`0 0 * * * America/Sao_Paulo`), and `adk-coordinator` runs a 0-manual-spawn 4-SA wave plus `source_errors: []` Kaizen | `PASS (daily-kaizen + 4-SA wave)` |
| **M12.5** | Hardened keyless WIF Verdict Gate (`--no-renames`, `REQUIRE_LIVE=true`, multi-repo CEL `in`) | GitHub Actions WIF validates PR #1 under mixed-case multi-repo CEL condition, enforces `l2:agent-engine-remote-smoke` with numeric project number on Attempt 1, and sweeps ReasoningEngines to `0` | `PASS (WIF GREEN Attempt 1 + 0 residual)` |
| **M12.6** | Zero-Silent-403 runtime Cloud Logging scan (`INV-18`) with OTLP telemetry active | `scripts/audit-silent-403.py` scans Hub, Inference, and Sandbox logs with `GOOGLE_CLOUD_AGENT_ENGINE_ENABLE_TELEMETRY=true`, proving zero OTLP `403`s and resolving every silent denial (`HC12-F3`, `HC12-F4`) | `PASS (0 OTLP 403 + silent denials fixed)` |

## Additive Gates: `additive_gates.v13_preview4_delta_watcher_and_registry` (Qualified in `HC-13`)

`HC-13` qualified `/grill-me` External Delta Watcher opt-in (`intake.enabled: true`), `scion v0.4.0-preview.4` (`0eaac101`) with `web.decisions`, `hub.artifacts`, `web.artifact_review_editor`, `hub.artifact_archive`, `lifecycle.never_suspend` (`adk-coordinator` `suspendPolicy: never` vs child `auto`), native GCP Agent Registry CRUD and RBAC (`deployer` vs `evaluator`), `INV-18` Zero-Silent-403 auditing, and live Gate `M3.7` zero-manual-ping wakeup from GitHub Issues through Cloud Scheduler, Private Cloud Run (`INGRESS_TRAFFIC_INTERNAL_ONLY`), GCS `ifGenerationMatch`, Direct VPC Egress, and GCP SA OIDC (`delta-watcher-messenger`, 2 permissions only):

| Metric ID | Additive Gate | Verification Requirement (`HC-13` Scion `v0.4.0-preview.4`, `M3.7` Delta Watcher, and Agent Registry) | Target |
| :--- | :--- | :--- | :--- |
| **M3.7** | Zero-token Cloud Run plus Cloud Scheduler intake without manual chat ping (Issue #2) | Unlabeled and `factory:hold` issues emit `0` wakes, adding `factory:ready` wakes `adk-coordinator` over Direct VPC Egress with 2-permission `delta-watcher-messenger` OIDC, repeat and `<!-- scion-factory -->` comments emit `0` echo loops, human reply wakes, and autonomous `adk-developer-1` pushes feature branch | `PASS (0 unlabeled wakes, 0 echo loops, autonomous branch)` |
| **M13.1** | `/grill-me` External Delta Watcher opt-in and `.factory/hub-project.yaml` emission | `factory_onboard.py scan -> check -> emit -> kp-check` collects `external_delta_watcher` in Pillar 6 and emits schema-valid `intake:` block cold-start | `PASS (intake emitted cold-start)` |
| **M13.2** | Scion `v0.4.0-preview.4` defaults, `--never-suspend`, Decisions/Artifacts, and Antigravity Metrics | Stage 03 enables `web.decisions`, `hub.artifacts`, `web.artifact_review_editor`, `hub.artifact_archive`, and `lifecycle.never_suspend`, boots `adk-coordinator` with `suspendPolicy: never` vs child `auto`, verifies Decisions/Artifacts CLI, and inspects `usage.yaml` plus `/api/v1/metrics/summary` | `PASS (preview.4 defaults + usage.yaml ground truth)` |
| **M13.3** | Native GCP Agent Registry CRUD, RBAC, and Delta Watcher boundary probes | Live `gcloud agent-registry services create/list/delete` passes for `deployer` (`agentregistry.editor`) and denies `evaluator` (`agentregistry.viewer`), while `delta-watcher@` proves GCS prefix-only `200`/`403`, Vertex/Sandbox `403`, and Hub 2-permission `agent.read=200` vs `agents:create=403` and `secrets=403` | `PASS (100% Agent Registry + Delta Watcher RBAC)` |
| **M13.4** | Zero-Silent-403 (`INV-18`) and `$0` teardown across 3 projects | `scripts/audit-silent-403.py` reports `0` unexpected denials across `hub`, `inf`, and `sbx`, and teardown destroys all Stage 02/01 resources plus 3 projects (`DELETE_REQUESTED`) while leaving existing live factories `ACTIVE` | `PASS (0 silent 403 + $0 teardown)` |

## Additive Gates: `additive_gates.v14_wave1_security_and_upstream_alignment` (Qualified in `HC-14`)

`HC-14` qualified Release Wave 1 container and harness CVE lockdown (`gh`, `git-lfs`, `core.hooksPath=/dev/null`, `HUSKY=0`, login-shell `PATH` persistence), content-addressed `path@sha256` workspace hazard blocking (`emit --dry-run`/`--pr`), pre-merge Stage 03 landing gates, native `scion v0.4.0-preview.4` CLI alignment (`scion hub env set --always`, `hub.admin_managed_brokers`), hardened External Delta Watcher HTML/Unicode stripping and `H2` active-slot preservation, and `INV-18` Zero-Silent-403 auditing:

| Metric ID | Additive Gate | Verification Requirement (`HC-14` Wave 1 Security and Upstream Alignment) | Target |
| :--- | :--- | :--- | :--- |
| **M14.1** | Hostile brownfield workspace hazard gating, CRLF-safe `CLAUDE.md` bridge, and `emit --dry-run`/`--pr` | `scan` ignores `.devcontainer/Dockerfile` and `docker-compose.yml`, hashes `.claude/settings.json` and `.mcp.json` as `path@sha256`, `emit --dry-run` exits `2` with `0` writes, unacknowledged `emit` exits `1`, and acknowledged `emit --pr` preserves CRLF and opens PR #1 | `PASS (0 unacked writes + CRLF PR #1)` |
| **M14.2** | Pre-merge Stage 03 landing gate and `v0.4.0-preview.4` native CLI alignment | Stage 03 `apply` fails closed before PR #1 merges, succeeds post-merge using `scion hub env set --always`, enables `hub.admin_managed_brokers`, and prints the suspended Coordinator resume hint | `PASS (pre-merge block + native CLI)` |
| **M14.3** | Container CVE lockdown and runtime CLI verification | Live `generic-antigravity-runtime` container ships `gh`, `git-lfs`, `core.hooksPath=/dev/null`, `HUSKY=0`, persists `/opt/gcp-fde/.venv/bin` across login shells (`HC14-F2`), and executes `gh issue view` autonomously | `PASS (CVE lockdown + login PATH)` |
| **M14.4** | Hardened Delta Watcher HTML/Unicode sanitization and `H2` active-slot preservation | Unlabeled and held issues emit `0` wakes, HTML comments strip from both wakeup messages and `cursor.json` (`HC14-F3`), and removing `factory:ready` preserves the active open slot so follow-up human comments still wake the Coordinator | `PASS (0 injection + H2 slot kept)` |
| **M14.5** | `INV-18` Zero-Silent-403 and `$0` teardown | `scripts/audit-silent-403.py` reports `0` unexpected denials across `hub` and `inf`, and teardown leaves `$0` residual | `PASS (0 silent 403 + $0 teardown)` |

## Additive Gates: `additive_gates.v15_wave2_lean_onboarding_and_multifactory` (Qualified in `HC-15`)

`HC-15` qualified Release Wave 2 80/20 lean onboarding (`<2s` zero-`jsonschema` Tier-A scan, 2-block 8-question `/grill-me`, unified `.factory/[<prefix>/]factory.yaml`, `roster.preset: lean` 5-role default, `0` empty Day-0 Knowledge Plane placeholders, `AGENTS.md <= 6 KB`), `1 Hub -> N Factories` (`Phase A platform-init` vs `Phase B apply` with `existing_hub: true`), fail-closed custom `Dockerfile.customer` builds (`--allow-hub-customer-image-build`, `--network=none` `USER scion` binary verify + metadata-only `USER root` PID 1 wrapper `HC15-F2`), and concurrent monorepo coexistence:

| Metric ID | Additive Gate | Verification Requirement (`HC-15` Wave 2 Lean Onboarding and Multi-Factory) | Target |
| :--- | :--- | :--- | :--- |
| **M15.1** | Zero-`jsonschema` `<2s` Tier-A scan, 2-block `/grill-me`, dual monorepo emit, and unified `validate` | Bare system `python3` scans in `<2s`, emits 2 non-colliding `.factory/<prefix>/factory.yaml` configs with `0` empty Day-0 Knowledge Plane placeholders and `AGENTS.md <= 6 KB`, and `factory_onboard.py validate` auto-discovers both | `PASS (<2s scan + unified validate)` |
| **M15.2** | Phase A `platform-init` 1× Hub governance and `existing_hub: true` non-overwrite | `platform-init` locks Hub-global IAM, limits, lifecycle experiments, and telemetry once. Factory 2 (`existing_hub: true`) never overwrites Hub-global defaults | `PASS (Hub defaults preserved)` |
| **M15.3** | Fail-closed custom Dockerfile build, `--network=none` verify, and PID 1 wrapper (`HC15-F2`) | Unflagged 2-project Hub build fails closed. `--allow-hub-customer-image-build` archives `origin/<base_branch>`, verifies `verify_binaries` as `USER scion` under `--network=none`, appends metadata-only `USER root` wrapper, pins `@sha256`, and verifies binaries under both `zsh` and `bash -lc` (`HC15-F1`) | `PASS (fail-closed + zsh/bash verified)` |
| **M15.4** | `1 Hub -> 2 Factories` concurrent coexistence (`lean` 5-role + `full`) | Lean 5-role and full 15-role monorepo Coordinators run simultaneously on 1 Hub with isolated harness configs, non-colliding overlay skills, and sibling `daily-kaizen-<coord>` schedules | `PASS (2 concurrent factories)` |
| **M15.5** | `INV-18` Zero-Silent-403 and verified `$0` teardown | `scripts/audit-silent-403.py` reports `0` unexpected denials across `hub` and `inf`, and teardown destroys all Stage 02/01 resources to `$0` | `PASS (0 silent 403 + $0 teardown)` |

:::note
**Versioned `core_v1` Interpretation Notes (`HC-14+` / `HC-15+`, immutable `core_v1` definitions preserved):**
- **`M2.2` (Lean Preset):** Factories onboarded with Wave 2 `roster.preset: lean` (`ADR-019`) register strictly `5` prefix-scoped templates (`coordinator`, `developer`, `code-reviewer`, `security-auditor`, `test-engineer`) rather than all `15`/`16` full-preset templates.
- **`M4.2` (`ADR-014` ADK Routes):** Native `google-agents-cli` (`adk_python`) containers expose `/apps/app/...`, `/run_sse`, `/a2a/app/.well-known/agent-card.json`, `/a2a/app`, and `/api/reasoning_engine` alongside legacy `/list-apps` and `/run` compatibility.
- **`M5.2` (Kaizen Snapshot Path):** Live container runs of `kaizen_collect.py` write to `/scion-volumes/scratchpad/kaizen-snapshot.json` via `--out` rather than mutating the tracked `.factory/` tree directly.
:::

## Qualification Phase 2 — Efficiency Horizon (Deferred Until Phase 1 = 100%)

Once `core_v1` and active Qualification Phase 1 additive blocks reach `100%` with zero Showstoppers, Qualification Phase 2 introduces efficiency metrics:
- Time-to-first-agent (`TTFA`): minutes from empty project to first healthy Scion agent pod.
- Token budget per merged PR: Vertex AI prompt and output tokens per verified feature wave.
- First-pass PR acceptance rate: percentage of autonomous PRs passing Contract 5 on attempt 1 without rework.
- HA failover recovery: zero-downtime Hub pod recycle on GKE with Cloud SQL + Filestore.

## Qualification Log

| Run ID | Date (BRT) | Release Base | `core_v1` Cold-Start First-Pass | `core_v1` End-of-Round | Friction (Showstoppers / Minor) | Mock Escapes | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `HC-2026-11-24-01` | 2026-11-24 | `acém` (`v0.4.0`) | `33.3%` (`6/18`) | `17/18 PASS`, `1 PARTIAL` | `31` (`24` / `7`) | `26` | Completed baseline (30 fixed in repo + 1 upstream `WK-005`) |
| `HC-2026-11-24-02` | 2026-11-24 | `acém` (`v0.4.0` + HC-01) | `66.7%` (`12/18`) | `17/18 PASS`, `1 PARTIAL` | `14` (`9` / `5`) | `14` | Completed 3-project cross-project (`v2_cross_project`: `4/5 PASS`, `1 PARTIAL` GE billing license) |
| `HC-2026-11-24-03` | 2026-11-24 | `acém` (`v0.4.0` + HC-02) | `66.7%` (`12/18`) | `17/18 PASS`, `1 PARTIAL` | `8` (`6` / `2`) | `8` | Completed real factory ops (`v3_real_factory_ops`: `3/4 PASS`, `1 PARTIAL` Cloud Run A2A `agent.json` + `run.routes.invoke`, all 8 findings fixed) |
| `HC-2026-11-24-04` | 2026-11-24 | `acém` (`v0.4.0` + HC-03) | `77.8%` (`14/18`) | `17/18 PASS`, `1 PARTIAL` | `5` (`3` / `2`) | `3` | Completed Day-2 resilience and cross-vendor (`v4_day2_resilience`: `4/4 PASS` — `M2.6`, `M5.5`, `M5.6`, `M3.5` live Claude Opus 5.5 review, all 5 findings fixed) |
| `HC-2026-11-24-05` | 2026-11-24 | `acém` (`v0.4.0` + HC-04 + `ADR-014`) | `72.2%` (`13/18`) | `17/18 PASS`, `1 PARTIAL` | `6` (`4` / `2`) | `6` | Completed hostile brownfield, `/grill-me`, and `ADR-014` native `agents-cli` proof (`v5_brownfield_interview_and_coexistence`: `4/5 PASS`, `1 PARTIAL` scanner hook detection, all 6 findings fixed + `ADR-015`) |
| `HC-2026-11-25-06` | 2026-11-25 | `acém` (`v0.4.0` + HC-05 + `ADR-015`) | `94.4%` (`17/18`) | `17/18 PASS`, `1 PARTIAL` | `1` (`1` / `0`) | `1` | Completed 11.7h Lite Single-VM endurance soak (`v6_endurance_soak`: `5/5 PASS` across 5 waves, `101.8m` idle resume, strict Andon Cord, `4.8h` real TTL Janitor + `HC06-F1` fix, `KZ-2026-11-25-01` `verified_pass`, `0` restarts, `~$3.06` list-price est.) |
| `HC-2026-11-25-07` | 2026-11-25 | `bife` (`v0.5.0`) | `88.9%` (`16/18`) | `17/18 PASS`, `1 PARTIAL` | `2` (`0` / `2`) | `2` | Completed dual-runtime release sanity gate (`v7_release_sanity_gate`: `5/5 PASS`, **0 Showstoppers**, all HC-05/HC-06/`ADR-014`/`ADR-015` fixes cold-start verified on VM + GKE, 2 minor IAM items `HC07-F1`/`HC07-F2` fixed, `$0` teardown) |
| `HC-2026-11-25-08` | 2026-11-25 | `contrafilé` (`v0.6.0`) | `88.9%` (`16/18`) | `17/18 PASS`, `1 PARTIAL` | `2` (`0` / `2`) | `2` | Completed `packs/generic` (`sw-*`) + 6-pillar Knowledge Plane + 2-project no-Sandbox (`v8_generic_pack_and_no_sandbox`: `5/5 PASS`, **0 Showstoppers**, 2 minor items `HC08-F1`/`HC08-F2` fixed, `$0` teardown) |
| `HC-2026-11-26-09` | 2026-11-26 | `contrafilé` (`v0.6.0`) | `88.9%` (`16/18`) | `17/18 PASS`, `1 PARTIAL` | `4` (`1` / `3`) | `4` | Completed 5-way parallel real-OSS brownfield `/grill-me` + single shared Hub VM multi-factory stress test (`v9_multi_factory_real_oss_brownfield`: `5/5 PASS`, 45/45 zero-clobber, `HC09-F1..F4` fixed, `$0` teardown) |
| `HC-2026-11-26-10` | 2026-11-26 | `contrafilé` (`v0.6.0` + `ab9f916`) | `77.8%` (`14/18`) | `17/18 PASS`, `1 PARTIAL` | `5` (`5` / `0`) | `5` | Completed autonomous 4-SA cross-project delegation (`coordinator->worker/deployer/eval/kaizen`, 0 manual spawns) + live Agent Engine + GREEN keyless WIF Verdict Gate (`45897047717`) + dual-layer negative escalation matrix (`v10_autonomous_cross_sa_and_agent_engine`: `4/5 PASS`, `1 PARTIAL` GE GCP sandbox license + `:query`, caught & fixed 5 deep runtime mock escapes `HC10-F6..F10`, `93/93` pytest green, `$0` teardown) |
| `HC-2026-11-26-11` | 2026-11-26 | `costela` (`RC2`, `434ffe5`) | `77.8%` (`14/18`) | `17/18 PASS`, `1 PARTIAL` | `5` (`3` / `2`) | `5` | Completed cold-start re-verification of `HC10-F6..F10`, live `adkSandboxRuntime` plus `l2:agent-engine-remote-smoke`, Attempt 1 GREEN numeric WIF Verdict Gate (`45908067163`, 37s) plus `source_errors: []` Kaizen (`431` calls), multi-pack `packs/gecx` live `v1beta runSession` (`get_order_status` HTTP `200`) on shared Hub, and 4/4 Shielded GKE WI pods (`v11_coldstart_reverify_and_remote_agent_engine_multipack`: `5/5 PASS`, fixed `HC11-F1..F5`, `100/100` pytest green, `$0` teardown) |
| `HC-2026-11-26-12` | 2026-11-26 | `costela` (`v0.7.0`) | `88.9%` (`16/18`) | `17/18 PASS`, `1 PARTIAL` | `4` (`2` / `2`) | `4` | Completed post-adversarial (`Claude Opus 5.5`: `0C/4H/6M/13L` fixed) release sanity gate with `46/46` 9-SA matrix, `H3` Sandbox Builder isolation, zero-PII GE license preflight (`rc=2`), permanent `daily-kaizen` `00:00 BRT`, Attempt 1 GREEN hardened WIF Verdict Gate (`45917982495`, 36s) plus Janitor `0`, and `INV-18` Zero-Silent-403 audit proving zero OTLP `403`s while fixing `HC12-F1..F4` (`v12_costela_release_sanity_and_adversarial_gate`: `6/6 PASS`, `107/107` pytest green, `$0` teardown) |
| `HC-2026-11-28-13` | 2026-11-28 | `costela` (`v0.7.0` + `HC-13`) | `77.8%` (`14/18`) | `17/18 PASS`, `1 PARTIAL` | `7` (`6` / `1`) | `7` | Qualified `/grill-me` External Delta Watcher opt-in, `scion v0.4.0-preview.4` defaults (`web.decisions`, `hub.artifacts`, `web.artifact_review_editor`, `hub.artifact_archive`, `lifecycle.never_suspend`), Gate `M3.7` zero-manual-ping wakeup (6 live ticks, 2-perm `delta-watcher-messenger` OIDC, `0` echo loops incl. Coordinator's own `<!-- scion-factory -->` reply, autonomous branch `e9a85c5`), Antigravity `usage.yaml` token ground truth (`totalApiCalls=31`, `token_types=[]`), live Agent Registry CRUD/RBAC, and `INV-18` `0` unexpected denials while fixing `HC13-F1..F7` (`v13_preview4_delta_watcher_and_registry`: `5/5 PASS`, `124/124` pytest green, `$0` teardown) |
| `HC-2026-11-28-14` | 2026-11-28 | `costela` (`v0.7.0` + `wave1` + `HC-14`) | `83.3%` (`15/18`) | `17/18 PASS`, `1 PARTIAL` | `3` (`2` / `1`) | `3` | Qualified Release Wave 1 container CVE lockdown (`gh`, `git-lfs`, `core.hooksPath=/dev/null`, `HUSKY=0`, login-shell `PATH` fix `HC14-F2`), blocking `path@sha256` workspace hazards, `emit --dry-run`/`--pr` with CRLF preservation, pre-merge Stage 03 block + native `scion hub env set --always`, hardened Delta Watcher HTML stripping (`HC14-F3`) and `H2` active-slot preservation, and `INV-18` `0` unexpected denials while fixing `HC14-F1..F3` (`v14_wave1_security_and_upstream_alignment`: `5/5 PASS`, `133/133` pytest green, `$0` teardown) |
| `HC-2026-11-28-15` | 2026-11-28 | `costela` (`v0.7.0` + `wave2` + `HC-15`) | `83.3%` (`15/18`) | `17/18 PASS`, `1 PARTIAL` | `4` (`3` / `1`) | `4` | Qualified Release Wave 2 80/20 lean onboarding (`212ms` zero-`jsonschema` scan, unified `.factory/<prefix>/factory.yaml`, `lean` 5-role default, `0` empty Day-0 KP placeholders, `AGENTS.md` `1199 B`), `Phase A platform-init` 1× Hub defaults + `existing_hub: true` non-overwrite, fail-closed custom `Dockerfile.customer` (`--network=none` `USER scion` verify + metadata-only PID 1 wrapper `HC15-F2` + `zsh`/`bash` `PATH` `HC15-F1`), concurrent 2-factory monorepo coexistence, and `INV-18` `0` unexpected denials while fixing `HC15-F1..F4` (`v15_wave2_lean_onboarding_and_multifactory`: `5/5 PASS`, `143/143` pytest green, `$0` teardown) |
