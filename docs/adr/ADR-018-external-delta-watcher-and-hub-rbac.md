# ADR-018: External Delta Watcher and Least-Privilege Hub RBAC

- **Status:** Accepted
- **Date:** 2026-11-28 (Updated: 2026-12-16)
- **Invariants:** [INV-19](../INVARIANTS.md#inv-19-external-delta-watcher-least-privilege-and-anti-echo)

## Context

Enterprise Scion Hubs deployed inside private VPCs behind Identity-Aware Proxy (IAP) cannot receive direct public GitHub webhooks.
Polling GitHub from an LLM agent wastes inference tokens.
Exposing an ingress path from untrusted GitHub issue text to an autonomous Coordinator also introduces prompt-injection, echo-loop, token-leakage, and privilege-escalation risks.

## Decision

1. **Deploy a Portable Private Cloud Run v2 Job External Delta Watcher (`enable_delta_watcher = false` opt-in):**
   - Stage 01 (`deploy/01-landing-zone/delta_watcher.tf`) provisions a single `delta_watcher` SA serving both the Cloud Run v2 Job runtime and resource-scoped Cloud Scheduler OAuth2 `:run` invocation (`roles/iam.serviceAccountTokenCreator` + job-scoped `roles/run.invoker`), plus a dedicated GCS cursor bucket and Secret Manager GitHub token secret.
   - `deploy/modules/delta-watcher/` provides a host-agnostic Terraform module instantiated by `deploy/02-factory-runtime/lite-vm/delta_watcher.tf` and reusable on HA GKE hubs via `hub_internal_url`. It deploys one singleton Cloud Run v2 Job (`task_count = 1`, `max_retries = 0`, zero HTTP server or open port) with Direct VPC Egress (`PRIVATE_RANGES_ONLY`), a digest-pinned `@sha256:` stdlib-only container image (`scripts/delta-watcher/Dockerfile`), and Cloud Scheduler polling. At runtime `scripts/delta-watcher/watcher.py` reads the 6 mutable intake knobs (`release_label`, `hold_label`, `scope_label`, `veto_labels`, `max_concurrent_issues`, `paused`) from `HEAD:.factory/factory.yaml` via GraphQL while keeping security trust lists (`allowed_associations`, `github_graphql_url`, `cadence_cron`, `time_zone`) strictly in Terraform. `scripts/lib/onboard_validator.py`, `scripts/lib/onboard_emitter.py`, and `scripts/lib/doctor.py` fail closed when sibling factories inside one repository declare multiple `intake.enabled: true` targets, and `doctor --mode delta` warns on shared-Hub singleton contention across separate repositories.
   - Strip surrounding whitespace, reject embedded CR/LF in `GITHUB_TOKEN`, and pass error logs through `redact_secrets()` (`Q05-F2`).
2. **Restrict Hub authorization to a 2-permission custom RBAC role:**
   - `deploy/03-hub-bootstrap/bootstrap-hub-project.sh` creates the Hub-side custom RBAC role `delta-watcher-messenger` with strictly two permissions: `agent.message` and `agent.read`.
   - `deploy/03-hub-bootstrap/lib/hub_reconcile.sh` binds `delta-watcher-messenger` to a project strictly when `intake.enabled` is `true` and revokes any stale project binding via `DELETE /api/v1/admin/role-bindings/{id}` when `intake.enabled` is `false`.
   - `delta_watcher` authenticates to the Hub using its GCP Service Account OIDC bearer token and holds zero `agent.create`, `secret`, or `template` permissions. Because Scion v0.4.0 assigns the `member` system role (which grants `project.create` and `broker.create`) by default at first sign-in and rejects `PATCH /api/v1/users/{id}` with HTTP `409` while a user is `invited`, Stage 02 (`deploy/02-factory-runtime/lite-vm/`) always emits `server.auth.default_user_role` defaulting to `viewer` (in both IAP and non-IAP modes, required to be `viewer` when `enable_delta_watcher = true`) and pins `server.federation.trusted_issuers[0].allowed_emails` via `oidc_allowed_sa_emails` (auto-restricted to `delta_watcher_sa_email` when `oidc_allowed_gcp_projects` is empty, rejected without `oidc_allowed_gcp_projects` or `enable_delta_watcher`), and Stage 03 (`deploy/03-hub-bootstrap/lib/hub_reconcile.sh`) idempotently demotes active `*.gserviceaccount.com` Delta Watcher users from `member` to `viewer` fail-closed before binding and on `intake.enabled = false` opt-out (`Q10-F7`).
3. **Enforce atomic cursor locking, explicit opt-in, sanitization, and active-slot preservation:**
   - `scripts/delta-watcher/runtime_io.py` writes cursor state to GCS using `ifGenerationMatch` optimistic concurrency so overlapping ticks never emit duplicate wakes.
   - `scripts/delta-watcher/intake_filter.py` dispatches new issues only when the issue carries `factory:ready` and omits `factory:hold`, fails closed on empty `author_association`, applies NFKC normalization before stripping invisible Unicode characters and HTML comments, and suppresses any comment carrying `<!-- scion-factory -->` (including whitespace, case, NFKC, and HTML-escaped variants).
   - Coordinators and Depth-3 issue owners post one deduplicated kickoff plan comment (`gh issue view <N> --json comments` before posting, owned exclusively by the delegated issue owner on Depth-3) and bounded milestone updates on tracked GitHub Issues by default on `native_github` repositories (`intake.post_issue_updates: true`, re-read live from `.factory/[<prefix>/]factory.yaml`, `core-gcp-fde/skills/gcp-fde-guardrails/SKILL.md` Rule 8, opt-out via `false`), including `<!-- scion-factory -->` on its own line so shared human PATs never trigger echo wakeups.
   - If an operator removes `factory:ready` from an already-dispatched open issue (`H2`), `scripts/delta-watcher/github.py` preserves that active slot via `get_open_items_by_numbers` so follow-up human comments still reach the Coordinator.

## Consequences

- GitHub issues and human replies wake the Coordinator inside a private VPC at zero LLM token cost while idle.
- A compromised `delta_watcher` container cannot spawn agents, read Hub secrets, modify templates, or mutate Sandbox projects.
- Hidden HTML prompt injections, bearer token leaks, and echo loops are blocked deterministically before reaching the Coordinator inbox.
- Human comments that intentionally quote `<!-- scion-factory -->` (or its normalized spacing/HTML-escaped variants) are suppressed by design to keep anti-echo deterministic.

## Amendment (`v0.13.0`): Concurrency Ceiling `20` and Immutable `veto_labels` Floor

- **Concurrency ceiling and default:** `intake.max_concurrent_issues` accepts integers `1` through `20` with default `4` (previously `1` through `3` with default `2`). Schema, `onboard_validator.py`, `prereqs`, Stage 03 parser, and `scripts/delta-watcher/intake_models.py` share `MAX_CONCURRENT_ISSUES_CEILING = 20` and `DEFAULT_CONCURRENT_ISSUES = 4`, rejecting booleans, whole-number floats, and quoted numeric strings. In Terraform, `type = number` with `floor(x) == x` natively coerces numeric strings such as `"4"` and whole-number floats before validation. Four concurrent issues on `e2-standard-8` can start roughly `8` to `9` containers. `onboard_validator.py` emits non-blocking warnings when `max_concurrent_issues > 4` under `autonomy: supervised` or when `max_concurrent_issues >= limits.max_agents_per_project`.
- **Immutable `veto_labels` floor (`INV-19`):** `intake.veto_labels` defaults to `["type:epic", "owner:human", "epic", "type/epic", "kind/epic"]` and maps to JSON-encoded `DELTA_WATCHER_VETO_LABELS`. Both `prereqs` and Stage 03 emit the union of those 5 defaults and the repository list via the shared UTF-8 HCL formatter (`scripts/lib/io_utils.py`), so `[]` or `["spike"]` never shrinks the Terraform floor. Reducing the floor requires an explicit operator edit to `delta_watcher_veto_labels` in Stage 02 Terraform. At runtime, repository overrides from `HEAD:.factory/factory.yaml` only add labels to the floor, and an empty list or read failure never removes floor entries. Matching normalizes both sides with `normalize_veto_label_key` (NFKC, invisible-character strip, whitespace collapse, lowercase, max `64` chars) strictly for veto checks and records `skipped_reasons["vetoed_boundary_label"]`.
- **Truncated label pages fail closed:** `scripts/delta-watcher/github.py` fetches `labels(first: 100)` with `pageInfo { hasNextPage }`. If `hasNextPage` is `true` and no observed label already excludes the issue, `evaluate_tick` skips dispatch and records `skipped_reasons["truncated_labels"]`.
- **Image rebuild:** Operators must rebuild and pin the `scripts/delta-watcher/` container image to activate ceiling `20` and `DELTA_WATCHER_VETO_LABELS` in live Cloud Run Jobs.

## Amendment (`v0.13.0`): Per-Project `delta_watchers` Map and Monorepo Scope Isolation (`#92`)

- **Stage 02 `for_each` map:** `deploy/02-factory-runtime/lite-vm/` adds optional `var.delta_watchers` (`map(object(...))`, default `{}`), mutually exclusive with `enable_delta_watcher = true`. Each entry declares static lowercase key `<key>`, `tracker_repo` (no `.git`), required UUID `project_id`, required non-empty `coordinator_agent`, normalized `config_path`, optional `state_object` (default `delta-watcher/<key>/cursor.json`), and optional `scheduler_paused`. The module instantiates `${var.name_prefix}-${each.key}-delta-watcher` and validates that the Cloud Run Job name stays at most `49` characters (composite prefix `<= 35` characters, kept defensively below the `63`-character Cloud Run Job v2 API limit for execution-suffix headroom). All four `Q10-F7` expressions and preconditions in `vm.tf` use `local.any_delta_watcher_enabled = var.enable_delta_watcher || length(var.delta_watchers) > 0`.
- **Stage 01 secret preservation:** Keep `enable_delta_watcher = true` in Stage 01 so the shared SA and GCS bucket persist while Stage 02 uses `var.delta_watchers`. The singular `count` secret (`delta_watcher_tracker_token[0]`) stays intact so existing token versions never recreate. Additional secrets live in separate `for_each` resources driven by `var.delta_watcher_token_secret_ids` (`set(string)`, validated distinct and disjoint from `delta_watcher_token_secret_id`, case-insensitive).
- **Shared-SA logical isolation trade-off:** All Delta Watcher jobs in one Hub share `delta_watcher_sa_email`. This provides logical isolation across cursors, scopes, and Hub messages, not IAM isolation. A compromised job container could read sibling token secrets, write sibling cursors, or wake sibling coordinators. A future optional enhancement may introduce per-entry SAs with IAM conditions on `delta-watcher/<key>/`.
- **Monorepo `scope_label` contract and stale-image guard:** Terraform, `onboard_validator.py`, `doctor.py`, and Stage 03 group watchers by normalized `owner/repo` (including paused entries). When a repository group contains `2` or more entries, every entry must declare a distinct non-empty printable ASCII `scope_label` (case-insensitive) and a distinct normalized `config_path`. Terraform injects sorted `DELTA_WATCHER_SIBLING_SCOPE_LABELS` and container `args = ["--sibling-contract=1"]` so older watcher images abort with exit code `2` instead of ignoring sibling scopes.
- **Runtime isolation, active re-check, and cross-scope PR gate:** `watcher.py` validates `DELTA_WATCHER_SIBLING_SCOPE_LABELS`, repository slug parity against GraphQL `nameWithOwner`, and scoped destinations before reading `HEAD` or writing cursors. When trusted env `DELTA_WATCHER_SCOPE_LABEL` is non-empty, `HEAD:.factory/[<prefix>/]factory.yaml` cannot clear or change `scope_label` (structured warning logged). `github.py` fetches `labels(first: 100)` with bounded pagination and fails closed on truncated labels (`truncated_labels`). `intake_filter.py` requires exactly `1` matching label from the sibling set equal to the trusted env scope (`missing_scope_label`, `other_scope`, `ambiguous_scope_label`), re-checks active dispatched issues before counting WIP or forwarding (`active_missing_scope`, `ambiguous_scope_label`, `scope_transferred`), and skips cross-scope, cross-repo, truncated, or unresolved PRs (`cross_scope_pr`) before updating `seen_comment_ids` or `seen_pr_signals`.
- **Cursor owner metadata and operational stops:** Cursors persist additive `owner_repo`, `owner_project_id`, `owner_coordinator`, and `owner_scope_label`. The watcher always aborts on `owner_repo` mismatch, logs `cursor_owner_initialized` on initial `"" -> non-empty` stamping, and aborts on non-empty `X -> Y` changes unless an operator runs `--migrate-owner` with matching `--expect-owner-*` flags during an operational stop (paused scheduler plus drained running executions up to `180 s`).

## Enforcement

- `deploy/01-landing-zone/delta_watcher.tf`
- `deploy/modules/delta-watcher/main.tf`
- `deploy/02-factory-runtime/lite-vm/delta_watcher.tf`
- `deploy/03-hub-bootstrap/bootstrap-hub-project.sh`
- `scripts/delta-watcher/watcher.py`
- `scripts/delta-watcher/intake_models.py`
- `scripts/delta-watcher/intake_filter.py`
- `scripts/delta-watcher/runtime_io.py`
- `scripts/delta-watcher/github.py`
- `tests/delta_watcher/test_delta_watcher_core.py`
- `tests/delta_watcher/test_delta_watcher_hardening.py`
- `tests/stage03_bootstrap/test_bootstrap_and_reconcile.py`
