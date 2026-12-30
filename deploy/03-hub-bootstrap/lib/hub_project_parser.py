"""Validated YAML parser for unified .factory/[<prefix>/]factory.yaml overlays (schema_version 2).

Resolves schemas offline inside catalog repos, Release Kits, and runtime containers while
enforcing pack matching, symlink/path-traversal guards, and fail-closed Claude opt-in.
"""
from __future__ import annotations

import copy
import json
import pathlib
import re
import sys
from typing import Any

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = SCRIPT_DIR.parent.parent
# Support both catalog repo (REPO_ROOT/scripts/lib) and offline Release Kit (SCRIPT_DIR.parent/scripts/lib) without shadowing (P2-L4).
_scripts_found = False
for _scripts_base in (SCRIPT_DIR.parent, REPO_ROOT, pathlib.Path("/opt/gcp-fde")):
    if (_scripts_base / "scripts" / "lib").is_dir():
        if str(_scripts_base) not in sys.path:
            sys.path.insert(0, str(_scripts_base))
        _scripts_found = True
        break
if not _scripts_found and str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Re-exported by parse_hub_project.py for backward-compatible Stage 03 imports (P2-L1, P3-L1).
from scripts.lib.onboard_roles import ALL_OPTIONAL_ROLES  # noqa: F401

MODEL_GARDEN_BASE = "https://console.cloud.google.com/vertex-ai/publishers/anthropic/model-garden"
ZERO_DIGEST = "@sha256:" + ("0" * 64)
ADVISORY_OVERLAY_SKILL_LINES = 500
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

LEAN_CORE_ROLES = frozenset({"coordinator", "developer", "code-reviewer", "security-auditor", "test-engineer"})
AGENT_QUOTA_LIMIT_KEYS = ("max_agents_per_project", "max_never_suspend_agents_per_project")
AGENT_QUOTA_MAX_VALUE = 10_000


def resolve_claude_model_garden() -> tuple[str, str]:
    """Resolves the active Claude reviewer model ID and Model Garden URL from compat.yaml (INV-24)."""
    try:
        from scripts.lib.model_family import resolve_claude_review_model

        model_id = resolve_claude_review_model()
        return model_id, f"{MODEL_GARDEN_BASE}/{model_id}"
    except (ImportError, ValueError, OSError):
        return "claude (tier: large from compat.yaml)", MODEL_GARDEN_BASE


def read_scion_project_id(settings_path: pathlib.Path) -> str:
    """Reads and UUID-validates hub.project_id from a Scion v0.4 .scion/settings.yaml file (costela H4)."""
    if not settings_path.is_file():
        return ""
    import yaml

    raw = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return ""
    hub = raw.get("hub")
    if not isinstance(hub, dict):
        return ""
    pid = str(hub.get("project_id") or "").strip()
    if not pid:
        return ""
    if not UUID_RE.fullmatch(pid):
        raise ValueError(f"Invalid hub.project_id UUID in {settings_path}: '{pid}'.")
    return pid


