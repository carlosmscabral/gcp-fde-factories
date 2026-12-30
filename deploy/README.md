# `deploy/` — 3-Stage Repeatable Customer GCP Deployment

All infrastructure deploys directly inside the customer's Google Cloud organization with **zero static JSON keys**, **additive-only IAM bindings**, **explicit non-wildcard Sandbox Custom Roles**, and **fail-closed Hub settings**.

> **Enterprise Customer Checklist:** Review [ENTERPRISE_PREREQUISITES.md](ENTERPRISE_PREREQUISITES.md) and [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md](../docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md) with customer SecOps, Network, GKE, and Billing/Gemini Enterprise admins before Day-1 deployment, run `fde-factory prereqs` + `fde-factory doctor` to generate tailored least-privilege requests, read [docs/PLATFORM_HUB_SETUP.md](../docs/PLATFORM_HUB_SETUP.md) for the explicit **1 Hub → N Factories** separation, and open [docs/gcp-factory-architectures.html](../docs/gcp-factory-architectures.html) for the interactive GCP walkthrough.

---

## 1. Three-Stage Pipeline & Separation of Duties

```mermaid
flowchart LR
    subgraph S1["Stage 01: 01-landing-zone (Platform / SecOps)"]
        NET["Optional Custom VPC + NAT<br/>or Existing / Shared VPC Subnet"]
        AR["Artifact Registry<br/>(factory-images)"]
        IAM["6-12 Service Accounts<br/>+ 8 Explicit Custom Roles<br/>+ Optional GitHub WIF"]
        STGB["Sandbox Staging Bucket<br/>(Optional CMEK, 7d TTL)"]
    end

    subgraph S2["Stage 02: 02-factory-runtime (Platform / FDE)"]
        VM["lite-vm (Production Pilot)<br/>Shielded VM, 0 Public IP<br/>Pinned Scion SHA-256"]
        GKE["HA GKE (Upstream Scion)<br/>Deploy directly via official<br/>Scion Helm / Terraform stacks"]
    end

    subgraph S3["Stage 03: 03-hub-bootstrap (Customer Principal)"]
        STG["stage-release-kit.sh<br/>--mode rebuild (default)<br/>or --mode mirror (crane)"]
        BOOT["bootstrap-hub-project.sh<br/>Phase A: platform-init (1x)<br/>Phase B: preflight -> apply --dry-run -> backup -> apply (Nx)"]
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
| **Scion Antigravity Harness (`<pack>-antigravity-runtime`)** | Auto-resolved from `compat.yaml` `scion.harness_base_images.antigravity` (`@sha256:`) | `sciontool`, `git >= 2.48`, Antigravity CLI + `/opt/gcp-fde/` + pack SDK | Scion Hub agents spawned with `<prefix>-antigravity-vertex` |
| **Scion Claude Harness (`<pack>-claude-runtime`)** | Auto-resolved from `compat.yaml` via `--with-claude` (`@sha256:`) | `sciontool`, `git >= 2.48`, Claude Code CLI + `/opt/gcp-fde/` + pack SDK | Scion Hub agents spawned with `<prefix>-claude-vertex` (when `claude_model_garden_enabled: true`) |

> **Fail-Closed Guard:** `bootstrap-hub-project.sh apply` rejects any harness-config whose `image:` still contains `REPLACE_` or an all-zero `@sha256:0000...` placeholder. Run `stage-release-kit.sh --mode rebuild` (which auto-reads the `@sha256:` digests from `compat.yaml` and stamps pushed digests into the kit; pass `--with-claude` for Claude harnesses) or pass explicit `--harness-image-antigravity` / `--harness-image-claude` refs to `bootstrap-hub-project.sh apply`.

---

## 3. Stage 01 Feature Toggles (`deploy/01-landing-zone/variables.tf`)

> **Cold-Start API Bootstrap (HC-01 F2, HC-02 F1):** On brand-new GCP projects where `serviceusage.googleapis.com` is not yet enabled, run `gcloud services enable serviceusage.googleapis.com cloudresourcemanager.googleapis.com iam.googleapis.com --project <project>` on each target project and wait `~20` seconds for Service Usage propagation before the first `terraform apply`. Stage 01 then enables all remaining APIs, including `policytroubleshooter.googleapis.com` on `hub_project_id`, and binds the custom predict-only `vertexInferencePredict` role (`aiplatform.endpoints.predict` only) plus `roles/serviceusage.serviceUsageConsumer` on `inference_project_id` to `worker`, `deployer`, and `eval`.

| Variable | Default | Effect |
| :--- | :--- | :--- |
| `create_custom_vpc` | `true` | Optional. Creates private VPC + Cloud NAT + Lite-VM firewalls (exporting `vpc_name`). Set `false` + `existing_subnet_self_link` to reuse an existing Hub-project subnet or customer Shared VPC (creates zero network resources and skips `Compute Network Admin` and `Compute Security Admin`). **Day-2 migration order:** migrate or destroy Stage 02 VM/Cloud Run attachments before switching `create_custom_vpc` from `true` to `false` so NAT and firewalls are not removed while the VM still attaches to the old subnet |
| `existing_inference_predict_role_id` | `""` | Optional existing Custom Role ID (for example `vertexInferencePredict`) on a shared/persistent `inference_project_id`. Stage 01 binds SAs to that role without recreating or destroying it (`ADR-025`) |
| `enable_sandbox_project` | `true` | Provisions Sandbox project APIs, staging bucket, Sandbox AR, and Sandbox SAs. Set `false` for 2-Project Generic No-Sandbox setups (`deploy_target: none`) |
| `packs` | *(required, no default)* | Explicit list of target packs (`"gecx"`, `"adk"`, `"generic"`, or `[]` when `enable_sandbox_project = false`). Replaces legacy boolean pack toggles so non-GECX projects never inherit CES roles or APIs by omission (`B-8`) |
| `enable_agent_engine_re_ar_reader` | `false` | Grants `roles/artifactregistry.reader` on `hub_project_id` to `service-<sandbox_num>@gcp-sa-aiplatform-re.iam.gserviceaccount.com` once materialized by the first ReasoningEngine API call (`HC-02 F11`) |
| `enable_github_wif` | `false` | Provisions keyless GitHub Actions WIF pool/provider restricted strictly to `github_repository` / `github_repositories` (`owner/repo`) for `sandbox_evaluator` and `sandbox_janitor` (plus `sandbox_deployer` exclusively when `"gecx"` is in `packs` for CI-executed CES L2, `ADR-005`) |
| `enable_delta_watcher` | `false` | Enables `cloudscheduler.googleapis.com`, provisions least-privilege `<prefix>-delta-watcher@` SA (serving both the portable Cloud Run v2 Job runtime and resource-scoped Cloud Scheduler OAuth2 `:run` invocation via `roles/iam.serviceAccountTokenCreator`), IAM-conditioned GCS cursor bucket (`delta-watcher/`), and empty Secret Manager container (`delta_watcher_token_secret_id`, plus optional extra secrets in `delta_watcher_token_secret_ids` with zero secret value in state. GitHub fine-grained PATs require Read-only `Contents`, `Issues`, `Pull requests`, and `Commit statuses`, `Q10-F5`). Keep `enable_delta_watcher = true` in Stage 01 for both Stage 02 singleton mode (`enable_delta_watcher = true`) and multi-project map mode (`var.delta_watchers`, `map(object(...))`, mutually exclusive with `enable_delta_watcher = true`). Stage 02 defaults `server.auth.default_user_role` to `viewer` and restricts SA OIDC admission via `oidc_allowed_sa_emails` (auto-pinned to the Delta Watcher SA when `oidc_allowed_gcp_projects` is empty, `Q10-F7`). Stage 03 auto-binds the 2-permission `delta-watcher-messenger` Hub role (`agent.message`, `agent.read` only) and demotes active `member` Delta Watcher SAs to `viewer` |
| `enable_scheduled_janitor` | `true` *(when Sandbox enabled)* | Enables `run.googleapis.com` + `cloudscheduler.googleapis.com` in `sandbox_project_id` and grants Sandbox Cloud Scheduler OAuth2 token creation directly on `<prefix>-janitor@` for the hourly out-of-band Cloud Run v2 Job Sandbox Janitor (`ADR-005`, `INV-04`). Set `false` to opt out |
| `staging_bucket_kms_key_name` / `delta_watcher_bucket_kms_key_name` | `""` | Optional Cloud KMS CryptoKey resource names for CMEK encryption when `constraints/gcp.restrictNonCmekServices` is enforced |
| `enable_vpc_flow_logs` / `enable_nat_logging` | `false` | Enables VPC Flow Logs on the custom Hub subnet and Cloud NAT error logging |

### Stage 02 Optional Cloud Run IAP Proxy (`deploy/02-factory-runtime/lite-vm/iap_proxy.tf`)

To expose the Scion Hub Web UI over HTTPS without opening SSH tunnels or adding a public IP to the Hub VM, build the pinned upstream `GoogleCloudPlatform/scion` `extras/cloudrun-iap-proxy` image into your Hub Artifact Registry and enable `enable_iap_proxy = true` in Stage 02 (`lite-vm`):

- Uses native Cloud Run IAP (`iap_enabled = true`, `launch_stage = "BETA"`) over Direct VPC Egress to `http://<hub_internal_ip>:8080`, granting `roles/run.invoker` exclusively to `service-<HUB_NUM>@gcp-sa-iap.iam.gserviceaccount.com` (**zero `allUsers` window**, compliant with `constraints/iam.allowedPolicyMemberDomains`).
- Binds `roles/iap.httpsResourceAccessor` strictly to `iap_proxy_members` (`user:`, `group:`, `serviceAccount:`, or `domain:`) plus optional zero-project-role `hub_admin_sa_email` (`<prefix>-hub-admin@`, appended to `server.hub.admin_emails` for admission only in Scion `v0.5.0`) and configures `server.auth` (`mode: proxy`, `provider: iap`, deterministic `iap.audience`) inside `cloud-init.tftpl`.
- Uses the zero-project-role `iap_proxy_sa_email` and `hub_admin_sa_email` already provisioned by Stage 01 and `fde-factory prereqs --enable-iap-proxy`, enabling headless Stage 03 and `doctor` runs via `--auth-mode iap-sa` (`signJwt` + `Proxy-Authorization`, Issue `#53`) after the one-time fresh-install `scion admin promote` step on the Hub VM (see [docs/UPGRADE_AND_MAINTENANCE.md §10.2](../docs/UPGRADE_AND_MAINTENANCE.md#102-preflight-hub_admin-sa-admission-vs-promotion-and-opt-out)).

---

## 4. Stage 03 Canonical Execution Sequence

For the complete copy-paste command runbook from Stage 01 through teardown (using the default IAP SSH tunnel + `SCION_HUB_TOKEN` human Day-1 path, plus `stage-release-kit.sh --mode rebuild` auto-reading pinned `@sha256:` digests from `compat.yaml`), follow **[docs/HANDS_ON_WALKTHROUGH.md](../docs/HANDS_ON_WALKTHROUGH.md)** (Steps D–F). For headless Cloud Run IAP (`--auth-mode iap-sa`) and `1 Hub → N Factories` Phase A/Phase B separation rules, see **[docs/PLATFORM_HUB_SETUP.md](../docs/PLATFORM_HUB_SETUP.md)**.

Summary order:
1. **Stage images (`stage-release-kit.sh --mode rebuild`):** builds `<pack>-runtime` and `<pack>-antigravity-runtime` (plus `--with-claude` when needed) from `compat.yaml` `@sha256:` digests and stamps pushed digests into the Release Kit.
2. **Phase A (`bootstrap-hub-project.sh platform-init`, 1× per Hub):** locks Hub-global governance, `gcp_iam_deny_unknown_policy` from `--stage02-outputs`, lifecycle, Tokenomics, and telemetry.
3. **Phase B (`preflight` → `apply --dry-run` → `apply`, N× per factory):** reconciles per-repo skills, templates, SAs, token budgets, Coordinator (`--never-suspend`), and default `daily-kaizen`.

### Production HA GKE (Upstream Scion)

For high-availability multi-replica GKE Hubs, deploy the official upstream `GoogleCloudPlatform/scion` stacks directly (pinned to `v0.5.0` from `compat.yaml`):

- **Helm chart:** `https://github.com/GoogleCloudPlatform/scion/tree/v0.5.0/deploy/helm/scion-hub`
- **Terraform hub-gke:** `git::https://github.com/GoogleCloudPlatform/scion.git//deploy/terraform/configurations/hub-gke?ref=v0.5.0`
- **Non-root GKE Hub image spec:** `https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/image-build/cloudbuild-hub-gke.yaml`

Apply the same security and observability posture as `lite-vm`: `gcp_iam_check_mode=enforce`, `default_gcp_identity_mode=block`, `default_agent_role=baseline`, `SCION_CLOUD_LOGGING=true` (so the Hub writes `scion-server`, `scion-messages`, `scion-artifacts`, `scion_request_log`, and `scion-analytics` to Cloud Logging for the Web UI Logs tab), in-cluster TLS, ReadWriteMany StorageClass (`scion-filestore-rwx`), dedicated Workload Identity KSAs (`factory-coordinator`, `factory-worker`, `pack-deployer`, `pack-evaluator`; keep `sandbox-janitor` excluded from agent pods), and remember that Workload Identity bindings propagate in 1-5 min (retry for up to 5 min after binding).

- **HA GKE Networking (New VPC or Customer-Supplied Existing / Shared VPC):** Generate a tailored network checklist via `fde-factory prereqs --runtime ha-gke [--existing-subnet]`. Whether using a new VPC or a customer-supplied existing/Shared VPC, the target subnet must be VPC-native with **two secondary IP ranges** (Pods and Services), Private Google Access, and outbound egress (Cloud NAT or corporate proxy) for private nodes (note: Stage 01's default custom subnet creates a base `/20` with zero secondary ranges, so supply a VPC-native subnet via `--existing-subnet` or add secondary ranges alongside upstream `hub-gke`). Point the Filestore CSI `StorageClass` `parameters.network` to the non-default VPC (`<vpc_name>` or `projects/<host-project>/global/networks/<vpc>` for Shared VPC, since Stage 01 `vpc_name` is `null` when `create_custom_vpc = false`), enable `--enable-dns-access` or Master Authorized Networks, add Private Services Access peering (`servicenetworking.googleapis.com`) if using Private IP Cloud SQL Postgres or Filestore Enterprise, and — in Shared VPC — attach the Hub project as a Shared VPC Service Project (`gcloud compute shared-vpc associated-projects add`), create ingress firewalls in the Host Project, and grant `roles/compute.networkUser` (subnet + secondary ranges) to the Stage 02 executor and Hub GKE Service Agent plus `roles/container.hostServiceAgentUser` on the Host Project. See [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md §5](../docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md#5-rede-acesso-entrega-de-imagens-github-e-modelos-vertex-ai) and [ENTERPRISE_PREREQUISITES.md §2](ENTERPRISE_PREREQUISITES.md#2-network-administrators-custom-vpc-existing--shared-vpc-and-ha-gke).

#### Portable External Delta Watcher on HA GKE (`deploy/modules/delta-watcher`)

Both `lite-vm` and HA GKE share the same Cloud Run v2 Job module (`deploy/modules/delta-watcher`, zero exposed HTTP port). On HA GKE, point `hub_internal_url` at the GKE Scion Hub Internal Load Balancer inside the same VPC:

```hcl
module "delta_watcher" {
  source                     = "./deploy/modules/delta-watcher"
  hub_project_id             = var.hub_project_id
  region                     = var.region
  name_prefix                = var.name_prefix
  subnet_self_link           = var.subnet_self_link
  hub_internal_url           = "https://<gke-hub-ilb-ip-or-dns>:443"
  delta_watcher_image        = var.delta_watcher_image        # @sha256: pinned
  delta_watcher_sa_email     = var.delta_watcher_sa_email     # from Stage 01
  delta_watcher_state_bucket = var.delta_watcher_state_bucket # from Stage 01
  delta_watcher_tracker_repo = "org/repo"
}
```
