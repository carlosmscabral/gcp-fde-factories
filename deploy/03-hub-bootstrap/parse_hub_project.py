#!/usr/bin/env python3
"""Thin CLI entrypoint for Stage 03 factory YAML parsing, harness rendering, and overlay checks.

Delegates parsing to lib/hub_project_parser.py and rendering/linting to lib/harness_renderer.py
while re-exporting public functions for backward-compatible test and Release Kit imports.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import shlex
import sys
from typing import Any

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib.hub_project_parser import (  # noqa: E402, F401
    ALL_OPTIONAL_ROLES,
    DEFAULT_CONFIG,
    LEAN_CORE_ROLES,
    MODEL_GARDEN_BASE,
    UUID_RE,
    build_default_config,
    parse_hub_project,
    read_scion_project_id,
    resolve_claude_model_garden,
)
from scripts.lib.onboard_roles import normalize_overlay_role  # noqa: E402

# Re-export harness renderer helpers lazily when PyYAML is available, while keeping --defaults stdlib-only.
try:
    from lib.harness_renderer import (  # noqa: E402, F401
        ADVISORY_OVERLAY_SKILL_LINES,
        MAX_OVERLAY_SKILL_LINES,
        ZERO_DIGEST,
        _assert_real_container_image,
        _lint_dockerfile_cli,
        check_overlay_skill,
        describe_template_effective_limits,
        inject_template_overlay_skills,
        plan_legacy_project_limit_unset,
        plan_project_settings_restore,
        plan_project_skill_reconciliation,
        render_harness_config,
        render_project_template_dir,
        resolve_external_managed_skills_path,
        save_managed_skills_state,
        validate_project_settings_json,
    )
except ImportError:  # pragma: no cover - bare python3 invoked only with --defaults
    plan_project_settings_restore = None  # type: ignore[assignment]
    validate_project_settings_json = None  # type: ignore[assignment]

def _sh_bool(val: Any, default: bool = False) -> str:
    """Formats a JSON boolean as lowercase 'true' or 'false' for Stage 03 Bash guards."""
    if val is None:
        return "true" if default else "false"
    return "true" if bool(val) else "false"


def _parse_keys_arg(raw_keys: str) -> list[str] | None:
    """Splits a comma-separated --keys filter into an ordered key list or None when empty."""
    keys = [k.strip() for k in raw_keys.split(",") if k.strip()]
    return keys or None


def _emit_sh_vars(mapping: dict[str, str], keys: list[str] | None = None) -> str:
    """Serializes shell variable assignments safely using shlex.quote (zero injection)."""
    if keys is not None:
        unknown = [k for k in keys if k not in mapping]
        if unknown:
            raise ValueError(f"Unknown shell env key(s): {', '.join(unknown)}")
        items = [(k, mapping[k]) for k in keys]
    else:
        items = list(mapping.items())
    return "\n".join(f"{k}={shlex.quote(str(v))}" for k, v in items)


def render_cfg_shell_env(cfg: dict[str, Any], pack_prefix: str = "", keys: list[str] | None = None) -> str:
    """Flattens parsed Stage 03 factory config JSON into shlex-quoted CFG_* Bash variables."""
    limits = cfg.get("limits") if isinstance(cfg.get("limits"), dict) else {}
    tb = limits.get("token_budgets") if isinstance(limits.get("token_budgets"), dict) else {}
    aq = limits.get("agent_quotas") if isinstance(limits.get("agent_quotas"), dict) else {}
    aq_max = aq.get("max_agents_per_project") if isinstance(aq.get("max_agents_per_project"), dict) else {}
    aq_ns = (
        aq.get("max_never_suspend_agents_per_project")
        if isinstance(aq.get("max_never_suspend_agents_per_project"), dict)
        else {}
    )
    harnesses = cfg.get("harnesses") if isinstance(cfg.get("harnesses"), dict) else {}
    routing = cfg.get("model_routing") if isinstance(cfg.get("model_routing"), dict) else {}
    pack_name = str(cfg.get("pack") or "").strip().lower()
    if isinstance(routing.get("coordinator"), dict):
        coord_rt = routing["coordinator"]
    else:
        # Resolve prefixed coordinator keys (such as sw-coordinator) while keeping literal coordinator precedence (A-12).
        coord_rt = {}
        for role_key in sorted(routing):
            role_cfg = routing[role_key]
            clean_key = str(role_key).strip()
            if isinstance(role_cfg, dict) and (
                normalize_overlay_role(clean_key, pack_name) == "coordinator"
                or (pack_prefix and clean_key == f"{pack_prefix}-coordinator")
            ):
                coord_rt = role_cfg
                break
    mono = cfg.get("monorepo") if isinstance(cfg.get("monorepo"), dict) else {}
    roster = cfg.get("roster") if isinstance(cfg.get("roster"), dict) else {}
    tc = cfg.get("toolchain") if isinstance(cfg.get("toolchain"), dict) else {}
    kz = cfg.get("kaizen") if isinstance(cfg.get("kaizen"), dict) else {}
    intake = cfg.get("intake") if isinstance(cfg.get("intake"), dict) else {}
    gf = cfg.get("git_flow") if isinstance(cfg.get("git_flow"), dict) else {}
    default_coord = f"{pack_prefix}-coordinator" if pack_prefix else "coordinator"
    default_harness = str(harnesses.get("default") or "antigravity-vertex")
    # Import HCL formatter lazily so --defaults and unrelated --cfg-env keys stay minimal.
    veto_hcl = ""
    if keys is None or "CFG_INTAKE_VETO_LABELS_JSON" in keys:
        from scripts.lib.io_utils import format_hcl_string_list

        raw_veto = intake.get("veto_labels")
        veto_items = (
            raw_veto
            if isinstance(raw_veto, list)
            else ["type:epic", "owner:human", "epic", "type/epic", "kind/epic"]
        )
        veto_hcl = format_hcl_string_list(veto_items)
    # Resolve compat.yaml lazily only when callers request Claude Model Garden metadata (INV-24).
    claude_review_model = ""
    claude_mg_url = MODEL_GARDEN_BASE
    if keys is None or "CFG_CLAUDE_REVIEW_MODEL" in keys or "CFG_CLAUDE_MODEL_GARDEN_URL" in keys:
        claude_review_model, claude_mg_url = resolve_claude_model_garden()
    return _emit_sh_vars({
        "CFG_SCHEMA_VERSION": str(cfg.get("schema_version") or "2"),
        "CFG_SLUG": str(cfg.get("slug") or ""),
        "CFG_PACK": str(cfg.get("pack") or ""),
        "CFG_MODE": str(cfg.get("mode") or "sandbox-direct"),
        "CFG_DEPLOY_TARGET": str(cfg.get("deploy_target") or ""),
        "CFG_EXISTING_HUB": _sh_bool(cfg.get("existing_hub"), False),
        "CFG_CONFIG_REL_PATH": str(cfg.get("config_rel_path") or ".factory/factory.yaml"),
        "CFG_BRIEF_REL": str(cfg.get("coordinator_brief_rel") or ".factory/coordinator-bootstrap-brief.md"),
        "CFG_MONO_ENABLED": _sh_bool(mono.get("enabled"), False),
        "CFG_MONO_PREFIX": str(mono.get("agent_prefix") or "") if mono.get("enabled") else "",
        "CFG_MAX_DURATION": str(limits.get("default_max_duration") or "2h"),
        "CFG_MAX_TURNS": str(limits.get("default_max_turns") if limits.get("default_max_turns") is not None else 60),
        "CFG_MAX_MODEL_CALLS": str(limits.get("default_max_model_calls") if limits.get("default_max_model_calls") is not None else 150),
        "CFG_AUTO_SUSPEND": _sh_bool(limits.get("auto_suspend_idle"), True),
        "CFG_TB_CONFIGURED": _sh_bool(tb.get("configured"), False),
        "CFG_TB_DAILY": str(tb.get("project_daily_tokens") if tb.get("project_daily_tokens") is not None else 0),
        "CFG_TB_MONTHLY": str(tb.get("project_monthly_tokens") if tb.get("project_monthly_tokens") is not None else 0),
        "CFG_TB_ACTION": str(tb.get("action") or "pause_new"),
        "CFG_TB_UNMEASURED": str(tb.get("unmeasured_harness_policy") or "allow"),
        "CFG_AQ_MAX_AGENTS_STATE": str(aq_max.get("state") or "omitted"),
        "CFG_AQ_MAX_AGENTS_VALUE": "" if aq_max.get("value") is None else str(aq_max.get("value")),
        "CFG_AQ_MAX_NEVER_SUSPEND_STATE": str(aq_ns.get("state") or "omitted"),
        "CFG_AQ_MAX_NEVER_SUSPEND_VALUE": "" if aq_ns.get("value") is None else str(aq_ns.get("value")),
        "CFG_DEFAULT_HARNESS": default_harness,
        "CFG_CLAUDE_MG_ENABLED": _sh_bool(harnesses.get("claude_model_garden_enabled"), False),
        "CFG_CLAUDE_REVIEW_MODEL": claude_review_model,
        "CFG_CLAUDE_MODEL_GARDEN_URL": claude_mg_url,
        "CFG_GEMINI_LOC": str(harnesses.get("vertex_gemini_location") or "global"),
        "CFG_CLAUDE_REG": str(harnesses.get("vertex_claude_region") or "global"),
        "CFG_COORD_HARNESS": str(coord_rt.get("harness") or default_harness),
        "CFG_COORD_MODEL": str(coord_rt.get("model") or ""),
        "CFG_COORD_THINKING": str(coord_rt.get("thinking_level") if coord_rt.get("thinking_level") is not None else ""),
        "CFG_DF_REL": str(tc.get("dockerfile") or ""),
        "CFG_TESTER_DF_REL": str(tc.get("tester_dockerfile") or ""),
        "CFG_VERIFY_BINS_JSON": json.dumps(tc.get("verify_binaries") or [], separators=(",", ":")),
        "CFG_TESTER_VERIFY_BINS_JSON": json.dumps(tc.get("tester_verify_binaries") or [], separators=(",", ":")),
        "CFG_KZ_ENABLED": _sh_bool(kz.get("enabled"), True),
        "CFG_KZ_CRON": str(kz.get("schedule_cron") or "0 0 * * *"),
        "CFG_KZ_TZ": str(kz.get("time_zone") or "America/Sao_Paulo"),
        "CFG_KZ_COORD": str(kz.get("coordinator_agent") or default_coord),
        "CFG_INTAKE_ENABLED": _sh_bool(intake.get("enabled"), False),
        "CFG_INTAKE_PROVIDER": str(intake.get("provider") or "github"),
        "CFG_INTAKE_CAP": str(intake.get("max_concurrent_issues") if intake.get("max_concurrent_issues") is not None else 4),
        "CFG_INTAKE_REL": str(intake.get("release_label") or "factory:ready"),
        "CFG_INTAKE_HOLD": str(intake.get("hold_label") or "factory:hold"),
        # Keep the legacy env var name while emitting HCL2 because hub_reconcile.sh prints it as a Terraform literal.
        "CFG_INTAKE_VETO_LABELS_JSON": veto_hcl,
        "CFG_INTAKE_SCOPE": str(intake.get("scope_label") or ""),
        "CFG_INTAKE_CRON": str(intake.get("cadence_cron") or "*/5 * * * *"),
        "CFG_INTAKE_TZ": str(intake.get("time_zone") or "America/Sao_Paulo"),
        "CFG_INTAKE_PAUSED": _sh_bool(intake.get("paused"), False),
        "CFG_DISABLED_ROLES_JSON": json.dumps(roster.get("disabled_roles") or [], separators=(",", ":")),
        "CFG_EXCLUDE_SKILLS_JSON": json.dumps(cfg.get("exclude_skills") or [], separators=(",", ":")),
        "CFG_CI_GATE": str(gf.get("ci_gate") or "auto"),
        "CFG_RESOLVED_CI_GATE": str(gf.get("resolved_ci_gate") or "verdict-gate"),
    }, keys=keys)


def render_lz_shell_env(lz_path: pathlib.Path, keys: list[str] | None = None) -> str:
    """Flattens Stage 01 Terraform outputs JSON into shlex-quoted LZ_* Bash variables."""
    raw = json.loads(lz_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Landing Zone outputs must be a JSON object: {lz_path}")

    def _val(key: str) -> str:
        entry = raw.get(key)
        val = entry.get("value") if isinstance(entry, dict) else entry
        return "" if val is None else str(val)

    lz_keys = (
        "hub_project_id",
        "inference_project_id",
        "sandbox_project_id",
        "sandbox_project_number",
        "region",
        "name_prefix",
        "coordinator_sa_email",
        "worker_sa_email",
        "sandbox_deployer_sa_email",
        "sandbox_evaluator_sa_email",
        "sandbox_janitor_sa_email",
        "delta_watcher_sa_email",
        "hub_admin_sa_email",
        "github_wif_provider_name",
        "staging_bucket",
        "sandbox_staging_bucket",
        "sandbox_builder_sa_email",
        "sandbox_artifact_registry_url",
        "artifact_registry_url",
        "release_builder_sa_email",
        "builder_sa_email",
    )
    return _emit_sh_vars({f"LZ_{k.upper()}": _val(k) for k in lz_keys}, keys=keys)


def render_stage02_shell_env(s02_path: pathlib.Path, keys: list[str] | None = None) -> str:
    """Flattens Stage 02 Terraform outputs JSON into shlex-quoted S02_* Bash variables."""
    raw = json.loads(s02_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Stage 02 outputs must be a JSON object: {s02_path}")

    def _val(key: str) -> str:
        entry = raw.get(key)
        val = entry.get("value") if isinstance(entry, dict) else entry
        return "" if val is None else str(val)

    s02_keys = (
        "hub_admin_sa_email",
        "iap_proxy_service_uri",
        "hub_public_url",
        "hub_url",
        "hub_endpoint",
        "gcp_iam_deny_unknown_policy",
    )
    return _emit_sh_vars({f"S02_{k.upper()}": _val(k) for k in s02_keys}, keys=keys)


def render_manifest_shell_env(manifest_path: pathlib.Path, keys: list[str] | None = None) -> str:
    """Flattens Release Kit manifest.json into shlex-quoted KIT_* Bash variables."""
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Release Kit manifest must be a JSON object: {manifest_path}")
    pack = str(raw.get("pack") or "")
    prefix = str(raw.get("pack_prefix") or pack)
    images = raw.get("images") if isinstance(raw.get("images"), dict) else {}
    skills = [str(s["name"]) for s in (raw.get("skills") or []) if isinstance(s, dict) and s.get("name")]
    catalog_skills = [str(n) for n in (raw.get("catalog_skill_names") or []) if str(n).strip()] or list(skills)
    full_role_templates = [
        str(t["name"])
        for t in (raw.get("templates") or [])
        if isinstance(t, dict) and str(t.get("hub_role") or "").strip() == "full" and t.get("name")
    ]
    tested = [str(v) for v in (raw.get("scion_tested") or []) if v]
    req_exps = [str(e) for e in (raw.get("scion_experiments_required") or []) if e]
    return _emit_sh_vars({
        "KIT_PACK": pack,
        "KIT_PACK_PREFIX": prefix,
        "KIT_PACK_RUNTIME_IMAGE": str(images.get(f"{pack}-runtime") or ""),
        "KIT_PACK_AGY_IMAGE": str(images.get(f"{pack}-antigravity-runtime") or ""),
        "KIT_PACK_SKILLS_JSON": json.dumps(skills, separators=(",", ":")),
        "KIT_CATALOG_SKILLS_JSON": json.dumps(catalog_skills, separators=(",", ":")),
        "KIT_FULL_ROLE_TEMPLATES_JSON": json.dumps(full_role_templates, separators=(",", ":")),
        "KIT_SCION_TESTED_NL": "\n".join(tested),
        "KIT_REQUIRED_EXPERIMENTS_NL": "\n".join(req_exps),
    }, keys=keys)


def render_delta_watcher_hcl_map_hint(
    cfg: dict[str, Any],
    *,
    pack_prefix: str = "",
    project_id: str = "",
    name_prefix: str = "<NAME_PREFIX>",
    repo_slug: str = "",
) -> str:
    """Renders valid HCL2 delta_watchers map-mode tfvars snippet with all configured fields escaped."""
    import re

    from scripts.lib.io_utils import format_hcl_string, format_hcl_string_list

    intake = cfg.get("intake") if isinstance(cfg.get("intake"), dict) else {}
    kz = cfg.get("kaizen") if isinstance(cfg.get("kaizen"), dict) else {}
    default_coord = f"{pack_prefix}-coordinator" if pack_prefix else "coordinator"
    raw_key = str(cfg.get("slug") or pack_prefix or "factory").lower().replace("_", "-")
    map_key = re.sub(r"[^a-z0-9-]", "", raw_key).lstrip("0123456789-").rstrip("-") or "factory"
    coord = str(kz.get("coordinator_agent") or default_coord)
    cfg_rel = str(cfg.get("config_rel_path") or ".factory/factory.yaml").strip().removeprefix("./") or ".factory/factory.yaml"
    rel_lbl = str(intake.get("release_label") or "factory:ready")
    hold_lbl = str(intake.get("hold_label") or "factory:hold")
    scope_lbl = str(intake.get("scope_label") or "")
    cap = intake.get("max_concurrent_issues") if isinstance(intake.get("max_concurrent_issues"), int) and not isinstance(intake.get("max_concurrent_issues"), bool) else 4
    cron = str(intake.get("cadence_cron") or "*/5 * * * *")
    tz = str(intake.get("time_zone") or "America/Sao_Paulo")
    paused_hcl = "true" if bool(intake.get("paused", False)) else "false"
    veto_raw = intake.get("veto_labels")
    veto_items = veto_raw if isinstance(veto_raw, list) else ["type:epic", "owner:human", "epic", "type/epic", "kind/epic"]
    repo_val = repo_slug.strip() or "<OWNER/REPO>"
    proj_val = project_id.strip() or "<PROJECT_UUID>"
    lines: list[str] = []
    if name_prefix and not name_prefix.startswith("<"):
        job_name = f"{name_prefix}-{map_key}-delta-watcher"
        if len(job_name) > 49:
            lines.append(
                f"  # WARNING: '{job_name}' is {len(job_name)} chars (defensive cap 49, composite prefix <= 35). Shorten the map key before terraform apply."
            )
    elif len(map_key) > 20:
        lines.append(
            f"  # WARNING: map key '{map_key}' is {len(map_key)} chars. Keep '<name_prefix>-<key>' <= 35 chars so the Cloud Run Job stays <= 49 chars."
        )
    fields = [
        ("tracker_repo", format_hcl_string(repo_val)),
        ("project_id", format_hcl_string(proj_val)),
        ("coordinator_agent", format_hcl_string(coord)),
        ("config_path", format_hcl_string(cfg_rel)),
        ("state_object", format_hcl_string(f"delta-watcher/{map_key}/cursor.json")),
        ("release_label", format_hcl_string(rel_lbl)),
        ("hold_label", format_hcl_string(hold_lbl)),
        ("scope_label", format_hcl_string(scope_lbl)),
        ("veto_labels", format_hcl_string_list(veto_items)),
        ("max_concurrent_issues", str(cap)),
        ("cadence_cron", format_hcl_string(cron)),
        ("time_zone", format_hcl_string(tz)),
        ("paused", paused_hcl),
        ("scheduler_paused", "true"),
    ]
    lines.append("  # delta_watchers = {")
    lines.append(f"  #   {format_hcl_string(map_key)} = {{")
    for k, v in fields:
        lines.append(f"  #     {k} = {v}")
    lines.append("  #   }")
    lines.append("  # }")
    return "\n".join(lines)


def check_stage03_sibling_and_stage02(
    repo_dir: pathlib.Path,
    *,
    stage02_outputs: pathlib.Path | None = None,
    config_path: pathlib.Path | None = None,
    expected_pack: str = "",
    project_id: str = "",
) -> list[str]:
    """Runs shared monorepo sibling collision checks and verifies matching Stage 02 delta_watchers entry when present."""
    from scripts.lib.io_utils import assert_read_path_inside_repo, load_yaml
    from scripts.lib.onboard_roles import PACK_PREFIXES
    from scripts.lib.onboard_tier_a import read_git_origin_url
    from scripts.lib.onboard_validator import check_monorepo_sibling_collisions
    from scripts.lib.prereqs_tfvars import parse_github_slug

    repo = repo_dir.resolve()
    errors = list(check_monorepo_sibling_collisions(repo))
    if config_path is not None:
        raw_cfg = config_path if config_path.is_absolute() else (repo / config_path)
        try:
            safe_cfg = assert_read_path_inside_repo(repo, raw_cfg)
            pending_data = load_yaml(safe_cfg)
        except Exception as exc:  # noqa: BLE001
            return [*errors, f"Failed to read explicit config '{config_path}' for sibling collision check: {exc}"]
        if not isinstance(pending_data, dict):
            return [*errors, f"Explicit config '{config_path}' must contain a YAML mapping."]
        rel_pending = safe_cfg.relative_to(repo).as_posix()
        # Include explicit --config paths outside .factory/ (and override matching relative paths without duplicating).
        for msg in check_monorepo_sibling_collisions(repo, pending_config=(rel_pending, pending_data)):
            if msg not in errors:
                errors.append(msg)
    if errors or stage02_outputs is None or not stage02_outputs.is_file():
        return errors
    raw_s02 = json.loads(stage02_outputs.read_text(encoding="utf-8"))
    if not isinstance(raw_s02, dict) or "delta_watchers" not in raw_s02:
        return errors
    raw_map = raw_s02["delta_watchers"]
    dw_map = raw_map.get("value") if isinstance(raw_map, dict) and "value" in raw_map else raw_map
    # Allow Pass 1 (empty delta_watchers map before Stage 03 creates Hub project UUIDs).
    if not isinstance(dw_map, dict) or not dw_map:
        return errors
    target_slug = parse_github_slug(read_git_origin_url(repo)).strip().lower()
    if not target_slug:
        return errors
    cfg = parse_hub_project(repo, expected_pack=expected_pack, config_path=config_path)
    if not bool((cfg.get("intake") or {}).get("enabled")):
        return errors
    cfg_rel = str(cfg.get("config_rel_path") or ".factory/factory.yaml").strip().removeprefix("./")
    pack = str(cfg.get("pack") or expected_pack)
    pack_pfx = PACK_PREFIXES.get(pack, pack)
    expected_coord = str((cfg.get("kaizen") or {}).get("coordinator_agent") or (f"{pack_pfx}-coordinator" if pack_pfx else "coordinator")).strip()
    expected_scope = str((cfg.get("intake") or {}).get("scope_label") or "").strip().lower()
    clean_pid = project_id.strip()
    for key, entry in sorted(dw_map.items()):
        if not isinstance(entry, dict):
            continue
        e_repo = str(entry.get("tracker_repo") or "").strip().lower()
        e_cfg = str(entry.get("config_path") or "").strip().removeprefix("./")
        if e_repo != target_slug or e_cfg != cfg_rel:
            continue
        e_pid = str(entry.get("project_id") or "").strip()
        e_coord = str(entry.get("coordinator_agent") or "").strip()
        e_scope = str(entry.get("scope_label") or "").strip().lower()
        if clean_pid and e_pid and e_pid != clean_pid:
            errors.append(
                f"Stage 02 delta_watchers['{key}'] targets project_id '{e_pid}', expected '{clean_pid}' for {cfg_rel}."
            )
        if expected_coord and e_coord and e_coord != expected_coord:
            errors.append(
                f"Stage 02 delta_watchers['{key}'] targets coordinator_agent '{e_coord}', expected '{expected_coord}' for {cfg_rel}."
            )
        if expected_scope and e_scope != expected_scope:
            errors.append(
                f"Stage 02 delta_watchers['{key}'] declares scope_label '{e_scope}', expected '{expected_scope}' for {cfg_rel}."
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint parsing factory.yaml, linting Dockerfiles, checking skills, or rendering harnesses."""
    parser = argparse.ArgumentParser(description="Parse .factory/[<prefix>/]factory.yaml (schema_version 2).")
    parser.add_argument("--defaults", action="store_true", help="Print schema-derived Stage 03 default config JSON.")
    parser.add_argument("--cfg-env", action="store_true", help="Read parsed config JSON from stdin and print shell-quoted CFG_* assignments.")
    parser.add_argument("--pack-prefix", default="", help="Optional pack prefix for --cfg-env coordinator fallback.")
    parser.add_argument("--lz-env", type=pathlib.Path, default=None, help="Read Stage 01 outputs JSON and print shell-quoted LZ_* assignments.")
    parser.add_argument("--stage02-env", type=pathlib.Path, default=None, help="Read Stage 02 outputs JSON and print shell-quoted S02_* assignments.")
    parser.add_argument("--manifest-env", type=pathlib.Path, default=None, help="Read Release Kit manifest.json and print shell-quoted KIT_* assignments.")
    parser.add_argument("--keys", default="", help="Optional comma-separated variable names to emit for --*-env modes (prevents Bash dynamic-scope clobbering).")
    parser.add_argument("--repo", type=pathlib.Path)
    parser.add_argument("--config", type=pathlib.Path, default=None)
    parser.add_argument("--expected-pack", default="")
    parser.add_argument("--render-harness-src", type=pathlib.Path)
    parser.add_argument("--render-harness-dst", type=pathlib.Path)
    parser.add_argument("--base-harness-yaml", type=pathlib.Path, default=None)
    parser.add_argument("--inference-project", default="")
    parser.add_argument("--gemini-location", default="global")
    parser.add_argument("--claude-region", default="global")
    parser.add_argument("--pin-image", default="")
    parser.add_argument("--check-overlay-skill", type=pathlib.Path)
    parser.add_argument("--pack-skills-json", default="[]")
    parser.add_argument("--roles-json", default="[]")
    parser.add_argument("--pack", default="")
    parser.add_argument("--inject-template-src", type=pathlib.Path)
    parser.add_argument("--inject-template-dst", type=pathlib.Path)
    parser.add_argument("--render-template-src", type=pathlib.Path)
    parser.add_argument("--render-template-dst", type=pathlib.Path)
    parser.add_argument("--extra-skill-uris-json", default="[]")
    parser.add_argument("--exclude-skills-json", default="[]")
    parser.add_argument("--stamp-worker-limits", action="store_true")
    parser.add_argument("--exempt-worker-limits", action="store_true")
    parser.add_argument("--max-duration", default="")
    parser.add_argument("--max-turns", type=int, default=None)
    parser.add_argument("--max-model-calls", type=int, default=None)
    parser.add_argument("--describe-template-limits", type=pathlib.Path, default=None)
    parser.add_argument("--existing-hub", action="store_true")
    parser.add_argument("--plan-limit-unset", action="store_true")
    parser.add_argument("--preserve-project-limit-clamps", action="store_true")
    parser.add_argument("--plan-settings-restore", action="store_true")
    parser.add_argument("--validate-project-settings", action="store_true")
    parser.add_argument("--backup-settings", type=pathlib.Path, default=None)
    parser.add_argument("--derive-skill-version", type=pathlib.Path, default=None)
    parser.add_argument("--base-version", default="1.0.0")
    parser.add_argument("--managed-skills-path", action="store_true")
    parser.add_argument("--no-mkdir", action="store_true")
    parser.add_argument("--hub-url", default="")
    parser.add_argument("--plan-skill-reconcile", action="store_true")
    parser.add_argument("--save-managed-skills", action="store_true")
    parser.add_argument("--desired-uris-json", default="[]")
    parser.add_argument("--known-base-uris-json", default="[]")
    parser.add_argument("--allowed-removal-bases-json", default="[]")
    parser.add_argument("--allowed-project-prefix", default="")
    parser.add_argument("--managed-skills-file", type=pathlib.Path, default=None)
    parser.add_argument("--project-key", default="default")
    parser.add_argument("--skills-section", default="pack_skills")
    parser.add_argument("--read-scion-project-id", type=pathlib.Path)
    parser.add_argument("--check-sibling-collisions", action="store_true")
    parser.add_argument("--stage02-outputs", type=pathlib.Path, default=None)
    parser.add_argument("--project-id", default="")
    parser.add_argument("--format-hcl-map-hint", action="store_true")
    parser.add_argument("--name-prefix", default="<NAME_PREFIX>")
    parser.add_argument("--repo-slug", default="")
    parser.add_argument("--lint-dockerfile", type=pathlib.Path)
    parser.add_argument("--verify-binaries-json", default="[]")
    args = parser.parse_args(argv)
    try:
        selected_keys = _parse_keys_arg(args.keys)
        if args.cfg_env:
            parsed_cfg = json.loads(sys.stdin.read() or "{}")
            if not isinstance(parsed_cfg, dict):
                raise ValueError("--cfg-env stdin must be a JSON object.")
            print(render_cfg_shell_env(parsed_cfg, pack_prefix=args.pack_prefix, keys=selected_keys))
            return 0
        if args.lz_env is not None:
            print(render_lz_shell_env(args.lz_env, keys=selected_keys))
            return 0
        if args.stage02_env is not None:
            print(render_stage02_shell_env(args.stage02_env, keys=selected_keys))
            return 0
        if args.manifest_env is not None:
            print(render_manifest_shell_env(args.manifest_env, keys=selected_keys))
            return 0
        if args.defaults:
            print(json.dumps(build_default_config(), separators=(",", ":")))
            return 0
        if args.format_hcl_map_hint:
            parsed_cfg = json.loads(sys.stdin.read() or "{}")
            if not isinstance(parsed_cfg, dict):
                raise ValueError("--format-hcl-map-hint stdin must be a JSON object.")
            print(
                render_delta_watcher_hcl_map_hint(
                    parsed_cfg,
                    pack_prefix=args.pack_prefix,
                    project_id=args.project_id,
                    name_prefix=args.name_prefix,
                    repo_slug=args.repo_slug,
                )
            )
            return 0
        if args.check_sibling_collisions:
            if not args.repo:
                parser.error("--repo is required with --check-sibling-collisions.")
            col_errs = check_stage03_sibling_and_stage02(
                args.repo,
                stage02_outputs=args.stage02_outputs,
                config_path=args.config,
                expected_pack=args.expected_pack,
                project_id=args.project_id,
            )
            if col_errs:
                for msg in col_errs:
                    print(f"PREFLIGHT FAILED: {msg}", file=sys.stderr)
                return 1
            return 0
        if args.lint_dockerfile:
            return _lint_dockerfile_cli(args.lint_dockerfile, args.verify_binaries_json)
        if args.read_scion_project_id:
            print(read_scion_project_id(args.read_scion_project_id))
            return 0
        if args.derive_skill_version is not None:
            for base in (SCRIPT_DIR.parent, SCRIPT_DIR.parent.parent, pathlib.Path("/opt/gcp-fde")):
                if (base / "scripts" / "lib" / "io_utils.py").is_file() and str(base) not in sys.path:
                    sys.path.insert(0, str(base))
                    break
            from scripts.lib.io_utils import derive_content_skill_version

            derived, _ = derive_content_skill_version(args.base_version, args.derive_skill_version)
            print(derived)
            return 0
        if args.describe_template_limits is not None:
            print(
                describe_template_effective_limits(
                    args.describe_template_limits,
                    existing_hub=args.existing_hub,
                    max_duration=args.max_duration or "2h",
                    max_turns=args.max_turns if args.max_turns is not None else 60,
                    max_model_calls=args.max_model_calls if args.max_model_calls is not None else 150,
                    exempt_worker_limits=args.exempt_worker_limits,
                )
            )
            return 0
        if args.managed_skills_path:
            print(
                str(
                    resolve_external_managed_skills_path(
                        args.hub_url,
                        args.project_key,
                        create_dir=not args.no_mkdir,
                    )
                )
            )
            return 0
        if args.plan_limit_unset:
            plan = plan_legacy_project_limit_unset(
                sys.stdin.read(),
                factory_max_duration=args.max_duration or "2h",
                factory_max_turns=args.max_turns if args.max_turns is not None else 60,
                factory_max_model_calls=args.max_model_calls if args.max_model_calls is not None else 150,
                preserve_clamps=args.preserve_project_limit_clamps,
            )
            print(json.dumps(plan))
            return 0
        if args.validate_project_settings:
            if validate_project_settings_json is None:
                raise RuntimeError("PyYAML is required for --validate-project-settings.")
            validate_project_settings_json(sys.stdin.read())
            return 0
        if args.plan_settings_restore:
            if plan_project_settings_restore is None:
                raise RuntimeError("PyYAML is required for --plan-settings-restore.")
            if args.backup_settings is None:
                raise ValueError("--backup-settings is required with --plan-settings-restore.")
            if args.backup_settings.is_symlink() or not args.backup_settings.is_file():
                raise ValueError(f"Refusing missing or symlinked backup settings file: {args.backup_settings}")
            backup_text = args.backup_settings.read_text(encoding="utf-8")
            plan = plan_project_settings_restore(backup_text, sys.stdin.read())
            print(json.dumps(plan))
            return 0
        if args.plan_skill_reconcile:
            plan = plan_project_skill_reconciliation(
                sys.stdin.read(),
                [str(u) for u in json.loads(args.desired_uris_json)],
                args.skills_section,
                state_path=args.managed_skills_file,
                project_key=args.project_key,
                known_managed_base_uris=[str(u) for u in json.loads(args.known_base_uris_json)],
                allowed_removal_base_uris=[str(u) for u in json.loads(args.allowed_removal_bases_json)],
                allowed_project_prefix=args.allowed_project_prefix,
            )
            print(json.dumps(plan))
            return 0
        if args.save_managed_skills:
            if args.managed_skills_file is None:
                raise ValueError("--managed-skills-file is required with --save-managed-skills.")
            save_managed_skills_state(
                args.managed_skills_file,
                args.project_key,
                args.skills_section,
                [str(u) for u in json.loads(args.desired_uris_json)],
            )
            return 0
        if args.render_template_src and args.render_template_dst:
            extra_uris = [str(u) for u in json.loads(args.extra_skill_uris_json)]
            excluded = [str(s) for s in json.loads(args.exclude_skills_json)]
            render_project_template_dir(
                args.render_template_src,
                args.render_template_dst,
                extra_skill_uris=extra_uris,
                exclude_skills=excluded,
                stamp_worker_limits=args.stamp_worker_limits,
                max_duration=args.max_duration,
                max_turns=args.max_turns,
                max_model_calls=args.max_model_calls,
                exempt_worker_limits=args.exempt_worker_limits,
            )
            return 0
        if args.inject_template_src and args.inject_template_dst:
            extra_uris = [str(u) for u in json.loads(args.extra_skill_uris_json)]
            inject_template_overlay_skills(args.inject_template_src, args.inject_template_dst, extra_uris)
            return 0
        if args.check_overlay_skill:
            pack_names = set(json.loads(args.pack_skills_json))
            declared_roles = [str(r) for r in json.loads(args.roles_json)]
            advisories = check_overlay_skill(
                args.check_overlay_skill,
                pack_names,
                declared_roles=declared_roles or None,
                pack=args.pack,
            )
            for adv in advisories:
                print(f"WARNING: {adv}", file=sys.stderr)
            return 0
        if args.render_harness_src and args.render_harness_dst:
            render_harness_config(
                args.render_harness_src,
                args.render_harness_dst,
                args.inference_project,
                args.gemini_location,
                args.claude_region,
                image_override=args.pin_image,
                base_yaml=args.base_harness_yaml,
            )
            return 0
        if not args.repo:
            parser.error("--repo is required unless another action flag is set.")
        result = parse_hub_project(args.repo, expected_pack=args.expected_pack, config_path=args.config)
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, (OSError, ValueError, json.JSONDecodeError)) or type(exc).__module__.startswith("yaml"):
            print(f"HUB-PROJECT PARSE ERROR: {exc}", file=sys.stderr)
            return 1
        raise
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
