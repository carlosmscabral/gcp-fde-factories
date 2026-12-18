"""JSON Schema validator and single-source-of-truth default extractor for factory contracts.

Validates pack.yaml, compat.yaml, factory.yaml, Verdict JSON, Kaizen snapshots,
Kaizen proposals, and Gemini Enterprise manifests against schemas/*.json, and derives
runtime defaults directly from Draft 2020-12 schema `default` keywords without requiring
jsonschema at import time (M-01).
"""
from __future__ import annotations

import copy
import json
import pathlib
from typing import Any

from scripts.lib.io_utils import load_json, load_yaml


def find_schema_path(filename: str) -> pathlib.Path | None:
    """Locates schemas/<filename> inside a catalog repo, Release Kit, or runtime container."""
    here = pathlib.Path(__file__).resolve()
    parents = here.parents
    candidates: list[pathlib.Path] = []
    if len(parents) > 2:
        candidates.append(parents[2] / "schemas" / filename)
    if len(parents) > 1:
        candidates.append(parents[1] / "schemas" / filename)
    candidates.append(pathlib.Path("/opt/gcp-fde/schemas") / filename)
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _extract_object_defaults(node: dict[str, Any], *, descend_nullable: bool = False) -> dict[str, Any]:
    """Walks one JSON Schema object node and extracts nested `default` values cleanly."""
    out: dict[str, Any] = {}
    props = node.get("properties")
    if not isinstance(props, dict):
        return out
    for key, spec in props.items():
        if not isinstance(spec, dict):
            continue
        if "default" in spec:
            out[key] = copy.deepcopy(spec["default"])
            continue
        raw_type = spec.get("type")
        is_object = raw_type == "object" or (
            descend_nullable and isinstance(raw_type, list) and "object" in raw_type
        )
        if is_object and isinstance(spec.get("properties"), dict):
            nested = _extract_object_defaults(spec, descend_nullable=descend_nullable)
            if nested:
                out[key] = nested
    return out


def extract_schema_defaults(
    schema_path: pathlib.Path,
    *,
    section: str | None = None,
    descend_nullable: bool = False,
) -> dict[str, Any]:
    """Extracts canonical defaults from a Draft 2020-12 JSON Schema using pure stdlib JSON.

    If `section` is set (for example `'limits'` or `'limits.token_budgets'`), the helper
    navigates `properties` along that dotted path and returns defaults for that sub-object.
    """
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    node: dict[str, Any] = schema
    if section:
        for part in section.split("."):
            props = node.get("properties") if isinstance(node, dict) else None
            if not isinstance(props, dict) or not isinstance(props.get(part), dict):
                raise KeyError(f"Schema '{schema_path.name}' lacks object section '{section}'.")
            node = props[part]
    return _extract_object_defaults(node, descend_nullable=descend_nullable)


def extract_schema_pattern(schema_path: pathlib.Path, field_path: str) -> str:
    """Reads the regex pattern keyword for one dotted property path using stdlib JSON.

    Callers reuse schema patterns directly so validators never drift from factory.schema.json.
    """
    node: dict[str, Any] = load_json(schema_path)
    for part in field_path.split("."):
        props = node.get("properties") if isinstance(node, dict) else None
        if not isinstance(props, dict) or not isinstance(props.get(part), dict):
            raise KeyError(f"Schema '{schema_path.name}' lacks property '{field_path}'.")
        node = props[part]
    pattern = node.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise KeyError(f"Schema '{schema_path.name}' property '{field_path}' has no pattern.")
    return pattern


def _merge_missing_defaults(target: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    """Fills missing keys in target from defaults without clobbering explicit or null values."""
    merged = copy.deepcopy(target)
    for key, dval in defaults.items():
        if key not in merged:
            merged[key] = copy.deepcopy(dval)
        elif isinstance(merged[key], dict) and isinstance(dval, dict):
            merged[key] = _merge_missing_defaults(merged[key], dval)
    return merged


def apply_schema_defaults(instance: dict[str, Any], schema_path: pathlib.Path) -> dict[str, Any]:
    """Returns a copy of instance with missing fields populated from schema_path defaults."""
    defaults = extract_schema_defaults(schema_path, descend_nullable=False)
    return _merge_missing_defaults(instance, defaults)


def validate_against_schema(payload: dict[str, Any], schema_path: pathlib.Path) -> list[str]:
    """Validates payload against a Draft 2020-12 JSON Schema and returns error strings.

    Imports jsonschema lazily so zero-dependency commands such as `factory_onboard.py scan`
    run on bare Python + PyYAML environments without requiring jsonschema installed.
    """
    import jsonschema

    schema = load_json(schema_path)
    validator = jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())
    errors = sorted(validator.iter_errors(payload), key=lambda err: list(err.path))
    formatted: list[str] = []
    for err in errors:
        loc = ".".join(str(p) for p in err.path) or "<root>"
        formatted.append(f"{schema_path.name} [{loc}]: {err.message}")
    return formatted


def validate_yaml_file(yaml_path: pathlib.Path, schema_path: pathlib.Path) -> list[str]:
    """Loads a YAML document and validates it against schema_path."""
    return validate_against_schema(load_yaml(yaml_path), schema_path)
