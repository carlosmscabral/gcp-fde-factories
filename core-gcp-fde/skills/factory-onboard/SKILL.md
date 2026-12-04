---
name: factory-onboard
description: Wave 2 lean 80/20 onboarding skill (1 Hub -> N Factories) with universal <2s Tier-A scan, streamlined 2-block /grill-me (PO + Engineering including harnesses, per-role models, cost limits, and skills), mandatory Blueprint Summary sign-off loop allowing arbitrary PO edits before emit, unified .factory/[<prefix>/]factory.yaml, surgical <6 KB AGENTS.md, LLM Dockerfile.customer 4-rule linter, and unified validate().
---

# Factory Onboard (`Wave 2` — `1 Hub → N Factories`, Lean 80/20 `/grill-me`)

## 0. Separate Phase A (Platform / Hub Setup, 1×) from Phase B (Factory Onboarding, N×)
- **Phase A (Platform / Hub Setup — run ONCE per organization or environment):**
  - Run `fde-factory doctor --mode pre-hub --hub-project <HUB> --inference-project <INF> [--sandbox-project <SBX>] --json` to probe Org Policies, cold-start APIs, and caller IAM before Terraform.
  - Provision Stage 01 GCP Landing Zone (`deploy/01-landing-zone`), Stage 02 Scion Hub (`lite-vm`, or the upstream Scion GKE Helm/Terraform stack in `deploy/README.md`), and Hub-global settings (GitHub App in Hub Admin UI `/admin/server-config`, `hub.admin_managed_brokers`, and optional External Delta Watcher). See `docs/PLATFORM_HUB_SETUP.md`.
- **Phase B (Per-Factory Onboarding — run N× on the SAME Hub):**
  - Onboard each repository (or each monorepo subproject under `.factory/<prefix>/factory.yaml`) using this skill and Stage 03 `bootstrap-hub-project.sh apply`.
  - When `existing_hub: true`, run `fde-factory doctor --mode delta --landing-zone <outputs.json> --profile "$DRAFT" --repo <TARGET_REPO>` to inspect incremental Stage 01/02 permissions or prefix collisions before `apply`.
- source: https://github.com/GoogleCloudPlatform/scion

## 1. Run Universal `<2s` Tier-A Scan & Upfront Brownfield Sanity Check (Zero `jsonschema` Required)
- Create a private session temp directory (`DRAFT_DIR="$(mktemp -d)" && DRAFT="${DRAFT_DIR}/factory-draft.yaml"`) so no shared `/tmp/factory-draft.yaml` path can be tampered with between sign-off and emit.
- Run `python3 core-gcp-fde/scripts/factory_onboard.py scan --repo <TARGET_REPO> --pack <generic|adk|gecx> --roster-preset <lean|full> --emit-draft "$DRAFT"`.
- Inspect `tier_a` returned by `scan`:
  - `monorepo` (5 canonical layouts: JS/TS, JVM, Go, Rust, Python), `git_support_tier` (`native_github` vs `best_effort`), `ci_workflow_pointers`, `task_wrappers`, `version_pins`, `private_registries` (paths only), `env_example_keys` (names only), `local_services`, `ai_files`, `skill_collisions`, `tier_c_warnings`, and blocking workspace hazards (`path@sha256`).
- **Read CI workflows BEFORE asking Engineering questions:** Read the files listed in `tier_a.ci_workflow_pointers` and `tier_a.task_wrappers` to pre-fill exact `build`, `lint`, `test`, and `e2e` commands (empirically ~66% accuracy vs <30% from manifest guessing).
- **Present the Upfront Brownfield Discovery Sanity Check BEFORE Block 1:** Run `python3 core-gcp-fde/scripts/factory_onboard.py scan --repo <TARGET_REPO> --pack <generic|adk|gecx> --summary` and show the inferred stacks, runtime pins, detected/missing/heavy binaries, repo/monorepo layout, Git/CI workflows, existing AI files, and hazards to the PO/Tech Lead so wrong inferences are caught immediately.
- source: https://github.com/GoogleCloudPlatform/scion

## 2. Run the Streamlined 2-Block `/grill-me` Interview (8 Questions Total)
- Never re-ask facts discovered in `tier_a`. Always record the human approver in `confirmed_by` (empty or placeholder values fail `validate`).
- **Block 1 — Product Owner (4 questions):**
  1. **Mission, Non-Goals, Pack & Monorepo Scope:** 1-sentence mission, explicit non-goals, pack (`generic`/`adk`/`gecx`), and `monorepo.subdir` + `monorepo.agent_prefix` (isolated at `.factory/<prefix>/factory.yaml`).
  2. **Roster Preset (`lean` default vs `full`):**
     - `lean` (5 roles: `coordinator`, `developer`, `code-reviewer`, `security-auditor`, `test-engineer` + deployer/eval only when deploying to sandbox): fastest setup, lowest token burn, ~4.4× error cap. Upgrade to `full` on Day 2 anytime.
     - `full` (`scion-frontiers/agent-team` SEP hierarchy): adds `eng-manager`, `architect`, `investigator`, `doc-writer`, `kaizen-analyst`, `qa-tester`, `web-builder`, `researcher`, `release-notes`. Explicitly warn the PO that `full` takes more time to configure and burns more tokens.
  3. **Invariants, Wave-1 & Optional `wave_0`:** Hard PR invariants, 1–3 Wave-1 vertical-slice tasks, and folding open modernization gaps into `wave_0` (zero empty Day-0 Knowledge Plane placeholders).
  4. **Autonomy, WIP & GitHub Intake:** `autonomy` (`supervised`/`standard`), `max_wip`, and opt-in External Delta Watcher (`factory:ready`, cap 1–3; non-GitHub hosts run in honest `best_effort` manual trigger mode).
