---
name: gcp-fde-guardrails
description: Core Google Cloud FDE factory guardrails overriding periodic sweeps, enforcing diversity profiles, and bounding agent execution.
---

# GCP FDE Factory Guardrails

## Rule 1 — Wake Only on External Delta Events or Daily Kaizen
- Do not schedule frequent coordinator sweeps every 15 to 30 minutes.
- Wait for the external Delta Watcher (`scripts/delta-watcher`), the scheduled `daily-kaizen` message (`--wake`), or a human message to wake the coordinator.
- source: https://github.com/GoogleCloudPlatform/scion

## Rule 2 — Enforce Model Diversity at Spawn
- Before every `scion start`, run `python3 /opt/gcp-fde/factory_onboard.py routing --repo . --role <role>` and pass its `harness`, `model`, and `thinking_level` exactly. Never pick a model yourself.
- If `diversity_profile` is `cross-model`, `developer` and `code-reviewer` run on different model families. Effort variants of one model (for example `-high` and `-medium`) are one model family.
- If `diversity_profile` is `cross-vendor`, `developer` and `code-reviewer` run on different model vendors.
- If the routing command exits non-zero, spawn no reviewer, run `sciontool status blocked`, and report the error (ADR-025).
- If `diversity_profile` is `single-family`, record a mandatory human review warning in the PR description.
- source: https://github.com/scion-frontiers/agent-team

## Rule 3 — Never Auto-Merge to Main in v1
- Stop every workflow at a verified Pull Request with human approval required.
- Never invoke `gh pr merge` on protected branches in v1.
- source: https://github.com/scion-frontiers/agent-team

## Rule 4 — Enforce Least-Privilege SA Isolation
- Never spawn `developer`, `architect`, or `code-reviewer` with a Sandbox Deployer or Evaluator Service Account.
- Assign `<prefix>-deployer` (`gecx-deployer`, `adk-deployer`, or `sw-deployer`) only to the pack deployer role, and `<prefix>-evaluator` (`gecx-evaluator` or `adk-evaluator`) only to `<prefix>-eval-tester`.
- Never register DEV, HML, or PRD Service Accounts in the Scion Hub.
- source: https://cloud.google.com/iam/docs/best-practices-service-accounts

## Rule 5 — Respect Hard FinOps Token Budgets
- If native Scion project token budgets (`limits.token_budgets`) pause or suspend runs (`LIMITS_EXCEEDED`), halt retries immediately and escalate to the customer operator.
- source: https://github.com/GoogleCloudPlatform/scion

## Rule 6 — Read Root `AGENTS.md` and Protect Container Trust Boundaries
- Read root `AGENTS.md` and `.factory/` before editing code, even when running Claude Code with `--setting-sources user`.
- Do not enable unvetted workspace hooks or project `.mcp.json` servers inside agent containers.
- If a repository tracks files with Git LFS, run `git lfs push origin <branch>` before `git push` because `core.hooksPath` is neutralized at `/dev/null`.
- source: https://agents.md/

## Rule 7 — Recommended Convention: Anchor Code Tasks to a Work Item and Label Child Agents
- When per-PR cost attribution is enabled, anchor code tasks to a tracking work-item ID before dispatching `developer`, `architect`, `test-engineer`, `deployer`, or `eval-tester`:
  - If woken by External Delta Watcher (`factory:ready`), use `issue-<N>`.
  - If woken via Scion Web Chat on a repository with GitHub Issues enabled, create a concise tracking Issue first (or require the user to cite `#N`) before spawning implementation agents. Never apply `factory:ready` to Coordinator self-created tracking Issues so External Delta Watcher does not double-dispatch them.
  - If a repository has no issue tracker or `gh issue create` is denied, use a deterministic `work_id` (`wave-<W>-<K>` or `pr-<M>` once opened).
- Pure Q&A, status checks, or one-turn read-only lookups answered directly in chat do not require opening an Issue.
- Include `Closes #<N>` in every PR body when a tracking Issue exists.
- Pass `--role baseline --label work_item=<id> --label work_phase=<build|review|rework|security|qa|eval|deploy>` (plus `--label pr_number=<M>` once a PR exists) on every non-orchestrator child `scion start` (pass `--role full` only to sub-coordinators and `eng-manager`). For post-review rework rounds where rework attribution is needed, spawn a fresh `i<N>-rework-<k>` worker with `--role baseline --label work_phase=rework` instead of sending inline `scion message --wake` to the original `build` agent.
- source: canaries/scion/check_cli_contract.py
