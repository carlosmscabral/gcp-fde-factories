---
name: factory-onboard
description: Wave 2 lean 80/20 onboarding skill (1 Hub -> N Factories) with pre-scan greenfield/brownfield framing, <2s Tier-A scan, streamlined 2-block /grill-me, role-scoped overlay_skills, mandatory Blueprint Summary sign-off loop, unified .factory/[<prefix>/]factory.yaml, surgical <6 KB AGENTS.md, LLM Dockerfile.customer 4-rule linter, and unified validate().
---

# Factory Onboard (`Wave 2` — `1 Hub → N Factories`, Lean 80/20 `/grill-me`)

## 0. Pre-Scan Framing & Phase A (1×) vs Phase B (N×)
- **Step 0 (Pre-Scan via `ask_question` when unspecified):** Confirm (a) **greenfield vs brownfield** target repository, (b) Factory Pack (`generic`, `adk`, `gecx`), and (c) GCP topology (`1-project` dev/sandbox, `2-project`, `3-project` prod, or `no-sandbox`), Hub runtime (`lite-vm` default vs `ha-gke` upstream), whether the Hub is shared (`existing_hub: true`), and — for a new Hub — whether the customer prefers to **reuse an existing Hub project / Shared VPC subnet (`--existing-subnet`)** instead of creating a new Stage 01 VPC.
- **`existing_hub` Semantics:** Set `existing_hub: true` ONLY when multiple factories share the same Hub (preserving Phase A `platform-init` Hub globals). Keep `existing_hub: false` on Day-2 re-runs of a dedicated single-factory Hub so this factory retains control of its own Hub-global settings.
- **Phase A (Platform / Hub Setup — run ONCE per org/env):** Run `fde-factory doctor --mode pre-hub [--existing-subnet] [--runtime lite-vm|ha-gke]` (see Section 6), provision Stage 01 (`deploy/01-landing-zone`, setting `create_custom_vpc = false` + `existing_subnet_self_link` whenever the customer supplies an existing/Shared VPC subnet), Stage 02 (`lite-vm` with optional Cloud Run IAP proxy or upstream HA GKE in `deploy/README.md`), and Hub-global settings (`platform-init`, GitHub App in Hub Admin UI, optional External Delta Watcher). See `docs/PLATFORM_HUB_SETUP.md` and `docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md` §5.
- **Phase B (Per-Factory Onboarding — run N× on the SAME Hub):** Onboard each repo (or monorepo subproject under `.factory/<prefix>/factory.yaml`) and run Stage 03 `bootstrap-hub-project.sh apply`. When `existing_hub: true`, run `fde-factory doctor --mode delta --landing-zone <outputs.json> --profile "$DRAFT" --repo <TARGET_REPO>` first.
- source: https://github.com/GoogleCloudPlatform/scion

## 1. Run `<2s` Tier-A Scan & Upfront Brownfield / Greenfield Sanity Check (Zero `jsonschema`)
- Create a private temp dir (`DRAFT_DIR="$(mktemp -d)" && DRAFT="${DRAFT_DIR}/factory-draft.yaml"`) so no shared `/tmp` draft can be tampered with between sign-off and emit.
- Run `python3 core-gcp-fde/scripts/factory_onboard.py scan --repo <TARGET_REPO> --pack <generic|adk|gecx> [--subdir <monorepo-subdir>] --roster-preset <lean|full> --emit-draft "$DRAFT"` (pass `--subdir` for monorepo subprojects to scope stacks, pins, and path-filtered CI workflows. On Day-2 re-runs, `scan --emit-draft` automatically seeds from root `.factory/factory.yaml`, or pass `--config .factory/<prefix>/factory.yaml` in monorepos so Day-2 `slug`, `mission`, `invariants`, `waves`, and tuning survive).
- Inspect `is_greenfield` and `tier_a` (`monorepo`, `git_support_tier`, `ci_workflow_pointers`, `task_wrappers`, `version_pins`, `private_registries`, `local_services`, `ai_files`, `skill_collisions`, `tier_c_warnings`, blocking workspace hazards `path@sha256`).
- **Brownfield repos (`is_greenfield: false`):** Read `tier_a.ci_workflow_pointers` and `task_wrappers` BEFORE asking Engineering questions to pre-fill exact `build`/`lint`/`test`/`e2e` commands.
- **Present the Upfront Brownfield Discovery Sanity Check BEFORE Block 1** (automatically rendered as `Greenfield Target Check` when `is_greenfield: true`): run `python3 core-gcp-fde/scripts/factory_onboard.py scan --repo <TARGET_REPO> --pack <generic|adk|gecx> --summary` so wrong inferences or greenfield target stack assumptions are corrected immediately.
- source: https://github.com/GoogleCloudPlatform/scion

