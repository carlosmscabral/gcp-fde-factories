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
        IAM["6-12 Service Accounts<br/>+ 7 Explicit Custom Roles<br/>+ Optional GitHub WIF"]
        STGB["Sandbox Staging Bucket<br/>(Optional CMEK, 7d TTL)"]
    end

    subgraph S2["Stage 02: 02-factory-runtime (Platform / FDE)"]
        VM["lite-vm (Production Pilot)<br/>Shielded VM, 0 Public IP<br/>Pinned Scion SHA-256"]
        GKE["HA GKE (Upstream Scion)<br/>Deploy directly via official<br/>Scion Helm / Terraform stacks"]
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
| **Scion Antigravity Harness (`<pack>-antigravity-runtime`)** | Upstream `scion-antigravity` digest from `compat.yaml` (`--antigravity-base-image`) | `sciontool`, `git >= 2.48`, Antigravity CLI + `/opt/gcp-fde/` + pack SDK | Scion Hub agents spawned with `<prefix>-antigravity-vertex` |
| **Scion Claude Harness (`<pack>-claude-runtime`)** | Upstream `scion-claude` digest from `compat.yaml` (`--claude-base-image`) | `sciontool`, `git >= 2.48`, Claude Code CLI + `/opt/gcp-fde/` + pack SDK | Scion Hub agents spawned with `<prefix>-claude-vertex` (when `claude_model_garden_enabled: true`) |

> **Fail-Closed Guard:** `bootstrap-hub-project.sh apply` rejects any harness-config whose `image:` still contains `REPLACE_` or an all-zero `@sha256:0000...` placeholder. Either pass `--antigravity-base-image` / `--claude-base-image` to `stage-release-kit.sh --mode rebuild` (which stamps the pushed `@sha256:` digests automatically) or pass explicit `--harness-image-antigravity` / `--harness-image-claude` refs to `bootstrap-hub-project.sh apply`.

---

## 3. Stage 01 Feature Toggles (`deploy/01-landing-zone/variables.tf`)

> **Cold-Start API Bootstrap (HC-01 F2, HC-02 F1):** On brand-new GCP projects where `serviceusage.googleapis.com` is not yet enabled, run `gcloud services enable serviceusage.googleapis.com cloudresourcemanager.googleapis.com iam.googleapis.com --project <project>` on each target project and wait `~20` seconds for Service Usage propagation before the first `terraform apply`. Stage 01 then enables all remaining APIs, including `policytroubleshooter.googleapis.com` on `hub_project_id`, and binds the custom predict-only `vertexInferencePredict` role (`aiplatform.endpoints.predict` only) plus `roles/serviceusage.serviceUsageConsumer` on `inference_project_id` to `worker`, `deployer`, and `eval`.

| Variable | Default | Effect |
| :--- | :--- | :--- |
| `create_custom_vpc` | `true` | Creates private VPC + Cloud NAT (exporting `vpc_name` for custom Filestore CSI StorageClass). Set `false` + `existing_subnet_self_link` for customer Shared VPC |
| `existing_inference_predict_role_id` | `""` | Optional existing Custom Role ID (for example `vertexInferencePredict`) on a shared/persistent `inference_project_id`. Stage 01 binds SAs to that role without recreating or destroying it (`ADR-025`) |
| `enable_sandbox_project` | `true` | Provisions Sandbox project APIs, staging bucket, Sandbox AR, and Sandbox SAs. Set `false` for 2-Project Generic No-Sandbox setups (`deploy_target: none`) |
| `packs` | *(required, no default)* | Explicit list of target packs (`"gecx"`, `"adk"`, `"generic"`, or `[]` when `enable_sandbox_project = false`). Replaces legacy boolean pack toggles so non-GECX projects never inherit CES roles or APIs by omission (`B-8`) |
| `enable_agent_engine_re_ar_reader` | `false` | Grants `roles/artifactregistry.reader` on `hub_project_id` to `service-<sandbox_num>@gcp-sa-aiplatform-re.iam.gserviceaccount.com` once materialized by the first ReasoningEngine API call (`HC-02 F11`) |
| `enable_github_wif` | `false` | Provisions keyless GitHub Actions WIF pool/provider restricted strictly to `github_repository` / `github_repositories` (`owner/repo`) for `sandbox_evaluator` and `sandbox_janitor` |
| `enable_delta_watcher` | `false` | Enables `cloudscheduler.googleapis.com`, provisions least-privilege `<prefix>-delta-watcher@` SA (serving both Cloud Run runtime and resource-scoped Cloud Scheduler OIDC invocation), IAM-conditioned GCS cursor bucket (`delta-watcher/`), and empty Secret Manager container (`delta_watcher_token_secret_id`, zero secret value in state). Stage 03 auto-binds the 2-permission `delta-watcher-messenger` Hub role (`agent.message`, `agent.read` only) |
| `enable_scheduled_janitor` | `false` | Enables `run.googleapis.com` + `cloudscheduler.googleapis.com` in `sandbox_project_id` and grants Sandbox Cloud Scheduler OAuth2 token creation directly on `<prefix>-janitor@` for the hourly out-of-band Cloud Run v2 Job Sandbox Janitor (`ADR-005`, `INV-04`) |
| `staging_bucket_kms_key_name` / `delta_watcher_bucket_kms_key_name` | `""` | Optional Cloud KMS CryptoKey resource names for CMEK encryption when `constraints/gcp.restrictNonCmekServices` is enforced |
| `enable_vpc_flow_logs` / `enable_nat_logging` | `false` | Enables VPC Flow Logs on the custom Hub subnet and Cloud NAT error logging |

