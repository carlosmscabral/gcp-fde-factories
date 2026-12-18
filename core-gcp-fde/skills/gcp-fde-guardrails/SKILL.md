---
name: gcp-fde-guardrails
description: Core Google Cloud FDE factory guardrails overriding periodic sweeps, enforcing diversity profiles, and bounding agent execution. Use when starting any factory session, spawning or routing agents, handling LIMITS_EXCEEDED, posting GitHub Issue updates, or preparing pull requests.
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

## Rule 8 — Post Structured Kickoff and Milestone Updates on Tracked Issues
- Re-read `intake.post_issue_updates` and `git_support_tier` from `.factory/[<prefix>/]factory.yaml` before posting any GitHub Issue update.
- By default on `native_github` repositories (`intake.post_issue_updates: true`), post structured, low-noise updates on the tracked GitHub Issue `#N` via `gh issue comment <N>`:
  - **Kickoff Comment on Pickup (exactly 1 comment per Issue `#N`):** Before posting a Kickoff, run `gh issue view <N> --json comments` and skip if any comment already contains `### Factory Kickoff — Issue #<N>` and `<!-- scion-factory -->`. For Depth-1 issues, the Coordinator posts the Kickoff. For Depth-3 issues, only the delegated issue owner posts the Kickoff after dispatch, while the top-level Coordinator posts only milestone (c) if `autonomy` is `supervised` and human approval is pending on `web.decisions`. Include Sizing & Owner (`Depth-1 (Small)` or `Depth-3 (Chunky/Large)` plus assigned issue owner slug), a 3-to-5 bullet Execution Plan referencing relevant repo specs or ADRs, Dispatched Team & Routing (spawned roles with routed harnesses and model tiers from `factory_onboard.py routing`, ADR-025 — on public repositories, omit internal harness names and model tiers and list roles only), and the canonical Verification Plan (`lint`, `test`, `build`, `e2e`).
  - **Bounded Milestone Comments (at most 1 comment per major transition, zero per-turn chatter):** Post only on (a) **PR Opened** (link to PR `#<M>`, brief summary, and verification status), (b) **Review / Security Verdict** (independent `APPROVE` citing the cross-vendor or cross-model reviewer, or a concise rework summary), and (c) **Blocked / Human Decision Needed** (concise blocker and pointer to the `web.decisions` prompt or explicit PO question).
- **Mandatory Anti-Echo and Label Hygiene (`INV-19`):** Include `<!-- scion-factory -->` on its own line in every bot-posted GitHub Issue or PR comment (Rule 8 templates place it on the final line) so `scripts/delta-watcher/intake_filter.py` ignores it at zero LLM tokens. Never invent non-SEP status labels (for example `status:in-progress` or `status:in-review`) and never apply `factory:ready` to Coordinator self-created tracking Issues.
- **Graceful Degradation:** Skip silently and keep updates in Scion Web Chat when `intake.post_issue_updates` is `false`, when `git_support_tier` is `best_effort`, when no tracking Issue `#N` exists (pure Q&A or status lookups), or when `gh issue comment` is denied by token scope.
- **Reference Kickoff Comment Template:**
```markdown
### Factory Kickoff — Issue #<N>

- **Sizing & Owner:** Depth-1 (Small) · `sw-coordinator`
- **Plan:**
  - <step 1>
  - <step 2>
  - <step 3>
- **Team & Routing:** `i<N>-dev` (`antigravity-vertex` / `extra-large`), `i<N>-rev-1` (`claude-vertex` / `large`)
- **Verification:** `<commands.lint>`, `<commands.test>`, `<commands.build>`

<!-- scion-factory -->
```
- source: https://cli.github.com/manual/gh_issue_comment
