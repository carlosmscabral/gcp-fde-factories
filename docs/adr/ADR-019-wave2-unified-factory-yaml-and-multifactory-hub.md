# ADR-019: Brownfield Onboarding, Unified `factory.yaml`, Generic Pack, `1 Hub -> N Factories`, and Strict Dockerfile Gate

- **Status:** Accepted (consolidates former ADR-008, ADR-015, ADR-016, and Dockerfile gate rules from ADR-020)
- **Date:** 2026-11-28 (Updated: 2026-12-16)
- **Invariants:** [INV-12](../INVARIANTS.md#inv-12-non-destructive-brownfield-onboarding-unified-factoryyaml-and-strict-day-0-validators)

## Context

Enterprise repositories already contain source layouts, CI pipelines, and AI coding instructions (`AGENTS.md`, `CLAUDE.md`, `.cursorrules`).
Maintaining overlapping v1 YAML files (`factory-profile.yaml` plus `hub-project.yaml`) and duplicating the pack engine for general software repositories created schema drift and onboarding friction.
Hosting multiple repositories or monorepo subprojects on one shared Scion Hub also required strict separation between Hub-global setup and per-factory onboarding, plus fail-closed security gating for custom repo Dockerfiles.

## Decision

1. **Adopt brownfield and greenfield repositories non-destructively across all packs (`generic`, `adk`, `gecx`):**
   - `core-gcp-fde/scripts/factory_onboard.py scan` detects repo stack, commands, CI workflows, toolchain gaps, and `is_greenfield` state in under `2` seconds on bare `python3` without moving, renaming, or deleting customer files. Passing `--subdir <path>` scopes stack, version pin, and path-filtered GitHub Actions workflow detection (`paths:` and `paths-ignore:`) to a monorepo subproject while preserving root Tier-C warnings (and discovers `tools/` alongside `apps/`, `services/`, `packages/`, `libs/`, and `modules/`). Non-Python stacks never fall back to `pytest -q`.
   - `scripts/lib/ci_gate.py` resolves `git_flow.ci_gate` (`auto`, `l1-only`, `verdict-gate`, `none`) across onboarding emit, Blueprint Summary, validator, `prereqs`, `doctor`, and Stage 03. Every factory-emitted workflow carries a managed header (`# gcp-fde-managed-workflow: <pack>/<gate> sha256:<hex>`), and unmodified pre-marker verdict-gate scaffolds are recognized by frozen historical SHA-256 digests (`LEGACY_MANAGED_WORKFLOW_SHA256S`). On Day-2 re-emits, `emit` updates unmodified factory-managed workflows in place, prints exact `git rm` commands for superseded managed gates instead of silent deletion (`INV-12`), scopes monorepo `l1-only` workflows per `agent_prefix` (`generic-<prefix>-l1-ci.yml`), and never modifies unmanaged or human-edited CI files. On brownfield `gecx` and `adk` repositories with unmanaged workflows under `auto`, `ci_gate` resolves to `verdict-gate-manual` (`requires_wif_and_vars=true`) and warns across Blueprint Summary, `doctor`, and Stage 03 until `INV-07` is wired. `generic-l1-ci.yml` passes commands strictly via step `env:` variables (`bash -euo pipefail -c "$CMD_..."`), rejects `${{` in `commands.*`, and requires zero WIF pools or Sandbox CI variables.
   - `scripts/lib/onboard_tier_a.py` and Stage 03 (`deploy/03-hub-bootstrap/lib/hub_api.sh`) both read the raw `[remote "origin"]` URL (following Git worktree `commondir` in Python and using `git config --get remote.origin.url` in Bash) so harness-config prefix hashes match under `url.*.insteadOf`, while Day-2 Hub linking normalizes SSH, HTTPS, and `.git` variants before comparing `gitRemote`.
   - `packs/generic` (`sw-*`) reuses `schemas/pack.schema.json`, `scripts/lib/release_kit.py`, and `vendor/agent-team/` without duplicating the pack engine, supporting `deploy_target: none|cloud-run|custom`.
   - `scripts/lib/onboard_emitter.py`, `scripts/lib/onboard_questions.py`, and `scripts/lib/onboard_factory_v2.py` refuse symlink escapes before writing, seed Day-2 `scan --emit-draft` runs from existing `.factory/factory.yaml` (or explicit `--config` in monorepos), fail closed on accidental Day-2 `slug` renames without `--replace-existing`, and preserve non-empty Day-2 intent lists alongside hand-authored `.factory/Dockerfile.customer*`, `.factory/knowledge/*`, and `.factory/waves/wave-1.yaml`.
2. **Use unified `.factory/[<prefix>/]factory.yaml` (`schema_version: "2"`) exclusively:**
   - Validate all factory configs against `schemas/factory.schema.json`.
   - Wave 1A retired legacy v1 schemas and shims. `deploy/03-hub-bootstrap/parse_hub_project.py` fails closed on `.factory/hub-project.yaml` with explicit migration guidance to `.factory/factory.yaml`.
   - Streamline `/grill-me` (`core-gcp-fde/data/grill-questions.yaml`) to a 2-block, 8-question interview, default `roster.preset` to `lean` (`5` delivery roles: `coordinator`, `developer`, `code-reviewer`, `security-auditor`, `test-engineer`, plus ephemeral daily `kaizen-analyst` at zero idle cost unless `kaizen.enabled: false`), require Blueprint Summary confirmation (`confirmed_by`), and enforce `AGENTS.md <= 6 KB`.
   - Enforce `autonomy` in all pack Coordinators (`packs/*/templates/coordinator/delta.md`): under `supervised`, Small (Depth-1) tasks dispatch directly while Chunky or Large (Depth-3) tasks pause on `web.decisions` until human approval. Under `standard`, `factory:ready` or direct chat authorizes immediate Depth-1 and Depth-3 dispatch.
3. **Separate `1 Hub -> N Factories` into Phase A (`platform-init`) and Phase B (`apply`):**
   - Operators run `bootstrap-hub-project.sh platform-init` once per Hub to lock Hub-global IAM, limits, lifecycle experiments, and `server.hub.soft_delete_retention 168h` (`docs/PLATFORM_HUB_SETUP.md`).
   - Each factory runs `bootstrap-hub-project.sh apply` with `existing_hub: true` matching strictly by exact `.slug` or Hub project UUID, writing `hub.linked: true` in Dockerless `.scion/settings.yaml`, verifying ownership of root `.scion/settings.yaml` on monorepo siblings so Factory 2 isolates its own Hub project without overwriting Factory 1 metadata, syncing templates explicitly with `--scope project` filtered by `roster.disabled_roles`, omitting Sandbox SAs when `deploy_target` is `none`, and isolating monorepo subprojects under `.factory/<prefix>/factory.yaml` with non-colliding harness configs and schedules (`daily-kaizen-<coordinator>`).
   - **Shared-Hub worker limits live on `--scope project` templates, not project `defaultMax*` settings:** In upstream Scion `v0.4.0` (`pkg/hub/handlers_agent_create_helpers.go:536-555`, tracked upstream in `GoogleCloudPlatform/scion#7421`), project `defaultMax*` settings take precedence over template `max_*` fields and clamp long-lived orchestrators with `exit 10` (`LIMITS_EXCEEDED`). Therefore, `scripts/lib/release_kit.py` stamps explicit orchestrator limits (`max_duration: 0s`, `max_turns: 400`, `max_model_calls: 800`) onto every `hub_role: full` template (`coordinator` and `eng-manager`). On `existing_hub: true`, Stage 03 routes `apply`, standalone `overlay-sync`, and `rollback` through one unified renderer (`render_project_template_dir` in `harness_renderer.py`) that stamps `limits.default_max_*` only onto non-exempt worker templates (in one atomic pass during `apply` with `--repo`). Stage 03 inspects `scion project settings get --format json` on both `existing_hub: true` and `existing_hub: false` branches and unsets all present `defaultMax*` clamps by default (failing closed if `unset` fails). Passing `--preserve-project-limit-clamps` preserves active clamps explicitly while refusing to start the Coordinator unless `--no-start-coordinator` is set.
   - Stage 03 publishes `overlay_skills` at `--scope project` using content-derived prerelease versions (`<version>-c<tree_sha256[:12]>`). Entries without `roles` reconcile project-wide via exact `SkillBaseURI` add-before-remove and operator-local XDG state outside the Git repository (`${XDG_STATE_HOME:-$HOME/.local/state}/gcp-fde/managed-skills/`), with scope-constrained removals. Entries with `roles` attach exclusively to matching `--scope project` templates via `render_project_template_dir`, which re-renders all enabled templates on every `overlay-sync` so `roles: [x] -> []` transitions clear stale role URIs without dropping worker limits.
   - Stage 03 `apply` omits `-w` on Coordinator start, verifies idempotency fail-closed via `scion --format json list`, and starts the lead Coordinator in PO-gated standby mode only when `.factory/[<prefix>/]coordinator-bootstrap-brief.md` exists (or `--start-coordinator` is passed) unless `--no-start-coordinator` is set.
4. **Enforce unified validation and the strict 4-rule Dockerfile gate:**
   - `core-gcp-fde/scripts/factory_onboard.py validate` (`scripts/lib/onboard_validator.py`) shares overlay skill checks with Stage 03 (missing `SKILL.md`, frontmatter `name` parity, pack skill collision, floating `gh://`, invalid `roles`, and a `500`-line advisory warning instead of a hard 300-line failure) alongside schema conformance, `AGENTS.md` size (`2 KB` hard cap per individual balanced factory block and warning-only when total `AGENTS.md` exceeds `6 KB`), Knowledge Plane links, duplicate task IDs, orphan `REQ-NNN` refs, monorepo singleton `intake.enabled` collision checks, Kaizen roster consistency, and the Dockerfile linter (`scripts/lib/dockerfile_linter.py` — pinned base or `ARG BASE_IMAGE`, zero `curl|sh` or secrets, Debian 13 Trixie Playwright `>= 1.55` pin enforcement, literal `USER scion`, and post-`USER scion` `verify_binaries` / `tester_verify_binaries` smoke checks).
   - Stage 03 preflight checks unstamped `REPLACE_HUB_PROJECT` placeholders, `gcloud` authentication for declared customer Dockerfiles, and monorepo `.scion` ownership before mutating the Hub. Stage 03 refuses skipping a declared `toolchain.dockerfile` build unless an explicit non-base custom `--harness-image-antigravity` `@sha256` digest is provided, enables `shopt -s inherit_errexit` where supported paired with explicit `if ! ...; then return 1; fi` checks on every build step, builds customer images from clean `git archive` contexts using `sandbox_builder` onto a unique immutable build tag (`:b-<timestamp>-<pid>-<rand>`, never `:latest`), fails closed if `gcloud builds submit` exits non-zero, chains `Dockerfile.customer-tester` onto the built core customer image when present, verifies binaries offline under `--network=none`, wraps a metadata-only `USER root` layer (`zero RUN`) for `sciontool init` privilege drop, and pins `@sha256:` into per-factory harness configs.

## Consequences

- Teams onboard greenfield or brownfield repositories onto a shared Hub in minutes without mutating existing code or colliding with sibling factories.
- Retiring v1 schemas removes dual-parser drift across onboarding, Stage 03, and documentation.
- Unsafe custom Dockerfiles fail deterministically before Cloud Build executes.

## Enforcement

- `schemas/factory.schema.json`
- `core-gcp-fde/data/grill-questions.yaml`
- `core-gcp-fde/scripts/factory_onboard.py`
- `scripts/lib/onboard_factory_v2.py`
- `scripts/lib/onboard_roles.py`
- `scripts/lib/onboard_validator.py`
- `scripts/lib/onboard_emitter.py`
- `scripts/lib/dockerfile_linter.py`
- `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`
- `deploy/03-hub-bootstrap/parse_hub_project.py`
- `tests/onboarding/test_factory_yaml_and_grill.py`
- `tests/onboarding/test_brownfield_scan_and_emit.py`
- `tests/onboarding/test_knowledge_plane_and_dockerfile_lint.py`
- `tests/pack_runtimes/test_generic_pack_and_gates.py`
- `tests/stage03_bootstrap/test_bootstrap_and_reconcile.py`
