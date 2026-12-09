---
name: gcp-fde-hillclimbing
description: >-
  Executes tiered GCP qualification (L0-L3) across permanent Capability Suites S1-S6 and
  release cuts for gcp-fde-factories: shift-left L1 container + live Scion smoke,
  ephemeral GCP sandbox provisioning, Cloud Build staging, Scion Hub OIDC + IAP tunnel
  checks, INV-18 zero-silent-403 audits, $0 residual teardown, Ledger v2 (S1-S6 + NOT_RUN)
  dashboard regeneration, and GitHub Release publishing.
  Use when running L1/L2/L3 qualification rounds, refreshing stale S1-S6 suites after a Scion
  upgrade, benchmarking Phase 2 agent quality metrics, tearing down ephemeral GCP projects,
  or cutting and publishing a release.
---

# GCP FDE Factories — Tiered Qualification (`L0`–`L3`) & Release Runbook

Run shift-left CI (`L0`–`L1`) and live GCP qualification campaigns (`L2`–`L3`) across Capability Suites `S1`–`S6` for `gcp-fde-factories` with zero silent 403s (`INV-18`), zero clean-room leaks (`INV-15`), honest `NOT_RUN` reporting, and guaranteed `$0` residual teardown.

## 1. Non-Negotiable Safety Guardrails

1. **Shift left before spending GCP quota:** Never provision ephemeral GCP projects until `L0` (`./build.sh --test --cov`) and `L1` (`./scripts/ci-l1-smoke.sh --all`) pass at `$0`.
2. **Protect pre-existing projects:** Never mutate or delete pre-existing non-ephemeral projects. Record their names before provisioning and verify `lifecycleState == ACTIVE` after teardown.
3. **Isolate Terraform & gcloud credentials:** Export `CLOUDSDK_ACTIVE_CONFIG_NAME=<sandbox-config>` and `GOOGLE_OAUTH_ACCESS_TOKEN="$(gcloud auth print-access-token)"` before every `terraform apply` or `terraform destroy` so workstation default ADC never leaks into Terraform. Refresh the OAuth token before `destroy`.
4. **Preserve clean-room ledger hygiene (`INV-15`):** Never write organization names, real project IDs, project numbers, or personal domains into `docs/hillclimbing-runs.jsonl`. Always use anonymized placeholders (`<hcNN-hub>`, `<hcNN-inf>`, `<hcNN-sbx>`, `<preexisting-project>`).
5. **Subagent timeout and watchdog discipline:** Every subagent running long commands (deploys, Cloud Build, Terraform, `scion start` waits) must pass `NotificationTimeoutSeconds <= 600` and append milestone lines to its progress log so no agent stalls silently in `waiting_for_dependents`. Keep the parent watchdog cron at `<= 25 min`.

## 2. Cold-Start Provisioning & Staging Gotchas

1. **Hub cold-start APIs:** Enable `serviceusage.googleapis.com` and `cloudresourcemanager.googleapis.com` on the brand-new `<hcNN-hub>` project before Stage 01 `terraform apply` (`versions.tf` uses `user_project_override = true`).
2. **New-project owner IAM propagation (`Q03-F1`):** Because every provider call sends `x-goog-user-project: <hub>`, a project created minutes earlier can return transient `USER_PROJECT_DENIED` (`serviceusage.services.use`) on some calls. Poll one `x-goog-user-project` call until it succeeds, and re-run `terraform apply` once if Stage 01 still fails with `USER_PROJECT_DENIED`. Start the `INV-18` audit window after this propagation step.
3. **Cloud Build least-privilege flags:** Always submit builds with `options.logging: CLOUD_LOGGING_ONLY` (or `--gcs-log-dir="gs://<staging-bucket>/build-logs"` on `gcloud builds submit` without a `cloudbuild.yaml`, since builder SAs lack `storage.buckets.create`), explicit `--gcs-source-staging-dir`, and the dedicated builder SA (`release_builder` in hub, `sandbox_builder` in sandbox — never `sandbox_deployer` and never the default Compute SA). Do not use BuildKit heredocs (`RUN cat <<'PY'`) inside `gcr.io/cloud-builders/docker` Dockerfiles.
4. **IAP SSH tunnel port:** Forward local `127.0.0.1:18080:127.0.0.1:8080` to avoid colliding with any local workstation Hub on port `8080`.
5. **Scion Hub auth (SSH OIDC vs. Headless IAP SA) & isolated `HOME`:**
   - When isolating `HOME=/tmp/q<nn>-scion-home`, explicitly export `CLOUDSDK_CONFIG`, `GH_CONFIG_DIR`, `GIT_CONFIG_GLOBAL`, and `GIT_TERMINAL_PROMPT=0` so host CLI auth is not hidden. Pass `--project=<id>` (with `=`) on `scion hub secret set`.
   - For SSH tunnel mode, export **only** `SCION_HUB_TOKEN="$(gcloud auth print-identity-token)"` and explicitly run `unset SCION_AUTH_TOKEN` (setting `SCION_AUTH_TOKEN` forces Agent-JWT mode and fails with `401 invalid_token`).
   - For `enable_iap_proxy = true`, run Gate 0 before Stage 03: verify unauthenticated `GET` returns IAP `302`, and verify `signJwt` + `Proxy-Authorization` (`--auth-mode iap-sa`) returns `HTTP 200` with `role: "admin"` on `/api/v1/auth/me` (never use `gcloud print-identity-token` for IAP SA calls; it fails `401` on missing `email` claim).
