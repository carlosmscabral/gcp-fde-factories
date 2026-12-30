"""Strict validation and HCL `tfvars` rendering for GCP prerequisite bundles.

Neutralizes HCL comment/string injection across user-supplied identifiers, builds valid
prefixes and compute zones, and protects shared Hubs by omitting destructive Stage 01
overrides whenever `existing_hub` is enabled.
"""
from __future__ import annotations

import re
from typing import Any

from scripts.lib.io_utils import format_hcl_string_list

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
_CUSTOM_ROLE_ID_RE = re.compile(r"^[a-zA-Z0-9_.]{3,64}$")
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
    """Builds a GCP-valid 4-14 char lowercase `name_prefix`, truncating on hyphen boundaries when possible."""
    raw = _SLUG_CLEAN_RE.sub("-", (slug or "").lower()).strip("-")
    if len(raw) > 14:
        # Prefer the longest clean hyphen-delimited prefix <= 14 chars so slugs do not end mid-word.
        cut = raw.rfind("-", 0, 15)
        candidate = raw[:cut].rstrip("-") if cut >= 4 else raw[:14].rstrip("-")
        if _PREFIX_RE.fullmatch(candidate):
            return candidate
    cleaned = raw[:14].rstrip("-")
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


def validate_custom_role_id(role_id: str) -> str:
    """Validates an optional GCP custom role ID against Stage 01 variables.tf constraints."""
    clean = str(role_id or "").strip()
    if not clean:
        return ""
    if not _CUSTOM_ROLE_ID_RE.fullmatch(clean):
        raise ValueError(
            f"Invalid existing_inference_predict_role_id {role_id!r}: expected 3-64 letters, digits, underscores, or periods."
        )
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
        "enable_github_wif",
        "enable_delta_watcher",
        "enable_scheduled_janitor",
    ):
        if flags.get(flag):
            lines.append(f"{flag} = true")
    for target_pack in flags.get("packs") or []:
        lines.append(f'# Ensure "{target_pack}" is included in Stage 01 packs = [...] on the shared Hub.')
    if flags.get("enable_delta_watcher") and flags.get("delta_watcher_token_secret_id"):
        sec_id = flags["delta_watcher_token_secret_id"]
        lines.append("# Existing watcher on this shared Hub: preserve delta_watcher_token_secret_id unchanged (changing it destroys the singular secret and its versions), and append extra IDs to delta_watcher_token_secret_ids = [\"<NEW_SECRET_ID>\"].")
        lines.append(f'# First watcher on this shared Hub (no existing secret yet): set delta_watcher_token_secret_id = "{sec_id}" in Stage 01.')
        lines.append("# Stage 02 shared Hub: if another factory already uses the singleton watcher, disable singleton enable_delta_watcher (see docs/UPGRADE_AND_MAINTENANCE.md section 11) and add an entry under delta_watchers = { ... } instead of overwriting singleton variables.")
    if flags.get("enable_github_wif"):
        if ident.get("wif_pool_preserved_only"):
            lines.append("# Preserve the existing Stage 01 WIF pool and github_repositories list unchanged (do not append this repo).")
        else:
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
        *(
            [f'existing_inference_predict_role_id = "{flags["existing_inference_predict_role_id"]}"']
            if flags.get("existing_inference_predict_role_id")
            else []
        ),
        f'enable_sandbox_project = {_hcl_bool(flags["enable_sandbox_project"])}',
        *([f'sandbox_project_id     = "{proj["sandbox"]}"'] if flags["enable_sandbox_project"] else []),
        f'region                 = "{ident["region"]}"',
        f'zone                   = "{ident["zone"]}"',
        f'name_prefix            = "{ident["name_prefix"]}"',
        *(
            [
                "# Optional: set create_custom_vpc = false and provide existing_subnet_self_link to reuse an existing project or Shared VPC subnet (no new VPC or Cloud NAT created).",
                "create_custom_vpc      = true",
            ]
            if flags["create_custom_vpc"]
            else [
                "create_custom_vpc         = false",
                'existing_subnet_self_link = "<EXISTING_OR_SHARED_VPC_SUBNET_SELF_LINK>"',
            ]
        ),
        'factory_operator_members = ["group:<CUSTOMER_OPERATORS_GROUP>@<CUSTOMER_DOMAIN>"]',
        "# Explicit target packs (required with no default in variables.tf, B-8)",
        f'packs                        = [{", ".join(f"{chr(34)}{p}{chr(34)}" for p in (flags.get("packs") or []))}]',
        f'enable_github_wif            = {_hcl_bool(flags["enable_github_wif"])}',
        *(
            ["# Preserve your existing github_repository and github_repositories values in Stage 01 tfvars unchanged."]
            if ident.get("wif_pool_preserved_only")
            else ([f'github_repository            = "{flags["github_repository"]}"'] if flags["enable_github_wif"] else [])
        ),
        f'enable_delta_watcher         = {_hcl_bool(flags["enable_delta_watcher"])}',
        *([f'delta_watcher_token_secret_id = "{flags["delta_watcher_token_secret_id"]}"'] if flags["enable_delta_watcher"] else []),
        *([f'delta_watcher_bucket_kms_key_name = "{dw_kms}"'] if flags["enable_delta_watcher"] and dw_kms else []),
        f'enable_scheduled_janitor     = {_hcl_bool(flags["enable_scheduled_janitor"])}',
        f'staging_bucket_location      = "{flags["staging_bucket_location"]}"',
        *([f'staging_bucket_kms_key_name  = "{flags["staging_bucket_kms_key_name"]}"'] if flags["staging_bucket_kms_key_name"] else []),
    ]
    return "\n".join(lines) + "\n"


