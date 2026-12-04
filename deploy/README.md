# `deploy/` — 3-Stage Repeatable Customer GCP Deployment

All infrastructure deploys directly inside the customer's Google Cloud organization with **zero static JSON keys**, **additive-only IAM bindings**, **explicit non-wildcard Sandbox Custom Roles**, and **fail-closed Hub settings**.

> **Enterprise Customer Checklist:** Review [ENTERPRISE_PREREQUISITES.md](ENTERPRISE_PREREQUISITES.md) and [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md](../docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md) with customer SecOps, Network, GKE, and Billing/Gemini Enterprise admins before Day-1 deployment, run `fde-factory prereqs` + `fde-factory doctor` to generate tailored least-privilege requests, read [docs/PLATFORM_HUB_SETUP.md](../docs/PLATFORM_HUB_SETUP.md) for the explicit **1 Hub → N Factories** separation, and open [docs/gcp-factory-architectures.html](../docs/gcp-factory-architectures.html) for the interactive GCP walkthrough.

---

## 1. Three-Stage Pipeline & Separation of Duties

```mermaid
flowchart LR
    subgraph S1["Stage 01: 01-landing-zone (Platform / SecOps)"]
        NET["Custom VPC + Cloud NAT<br/>or Shared VPC"]
        AR["Artifact Registry<br/>(factory-images)"]
        IAM["5-16 Service Accounts<br/>+ Explicit Custom Roles<br/>+ Optional GitHub WIF"]
        BUD["Inference Budget Alert (70/90%)<br/>+ Pub/Sub Topic (No Auto-Consumer)"]
        BQA["Optional BigQuery Analytical Plane<br/>(dataset + 1h staging + bq-writer SA, ADR-024)"]
    end

    subgraph S2["Stage 02: 02-factory-runtime (Platform / FDE)"]
        VM["lite-vm (Production Pilot)<br/>Shielded VM, 0 Public IP<br/>Pinned Scion SHA-256"]
        GKE["ha-gke (Preview Bridge)<br/>Contract outputs for upstream<br/>Scion GKE Terraform module"]
    end

    subgraph S3["Stage 03: 03-hub-bootstrap (Customer Principal)"]
        STG["stage-release-kit.sh<br/>--mode rebuild (default)<br/>or --mode mirror (crane)"]
        BOOT["bootstrap-hub-project.sh<br/>Phase A: platform-init (1x)<br/>Phase B: preflight -> plan -> backup -> apply (Nx)"]
    end

    NET -->|"landing-zone-outputs.json"| VM
    IAM -->|"landing-zone-outputs.json"| GKE
    AR -->|"artifact_registry_url"| STG
    IAM -->|"SAs + WIF"| BOOT
    VM -->|"Healthy Hub via IAP"| BOOT
    GKE -->|"Healthy Hub via IAP"| BOOT
    STG -->|"Stamped @sha256 digests"| BOOT
```

---

## 2. Container Image Separation (CI Runtime vs. Scion Agent Harnesses)

Stage 03 distinguishes clearly between two container classes so CI stays fast and Scion agents always boot with real `/usr/local/bin/sciontool` + harness CLIs:

| Image Class | Base Image (`--base-image` / flags) | Contains | Used By |
| :--- | :--- | :--- | :--- |
| **Lean CI Runtime (`<pack>-runtime`)** | `python:3.12-slim-bookworm` (default) | `/opt/gcp-fde/`, pack SDK (`cxas` or `google-adk` + `agents-cli`), schemas | GitHub Actions Verdict Gate (`docker run`), offline Level 1 checks |
| **Scion Antigravity Harness (`<pack>-antigravity-runtime`)** | Upstream `scion-antigravity:v0.4.0-preview.5` (`--antigravity-base-image`) | `sciontool`, `git >= 2.48`, Antigravity CLI + `/opt/gcp-fde/` + pack SDK | Scion Hub agents spawned with `<prefix>-antigravity-vertex` |
| **Scion Claude Harness (`<pack>-claude-runtime`)** | Upstream `scion-claude:v0.4.0-preview.5` (`--claude-base-image`) | `sciontool`, `git >= 2.48`, Claude Code CLI + `/opt/gcp-fde/` + pack SDK | Scion Hub agents spawned with `<prefix>-claude-vertex` (when `claude_model_garden_enabled: true`) |

