"""Cross-pack compatibility parity, schema meta-validation, and upstream lock cross-checks.

Keeps scripts/build.py thin while enforcing that all pack compat.yaml files stay synchronized on
Scion release pins, agent-team commit, and model defaults, and that every JSON Schema is valid Draft 2020-12.
"""
from __future__ import annotations

import pathlib

from scripts.lib.io_utils import load_json, load_yaml

CORE_VERSION = "0.8.0"


def check_all_schemas_valid(schemas_dir: pathlib.Path, required_names: tuple[str, ...]) -> list[str]:
    """Verifies every required schema exists and passes Draft202012Validator.check_schema."""
    import jsonschema

    errors: list[str] = []
    for name in required_names:
        schema_path = schemas_dir / name
        if not schema_path.exists():
            errors.append(f"Missing required schema: {schema_path}")
            continue
        try:
            schema = load_json(schema_path)
            jsonschema.Draft202012Validator.check_schema(schema)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Invalid Draft 2020-12 schema '{name}': {exc}")
    return errors


def check_cross_pack_compat_parity(repo_root: pathlib.Path) -> list[str]:
    """Confirms root compat.yaml and every packs/*/compat.yaml share identical scion, agent_team, and models."""
    errors: list[str] = []
    root_compat_path = repo_root / "compat.yaml"
    if not root_compat_path.exists():
        return ["Missing root compat.yaml."]
    root_cfg = load_yaml(root_compat_path)
    expected_scion = root_cfg.get("scion")
    expected_team = root_cfg.get("agent_team")
    expected_models = root_cfg.get("models")

    packs_dir = repo_root / "packs"
    if not packs_dir.is_dir():
        return errors
    for pack_compat in sorted(packs_dir.glob("*/compat.yaml")):
        cfg = load_yaml(pack_compat)
        rel = pack_compat.relative_to(repo_root).as_posix()
        if cfg.get("scion") != expected_scion:
            errors.append(f"Cross-pack drift: {rel} scion block differs from root compat.yaml.")
        if cfg.get("agent_team") != expected_team:
            errors.append(f"Cross-pack drift: {rel} agent_team block differs from root compat.yaml.")
        if cfg.get("models") != expected_models:
            errors.append(f"Cross-pack drift: {rel} models block differs from root compat.yaml.")
    return errors