## 2. Run the Streamlined 2-Block `/grill-me` Interview (8 Questions, `ask_question` First)
- **Conversational Discipline (PO-Friendly UX):**
  - Keep every turn to one screen (`<= 2,500` chars). Put discrete choices exclusively inside `ask_question` and never repeat the same question in prose.
  - Use plain business and engineering language with POs. Translate or omit internal terms (`Tier-A`, `SEP`, `Depth-1/3`, `ADR-025/026`, `GAP-*`, `web.decisions`, `SIGNED_SHA`) and summarize Section 7 platform defaults briefly for non-infra POs.
  - Keep CLI failures and raw `stderr` strictly internal to the FDE. Never bypass or retry past a fail-closed gate (ADR-025 routing, validate, or strict Dockerfile lint). Surface any gate block as a one-line plain-language decision.
  - Whenever a turn flags a gap or risk (for example missing `commands.teardown` on `deploy_target: custom`), make the `(Recommended)` option resolve that risk rather than approve past it.
- Use `ask_question` for discrete choices (pack, roster preset, autonomy, diversity profile, Delta Watcher, deploy target). Never re-ask Tier-A facts. Record the human approver in `confirmed_by`.
- **Active PO Challenge Rules:** If the PO picks `roster.preset: full` on a greenfield or small repo, challenge it (`lean` starts faster with lower token burn and upgrades to `full` on Day 2). If `waves: []` is left empty on greenfield, push for 1–3 vertical-slice Wave-1 tasks or `GAP-W0-SCAFFOLD` so the Coordinator is not idle on Day 0.
- **Block 1 — Product Owner (4 questions):**
  1. **Mission, Non-Goals, Pack & Monorepo Scope:** 1-sentence mission, explicit non-goals, pack (`generic`/`adk`/`gecx`), and `monorepo.subdir` + `monorepo.agent_prefix`.
  2. **Roster Preset (`lean` default vs `lean + extra roles` vs `full`):** `lean` (5 delivery roles: `coordinator`, `developer`, `code-reviewer`, `security-auditor`, `test-engineer` + ephemeral daily `kaizen-analyst` at zero idle cost + deployer/eval when deploying to sandbox; ~4.4× error cap), `lean + named extra roles` (add specific specialists like `qa-tester` or `doc-writer` via `roster.enabled_roles` without full-preset overhead), or `full` (complete SEP hierarchy; higher tuning time and token burn). Recommend keeping `kaizen.enabled: true` even in `lean` (zero idle cost), while honoring an explicit customer opt-out (`kaizen.enabled: false`).
  3. **Invariants, Wave-1 & Optional `wave_0`:** Hard PR invariants, 1–3 Wave-1 vertical slices, and `wave_0` gaps (`GAP-W0-SCAFFOLD` on greenfield).
  4. **Autonomy, WIP & GitHub Intake:** `autonomy` (`supervised`: Small/Depth-1 dispatches directly while Chunky/Large Depth-3 waits for human `web.decisions` approval; `standard`: `factory:ready` and chat dispatch both directly; Day-0 standby and human PR merge always apply), `max_wip`, and opt-in External Delta Watcher (`factory:ready`, cap 1–3; singleton limit: at most 1 intake-enabled factory per Stage 02 Hub deployment; non-GitHub runs `best_effort`).