6. **IAM impersonation propagation:** After granting temporary `roles/iam.serviceAccountTokenCreator` in an ephemeral sandbox project, poll `gcloud auth print-access-token --impersonate-service-account=...` up to `30 x 10s` before running `scripts/verify-verdict.py --require-live`. A new TokenCreator grant took about 150 s to propagate in `Q04-A-F2`, so a `10 x 6s` poll is too short.

## 3. Tiered Qualification Gates (`L0`–`L3` & `S1`–`S6`)

1. **Select target suites using the Freshness Matrix (`S1`–`S6`):** Inspect `docs/QUALIFICATION_STATUS.md` (or `compute_coverage_freshness` in `scripts/lib/hillclimbing_matrix.py`) before spending cloud quota:
   - **`L1` (`./scripts/ci-l1-smoke.sh --all`, `$0`):** Validates live `scion` CLI contracts against `compat.yaml` and builds/probes all hardened Docker containers (`base`, `generic`, `adk`, `gecx`, `delta-watcher`).
   - **`L2` (Feature PR Merge):** Qualify only the affected `S1`–`S6` suites on ephemeral GCP projects and record unexecuted suites as `NOT_RUN` with an explicit `reason`.
   - **`L3` (Release Cut / Scion Bump):** Re-qualify every `STALE` suite across `S1`–`S6` (`S1` Generic/No-Sandbox, `S2` ADK/Agent Engine, `S3` GECX/CES, `S4` HA GKE/WI, `S5` Delta Watcher/Kaizen, `S6` Security 403/PT) and capture Phase 2 `quality_metrics` (`pass@1`, first-pass Verdict rate, review rounds).
2. **Cross-Vendor / Cross-Model Premise Check (`ADR-025`, `INV-24`):** Prefer running live campaigns in `cross-vendor` mode (Gemini writes + Claude on Vertex reviews) by pointing `inference_project_id` to a persistent shared Inference project with Claude already enabled in Model Garden and setting `existing_inference_predict_role_id = "vertexInferencePredict"` in Stage 01 (keep Hub and Sandbox projects 100% ephemeral, and pass `--principal-filter <prefix>-` to `scripts/audit-silent-403.py` for the shared Inference project). Run charter section 8.1 in every round with a Phase 2 benchmark (and section 8.2 when `enable_iap_proxy = true`); a same-family author/reviewer pair fails the benchmark suite.
3. **Pre-Live Cross-Vendor Adversarial Audit:** Run an independent cross-vendor reviewer before provisioning live GCP projects and remediate all Critical, High, and Medium findings.
4. **Live Verification Proofs:** Verify Hub `/healthz` + `scion version`, `platform-init` + 2x idempotent `apply`, a real Vertex AI agent turn + `scion usage --json` -> `core-gcp-fde/scripts/kaizen_collect.py` (`source_errors: []` and no `error` value in `sources_status`, checked on the host and inside a `--role baseline` container as `USER scion`), `/opt/*` container immutability as `USER scion`, pack live Verdict PASS + forged Verdict rejection, opt-in Scheduled Janitor sweep (when enabled), and `fde-factory doctor --json`.
5. **INV-18 Audit:** Run `.venv/bin/python scripts/audit-silent-403.py --projects <hub> <inf> <sbx> --since-minutes 90 --gcloud-config <sandbox-config>` and require `total_unexpected_denials == 0`. Declare every negative-probe service account with `--probe-principal <sa-prefix>@` so intentional denials appear under `probe_findings` instead of being hidden. When auditing a shared persistent Inference project with `--principal-filter <prefix>-`, remember fail-closed handling keeps `principal=null` logs from unrelated pre-existing clusters (`Q05-N2`); inspect those entries and pass `--allowlist <pattern>` only after confirming they belong to an unrelated cluster. The classifier counts gRPC status code `7` (BigQuery `Access Denied`) as a denial (`Q03-F3`). GKE-managed bootstrap RBAC denials (`kubelet-nodepool-bootstrap`, `kube-system`, `gmp-system`) are reported under `gke_platform_denials` and never hide `scion` namespace denials (`Q04-A-F4`). Wait about 3 minutes after the last probe so audit logs finish ingestion. Denials rejected before the target service (`USER_PROJECT_DENIED`, BigQuery `insertAll`) leave no audit entry, so keep the synchronous probe HTTP codes as the primary proof.
6. **Lock Every Escape by Domain (`ADR-022`):** Fix every live escape in source code and add a deterministic regression test inside the matching domain package under `tests/<domain>/test_*.py` marked with `@pytest.mark.regression("<ID>")` (never create flat `tests/test_hc*.py` files).