def _find_schema(filename: str) -> pathlib.Path | None:
    """Locates schemas/<filename> inside a Release Kit, catalog repo, or container image."""
    candidates = (
        SCRIPT_DIR.parent / "schemas" / filename,
        SCRIPT_DIR.parent.parent / "schemas" / filename,
        pathlib.Path(f"/opt/gcp-fde/schemas/{filename}"),
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _extract_schema_defaults_stdlib(node: dict[str, Any]) -> dict[str, Any]:
    """Walks a JSON Schema object node using pure stdlib so --defaults needs zero third-party deps (M-01)."""
    out: dict[str, Any] = {}
    props = node.get("properties")
    if not isinstance(props, dict):
        return out
    for key, spec in props.items():
        if not isinstance(spec, dict):
            continue
        if "default" in spec:
            out[key] = copy.deepcopy(spec["default"])
        elif spec.get("type") == "object" and isinstance(spec.get("properties"), dict):
            nested = _extract_schema_defaults_stdlib(spec)
            if nested:
                out[key] = nested
    return out


def build_default_config() -> dict[str, Any]:
    """Derives the Stage 03 runtime default config directly from schemas/factory.schema.json (M-01)."""
    schema_path = _find_schema("factory.schema.json")
    if schema_path is None:
        raise FileNotFoundError("Required schema 'factory.schema.json' not found alongside Stage 03 parser.")
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    sdef = _extract_schema_defaults_stdlib(schema)
    tb_props = schema["properties"]["limits"]["properties"]["token_budgets"]["properties"]
    tb_defaults = {
        "configured": False,
        "project_daily_tokens": 0,
        "project_monthly_tokens": 0,
        "action": str(tb_props["action"]["default"]),
        "unmeasured_harness_policy": str(tb_props["unmeasured_harness_policy"]["default"]),
    }
    agent_quotas_defaults = {k: {"state": "omitted", "value": None} for k in AGENT_QUOTA_LIMIT_KEYS}
    limits = {**sdef["limits"], "token_budgets": tb_defaults, "agent_quotas": agent_quotas_defaults}
    roster = {
        "preset": sdef["roster"]["preset"],
        "enabled_roles": [],
        "disabled_roles": [],
        "reviewer_replicas": sdef["roster"]["reviewer_replicas"],
    }
    monorepo = {**sdef["monorepo"], "agent_prefix": ""}
    toolchain = {
        "dockerfile": "",
        "tester_dockerfile": "",
        "verify_binaries": list(sdef["toolchain"]["verify_binaries"]),
        "tester_verify_binaries": list(sdef["toolchain"]["tester_verify_binaries"]),
        "pinned_image": "",
    }
    return {
        "schema_version": str(schema["properties"]["schema_version"]["const"]),
        "slug": "",
        "config_rel_path": ".factory/factory.yaml",
        "coordinator_brief_rel": ".factory/coordinator-bootstrap-brief.md",
        "pack": "",
        "mode": sdef["mode"],
        "deploy_target": "",
        "existing_hub": sdef["existing_hub"],
        "diversity_profile": sdef["diversity_profile"],
        "limits": limits,
        "exclude_skills": list(sdef["exclude_skills"]),
        "overlay_skills": list(sdef["overlay_skills"]),
        "kaizen": dict(sdef["kaizen"]),
        "harnesses": dict(sdef["harnesses"]),
        "model_routing": {},
        "monorepo": monorepo,
        "roster": roster,
        "toolchain": toolchain,
        "intake": dict(sdef["intake"]),
        "git_flow": {
            "ci_gate": str(sdef.get("git_flow", {}).get("ci_gate") or "auto"),
            "resolved_ci_gate": "verdict-gate",
        },
    }


DEFAULT_CONFIG: dict[str, Any] = build_default_config()


def _validate_schema(raw: dict[str, Any], schema_filename: str, *, require_validator: bool = False) -> None:
    """Validates raw YAML mapping against schema_filename. Fails closed when require_validator=True (M1)."""
    schema_path = _find_schema(schema_filename)
    if schema_path is None:
        if require_validator:
            raise ValueError(f"Required schema '{schema_filename}' not found alongside Stage 03 parser.")
        return
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:
        if require_validator:
            raise ValueError(
                f"jsonschema is required to validate v2 config against {schema_filename}. "
                "Run Stage 03 with the factory Python venv (/opt/gcp-fde/.venv/bin/python3 or .venv/bin/python)."
            ) from exc
        return
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    errs = [
        f"{'/'.join(str(p) for p in err.path) or '<root>'}: {err.message}"
        for err in sorted(validator.iter_errors(raw), key=lambda e: list(e.path))
    ]
    if errs:
        raise ValueError(f"{schema_filename} validation failed: " + " | ".join(errs))


def _resolve_config_path(repo: pathlib.Path, explicit_config: pathlib.Path | None = None) -> pathlib.Path | None:
    """Resolves explicit --config or .factory/factory.yaml safely inside repo and rejects legacy v1 files."""
    if explicit_config is not None:
        candidate = explicit_config if explicit_config.is_absolute() else (repo / explicit_config)
        resolved = candidate.resolve()
        try:
            resolved.relative_to(repo)
        except ValueError as exc:
            raise ValueError(f"Factory config path escapes repository root: '{explicit_config}'") from exc
        if not resolved.is_file():
            raise ValueError(f"Declared --config file does not exist: '{resolved}'")
        return resolved

    cand = repo / ".factory" / "factory.yaml"
    if cand.is_file():
        resolved = cand.resolve()
        try:
            resolved.relative_to(repo)
        except ValueError as exc:
            raise ValueError("Factory config path escapes repository root: '.factory/factory.yaml'") from exc
        return resolved

    if (repo / ".factory" / "hub-project.yaml").is_file():
        raise ValueError(
            "Legacy .factory/hub-project.yaml (schema_version 1) is no longer supported. "
            "Migrate to unified .factory/factory.yaml (schema_version 2) via `fde-factory onboard`."
        )
    return None


def _resolve_repo_rel_file(repo: pathlib.Path, rel: str, field_name: str) -> str:
    """Validates a repository-relative path does not escape repo_dir."""
    clean = str(rel or "").strip()
    if not clean:
        return ""
    resolved = (repo / clean).resolve()
    try:
        resolved.relative_to(repo)
    except ValueError as exc:
        raise ValueError(f"{field_name} escapes repository root: '{clean}'") from exc
    return clean


def _validate_routing_gate(raw: dict[str, Any]) -> list[str]:
    """Runs the shared cross-model routing gate from `scripts/lib/model_routing.py` (ADR-025).

    The gate lives in scripts/lib, so the parser finds it in the catalog repo, a Release Kit
    (`SCRIPT_DIR.parent`), or the runtime image. If none holds it, Stage 03 fails closed.
    """
    for base in (SCRIPT_DIR.parent, REPO_ROOT, pathlib.Path("/opt/gcp-fde")):
        if (base / "scripts" / "lib" / "model_routing.py").is_file() and str(base) not in sys.path:
            sys.path.insert(0, str(base))
    try:
        from scripts.lib.model_routing import validate_factory_routing
    except ImportError as exc:
        return [f"Cross-model routing gate unavailable ({exc}). Run Stage 03 from a complete Release Kit."]
    return validate_factory_routing(raw)


def parse_hub_project(
    repo_dir: pathlib.Path,
    expected_pack: str = "",
    config_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Loads and validates unified .factory/[<prefix>/]factory.yaml (schema_version 2)."""
    repo = repo_dir.resolve()
    cfg_path = _resolve_config_path(repo, config_path)
    if cfg_path is None:
        return json.loads(json.dumps(DEFAULT_CONFIG))

    import yaml

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{cfg_path} must contain a YAML mapping.")

    schema_ver = str(raw.get("schema_version") or "")
    if schema_ver != "2":
        raise ValueError(
            f"{cfg_path} declares unsupported schema_version '{schema_ver or 'missing'}'. "
            "Only schema_version '2' (.factory/factory.yaml) is supported."
        )
    for base in (SCRIPT_DIR.parent, REPO_ROOT, pathlib.Path("/opt/gcp-fde")):
        if (base / "scripts" / "lib" / "onboard_validator.py").is_file() and str(base) not in sys.path:
            sys.path.insert(0, str(base))
    from scripts.lib.onboard_validator import validate_confirmed_by, validate_no_legacy_max_wip
    mw_errs = validate_no_legacy_max_wip(raw)
    if mw_errs:
        raise ValueError(f"{cfg_path}: " + " | ".join(mw_errs))
    _validate_schema(raw, "factory.schema.json", require_validator=True)
    cb_errs = validate_confirmed_by(raw)
    if cb_errs:
        raise ValueError(f"{cfg_path}: " + " | ".join(cb_errs))
    from scripts.lib.ci_gate import resolve_effective_ci_gate, validate_ci_gate_and_commands
    ci_errs = validate_ci_gate_and_commands(raw)
    if ci_errs:
        raise ValueError(f"{cfg_path}: " + " | ".join(ci_errs))

    pack = str(raw.get("pack") or "")
    if expected_pack and pack and pack != expected_pack:
        raise ValueError(f"Pack mismatch: {cfg_path} declares pack '{pack}', but Release Kit is '{expected_pack}'.")

    mode = str(raw.get("mode") or "sandbox-direct")
    if mode not in ("sandbox-direct", "ci-only"):
        raise ValueError(f"Invalid mode '{mode}' in {cfg_path}. Expected 'sandbox-direct' or 'ci-only'.")

    diversity = str(raw.get("diversity_profile") or "cross-model")
    if diversity not in ("cross-vendor", "cross-model", "single-family"):
        raise ValueError(f"Invalid diversity_profile '{diversity}' in {cfg_path}.")

    raw_limits = raw.get("limits") if isinstance(raw.get("limits"), dict) else {}
    raw_tb_field = raw_limits.get("token_budgets")
    if raw_tb_field is not None and not isinstance(raw_tb_field, dict):
        raise ValueError(f"Invalid limits.token_budgets in {cfg_path}. Expected mapping or null.")
    raw_tb = raw_tb_field if isinstance(raw_tb_field, dict) else None
    if raw_tb is not None:
        max_cap = 1_000_000_000_000
        daily_raw = raw_tb.get("project_daily_tokens")
        monthly_raw = raw_tb.get("project_monthly_tokens")
        for field_name, raw_val in (("project_daily_tokens", daily_raw), ("project_monthly_tokens", monthly_raw)):
            if raw_val is not None and (isinstance(raw_val, bool) or not isinstance(raw_val, int)):
                raise ValueError(f"Invalid limits.token_budgets.{field_name} in {cfg_path}. Use an integer >= 0 or null.")
        daily_val = 0 if daily_raw is None else daily_raw
        monthly_val = 0 if monthly_raw is None else monthly_raw
        if daily_val < 0 or monthly_val < 0 or daily_val > max_cap or monthly_val > max_cap:
            raise ValueError(f"Invalid limits.token_budgets cap range in {cfg_path}. Allowed range is 0..{max_cap}.")
        if daily_val > 0 and monthly_val > 0 and monthly_val < daily_val:
            print(
                f"WARNING: {cfg_path} sets project_monthly_tokens ({monthly_val}) lower than project_daily_tokens ({daily_val}).",
                file=sys.stderr,
            )
        tb_action = str(raw_tb.get("action") or "pause_new")
        if tb_action not in ("pause_new", "suspend_and_pause", "notify_only"):
            raise ValueError(f"Invalid limits.token_budgets.action '{tb_action}' in {cfg_path}.")
        tb_unmeasured = str(raw_tb.get("unmeasured_harness_policy") or "allow")
        if tb_unmeasured not in ("allow", "deny"):
            raise ValueError(f"Invalid limits.token_budgets.unmeasured_harness_policy '{tb_unmeasured}' in {cfg_path}.")
        token_budgets = {
            "configured": True,
            "project_daily_tokens": daily_val,
            "project_monthly_tokens": monthly_val,
            "action": tb_action,
            "unmeasured_harness_policy": tb_unmeasured,
        }
    else:
        token_budgets = {
            "configured": False,
            "project_daily_tokens": 0,
            "project_monthly_tokens": 0,
            "action": "pause_new",
            "unmeasured_harness_policy": "allow",
        }
    from scripts.lib.onboard_validator import validate_agent_quotas

    quota_errs = validate_agent_quotas({"limits": raw_limits}, source_label=str(cfg_path))
    if quota_errs:
        raise ValueError(quota_errs[0])
    agent_quotas: dict[str, dict[str, Any]] = {}
    for quota_key in AGENT_QUOTA_LIMIT_KEYS:
        if quota_key not in raw_limits:
            agent_quotas[quota_key] = {"state": "omitted", "value": None}
        elif raw_limits.get(quota_key) is None:
            agent_quotas[quota_key] = {"state": "clear", "value": None}
        else:
            agent_quotas[quota_key] = {"state": "set", "value": raw_limits[quota_key]}

    limits = {
        "default_max_duration": str(raw_limits.get("default_max_duration") or "2h"),
        "default_max_turns": int(raw_limits.get("default_max_turns") or 60),
        "default_max_model_calls": int(raw_limits.get("default_max_model_calls") or 150),
        "auto_suspend_idle": bool(raw_limits.get("auto_suspend_idle", True)),
        "token_budgets": token_budgets,
        "agent_quotas": agent_quotas,
    }

    from scripts.lib.onboard_roles import (
        normalize_overlay_role,
        resolve_effective_roster,
        valid_roles_for_pack,
    )
    valid_pack_roles = valid_roles_for_pack(pack) if pack else None
    overlays: list[dict[str, Any]] = []
    for item in raw.get("overlay_skills") or []:
        if not isinstance(item, dict) or not item.get("dir"):
            raise ValueError(f"Invalid overlay_skills entry in {cfg_path}: {item!r}")
        rel = _resolve_repo_rel_file(repo, str(item["dir"]), "Overlay skill path")
        norm_roles: list[str] = []
        for raw_r in item.get("roles") or []:
            r_clean = normalize_overlay_role(str(raw_r), pack) if pack else str(raw_r).strip()
            if valid_pack_roles is not None and r_clean not in valid_pack_roles:
                raise ValueError(
                    f"Overlay skill '{rel}' in {cfg_path} targets unknown role '{raw_r}' for pack '{pack}'."
                )
            if r_clean and r_clean not in norm_roles:
                norm_roles.append(r_clean)
        overlays.append({"dir": rel, "version": str(item.get("version") or "1.0.0"), "roles": norm_roles})

    raw_kz = raw.get("kaizen") if isinstance(raw.get("kaizen"), dict) else {}
    kaizen = {
        "enabled": bool(raw_kz.get("enabled", True)),
        "schedule_cron": str(raw_kz.get("schedule_cron") or "0 0 * * *"),
        "time_zone": str(raw_kz.get("time_zone") or "America/Sao_Paulo"),
        "coordinator_agent": str(raw_kz.get("coordinator_agent") or "coordinator"),
    }

    raw_h = raw.get("harnesses") if isinstance(raw.get("harnesses"), dict) else {}
    claude_enabled = bool(raw_h.get("claude_model_garden_enabled", False))
    harnesses = {
        "default": str(raw_h.get("default") or "antigravity-vertex"),
        "claude_model_garden_enabled": claude_enabled,
        "vertex_gemini_location": str(raw_h.get("vertex_gemini_location") or "global"),
        "vertex_claude_region": str(raw_h.get("vertex_claude_region") or "global"),
    }
    if harnesses["default"] not in ("antigravity-vertex", "claude-vertex"):
        raise ValueError(f"Invalid harnesses.default '{harnesses['default']}' in {cfg_path}.")

    raw_routing = raw.get("model_routing") if isinstance(raw.get("model_routing"), dict) else {}
    uses_claude_routing = any(
        isinstance(spec, dict) and spec.get("harness") == "claude-vertex"
        for spec in raw_routing.values()
    )
    if not claude_enabled and (
        diversity == "cross-vendor" or harnesses["default"] == "claude-vertex" or uses_claude_routing
    ):
        claude_model, model_garden_url = resolve_claude_model_garden()
        raise ValueError(
            "Claude Vertex AI harness requested while harnesses.claude_model_garden_enabled is false. "
            f"Enable {claude_model} manually in Vertex AI Model Garden ({model_garden_url}) and set "
            "harnesses.claude_model_garden_enabled: true, OR switch diversity_profile to 'cross-model' "
            "(1P Vertex AI Gemini extra-large author + medium reviewer, zero hardcoded model IDs) or single-family."
        )

    raw_mono = raw.get("monorepo") if isinstance(raw.get("monorepo"), dict) else {}
    mono_subdir = _resolve_repo_rel_file(repo, str(raw_mono.get("subdir") or ""), "monorepo.subdir")
    monorepo = {
        "enabled": bool(raw_mono.get("enabled", False)),
        "subdir": mono_subdir,
        "agent_prefix": str(raw_mono.get("agent_prefix") or ""),
    }

    raw_roster = raw.get("roster") if isinstance(raw.get("roster"), dict) else {}
    preset = str(raw_roster.get("preset") or "lean")
    enabled_roles, disabled_roles, legacy_kaizen_migrated = resolve_effective_roster(
        raw,
        pack=pack,
        strict_kaizen=True,
        cfg_label=str(cfg_path),
    )
    if legacy_kaizen_migrated:
        print(
            f"WARNING: {cfg_path} contains a legacy v0.9.0 lean disabled_roles entry for 'kaizen-analyst' while kaizen.enabled=true. "
            "Auto-enabling 'kaizen-analyst' so daily-kaizen stays operational. Re-run `factory_onboard.py scan --emit-draft` to clean up factory.yaml.",
            file=sys.stderr,
        )
    roster = {
        "preset": preset,
        "enabled_roles": enabled_roles,
        "disabled_roles": disabled_roles,
        "reviewer_replicas": int(raw_roster.get("reviewer_replicas") or 1),
    }

    # Cross-model premise (ADR-025, INV-24): Stage 03 refuses a config whose effective reviewer
    # routing shares the author model family (or the author vendor under cross-vendor).
    routing_errors = _validate_routing_gate(raw)
    if routing_errors:
        raise ValueError(f"{cfg_path}: " + " | ".join(routing_errors))

    raw_tc = raw.get("toolchain") if isinstance(raw.get("toolchain"), dict) else {}
    df_rel = _resolve_repo_rel_file(repo, str(raw_tc.get("dockerfile") or ""), "toolchain.dockerfile")
    tester_df_rel = _resolve_repo_rel_file(repo, str(raw_tc.get("tester_dockerfile") or ""), "toolchain.tester_dockerfile")
    toolchain = {
        "dockerfile": df_rel,
        "tester_dockerfile": tester_df_rel,
        "verify_binaries": [str(x) for x in (raw_tc.get("verify_binaries") or []) if str(x).strip()],
        "tester_verify_binaries": [str(x) for x in (raw_tc.get("tester_verify_binaries") or []) if str(x).strip()],
        "pinned_image": str(raw_tc.get("pinned_image") or ""),
    }

    raw_intake = raw.get("intake") if isinstance(raw.get("intake"), dict) else {}
    intake_provider = str(raw_intake.get("provider") or "github")
    if intake_provider not in ("github", "azure_devops", "gitlab", "jira"):
        raise ValueError(f"Invalid intake.provider '{intake_provider}' in {cfg_path}.")
    raw_intake_cap = raw_intake.get("max_concurrent_issues")
    if raw_intake_cap is None:
        intake_cap = 4
    elif isinstance(raw_intake_cap, bool) or not isinstance(raw_intake_cap, int):
        raise ValueError(f"Invalid intake.max_concurrent_issues {raw_intake_cap!r} in {cfg_path}. Expected integer 1..20.")
    else:
        intake_cap = raw_intake_cap
    if intake_cap < 1 or intake_cap > 20:
        raise ValueError(f"Invalid intake.max_concurrent_issues {intake_cap} in {cfg_path}. Expected 1..20.")
    raw_veto = raw_intake.get("veto_labels")
    if raw_veto is None:
        veto_labels = ["type:epic", "owner:human", "epic", "type/epic", "kind/epic"]
    elif isinstance(raw_veto, list) and all(isinstance(v, str) and v.strip() for v in raw_veto):
        veto_labels = [v.strip() for v in raw_veto]
    else:
        raise ValueError(f"Invalid intake.veto_labels in {cfg_path}. Expected list of non-empty strings.")
    from scripts.lib.onboard_factory_v2 import effective_post_issue_updates

    intake = {
        "enabled": bool(raw_intake.get("enabled", False)),
        "provider": intake_provider,
        "max_concurrent_issues": intake_cap,
        "scope_label": str(raw_intake.get("scope_label") or ""),
        "release_label": str(raw_intake.get("release_label") or "factory:ready"),
        "hold_label": str(raw_intake.get("hold_label") or "factory:hold"),
        "veto_labels": veto_labels,
        "cadence_cron": str(raw_intake.get("cadence_cron") or "*/5 * * * *"),
        "time_zone": str(raw_intake.get("time_zone") or "America/Sao_Paulo"),
        "paused": bool(raw_intake.get("paused", False)),
        "post_issue_updates": effective_post_issue_updates(raw),
    }

    cfg_rel = cfg_path.relative_to(repo).as_posix()
    brief_rel = (cfg_path.parent / "coordinator-bootstrap-brief.md").relative_to(repo).as_posix()
    existing_hub = bool(raw.get("existing_hub", False))
    raw_gf = raw.get("git_flow") if isinstance(raw.get("git_flow"), dict) else {}
    ci_gate_plan = resolve_effective_ci_gate(repo, raw)
    return {
        "schema_version": schema_ver,
        "slug": str(raw.get("slug") or ""),
        "config_rel_path": cfg_rel,
        "coordinator_brief_rel": brief_rel,
        "pack": pack,
        "mode": mode,
        "deploy_target": str(raw.get("deploy_target") or ""),
        "existing_hub": existing_hub,
        "diversity_profile": diversity,
        "limits": limits,
        "exclude_skills": [str(s) for s in (raw.get("exclude_skills") or [])],
        "overlay_skills": overlays,
        "kaizen": kaizen,
        "harnesses": harnesses,
        "model_routing": raw_routing,
        "monorepo": monorepo,
        "roster": roster,
        "toolchain": toolchain,
        "intake": intake,
        "git_flow": {
            "ci_gate": str(raw_gf.get("ci_gate") or "auto"),
            "resolved_ci_gate": str(ci_gate_plan["resolved_gate"]),
        },
    }

