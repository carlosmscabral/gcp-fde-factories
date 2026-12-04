"""Canonical catalog of enterprise Google Cloud Organization Policy constraints.

Both the prerequisite generator and `fde-factory doctor` share this single source of truth
so documented constraints, live checks, and suggested `tfvars` overrides stay aligned.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any


@dataclass(frozen=True)
class OrgPolicySpec:
    """Describes one enterprise Organization Policy constraint and its factory remediation."""

    constraint: str
    projects: tuple[str, ...]
    trigger: str
    compatible_by_design: bool
    impact: str
    min_exception: str
    zero_relaxation_alt: str
    tfvars_hint: str

    def to_dict(self) -> dict[str, Any]:
        """Serializes this policy specification into a plain dictionary."""
        return {
            "constraint": self.constraint, "projects": list(self.projects), "trigger": self.trigger,
            "compatible_by_design": self.compatible_by_design, "impact": self.impact,
            "min_exception": self.min_exception, "zero_relaxation_alt": self.zero_relaxation_alt, "tfvars_hint": self.tfvars_hint,
        }


ENTERPRISE_ORG_POLICIES: tuple[OrgPolicySpec, ...] = (
    OrgPolicySpec(
        constraint="gcp.restrictServiceUsage",
        projects=("hub", "inference", "sandbox"),
        trigger="always",
        compatible_by_design=False,
        impact="Blocks required GCP APIs during Stage 01 Terraform apply.",
        min_exception="Allowlist only the APIs required for the selected pack on the target projects.",
        zero_relaxation_alt="None for mandatory APIs. Disable optional features when not needed.",
        tfvars_hint='List only active packs in Stage 01 var.packs (for example packs = ["adk"] or packs = ["generic"]).',
    ),
    OrgPolicySpec(
        constraint="gcp.resourceLocations",
        projects=("hub", "inference", "sandbox"),
        trigger="always",
        compatible_by_design=False,
        impact="Blocks multi-region US buckets, BigQuery datasets, multi-region CES apps, or global Vertex AI endpoints.",
        min_exception="Allow in:us-locations and global on Inference and Sandbox projects.",
        zero_relaxation_alt="Set staging_bucket_location and bigquery_location to var.region and set regional Vertex AI endpoints.",
        tfvars_hint='staging_bucket_location = "<region>", bigquery_location = "<region>", and regional harnesses.vertex_gemini_location',
    ),
    OrgPolicySpec(
        constraint="iam.disableCrossProjectServiceAccountUsage",
        projects=("hub", "inference", "sandbox"),
        trigger="cross_project",
        compatible_by_design=False,
        impact="Blocks attaching a Service Account from another project to Cloud Run or Vertex AI Agent Engine.",
        min_exception="Exempt the dedicated factory folder or project group.",
        zero_relaxation_alt="Compatible since ADR-013 for ADK (adk-runtime SA lives in sandbox). Keep 3-project topology or use 1-project topology for custom cross-project attachments.",
        tfvars_hint="Keep 3-project topology with ADR-013 adk-runtime SA, or use 1-project topology if cross-project attach is blocked.",
    ),
    OrgPolicySpec(
        constraint="iam.allowedPolicyMemberDomains",
        projects=("hub", "inference"),
        trigger="always",
        compatible_by_design=True,
        impact="Blocks non-customer-domain identities if added to project IAM or Hub IAP bindings.",
        min_exception="No exception needed when operators use customer-domain identities (Stage 01 provisions zero Billing Budget Pub/Sub IAM bindings per ADR-026).",
        zero_relaxation_alt="Operate exclusively through customer-domain principals in factory_operator_members and analytics_viewer_members.",
        tfvars_hint="Compatible by design with customer-domain principals (no Billing Budget Pub/Sub topic in Stage 01).",
    ),
    OrgPolicySpec(
        constraint="iam.workloadIdentityPoolProviders",
        projects=("sandbox",),
        trigger="github_wif",
        compatible_by_design=False,
        impact="Blocks creation of the GitHub Actions OIDC Workload Identity Provider in Sandbox.",
        min_exception="Allow https://token.actions.githubusercontent.com on the Sandbox project with attribute conditions.",
        zero_relaxation_alt="Run CI Verdict Gates on self-hosted GCP runners instead of GitHub-hosted WIF.",
        tfvars_hint="enable_github_wif = false (when using self-hosted GCP CI runners)",
    ),
    OrgPolicySpec(
        constraint="compute.trustedImageProjects",
        projects=("hub",),
        trigger="lite_vm",
        compatible_by_design=False,
        impact="Blocks default ubuntu-os-cloud/ubuntu-2204-lts VM boot image in Stage 02 lite-vm.",
        min_exception="Allow projects/ubuntu-os-cloud on the Hub project.",
        zero_relaxation_alt="Pass a customer-approved corporate Golden Image via var.boot_image in Stage 02 lite-vm.",
        tfvars_hint='boot_image = "<corporate-golden-image>" (Stage 02 lite-vm)',
    ),
    OrgPolicySpec(
        constraint="cloudbuild.allowedWorkerPools",
        projects=("hub", "sandbox"),
        trigger="always",
        compatible_by_design=False,
        impact="Blocks default Cloud Build pool executions during stage-release-kit or PR builds.",
        min_exception="Authorize the customer private Cloud Build worker pool on Hub and Sandbox.",
        zero_relaxation_alt="Deliver images with stage-release-kit.sh --mode mirror from an approved internal registry.",
        tfvars_hint="Use stage-release-kit.sh --mode mirror or configure options.pool.name.",
    ),
    OrgPolicySpec(
        constraint="gcp.restrictNonCmekServices",
        projects=("hub", "sandbox"),
        trigger="always",
        compatible_by_design=False,
        impact="Blocks VM boot disks, BigQuery analytical datasets, or GCS staging and cursor buckets without Cloud KMS keys.",
        min_exception="Permit Google-managed encryption keys strictly on ephemeral Sandbox buckets.",
        zero_relaxation_alt="Set staging_bucket_kms_key_name, delta_watcher_bucket_kms_key_name, bigquery_kms_key_name, and boot_disk_kms_key_self_link.",
        tfvars_hint='staging_bucket_kms_key_name = "<kms-key>", bigquery_kms_key_name = "<kms-key>", and boot_disk_kms_key_self_link = "<kms-key>"',
    ),
    OrgPolicySpec(
        constraint="gcp.restrictCmekCryptoKeyProjects",
        projects=("hub",),
        trigger="bigquery_cmek",
        compatible_by_design=False,
        impact="Blocks BigQuery dataset default CMEK keys hosted outside customer-approved Cloud KMS projects.",
        min_exception="Allow the dedicated Cloud KMS key project on hub_project_id when bigquery_kms_key_name is configured.",
        zero_relaxation_alt="Keep enable_bigquery_analytics = false or provision the BigQuery CMEK key inside an allowed KMS project.",
        tfvars_hint='bigquery_kms_key_name = "<kms-key-in-allowed-project>"',
    ),
    # Source: https://cloud.google.com/vertex-ai/generative-ai/docs/control-model-access
    OrgPolicySpec(
        constraint="vertexai.allowedModels",
        projects=("inference",),
        trigger="cross_vendor",
        compatible_by_design=False,
        impact="Blocks Model Garden publisher models such as Anthropic Claude on the Inference project.",
        min_exception="Allow publishers/anthropic/models/* on inference_project_id.",
        zero_relaxation_alt="Use diversity_profile = cross-model with 1P Vertex AI Gemini (`extra-large` author vs `medium` reviewer, zero hardcoded model IDs).",
        tfvars_hint="Switch diversity_profile to cross-model (1P Gemini) if Anthropic publisher models are prohibited.",
    ),
    OrgPolicySpec(
        constraint="vertexai.allowedPartnerModelFeatures",
        projects=("inference",),
        trigger="cross_vendor",
        compatible_by_design=False,
        impact="Blocks partner-model features (structured outputs, web search) used by the Claude harness on Inference.",
        min_exception="Allow required partner model features on inference_project_id for cross-vendor review.",
        zero_relaxation_alt="Use diversity_profile = cross-model with 1P Vertex AI Gemini (`extra-large` author vs `medium` reviewer, zero hardcoded model IDs).",
        tfvars_hint="Switch diversity_profile to cross-model (1P Gemini) if partner model features are disallowed.",
    ),
    OrgPolicySpec(
        constraint="compute.vmExternalIpAccess",
        projects=("hub",),
        trigger="lite_vm",
        compatible_by_design=True,
        impact="Requires Hub VM to omit public external IP addresses.",
        min_exception="No exception needed. Stage 02 lite-vm omits access_config by default.",
        zero_relaxation_alt="Compatible by design via Cloud NAT and IAP TCP forwarding.",
        tfvars_hint="Compatible by design (Lite VM omits external IP).",
    ),
    OrgPolicySpec(
        constraint="compute.requireShieldedVm",
        projects=("hub",),
        trigger="always",
        compatible_by_design=True,
        impact="Requires Secure Boot, vTPM, and Integrity Monitoring on GCE VMs and GKE nodes.",
        min_exception="No exception needed on lite-vm. Pass shielded flags on custom GKE clusters.",
        zero_relaxation_alt="Compatible by design on lite-vm. Add --shielded-secure-boot on GKE.",
        tfvars_hint="Compatible by design on lite-vm. Pass shielded node flags on GKE.",
    ),
    OrgPolicySpec(
        constraint="compute.requireOsLogin",
        projects=("hub",),
        trigger="lite_vm",
        compatible_by_design=True,
        impact="Requires OS Login metadata and oslogin.googleapis.com on GCE instances.",
        min_exception="No exception needed. Stage 01 enables oslogin API and Stage 02 enables OS Login.",
        zero_relaxation_alt="Compatible by design.",
        tfvars_hint="Compatible by design (oslogin API and enable-oslogin=TRUE enabled).",
    ),
)

ORG_POLICY_BY_CONSTRAINT: dict[str, OrgPolicySpec] = {
    spec.constraint: spec for spec in ENTERPRISE_ORG_POLICIES
}


def filter_applicable_org_policies(triggers: set[str], *, include_compatible: bool = True) -> list[dict[str, Any]]:
    """Returns Org Policy specs matching active deployment triggers in canonical order."""
    active = {"always", *triggers}
    return [s.to_dict() for s in ENTERPRISE_ORG_POLICIES if s.trigger in active and (include_compatible or not s.compatible_by_design)]


def _allowlist_permits_any(list_pol: dict[str, Any], required: set[str]) -> bool:
    """Returns True when a listPolicy explicitly permits at least one required factory value."""
    if str(list_pol.get("allValues") or "").upper() == "DENY":
        return False
    denied = {str(v) for v in (list_pol.get("deniedValues") or [])}
    allowed = {str(v) for v in (list_pol.get("allowedValues") or [])}
    if denied & required:
        return False
    return bool(allowed & required)


def _extract_list_policy(pol: dict[str, Any]) -> dict[str, Any]:
    """Normalizes v1 (`listPolicy`) and v2 (`spec.rules`) Org Policy JSON into one shape."""
    if isinstance(pol.get("listPolicy"), dict):
        return pol["listPolicy"]
    rules = (pol.get("spec") or {}).get("rules") if isinstance(pol.get("spec"), dict) else None
    if not isinstance(rules, list):
        return {}
    allowed, denied = [], []
    for r in (x for x in rules if isinstance(x, dict)):
        if r.get("denyAll") or r.get("allowAll"):
            return {"allValues": "DENY" if r.get("denyAll") else "ALLOW"}
        vals = r.get("values") if isinstance(r.get("values"), dict) else {}
        allowed.extend(str(v) for v in (vals.get("allowedValues") or []))
        denied.extend(str(v) for v in (vals.get("deniedValues") or []))
    return {"allowedValues": allowed, "deniedValues": denied} if (allowed or denied) else {}


def evaluate_effective_org_policy(constraint: str, raw_json: str) -> tuple[bool, str]:
    """Evaluates effective Org Policy JSON against factory requirements, honoring permissive allowlists."""
    try:
        pol = json.loads(raw_json)
    except json.JSONDecodeError:
        pol = {}
    if not isinstance(pol, dict):
        return False, ""
    if bool((pol.get("booleanPolicy") or {}).get("enforced")):
        return True, "Boolean constraint is enforced."
    list_pol = _extract_list_policy(pol)
    all_vals = str(list_pol.get("allValues") or "").upper()
    restricted = all_vals == "DENY" or bool(list_pol.get("deniedValues")) or (bool(list_pol.get("allowedValues")) and all_vals != "ALLOW")
    if not restricted:
        return False, ""
    if constraint == "gcp.resourceLocations" and _allowlist_permits_any(list_pol, {"in:us-locations", "global", "US"}):
        return False, "Allowlist already permits required US/global locations."
    if constraint == "compute.trustedImageProjects" and _allowlist_permits_any(list_pol, {"projects/ubuntu-os-cloud"}):
        return False, "Allowlist already permits projects/ubuntu-os-cloud."
    if constraint == "vertexai.allowedModels":
        allowed = [str(v) for v in (list_pol.get("allowedValues") or [])]
        denied = [str(v) for v in (list_pol.get("deniedValues") or [])]
        if any("publishers/anthropic/" in v for v in allowed) and not any("publishers/anthropic/" in v for v in denied):
            return False, "Allowlist already permits Anthropic publisher models."
    return True, ""
