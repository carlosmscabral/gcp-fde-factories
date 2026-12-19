"""Markdown and bundle renderers for `fde-factory prereqs` and `/grill-me` summary.

Formats team-segmented enterprise GCP access requests (`gcp-access-request.md`) and
compact Blueprint Summary subsections from `scripts/lib/prereqs_generator.py` plans.
"""
from __future__ import annotations

import pathlib
import sys
from typing import Any

from scripts.lib.prereqs_generator import generate_prereqs_plan
from scripts.lib.prereqs_tfvars import (
    render_stage01_delta_tfvars,
    render_stage01_tfvars,
    render_stage02_tfvars,
    sanitize_comment,
)


def _project_label(project_var: str, projects: dict[str, str]) -> str:
    """Maps Terraform project variable names to short role labels and IDs."""
    key = project_var.replace("_project_id", "")
    pid = projects.get(key) or project_var
    return f"{key} (`{pid}`)"


def render_access_request_markdown(plan: dict[str, Any]) -> str:
    """Renders a team-segmented `gcp-access-request.md` ticket ready for customer SecOps review."""
    ident = plan["identity"]
    flags = plan["stage01_toggles"]
    apis = plan["apis_by_project"]
    sas = plan["service_accounts"]
    roles = plan["custom_roles"]
    policies = plan["org_policies"]
    finops = plan["finops_and_licensing"]
    gh_ci = plan.get("github_ci")
    projects = ident["projects"]
    clean_slug = sanitize_comment(ident["slug"])

    lines = [
        f"# Enterprise GCP Access & Prerequisites Request (`{clean_slug}`)",
        "",
        f"- **Pack:** `{ident['pack']}` | **Mode:** `{ident['mode']}` | **Deploy Target:** `{ident['deploy_target']}` | **CI Gate:** `{ident.get('resolved_ci_gate', 'verdict-gate')}` | **Diversity:** `{ident['diversity_profile']}`",
        f"- **Topology:** `{ident['topology']}` | **Runtime:** `{ident['runtime']}` | **Region:** `{ident['region']}` | **Zone:** `{ident['zone']}` | **Prefix:** `{ident['name_prefix']}`",
        f"- **Target Projects:** hub `{projects['hub']}` | inference `{projects['inference']}` | sandbox `{projects['sandbox'] or '(disabled)'}`",
    ]
    if ident["existing_hub"]:
        lines.extend([
            "",
            "> **Shared Hub (`existing_hub: true`):** Stage 01 and Stage 02 run only when attaching new capabilities or repositories to the existing Landing Zone. Run `fde-factory doctor --mode delta` to compute exact incremental changes.",
        ])
    for warn_line in plan.get("warnings") or []:
        lines.append(f"> **Note:** {sanitize_comment(str(warn_line))}")

    lines.extend([
        "",
        "## 1. IAM & SecOps",
        "",
        f"### Service Accounts ({len(sas)} required)",
        "| Account ID | Project | Terraform Source | Purpose |",
        "| :--- | :--- | :--- | :--- |",
    ])
    for sa in sas:
        acc_id = sa["account_id"].replace("${var.name_prefix}", ident["name_prefix"])
        lines.append(
            f"| `{acc_id}` | {_project_label(sa['project_var'], projects)} | `{sa['tf_file']}` | {sa['display_name']} |"
        )

    lines.extend([
        "",
        f"### Least-Privilege Custom Roles ({len(roles)} required, zero wildcards)",
        "| Role ID | Project | Permissions | Terraform Source | Purpose |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ])
    for role in roles:
        lines.append(
            f"| `{role['role_id']}` | {_project_label(role['project_var'], projects)} | `{role['permission_count']}` | `{role['tf_file']}` | {role['title']} |"
        )

    iap_or_dw = bool(flags["enable_delta_watcher"] or (plan.get("iap_proxy") or {}).get("enabled"))
    stage01_roles = [
        "`Project IAM Admin`",
        "`Service Account Admin`",
        "`Role Administrator`",
        "`Service Usage Admin`",
        "`Artifact Registry Admin`",
        "`Storage Admin`",
    ]
    stage01_notes: list[str] = []
    if flags["create_custom_vpc"]:
        stage01_roles.extend(["`Compute Network Admin`", "`Compute Security Admin`"])
        stage01_notes.append(
            "network and firewall roles are not required if the customer supplies an existing subnet via `create_custom_vpc = false`"
        )
    else:
        stage01_notes.append(
            "`Compute Network Admin` and `Compute Security Admin` are not required because Stage 01 creates zero VPC, Router, NAT, or firewall resources"
        )
    if flags["enable_delta_watcher"] and str(flags.get("delta_watcher_token_secret_id") or "").strip():
        stage01_roles.append("`Secret Manager Admin` (Hub)")
    if flags["enable_github_wif"]:
        stage01_roles.append("`Workload Identity Pool Admin` (Sandbox)")
    if str(flags.get("existing_inference_predict_role_id") or "").strip():
        stage01_notes.append(
            f"`Role Administrator` is not required on `inference_project_id` because Stage 01 binds existing custom role `{flags['existing_inference_predict_role_id']}`"
        )
    stage01_role_str = " + ".join(stage01_roles)
    stage01_note_str = f" ({'. '.join(stage01_notes)})" if stage01_notes else ""

    shared_vpc_stage02_note = (
        " plus `roles/compute.networkUser` on the Shared VPC host subnet for the Stage 02 executor"
        if not flags["create_custom_vpc"]
        else ""
    )
    stage02_extra_parts: list[str] = []
    stage02_act_as: list[str] = []
    if flags.get("enable_delta_watcher"):
        stage02_act_as.append("`delta-watcher` SA")
    if flags.get("enable_scheduled_janitor"):
        stage02_act_as.append("`sandbox-janitor` SA")
    if stage02_act_as:
        stage02_extra_parts.append(
            f"plus `Cloud Run Admin`, `Cloud Scheduler Admin`, and `roles/iam.serviceAccountUser` (`iam.serviceAccounts.actAs`) on {', '.join(stage02_act_as)}"
        )
    stage02_extra_note = f" ({'; '.join(stage02_extra_parts)})" if stage02_extra_parts else ""
    if ident["runtime"] == "ha-gke":
        stage02_roles_line = (
            "- **Stage 02 (Upstream Scion HA GKE, Platform):** `Kubernetes Engine Admin` + GKE cluster/ingress network permissions for the upstream Scion Helm or Terraform `hub-gke` stack"
            + shared_vpc_stage02_note
            + stage02_extra_note
            + "."
        )
    else:
        stage02_roles_line = (
            "- **Stage 02 (`02-factory-runtime`, Platform):** `Compute Admin`"
            + shared_vpc_stage02_note
            + stage02_extra_note
            + "."
        )

    lines.extend([
        "",
        "### Bootstrap Executor Roles by Stage",
        f"- **Stage 01 (`01-landing-zone`, Platform / SecOps):** Temporary project `Owner`, or {stage01_role_str}{stage01_note_str}.",
        stage02_roles_line,
        "- **Stage 03 (`03-hub-bootstrap`, Customer Operator):** Hub Admin + `roles/iam.serviceAccountUser` on assignable SAs (`factory_operator_members`) + `roles/cloudbuild.builds.editor` (when using `--mode rebuild`).",
        "",
        "### Applicable Organization Policies",
        "| Constraint | Projects | Compatible by Design? | Minimum Exception | Zero-Relaxation Alternative |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ])
    for pol in policies:
        compat = "Yes" if pol["compatible_by_design"] else "Check / Exception"
        projs = ", ".join(pol["projects"])
        lines.append(
            f"| `constraints/{pol['constraint']}` | {projs} | {compat} | {pol['min_exception']} | {pol['zero_relaxation_alt']} |"
        )

    if flags["create_custom_vpc"]:
        vpc_option_line = (
            "- **VPC & Subnet Option:** Default provisions a dedicated non-default VPC + Cloud NAT (`create_custom_vpc = true`). "
            "Creating a new VPC is optional: the customer can supply an existing non-default subnet in the Hub project or a Shared VPC "
            "(`create_custom_vpc = false` + `existing_subnet_self_link`, or re-run `fde-factory prereqs --existing-subnet`)."
        )
    else:
        vpc_option_line = (
            "- **VPC & Subnet Option:** Customer-supplied existing VPC/subnet (`create_custom_vpc = false` + `existing_subnet_self_link`, same-project or Shared VPC). "
            "Stage 01 creates zero VPC, subnet, Cloud Router, Cloud NAT, or firewall resources."
        )

    network_lines = [
        "",
        "## 2. Network & Platform",
        "",
        vpc_option_line,
    ]
    if ident["runtime"] == "ha-gke":
        gke_new_vpc_note = (
            " Note: Stage 01's default custom subnet creates a base `/20` with zero GKE secondary ranges (Lite VM default), so either pass `--existing-subnet` (`create_custom_vpc = false`) with a VPC-native subnet or add secondary Pod and Service ranges alongside the upstream Scion `hub-gke` stack."
            if flags["create_custom_vpc"]
            else ""
        )
        network_lines.extend([
            "- **HA GKE Network Requirements (VPC-Native Subnet):** Deploy the upstream `GoogleCloudPlatform/scion` Helm or Terraform `hub-gke` stack on a VPC-native subnet with two secondary IP ranges (Pods and Services), Private Google Access, and outbound egress (Cloud NAT or corporate proxy) for private nodes with zero external IPs."
            + gke_new_vpc_note,
            "- **HA GKE Control Plane, Storage & TLS:** Enable private control-plane access (`--enable-dns-access` or Master Authorized Networks), terminate in-cluster HTTPS/TLS (`hub_transport_policy` rejects plain `http://`), point the Filestore CSI `ReadWriteMany` StorageClass `parameters.network` to the non-default VPC (`<vpc_name>` or `projects/<host-project>/global/networks/<vpc>` for Shared VPC, never `default`), and configure Private Services Access peering (`servicenetworking.googleapis.com`) when using Private IP Cloud SQL Postgres or Filestore Enterprise.",
        ])
        if flags["enable_delta_watcher"]:
            network_lines.append(
                "- **HA GKE Delta Watcher Reachability:** Expose the Scion Hub on a VPC-internal HTTPS Load Balancer (`:443`, requiring a regional proxy-only subnet for Regional Internal Application LB) reachable from `deploy/modules/delta-watcher` via Direct VPC Egress."
            )
        if not flags["create_custom_vpc"]:
            dw_sa_note = (
                " and grant `roles/compute.networkUser` to the Cloud Run Service Agent (`service-<HUB_NUM>@serverless-robot-prod.iam.gserviceaccount.com`) plus the Cloud Run deployer"
                if flags["enable_delta_watcher"]
                else ""
            )
            network_lines.append(
                "- **Customer Shared VPC Checklist (Host Project):** Attach the Hub project as a Shared VPC Service Project (`gcloud compute shared-vpc associated-projects add <HUB_PROJECT_ID> --host-project=<HOST_PROJECT_ID>`), create required ingress firewalls in the Host Project, and grant `roles/compute.networkUser` on the subnet and secondary ranges plus `roles/container.hostServiceAgentUser` on the Host Project to the Stage 02 executor, Hub project GKE Service Agent (`service-<HUB_NUM>@container-engine-robot.iam.gserviceaccount.com`), and Google APIs Service Agent"
                + dw_sa_note
                + "."
            )
        network_lines.append(
            "- **Additional Upstream HA GKE Hub APIs (Outside Stage 01):** Enable `container.googleapis.com`, `file.googleapis.com` (Filestore CSI), and optionally `sqladmin.googleapis.com` + `servicenetworking.googleapis.com` (Private IP Cloud SQL Postgres) on the Hub project."
        )
    else:
        port_8080_note = (
            " and TCP `8080` from the subnet CIDR (Cloud Run Direct VPC Egress for IAP Proxy / Delta Watcher)."
            if iap_or_dw
            else " (plus TCP `8080` from the subnet CIDR if `enable_iap_proxy` or `enable_delta_watcher` is enabled later)."
        )
        network_lines.append(
            f"- **Lite VM Network Requirements (Zero External Hub IP):** Private Google Access + outbound egress (Cloud NAT or corporate proxy) on the Hub subnet, plus ingress firewall targeting tag `{ident['name_prefix']}-hub` for TCP `22` from `35.235.240.0/20` (IAP SSH){port_8080_note}"
        )
        if not flags["create_custom_vpc"]:
            cr_sa_note = (
                " and to the Cloud Run Service Agent (`service-<HUB_NUM>@serverless-robot-prod.iam.gserviceaccount.com`) plus the Cloud Run deployer."
                if iap_or_dw
                else " (and to the Cloud Run Service Agent plus Cloud Run deployer if `enable_iap_proxy` or `enable_delta_watcher` is enabled)."
            )
            network_lines.append(
                "- **Customer-Supplied Subnet & Shared VPC Checklist:** Confirm the existing subnet provides Private Google Access, outbound NAT/proxy egress, and the ingress firewall rules above (created in the Host Project when using Shared VPC). If the subnet lives in a Shared VPC Host Project, attach the Hub project as a Shared VPC Service Project (`gcloud compute shared-vpc associated-projects add <HUB_PROJECT_ID> --host-project=<HOST_PROJECT_ID>`) and grant `roles/compute.networkUser` on that subnet to the Stage 02 Terraform executor, Hub project Compute Engine / Google APIs service agents"
                + cr_sa_note
            )
    if ident["runtime"] == "ha-gke":
        triggers_line = (
            "- **Conditional Platform Triggers:** Shielded GKE node flags (`--enable-shielded-nodes --shielded-secure-boot --shielded-integrity-monitoring` if `requireShieldedVm`), "
            "Cloud KMS keys (`staging_bucket_kms_key_name` plus CMEK on GKE disks/Filestore/Cloud SQL if `restrictNonCmekServices`), "
            "private Cloud Build worker pool or `--mode mirror` (if `allowedWorkerPools`), and VPC-SC ingress/egress rules when perimeterized."
        )
    else:
        triggers_line = (
            "- **Conditional Platform Triggers:** `boot_image` (if `trustedImageProjects`), Cloud KMS keys (`staging_bucket_kms_key_name` / `boot_disk_kms_key_self_link` if `restrictNonCmekServices`), "
            "private Cloud Build worker pool or `--mode mirror` (if `allowedWorkerPools`), and VPC-SC ingress/egress rules when perimeterized."
        )
    network_lines.extend([
        triggers_line,
        "",
        "### Required Google Cloud APIs by Project",
        f"- **Hub (`{projects['hub']}`, {len(apis['hub'])} APIs):** {', '.join(f'`{a}`' for a in apis['hub'])}",
        f"- **Inference (`{projects['inference']}`, {len(apis['inference'])} APIs):** {', '.join(f'`{a}`' for a in apis['inference'])}",
    ])
    lines.extend(network_lines)
    if flags["enable_sandbox_project"]:
        lines.append(
            f"- **Sandbox (`{projects['sandbox']}`, {len(apis['sandbox'])} APIs):** {', '.join(f'`{a}`' for a in apis['sandbox'])}"
        )
    else:
        lines.append("- **Sandbox:** Disabled (`enable_sandbox_project = false`). Cloud Build staging bucket lives in Hub.")

    if any(finops.values()):
        lines.extend(["", "## 3. FinOps & Licensing"])
        if finops.get("native_token_budgets_guidance") or finops.get("tpm_quota_guidance"):
            lines.append("- **Native Scion Token Budgets & FinOps (`ADR-021`, `ADR-026`):** Real-time run caps (`default_max_*`) and project token budgets (`limits.token_budgets`) run natively in Scion without Stage 01 Cloud Billing Budgets or Billing Account IAM. USD figures reported in PR comments and Kaizen snapshots are public-list estimates only (`public_list_estimate_not_invoice`). Customer FinOps retains Billing Account USD budget governance and optional Vertex AI TPM quotas on `inference_project_id`.")
        if finops["model_garden_partner_opt_in"]:
            lines.append(
                f"- **Vertex AI Model Garden Partner Opt-In (Recommended `cross-vendor`):** Customer must enable Anthropic Claude in Model Garden on `{projects['inference']}` and allow `constraints/vertexai.allowedModels` (`publishers/anthropic/models/*`) plus `constraints/vertexai.allowedPartnerModelFeatures`. Verify live at zero token cost via `fde-factory doctor --mode pre-hub --inference-project {projects['inference']}`. If partner models are prohibited, switch explicitly to `diversity_profile: cross-model` (1P Vertex AI Gemini `extra-large` vs `medium`, zero hardcoded model IDs)."
            )
        if finops["gemini_enterprise_license"]:
            lines.append("- **Gemini Enterprise License (Active `ge_manifest.json`):** Assign an active `billingAccountLicenseConfig` (`enableLicenseAutoRegister=true` or caller seat) to `sandbox_project_id` and run `ge_export.py preflight`.")
        elif finops.get("gemini_enterprise_optional"):
            lines.append("- **Gemini Enterprise License (Optional):** Required only if this ADK repository opts into Gemini Enterprise registration via `ge_manifest.json`. Standalone ADK agents (`adk eval`, Cloud Run, GKE, or optional Agent Engine) require zero Gemini Enterprise licenses.")

    hygiene_checks = list(
        (gh_ci.get("recommended_hygiene_checks") if isinstance(gh_ci, dict) else None)
        or ident.get("recommended_hygiene_checks")
        or []
    )
    hygiene_line = ""
    if hygiene_checks:
        checks_str = ", ".join(f"`{c}`" for c in hygiene_checks)
        mq_note = " Note: `require-mini-spec` does not trigger on `merge_group` merge queues." if "require-mini-spec" in hygiene_checks else ""
        hygiene_line = (
            f"- **Optional PR Hygiene Checks (Ruleset Guidance):** Add {checks_str} as required status checks "
            f"paired with `CODEOWNERS` or `verdict-gate` to enforce them (otherwise advisory only).{mq_note}"
        )
    if gh_ci:
        ruleset_str = ", ".join(f"`{s}`" for s in (gh_ci.get("ruleset_settings") or []))
        lines.extend([
            "",
            "## 4. GitHub & CI (Keyless WIF)",
            f"- **Repository Scope (`enable_github_wif = true`):** `{gh_ci['repository']}`",
            f"- **Required Repository Variables:** {', '.join(f'`{v}`' for v in gh_ci['required_variables'])}",
            *(["- **Optional Monorepo Variables:** " + ", ".join(f"`{v}`" for v in gh_ci["optional_variables"])] if gh_ci.get("optional_variables") else []),
            f"- **Branch Protection & CODEOWNERS (SHA-Bound):** Configure a GitHub Ruleset on the default branch with {ruleset_str} protecting {', '.join(f'`{p}`' for p in gh_ci['protected_paths'])}. Keep the Hub GitHub App or PAT without `workflows: write` (`workflow` OAuth scope) so agents cannot push `.github/workflows/` edits directly.",
            *([hygiene_line] if hygiene_line else []),
        ])
    elif ident.get("resolved_ci_gate") in ("l1-only", "none"):
        preserved_line = (
            "- **Existing WIF Pool Preserved:** Stage 01 keeps `enable_github_wif = true` to avoid deleting the existing pool "
            "(30-day ID reservation). Keep `github_repository` and `github_repositories` unchanged and do not enroll this repository."
            if ident.get("wif_pool_preserved_only")
            else ""
        )
        lines.extend([
            "",
            "## 4. GitHub & CI (Lightweight / No WIF)",
            f"- **Resolved CI Gate (`{ident.get('resolved_ci_gate')}`):** Zero GitHub Actions WIF pool, zero Evaluator/Janitor CI variables, and zero Stage 01 WIF IAM roles are required for this repository. Protect `.github/**`, `.github/CODEOWNERS`, and `.factory/**` with a SHA-bound GitHub Ruleset (`dismiss_stale_reviews_on_push`, `require_last_push_approval`, `require_code_owner_review`).",
            *([preserved_line] if preserved_line else []),
            *([hygiene_line] if hygiene_line else []),
        ])

    return "\n".join(lines) + "\n"


def render_compact_prereqs_lines(plan: dict[str, Any], *, is_topology_estimate: bool = False) -> list[str]:
    """Renders a concise 5-line GCP prerequisites summary for `/grill-me` Blueprint Summary."""
    ident, flags, apis = plan["identity"], plan["stage01_toggles"], plan["apis_by_project"]
    roles = ", ".join(r["role_id"] for r in plan["custom_roles"])
    default_note = " (defaults: runtime=lite-vm, janitor=on-with-sandbox)" if ident.get("using_default_runtime_and_janitor") else ""
    packs_hcl = "[" + ", ".join(f'"{p}"' for p in (flags.get("packs") or [])) + "]"
    est_suffix = (
        " — estimate only, run `fde-factory prereqs --topology <1-project|2-project|3-project|no-sandbox>` for exact counts"
        if is_topology_estimate
        else ""
    )
    lines = [
        f"- **Topology & Toggles{default_note}:** `{ident['topology']}` (`enable_sandbox_project={str(flags['enable_sandbox_project']).lower()}`, `packs={packs_hcl}`{est_suffix})",
        f"- **Least-Privilege IAM Footprint{' (estimate)' if is_topology_estimate else ''}:** `{len(plan['service_accounts'])}` SAs | `{len(plan['custom_roles'])}` Custom Roles ({roles}) | `{len(plan['org_policies'])}` Org Policies tracked",
        f"- **API Footprint{' (estimate)' if is_topology_estimate else ''}:** hub `{len(apis['hub'])}` | inference `{len(apis['inference'])}` | sandbox `{len(apis['sandbox'])}`",
        f"- **Conditional Opt-Ins:** `enable_github_wif={str(flags['enable_github_wif']).lower()}` | `enable_delta_watcher={str(flags['enable_delta_watcher']).lower()}` | `enable_scheduled_janitor={str(flags['enable_scheduled_janitor']).lower()}`",
    ]
    if ident["existing_hub"]:
        lines.append("- **Shared-Hub Delta:** Run `fde-factory doctor --mode delta --landing-zone <outputs.json> --profile <factory.yaml>` to check incremental Stage 01/02 requirements.")
    else:
        lines.append("- **Access Request Pack:** Run `fde-factory prereqs --profile <draft.yaml> --topology <1-project|2-project|3-project|no-sandbox> [--existing-subnet] [--runtime lite-vm|ha-gke] [--existing-inference-predict-role <ROLE_ID>] --out-dir ./prereqs` to generate `gcp-access-request.md` and `stage01.suggested.tfvars` (new VPC is optional).")
    return lines


def build_summary_gcp_prerequisites(
    catalog_root: pathlib.Path,
    effective: dict[str, Any],
    existing_hub: bool,
) -> tuple[dict[str, Any] | None, str | None]:
    """Builds optional Blueprint Summary GCP prerequisite metadata without failing `/grill-me`."""
    if not (catalog_root / "deploy" / "01-landing-zone").is_dir():
        return None, None
    try:
        prereq_plan = generate_prereqs_plan(catalog_root, effective)
    except ValueError as exc:
        return None, f"gcp_prerequisites unavailable: {exc}"
    flags = prereq_plan["stage01_toggles"]
    return {
        "topology": prereq_plan["identity"]["topology"],
        "enable_sandbox_project": bool(flags["enable_sandbox_project"]),
        "sa_count": len(prereq_plan["service_accounts"]),
        "custom_role_names": [r["role_id"] for r in prereq_plan["custom_roles"]],
        "api_counts": {k: len(v) for k, v in prereq_plan["apis_by_project"].items()},
        "suggested_toggles": {
            "enable_gecx_sandbox_roles": bool(flags["enable_gecx_sandbox_roles"]),
            "enable_adk_sandbox_roles": bool(flags["enable_adk_sandbox_roles"]),
            "enable_generic_sandbox_roles": bool(flags["enable_generic_sandbox_roles"]),
            "enable_github_wif": bool(flags["enable_github_wif"]),
            "enable_delta_watcher": bool(flags["enable_delta_watcher"]),
        },
        "org_policy_watch_count": len(prereq_plan["org_policies"]),
        "existing_hub": existing_hub,
        "topology_is_estimate": True,
        "compact_lines": render_compact_prereqs_lines(prereq_plan, is_topology_estimate=True),
        "prereqs_cli_hint": "fde-factory prereqs --profile <draft.yaml> --topology <1-project|2-project|3-project|no-sandbox> [--existing-subnet] [--runtime lite-vm|ha-gke] [--existing-inference-predict-role <ROLE_ID>] --out-dir ./prereqs",
    }, None


def write_prereqs_bundle(plan: dict[str, Any], out_dir: pathlib.Path) -> list[str]:
    """Writes `gcp-access-request.md` and mode-matching `tfvars`, removing stale opposite-mode tfvars (P2-12, L5)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if plan["identity"].get("existing_hub"):
        delta_txt = render_stage01_delta_tfvars(plan)
        files = {
            "gcp-access-request.md": render_access_request_markdown(plan),
            "stage01.delta.tfvars": delta_txt,
            "stage01.suggested.tfvars": delta_txt,
        }
        # Remove stale Stage 02 tfvars left from a prior dedicated-Hub prereqs run in the same out_dir (P2-12).
        stale_files: tuple[str, ...] = ("stage02.suggested.tfvars",)
    elif plan["identity"].get("runtime") == "ha-gke":
        # HA GKE deploys via the upstream Scion Helm/Terraform stack rather than Stage 02 lite-vm tfvars.
        files = {
            "gcp-access-request.md": render_access_request_markdown(plan),
            "stage01.suggested.tfvars": render_stage01_tfvars(plan),
        }
        stale_files = ("stage01.delta.tfvars", "stage02.suggested.tfvars")
    else:
        files = {
            "gcp-access-request.md": render_access_request_markdown(plan),
            "stage01.suggested.tfvars": render_stage01_tfvars(plan),
            "stage02.suggested.tfvars": render_stage02_tfvars(plan),
        }
        stale_files = ("stage01.delta.tfvars",)
    for stale_name in stale_files:
        stale_path = out_dir / stale_name
        if stale_path.is_symlink():
            print(f"WARNING: Skipping symlinked stale file in prereqs out_dir: {stale_path}", file=sys.stderr)
        elif stale_path.is_file():
            stale_path.unlink()
    written: list[str] = []
    for fname, content in files.items():
        target = out_dir / fname
        if target.is_symlink():
            raise ValueError(f"Refusing to write through symlinked prereqs output path: {target}")
        target.write_text(content, encoding="utf-8")
        written.append(str(target))
    return written
