"""Vertex AI harness config renderer, overlay skill budget checker, and Dockerfile lint bridge.

Stamps inference project, quota project, and digest-pinned container images into Scion
harness-configs while rejecting placeholder or zero-digest image references.
"""
from __future__ import annotations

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


def inject_template_overlay_skills(
    src_tpl_dir: pathlib.Path,
    dst_tpl_dir: pathlib.Path,
    extra_skill_uris: list[str],
) -> None:
    """Stages a copy of a Release Kit template with project-scoped overlay skill URIs appended.

    Leaves the source Release Kit directory untouched so repeated runs and sibling projects
    never leak role-scoped overlay skills across Hub projects.
    """
    if dst_tpl_dir.exists():
        shutil.rmtree(dst_tpl_dir)
    shutil.copytree(src_tpl_dir, dst_tpl_dir)
    agent_yaml_path = dst_tpl_dir / "scion-agent.yaml"
    data = yaml.safe_load(agent_yaml_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML mapping in {agent_yaml_path}")
    existing_skills = list(data.get("skills") or [])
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
    agent_yaml_path.write_text(yaml.safe_dump(data, sort_keys=False, width=120), encoding="utf-8")


def _lint_dockerfile_cli(dockerfile_path: pathlib.Path, verify_binaries_json: str) -> int:
    """Runs the 4-rule deterministic customer Dockerfile linter (strict mode) for Stage 03."""
    for base in (SCRIPT_DIR.parent, REPO_ROOT, pathlib.Path("/opt/gcp-fde")):
        if (base / "scripts" / "lib" / "dockerfile_recipes.py").is_file() and str(base) not in sys.path:
            sys.path.insert(0, str(base))
    from scripts.lib.dockerfile_recipes import validate_customer_dockerfile

    verify_bins = json.loads(verify_binaries_json) if verify_binaries_json else []
    report = validate_customer_dockerfile(dockerfile_path, strict=True, verify_binaries=verify_bins)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1

