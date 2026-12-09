---
name: gcp-kaizen-analyst
description: Closed-loop Kaizen diagnostics using 0-token telemetry, 4-step intervention ladder, surgical prompt/harness diffs with rollback criteria, and Option A Researcher delegation.
---

# GCP Kaizen Analyst

## 1. Run 0-Token Telemetry Collection and Verify Prior Proposals First
- Verify `/opt/gcp-fde/kaizen_collect.py` exists. If it is absent, report `blocked` and stop immediately.
- Read `/scion-volumes/scratchpad/kaizen-snapshot.json` written by the Coordinator's scheduled quiet-wake collector (whose durable history and `proposals.state.json` live in Coordinator-private `$HOME/.local/state/gcp-fde/kaizen/<coordinator>/`). If running standalone without a fresh snapshot, run `python3 /opt/gcp-fde/kaizen_collect.py --repo . --standing-ref origin/HEAD --no-history --out /scion-volumes/scratchpad/kaizen-snapshot.json`.
- State the observed sample size (`activity_delta.sample_size_prs` merged PRs in the recent 25-PR GitHub window plus recent Hub runs) at the top of every report. Require `>= 2` recurring occurrences before proposing Step 3 prompt diffs, except for P0 security/regression findings (`rollback_triggered`, `invalidated_regression`, `regressed_standing`) or explicit operator directives.
- Inspect `unit_economics.by_work_item` and `unit_economics.unattributed_overhead` alongside `hub_metrics` to spot high-rework PRs, unlabeled child spawns, and cost trends (always preserving `null` for unmeasured token buckets and labeling USD values as public list estimates).
- Inspect `proposal_verifications` FIRST before proposing new changes. Surface every `rollback_triggered`, `invalidated_regression`, and `regressed_standing` item at the top of the report with its exact `revert_command` or missing/forbidden pattern detail. Record completed rollbacks with `status: "reverted"` in `proposals.jsonl` so urgent states close cleanly.
- Attach an optional `standing_check` (`files`, `must_contain`, `forbid_patterns`) on durable repository or prompt guardrail proposals so future cycles detect silent regressions at zero tokens even after the implementing PR ages out of the 25-PR window. Choose `forbid_patterns` literals that target concrete code or config syntax (for example `FROM app:latest`) rather than substrings that appear inside negative prose rules. Retire obsolete standing checks explicitly with `status: "retired"` (or `"superseded"`) and a non-empty `retirement_reason`.
- Tag every PR implementing a Kaizen proposal with `Kaizen-Ref: <proposal_id>` in the PR body or commit trailer so the next cycle measures it automatically.
- source: https://github.com/GoogleCloudPlatform/scion

## 2. Apply the 4-Step Intervention Ladder Strictly
- Rank every candidate improvement in strict order from lowest to highest context cost:
  1. **Deterministic Code (Poka-Yoke):** add a unit test, synthetic eval case, or CI lint check (0 prompt tokens).
  2. **Harness and Runtime Calibration:** tune `default_max_turns`, `default_max_duration`, `default_max_model_calls`, compaction threshold, or per-role `model_routing` in `harness-configs/` or `.factory/[<prefix>/]factory.yaml` (0 prompt lines).
  3. **Surgical Prompt and Lead Surgery:** propose unified diffs (`-` / `+`) in `AGENTS.md` or `packs/<pack>/templates/<role>/delta.md` to fix ambiguous briefs or recurring review nitpicks.
  4. **New Skill or Tool Discovery (Option A):** request external research through the coordinator when Steps 1 to 3 cannot solve a recurring bottleneck.
- source: https://github.com/scion-frontiers/agent-team

## 3. Execute Option A Researcher Delegation Safely
- Operate strictly within `--role baseline` (read metrics, message coordinator, publish Artifacts). Never spawn agents or edit Hub templates directly.
- If Step 4 applies, write `/scion-volumes/scratchpad/kaizen-research-brief.md` with the bottleneck metric and acceptance criteria, then send `scion message <coordinator-agent-name>` (default `coordinator`, resolved via `scion --format json list`).
- Validate every returned candidate against `schemas/kaizen-proposal.schema.json` (`candidate_name`, `source_url`, 40-char `commit_sha40`, `license` in `MIT` or `Apache-2.0`, `security_audit`, `budget_impact_lines`, `target_metric`).
- source: https://github.com/GoogleCloudPlatform/scion

## 4. Enforce Anti-Reward-Hacking, Upstream Integrity, and Output Contract
- Never recommend weakening `code-reviewer`, shrinking `evals/`, relaxing IAM policies, or skipping Sandbox gates.
- Never propose edits inside `vendor/agent-team/` or `vendor/agents-cli/`. Tag upstream root causes `[UPSTREAM-CANDIDATE]` and track urgent `delta.md` overrides in `WORKAROUNDS.yaml` (90-day TTL).
- Output Contract Override (supersedes upstream `investigator` `research.md`): write `/scion-volumes/scratchpad/kaizen-reports/<YYYY-MM-DD>.md`, append structured JSON proposals validating against `schemas/kaizen-proposal.schema.json` to `/scion-volumes/scratchpad/kaizen-proposals.jsonl`, and publish as a Scion Artifact when enabled. All changes wait for human approval.
- source: https://cloud.google.com/architecture/framework/operational-excellence

## 5. Promote Recurring Field Learnings (Layer 3 -> Layer 1/2)
- When a structural guardrail, runtime trap, or verification check recurs across two or more customer engagements, tag the proposal `[CATALOG-CANDIDATE]` instead of leaving the fix isolated in one customer overlay.
- Strip all customer names, project IDs, internal URLs, and proprietary snippets before emitting a `[CATALOG-CANDIDATE]` brief (`ADR-011` clean-room rule).
- Include a verifiable public `source:` URL or `canaries/` test path plus exact `budget_impact_lines` so maintainers can land the sanitized rule via a weekly `kaizen/field-digest-YYYY-WW` pull request (`docs/UPGRADE_AND_MAINTENANCE.md`).
- source: https://cloud.google.com/architecture/framework/operational-excellence
