#!/usr/bin/env python3
"""Thin CLI entrypoint for Stage 03 factory YAML parsing, harness rendering, and overlay checks.

Delegates parsing to lib/hub_project_parser.py and rendering/linting to lib/harness_renderer.py
while re-exporting public functions for backward-compatible test and Release Kit imports.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib.hub_project_parser import (  # noqa: E402
    ALL_OPTIONAL_ROLES,
    DEFAULT_CONFIG,
    LEAN_CORE_ROLES,
    MODEL_GARDEN_URL,
    UUID_RE,
    build_default_config,
    parse_hub_project,
    read_scion_project_id,
)

# Re-export harness renderer helpers lazily when PyYAML is available, while keeping --defaults stdlib-only.
try:
    from lib.harness_renderer import (  # noqa: E402, F401
        ADVISORY_OVERLAY_SKILL_LINES,
        MAX_OVERLAY_SKILL_LINES,
        ZERO_DIGEST,
        _assert_real_container_image,
        _lint_dockerfile_cli,
        check_overlay_skill,
        inject_template_overlay_skills,
        render_harness_config,
    )
except ImportError:  # pragma: no cover - bare python3 invoked only with --defaults
    pass

def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint parsing factory.yaml, linting Dockerfiles, checking skills, or rendering harnesses."""
    parser = argparse.ArgumentParser(description="Parse .factory/[<prefix>/]factory.yaml (schema_version 2).")
    parser.add_argument("--defaults", action="store_true", help="Print schema-derived Stage 03 default config JSON.")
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
    parser.add_argument("--extra-skill-uris-json", default="[]")
    parser.add_argument("--read-scion-project-id", type=pathlib.Path)
    parser.add_argument("--lint-dockerfile", type=pathlib.Path)
    parser.add_argument("--verify-binaries-json", default="[]")
    args = parser.parse_args(argv)
    try:
        if args.defaults:
            print(json.dumps(build_default_config(), separators=(",", ":")))
            return 0
        if args.lint_dockerfile:
            return _lint_dockerfile_cli(args.lint_dockerfile, args.verify_binaries_json)
        if args.read_scion_project_id:
            print(read_scion_project_id(args.read_scion_project_id))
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
