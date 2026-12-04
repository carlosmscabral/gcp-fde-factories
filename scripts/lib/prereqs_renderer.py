"""Markdown and bundle renderers for `fde-factory prereqs` and `/grill-me` summary.

Formats team-segmented enterprise GCP access requests (`gcp-access-request.md`) and
compact Blueprint Summary subsections from `scripts/lib/prereqs_generator.py` plans.
"""
from __future__ import annotations

import pathlib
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
        f"- **Pack:** `{ident['pack']}` | **Mode:** `{ident['mode']}` | **Deploy Target:** `{ident['deploy_target']}` | **Diversity:** `{ident['diversity_profile']}`",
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

    lines.extend([
        "",
        "### Bootstrap Executor Roles by Stage",
        "- **Stage 01 (`01-landing-zone`, Platform / SecOps):** Temporary project `Owner`, or `Project IAM Admin` + `Service Account Admin` + `Role Administrator` + `Service Usage Admin` + `Compute Network Admin` + `Artifact Registry Admin` + `Storage Admin`.",
        "- **Stage 02 (`02-factory-runtime`, Platform):** `Compute Admin` (plus `Cloud Run Admin` / `Cloud Scheduler Admin` when `enable_delta_watcher` or `enable_scheduled_janitor` is enabled).",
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

    lines.extend([
        "",
        "## 2. Network & Platform",
        "",
        f"- **VPC & Ingress:** {'Dedicated non-default VPC + Cloud NAT' if flags['create_custom_vpc'] else 'Customer Shared VPC (`create_custom_vpc = false`)'}. IAP TCP forwarding `35.235.240.0/20` port `22`. Zero external Hub VM IP.",
        f"- **Conditional Platform Triggers:** `boot_image` (if `trustedImageProjects`), Cloud KMS keys (`staging_bucket_kms_key_name` / `boot_disk_kms_key_self_link` if `restrictNonCmekServices`), private Cloud Build worker pool or `--mode mirror` (if `allowedWorkerPools`), and VPC-SC ingress/egress rules when perimeterized.",
        "",
        "### Required Google Cloud APIs by Project",
        f"- **Hub (`{projects['hub']}`, {len(apis['hub'])} APIs):** {', '.join(f'`{a}`' for a in apis['hub'])}",
        f"- **Inference (`{projects['inference']}`, {len(apis['inference'])} APIs):** {', '.join(f'`{a}`' for a in apis['inference'])}",
    ])
    if flags["enable_sandbox_project"]:
        lines.append(
            f"- **Sandbox (`{projects['sandbox']}`, {len(apis['sandbox'])} APIs):** {', '.join(f'`{a}`' for a in apis['sandbox'])}"
        )
    else:
        lines.append("- **Sandbox:** Disabled (`enable_sandbox_project = false`). Cloud Build staging bucket lives in Hub.")

    bq_plan = plan.get("bigquery_analytics")
    if isinstance(bq_plan, dict):
        lines.extend([
            "",
            "### BigQuery Analytical Plane (Opt-In, ADR-024)",
            f"- **Dataset & Location:** `{projects['hub']}.{bq_plan['dataset_id']}` in `{bq_plan['location']}` (honors `constraints/gcp.resourceLocations`).",
            f"- **Additive Dataset IAM (`INV-02`, `INV-23`):** `{bq_plan['writer_sa_account_id']}@{projects['hub']}.iam.gserviceaccount.com` holds `{bq_plan['writer_custom_role_id']}` (no delete) on the 4 core tables, `roles/bigquery.dataEditor` strictly on `{bq_plan['staging_dataset_id']}`, `roles/bigquery.jobUser`, and `roles/serviceusage.serviceUsageConsumer`. Agent SAs (`worker`, `coordinator`, `deployer`, `eval`, `janitor`) hold zero BigQuery write permissions.",
            f"- **Cross-Project `kaizen_viewer` & PO Viewers:** `analytics_viewer_members` receive `roles/bigquery.dataViewer` and `roles/bigquery.jobUser`. When `enable_kaizen_gcp_obs = true`, `kaizen_viewer` receives `roles/bigquery.dataViewer`, `roles/bigquery.jobUser`, and `roles/serviceusage.serviceUsageConsumer` on `hub_project_id`.",
            f"- **CMEK & VPC-SC:** Optional `bigquery_kms_key_name` grants `{bq_plan['cmek_service_agent_role']}` to the BigQuery service agent and requires `constraints/gcp.restrictCmekCryptoKeyProjects` alignment. {bq_plan['vpc_sc_guidance']}",
        ])

    if any(finops.values()):
        lines.extend(["", "## 3. FinOps & Licensing"])
        if finops.get("native_token_budgets_guidance") or finops.get("tpm_quota_guidance"):
            lines.append("- **Native Scion Token Budgets & FinOps (`ADR-021`, `ADR-026`):** Real-time run caps (`default_max_*`) and project token budgets (`limits.token_budgets`) run natively in Scion without Stage 01 Cloud Billing Budgets or Billing Account IAM. USD figures reported in PR comments, Kaizen snapshots, and BigQuery are public-list estimates only (`public_list_estimate_not_invoice`). Customer FinOps retains Billing Account USD budget governance and optional Vertex AI TPM quotas on `inference_project_id`.")
        if finops["model_garden_partner_opt_in"]:
            lines.append(
                f"- **Vertex AI Model Garden Partner Opt-In (Recommended `cross-vendor`):** Customer must enable Anthropic Claude in Model Garden on `{projects['inference']}` and allow `constraints/vertexai.allowedModels` (`publishers/anthropic/models/*`) plus `constraints/vertexai.allowedPartnerModelFeatures`. Verify live at zero token cost via `fde-factory doctor --mode pre-hub --inference-project {projects['inference']}`. If partner models are prohibited, switch explicitly to `diversity_profile: cross-model` (1P Vertex AI Gemini `extra-large` vs `medium`, zero hardcoded model IDs)."
            )
        if finops["gemini_enterprise_license"]:
            lines.append("- **Gemini Enterprise License:** Assign an active `billingAccountLicenseConfig` (`enableLicenseAutoRegister=true` or caller seat) to `sandbox_project_id` and run `ge_export.py preflight`.")

    if gh_ci:
        lines.extend([
            "",
            "## 4. GitHub & CI (Keyless WIF)",
            f"- **Repository Scope (`enable_github_wif = true`):** `{gh_ci['repository']}`",
            f"- **Required Repository Variables:** {', '.join(f'`{v}`' for v in gh_ci['required_variables'])}",
            *(["- **Optional Monorepo Variables:** " + ", ".join(f"`{v}`" for v in gh_ci["optional_variables"])] if gh_ci.get("optional_variables") else []),
            f"- **Required Labels & Rulesets:** labels {', '.join(f'`{l}`' for l in gh_ci['labels'])}. Branch protection on main requires CODEOWNERS human review on {', '.join(f'`{p}`' for p in gh_ci['protected_paths'])}.",
        ])

    return "\n".join(lines) + "\n"


def render_compact_prereqs_lines(plan: dict[str, Any]) -> list[str]:
    """Renders a concise 5-line GCP prerequisites summary for `/grill-me` Blueprint Summary."""
    ident, flags, apis = plan["identity"], plan["stage01_toggles"], plan["apis_by_project"]
    roles = ", ".join(r["role_id"] for r in plan["custom_roles"])
    default_note = " (defaults: runtime=lite-vm, janitor=off)" if ident.get("using_default_runtime_and_janitor") else ""
    lines = [
        f"- **Topology & Toggles{default_note}:** `{ident['topology']}` (`enable_sandbox_project={str(flags['enable_sandbox_project']).lower()}`, `enable_gecx_sandbox_roles={str(flags['enable_gecx_sandbox_roles']).lower()}`, `enable_adk_sandbox_roles={str(flags['enable_adk_sandbox_roles']).lower()}`, `enable_generic_sandbox_roles={str(flags['enable_generic_sandbox_roles']).lower()}`)",
        f"- **Least-Privilege IAM Footprint:** `{len(plan['service_accounts'])}` SAs | `{len(plan['custom_roles'])}` Custom Roles ({roles}) | `{len(plan['org_policies'])}` Org Policies tracked",
        f"- **API Footprint:** hub `{len(apis['hub'])}` | inference `{len(apis['inference'])}` | sandbox `{len(apis['sandbox'])}`",
        f"- **Conditional Opt-Ins:** `enable_github_wif={str(flags['enable_github_wif']).lower()}` | `enable_delta_watcher={str(flags['enable_delta_watcher']).lower()}` | `enable_scheduled_janitor={str(flags['enable_scheduled_janitor']).lower()}` | `enable_kaizen_gcp_obs={str(flags['enable_kaizen_gcp_obs']).lower()}`" + (
            " | `enable_bigquery_analytics=true`" if flags.get("enable_bigquery_analytics") else ""
        ),
    ]
    if ident["existing_hub"]:
        lines.append("- **Shared-Hub Delta:** Run `fde-factory doctor --mode delta --landing-zone <outputs.json> --profile <factory.yaml>` to check incremental Stage 01/02 requirements.")
    else:
        lines.append("- **Access Request Pack:** Run `fde-factory prereqs --profile <draft.yaml> --out-dir ./prereqs` to generate `gcp-access-request.md` and `stage01.suggested.tfvars`.")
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
            "enable_kaizen_gcp_obs": bool(flags["enable_kaizen_gcp_obs"]),
            "enable_bigquery_analytics": bool(flags.get("enable_bigquery_analytics", False)),
        },
        "org_policy_watch_count": len(prereq_plan["org_policies"]),
        "existing_hub": existing_hub,
        "compact_lines": render_compact_prereqs_lines(prereq_plan),
        "prereqs_cli_hint": "fde-factory prereqs --profile <draft.yaml> --out-dir ./prereqs",
    }, None


def write_prereqs_bundle(plan: dict[str, Any], out_dir: pathlib.Path) -> list[str]:
    """Writes `gcp-access-request.md` and non-destructive `tfvars` matching Hub ownership."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if plan["identity"].get("existing_hub"):
        delta_txt = render_stage01_delta_tfvars(plan)
        files = {
            "gcp-access-request.md": render_access_request_markdown(plan),
            "stage01.delta.tfvars": delta_txt,
            "stage01.suggested.tfvars": delta_txt,
        }
    else:
        files = {
            "gcp-access-request.md": render_access_request_markdown(plan),
            "stage01.suggested.tfvars": render_stage01_tfvars(plan),
            "stage02.suggested.tfvars": render_stage02_tfvars(plan),
        }
    written: list[str] = []
    for fname, content in files.items():
        target = out_dir / fname
        target.write_text(content, encoding="utf-8")
        written.append(str(target))
    return written