> **Fail-Closed Guard:** `bootstrap-hub-project.sh apply` rejects any harness-config whose `image:` still contains `REPLACE_` or an all-zero `@sha256:0000...` placeholder. Either pass `--antigravity-base-image` / `--claude-base-image` to `stage-release-kit.sh --mode rebuild` (which stamps the pushed `@sha256:` digests automatically) or pass explicit `--harness-image-antigravity` / `--harness-image-claude` refs to `bootstrap-hub-project.sh apply`.

---

## 3. Stage 01 Feature Toggles (`deploy/01-landing-zone/variables.tf`)

> **Cold-Start API Bootstrap (HC-01 F2, HC-02 F1):** On brand-new GCP projects where `serviceusage.googleapis.com` is not yet enabled, run `gcloud services enable serviceusage.googleapis.com cloudresourcemanager.googleapis.com iam.googleapis.com --project <project>` on each target project and wait `~20` seconds for Service Usage propagation before the first `terraform apply`. Stage 01 then enables all remaining APIs, including `policytroubleshooter.googleapis.com` on `hub_project_id`, and binds the custom predict-only `vertexInferencePredict` role (`aiplatform.endpoints.predict` only) plus `roles/serviceusage.serviceUsageConsumer` on `inference_project_id` to `worker`, `deployer`, and `eval`.

