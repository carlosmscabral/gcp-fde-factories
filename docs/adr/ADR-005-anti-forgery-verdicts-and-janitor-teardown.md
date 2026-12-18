# ADR-005: CI-Executed Verification Gates, Anti-Forgery Controls, and Dual Janitor Teardown

- **Status:** Accepted (consolidates scheduled janitor from former ADR-021)
- **Date:** 2026-11-22 (Consolidated: 2026-12-04, Amended: 2026-12-18)
- **Invariants:** [INV-07](../INVARIANTS.md#inv-07-anti-forgery-verdict-readback-commit-binding-and-ephemeral-ci-janitor)

## Context

Autonomous coding agents can modify files inside a pull request branch, including test code and local JSON reports.
If a CI gate trusts an agent-written JSON report without independent server-side execution or readback, a faulty agent can bypass verification.
At the same time, requiring agents to commit static `.factory/verdicts/pr-<n>.json` files on every pull request creates rebase SHA drift, blocks human contributors who do not run container scripts locally, and collides with solo-repository PATs.
Failed runs or interrupted sessions can also leave ephemeral Sandbox apps, Cloud Run services, and optional ReasoningEngines running unless TTL teardown runs both in CI and out-of-band.

## Decision

1. **Apply the Evidence Source Rule (CI Executes Verification Directly):**
   - Treat GitHub Actions CI as the authoritative execution and verification boundary for every pull request.
   - Run untrusted repository build, lint, and unit-test commands in Job 1 (`l1-ci`) with `permissions: { contents: read }` and zero cloud WIF credentials. Isolate every host-side `python3` invocation with `-I` so PR-root modules cannot shadow standard or YAML libraries.
   - Execute Job 2 independently without trusting any `$GITHUB_OUTPUT` from Job 1, re-running `detect-bootstrap` before any PR code runs. Run PR code inside Job 2 strictly inside isolated containers under the least-privilege `sandbox_evaluator` token (CI E2E or `agents-cli eval run`), never parsing untrusted YAML on the runner host.
   - Keep `*-verdict-gate.yml` triggered on `pull_request` (`opened`, `synchronize`, `reopened`, `labeled`) only so Stage 01 WIF `assertion.event_name == 'pull_request'` holds without Day-2 Terraform churn and review clicks never re-run paid L2 evaluations. On protected-path PRs, maintainers submit an `APPROVED` review on `HEAD` and re-run the failed job.
   - Default `git_flow.ci_gate: auto` across all three packs (`generic`, `adk`, and `gecx`) to lightweight zero-WIF `l1-only` CI (`<pack>-l1-ci.yml`) when no unmanaged workflows exist, preserving existing customer workflows in brownfield repositories (`INV-12`). Every pack freely permits `auto`, `l1-only`, `verdict-gate`, or `none`.
   - For `packs/generic`, `generic-l1-ci.yml` runs pinned Node or Python runtimes with `commands.install` (or lockfile and `pyproject.toml`-inferred install). Opt into `generic-verdict-gate.yml` (`l1-ci` + `verify-verdict`) explicitly to run CI-executed `commands.e2e` from `base_ref` and `always()` Janitor teardown.
   - For `packs/adk`, `adk-l1-ci.yml` runs zero-WIF Dockerfile non-root checks and optional `pytest` (skipping cleanly on early spikes without tests). Opting into `adk-verdict-gate.yml` runs zero-WIF `l1-ci` (with test-deletion refusal once tests exist on `main`) followed by `l2-adk-eval`, which executes `agents-cli eval run` against a gate-managed pinned local server (`--url` + `--app-name`) backed by a loopback GCE metadata server exposing strictly the short-lived `sandbox_evaluator` OAuth token (so `google-auth` resolves real ADC without credential files or ambient metadata leakage). When both `tests/eval/datasets/*.json` and legacy `evals/synthetic/*.evalset.json` exist, `l2-adk-eval` runs both engines so adding one native dataset cannot silence legacy suites. Early spikes without datasets skip L2 cleanly with a notice. Require explicit `thresholds` on every configured metric (`RESULT: PASS`, rejecting `RESULT: NOT GATED`, dropped inference cases, and missing configured metrics), enforce `AGENTS_CLI_DISABLE_OVERRIDES=1`, protect modifications under `tests/eval/` and `evals/` plus additions of config, Python metric, or `agents-cli-extension*.yaml`/`extensions/` files under SHA-bound review, extract regular non-dataset `BASE_SHA:tests/eval/` blobs into a read-only mount when unapproved, and mount a read-only runner-host default config when `BASE_SHA` lacks an eval config. Both Vertex AI Agent Engine (`ReasoningEngine`) and Gemini Enterprise (`ge_manifest.json` and `ge_export.py`) remain 100% optional.
   - For `packs/gecx`, `gecx-l1-ci.yml` runs zero-WIF JSON and symlink hygiene checks on stock runners without requiring `cxas` or WIF variables. Opting into `gecx-verdict-gate.yml` runs zero-WIF `l1-ci` followed by `l2-ces-eval`, which runs offline `cxas lint`, callback tests, PII scan, and duplicate eval-name checks (`check-eval-names`), then executes live CES deploy and evaluation directly in CI using `git show` regular blobs when eval files (`evals/goldens/` or `evals/tool_tests/`) and `vars.GECX_DEPLOYER_SA_EMAIL` exist (`wif_gecx_deployer_impersonation` in `deploy/01-landing-zone/iam_kaizen_wif.tf`, preserving `INV-04` Split-SA separation). On early CX spikes without eval files, `l2-ces-eval` completes L1 hygiene and skips live CES evaluation with a notice instead of blocking merges. Retain hardened server-side readback (`verify-verdict.py`) with an explicit warning as a Day-2 fallback when evals exist and `GECX_DEPLOYER_SA_EMAIL` is unset.
   - Treat synthetic evaluations as a strongly recommended practice via pack skills and specialist roles (`adk-eval-tester`, `gecx-eval-tester`, `test-engineer`) rather than a mandatory Day-0 merge blocker. Once eval files land on `main` under `verdict-gate`, modifying or deleting them requires SHA-bound maintainer `APPROVED` review so agents cannot downgrade an established suite.
   - Keep `.factory/verdicts/pr-<n>.json` validated against `schemas/verdict.schema.json` (binding `commit_sha`, `verdict`, `evals_tree_sha256`, `ephemeral_app_name`, `evaluation_run_ids`, and optional `ge_agent_resource`) as an optional informational audit artifact for `generic` and `adk`, never blocking merge for missing files or rebase SHA drift.
   - Record server-verified GitHub Actions pass metrics (`passed_ci_runs`, `ci_verified_prs`, `pr_ci_pass_rate`, counting strictly `SUCCESS`) in Kaizen snapshots so `scripts/lib/kaizen_verifier.py` prefers server-verified CI results over agent-written verdict JSON in its anti-reward-hacking guard.

2. **Enforce SHA-Bound Human Governance and Control-Plane Hygiene:**
   - Emit `.github/CODEOWNERS` automatically during onboarding (`scripts/lib/onboard_emitter.py`) with a placeholder team handle (`@<owner>/factory-maintainers`) protecting `.github/`, `.github/CODEOWNERS`, `.factory/`, `evals/`, and `tests/eval/` until the operator confirms a real user or organization team.
   - Replace static PR labels with SHA-bound maintainer `APPROVED` reviews (`verify-review --head-sha "$PR_HEAD_SHA"` checking `role_name` for `admin` or `maintain`, paired with native GitHub rulesets enforcing `dismiss_stale_reviews_on_push`, `require_last_push_approval`, and `require_code_owner_review`).
   - Reject `--allow-same-author-admin` unconditionally for break-glass labels (`no-verdict-approved`) and require `verify_label_provenance` to verify an independent `APPROVED` review matching `head_sha` whenever `head_sha` is supplied for multi-maintainer repositories. Solo-PAT `VERDICT_ALLOW_SELF_LABEL=true` remains an advisory non-SHA-bound escape hatch that `fde-factory doctor` warns on until the Hub migrates to a GitHub App.
   - Audit GitHub App `permissions.workflows` via App JWT (`GITHUB_APP_ID` + `GITHUB_APP_PRIVATE_KEY_PATH` or `GITHUB_APP_JWT`), PAT `X-OAuth-Scopes` (`workflow`), local and GitHub API `CODEOWNERS` errors, `VERDICT_ALLOW_SELF_LABEL` opt-in, Day-2 required-check deltas, and SHA-bound ruleset settings via `fde-factory doctor` (`scripts/lib/doctor_github.py`), emitting explicit warnings when live tokens are absent.
   - Bind ephemeral `[CI]` resource names and server-side readbacks (`scripts/lib/verdict_checker.py` and `core-gcp-fde/scripts/janitor_common.py`) to the full 40-character `commit_sha` rather than 7-character prefixes, verify all CES evaluation runs under an ephemeral app rather than a claimed subset, and derive `NON_RUNTIME` path exclusions in `packs/adk` from anchored top-level `.gcloudignore` and `Dockerfile` packaging boundaries (gating `docs/` and `skills/` on `BASE_SHA:.gcloudignore`).
   - Allow initial onboarding bootstrap PRs to pass `*-verdict-gate.yml` before Stage 03 configures repository variables strictly when `vars.<PACK>_RUNTIME_IMAGE_DIGEST` is empty, `BASE_SHA^{commit}` and `PR_HEAD_SHA^{commit}` resolve locally, the base branch contains zero `factory.yaml` files under `.factory/`, and the PR adds `.factory/[<prefix>/]factory.yaml` plus the exact pack gate workflow with onboarding-only paths (including `.github/CODEOWNERS`).

3. **Enforce `[CI]` Naming and Dual TTL Janitor Teardown (CI + Scheduled Out-of-Band Default ON):**
   - Tag every ephemeral Sandbox resource with the `[CI] PR-<n>-<commit_sha>` display-name prefix or `factory_ci=true` label.
   - Run pack Janitor scripts (`packs/gecx/scripts/sandbox_janitor.py`, `packs/adk/scripts/sandbox_janitor.py`, `packs/generic/scripts/sandbox_janitor.py`, sharing `core-gcp-fde/scripts/janitor_common.py`) in `if: always()` CI steps under `sandbox_janitor` SA to delete PR-bound and expired `[CI]` resources.
   - Enable the out-of-band hourly Scheduled Janitor by default whenever a Sandbox project is provisioned (`enable_scheduled_janitor = true` in `deploy/01-landing-zone/variables.tf` and `scripts/lib/prereqs_generator.py`, auto-enabled in `deploy/02-factory-runtime/lite-vm/variables.tf` whenever `sandbox_project_id` is non-empty, opt-out via `false`), running a digest-pinned `@sha256:` Cloud Run v2 Job under `sandbox_janitor` invoked directly via Sandbox Cloud Scheduler OAuth2 (`roles/run.invoker` scoped to the single Job), keeping `sandbox_janitor` excluded from Scion Hub registration and Coordinator `actAs` (`INV-04`).

## Consequences

- Agents and human contributors merge standard pull requests without manual label ceremony or static verdict JSON commits.
- Untrusted PR build and unit-test code executes in Job 1 with zero cloud credentials, while cloud WIF jobs execute independently.
- ADK factories can deploy to Cloud Run, GKE, custom targets, `none`, or optional Agent Engine without requiring Gemini Enterprise licenses or `ge_manifest.json`.
- Ephemeral Sandbox resources expire automatically via both CI `if: always()` teardown and the default-on hourly Scheduled Janitor.

## Enforcement

- `schemas/verdict.schema.json`
- `scripts/verify-verdict.py`
- `scripts/lib/verdict_checker.py`
- `scripts/lib/ci_gate.py`
- `scripts/lib/doctor_github.py`
- `core-gcp-fde/scripts/janitor_common.py`
- `core-gcp-fde/scripts/ci_verdict_checks.py`
- `packs/gecx/scripts/sandbox_janitor.py`
- `packs/adk/scripts/sandbox_janitor.py`
- `packs/generic/scripts/sandbox_janitor.py`
- `deploy/01-landing-zone/iam_kaizen_wif.tf`
- `deploy/01-landing-zone/scheduled_janitor.tf`
- `deploy/02-factory-runtime/lite-vm/scheduled_janitor.tf`
- `tests/pack_runtimes/test_verdict_and_janitors.py`
- `tests/onboarding/test_ci_gate_and_bootstrap_guard.py`
- `tests/stage01_terraform/test_finops_and_scheduled_janitor.py`
