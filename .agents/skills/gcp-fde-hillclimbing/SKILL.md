---
name: gcp-fde-hillclimbing
description: >-
  Executes live GCP Hillclimbing qualification rounds (HC-*) and release cuts for
  gcp-fde-factories: ephemeral 3-project sandbox provisioning, Cloud Build staging,
  Scion Hub OIDC + IAP tunnel checks, INV-18 zero-silent-403 audits, $0 residual teardown,
  clean-room ledger/dashboard regeneration, and GitHub Release publishing.
  Use when running a live HC qualification round, qualifying a new Scion version or feature
  on GCP, tearing down ephemeral HC projects, or cutting and publishing a release.
---

# GCP FDE Factories — Live Hillclimbing & Release Runbook

Run live qualification campaigns (`HC-*`) and release cuts for `gcp-fde-factories` with
zero silent 403s (`INV-18`), zero clean-room leaks (`INV-15`), and guaranteed `$0` residual teardown.

## 1. Non-Negotiable Safety Guardrails

1. **Protect pre-existing projects:** Never mutate or delete pre-existing non-ephemeral projects. Record their names before provisioning and verify `lifecycleState == ACTIVE` after teardown.
2. **Isolate Terraform & gcloud credentials:** Export `CLOUDSDK_ACTIVE_CONFIG_NAME=<sandbox-config>` and `GOOGLE_OAUTH_ACCESS_TOKEN="$(gcloud auth print-access-token)"` before every `terraform apply` or `terraform destroy` so workstation default ADC never leaks into Terraform. Refresh the OAuth token before `destroy`.
3. **Preserve clean-room ledger hygiene (`INV-15`):** Never write organization names, real project IDs, project numbers, or personal domains into `docs/hillclimbing-runs.jsonl`. Always use anonymized placeholders (`<hcNN-hub>`, `<hcNN-inf>`, `<hcNN-sbx>`, `<preexisting-project>`).

## 2. Cold-Start Provisioning & Staging Gotchas

1. **Hub cold-start APIs:** Enable `serviceusage.googleapis.com` and `cloudresourcemanager.googleapis.com` on the brand-new `<hcNN-hub>` project before Stage 01 `terraform apply` (`versions.tf` uses `user_project_override = true`).
2. **Cloud Build least-privilege flags:** Always submit builds with `options.logging: CLOUD_LOGGING_ONLY`, explicit `--gcs-source-staging-dir`, and the dedicated builder SA (`release_builder` in hub, `sandbox_builder` in sandbox — never `sandbox_deployer` and never the default Compute SA). Do not use BuildKit heredocs (`RUN cat <<'PY'`) inside `gcr.io/cloud-builders/docker` Dockerfiles.
3. **IAP SSH tunnel port:** Forward local `127.0.0.1:18080:127.0.0.1:8080` to avoid colliding with any local workstation Hub on port `8080`.
4. **Scion Hub OIDC auth:** Export **only** `SCION_HUB_TOKEN="$(gcloud auth print-identity-token)"` and explicitly run `unset SCION_AUTH_TOKEN` (setting `SCION_AUTH_TOKEN` forces Agent-JWT mode and fails with `401 invalid_token`).
5. **IAM impersonation propagation:** After granting temporary `roles/iam.serviceAccountTokenCreator` in an ephemeral sandbox project, poll `gcloud auth print-access-token --impersonate-service-account=...` up to `10 x 6s` before running `scripts/verify-verdict.py --require-live`.

## 3. Qualification & Verification Gates

1. **Pre-HC Cross-Vendor Adversarial Audit:** Run an independent cross-vendor reviewer before provisioning live GCP projects and remediate all Critical, High, and Medium findings.
2. **Live Scenarios:** Verify Hub `/healthz` + `scion version`, `platform-init` + 2x idempotent `apply`, a real Vertex AI agent turn + `scion usage --json` -> `core-gcp-fde/scripts/kaizen_collect.py` (`collection_errors: null`), `/opt/*` container immutability as `USER scion`, pack live verdict PASS + forged verdict rejection, opt-in Scheduled Janitor Cloud Scheduler -> Cloud Run v2 Job sweep (when enabled), and `fde-factory doctor --json`.
3. **INV-18 Audit:** Run `.venv/bin/python scripts/audit-silent-403.py --projects <hub> <inf> <sbx> --since-minutes 90 --gcloud-config <sandbox-config>` and require `total_unexpected_denials == 0`.
4. **Lock Every Live Escape:** Fix every `HC<NN>-F*` escape in source code and add a deterministic regression test under `tests/test_hc<nn>_*.py`.

## 4. Mandatory `$0` Residual Teardown

1. Terminate any background IAP SSH tunnel daemon first.
2. Refresh `GOOGLE_OAUTH_ACCESS_TOKEN` and run `terraform destroy -auto-approve` in Stage 02 first, then Stage 01.
3. If Cloud Run Direct VPC Egress holds an async `serverless-ipv4-cloudrun-*` lease on the hub subnet after service deletion, proceed directly to `gcloud projects delete` on all ephemeral HC projects so project deletion reclaims the subnet.
4. Verify every ephemeral project reports `DELETE_REQUESTED`, pre-existing projects report `ACTIVE`, and remove `/tmp/hc<nn>`.

## 5. Ledger, Dashboard, Tag & GitHub Release

1. Append the anonymized run entry to `docs/hillclimbing-runs.jsonl` and regenerate `docs/hillclimbing-dashboard.html` via `.venv/bin/python scripts/render-hillclimbing-report.py` (syncing any configured external dashboard mirror if used).
2. Rebuild `docs-site/` (`node scripts/sync-guide.mjs`, `node scripts/sync-assets.mjs`, `node --test scripts/sync-guide.test.mjs`, `./node_modules/.bin/astro check`, `./node_modules/.bin/astro build`).
3. Run the complete offline matrix: `4/4` `./build.sh --check`, `./build.sh --test`, `3/3` canaries, `terraform fmt -check -recursive deploy/` + `terraform validate` across all 3 directories, `.venv/bin/python scripts/sanitize-public-check.py`, and `bash -n` on all `.sh` files.
4. Use single-quoted heredocs (`git commit -F - <<'EOF'`) and single-quoted tag messages (`git tag -a <tag> -m '... $0 ...'`) so `$0` never expands in Bash.
5. Push with `git push origin main --follow-tags` and publish the GitHub Release matching `CHANGELOG.md`. If `gh auth status` is unauthenticated while `git push` succeeds, pass the credential from `git credential fill` to `gh release create` via subshell without printing the token.