| Variable | Default | Effect |
| :--- | :--- | :--- |
| `create_custom_vpc` | `true` | Creates private VPC + Cloud NAT (exporting `vpc_name` for custom Filestore CSI StorageClass). Set `false` + `existing_subnet_self_link` for customer Shared VPC |
| `existing_inference_predict_role_id` | `""` | Optional existing Custom Role ID (for example `vertexInferencePredict`) on a shared/persistent `inference_project_id`. Stage 01 binds SAs to that role without recreating or destroying it (`ADR-025`) |
| `enable_sandbox_project` | `true` | Provisions Sandbox project APIs, staging bucket, Sandbox AR, and Sandbox SAs. Set `false` for 2-Project Generic No-Sandbox setups (`deploy_target: none`) |
| `enable_gecx_sandbox_roles` | `true` | Backward-compatible default for `packs/gecx`: enables CES/TTS APIs, materializes the CES service identity, and creates `gecxSandboxDeployer`, `gecxSandboxEvaluator`, `gecxSandboxJanitor`. Set `false` for `packs/adk` and `packs/generic` |
| `enable_adk_sandbox_roles` | `false` | Enables Discovery Engine, Cloud Run, and Cloud Build APIs, provisions same-project `adk_runtime` SA (`HC-02 F10`), grants cross-project Hub AR reader to `sandbox_deployer`, `adk_runtime`, and Sandbox service agents, and creates `adkSandboxDeployer`, `adkSandboxEvaluator`, `adkSandboxJanitor`, and `adkSandboxRuntime` |
| `enable_generic_sandbox_roles` | `false` | Provisions least-privilege Cloud Run deploy/verify/janitor Custom Roles in `sandbox_project_id` for `packs/generic` when `deploy_target: cloud_run` |
| `enable_agent_engine_re_ar_reader` | `false` | Grants `roles/artifactregistry.reader` on `hub_project_id` to `service-<sandbox_num>@gcp-sa-aiplatform-re.iam.gserviceaccount.com` once materialized by the first ReasoningEngine API call (`HC-02 F11`) |
| `enable_budget_pubsub_topic` | `true` | Attaches the `budget_alerts` Pub/Sub topic to the Inference Billing Budget Alert. Set `false` under strict Domain Restricted Sharing (`constraints/iam.allowedPolicyMemberDomains`) to keep email alerts without Pub/Sub IAM mutation |
| `enable_gke_api` | `false` | Enables `container.googleapis.com` on `hub_project_id` and creates the least-privilege `<prefix>-gke-node@` Node Pool SA (`gke_node_sa_email`, `HC-02 F4`) |
| `enable_kaizen_gcp_obs` | `false` | Creates optional `<prefix>-kaizen@` SA with read-only Monitoring & Logging Viewer |
| `enable_github_wif` | `false` | Provisions keyless GitHub Actions WIF pool/provider restricted strictly to `github_repository` / `github_repositories` (`owner/repo`) for `sandbox_evaluator` and `sandbox_janitor` |
| `enable_delta_watcher` | `false` | Enables `cloudscheduler.googleapis.com`, provisions least-privilege `<prefix>-delta-watcher@` + `<prefix>-dw-invoker@` SAs, IAM-conditioned GCS cursor bucket (`delta-watcher/`), and empty Secret Manager container (`delta_watcher_token_secret_id`, zero secret value in state). Stage 03 auto-binds the 2-permission `delta-watcher-messenger` Hub role (`agent.message`, `agent.read` only) |
| `enable_scheduled_janitor` | `false` | Enables `run.googleapis.com` + `cloudscheduler.googleapis.com` in `sandbox_project_id` and provisions `<prefix>-jan-invoker@` for the hourly out-of-band Cloud Run v2 Job Sandbox Janitor (`ADR-021`) |
| `staging_bucket_kms_key_name` / `delta_watcher_bucket_kms_key_name` | `""` | Optional Cloud KMS CryptoKey resource names for CMEK encryption when `constraints/gcp.restrictNonCmekServices` is enforced |
| `enable_vpc_flow_logs` / `enable_nat_logging` | `false` | Enables VPC Flow Logs on the custom Hub subnet and Cloud NAT error logging |
| `enable_bigquery_analytics` | `false` | Enables `bigquery.googleapis.com` in `hub_project_id` and provisions the opt-in BigQuery Analytical Plane (`ADR-024`, `INV-23`): core dataset `bigquery_dataset_id` (default `factory_analytics`, 7-day time travel), staging dataset `<dataset>_staging` (1-hour table TTL), 4 partitioned tables, 3 views, the `<prefix>-bq-writer@` SA, and the 3-permission no-delete `factoryAnalyticsWriter` Custom Role |
| `bigquery_location` / `bigquery_partition_expiration_days` / `bigquery_kms_key_name` | `""` / `365` / `""` | Empty location defaults to `region` (satisfies `constraints/gcp.resourceLocations`). `0` days disables partition expiration. The optional CMEK key must live in the same location as the dataset (Terraform precondition) |
| `analytics_viewer_members` / `analytics_writer_operator_members` / `bigquery_wif_workflow_refs` | `[]` | Read-only BI principals (`roles/bigquery.jobUser` + dataset `roles/bigquery.dataViewer`). Human `user:`/`group:` principals that may impersonate the writer SA (empty list falls back to the human entries of `factory_operator_members`). Optional `job_workflow_ref` allowlist (`owner/repo/.github/workflows/<file>.yml@refs/heads/<branch>`) that replaces repository-wide WIF on the writer SA |
| `billing_export_table_fqn` / `billing_export_location` / `enable_billing_export_authorized_view` | `""` / `""` / `false` | Optional invoice reconciliation view `v_billing_reconciled_pr_cost` over a customer Cloud Billing Export table. `billing_export_location` must equal the dataset location. The Authorized View toggle lets viewers query reconciled costs without raw billing table access |
| `bigquery_force_destroy` | `false` | Disables table `deletion_protection` and enables `delete_contents_on_destroy`. Set `true` in ephemeral qualification tfvars. Production opt-out takes 2 applies: `bigquery_force_destroy = true`, then `enable_bigquery_analytics = false` |
| `bigquery_query_quota_mib_per_user_per_day` / `bigquery_query_quota_mib_per_project_per_day` | `0` | Optional server-side BigQuery query caps in MiB on `hub_project_id` (`0` keeps Google defaults). The Terraform principal then needs `serviceusage.quotas.update` |