## 4. Mandatory `$0` Residual Teardown

1. Terminate any background IAP SSH tunnel daemon first.
2. Refresh `GOOGLE_OAUTH_ACCESS_TOKEN` and run `terraform destroy -auto-approve` in Stage 02 first, then Stage 01.
3. **Billing-first teardown order:** Always complete GCP project deletion (`gcloud projects delete`) and shared-Inference cleanup BEFORE or decoupled (`|| true`) from GitHub repo cleanup. Archive ephemeral GitHub repos via `gh repo archive <repo> --yes` (never `gh repo delete` under `set -euo pipefail`, as tokens typically lack `delete_repo` scope).
4. If Cloud Run Direct VPC Egress holds an async `serverless-ipv4-cloudrun-*` lease on the hub subnet after service deletion, proceed directly to `gcloud projects delete` on all ephemeral projects so project deletion reclaims the subnet.
5. Verify every ephemeral project reports `DELETE_REQUESTED`, shared Inference has `0` leftover `<prefix>-*` SAs/IAM bindings with `vertexInferencePredict` intact, pre-existing projects report `ACTIVE`, and remove `/tmp/hc<nn>` or `/tmp/q<nn>-*`.

## 5. Ledger v2, Dashboard, Tag & GitHub Release

1. **Parallel pre-release docs & walkthrough audit (0 wall-clock overhead):** On release cuts (`L3`), run a read-only `pro` documentation audit across `README*`, `docs/`, `docs/adr/`, `packs/*/README.md`, `deploy/*/example.tfvars`, `docs/gcp-factory-architectures.html`, and `docs-site/` in parallel with the live GCP run, and remediate all `HIGH`/`MEDIUM` drift in the release PR.
2. **Synchronized release version bump:** Bump version atomically across `compat.yaml`, `pyproject.toml`, `docs-site/package.json`, `packs/{adk,gecx,generic}/{pack.yaml,repo-scaffold/.factory/factory.yaml,README.md}`, `scripts/lib/onboard_roles.py` (`PACK_DEFAULT_VERSIONS`), `CHANGELOG.md`, `README*`, and hand-written `docs-site` MDX pages.
3. Append a `schema_version: "2"` run entry validated by `schemas/qualification-run.schema.json` (and enforced by `load_ledger`) to `docs/hillclimbing-runs.jsonl` using `executed_suites_count` and `not_run_suites_count`. Record any skipped, partial, or failed suite with an explicit `reason`. Then regenerate `docs/QUALIFICATION_STATUS.md` via `.venv/bin/python scripts/render-hillclimbing-report.py` and verify `--check`.
4. Rebuild `docs-site/` (prepend `~/.nvm/versions/node/*/bin` to `PATH` in non-login shells if `npm` is missing; run `npm --prefix docs-site run check && npm --prefix docs-site run build`). Inspect `docs/gcp-factory-architectures.html` with `node --check` and headless Chrome screenshots (`1440px`, `390px`, plus clicked tooltips).
5. Run the complete offline matrix: `4/4` `./build.sh --check`, `./build.sh --test --cov`, `./scripts/ci-l1-smoke.sh --live-scion`, `3/3` canaries, `terraform fmt -check -recursive deploy/` + `terraform validate`, `.venv/bin/python scripts/sanitize-public-check.py`, `.venv/bin/python scripts/render-hillclimbing-report.py --check`, and `bash -n` on all `.sh` files.
6. Use single-quoted heredocs (`git commit -F - <<'EOF'`) and single-quoted tag messages (`git tag -a <tag> -m '... $0 ...'`) so `$0` never expands in Bash.
7. Push with `git push origin main --follow-tags` and publish the GitHub Release matching `CHANGELOG.md`. If `gh auth status` is unauthenticated while `git push` succeeds, pass the credential from `git credential fill` to `gh release create` via subshell without printing the token. Avoid stacked PRs on this squash-merge repository so `docs.yml` always runs cleanly against `main`.