def render_stage02_tfvars(plan: dict[str, Any]) -> str:
    """Renders complete Stage 02 `lite-vm` starter variables matching Stage 01 and compat.yaml (W2-3, 2D-2)."""
    ident, flags, probe, proj = plan["identity"], plan["stage01_toggles"], plan["probe_overrides"], plan["identity"]["projects"]
    req_set = set(plan.get("stage02_required_variables") or [])
    lz = plan.get("landing_zone_outputs") if isinstance(plan.get("landing_zone_outputs"), dict) else {}
    scion_pin = plan.get("scion_pin") if isinstance(plan.get("scion_pin"), dict) else {}

    def _from_s1(key: str) -> str:
        val = sanitize_comment(str(lz.get(key) or ""))
        return val if val else f"<FROM_STAGE01:{key}>"

    lines = [
        f'# Suggested Stage 02 ({ident["runtime"]}) runtime variables for {sanitize_comment(ident["slug"])}',
        f'hub_project_id        = "{proj["hub"]}"',
        f'region                = "{ident["region"]}"',
        f'zone                  = "{ident["zone"]}"',
        f'name_prefix           = "{ident["name_prefix"]}"',
        f'subnet_self_link      = "{_from_s1("subnet_self_link")}"',
        f'hub_sa_email          = "{_from_s1("hub_sa_email")}"',
        f'artifact_registry_url = "{_from_s1("artifact_registry_url")}"',
    ]
    if scion_pin.get("scion_version"):
        lines.append(f'scion_version         = "{sanitize_comment(str(scion_pin["scion_version"]))}"')
    if scion_pin.get("scion_binary_sha256"):
        lines.append(f'scion_binary_sha256   = "{sanitize_comment(str(scion_pin["scion_binary_sha256"]))}"')
    lines.extend([
        "# Optional OIDC / IAP headless auth allowlists (uncomment and replace placeholders before apply, F4, M3)",
        '# admin_emails          = ["<OPERATOR_EMAIL>@<CUSTOMER_DOMAIN>"]',
        '# oidc_allowed_domains  = ["<CUSTOMER_DOMAIN>"]',
        f'enable_delta_watcher  = {_hcl_bool(flags["enable_delta_watcher"])}',
    ])
    if flags["enable_delta_watcher"]:
        dw_cfg = plan.get("delta_watcher") if isinstance(plan.get("delta_watcher"), dict) else {}
        coord_agent = sanitize_comment(str(dw_cfg.get("coordinator_agent") or ""))
        raw_max_issues = dw_cfg.get("max_concurrent_issues")
        max_issues = raw_max_issues if (isinstance(raw_max_issues, int) and not isinstance(raw_max_issues, bool)) else 4
        scope_label = sanitize_comment(str(dw_cfg.get("scope_label") or ""))
        veto_raw = dw_cfg.get("veto_labels")
        veto_labels = (
            [str(v).strip() for v in veto_raw if isinstance(v, str) and v.strip()]
            if isinstance(veto_raw, list)
            else ["type:epic", "owner:human", "epic", "type/epic", "kind/epic"]
        )
        veto_hcl = format_hcl_string_list(veto_labels)
        if ident.get("existing_hub"):
            lines.append(
                "# Shared Hub: if another factory already uses the singleton watcher, set enable_delta_watcher = false and add an entry under delta_watchers = { ... } instead of overwriting the singleton variables below."
            )
        lines.extend([
            'delta_watcher_image            = "<DIGEST_PINNED_DELTA_WATCHER_IMAGE>"',
            f'delta_watcher_sa_email         = "{_from_s1("delta_watcher_sa_email")}"',
            f'delta_watcher_state_bucket     = "{_from_s1("delta_watcher_state_bucket")}"',
            f'delta_watcher_tracker_repo     = "{flags["github_repository"]}"',
            f'delta_watcher_token_secret_id  = "{flags["delta_watcher_token_secret_id"]}"',
            *([f'delta_watcher_coordinator_agent = "{coord_agent}"'] if coord_agent else []),
            f"delta_watcher_max_concurrent_issues = {max_issues}",
            f"delta_watcher_veto_labels      = {veto_hcl}",
            *([f'delta_watcher_scope_label      = "{scope_label}"'] if scope_label else []),
        ])
    lines.append(f'enable_scheduled_janitor = {_hcl_bool(flags["enable_scheduled_janitor"])}')
    if flags["enable_scheduled_janitor"]:
        lines.extend([
            f'sandbox_project_id               = "{proj["sandbox"] or _from_s1("sandbox_project_id")}"',
            f'sandbox_janitor_sa_email         = "{_from_s1("sandbox_janitor_sa_email")}"',
            f'scheduled_janitor_pack           = "{ident["pack"]}"',
            'scheduled_janitor_image          = "<DIGEST_PINNED_PACK_RUNTIME_IMAGE>"',
        ])
    iap_enabled = bool((plan.get("iap_proxy") or {}).get("enabled", False))
    lines.append(f"enable_iap_proxy         = {_hcl_bool(iap_enabled)}")
    if iap_enabled:
        lines.extend([
            'iap_proxy_image          = "<DIGEST_PINNED_CLOUDRUN_IAP_PROXY_IMAGE>"',
            f'iap_proxy_sa_email       = "{_from_s1("iap_proxy_sa_email")}"',
            "# Admission-only in Scion v0.5.0. Run scion admin promote on the Hub VM after the first /api/v1/auth/me call (UPGRADE_AND_MAINTENANCE.md §10.2).",
            f'hub_admin_sa_email       = "{_from_s1("hub_admin_sa_email")}"',
            'iap_proxy_members        = ["group:<CUSTOMER_OPERATORS_GROUP>@<CUSTOMER_DOMAIN>"]',
            'iap_authorized_domains   = ["<CUSTOMER_DOMAIN>"]',
        ])
    if probe.get("trusted_img_enforced"):
        lines.append('boot_image                  = "<CORPORATE_GOLDEN_IMAGE>"')
    if probe.get("cmek_enforced"):
        lines.append('boot_disk_kms_key_self_link = "<KMS_KEY_SELF_LINK>"')
    emitted = {ln.split("=", 1)[0].strip() for ln in lines if "=" in ln and not ln.lstrip().startswith("#")}
    for req_var in sorted(req_set - emitted):
        lines.append(f'{req_var} = "<REQUIRED_FROM_STAGE01_OR_OPERATOR>"')
    return "\n".join(lines) + "\n"
