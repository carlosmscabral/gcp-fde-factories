# ADR-019: Wave 2 Unified `factory.yaml`, Lean Onboarding, and `1 Hub -> N Factories`

- **Status:** Accepted
- **Date:** 2026-11-28
- **Invariants:** [INV-12](../INVARIANTS.md#inv-12-non-destructive-brownfield-onboarding-and-strict-day-0-validators), [INV-17](../INVARIANTS.md#inv-17-generic-pack-knowledge-plane-and-safe-coordinator-bootstrap)
- **Amends:** [ADR-008](ADR-008-adopt-first-brownfield-onboarding.md), [ADR-016](ADR-016-structured-onboarding-knowledge-plane-and-generic-pack.md)

## Context

In `v0.6.0` (`contrafile`), each onboarded repository required two overlapping YAML files (`.factory/factory-profile.yaml` and `.factory/hub-project.yaml`), a 6-pillar interview bank, empty Day-0 Knowledge Plane placeholders, and 15 default roles.
Hosting multiple repositories or monorepo subprojects on one shared Scion Hub also risked overwriting Hub-global governance settings during per-factory `apply` runs.
Operators needed a lean 80/20 onboarding flow with a strict separation between one-time Hub setup and repeatable per-factory onboarding.

## Decision

1. **Separate `1 Hub -> N Factories` into Phase A (`platform-init`) and Phase B (`apply`):**
   - Operators run `bootstrap-hub-project.sh platform-init` once per Hub to lock Hub-global IAM, limits, lifecycle experiments, `hub.admin_managed_brokers`, and GCP telemetry (`docs/PLATFORM_HUB_SETUP.md`).
   - Subsequent factories run `bootstrap-hub-project.sh apply` with `existing_hub: true` so per-factory onboarding never overwrites Hub-global defaults.
   - Monorepo subprojects isolate configs under `.factory/<prefix>/factory.yaml` with non-colliding harness configs, overlay skills, and sibling Kaizen schedules (`daily-kaizen-<coordinator>`).
2. **Consolidate Day-0 configuration into `.factory/[<prefix>/]factory.yaml`:**
   - `core-gcp-fde/scripts/factory_onboard.py scan` emits one unified `.factory/[<prefix>/]factory.yaml` validated against `schemas/factory.schema.json` (`scripts/lib/onboard_factory_v2.py`).
   - Wave 1A retired legacy v1 schemas (`factory-profile.schema.json`, `hub-project.schema.json`) and compatibility shims. `deploy/03-hub-bootstrap/parse_hub_project.py` now fails closed on `.factory/hub-project.yaml` with explicit migration guidance to `.factory/factory.yaml`.
3. **Streamline `/grill-me`, default to the lean 5-role roster, and remove Day-0 bloat:**
   - `core-gcp-fde/data/grill-questions.yaml` uses a 2-block, 8-question interview bank (`4` PO questions and `4` Engineering questions pre-filled from real CI workflows).
   - `scripts/lib/onboard_roles.py` defaults to `roster.preset: lean` (`5` roles: `coordinator`, `developer`, `code-reviewer`, `security-auditor`, `test-engineer`), with `roster.preset: full` available on Day-0 or Day-2.
   - `scripts/lib/onboard_emitter.py` emits zero empty Day-0 Knowledge Plane placeholder files, folds `wave_0` into the unified config, and enforces `AGENTS.md <= 6 KB`.
4. **Provide a single fail-closed onboarding validator (`factory_onboard.py validate`):**
   - `core-gcp-fde/scripts/factory_onboard.py validate` (backed by `scripts/lib/onboard_validator.py`) auto-discovers single or monorepo `.factory/[<prefix>/]factory.yaml` files and verifies schema, `AGENTS.md` bounds, Knowledge Plane links, and Dockerfile rules in one command.

## Consequences

- Tier-A repository scan finishes in under `2` seconds on bare system `python3` without external `jsonschema` dependencies.
- Multiple lean and full factories run concurrently on one shared Hub without colliding schedules, skills, or global defaults.
- Operators migrate legacy `v0.6.0` repositories to unified `.factory/factory.yaml` once, removing dual-schema parser maintenance.

## Enforcement

- `schemas/factory.schema.json`
- `core-gcp-fde/data/grill-questions.yaml`
- `core-gcp-fde/scripts/factory_onboard.py`
- `scripts/lib/onboard_factory_v2.py`
- `scripts/lib/onboard_roles.py`
- `scripts/lib/onboard_validator.py`
- `scripts/lib/onboard_tier_a.py`
- `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`
- `deploy/03-hub-bootstrap/parse_hub_project.py`
- `tests/onboarding/test_factory_yaml_and_grill.py`
- `tests/stage03_bootstrap/test_bootstrap_and_reconcile.py`
