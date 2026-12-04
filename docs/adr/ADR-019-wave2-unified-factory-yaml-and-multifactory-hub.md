# ADR-019: Brownfield Onboarding, Unified `factory.yaml`, Generic Pack, `1 Hub -> N Factories`, and Strict Dockerfile Gate

- **Status:** Accepted (consolidates former ADR-008, ADR-015, ADR-016, and Dockerfile gate rules from ADR-020)
- **Date:** 2026-11-28 (Consolidated: 2026-12-04)
- **Invariants:** [INV-12](../INVARIANTS.md#inv-12-non-destructive-brownfield-onboarding-unified-factoryyaml-and-strict-day-0-validators)

## Context

Enterprise repositories already contain source layouts, CI pipelines, and AI coding instructions (`AGENTS.md`, `CLAUDE.md`, `.cursorrules`).
Maintaining overlapping v1 YAML files (`factory-profile.yaml` plus `hub-project.yaml`) and duplicating the pack engine for general software repositories created schema drift and onboarding friction.
Hosting multiple repositories or monorepo subprojects on one shared Scion Hub also required strict separation between Hub-global setup and per-factory onboarding, plus fail-closed security gating for custom repo Dockerfiles.

## Decision

1. **Adopt brownfield repositories non-destructively across all packs (`generic`, `adk`, `gecx`):**
   - `core-gcp-fde/scripts/factory_onboard.py scan` detects repo stack, commands, CI workflows, and toolchain gaps in under `2` seconds on bare `python3` without moving, renaming, or deleting customer files.
   - `packs/generic` (`sw-*`) reuses `schemas/pack.schema.json`, `scripts/lib/release_kit.py`, and `vendor/agent-team/` without duplicating the pack engine, supporting `deploy_target: none|cloud-run|custom`.
   - `scripts/lib/onboard_emitter.py` and `scripts/lib/onboard_factory_v2.py` refuse symlink escapes before writing and preserve existing `.factory/Dockerfile.customer*`, `.factory/knowledge/*`, and `.factory/waves/wave-1.yaml` files unless explicitly overwritten.
2. **Use unified `.factory/[<prefix>/]factory.yaml` (`schema_version: "2"`) exclusively:**
   - Validate all factory configs against `schemas/factory.schema.json`.
   - Wave 1A retired legacy v1 schemas and shims. `deploy/03-hub-bootstrap/parse_hub_project.py` fails closed on `.factory/hub-project.yaml` with explicit migration guidance to `.factory/factory.yaml`.
   - Streamline `/grill-me` (`core-gcp-fde/data/grill-questions.yaml`) to a 2-block, 8-question interview, default `roster.preset` to `lean` (`5` roles: `coordinator`, `developer`, `code-reviewer`, `security-auditor`, `test-engineer`), require Blueprint Summary confirmation (`confirmed_by`), and enforce `AGENTS.md <= 6 KB`.
3. **Separate `1 Hub -> N Factories` into Phase A (`platform-init`) and Phase B (`apply`):**
   - Operators run `bootstrap-hub-project.sh platform-init` once per Hub to lock Hub-global IAM, limits, lifecycle experiments, and `server.hub.soft_delete_retention 168h` (`docs/PLATFORM_HUB_SETUP.md`).
   - Each factory runs `bootstrap-hub-project.sh apply` with `existing_hub: true` matching strictly by exact `.slug`, filtering templates by `roster.disabled_roles`, omitting Sandbox SAs when `deploy_target` is `none`, and isolating monorepo subprojects under `.factory/<prefix>/factory.yaml` with non-colliding harness configs and schedules (`daily-kaizen-<coordinator>`).
   - Stage 03 `apply` omits `-w` on Coordinator start, verifies idempotency fail-closed via `scion --format json list`, and starts the lead Coordinator in PO-gated standby mode only when `.factory/[<prefix>/]coordinator-bootstrap-brief.md` exists (or `--start-coordinator` is passed) unless `--no-start-coordinator` is set.
4. **Enforce unified validation and the strict 4-rule Dockerfile gate:**
   - `core-gcp-fde/scripts/factory_onboard.py validate` (`scripts/lib/onboard_validator.py`) checks schema conformance, `AGENTS.md` size, Knowledge Plane links, duplicate task IDs, orphan `REQ-NNN` refs, and the 4-rule Dockerfile linter (`scripts/lib/dockerfile_linter.py` — pinned base or `ARG BASE_IMAGE`, zero `curl|sh` or secrets, literal `USER scion`, and post-`USER scion` `verify_binaries` smoke check).
   - Stage 03 builds customer images from clean `git archive` contexts using `sandbox_builder`, verifies binaries offline under `--network=none`, wraps a metadata-only `USER root` layer (`zero RUN`) for `sciontool init` privilege drop, and pins `@sha256:` into per-factory harness configs.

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
- `scripts/lib/dockerfile_recipes.py`
- `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`
- `deploy/03-hub-bootstrap/parse_hub_project.py`
- `tests/onboarding/test_factory_yaml_and_grill.py`
- `tests/onboarding/test_brownfield_scan_and_emit.py`
- `tests/onboarding/test_knowledge_plane_and_dockerfile_lint.py`
- `tests/pack_runtimes/test_generic_pack_and_gates.py`
- `tests/stage03_bootstrap/test_bootstrap_and_reconcile.py`