- **Block 2 — Engineering Lead (4 questions, pre-filled from CI workflows and draft defaults):**
  5. **Commands & Evaluation Pyramid:** Confirm canonical `build`/`lint`/`test`/`e2e` commands and `not_verifiable_in_sandbox` blind spots.
  6. **Toolchain & `.factory/[<prefix>/]Dockerfile.customer`:** Confirm missing runtimes, version pins, private registries, and `docker-compose`/Testcontainers needs. If custom tools are required, author `.factory/[<prefix>/]Dockerfile.customer` using `ARG BASE_IMAGE` + `FROM ${BASE_IMAGE}`, drop to `USER scion`, run smoke checks for every entry in `toolchain.verify_binaries`, and obey all 4 deterministic linter rules (digest-pinned base, non-root `USER`, zero `curl|sh` or baked secrets/`.env`, post-`USER` smoke checks). For Tier-C edge cases (Bazel, CUDA, Xcode, private Jenkins `@Library`), route honestly to `ci-only` or a manual Dockerfile.
  7. **Cloud Boundary, Harnesses, Per-Role Models & Cost Controls:** Confirm `mode` (`sandbox-direct`/`ci-only`), `deploy_target` (`cloud-run`/`gke`/`agent-engine`/`ces`/`custom`/`none`), `harnesses` and `diversity_profile` (recommend `cross-vendor` first — Gemini `extra-large` writes + Claude `large` on Vertex Model Garden reviews, zero hardcoded model IDs; if Claude is not enabled or blocked by Org Policies, pause with explicit Model Garden enablement steps or accept an explicit switch to 1P Gemini `cross-model` [`extra-large` author vs `medium` reviewer] or `single-family`), explicit per-role `model_routing` tiers (`small`/`medium`/`large`/`extra-large` + `thinking_level` `0–100`; fail-closed model-family gate per ADR-025), agent cost limits (`default_max_duration`, `default_max_turns`, `default_max_model_calls`, `auto_suspend_idle`, and `kaizen` schedule), and project-scoped Scion native `limits.token_budgets` (start from `25M/day` + `300M/month` with `action: pause_new` for `lean`, or `50M/day` + `600M/month` for `full`; explicitly allow `0` for unlimited; explain that caps reset at `00:00 UTC` / `21:00 BRT`, and disclose that USD metrics across PR comments, Kaizen, and BigQuery are **public Vertex AI list-price estimates only — not Cloud Billing invoices** per ADR-026). Warn explicitly when `existing_hub: true` that Stage 03 enforces `default_max_*` and project-scoped `token_budgets` per project while `auto_suspend_idle` and Hub-global experiments stay inherited from Phase A `platform-init`.
  8. **Effective Skills, AI Conventions, Collisions & Blocking Hazards:** Show the pack's attached project skills, confirm any custom `overlay_skills` or `exclude_skills`, synthesize `absorbed_conventions`, resolve any `skill_collisions`, and confirm exact `path@sha256` digests for blocking workspace hazards.
- source: https://github.com/scion-frontiers/agent-team

## 3. Present Factory Blueprint Summary & Iterative PO Sign-Off Loop (MANDATORY STOP BEFORE EMIT)
- **HARD GATE:** After finishing Block 2, NEVER jump straight to `emit`, repository writes, Git push, Terraform, or Stage 03.
- Render the consolidated blueprint directly from the draft (merging any existing `factory.yaml` Day-2 overrides identically to `emit`; pass `--replace-existing` on both `summary` and `emit` if resetting Day-2 values):
  `python3 core-gcp-fde/scripts/factory_onboard.py summary --profile "$DRAFT" --repo <TARGET_REPO>`
