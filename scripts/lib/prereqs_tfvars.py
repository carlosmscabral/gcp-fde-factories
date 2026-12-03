"""Strict validation and HCL `tfvars` rendering for GCP prerequisite bundles.

Neutralizes HCL comment/string injection across user-supplied identifiers, builds valid
prefixes and compute zones, and protects shared Hubs by omitting destructive Stage 01
overrides whenever `existing_hub` is enabled.
"""
from __future__ import annotations

import re
from typing import Any

from scripts.lib.prereqs_bq import render_bq_stage01_tfvars_lines, validate_bq_settings

_GITHUB_ORIGIN_RE = re.compile(
    r"^(?:https?://(?:[^@/\s]+@)?|ssh://git@|git@)github\.com(?::\d+)?[:/]([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_PREFIX_RE = re.compile(r"^[a-z][a-z0-9-]{2,12}[a-z0-9]$")
_STRICT_PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
_SAFE_PROJECT_RE = re.compile(r"^[a-z][a-z0-9:-]{0,62}$")
_REGION_RE = re.compile(r"^[a-z]+-[a-z]+[0-9]$")
_ZONE_RE = re.compile(r"^[a-z]+-[a-z]+[0-9]-[a-z]$")
_GITHUB_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_PLACEHOLDER_RE = re.compile(r"^<[A-Z0-9_]+>$")
_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9-]+")
_VERIFIED_ZONE_BY_REGION = {"us-east1": "us-east1-b", "europe-west1": "europe-west1-b"}


def _hcl_bool(value: Any) -> str:
    """Formats a Python value as lowercase HCL `true` or `false`."""
    return "true" if bool(value) else "false"


def sanitize_comment(value: str) -> str:
    """Strips CR/LF and ASCII control characters before writing comment headers."""
    return "".join(ch for ch in (value or "").replace("\r", " ").replace("\n", " ") if ord(ch) >= 32).strip()


def parse_github_slug(origin: str) -> str:
    """Extracts `owner/repo` strictly from HTTPS or SSH `github.com` remote URLs."""
    match = _GITHUB_ORIGIN_RE.match((origin or "").strip())
    if not match:
        return ""
    owner, repo = match.group(1), match.group(2)
    if owner in (".", "..") or repo in (".", ".."):
        return ""
    return f"{owner}/{repo}"


def default_prefix(slug: str, pack: str) -> str:
    """Builds a GCP-valid 4-14 char lowercase `name_prefix` from slug or pack fallback."""
    cleaned = _SLUG_CLEAN_RE.sub("-", (slug or "").lower()).strip("-")[:14].rstrip("-")
    if _PREFIX_RE.fullmatch(cleaned):
        return cleaned
    clean_pack = _SLUG_CLEAN_RE.sub("", (pack or "fac").lower())[:6] or "fac"
    fallback = f"{clean_pack}-fac" if clean_pack[0].isalpha() else f"f{clean_pack}-fac"
    return fallback[:14].rstrip("-")


def default_zone_for_region(region: str) -> str:
    """Returns a verified default GCE zone matching `region` (M11)."""
    return _VERIFIED_ZONE_BY_REGION.get(region, f"{region}-a")


def validate_slug(slug: str) -> str:
    """Validates factory slug against the lowercase identifier contract."""
    clean = str(slug or "").strip()
    if not _SLUG_RE.fullmatch(clean):
        raise ValueError(f"Invalid factory slug {slug!r}: expected lowercase [a-z][a-z0-9-]{{0,62}}.")
    return clean


def validate_name_prefix(prefix: str) -> str:
    """Validates `name_prefix` length (4-14 chars) and character set."""
    clean = str(prefix or "").strip()
    if not _PREFIX_RE.fullmatch(clean):
        raise ValueError(f"Invalid name_prefix {prefix!r}: must match ^[a-z][a-z0-9-]{{2,12}}[a-z0-9]$.")
    return clean


def validate_project_id(pid: str, label: str, *, allow_empty: bool = False, strict: bool = True) -> str:
    """Validates GCP project IDs against HCL injection and format constraints."""
    clean = str(pid or "").strip()
    if not clean:
        if allow_empty:
            return ""
        raise ValueError(f"Missing {label} project ID.")
    if _PLACEHOLDER_RE.fullmatch(clean):
        return clean
    pat = _STRICT_PROJECT_RE if strict else _SAFE_PROJECT_RE
    if not pat.fullmatch(clean):
        raise ValueError(f"Invalid {label} project ID {pid!r}.")
    return clean


def validate_region_and_zone(region: str, zone: str) -> tuple[str, str]:
    """Validates GCP region and verifies zone sits within that region."""
    clean_reg = str(region or "").strip()
    if not _REGION_RE.fullmatch(clean_reg):
        raise ValueError(f"Invalid GCP region {region!r}.")
    clean_zone = str(zone or "").strip() or default_zone_for_region(clean_reg)
    if not _ZONE_RE.fullmatch(clean_zone) or not clean_zone.startswith(f"{clean_reg}-"):
        raise ValueError(f"Invalid GCP zone {clean_zone!r} for region {clean_reg!r}.")
    return clean_reg, clean_zone