---

## 4. Stage 03 Canonical Execution Sequence

```bash
# 1. Rebuild CI + Scion harness images inside customer Hub project and stamp digests into the kit
/tmp/adk-kit/bootstrap/stage-release-kit.sh \
  --mode rebuild \
  --kit /tmp/adk-kit \
  --landing-zone /tmp/landing-zone-outputs.json \
  --antigravity-base-image ghcr.io/homebrew-scion/scion-antigravity:v0.4.0-preview.5

# 2a. Phase A (1x per Hub): lock Hub-global governance, Decisions/Artifacts, lifecycle, and telemetry
/tmp/adk-kit/bootstrap/bootstrap-hub-project.sh platform-init \
  --kit /tmp/adk-kit --hub http://127.0.0.1:8080 \
  --landing-zone /tmp/landing-zone-outputs.json

# 2b. Phase B (Nx per factory): reconcile per-repo skills, templates, SAs, Coordinator (--never-suspend), and daily-kaizen
/tmp/adk-kit/bootstrap/bootstrap-hub-project.sh preflight --kit /tmp/adk-kit --hub http://127.0.0.1:8080
/tmp/adk-kit/bootstrap/bootstrap-hub-project.sh plan      --kit /tmp/adk-kit --hub http://127.0.0.1:8080
/tmp/adk-kit/bootstrap/bootstrap-hub-project.sh apply     --kit /tmp/adk-kit --hub http://127.0.0.1:8080 \
  --landing-zone /tmp/landing-zone-outputs.json \
  --repo /path/to/customer-repo
  # Optional for monorepos with multiple factories: --config .factory/<prefix>/factory.yaml
```

---

## 5. Optional BigQuery Analytical Plane Wiring (`ADR-024`, `INV-23`)

When `enable_bigquery_analytics = true`, Stage 01 exposes the `bigquery_analytics` output object (`enabled`, `project_id`, `dataset_id`, `staging_dataset_id`, `location`, `writer_sa_email`). Copy these values into the three GitHub repository variables that the pack Verdict Gate export step reads. The export authenticates through the existing `GCP_WIF_PROVIDER` variable.

```bash
terraform -chdir=deploy/01-landing-zone output -json bigquery_analytics
gh variable set FACTORY_BQ_PROJECT --repo owner/repo --body "<HUB_PROJECT_ID>"
gh variable set FACTORY_BQ_DATASET --repo owner/repo --body "factory_analytics"
gh variable set FACTORY_BQ_WRITER_SA_EMAIL --repo owner/repo --body "<prefix>-bq-writer@<HUB_PROJECT_ID>.iam.gserviceaccount.com"
```

- **Who writes:** Only `<prefix>-bq-writer@` writes. GitHub Actions WIF impersonates it for repositories listed in `github_repository` / `github_repositories` (requires `enable_sandbox_project = true` and `enable_github_wif = true`). Human `analytics_writer_operator_members` impersonate it from the CLI. Agent SAs never write and never impersonate the writer SA.
- **Non-blocking export:** The Verdict Gate runs the export with `timeout-minutes: 5` and `continue-on-error: true`. If the export fails, the step emits `::warning title=BigQuery export::` and a `$GITHUB_STEP_SUMMARY` line. Git JSON stays the system of record.
- **`job_workflow_ref` pinning:** If `bigquery_wif_workflow_refs` lists `@refs/heads/<branch>` refs, only workflows that run from that branch can impersonate the writer SA. The shipped Verdict Gates run on `pull_request`, and their `job_workflow_ref` ends in `@refs/pull/<N>/merge`. PR-time exports then end with the non-blocking warning.
- **Day-2 checks:** Run `fde-factory doctor --mode post-hub --landing-zone <lz-outputs.json>` to probe the dataset, the staging TTL, CMEK, and the Split-SA write boundaries. See [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md](../docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md) for the full IAM matrix.
