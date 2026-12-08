"""Shared-Hub incremental delta analyzer for `fde-factory doctor --mode delta` (Mode C).

Compares provisioned Stage 01 Landing Zone outputs against a newly onboarded factory
configuration to surface missing GCP capabilities, WIF repo additions, and prefix collisions.
"""
from __future__ import annotations

import pathlib
from typing import Any

import yaml

from scripts.lib.doctor_gcp import lz_bool, lz_val, make_check
from scripts.lib.io_utils import load_yaml
from scripts.lib.onboard_factory_v2 import compute_harness_config_prefix, resolve_factory_dir_rel
from scripts.lib.onboard_tier_a import read_git_origin_url
from scripts.lib.prereqs_generator import generate_prereqs_plan, parse_github_slug


def _profile_has_dockerfile(profile: dict[str, Any]) -> bool:
    """Checks whether a factory profile builds custom container images in CI."""
    tc = profile.get("toolchain") if isinstance(profile.get("toolchain"), dict) else {}
    return bool(tc.get("dockerfile") or tc.get("tester_dockerfile") or profile.get("missing_binaries") or profile.get("heavy_test_binaries"))


def _detect_sibling_collisions(
    target_repo: pathlib.Path | None,
    new_profile: dict[str, Any],
    *,
    profile_path: pathlib.Path | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Checks sibling `.factory/*/factory.yaml` files for duplicate slugs or prefix collisions."""
    if not target_repo or not target_repo.is_dir():
        return [], [], []
    new_pack = str(new_profile.get("pack") or "generic")
    new_slug = str(new_profile.get("slug") or "")
    new_mono = new_profile.get("monorepo") if isinstance(new_profile.get("monorepo"), dict) else {}
    new_agent_prefix = str(new_mono.get("agent_prefix") or "") if new_mono.get("enabled") else ""
    new_intake_enabled = bool((new_profile.get("intake") if isinstance(new_profile.get("intake"), dict) else {}).get("enabled"))
    has_df = _profile_has_dockerfile(new_profile)
    origin_url = read_git_origin_url(target_repo.resolve())
    new_hc = compute_harness_config_prefix(new_pack, new_slug, new_mono, has_df, origin_url=origin_url)

    collisions: list[str] = []
    notes: list[str] = []
    parse_warnings: list[str] = []
    factory_root = target_repo / ".factory"
    if not factory_root.is_dir():
        return collisions, notes, parse_warnings

    resolved_self = profile_path.resolve() if (profile_path and profile_path.is_file()) else None
    expected_self_rel = f"{resolve_factory_dir_rel(new_profile)}/factory.yaml"
    candidates = [factory_root / "factory.yaml", *sorted(factory_root.glob("*/factory.yaml"))]
    for cfg_path in candidates:
        if not cfg_path.is_file():
            continue
        if resolved_self is not None and cfg_path.resolve() == resolved_self:
            continue
        rel_cfg = cfg_path.relative_to(target_repo)
        try:
            raw = load_yaml(cfg_path)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            parse_warnings.append(f"Unreadable sibling config {rel_cfg}: {exc}")
            continue
        sib_slug = str(raw.get("slug") or "")
        # Skip self on Day-2 when --profile points to a temp draft whose target path and slug match this config (M-6).
        if rel_cfg.as_posix() == expected_self_rel and (not sib_slug or not new_slug or sib_slug == new_slug):
            continue
        if new_slug and sib_slug and sib_slug == new_slug:
            collisions.append(f"slug '{new_slug}' duplicates sibling {rel_cfg}.")
        sib_mono = raw.get("monorepo") if isinstance(raw.get("monorepo"), dict) else {}
        sib_prefix = str(sib_mono.get("agent_prefix") or "") if sib_mono.get("enabled") else ""
        if new_agent_prefix and sib_prefix and new_agent_prefix == sib_prefix:
            collisions.append(f"monorepo.agent_prefix '{new_agent_prefix}' collides with {rel_cfg}.")
        sib_df = _profile_has_dockerfile(raw)
        sib_hc = compute_harness_config_prefix(str(raw.get("pack") or "generic"), sib_slug, sib_mono, sib_df, origin_url=origin_url)
        if has_df and sib_df and new_hc == sib_hc:
            collisions.append(f"harness_config_prefix '{new_hc}' collides with {rel_cfg}.")
        sib_intake_enabled = bool((raw.get("intake") if isinstance(raw.get("intake"), dict) else {}).get("enabled"))
        if new_intake_enabled and sib_intake_enabled:
            collisions.append(
                f"intake.enabled=true collides with sibling {rel_cfg} "
                "(Stage 02 deploys one singleton External Delta Watcher per Hub deployment)."
            )
        notes.append(f"sibling={sib_slug or cfg_path.parent.name}")
    return collisions, notes, parse_warnings


def compute_shared_hub_delta(
    repo_root: pathlib.Path,
    landing_zone: dict[str, Any],
    new_profile: dict[str, Any],
    *,
    target_repo: pathlib.Path | None = None,
    profile_path: pathlib.Path | None = None,
    github_repo: str = "",
    enable_github_wif: bool | None = None,
) -> dict[str, Any]:
    """Computes incremental Terraform tfvars and SecOps deltas when onboarding onto an existing Hub."""
    hub_p = lz_val(landing_zone, "hub_project_id")
    inf_p = lz_val(landing_zone, "inference_project_id")
    sbx_p = lz_val(landing_zone, "sandbox_project_id")
    plan = generate_prereqs_plan(
        repo_root,
        new_profile,
        hub_project_id=hub_p,
        inference_project_id=inf_p,
        sandbox_project_id=sbx_p,
        github_repo=github_repo,
        enable_github_wif=enable_github_wif,
        strict_project_ids=False,
    )
    req = plan["stage01_toggles"]
    ident = plan["identity"]

    has_sandbox = bool(sbx_p)
    has_adk = bool(lz_val(landing_zone, "adk_runtime_sa_email"))
    has_sandbox_ar = bool(lz_val(landing_zone, "sandbox_artifact_registry_url"))
    gecx_en = lz_bool(landing_zone, "gecx_sandbox_roles_enabled")
    adk_en = lz_bool(landing_zone, "adk_sandbox_roles_enabled")
    gen_en = lz_bool(landing_zone, "generic_sandbox_roles_enabled")
    has_wif = bool(lz_val(landing_zone, "github_wif_provider_name"))
    has_dw = bool(lz_val(landing_zone, "delta_watcher_sa_email"))
    has_janitor = bool(lz_bool(landing_zone, "scheduled_janitor_enabled") or lz_val(landing_zone, "sandbox_janitor_invoker_sa_email"))

    checks: list[dict[str, Any]] = []
    missing_caps: list[str] = []
    tfvars_lines: list[str] = []
    secops_items: list[str] = []

    if req["enable_sandbox_project"] and not has_sandbox:
        missing_caps.append("sandbox_project")
        tfvars_lines.extend(["enable_sandbox_project = true", 'sandbox_project_id     = "<NEW_SANDBOX_PROJECT_ID>"'])
        secops_items.append("Provision a disposable Sandbox project and run Stage 01 with enable_sandbox_project = true.")
        checks.append(make_check("delta_sandbox_project", "warn", "Shared Hub has no Sandbox project, but the new factory requires sandbox-direct."))

    if req["enable_gecx_sandbox_roles"]:
        if gecx_en is False or (gecx_en is None and not has_sandbox):
            missing_caps.append("gecx_sandbox_roles")
            tfvars_lines.append('# Add "gecx" to Stage 01 packs = [...]')
            secops_items.append("Enable CES/TTS APIs and provision gecxSandbox* custom roles on Sandbox.")
            checks.append(make_check("delta_gecx_sandbox_roles", "warn", "Landing Zone lacks GECX Sandbox roles (`gecx_sandbox_roles_enabled=false`)."))
        elif gecx_en is None and has_sandbox:
            checks.append(make_check("delta_gecx_sandbox_roles", "warn", 'Confirm "gecx" is included in Stage 01 packs on this shared Hub (legacy outputs lack `gecx_sandbox_roles_enabled`).'))

    if req["enable_adk_sandbox_roles"] and (adk_en is False or (adk_en is None and not has_adk)):
        missing_caps.append("adk_sandbox_roles")
        tfvars_lines.append('# Add "adk" to Stage 01 packs = [...]')
        secops_items.append("Enable ADK/Gemini Enterprise APIs and provision adk_runtime + adkSandboxDeployer and predefined ADK roles on Sandbox.")
        checks.append(make_check("delta_adk_sandbox_roles", "warn", "Landing Zone lacks ADK Sandbox roles."))

    if req["enable_generic_sandbox_roles"]:
        if gen_en is False or (gen_en is None and not has_sandbox_ar and not has_adk):
            missing_caps.append("generic_sandbox_roles")
            tfvars_lines.append('# Add "generic" to Stage 01 packs = [...]')
            secops_items.append("Provision Generic Cloud Run predefined roles and sandbox_builder SA on Sandbox.")
            checks.append(make_check("delta_generic_sandbox_roles", "warn", "Landing Zone lacks Generic Cloud Run Sandbox roles."))
        elif gen_en is None and has_adk:
            checks.append(make_check("delta_generic_sandbox_roles", "warn", 'Confirm "generic" is included in Stage 01 packs if this shared ADK Hub omitted Generic Cloud Run Sandbox roles.'))

    if req["enable_github_wif"]:
        repo_slug = github_repo
        if not repo_slug and target_repo and target_repo.is_dir():
            repo_slug = parse_github_slug(read_git_origin_url(target_repo.resolve()))
        if not has_wif:
            missing_caps.append("github_wif")
            tfvars_lines.extend(["enable_github_wif = true", f'github_repositories = ["{repo_slug or "<OWNER/REPO>"}"]'])
            secops_items.append(f"Enable GitHub Actions WIF for repository `{repo_slug or '<OWNER/REPO>'}`.")
            checks.append(make_check("delta_github_wif", "warn", "Shared Hub has no WIF pool because enable_github_wif = true was not applied."))
        elif repo_slug:
            tfvars_lines.append(f'# Ensure "{repo_slug}" is appended to github_repositories in Stage 01 tfvars')
            checks.append(make_check("delta_github_wif_repo", "warn", f"Verify '{repo_slug}' is included in Stage 01 var.github_repositories on the shared Hub WIF pool."))

    if req["enable_delta_watcher"] and not has_dw:
        missing_caps.append("delta_watcher")
        tfvars_lines.append("enable_delta_watcher = true")
        secops_items.append("Enable External Delta Watcher SAs/bucket (Stage 01) and Cloud Run + Scheduler (Stage 02).")
        checks.append(make_check("delta_external_watcher", "warn", "Factory enables intake, but Landing Zone lacks Delta Watcher outputs."))
    elif req["enable_delta_watcher"] and has_dw:
        # Stage 02 provisions one singleton Delta Watcher per Hub deployment, so warn before overwriting target vars (P0-3).
        secops_items.append(
            "Verify no other factory on this shared Hub already uses the singleton Stage 02 External Delta Watcher "
            "(at most one factory per Stage 02 deployment can bind intake.enabled=true)."
        )
        checks.append(
            make_check(
                "delta_external_watcher_singleton",
                "warn",
                "Shared Hub already has a singleton Stage 02 External Delta Watcher. "
                "Updating Stage 02 target variables for this factory disconnects any previous intake factory.",
            )
        )

    if req["enable_scheduled_janitor"] and not has_janitor:
        missing_caps.append("scheduled_janitor")
        tfvars_lines.append("enable_scheduled_janitor = true")
        secops_items.append("Enable Scheduled Out-of-Band Sandbox Janitor Cloud Run Job + Scheduler (ADR-021).")
        checks.append(make_check("delta_scheduled_janitor", "warn", "Landing Zone lacks scheduled janitor invoker SA."))

    if (plan.get("finops_and_licensing") or {}).get("model_garden_partner_opt_in"):
        secops_items.append(f"Verify partner models and constraints/vertexai.allowedModels on inference project `{inf_p}`.")
        checks.append(make_check("delta_cross_vendor", "warn", f"New factory requests cross-vendor Claude on `{inf_p}`. Verify Model Garden opt-in and vertexai.allowedModels."))

    collisions, _, parse_warns = _detect_sibling_collisions(target_repo, new_profile, profile_path=profile_path)
    for warn_msg in parse_warns:
        checks.append(make_check("delta_sibling_config", "warn", warn_msg))
    if collisions:
        checks.append(make_check("delta_prefix_collision", "fail", "; ".join(collisions)))
    else:
        checks.append(make_check("delta_prefix_collision", "pass", "No slug, agent_prefix, or harness_config_prefix collision detected."))

    secops_md = "\n".join([
        f"# Shared-Hub Capability Delta ({ident['slug']})",
        "",
        f"- **Missing Capabilities:** {', '.join(missing_caps) if missing_caps else 'none (Stage 01 IAM already sufficient)'}",
        *(f"- {item}" for item in secops_items),
        "",
        "## Incremental Stage 01 `tfvars` Diff",
        "```hcl",
        *(tfvars_lines or ["# No Stage 01 variable changes required."]),
        "```",
    ]) + "\n"

    return {
        "has_delta": bool(missing_caps or collisions),
        "missing_capabilities": missing_caps,
        "collisions": collisions,
        "checks": checks,
        "incremental_tfvars": "\n".join(tfvars_lines) + ("\n" if tfvars_lines else ""),
        "secops_delta_markdown": secops_md,
    }