def validate_github_repo(repo: str) -> str:
    """Validates `owner/repo` slug or placeholder before writing HCL or WIF rules."""
    clean = str(repo or "").strip()
    if not clean or _PLACEHOLDER_RE.fullmatch(clean):
        return clean or "<OWNER/REPO>"
    if not _GITHUB_SLUG_RE.fullmatch(clean):
        raise ValueError(f"Invalid github_repo {repo!r}: expected owner/repo.")
    owner, name = clean.split("/", 1)
    if owner in (".", "..") or name in (".", ".."):
        raise ValueError(f"Invalid github_repo {repo!r}: disallowed path segment.")
    return clean


def render_stage01_delta_tfvars(plan: dict[str, Any]) -> str:
    """Renders non-destructive additive `tfvars` guidance for an `existing_hub: true` factory."""
    ident, flags = plan["identity"], plan["stage01_toggles"]
    lines = [
        f'# Additive Shared-Hub Stage 01 delta for {sanitize_comment(ident["slug"])} ({ident["pack"]} / {ident["topology"]})',
        "# Shared Hub protection: additive opt-in flags only (never resets sibling prefixes or flags).",
        "# Re-run `fde-factory doctor --mode delta --landing-zone <outputs.json> --profile <factory.yaml>` before apply.",
    ]
    for flag in (
        "enable_sandbox_project",
        "enable_gecx_sandbox_roles",
        "enable_adk_sandbox_roles",
        "enable_generic_sandbox_roles",
        "enable_gke_api",
        "enable_kaizen_gcp_obs",
        "enable_github_wif",
        "enable_delta_watcher",
        "enable_scheduled_janitor",
    ):
        if flags.get(flag):
            lines.append(f"{flag} = true")
    if flags.get("enable_delta_watcher") and flags.get("delta_watcher_token_secret_id"):
        lines.append(f'delta_watcher_token_secret_id = "{flags["delta_watcher_token_secret_id"]}"')
    lines.extend(render_bq_stage01_tfvars_lines(flags, delta=True))
    if flags.get("enable_github_wif"):
        lines.append(f'# Append "{flags["github_repository"]}" to github_repositories on the shared Hub WIF pool.')
    return "\n".join(lines) + "\n"


def render_stage01_tfvars(plan: dict[str, Any]) -> str:
    """Renders Stage 01 `tfvars`, switching to non-destructive delta output for shared Hubs."""
    ident, flags, proj = plan["identity"], plan["stage01_toggles"], plan["identity"]["projects"]
    if ident.get("existing_hub"):
        return render_stage01_delta_tfvars(plan)
    dw_kms = flags["delta_watcher_bucket_kms_key_name"]
    lines = [
        f'# Suggested Stage 01 Landing Zone variables for {sanitize_comment(ident["slug"])} ({ident["pack"]} / {ident["topology"]})',
        f'hub_project_id         = "{proj["hub"]}"',
        f'inference_project_id   = "{proj["inference"]}"',
        f'enable_sandbox_project = {_hcl_bool(flags["enable_sandbox_project"])}',
        *([f'sandbox_project_id     = "{proj["sandbox"]}"'] if flags["enable_sandbox_project"] else []),
        f'region                 = "{ident["region"]}"',
        f'zone                   = "{ident["zone"]}"',
        f'name_prefix            = "{ident["name_prefix"]}"',
        'billing_account_id     = "<BILLING_ACCOUNT_ID>"',
        "monthly_budget_usd     = 200",
        f'create_custom_vpc      = {_hcl_bool(flags["create_custom_vpc"])}',
        *(['existing_subnet_self_link = "<SHARED_VPC_SUBNET_SELF_LINK>"'] if not flags["create_custom_vpc"] else []),
        'factory_operator_members = ["group:<CUSTOMER_OPERATORS_GROUP>@<CUSTOMER_DOMAIN>"]',
        "# Explicit pack role toggles (always set enable_gecx_sandbox_roles = false for adk/generic)",
        f'enable_gecx_sandbox_roles    = {_hcl_bool(flags["enable_gecx_sandbox_roles"])}',
        f'enable_adk_sandbox_roles     = {_hcl_bool(flags["enable_adk_sandbox_roles"])}',
        f'enable_generic_sandbox_roles = {_hcl_bool(flags["enable_generic_sandbox_roles"])}',
        f'enable_gke_api               = {_hcl_bool(flags["enable_gke_api"])}',
        f'enable_kaizen_gcp_obs        = {_hcl_bool(flags["enable_kaizen_gcp_obs"])}',
        f'enable_github_wif            = {_hcl_bool(flags["enable_github_wif"])}',
        *([f'github_repository            = "{flags["github_repository"]}"'] if flags["enable_github_wif"] else []),
        f'enable_delta_watcher         = {_hcl_bool(flags["enable_delta_watcher"])}',
        *([f'delta_watcher_token_secret_id = "{flags["delta_watcher_token_secret_id"]}"'] if flags["enable_delta_watcher"] else []),
        *([f'delta_watcher_bucket_kms_key_name = "{dw_kms}"'] if flags["enable_delta_watcher"] and dw_kms else []),
        f'enable_scheduled_janitor     = {_hcl_bool(flags["enable_scheduled_janitor"])}',
        f'enable_budget_pubsub_topic   = {_hcl_bool(flags["enable_budget_pubsub_topic"])}',
        f'staging_bucket_location      = "{flags["staging_bucket_location"]}"',
        *([f'staging_bucket_kms_key_name  = "{flags["staging_bucket_kms_key_name"]}"'] if flags["staging_bucket_kms_key_name"] else []),
    ]
    lines.extend(render_bq_stage01_tfvars_lines(flags, delta=False))
    return "\n".join(lines) + "\n"


