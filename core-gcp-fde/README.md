# `core-gcp-fde` — Shared FDE Factory Core (Layer 1)

Layer 1 holds every reusable capability shared across all domain packs (`packs/gecx`, `packs/adk`, `packs/generic`, and future packs): **Vertex AI-first harness configs**, **5 core skills**, **base container image (`/opt/gcp-fde/`)**, **closed-loop Kaizen (`daily-kaizen` 00:00 BRT)**, and **Wave 2 lean 80/20 Brownfield onboarding**.

---

## 1. Layer 1 Component Map

```mermaid
flowchart TB
    subgraph IMG["Base Container Image (images/base.Dockerfile)"]
        OPT["/opt/gcp-fde/<br/>kaizen_collect.py • pr_unit_economics.py • factory_onboard.py<br/>verify-verdict.py • ci_verdict_checks.py • data/model-pricing.yaml • schemas/ • WORKAROUNDS.yaml"]
    end

    subgraph HC["Vertex AI Harness Configs (harness-configs/)"]
        AG["antigravity-vertex.yaml<br/>auth: vertex-ai • default: extra-large<br/>GOOGLE_CLOUD_LOCATION=global"]
        CL["claude-vertex.yaml<br/>CLAUDE_CODE_USE_VERTEX=1 • default: large<br/>CLOUD_ML_REGION=global (manual opt-in)"]
    end

    subgraph SKILLS["5 Core Skills (skills/)"]
        S1["gcp-fde-guardrails<br/>(Wake, Diversity, IAM, FinOps)"]
        S2["gcp-sandbox-contract<br/>(6-level Verdict, Anti-Forgery, Zero-PII)"]
        S3["gcp-kaizen-light<br/>(2nd-occurrence Poka-Yoke)"]
        S4["gcp-kaizen-analyst<br/>(4-Step Ladder, Option A, [CATALOG-CANDIDATE])"]
        S5["factory-onboard<br/>(2-Block / 8-Q /grill-me, Blueprint Summary, --expect-sha)"]
    end

    subgraph TPL["Core Template Deltas (templates/)"]
        TD["9 role deltas (coordinator, code-reviewer,<br/>developer, architect, eng-manager, test-engineer,<br/>investigator, security-auditor, kaizen-analyst)"]
    end

    OPT --> S4
    OPT --> S5
    AG --> S1
    CL --> S1
    TD --> S4
```

---

## 2. Closed-Loop Kaizen State Machine (`kaizen_collect.py` + `kaizen_verifier.py`)

`bootstrap-hub-project.sh apply` schedules `daily-kaizen` (`0 0 * * * America/Sao_Paulo`, daily 00:00 BRT) automatically on every project unless `kaizen.enabled: false` is set, and reconciles message upgrades on Day-2 `apply`. Every cycle runs read-only `git fetch --quiet origin` followed by `kaizen_collect.py --standing-ref origin/HEAD --history-dir "$HOME/.local/state/gcp-fde/kaizen/<coordinator>/snapshots" --exit-if-idle` (0 tokens) to compute a `WK-008`-safe, self-wake-free `activity_delta` against the latest schema-validated prior snapshot (exiting `3` to skip spawning `kaizen-analyst` on idle days unless an unproposed explicit `kaizen:` operator directive is present). It also collects fail-closed, sanitized `operator_feedback` from native `scion conversation` (with per-conversation cursors, oldest-scanned-first / DM-tie-break ordering, and 3-failure quarantine) and Coordinator-scoped `scion decisions list --decided` (`scripts/lib/kaizen_feedback.py`), advancing cursors, `acked_directive_ids`, and Coordinator-private `deferred_directives` only via `kaizen_collect.py --ack-feedback --run-id <run_id>` after `kaizen-analyst` succeeds (persisting private history and `proposals.state.json` first under an exclusive `flock` without following symlinks, then writing a per-run `<stem>.<file_id><suffix>` snapshot with mode `0644` and printing `KAIZEN SNAPSHOT READY: <path> (sha256=<hex>[, run_id=<id>])`). Active runs persist dated snapshots and durable `proposals.state.json` inside Coordinator-private storage (isolated from workers, sibling monorepo factories, and Git worktrees), while idle runs (`exit 3`) still persist clean, untruncated 7-day cursor advancements without overwriting pending directives or spawning `kaizen-analyst` (and `exit 4` signals a retry-once lock/state conflict). Active runs also evaluate merged `Kaizen-Ref: KZ-YYYY-MM-DD-NN` proposals (including behavioral `standing_invariant` proposals), and re-verify `verified_pass` proposals carrying `standing_check` (`must_contain` / `forbid_patterns`) even after the implementing PR ages out of the 25-PR window.