- **Block 2 — Engineering Lead (4 questions):**
  5. **Commands & Evaluation Pyramid:** Canonical `build`/`lint`/`test`/`e2e` commands and `not_verifiable_in_sandbox` blind spots.
  6. **Toolchain & `.factory/[<prefix>/]Dockerfile.customer(-tester)`:** Confirm missing runtimes, version pins, private registries, and heavy E2E tools (`playwright-node`, `playwright-cli`). Author Dockerfiles with `ARG BASE_IMAGE=<digest>` + `FROM ${BASE_IMAGE}`, non-root `USER scion`, smoke checks matching `verify_binaries` / `tester_verify_binaries`, and zero `curl|sh` or baked secrets/`.env`. Route Tier-C edge cases (Bazel/CUDA/Xcode) to `ci-only`.
  7. **Cloud Boundary, Harnesses, Per-Role Models & Cost Controls:** Confirm `mode`, `deploy_target`, `harnesses`, and `diversity_profile` (recommend `cross-vendor` first — Gemini writes + Claude on Vertex Model Garden reviews, zero hardcoded model IDs; if Claude is unavailable, pause with Model Garden steps or confirm 1P Gemini `cross-model` [`extra-large` vs `medium`] or `single-family`), per-role `model_routing` tiers + `thinking_level` (`0–100`; fail-closed ADR-025 gate), agent `limits` + `kaizen` schedule, and `limits.token_budgets` (`25M/day` + `300M/month` for `lean`, `50M/day` + `600M/month` for `full`, or `0` unlimited; resets `00:00 UTC` / `21:00 BRT`; USD figures are **public Vertex AI list-price estimates only — not Cloud Billing invoices**, ADR-026). Warn when `existing_hub: true` that `default_max_*` and `token_budgets` apply per project while `auto_suspend_idle` stays inherited from `platform-init`.
  8. **Effective Skills, Vetted External Skills, AI Conventions & Hazards:** Review pack skills, `exclude_skills`, `overlay_skills`, `absorbed_conventions`, `skill_collisions`, and blocking hazards (`path@sha256`). **Vetted External Skills Protocol:** (1) confirm permissive license (MIT/Apache-2.0), (2) vendor from a pinned upstream commit SHA (zero floating `gh://`), (3) scope specialist skills via `overlay_skills[*].roles` (for example `roles: [qa-tester]` so unrelated agents save prompt tokens; omit `roles` for project-wide), and (4) verify every binary in `allowed-tools` exists in base or `Dockerfile.customer(-tester)`.
- source: https://github.com/scion-frontiers/agent-team

## 3. Present Factory Blueprint Summary & Iterative PO Sign-Off Loop (MANDATORY STOP BEFORE EMIT)
- **HARD GATE:** After Block 2, NEVER jump straight to `emit`, repository writes, Git push, Terraform, or Stage 03.
- Render the consolidated blueprint directly from the draft (pass `--replace-existing` on both `summary` and `emit` if resetting Day-2 values):
  `python3 core-gcp-fde/scripts/factory_onboard.py summary --profile "$DRAFT" --repo <TARGET_REPO>`
- Present the full Markdown Blueprint Summary (Sections 1–7: Sanity/Greenfield Check, Identity & Cloud Boundary, Team & Models, Cost Controls & Schedules, Effective Skills including role-scoped overlays, Commands/Toolchain/Outputs, and Scion Platform Defaults + GCP Access Delta). Copy `"Files To Emit"` verbatim from `factory_onboard.py summary` without adding or omitting paths.
- **Allow Arbitrary Post-Summary Adjustments (Iterative Loop):**
  - Invite the PO to edit **anything** in Sections 1–6; on edits, update `"$DRAFT"` and re-run `factory_onboard.py summary`.
  - Record `SIGNED_SHA="$(sha256sum "$DRAFT" | awk '{print $1}')"` (matching the `Draft SHA-256` printed by `summary`) upon explicit PO approval (`confirmed_by` set) and pass `--expect-sha "$SIGNED_SHA"` to `emit` (W2-7 fail-closed gate).