- Present the full Markdown Blueprint Summary to the PO/Engineer in chat, covering:
  1. **Brownfield Discovery Sanity Check:** inferred Git/CI structure, repo/monorepo layout, runtime pins, detected/missing/heavy binaries, pre-existing AI files, local services, and hazards.
  2. **Identity & Cloud Boundary:** mission, non-goals, pack, mode, deploy target, autonomy, and Hub topology (`existing_hub`).
  3. **Team & Models:** active vs. disabled roles table with exact **Harness**, **Model Tier / ID**, and **Thinking Level** per role, plus `max_wip` and `reviewer_replicas`.
  4. **Cost Controls & Schedules:** agent `limits`, project-scoped Scion native `limits.token_budgets` (`daily`/`monthly` or `unlimited`, `action`, `00:00 UTC` / `21:00 BRT` reset, and explicit disclosure that USD numbers are **public list-price estimates only — not Cloud Billing invoices**), Shared-Hub note on per-project `default_max_*` + `token_budgets` vs. Hub-inherited `auto_suspend_idle` when `existing_hub: true`, Kaizen schedule, and External Delta Watcher intake settings.
  5. **Effective Skills:** pack project-wide skills, role-scoped skills, auto/custom `overlay_skills`, and `exclude_skills`.
  6. **Commands, Toolchain & Outputs:** canonical commands, custom Dockerfile / `verify_binaries`, Wave-0/Wave-1 counts, and exact files to be emitted.
  7. **Scion Platform Defaults & GCP Access Delta (Read-Only Transparency):** Hub experiments (`web.decisions`, `hub.artifacts`, `web.artifact_review_editor`, `hub.artifact_archive`, `lifecycle.*`, `hub.admin_managed_brokers`), IAM/identity/telemetry governance, Coordinator `--never-suspend` standby, Vertex `--always` env vars, container hook lockdown, Delta Watcher RBAC, and tailored Stage 01/02 GCP footprint (generate full SecOps ticket + suggested tfvars via `fde-factory prereqs --profile "$DRAFT" --out-dir ./prereqs`, and verify Stage 01/02 readiness via `fde-factory doctor --mode post-hub --landing-zone <outputs.json> --profile "$DRAFT"`).
- **Allow Arbitrary Post-Summary Adjustments (Iterative Loop):**
  - Explicitly invite the PO to change **anything** in the summary (roles, models, harnesses, thinking levels, cost caps, skills, intake, commands, autonomy, or mission).
  - Whenever the PO requests edits, update `"$DRAFT"`, re-run `factory_onboard.py summary`, and present the updated Blueprint Summary again.
  - Record `SIGNED_SHA="$(sha256sum "$DRAFT" | awk '{print $1}')"` upon explicit PO approval (with human `confirmed_by`) and verify the checksum matches before running `emit`.
- source: https://cloud.google.com/architecture/framework/operational-excellence

## 4. Preview (`--dry-run`), Emit (`--pr`), and Run Unified `validate`
- Preview diffs safely without writes: `python3 core-gcp-fde/scripts/factory_onboard.py emit --repo <TARGET_REPO> --profile "$DRAFT" --dry-run` (pass `--pack-image <PACK_IMAGE_DIGEST>` only when `missing_binaries` or `heavy_test_binaries` triggers a Layer-3 Dockerfile).
- Emit single `.factory/[<prefix>/]factory.yaml`, surgical `<= 6 KB` `AGENTS.md`, `CLAUDE.md` `@AGENTS.md` bridge (CRLF-safe), `skills/<slug>-repo-conventions/SKILL.md`, and standby brief, then open PR: add `--pr` (plus `--acknowledge-workspace-hazards` after PO/Engineering review).
- Run single fail-closed validator: `python3 core-gcp-fde/scripts/factory_onboard.py validate --repo <TARGET_REPO> [--config .factory/<prefix>/factory.yaml]`. Confirm `"ok": true` (verifies schema, human `confirmed_by`, `AGENTS.md <= 6 KB`, zero broken links, zero skill collisions, and strict 4-rule Dockerfile lint).
- source: https://cloud.google.com/architecture/framework/operational-excellence

## 5. Merge PR and Reconcile via Stage 03 (`bootstrap-hub-project.sh apply`)
- Merge the onboarding PR into `origin/<base_branch>` first (Stage 03 fails closed if `.factory/[<prefix>/]factory.yaml` is not landed remotely).
- Run `deploy/03-hub-bootstrap/bootstrap-hub-project.sh apply --kit <kit> --hub <https-or-loopback-url> --landing-zone <outputs.json> --repo <TARGET_REPO> [--config .factory/<prefix>/factory.yaml]`. On Dockerless workstations (when `SCION_HUB_TOKEN` is exported and no `.scion` directory exists yet), `apply` registers and links the remote Hub project via API (pass `--project <slug>` to link a pre-existing Hub project and `--broker <id>` on multi-broker Hubs), verifies `lifecycle.never_suspend` fail-closed before coordinator start (auto-enable requires explicit `--allow-hub-experiment-enable`), and enforces per-project `default_max_*` limits fail-closed when `existing_hub: true`.
- If `toolchain.dockerfile` is declared, Stage 03 lints it fail-closed, builds it via Cloud Build, runs `toolchain.verify_binaries` as non-root `scion`, and pins the resulting `@sha256` digest into a factory-isolated harness-config so sibling factories on the same Hub never collide.
- source: https://github.com/GoogleCloudPlatform/scion