```mermaid
stateDiagram-v2
    [*] --> proposed: Analyst appends proposal JSONL
    proposed --> implemented: Collector matches Kaizen-Ref in PR title, body, or commits
    implemented --> measuring: Post-merge PRs < window_merged_prs
    measuring --> measuring: Collect more post-merge PRs
    measuring --> invalidated_regression: live_gcp_verified_rate dropped > 0.05 (min 2 verdicts)
    measuring --> verified_pass: Metric satisfies rollback operator & target
    measuring --> rollback_triggered: Metric violates rollback threshold
    verified_pass --> regressed_standing: Standing check fails (missing rule or forbidden pattern)
    regressed_standing --> verified_pass: Human restores standing invariant
    verified_pass --> retired: Operator retires obsolete standing check with reason
    rollback_triggered --> reverted: Operator runs git revert and records reverted
    invalidated_regression --> reverted: Operator runs git revert and records reverted
    reverted --> [*]: Rollback closed cleanly
    retired --> [*]: Standing check archived cleanly
```

---

## 3. Zero-Overwrite Brownfield Onboarding (`factory_onboard.py`)

1. **`scan` (0 tokens):** inspects manifests, linters, tests, Git Flow, CI workflows, existing AI coding files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.cursorrules`, Copilot), and diffs detected binaries against `packs/<pack>/toolchain-manifest.json` (separating installable recipes from unsupported binaries).
2. **`summary` & `emit` (PO Sign-Off + Atomic Layer 3):** run `factory_onboard.py summary --profile "$DRAFT" --repo <dir>` to render the Factory Blueprint Summary and `Draft SHA-256`, preview unified diffs with `emit --dry-run` (human colored diff on TTY, pass `--json` for machine output), and enforce checksum integrity on write with `emit --expect-sha "$SIGNED_SHA" --pr` to materialize `.factory/[<prefix>/]factory.yaml` (validated against `schemas/factory.schema.json`), surgical `<= 2 KB` `AGENTS.md` factory block + `CLAUDE.md` `@AGENTS.md` bridge, `skills/<slug>-repo-conventions/SKILL.md`, optional `sdd.mode: lite` PR-body gate (`.github/workflows/factory-sdd-gate.yml`, omitted from `factory.yaml` when `none`), and conditional `.factory/Dockerfile.customer`.
3. **`validate` (Unified Fail-Closed Gate):** single `factory_onboard.py validate --repo <dir> [--config .factory/<prefix>/factory.yaml]` checking schema, human `confirmed_by`, `AGENTS.md <= 6 KB`, links, skill collisions, strict 4-rule Dockerfile lint, and the cross-model model-family gate (`ADR-025`).
4. **`routing` (Gated Spawn Resolver):** `factory_onboard.py routing --repo <dir> --role <role>` (or `--config <path>` alone) prints the exact `harness`, `model`, `thinking_level`, resolved model ID, and model family for enabled roster roles (failing closed with exit `1` if an explicitly queried role is disabled in the roster). Coordinators and eng-managers call it before every `scion start`. If a reviewer shares the author model family, the command exits `1` and the coordinator spawns nothing (`INV-24`).
5. **`sync-github` (Optional Non-Destructive Label Sync):** `factory_onboard.py sync-github --repo <dir> [--config <path>] [--repo-slug owner/repo] [--apply]` previews (default dry-run) or creates missing labels from `core-gcp-fde/data/github-labels.yaml` plus configured `intake` labels (`release_label`, `hold_label`, `scope_label` when `intake.enabled=true`) for factories using `git_flow.github_preset: issue-driven`. It requires a `gh` CLI supporting `api --slurp`, never passes `--force`, and skips existing `priority:critical/high/medium/low` and `epic`/`type/epic`/`kind/epic` aliases.
6. **Catalog Distillation (`[CATALOG-CANDIDATE]`):** `gcp-kaizen-analyst` flags repo-agnostic improvements with `[CATALOG-CANDIDATE]` so maintainers can promote proven patterns back into `core-gcp-fde/` or `packs/<pack>/` ([docs/UPGRADE_AND_MAINTENANCE.md](../docs/UPGRADE_AND_MAINTENANCE.md)).

---

## 4. Quick Commands

```bash
# Run 0-token Kaizen telemetry collection + closed-loop verification
KAIZEN_TOOLCHAIN_MANIFEST=packs/gecx/toolchain-manifest.json \
  .venv/bin/python core-gcp-fde/scripts/kaizen_collect.py \
  --repo packs/gecx/repo-scaffold \
  --out /tmp/kaizen-snapshot.json

