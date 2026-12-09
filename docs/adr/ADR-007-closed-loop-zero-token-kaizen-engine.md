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
2. Run `core-gcp-fde/scripts/kaizen_collect.py` on a daily schedule (`daily-kaizen`, cron `0 0 * * *` `America/Sao_Paulo`, `00:00 BRT`, enabled by default). The collector gathers GitHub PR stats, `.factory/verdicts/`, Hub `/metrics`, and Scion control plane state.
3. Degrade each telemetry source independently (`ok`, `skipped`, `error`) so missing optional sources never block collection.
4. Keep runtime snapshot archives and persisted proposal state outside the Git worktree under `/scion-volumes/scratchpad/kaizen/`. The scheduled message runs read-only `git fetch --quiet origin` and passes `--standing-ref origin/HEAD` so standing checks read the default remote branch without colliding with Coordinator checkouts or `git pull`.
5. Compute a `WK-008`-safe `activity_delta` against the latest prior snapshot before spawning `kaizen-analyst`. The collector excludes Coordinator and Kaizen analyst self-activity, compares rolling 7d `model_calls` per work item, detects Hub tool-counter resets, upgrades legacy 25-PR baselines without `merged_pr_numbers`, and raises `urgent_proposal_alert` only on status transitions. With `--exit-if-idle`, idle runs exit with code `3` and skip writing history or state. Note that prior snapshot lookup filters `date < today`, so manual same-day re-triggers remain non-destructive but are not idempotent on active days.
6. Keep `daily-kaizen` on `scion schedule create-recurring --type message --wake` rather than `--type exec`. In pinned `scion v0.4.0`, `--wake` supports only `--type message` schedules, so `--type exec` cannot resume suspended Coordinators under `auto_suspend_idle: true`. Stage 03 `ensure_kaizen_schedule` reconciles the schedule message body on Day-2 `apply` so upgraded factories receive the quiet-wake flow automatically.
7. Require `kaizen-analyst` to report `activity_delta.sample_size_prs` (recent 25-PR window) and enforce a `>= 2` occurrence floor before proposing Step 3 prompt diffs. Bypass the floor only for P0 regressions (`rollback_triggered`, `invalidated_regression`, `regressed_standing`) or explicit operator directives.
8. Feed only the schema-validated snapshot into `kaizen-analyst` (`core-gcp-fde/templates/kaizen-analyst/delta.md`) to open at most one targeted pull request. Keep `kaizen-analyst` active by default under `roster.preset: lean`, support explicit opt-out via `kaizen.enabled: false` (deleting stale schedules on Day-2 `apply`), auto-migrate legacy `v0.9.0` `lean` auto-disabled entries with a warning, and fail closed when `kaizen.enabled: true` conflicts with `roster.disabled_roles`.
9. Verify proposals on every cycle via `scripts/lib/kaizen_verifier.py` and persist `implemented_pr_number`, `merge_commit_sha`, `merged_at_utc`, and status in `proposals.state.json`. Re-verify `verified_pass` and `regressed_standing` proposals carrying a repo-bounded `standing_check` (`files`, `must_contain`, `forbid_patterns`) on every cycle, even after the implementing PR ages out of the 25-PR GitHub window. Reject malformed `standing_check` shapes as `rejected` instead of emitting false `git revert` commands, and support explicit terminal closure via `reverted`, `retired`, or `superseded`.
10. Require human approval on every Kaizen pull request.

## Consequences

- Telemetry collection consumes zero LLM tokens and finishes in seconds.
- Idle days skip `kaizen-analyst` container spawns and avoid self-wake loops, paying only one minimal Coordinator check until upstream `scion schedule` supports `--wake` or native pre-condition gates on `--type exec`.
- Durable guardrails stay protected past the 25-PR GitHub window against silent deletion or anti-pattern regression while runtime snapshot files never dirty the Git worktree.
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