### Stage 02 Optional Cloud Run IAP Proxy (`deploy/02-factory-runtime/lite-vm/iap_proxy.tf`)

To expose the Scion Hub Web UI over HTTPS without opening SSH tunnels or adding a public IP to the Hub VM, build the pinned upstream `GoogleCloudPlatform/scion` `extras/cloudrun-iap-proxy` image into your Hub Artifact Registry and enable `enable_iap_proxy = true` in Stage 02 (`lite-vm`):

- Uses native Cloud Run IAP (`iap_enabled = true`, `launch_stage = "BETA"`) over Direct VPC Egress to `http://<hub_internal_ip>:8080`, granting `roles/run.invoker` exclusively to `service-<HUB_NUM>@gcp-sa-iap.iam.gserviceaccount.com` (**zero `allUsers` window**, compliant with `constraints/iam.allowedPolicyMemberDomains`).
- Binds `roles/iap.httpsResourceAccessor` strictly to `iap_proxy_members` (`user:`, `group:`, `serviceAccount:`, or `domain:`) plus optional zero-project-role `hub_admin_sa_email` (`<prefix>-hub-admin@`, appended to `server.hub.admin_emails`) and configures `server.auth` (`mode: proxy`, `provider: iap`, deterministic `iap.audience`) inside `cloud-init.tftpl`.
- Uses the zero-project-role `iap_proxy_sa_email` and `hub_admin_sa_email` already provisioned by Stage 01 and `fde-factory prereqs --enable-iap-proxy`, enabling zero-click headless Stage 03 and `doctor` runs via `--auth-mode iap-sa` (`signJwt` + `Proxy-Authorization`, Issue `#53`).

---

## 4. Stage 03 Canonical Execution Sequence

```bash
# 1. Rebuild CI + Scion harness images inside customer Hub project and stamp digests into the kit
# Use the pinned @sha256 digests from compat.yaml (upstream v0.4.0 GA maps to commit 8333e761 on GHCR, not :v0.4.0)
/tmp/adk-kit/bootstrap/stage-release-kit.sh \
  --mode rebuild \
  --kit /tmp/adk-kit \
  --landing-zone /tmp/landing-zone-outputs.json \
  --antigravity-base-image ghcr.io/homebrew-scion/scion-antigravity@sha256:614d496fa9b409bbcddc4bbdefdfcc258390c416fb1af8c0adbb8814a9d5cc4f

# 2a. Phase A (1x per Hub): lock Hub-global governance, Decisions/Artifacts, lifecycle, and telemetry
# Pass --stage02-outputs <stage02-outputs.json> so Stage 03 inherits gcp_iam_deny_unknown_policy from Stage 02 (B-1)
# Behind Cloud Run IAP (enable_iap_proxy = true), replace --hub with https://<iap-proxy>.run.app and add --auth-mode iap-sa (zero browser login, zero SSH tunnel)
/tmp/adk-kit/bootstrap/bootstrap-hub-project.sh platform-init \
  --kit /tmp/adk-kit --hub http://127.0.0.1:8080 \
  --landing-zone /tmp/landing-zone-outputs.json \
  --stage02-outputs /tmp/stage02-outputs.json

# 2b. Phase B (Nx per factory): reconcile per-repo skills, templates, SAs, Coordinator (--never-suspend), and default daily-kaizen
/tmp/adk-kit/bootstrap/bootstrap-hub-project.sh preflight --kit /tmp/adk-kit --hub http://127.0.0.1:8080
/tmp/adk-kit/bootstrap/bootstrap-hub-project.sh plan      --kit /tmp/adk-kit --hub http://127.0.0.1:8080
/tmp/adk-kit/bootstrap/bootstrap-hub-project.sh apply     --kit /tmp/adk-kit --hub http://127.0.0.1:8080 \
  --landing-zone /tmp/landing-zone-outputs.json \
  --repo /path/to/customer-repo
  # Optional for monorepos with multiple factories: --config .factory/<prefix>/factory.yaml
```

### Production HA GKE (Upstream Scion)

For high-availability multi-replica GKE Hubs, deploy the official upstream `GoogleCloudPlatform/scion` stacks directly (pinned to `v0.4.0` from `compat.yaml`):

- **Helm chart:** `https://github.com/GoogleCloudPlatform/scion/tree/v0.4.0/deploy/helm/scion-hub`
- **Terraform hub-gke:** `git::https://github.com/GoogleCloudPlatform/scion.git//deploy/terraform/configurations/hub-gke?ref=v0.4.0`
- **Non-root GKE Hub image spec:** `https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0/image-build/cloudbuild-hub-gke.yaml`

Apply the same security posture as `lite-vm`: `gcp_iam_check_mode=enforce`, `default_gcp_identity_mode=block`, `default_agent_role=baseline`, in-cluster TLS, ReadWriteMany StorageClass (`scion-filestore-rwx`), dedicated Workload Identity KSAs (`factory-coordinator`, `factory-worker`, `pack-deployer`, `pack-evaluator`; keep `sandbox-janitor` excluded from agent pods), and remember that Workload Identity bindings propagate in 1-5 min (retry for up to 5 min after binding).
