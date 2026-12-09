# ADR-007: Closed-Loop Zero-Token Kaizen Engine

- **Status:** Accepted
- **Date:** 2026-11-23 (Updated: 2026-12-09)
- **Invariants:** [INV-11](../INVARIANTS.md#inv-11-zero-token-kaizen-collection-and-human-gated-prs)

## Context

Software factories degrade if recurring evaluation failures, review rework, and tool errors are not systematically fixed.
Running LLM agents continuously to scan logs wastes inference budget and produces noisy, non-deterministic pull requests.
Unmeasured factory changes can also introduce regressions without traceability.

## Decision

1. Split the recurring Kaizen loop into a deterministic zero-token collector and a single-shot analyst agent.
2. Run `core-gcp-fde/scripts/kaizen_collect.py` (backed by `scripts/lib/kaizen_collector.py`, `scripts/lib/kaizen_repo_sources.py`, and `scripts/lib/kaizen_sources.py`) on a daily schedule (`daily-kaizen`, cron `0 0 * * *` `America/Sao_Paulo`, `00:00 BRT`, enabled by default) to collect GitHub PR stats, `.factory/verdicts/`, Hub `/metrics`, and Scion control plane state.
3. Degrade gracefully per source (`sources_status` values `ok`, `skipped`, `error`) so missing optional sources never block collection.
4. Compute an additive, `WK-008`-safe `activity_delta` against the latest prior snapshot (`has_new_activity`, `new_merged_prs`, `new_agent_runs`, `new_model_calls`, `new_tool_calls`, `proposal_state_changes`, `sample_size_prs`) without relying on `summable_tokens > 0`. Support `--exit-if-idle` (exit code `3` with no repo-local history writes) so the Coordinator skips spawning `kaizen-analyst` on idle days. Require `kaizen-analyst` to report observed sample size and enforce a `>= 2` occurrence floor before proposing Step 3 prompt diffs (bypassed on P0 regressions or explicit operator directives).
5. Feed only the compact snapshot validated against `schemas/kaizen-snapshot.schema.json` into `kaizen-analyst` (`core-gcp-fde/templates/kaizen-analyst/delta.md`) to open at most one targeted pull request. Keep `kaizen-analyst` enabled and synced by default even under `roster.preset: lean` (ephemeral scheduled run, zero idle tokens), allow explicit customer opt-out via `kaizen.enabled: false` (which removes stale `daily-kaizen` schedules on Day-2 `apply`), auto-migrate legacy v0.9.0 `lean` auto-disabled entries with a warning, and fail closed in `validate` and Stage 03 if `kaizen.enabled: true` conflicts with an explicit `kaizen-analyst` disable in `roster.disabled_roles`.
6. Verify prior Kaizen proposals on every daily cycle via `scripts/lib/kaizen_verifier.py` (`verified_pass`, `rollback_triggered`, `invalidated_regression`, `regressed_standing`, `retired`, `superseded`) validated against `schemas/kaizen-proposal.schema.json`. Re-verify `verified_pass` proposals carrying an optional repo-bounded `standing_check` (`files`, `must_contain`, `forbid_patterns`) on every cycle to catch silent guardrail regressions at zero tokens.
7. Require human approval on every Kaizen pull request.

## Consequences

- Telemetry collection consumes zero LLM tokens and finishes in seconds.
- Idle days skip `kaizen-analyst` container spawns while preserving one minimal Coordinator wake until upstream `scion schedule` supports native pre-condition gates.
- Every prompt, skill, or guardrail edit produces measurable feedback in the following daily run, and durable guardrails stay protected against silent deletion or anti-pattern regression.
- Humans retain full merge control over factory self-improvements.

## Enforcement

- `core-gcp-fde/scripts/kaizen_collect.py`
- `scripts/lib/kaizen_collector.py`
- `scripts/lib/kaizen_verifier.py`
- `deploy/03-hub-bootstrap/lib/hub_reconcile.sh`
- `schemas/kaizen-snapshot.schema.json`
- `schemas/kaizen-proposal.schema.json`
- `core-gcp-fde/templates/kaizen-analyst/delta.md`
- `core-gcp-fde/skills/gcp-kaizen-analyst/SKILL.md`
- `tests/kaizen/test_kaizen_collector_and_verifier.py`
