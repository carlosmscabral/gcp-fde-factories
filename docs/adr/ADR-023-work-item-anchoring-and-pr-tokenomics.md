# ADR-023: Mandatory Work-Item Anchoring and Upstream-First Per-PR Tokenomics

- **Status:** Accepted
- **Date:** 2026-12-03
- **Invariants:** [INV-11](../INVARIANTS.md#inv-11-zero-token-kaizen-collection-and-human-gated-prs), [INV-19](../INVARIANTS.md#inv-19-external-delta-watcher-least-privilege-and-anti-echo), [INV-21](../INVARIANTS.md#inv-21-upstream-first-finops-tokenomics-and-scheduled-out-of-band-janitor), [INV-22](../INVARIANTS.md#inv-22-work-item-anchoring-deterministic-agent-labels-and-per-pr-unit-economics)
- **Amends:** [ADR-005](ADR-005-anti-forgery-verdicts-and-janitor-teardown.md), [ADR-007](ADR-007-closed-loop-zero-token-kaizen-engine.md), [ADR-021](ADR-021-upstream-first-tokenomics-and-scheduled-janitor.md)

## Context

`gcp-fde-factories` enforces a human-reviewed Pull Request and a PR-bound Contract 5 Verdict (`schemas/verdict.schema.json`) on output.
However, Coordinators woken through Scion Web Chat or local `wave_1` queues can spawn implementation agents without creating or citing a tracking work item first.
In addition, spawned child agents carry monorepo prefixes only and do not attach structured work-item labels.
As a result, `scripts/lib/kaizen_usage.py` aggregates native Scion Track 1 telemetry (`scion usage --by model --json`) at project and model scope only.
Operators lack deterministic per-Issue and per-PR unit economics across build, review, rework, verification, and coordinator standby overhead.

Under the Upstream-First Design Gate, we inspected pinned Scion `v0.4.0-preview.5` (`ff5fe2d0`):

1. **Reusable native primitives:**
   - `scion start --label <k=v>` attaches immutable ASCII key-value metadata (up to 16 labels, 63 characters each).
   - `scion --format json list --deleted --count <N>` retains `id`, `slug`, `name`, `template`, and `labels` for soft-deleted ephemeral workers.
   - `scion usage --since <window> --by agent,model --limit <N> --json --project <id>` returns canonical nullable Track 1 token buckets (`input`, `output`, `cache_read`, `cache_write`, `cache_write_1h`, `reasoning`, `summable_tokens`, `calls`, `error_calls`) and `measurement_status`.
2. **Documented upstream gaps (`v0.4.0-preview.5`):**
   - `scion usage --by` supports `model`, `harness`, `agent`, `user`, `project`, `day`, and `hour` only. It provides no `--label` filter or `--by label` grouping yet.
   - `scion usage` reports canonical token buckets only and omits USD cost estimates.

## Decision

1. **Enforce mandatory work-item anchoring across all intake paths:**
   - `core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md` (Rule 7) and all `coordinator` and `eng-manager` pack deltas (`packs/generic/`, `packs/adk/`, `packs/gecx/`) require a work-item ID before dispatching `developer`, `architect`, `test-engineer`, `deployer`, or `eval-tester` for code work.
   - External Delta Watcher dispatches anchor to `issue-<N>`.
   - Scion Web Chat code tasks on repositories with GitHub Issues enabled must create or cite a tracking Issue `#N` first, never applying `factory:ready` to Coordinator self-created Issues so External Delta Watcher does not double-dispatch.
   - Repositories without an issue tracker or where `gh issue create` is denied must use a deterministic `wave-<W>-<K>` or `pr-<M>` anchor.
   - Every pull request linked to a tracking Issue must include `Closes #<N>` in the PR body.
   - Pure Q&A, status checks, and one-turn read-only lookups answered directly in chat do not require an Issue.
2. **Mandate deterministic labels and task-scoped slugs on `scion start`:**
   - Coordinators and Engineering Managers must pass `--label work_item=<id>` and `--label work_phase=<build|review|rework|security|qa|eval|deploy>` on every child `scion start`, plus `--label pr_number=<M>` when a PR number is already known.
   - Child agent names should use deterministic task-scoped slugs such as `[<agent_prefix>-]i<N>-dev`, `i<N>-rev-1`, `i<N>-rework-1`, and `i<N>-eval`.
   - For post-review rework rounds where isolated rework cost attribution is required, Coordinators should spawn a fresh `i<N>-rework-<k>` worker (`--label work_phase=rework`) because Scion `v0.4.0-preview.5` sets labels at spawn time.
   - `canaries/scion/check_cli_contract.py` locks `--label` on `start`, `--deleted`, `--label`, `--count`, `--sort`, and `--reverse` on `list`, and `--limit` on `usage`.
3. **Collect zero-token per-PR unit economics via deterministic `agent_id` join:**
   - `scripts/lib/kaizen_usage.py` queries both `scion usage --by model --json` (preserving `hub_metrics.tokenomics_usage`) and `scion usage --by agent,model --limit 500 --json` alongside `scion --format json list --deleted --count 500 --sort created --reverse`.
   - `scripts/lib/kaizen_unit_economics.py` and `scripts/lib/kaizen_unit_accumulator.py` join usage rows to agent labels strictly by `agent_id` (falling back to `slug` or `name` match only when `agent_id` carries a slug) with zero regex scraping of raw transcripts.
   - `work_item` labels must match canonical `^(?:issue|pr)-[1-9]\d{0,9}$|^wave-\d{1,4}-[a-z0-9]{1,16}$` after lowercasing. Invalid labels route to `unattributed_overhead` with an explicit note.
   - The aggregator maps phases into `build_tokens`, `review_tokens`, `rework_tokens`, and `eval_deploy_tokens` (`security`, `qa`, `eval`, `deploy`), routes unlabeled agents such as standby Coordinators into `unattributed_overhead`, and cross-links open and merged PRs via `gh pr view` and `gh pr list` (`closingIssuesReferences`, `body`, `headRefName`) plus `pr_number` labels.
   - Nullable Track 1 semantics stay strict: unmeasured or partially unmeasured rows degrade `measurement_status` to `partial` or `calls_only` (`tokens_complete: false`), withhold `rework_ratio` on partial totals, and follow Scion's upstream normalization (`pkg/telemetrycontract/usage_event.go` uncached `input`, plus `pkg/hub/handlers_usage_read.go` treating `reasoning` and `cache_write_1h` as subsets of `output` and `cache_write`).
   - Estimated USD cost uses a configurable public Vertex AI list-price rate card (`core-gcp-fde/data/model-pricing.yaml`) containing verified public GA list prices only, matched by exact ID, explicit alias, or version/date suffix only (never SKU siblings like `-lite`), stamped with `pricing_basis: "public_list_estimate_not_invoice"`, and returning `null` whenever tokens are unmeasured or a model is absent from the rate card.
4. **Integrate schemas, PR summaries, and Phase 2 benchmarks without breaking backward compatibility:**
   - `schemas/kaizen-snapshot.schema.json` adds an optional top-level `unit_economics` object with `by_work_item[]` and `unattributed_overhead`.
   - `schemas/verdict.schema.json` adds optional informational `issue_number` and `tokenomics_summary` fields. All three pack gates validate these optional fields independently before merging them into a Verdict, dropping invalid telemetry with a warning so telemetry never blocks a passing Verdict.
   - `core-gcp-fde/scripts/pr_unit_economics.py` validates snapshot inputs, supports `--since auto` and open PRs, writes atomically without following symlinks, renders Markdown-escaped PR Unit Economics tables carrying `<!-- scion-factory -->` (`INV-19`), and exports `--out-quality-metrics` for `schemas/qualification-run.schema.json`.

## Consequences

- Daily Kaizen (`00:00 BRT`) tracks per-Issue and per-PR token spend, model calls, review rounds, rework ratios, and unattributed coordinator overhead at zero LLM cost.
- Unlabeled spawns, missing agent metadata, window-clipped agents, and truncated queries surface honestly via `partial` status and `source_notes` instead of silently reporting `measured`.
- Inline `scion message --wake` follow-ups sent to an existing `build` agent (or `scion reincarnate` generations sharing one `agent_id`) inherit that agent's spawn-time `work_phase=build` label until a separate `work_phase=rework` agent is spawned or upstream Scion adds per-phase usage tagging.
- When upstream Scion adds native `--by label` support, `scripts/lib/kaizen_usage.py` can switch to server-side label grouping without changing `schemas/kaizen-snapshot.schema.json` or agent labels.
- Existing snapshots, Verdicts, and Hubs running with `tokenomics.usage_ledger` disabled continue to validate cleanly with `unit_economics: null`.

## Live Qualification (`Q-2026-12-03-02`)

Live qualification on `scion v0.4.0-preview.5` confirmed three operational invariants that this ADR locks into code and Stage 03 bootstrap:

1. **Soft-delete retention (`Q02-F2`):** Fresh Hubs leave `server.hub.soft_delete_retention` unset, which hard-deletes worker rows on `scion delete`. Stage 03 `platform-init` sets `server.hub.soft_delete_retention 168h` so `scion list --deleted` retains `labels` and `deletedAt` across the 7-day Kaizen window.
2. **Explicit worker role floor (`Q02-F3`):** Non-orchestrator child spawns must pass `--role baseline` alongside `--label work_item=` and `--label work_phase=` because `default_agent_role` is read-only on the server-config API. Baseline agents can query `scion usage` and `scion list --deleted` while receiving HTTP 403 on `project:agent:create`.
3. **Honest `calls_only` degradation (`C2`, `Q02-F4`):** On `scion-antigravity` (`agy 1.5.20`), upstream `sciontool` degrades to `measurement_status: "calls_only"` with `null` token counts. The collector preserves `null` tokens and `null` USD while attributing `calls`, computes `review_rounds` as `max(github_reviews, review_phase_agents)` for PAT self-PR comment flows, and locks sanitized live wire fixtures under `canaries/scion/fixtures/`.

## Enforcement

- `core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md`
- `core-gcp-fde/data/model-pricing.yaml`
- `core-gcp-fde/scripts/kaizen_collect.py`
- `core-gcp-fde/scripts/pr_unit_economics.py`
- `deploy/03-hub-bootstrap/lib/hub_reconcile.sh`
- `scripts/lib/kaizen_pricing.py`
- `scripts/lib/kaizen_usage.py`
- `scripts/lib/kaizen_unit_accumulator.py`
- `scripts/lib/kaizen_unit_economics.py`
- `scripts/lib/kaizen_unit_economics_format.py`
- `scripts/lib/kaizen_collector.py`
- `scripts/lib/kaizen_repo_sources.py`
- `scripts/lib/kaizen_sources.py`
- `schemas/kaizen-snapshot.schema.json`
- `schemas/verdict.schema.json`
- `canaries/scion/check_cli_contract.py`
- `canaries/scion/fixtures/usage_by_agent_model_v0.4.0-preview.5.json`
- `canaries/scion/fixtures/list_deleted_v0.4.0-preview.5.json`
- `tests/kaizen/test_kaizen_unit_economics.py`
- `tests/pack_runtimes/test_verdict_and_janitors.py`
- `tests/stage03_bootstrap/test_bootstrap_and_reconcile.py`