def render_stage02_tfvars(plan: dict[str, Any]) -> str:
    """Renders complete Stage 02 `lite-vm` or `ha-gke` starter variables matching Stage 01."""
    ident, flags, probe, proj = plan["identity"], plan["stage01_toggles"], plan["probe_overrides"], plan["identity"]["projects"]
    req_set = set(plan.get("stage02_required_variables") or [])
    lines = [
        f'# Suggested Stage 02 ({ident["runtime"]}) runtime variables for {sanitize_comment(ident["slug"])}',
        f'hub_project_id        = "{proj["hub"]}"',
        f'region                = "{ident["region"]}"',
        *([f'zone                  = "{ident["zone"]}"'] if ident["runtime"] == "lite-vm" else []),
        f'name_prefix           = "{ident["name_prefix"]}"',
        'subnet_self_link      = "<FROM_STAGE01:subnet_self_link>"',
        'hub_sa_email          = "<FROM_STAGE01:hub_sa_email>"',
        'artifact_registry_url = "<FROM_STAGE01:artifact_registry_url>"',
        f'enable_delta_watcher  = {_hcl_bool(flags["enable_delta_watcher"])}',
    ]
    if ident["runtime"] == "lite-vm":
        if flags["enable_delta_watcher"]:
            lines.extend([
                'delta_watcher_image            = "<DIGEST_PINNED_DELTA_WATCHER_IMAGE>"',
                'delta_watcher_sa_email         = "<FROM_STAGE01:delta_watcher_sa_email>"',
                'delta_watcher_invoker_sa_email = "<FROM_STAGE01:delta_watcher_invoker_sa_email>"',
                'delta_watcher_state_bucket     = "<FROM_STAGE01:delta_watcher_state_bucket>"',
                f'delta_watcher_tracker_repo     = "{flags["github_repository"]}"',
                f'delta_watcher_token_secret_id  = "{flags["delta_watcher_token_secret_id"]}"',
            ])
        lines.append(f'enable_scheduled_janitor = {_hcl_bool(flags["enable_scheduled_janitor"])}')
        if flags["enable_scheduled_janitor"]:
            lines.extend([
                f'sandbox_project_id               = "{proj["sandbox"] or "<FROM_STAGE01:sandbox_project_id>"}"',
                'sandbox_janitor_sa_email         = "<FROM_STAGE01:sandbox_janitor_sa_email>"',
                'sandbox_janitor_invoker_sa_email = "<FROM_STAGE01:sandbox_janitor_invoker_sa_email>"',
                f'scheduled_janitor_pack           = "{ident["pack"]}"',
                'scheduled_janitor_image          = "<DIGEST_PINNED_PACK_RUNTIME_IMAGE>"',
            ])
        if probe.get("trusted_img_enforced"):
            lines.append('boot_image                  = "<CORPORATE_GOLDEN_IMAGE>"')
        if probe.get("cmek_enforced"):
            lines.append('boot_disk_kms_key_self_link = "<KMS_KEY_SELF_LINK>"')
    elif ident["runtime"] == "ha-gke":
        lines.extend([
            'iap_proxy_sa_email = "<FROM_STAGE01:iap_proxy_sa_email>"',
            'iap_domain         = "<CUSTOMER_IAP_DOMAIN>"',
        ])
    emitted = {ln.split("=", 1)[0].strip() for ln in lines if "=" in ln and not ln.lstrip().startswith("#")}
    for req_var in sorted(req_set - emitted):
        lines.append(f'{req_var} = "<REQUIRED_FROM_STAGE01_OR_OPERATOR>"')
    return "\n".join(lines) + "\n"
