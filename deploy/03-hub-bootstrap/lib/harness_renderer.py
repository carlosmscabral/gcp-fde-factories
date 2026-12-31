"""Vertex AI harness config renderer, overlay skill budget checker, and Dockerfile lint bridge.

Stamps inference project, quota project, and digest-pinned container images into Scion
harness-configs while rejecting placeholder or zero-digest image references.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import pathlib
import re
import shutil
import sys
from typing import Any

import yaml

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = SCRIPT_DIR.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

ZERO_DIGEST = "@sha256:" + ("0" * 64)
ADVISORY_OVERLAY_SKILL_LINES = 500
MAX_OVERLAY_SKILL_LINES = ADVISORY_OVERLAY_SKILL_LINES

def _assert_real_container_image(image_ref: str, src_path: pathlib.Path) -> None:
    """Fails closed when a harness-config image still holds a placeholder or zero digest."""
    if not image_ref or "REPLACE_" in image_ref or ZERO_DIGEST in image_ref:
        raise ValueError(
            f"Harness config '{src_path.name}' still references placeholder image '{image_ref}'. "
            "Run stage-release-kit.sh --mode rebuild with --antigravity-base-image / --claude-base-image, "
            "or pass --harness-image-antigravity / --harness-image-claude to bootstrap-hub-project.sh apply."
        )


def _alias_table_drift(harness: str, observed: Any) -> str | None:
    """Returns a drift message when the upstream base model_aliases differ from compat.yaml (ADR-025).

    If the base declares no model_aliases, the renderer has nothing to compare and returns None.
    """
    if not isinstance(observed, dict):
        return None
    for base in (SCRIPT_DIR.parent, REPO_ROOT, pathlib.Path("/opt/gcp-fde")):
        if (base / "scripts" / "lib" / "model_family.py").is_file() and str(base) not in sys.path:
            sys.path.insert(0, str(base))
    from scripts.lib.model_family import check_alias_table_drift

    return check_alias_table_drift(harness, observed)


def render_harness_config(
    src_yaml: pathlib.Path,
    dst_yaml: pathlib.Path,
    inference_project: str,
    gemini_location: str,
    claude_region: str,
    image_override: str = "",
    base_yaml: pathlib.Path | None = None,
) -> None:
    """Materializes customer Vertex AI project, region, and validated image onto an upstream Scion harness config."""
    overlay = yaml.safe_load(src_yaml.read_text(encoding="utf-8"))
    if not isinstance(overlay, dict):
        raise ValueError(f"Expected YAML mapping in {src_yaml}")

    if base_yaml is not None and base_yaml.is_file():
        base_data = yaml.safe_load(base_yaml.read_text(encoding="utf-8"))
        if not isinstance(base_data, dict):
            raise ValueError(f"Expected YAML mapping in base harness config {base_yaml}")
        data: dict[str, Any] = dict(base_data)
    else:
        data = {}

    for key in ("harness", "image", "user", "model", "auth_selected_type", "args"):
        if key in overlay and overlay[key] not in (None, ""):
            data[key] = overlay[key]
    data.setdefault("user", "scion")
    for forbidden_key in ("schema_version", "name", "resources"):
        data.pop(forbidden_key, None)

    if image_override:
        data["image"] = image_override
    _assert_real_container_image(str(data.get("image") or ""), src_yaml)

    env = dict(data.get("env") or {})
    if isinstance(overlay.get("env"), dict):
        env.update(overlay["env"])
    harness = str(data.get("harness") or "")
    # ADR-025: the cross-model gate resolves tiers through compat.yaml models.tier_aliases. Stage 03
    # refuses an upstream base with other model_aliases, so the gated table is the table that runs.
    drift = _alias_table_drift(harness, data.get("model_aliases"))
    if drift:
        raise ValueError(drift)
    if harness == "claude":
        env["CLAUDE_CODE_USE_VERTEX"] = "1"
        env["GOOGLE_CLOUD_LOCATION"] = claude_region
        env["CLOUD_ML_REGION"] = claude_region
        if inference_project:
            env["GOOGLE_CLOUD_PROJECT"] = inference_project
            env["GOOGLE_CLOUD_QUOTA_PROJECT"] = inference_project
            env["ANTHROPIC_VERTEX_PROJECT_ID"] = inference_project
    elif harness == "antigravity":
        env["GOOGLE_GENAI_USE_VERTEXAI"] = "true"
        env["GOOGLE_CLOUD_LOCATION"] = gemini_location
        env["AGY_ADC_AUTH"] = "true"
        if inference_project:
            env["GOOGLE_CLOUD_PROJECT"] = inference_project
            env["GOOGLE_CLOUD_QUOTA_PROJECT"] = inference_project
    data["env"] = env
    dst_yaml.parent.mkdir(parents=True, exist_ok=True)
    dst_yaml.write_text(yaml.safe_dump(data, sort_keys=False, width=120), encoding="utf-8")


def check_overlay_skill(
    skill_dir: pathlib.Path,
    pack_skill_names: set[str],
    *,
    declared_roles: list[str] | None = None,
    pack: str = "",
) -> list[str]:
    """Validates an overlay skill directory using the shared onboard_validator contract.

    Raises ValueError on structural or safety errors and returns advisory warnings
    (for example when SKILL.md exceeds 500 lines) without blocking Stage 03 apply.
    """
    for base in (SCRIPT_DIR.parent, REPO_ROOT, pathlib.Path("/opt/gcp-fde")):
        if (base / "scripts" / "lib" / "onboard_validator.py").is_file() and str(base) not in sys.path:
            sys.path.insert(0, str(base))
    from scripts.lib.onboard_validator import validate_overlay_skill_dir

    errors, warnings = validate_overlay_skill_dir(
        skill_dir,
        pack_skill_names,
        declared_roles=declared_roles,
        pack=pack,
    )
    if errors:
        raise ValueError(" | ".join(errors))
    return warnings


def _ensure_scripts_lib_on_path() -> None:
    """Adds the catalog repo, Release Kit, or container scripts/lib parent to sys.path lazily."""
    for base in (SCRIPT_DIR.parent, REPO_ROOT, pathlib.Path("/opt/gcp-fde")):
        if (base / "scripts" / "lib").is_dir() and str(base) not in sys.path:
            sys.path.insert(0, str(base))
            return


_ATTACHED_GUARDRAILS_LINE_RE = re.compile(
    r"^- Always read and enforce your project-attached guardrail skills:\s*(.+?)\.\s*$"
)


def _filter_excluded_guardrails_in_system_prompt(sys_prompt_path: pathlib.Path, excluded: set[str]) -> None:
    """Removes excluded skill names from the compiled project-attached guardrail line in system-prompt.md (P1-02)."""
    if not excluded or not sys_prompt_path.is_file():
        return
    lines = sys_prompt_path.read_text(encoding="utf-8").splitlines(keepends=True)
    updated: list[str] = []
    changed = False
    for line in lines:
        m = _ATTACHED_GUARDRAILS_LINE_RE.match(line.rstrip("\r\n"))
        if not m:
            updated.append(line)
            continue
        names = [tok.strip().strip("`") for tok in m.group(1).split(",") if tok.strip().strip("`")]
        kept = [n for n in names if n not in excluded]
        if kept == names:
            updated.append(line)
            continue
        changed = True
        if kept:
            nl = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            updated.append(
                f"- Always read and enforce your project-attached guardrail skills: "
                f"{', '.join(f'`{s}`' for s in kept)}.{nl}"
            )
    if changed:
        sys_prompt_path.write_text("".join(updated), encoding="utf-8")


def _skill_name_from_uri(uri: str) -> str:
    """Extracts the canonical skill name from a global or project Scion skill URI (F-11)."""
    _ensure_scripts_lib_on_path()
    from scripts.lib.io_utils import skill_base_uri

    base = skill_base_uri(uri).rstrip("/")
    return base.rsplit("/", 1)[-1].strip() if base else ""


def render_project_template_dir(
    src_tpl_dir: pathlib.Path,
    dst_tpl_dir: pathlib.Path,
    *,
    extra_skill_uris: list[str] | tuple[str, ...] = (),
    exclude_skills: list[str] | tuple[str, ...] = (),
    stamp_worker_limits: bool = False,
    max_duration: str = "",
    max_turns: int | None = None,
    max_model_calls: int | None = None,
    exempt_worker_limits: bool = False,
) -> dict[str, Any]:
    """Unified renderer staging one project-scoped Scion template for apply, overlay-sync, and rollback (H2).

    Strips excluded skill names from both compiled system-prompt.md guardrails and base
    scion-agent.yaml role_skills before appending deduped role-scoped overlay skill URIs
    (allowing a customer overlay skill to replace an excluded pack skill cleanly, F-11).
    When stamp_worker_limits=True on a non-exempt template, fills only unset max_duration,
    max_turns, and max_model_calls fields so hub_role='full' orchestrators stay exempt (ADR-019).
    """
    if dst_tpl_dir.exists():
        shutil.rmtree(dst_tpl_dir)
    shutil.copytree(src_tpl_dir, dst_tpl_dir)
    agent_yaml_path = dst_tpl_dir / "scion-agent.yaml"
    data = yaml.safe_load(agent_yaml_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML mapping in {agent_yaml_path}")

    excluded_set = {str(s).strip() for s in exclude_skills if str(s).strip()}
    if excluded_set:
        _filter_excluded_guardrails_in_system_prompt(dst_tpl_dir / "system-prompt.md", excluded_set)

    raw_existing_skills = list(data.get("skills") or [])
    existing_skills: list[Any] = []
    for item in raw_existing_skills:
        uri = str(item.get("uri") if isinstance(item, dict) else item).strip()
        if excluded_set and _skill_name_from_uri(uri) in excluded_set:
            continue
        existing_skills.append(item)
    seen_uris = {
        str(item.get("uri") if isinstance(item, dict) else item)
        for item in existing_skills
    }
    for uri in extra_skill_uris:
        clean_uri = str(uri or "").strip()
        if clean_uri and clean_uri not in seen_uris:
            existing_skills.append({"uri": clean_uri})
            seen_uris.add(clean_uri)
    data["skills"] = existing_skills

    # Stamp worker limits only on missing/empty keys so orchestrator templates stay exempt (M-F2-c).
    if stamp_worker_limits and not exempt_worker_limits:
        if max_duration and data.get("max_duration") in (None, ""):
            data["max_duration"] = str(max_duration)
        if max_turns is not None and data.get("max_turns") in (None, ""):
            data["max_turns"] = int(max_turns)
        if max_model_calls is not None and data.get("max_model_calls") in (None, ""):
            data["max_model_calls"] = int(max_model_calls)

    agent_yaml_path.write_text(yaml.safe_dump(data, sort_keys=False, width=120), encoding="utf-8")
    return {
        "max_duration": data.get("max_duration"),
        "max_turns": data.get("max_turns"),
        "max_model_calls": data.get("max_model_calls"),
        "exempt": bool(exempt_worker_limits),
    }


def inject_template_overlay_skills(
    src_tpl_dir: pathlib.Path,
    dst_tpl_dir: pathlib.Path,
    extra_skill_uris: list[str],
) -> None:
    """Backward-compatible wrapper delegating template staging to render_project_template_dir."""
    render_project_template_dir(
        src_tpl_dir,
        dst_tpl_dir,
        extra_skill_uris=extra_skill_uris,
        stamp_worker_limits=False,
    )


def describe_template_effective_limits(
    tpl_dir: pathlib.Path,
    *,
    existing_hub: bool,
    max_duration: str,
    max_turns: int,
    max_model_calls: int,
    exempt_worker_limits: bool = False,
) -> str:
    """Formats the effective max_* limits label printed by Stage 03 `plan` for one template (M-F2-e)."""
    agent_yaml_path = tpl_dir / "scion-agent.yaml"
    data = yaml.safe_load(agent_yaml_path.read_text(encoding="utf-8")) if agent_yaml_path.is_file() else {}
    if not isinstance(data, dict):
        data = {}
    tpl_dur = data.get("max_duration")
    tpl_turns = data.get("max_turns")
    tpl_calls = data.get("max_model_calls")
    if exempt_worker_limits or (tpl_dur not in (None, "") and tpl_turns not in (None, "") and tpl_calls not in (None, "")):
        dur = tpl_dur if tpl_dur not in (None, "") else "0s"
        turns = tpl_turns if tpl_turns not in (None, "") else 400
        calls = tpl_calls if tpl_calls not in (None, "") else 800
        return f"max_duration={dur} max_turns={turns} max_model_calls={calls} (exempt: hub_role=full)"
    if existing_hub:
        dur = tpl_dur if tpl_dur not in (None, "") else max_duration
        turns = tpl_turns if tpl_turns not in (None, "") else max_turns
        calls = tpl_calls if tpl_calls not in (None, "") else max_model_calls
        return f"max_duration={dur} max_turns={turns} max_model_calls={calls} (template-stamped)"
    return f"max_duration={max_duration} max_turns={max_turns} max_model_calls={max_model_calls} (hub-global)"


_DURATION_UNITS_NS: dict[str, int] = {
    "ns": 1,
    "us": 1_000,
    "µs": 1_000,
    "μs": 1_000,
    "ms": 1_000_000,
    "s": 1_000_000_000,
    "m": 60_000_000_000,
    "h": 3_600_000_000_000,
}
_DURATION_PART_RE = re.compile(r"((?:[0-9]+(?:\.[0-9]*)?)|(?:\.[0-9]+))(ns|us|µs|μs|ms|s|m|h)")
_ALLOWED_UNMEASURED_POLICIES: frozenset[str] = frozenset({"allow", "deny"})


def _normalize_duration_nanos(raw: Any) -> int | None:
    """Parses non-negative Go-style durations (including decimals and ns/us/ms) into integer nanoseconds."""
    text = str(raw or "").strip()
    if not text:
        return None
    if text == "0":
        return 0
    pos = 0
    total = Decimal(0)
    for match in _DURATION_PART_RE.finditer(text):
        if match.start() != pos:
            return None
        try:
            amount = Decimal(match.group(1))
        except InvalidOperation:
            return None
        total += amount * _DURATION_UNITS_NS[match.group(2)]
        pos = match.end()
    if pos != len(text) or pos == 0:
        return None
    return int(total)


def _normalize_duration_seconds(raw: Any) -> int | None:
    """Parses whole-second Go-style duration strings into total seconds, returning None otherwise."""
    nanos = _normalize_duration_nanos(raw)
    if nanos is None or nanos % 1_000_000_000 != 0:
        return None
    return nanos // 1_000_000_000


# Stage 03-managed scalar project settings restored by do_rollback (Q11-N6).
# Each entry maps (camelCase JSON key, snake_case JSON key, scion CLI key, value kind).
MANAGED_PROJECT_SETTINGS: tuple[tuple[str, str, str, str], ...] = (
    ("defaultHarnessConfig", "default_harness_config", "default_harness_config", "str"),
    ("defaultMaxDuration", "default_max_duration", "default_max_duration", "duration"),
    ("defaultMaxTurns", "default_max_turns", "default_max_turns", "int"),
    ("defaultMaxModelCalls", "default_max_model_calls", "default_max_model_calls", "int"),
    ("usageUnmeasuredPolicy", "usage_unmeasured_policy", "usageUnmeasuredPolicy", "str"),
)
_LIMIT_CLAMP_CLI_KEYS: frozenset[str] = frozenset({
    "default_max_duration",
    "default_max_turns",
    "default_max_model_calls",
})
_KNOWN_PROJECT_SETTING_KEYS: frozenset[str] = frozenset({
    "revision",
    "defaultTemplate",
    "default_template",
    "defaultResources",
    "default_resources",
    "templateOverrides",
    "template_overrides",
    "defaultGCPIdentity",
    "default_gcp_identity",
    "defaultHarnessAuth",
    "default_harness_auth",
    "defaultModel",
    "default_model",
    "defaultThinkingLevel",
    "default_thinking_level",
    "telemetryEnabled",
    "telemetry_enabled",
    "agentRoles",
    "agent_roles",
    "autoExposePorts",
    "auto_expose_ports",
    *(k for camel, snake, _, _ in MANAGED_PROJECT_SETTINGS for k in (camel, snake)),
})
_UNSAFE_SETTING_VALUE_RE = re.compile(r"[\x00-\x1f\x7f\\]")
_ASCII_UINT_RE = re.compile(r"^[0-9]+$", re.ASCII)


def _unwrap_project_settings(
    settings_json_text: str,
    *,
    allow_empty: bool = False,
    validate_shape: bool = False,
) -> dict[str, Any]:
    """Parses and unwraps a JSON object from `scion project settings get --format json`."""
    raw_text = (settings_json_text or "").strip()
    if not raw_text:
        if allow_empty:
            return {}
        raise ValueError("Expected JSON object from `scion project settings get --format json`, got empty input.")
    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object from `scion project settings get --format json`.")
    if "settings" in parsed:
        if not isinstance(parsed["settings"], dict):
            raise ValueError("Expected 'settings' wrapper in project settings JSON to be an object.")
        parsed = parsed["settings"]
    if validate_shape and parsed and not any(k in parsed for k in _KNOWN_PROJECT_SETTING_KEYS):
        raise ValueError("Project settings JSON contains no recognized setting keys or revision field.")
    return parsed


def _normalize_managed_setting(raw: Any, cli_key: str, kind: str) -> str:
    """Validates one scalar project setting value and rejects wrong types, surrogates, backslashes, or flags."""
    if isinstance(raw, (bool, dict, list)):
        raise ValueError(f"Managed project setting '{cli_key}' must be a scalar value.")
    if kind == "int":
        if isinstance(raw, int):
            if raw < 0:
                raise ValueError(f"Managed project setting '{cli_key}' must be a non-negative integer.")
            text = str(raw)
        elif isinstance(raw, str) and _ASCII_UINT_RE.fullmatch(raw.strip()):
            text = str(int(raw.strip()))
        else:
            raise ValueError(f"Managed project setting '{cli_key}' must be a non-negative ASCII integer.")
    else:
        if not isinstance(raw, str):
            raise ValueError(f"Managed project setting '{cli_key}' must be a string.")
        text = raw.strip()
        if kind == "duration" and _normalize_duration_nanos(text) is None:
            raise ValueError(f"Managed project setting '{cli_key}' must be a valid non-negative Go duration or '0'.")
        if cli_key == "usageUnmeasuredPolicy" and text not in _ALLOWED_UNMEASURED_POLICIES:
            raise ValueError(f"Managed project setting '{cli_key}' must be one of {sorted(_ALLOWED_UNMEASURED_POLICIES)}.")
    if not text:
        raise ValueError(f"Managed project setting '{cli_key}' cannot be empty.")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"Managed project setting '{cli_key}' contains invalid Unicode surrogates.") from exc
    if _UNSAFE_SETTING_VALUE_RE.search(text) or text.startswith("-"):
        raise ValueError(
            f"Managed project setting '{cli_key}' contains disallowed control characters, backslashes, or a leading hyphen."
        )
    return text


def _managed_setting_matches(backup_text: str, current_text: str, kind: str) -> bool:
    """Compares normalized managed project setting values, handling equivalent Go durations."""
    if backup_text == current_text:
        return True
    if kind == "duration":
        b_ns = _normalize_duration_nanos(backup_text)
        c_ns = _normalize_duration_nanos(current_text)
        return b_ns is not None and c_ns is not None and b_ns == c_ns
    return False


def _read_project_setting(
    parsed: dict[str, Any],
    camel: str,
    snake: str,
    *,
    cli_key: str = "",
    kind: str = "str",
    reject_conflict: bool = False,
) -> Any:
    """Reads one project setting using camelCase first and snake_case fallback, rejecting conflicting aliases when asked."""
    c_val = parsed.get(camel) if camel in parsed and parsed[camel] not in (None, "") else None
    s_val = parsed.get(snake) if snake in parsed and parsed[snake] not in (None, "") else None
    if reject_conflict and c_val is not None and s_val is not None:
        c_norm = _normalize_managed_setting(c_val, cli_key or camel, kind)
        s_norm = _normalize_managed_setting(s_val, cli_key or snake, kind)
        if not _managed_setting_matches(c_norm, s_norm, kind):
            raise ValueError(f"Conflicting aliases '{camel}' and '{snake}' for project setting '{cli_key or snake}'.")
    return c_val if c_val is not None else s_val


def validate_project_settings_json(settings_json_text: str) -> dict[str, Any]:
    """Validates a project settings JSON payload shape, managed scalar types, and alias consistency."""
    parsed = _unwrap_project_settings(settings_json_text, allow_empty=False, validate_shape=True)
    for camel, snake, cli_key, kind in MANAGED_PROJECT_SETTINGS:
        raw = _read_project_setting(parsed, camel, snake, cli_key=cli_key, kind=kind, reject_conflict=True)
        if raw is not None:
            _normalize_managed_setting(raw, cli_key, kind)
    return parsed


def plan_project_settings_restore(backup_json_text: str, current_json_text: str) -> dict[str, Any]:
    """Plans idempotent restore of Stage 03-managed project settings during rollback (Q11-N6).

    The planner touches only MANAGED_PROJECT_SETTINGS so unrelated project keys (such as
    defaultResources or templateOverrides) and Hub-wide settings on shared Hubs remain intact.
    Preserves explicit zero values (for example defaultMaxTurns=0) as set values rather than unset.
    """
    backup = validate_project_settings_json(backup_json_text)
    current = _unwrap_project_settings(current_json_text, allow_empty=False, validate_shape=True)
    set_pairs: list[dict[str, Any]] = []
    unset_keys: list[str] = []
    restored_limit_clamps: list[str] = []

    for camel, snake, cli_key, kind in MANAGED_PROJECT_SETTINGS:
        b_raw = _read_project_setting(backup, camel, snake, cli_key=cli_key, kind=kind, reject_conflict=True)
        try:
            c_raw = _read_project_setting(current, camel, snake, cli_key=cli_key, kind=kind, reject_conflict=True)
        except ValueError:
            c_raw = "__unparseable_live_value__"
        if b_raw is None:
            if c_raw is not None:
                unset_keys.append(cli_key)
            continue
        b_text = _normalize_managed_setting(b_raw, cli_key, kind)
        if c_raw is not None and c_raw != "__unparseable_live_value__":
            try:
                c_text = _normalize_managed_setting(c_raw, cli_key, kind)
            except ValueError:
                c_text = None
            if c_text is not None and _managed_setting_matches(b_text, c_text, kind):
                continue
        set_pairs.append({"key": cli_key, "value": b_text, "previous": None if c_raw is None else str(c_raw)})
        if cli_key in _LIMIT_CLAMP_CLI_KEYS:
            restored_limit_clamps.append(f"{cli_key}={b_text}")

    return {
        "set_pairs": set_pairs,
        "unset_keys": unset_keys,
        "restored_limit_clamps": restored_limit_clamps,
    }


def plan_legacy_project_limit_unset(
    settings_json_text: str,
    *,
    factory_max_duration: str,
    factory_max_turns: int,
    factory_max_model_calls: int,
    preserve_clamps: bool = False,
) -> dict[str, Any]:
    """Plans removal of legacy project-level defaultMax* clamps on a Scion Hub project (ADR-019, R2-H1).

    Unsets every active defaultMax* clamp by default so legacy Stage 03 values never keep clamping
    orchestrators after limits are raised in factory.yaml. Preserves active clamps only when
    preserve_clamps is True (explicit --preserve-project-limit-clamps opt-in).
    """
    parsed = _unwrap_project_settings(settings_json_text, allow_empty=True)
    if not parsed:
        return {"keys_to_unset": [], "cleared_mismatch_notes": [], "preserved_clamps": []}

    keys_to_unset: list[str] = []
    cleared_mismatch_notes: list[dict[str, Any]] = []
    preserved_clamps: list[dict[str, Any]] = []

    cur_dur = _read_project_setting(parsed, "defaultMaxDuration", "default_max_duration")
    if cur_dur is not None:
        if preserve_clamps:
            preserved_clamps.append({
                "key": "default_max_duration",
                "current": cur_dur,
                "factory": factory_max_duration,
            })
        else:
            keys_to_unset.append("default_max_duration")
            cur_sec = _normalize_duration_seconds(cur_dur)
            exp_sec = _normalize_duration_seconds(factory_max_duration)
            matches = str(cur_dur).strip() == str(factory_max_duration).strip() or (
                cur_sec is not None and exp_sec is not None and cur_sec == exp_sec
            )
            if not matches:
                cleared_mismatch_notes.append({
                    "key": "default_max_duration",
                    "current": cur_dur,
                    "factory": factory_max_duration,
                })

    for camel, snake, expected in (
        ("defaultMaxTurns", "default_max_turns", int(factory_max_turns)),
        ("defaultMaxModelCalls", "default_max_model_calls", int(factory_max_model_calls)),
    ):
        cur_val = _read_project_setting(parsed, camel, snake)
        if cur_val is not None:
            if preserve_clamps:
                preserved_clamps.append({
                    "key": snake,
                    "current": cur_val,
                    "factory": expected,
                })
            else:
                keys_to_unset.append(snake)
                try:
                    cur_int = int(cur_val)
                except (TypeError, ValueError):
                    cur_int = None
                if cur_int != expected:
                    cleared_mismatch_notes.append({
                        "key": snake,
                        "current": cur_val,
                        "factory": expected,
                    })

    return {
        "keys_to_unset": keys_to_unset,
        "cleared_mismatch_notes": cleared_mismatch_notes,
        "preserved_clamps": preserved_clamps,
    }


def resolve_external_managed_skills_path(
    hub_url: str,
    project_key: str,
    *,
    create_dir: bool = True,
) -> pathlib.Path:
    """Computes the operator-local XDG state path outside the repo working tree (INV-17, R2-M1).

    Keeping managed-skills state outside the git repository prevents untrusted agent PRs from
    forging state entries that would drive removal of operator-added skills.
    If create_dir is False, the function skips directory creation for dry-run previews (ISSUE-110).
    """
    import hashlib
    import os
    import urllib.parse

    xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
    if xdg_state:
        base_root = pathlib.Path(xdg_state)
    else:
        base_root = pathlib.Path(os.environ.get("HOME") or str(pathlib.Path.home())) / ".local" / "state"
    norm_hub = str(hub_url or "default-hub").strip().rstrip("/")
    parsed_hub = urllib.parse.urlparse(norm_hub)
    host_slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", (parsed_hub.netloc or norm_hub or "default")).strip("._-") or "hub"
    hub_hash = hashlib.sha256(norm_hub.encode("utf-8")).hexdigest()[:8]
    proj_slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(project_key or "default").strip()).strip("._-") or "default"
    target = base_root / "gcp-fde" / "managed-skills" / f"{host_slug[:40]}-{hub_hash}" / f"{proj_slug[:64]}.json"
    for anc in (target, *target.parents):
        if anc.is_symlink():
            raise ValueError(f"Refusing symlinked managed-skills state path: {anc}")
        if anc == anc.parent or anc.exists():
            break
    if create_dir:
        target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _read_managed_skills_file(state_path: pathlib.Path | None) -> dict[str, Any]:
    """Reads external managed-skills state JSON safely, refusing symlinked paths (INV-17)."""
    if state_path is None:
        return {"schema_version": "1", "projects": {}}
    for anc in (state_path, *state_path.parents):
        if anc.is_symlink():
            raise ValueError(f"Refusing symlinked managed-skills state path: {anc}")
        if anc == anc.parent or anc.exists():
            break
    if not state_path.is_file():
        return {"schema_version": "1", "projects": {}}
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unreadable managed-skills state file '{state_path}': {exc}") from exc
    if not isinstance(raw, dict):
        return {"schema_version": "1", "projects": {}}
    projects = raw.get("projects") if isinstance(raw.get("projects"), dict) else {}
    return {"schema_version": "1", "projects": projects}


def save_managed_skills_state(
    state_path: pathlib.Path,
    project_key: str,
    section: str,
    uris: list[str],
) -> None:
    """Atomically persists Stage 03 managed project-attached skill URIs for one project and section (M-F3-b)."""
    _ensure_scripts_lib_on_path()
    from scripts.lib.io_utils import safe_write_text_no_symlink

    if section not in ("pack_skills", "overlay_skills"):
        raise ValueError(f"Unsupported managed-skills section '{section}'.")
    state = _read_managed_skills_file(state_path)
    projects = dict(state.get("projects") or {})
    proj_entry = dict(projects.get(project_key) or {}) if isinstance(projects.get(project_key), dict) else {}
    proj_entry[section] = list(dict.fromkeys(str(u).strip() for u in uris if str(u).strip()))
    projects[project_key] = proj_entry
    state["projects"] = projects
    safe_write_text_no_symlink(state_path, json.dumps(state, indent=2, sort_keys=True) + "\n")


def plan_project_skill_reconciliation(
    existing_list_json: str,
    desired_uris: list[str],
    section: str,
    *,
    state_path: pathlib.Path | None = None,
    project_key: str = "default",
    known_managed_base_uris: list[str] | tuple[str, ...] = (),
    allowed_removal_base_uris: list[str] | tuple[str, ...] = (),
    allowed_project_prefix: str = "",
) -> dict[str, Any]:
    """Plans exact-URI add-before-remove reconciliation for project-attached Scion skills (M-F3-a, M-F3-b, R2-M1).

    Matches exclusively by canonical SkillBaseURI (never substring or optional skillName),
    removes stale versions by `entries[].id`, scope-constrains state-driven removals to known
    catalog global skills (pack_skills) or this project's overlay URI prefix (overlay_skills),
    and leaves operator-added project skills untouched.
    """
    _ensure_scripts_lib_on_path()
    from scripts.lib.io_utils import skill_base_uri

    if section not in ("pack_skills", "overlay_skills"):
        raise ValueError(f"Unsupported managed-skills section '{section}'.")

    raw_text = (existing_list_json or "").strip() or "[]"
    parsed = json.loads(raw_text)
    if isinstance(parsed, list):
        entries = parsed
    elif isinstance(parsed, dict):
        entries = parsed.get("entries") or parsed.get("skills") or parsed.get("items") or []
    else:
        entries = []

    live_entries: list[dict[str, str]] = []
    live_uris: set[str] = set()
    for item in entries:
        if isinstance(item, dict):
            uri = str(item.get("skillUri") or item.get("uri") or "").strip()
            eid = str(item.get("id") or "").strip()
            if uri:
                live_entries.append({"id": eid, "skillUri": uri})
                live_uris.add(uri)
        elif isinstance(item, str) and item.strip():
            live_entries.append({"id": "", "skillUri": item.strip()})
            live_uris.add(item.strip())

    clean_desired = list(dict.fromkeys(str(u).strip() for u in desired_uris if str(u).strip()))
    desired_set = set(clean_desired)
    desired_bases = {skill_base_uri(u) for u in clean_desired}

    state = _read_managed_skills_file(state_path)
    proj_state = state.get("projects", {}).get(project_key)
    prev_uris = (
        [str(u).strip() for u in (proj_state.get(section) or []) if str(u).strip()]
        if isinstance(proj_state, dict)
        else []
    )
    prev_set = set(prev_uris)
    prev_bases = {skill_base_uri(u) for u in prev_uris}
    known_bases = {skill_base_uri(u) for u in known_managed_base_uris if str(u).strip()}
    allowed_bases = {skill_base_uri(u) for u in allowed_removal_base_uris if str(u).strip()}

    def _is_within_section_scope(base_uri: str) -> bool:
        if section == "pack_skills":
            permitted = known_bases | allowed_bases | desired_bases
            return base_uri.startswith("skill://scion/global/") and base_uri in permitted
        proj_prefix = str(allowed_project_prefix or "").strip() or "skill://scion/project/"
        return base_uri.startswith(proj_prefix)

    to_add = [u for u in clean_desired if u not in live_uris]
    to_remove: list[dict[str, str]] = []
    seen_remove_keys: set[tuple[str, str]] = set()
    for entry in live_entries:
        uri = entry["skillUri"]
        if uri in desired_set:
            continue
        base = skill_base_uri(uri)
        if not _is_within_section_scope(base):
            continue
        if base in desired_bases or uri in prev_set or base in prev_bases or base in known_bases:
            rem_target = entry["id"] or uri
            dedup_key = (rem_target, uri)
            if dedup_key not in seen_remove_keys:
                seen_remove_keys.add(dedup_key)
                to_remove.append({"id": entry["id"], "target": rem_target, "skillUri": uri})

    post_add_uris = list(dict.fromkeys([*prev_uris, *clean_desired]))
    return {
        "to_add": to_add,
        "to_remove": to_remove,
        "post_add_uris": post_add_uris,
        "final_uris": clean_desired,
    }


def _lint_dockerfile_cli(dockerfile_path: pathlib.Path, verify_binaries_json: str) -> int:
    """Runs the 4-rule deterministic customer Dockerfile linter (strict mode) for Stage 03."""
    for base in (SCRIPT_DIR.parent, REPO_ROOT, pathlib.Path("/opt/gcp-fde")):
        if (base / "scripts" / "lib" / "dockerfile_linter.py").is_file() and str(base) not in sys.path:
            sys.path.insert(0, str(base))
    from scripts.lib.dockerfile_linter import validate_customer_dockerfile

    verify_bins = json.loads(verify_binaries_json) if verify_binaries_json else []
    report = validate_customer_dockerfile(dockerfile_path, strict=True, verify_binaries=verify_bins)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1

