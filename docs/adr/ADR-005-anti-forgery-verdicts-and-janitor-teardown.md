# ADR-005: Anti-Forgery Verdicts, Container CI Checks, and Ephemeral / Scheduled Janitor Teardown

- **Status:** Accepted (consolidates scheduled janitor from former ADR-021)
- **Date:** 2026-11-22 (Consolidated: 2026-12-04, Amended: 2026-12-16)
- **Invariants:** [INV-07](../INVARIANTS.md#inv-07-anti-forgery-verdict-readback-commit-binding-and-ephemeral-ci-janitor)

## Context

Autonomous coding agents can edit files inside a pull request branch, including test scripts and local JSON reports.
If a CI gate trusts a branch report without independent verification, a faulty agent can bypass quality checks.
Failed runs or interrupted sessions also leak ephemeral Sandbox apps, Cloud Run services, and ReasoningEngines unless TTL teardown runs both in CI and out-of-band.

## Decision

1. **Require a PR-bound Contract 5 Verdict artifact:**
   - Every verified pull request emits `.factory/verdicts/pr-<n>.json` validated against `schemas/verdict.schema.json`.
   - Bind each Verdict to the exact `commit_sha`, `verification_level` (`live-gcp-verified`, `local-mock-verified`, or `static-only`), `evals/` tree SHA-256 integrity, and immutable GCP resource IDs (`sandbox_app_id`, `eval_run_ids`, or `reasoning_engine_id`).
2. **Verify independently in CI using air-gap-safe container checks and proportional `git_flow.ci_gate` scope:**
   - Execute `scripts/verify-verdict.py` (`scripts/lib/verdict_checker.py`) and `/opt/gcp-fde/ci_verdict_checks.py` packaged inside the lean CI runtime image under the read-only `sandbox_evaluator` SA via keyless GitHub Actions WIF.
   - Reject stale `commit_sha` values, synthetic fixture IDs, invalid verification levels, or failed live GCP API readbacks.
   - Enforce `verdict-gate` unconditionally for `packs/gecx` and `packs/adk` on `native_github` repositories (`scripts/lib/ci_gate.py`, rejecting `l1-only` and `none` in both `sandbox-direct` and `ci-only` modes). For `packs/generic`, resolve `git_flow.ci_gate` proportionally: emit `generic-verdict-gate.yml` when `test-engineer` is enabled and either `deploy_target != none` or `commands.e2e` is set, or emit hardened zero-WIF `generic-l1-ci.yml` (`l1-only`) otherwise. `INV-07` Verdict enforcement applies wherever `ci_gate` resolves to `verdict-gate`.
   - Allow initial onboarding bootstrap PRs to pass `*-verdict-gate.yml` before Stage 03 configures repository variables strictly when `vars.<PACK>_RUNTIME_IMAGE_DIGEST` is empty, `BASE_SHA^{commit}` and `PR_HEAD_SHA^{commit}` resolve locally, the base branch contains zero `factory.yaml` files under `.factory/`, and the PR adds `.factory/[<prefix>/]factory.yaml` plus the exact pack verdict-gate workflow with onboarding-only paths. Gate all downstream steps, jobs, and `always()` Janitor steps on `bootstrap != 'true'`.
   - Enforce GitHub branch protection or rulesets with `CODEOWNERS` human approval on `.github/**` and `.factory/**`. Because `pull_request` workflows execute the PR branch's copy of the workflow file, the workflow's internal edit guard depends on that repository ruleset to prevent branch-side tampering.
3. **Enforce `[CI]` naming and dual TTL Janitor teardown (CI + Scheduled Out-of-Band):**
   - Tag every ephemeral Sandbox resource with the `[CI]` display-name prefix or `factory_ci=true` label.
   - Run pack Janitor scripts (`packs/gecx/scripts/sandbox_janitor.py`, `packs/adk/scripts/sandbox_janitor.py`, `packs/generic/scripts/sandbox_janitor.py`, sharing `core-gcp-fde/scripts/janitor_common.py`) in `if: always()` CI steps under `sandbox_janitor` SA to delete only expired `[CI]` resources.
   - Provide an opt-in out-of-band hourly Scheduled Janitor (`enable_scheduled_janitor = false` in `deploy/01-landing-zone/scheduled_janitor.tf` and `deploy/02-factory-runtime/lite-vm/scheduled_janitor.tf`) running a digest-pinned `@sha256:` Cloud Run v2 Job under `sandbox_janitor` invoked directly via Sandbox Cloud Scheduler OAuth2 (`roles/run.invoker` scoped to the single Job), keeping `sandbox_janitor` excluded from Scion Hub registration and Coordinator `actAs` (`INV-04`).

## Consequences

- Coding agents cannot forge a passing live GCP evaluation verdict by editing branch files.
- Shipped `*-verdict-gate.yml` workflows remain 100% air-gap safe with zero external `workflow_call` dependencies.
- Ephemeral Sandbox resources expire cleanly even when a CI runner or developer session crashes before teardown.

## Enforcement

- `schemas/verdict.schema.json`
- `scripts/verify-verdict.py`
- `scripts/lib/verdict_checker.py`
- `core-gcp-fde/scripts/janitor_common.py`
- `core-gcp-fde/scripts/ci_verdict_checks.py`
- `packs/gecx/scripts/sandbox_janitor.py`
- `packs/adk/scripts/sandbox_janitor.py`
- `packs/generic/scripts/sandbox_janitor.py`
- `deploy/01-landing-zone/scheduled_janitor.tf`
- `deploy/02-factory-runtime/lite-vm/scheduled_janitor.tf`
- `tests/pack_runtimes/test_verdict_and_janitors.py`
- `tests/stage01_terraform/test_finops_and_scheduled_janitor.py`