- source: https://cloud.google.com/architecture/framework/operational-excellence

## 4. Preview (`--dry-run`), Emit (`--pr`), and Run Unified `validate`
- Preview diffs without writes: `python3 core-gcp-fde/scripts/factory_onboard.py emit --repo <TARGET_REPO> --profile "$DRAFT" --expect-sha "$SIGNED_SHA" --dry-run` (pass `--pack-image <PACK_IMAGE_DIGEST>` when `missing_binaries` or `heavy_test_binaries` generates a Layer-3 Dockerfile).
- Emit `.factory/[<prefix>/]factory.yaml`, `<= 2 KB` per-factory `AGENTS.md` block (warning only when total `AGENTS.md` exceeds `6 KB`), `CLAUDE.md` (`@AGENTS.md`), `skills/<slug>-repo-conventions/SKILL.md`, standby brief, and (on greenfield `native_github` repos with no existing `.github/workflows/*.yml`) `.github/workflows/<pack>-verdict-gate.yml`, then open PR with `--expect-sha "$SIGNED_SHA" --pr` (which also stages custom `overlay_skills` and declared Dockerfiles).
- Run unified fail-closed validator: `python3 core-gcp-fde/scripts/factory_onboard.py validate --repo <TARGET_REPO> [--config .factory/<prefix>/factory.yaml]` and confirm `"ok": true` (checks schema, `confirmed_by`, `AGENTS.md` `<= 2 KB` per factory block with balanced markers, `overlay_skills` frontmatter/roles/collisions, and strict Dockerfile lint).
- source: https://cloud.google.com/architecture/framework/operational-excellence

## 5. Merge PR and Reconcile via Stage 03 (`bootstrap-hub-project.sh apply`)
- Merge the onboarding PR into `origin/<base_branch>` first (Stage 03 fails closed if `.factory/` or declared Dockerfiles are unpushed).
- Run `deploy/03-hub-bootstrap/bootstrap-hub-project.sh apply --kit <kit> --hub <https-or-loopback-url> --landing-zone <outputs.json> --repo <TARGET_REPO> [--project <slug-or-uuid>] [--config .factory/<prefix>/factory.yaml]`.
- Stage 03 publishes `overlay_skills` at `--scope project` (attaching role-scoped overlays only to matching `--scope project` templates), builds and verifies `Dockerfile.customer` and chained `Dockerfile.customer-tester` via Cloud Build, pins `@sha256` digests into factory-isolated harness-configs, and starts the Coordinator in standby mode.
- source: https://github.com/GoogleCloudPlatform/scion

## 6. Canonical CLI Invocations (Zero Flag Guessing)
- Pre-Hub probe: `fde-factory doctor --mode pre-hub --hub-project <HUB> --inference-project <INF> [--sandbox-project <SBX>] [--profile "$DRAFT"] [--existing-subnet] [--runtime lite-vm|ha-gke] --json`
- Prereqs + tfvars: `fde-factory prereqs --profile "$DRAFT" --topology <1-project|2-project|3-project|no-sandbox> [--runtime lite-vm|ha-gke] [--existing-subnet] --hub-project <HUB> --inference-project <INF> [--sandbox-project <SBX>] --region <REGION> --github-repo <OWNER/REPO> --out-dir ./prereqs`
- Post-Hub verify: `fde-factory doctor --mode post-hub --landing-zone <outputs.json> --profile "$DRAFT" --repo <TARGET_REPO>`
- Human Day-1 Hub auth (IAP SSH tunnel): `scion hub auth login --hub http://127.0.0.1:8080` and `export SCION_HUB_TOKEN="$(scion hub token create --name stage03-bootstrap --expires 1h --format json | jq -r '.token')"`
- Headless Cloud Run IAP auth (`enable_iap_proxy = true`): pass `--hub https://<iap-proxy>.run.app --auth-mode iap-sa --stage02-outputs <stage02-outputs.json>` to Stage 03 / `doctor` (see `docs/PLATFORM_HUB_SETUP.md`).
- source: https://github.com/GoogleCloudPlatform/scion
