# External Delta Watcher (`scripts/delta-watcher`)

Provider-agnostic, zero-token intake bridge running as a portable private **Cloud Run v2 Job + Cloud Scheduler** (`deploy/modules/delta-watcher`, compatible with both Lite VM and HA GKE runtimes) inside `hub_project_id`. Polls external issue trackers through a pluggable `TrackerAdapter` interface and wakes the Scion Hub `coordinator` only on genuine SEP-aligned deltas.

## Architecture & Modules

- `intake_models.py`: Normalized `WorkItem`, `CommentEvent`, `PullRequestEvent`, and `WakeupEvent` models plus the `TrackerAdapter` protocol.
- `github.py`: First-class GitHub GraphQL adapter with bounded pagination, `HEAD:<config_path>` live `.factory/factory.yaml` intake config reader, and zero third-party pip dependencies.
- `intake_filter.py`: Pure deterministic policy engine (`factory:ready` opt-in, `factory:hold`, `intake.paused`, and case-insensitive `intake.veto_labels` immutable-floor veto, `Depends on #N` gating, `max_concurrent_issues` 1–20 cap with default 4, anti-echo bot and `<!-- scion-factory -->` suppression).
- `runtime_io.py`: Bounded stdlib HTTP retries, optimistic-concurrency GCS (`ifGenerationMatch`) and local flocked cursor stores, and authenticated Scion Hub OIDC (`oidc_allowed_gcp_projects` and optional `oidc_allowed_sa_emails`) `wake=true` notifier.
- `watcher.py`: Idempotent Cloud Run v2 Job entrypoint and `run_tick` orchestrator with Hub off-hours rollback, runtime `.factory/factory.yaml` intake sync, and backward-compatible CLI diff helper.
- `Dockerfile`: Non-root `python:3.12-slim` Job image (`CMD ["python3", "/app/watcher.py"]`, zero HTTP listener, zero external pip dependencies).
- `cloudbuild.yaml`: Least-privilege Cloud Build recipe with `logging: CLOUD_LOGGING_ONLY` so Stage 01 builder SAs build without creating default GCS log buckets (`gcloud builds submit scripts/delta-watcher --config=scripts/delta-watcher/cloudbuild.yaml --substitutions=_IMAGE_TAG=<AR_URL>/delta-watcher:<ver>`).

## Required GitHub Fine-Grained PAT Permissions (`Q10-F5`)

Scope a dedicated fine-grained PAT strictly to the target repository with **Read-only** repository permissions for:
- `Contents` (reads `HEAD:.factory/factory.yaml` intake overrides)
- `Issues` (reads open issues and comments)
- `Pull requests` (reads open PRs, reviews, and comments)
- `Commit statuses` (required by GraphQL `statusCheckRollup { state }` on open PRs — GitHub fine-grained PATs do not expose a separate `Checks` permission, and REST `check-runs` is not called)

## When to Use Delta Watcher vs Native Scion GitHub Triggers (`WK-003`)

- **Public or GitHub-reachable Scion Hub:** Prefer upstream Scion native `hub.github_triggers` webhooks directly inside the Hub.
- **Private VPC / IAP-protected Scion Hub (default enterprise topology):** Use `delta-watcher` on private Cloud Run v2 Jobs + Cloud Scheduler (`deploy/modules/delta-watcher`). It pulls external trackers outbound without inbound internet webhooks, reaches private Lite VM or HA GKE Hubs via Direct VPC Egress and GCP SA OIDC, enforces `Depends on #N` and anti-echo filters at `0` LLM tokens, and survives scheduled Hub VM off-hours cleanly.