# Run 0-token per-PR cost estimate (public Vertex AI list prices, Markdown comment or idempotent gh post)
.venv/bin/python core-gcp-fde/scripts/pr_unit_economics.py \
  --snapshot /tmp/kaizen-snapshot.json --repo . --post-pr-comments

# Scan any customer repository statically before Day-0 onboarding
python3 core-gcp-fde/scripts/factory_onboard.py scan \
  --repo /path/to/repo \
  --pack generic --roster-preset lean --emit-draft /tmp/factory-draft.yaml --json

# Render PO Blueprint Summary (prints Draft SHA-256 for --expect-sha) and preview diffs before opening PR
python3 core-gcp-fde/scripts/factory_onboard.py summary --profile /tmp/factory-draft.yaml --repo /path/to/repo
python3 core-gcp-fde/scripts/factory_onboard.py emit --repo /path/to/repo --profile /tmp/factory-draft.yaml --dry-run
```

---

## 5. Container-Packaged CI Verdict Checks (`ci_verdict_checks.py`)

`core-gcp-fde/scripts/ci_verdict_checks.py` ships as `/opt/gcp-fde/ci_verdict_checks.py` (`chmod 0555`) in every pack runtime image so all three pack workflows (`adk`, `gecx`, `generic`) remain 100% air-gap safe without duplicating inline Python:

- `verify-review`: confirms an independent human maintainer (`admin` or `maintain` via GitHub `role_name`) submitted an `APPROVED` review bound to the exact 40-character `head_sha` whenever a PR edits protected `.factory/factory.yaml`, `.github/workflows/`, `.github/CODEOWNERS`, or existing `evals/`.
- `verify-label`: confirms a human maintainer applied `eval-change-approved` using sanitized GitHub API calls and binds approval to `head_sha` in multi-maintainer repositories. Rejects PR authors by default and refuses `--allow-same-author-admin` unconditionally for break-glass labels (`no-verdict-approved`). Accepts `--allow-same-author-admin` only for `eval-change-approved` when explicitly enabled via `VERDICT_ALLOW_SELF_LABEL=true` in solo-maintainer PAT setups.
- `scan-pii`: blocks real email addresses, CPF, credit-card numbers, and bearer token leaks across `evals/` and optional `ge_manifest.json` while allowing RFC 2606 synthetic email domains (`example.com`, `.test`).
- `check-eval-names`: rejects duplicate evaluation display names across `evals/goldens` and `evals/tool_tests` plus hidden `app_dir/evaluations/` folders.
- `check-ai-bridge`: verifies `CLAUDE.md` and `GEMINI.md` retain the `@AGENTS.md` bridge.
- `read-deploy-target`, `read-allowed-surfaces`, and `read-e2e-flag`: parse `deploy_target`, single-line `not_verifiable_in_sandbox`, and `commands.e2e` presence safely inside offline containers from `.factory/[<prefix>/]factory.yaml`.
