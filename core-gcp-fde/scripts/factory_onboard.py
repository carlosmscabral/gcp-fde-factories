#!/usr/bin/env python3
"""Thin CLI composition root for Day-0 onboarding, unified validate(), and Day-2 drift (Wave 2).

Owns zero-token <2s Tier-A scanning (with zero jsonschema dependency on `scan`), 2-block
/grill-me draft generation, unified fail-closed `validate` (schema + confirmed_by + AGENTS.md
<= 6 KB + 4-rule Dockerfile lint + skill collisions), atomic Layer 3 `.factory/[<prefix>/]factory.yaml`
emission with --dry-run and --pr, plus utility subcommands (`check`, `validate-dockerfile`).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

import yaml

SCRIPT_ROOT = pathlib.Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_ROOT.parent.parent if (SCRIPT_ROOT.parent.parent / "scripts" / "lib").exists() else SCRIPT_ROOT
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.lib.dockerfile_recipes import validate_customer_dockerfile
from scripts.lib.io_utils import assert_read_path_inside_repo, load_yaml
from scripts.lib.model_routing import describe_spawn_routing
from scripts.lib.onboard_emitter import emit_layer3_overlay
from scripts.lib.onboard_factory_v2 import (
    check_v2_readiness,
    compute_config_seed_provenance,
    compute_harness_config_prefix,
    validate_factory_repo,
)
from scripts.lib.onboard_git_ops import open_onboarding_pr
from scripts.lib.onboard_questions import build_draft_profile
from scripts.lib.onboard_scanner import detect_repo_drift, scan_repository_facts
from scripts.lib.onboard_tier_a import read_git_origin_url
from scripts.lib.onboard_summary import (
    build_blueprint_summary,
    render_blueprint_markdown,
    render_scan_sanity_check_markdown,
)
from scripts.lib.onboard_tui import (
    bind_reviewed_hazard_digests,
    confirm_interactive_emit,
    render_diff_preview,
    run_onboarding_wizard,
    supports_ansi_color,
)
from scripts.lib.onboard_validator import discover_factory_configs


def _resolve_toolchain_manifest(explicit: pathlib.Path | None, pack: str | None) -> pathlib.Path | None:
    """Resolves toolchain-manifest.json from explicit path or packs/<pack>/ when available."""
    if explicit is not None:
        return explicit
    if not pack:
        return None
    for cand in (
        REPO_ROOT / "packs" / pack / "toolchain-manifest.json",
        pathlib.Path(f"/opt/gcp-fde/{pack}-toolchain-manifest.json"),
    ):
        if cand.is_file():
            return cand
    return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses scan, validate, routing, summary, emit, wizard, check, and validate-dockerfile subcommands."""
    parser = argparse.ArgumentParser(description="Universal <2s scanner, unified validate(), and Layer 3 emitter.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan")
    p_scan.add_argument("--repo", type=pathlib.Path, required=True)
    p_scan.add_argument("--toolchain-manifest", type=pathlib.Path, default=None)
    p_scan.add_argument("--pack", choices=("adk", "gecx", "generic"), default=None)
    p_scan.add_argument("--track", choices=("express", "complete"), default="complete", help="Deprecated alias; 2-block interview is unified.")
    p_scan.add_argument(
        "--roster-preset",
        choices=("lean", "full"),
        default=None,
        help="Default lean preset (5 delivery roles + ephemeral Kaizen) or full agent-team SEP roster.",
    )
    p_scan.add_argument("--emit-draft", type=pathlib.Path, default=None)
    p_scan.add_argument(
        "--config",
        type=pathlib.Path,
        default=None,
        help="Explicit .factory/[<prefix>/]factory.yaml path for --drift or Day-2 --emit-draft seeding.",
    )
    p_scan.add_argument(
        "--subdir",
        default="",
        help="Optional monorepo subdirectory (maps 1:1 to monorepo.subdir) to scope stack, command, version, and CI workflow detection.",
    )
    p_scan.add_argument("--drift", action="store_true")
    p_scan.add_argument("--summary", action="store_true", help="Print Markdown Brownfield Discovery Sanity Check instead of raw JSON.")
    p_scan.add_argument("--json", action="store_true", help="Emit JSON output (default behavior).")
    p_scan.add_argument("--out", type=pathlib.Path, default=None)

    p_validate = sub.add_parser("validate", help="Unified fail-closed check: schema, confirmed_by, <= 2 KB AGENTS.md factory block, links, collisions, and Dockerfile.")
    p_validate.add_argument("--repo", type=pathlib.Path, required=True)
    p_validate.add_argument("--config", type=pathlib.Path, default=None, help="Optional relative or absolute path to .factory/[<prefix>/]factory.yaml.")
    p_validate.add_argument("--advisory-dockerfile", action="store_true", help="Downgrade Dockerfile linter findings to advisory.")
    p_validate.add_argument("--json", action="store_true", help="Emit JSON output (default behavior).")

    p_route = sub.add_parser("routing", help="Print the gated per-role scion start model arguments (cross-model gate, ADR-025).")
    p_route.add_argument("--repo", type=pathlib.Path, default=None, help="Target repository path (optional when --config is provided).")
    p_route.add_argument("--config", type=pathlib.Path, default=None, help="Optional path to .factory/[<prefix>/]factory.yaml.")
    p_route.add_argument("--role", default="", help="One role, for example code-reviewer (default: every enabled routed role).")

    p_check = sub.add_parser("check")
    p_check.add_argument("--profile", type=pathlib.Path, required=True)
    p_check.add_argument("--json", action="store_true", help="Emit JSON output (default behavior).")
    p_check.add_argument("--schema", type=pathlib.Path, default=None)

    p_summary = sub.add_parser("summary", help="Render a human-readable or JSON Factory Blueprint Summary for PO sign-off before emit.")
    p_summary.add_argument("--profile", type=pathlib.Path, required=True)
    p_summary.add_argument("--repo", type=pathlib.Path, default=None)
    p_summary.add_argument("--format", choices=("markdown", "json"), default="markdown")
    p_summary.add_argument("--json", action="store_true", help="Emit structured JSON summary (alias for --format json).")
    p_summary.add_argument("--replace-existing", action="store_true", help="Preview overwriting Day-2 values in existing factory.yaml with draft values.")

    p_emit = sub.add_parser("emit")
    p_emit.add_argument("--repo", type=pathlib.Path, required=True)
    p_emit.add_argument("--profile", type=pathlib.Path, required=True)
    p_emit.add_argument(
        "--pack-image",
        default="",
        help="Digest-pinned pack image (@sha256:...). Required only when emitting a Layer-3 Dockerfile for missing or heavy binaries.",
    )
    p_emit.add_argument("--force-knowledge", action="store_true", help="Overwrite existing .factory/knowledge/* files.")
    p_emit.add_argument("--replace-existing", action="store_true", help="Overwrite Day-2 values in existing factory.yaml with explicit draft values.")
    p_emit.add_argument("--dry-run", action="store_true", help="Preview unified diffs without writing any files.")
    p_emit.add_argument("--preview", action="store_true", help="Render human-readable brownfield diff previews (with ANSI colors on TTY).")
    p_emit.add_argument("--interactive", action="store_true", help="Show rendered diff preview and prompt before writing files.")
    p_emit.add_argument("--no-color", action="store_true", help="Disable ANSI color codes in rendered diff previews.")
    p_emit.add_argument("--pr", action="store_true", help="Commit emitted files on a branch, push origin, and open a PR via gh.")
    p_emit.add_argument("--acknowledge-workspace-hazards", action="store_true", help="Confirm untrusted workspace hooks/MCP were reviewed and neutralized.")
    p_emit.add_argument("--json", action="store_true", help="Emit JSON output (default behavior).")
    p_emit.add_argument("--schema", type=pathlib.Path, default=REPO_ROOT / "schemas" / "factory.schema.json")

    p_wiz = sub.add_parser("wizard", help="Interactive TUI wizard composing scan, Blueprint Summary, diff preview, and emit.")
    p_wiz.add_argument("--repo", type=pathlib.Path, required=True)
    p_wiz.add_argument("--pack", choices=("adk", "gecx", "generic"), default=None)
    p_wiz.add_argument("--roster-preset", choices=("lean", "full"), default=None)
    p_wiz.add_argument("--toolchain-manifest", type=pathlib.Path, default=None)
    p_wiz.add_argument("--pack-image", default="")
    p_wiz.add_argument("--confirmed-by", default="", help="Human PO or engineer provenance for confirmed_by.")
    p_wiz.add_argument("--mission", default="", help="Optional factory mission string.")
    p_wiz.add_argument("--diversity-profile", choices=("cross-vendor", "cross-model", "single-family"), default="", help="Optional diversity profile override (default: prompts for recommended cross-vendor).")
    p_wiz.add_argument("--claude-enabled", action="store_true", help="Confirm Anthropic Claude is enabled in Vertex AI Model Garden on inference_project_id.")
    p_wiz.add_argument("--force-knowledge", action="store_true")
    p_wiz.add_argument("--replace-existing", action="store_true")
    p_wiz.add_argument("--pr", action="store_true", help="Open onboarding PR when used with --yes.")
    p_wiz.add_argument("--yes", action="store_true", help="Accept inferred defaults without interactive prompts (aborts on blocking hazards).")
    p_wiz.add_argument("--no-color", action="store_true")
    p_wiz.add_argument("--schema", type=pathlib.Path, default=REPO_ROOT / "schemas" / "factory.schema.json")

    p_val = sub.add_parser("validate-dockerfile")
    p_val.add_argument("--dockerfile", type=pathlib.Path, required=True)
    p_val.add_argument("--verify-binary", action="append", default=[], help="Repeatable smoke-check command expected after USER.")
    p_val.add_argument("--strict", action="store_true", help="Fail closed on security and smoke-check findings.")
    p_val.add_argument("--json", action="store_true", help="Emit JSON output (default behavior).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Dispatches scan, validate, routing, summary, emit, wizard, check, and validate-dockerfile subcommands."""
    args = parse_args(argv)
    try:
        if args.cmd == "validate":
            if not args.repo.is_dir():
                raise ValueError(f"Repository directory does not exist: {args.repo}")
            report = validate_factory_repo(
                args.repo,
                config_path=args.config,
                schemas_dir=REPO_ROOT / "schemas",
                strict_dockerfile=not args.advisory_dockerfile,
            )
            print(json.dumps(report, indent=2))
            return 0 if report["ok"] else 1

        if args.cmd == "routing":
            # Coordinators call this before every spawn, so a gate failure blocks the spawn (ADR-025).
            if args.repo is None and args.config is None:
                raise ValueError("routing requires --repo or --config.")
            origin_url = ""
            resolved_repo: pathlib.Path | None = None
            if args.repo is not None:
                repo_abs = args.repo.resolve()
                configs = discover_factory_configs(repo_abs, args.config)
                if len(configs) != 1:
                    raise ValueError(f"Expected one factory config, found {len(configs)}. Pass --config.")
                cfg_path = configs[0]
                resolved_repo = repo_abs
                origin_url = read_git_origin_url(repo_abs)
            else:
                cfg_path = args.config.resolve()
                if not cfg_path.is_file():
                    raise ValueError(f"Declared --config file does not exist: {cfg_path}")
                # Resolve the enclosing Git repository root at any depth when --repo is omitted (P2-20, L4).
                top = subprocess.run(
                    ["git", "-C", str(cfg_path.parent), "rev-parse", "--show-toplevel"],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                )
                if top.returncode == 0 and top.stdout.strip():
                    resolved_repo = pathlib.Path(top.stdout.strip()).resolve()
                    origin_url = read_git_origin_url(resolved_repo)
            cfg_data = load_yaml(cfg_path) or {}
            tc = cfg_data.get("toolchain") if isinstance(cfg_data.get("toolchain"), dict) else {}
            has_custom_df = bool(
                tc.get("dockerfile")
                or tc.get("tester_dockerfile")
                or cfg_data.get("missing_binaries")
                or cfg_data.get("heavy_test_binaries")
            )
            if has_custom_df and not origin_url:
                print(
                    "WARNING: Custom Dockerfile declared but no Git origin resolved for --config. "
                    "Pass --repo <TARGET_REPO> so harness_config includes the repository origin hash.",
                    file=sys.stderr,
                )
            hc_prefix = compute_harness_config_prefix(
                str(cfg_data.get("pack") or "generic"),
                str(cfg_data.get("slug") or "customer"),
                cfg_data.get("monorepo") if isinstance(cfg_data.get("monorepo"), dict) else None,
                has_custom_df,
                origin_url=origin_url,
            )
            report = describe_spawn_routing(cfg_data, args.role, harness_config_prefix=hc_prefix)
            print(json.dumps(report, indent=2))
            return 0 if report.get("gate") == "pass" else 1

        if args.cmd == "validate-dockerfile":
            report = validate_customer_dockerfile(
                args.dockerfile,
                strict=args.strict,
                verify_binaries=args.verify_binary or None,
            )
            print(json.dumps(report, indent=2))
            return 0 if report["ok"] else 1

        if args.cmd == "scan":
            if args.drift and (args.emit_draft is not None or args.summary):
                print(
                    "ERROR: --drift cannot be combined with --emit-draft or --summary. Run `scan --drift` separately.",
                    file=sys.stderr,
                )
                return 2
            if not args.repo.is_dir():
                raise ValueError(f"Repository directory does not exist: {args.repo}")
            repo_abs = args.repo.resolve()
            seed_cfg: dict | None = None
            seed_cfg_rel: str | None = None
            seed_prov = ""
            # Seed Day-2 drafts from explicit --config or root .factory/factory.yaml without guessing monorepo siblings (P0-1, M-5).
            if args.emit_draft and not args.drift:
                if args.config is not None:
                    raw_cfg = args.config if args.config.is_absolute() else (repo_abs / args.config)
                    safe_cfg = assert_read_path_inside_repo(repo_abs, raw_cfg)
                    if not safe_cfg.is_file():
                        raise ValueError(f"Declared --config file does not exist: {safe_cfg}")
                    loaded_cfg = load_yaml(safe_cfg)
                    if not isinstance(loaded_cfg, dict) or str(loaded_cfg.get("schema_version") or "") != "2":
                        raise ValueError(
                            f"Declared --config '{safe_cfg}' is not a valid schema_version '2' factory.yaml mapping."
                        )
                    seed_cfg = loaded_cfg
                    seed_cfg_rel = safe_cfg.relative_to(repo_abs).as_posix()
                    seed_prov = compute_config_seed_provenance(repo_abs, safe_cfg)
                elif (repo_abs / ".factory" / "factory.yaml").is_file():
                    safe_cfg = assert_read_path_inside_repo(repo_abs, repo_abs / ".factory" / "factory.yaml")
                    loaded_cfg = load_yaml(safe_cfg)
                    if isinstance(loaded_cfg, dict) and str(loaded_cfg.get("schema_version") or "") == "2":
                        seed_cfg = loaded_cfg
                        seed_cfg_rel = safe_cfg.relative_to(repo_abs).as_posix()
                        seed_prov = compute_config_seed_provenance(repo_abs, safe_cfg)
                        siblings = sorted((repo_abs / ".factory").glob("*/factory.yaml"))
                        if siblings:
                            print(
                                "WARNING: Both root .factory/factory.yaml and monorepo sibling configs exist. "
                                "Seeding draft from root .factory/factory.yaml. Pass --config .factory/<prefix>/factory.yaml to target a sibling.",
                                file=sys.stderr,
                            )

            if seed_cfg and args.pack and str(seed_cfg.get("pack") or "") and args.pack != str(seed_cfg.get("pack")):
                raise ValueError(
                    f"Pack mismatch: --pack '{args.pack}' conflicts with seeded {seed_cfg_rel} (pack '{seed_cfg['pack']}'). "
                    "Omit --pack to keep the existing pack or edit the draft explicitly."
                )

            effective_pack = args.pack or (str(seed_cfg.get("pack") or "") if seed_cfg else None) or None
            existing_preset = str(((seed_cfg or {}).get("roster") or {}).get("preset") or "")
            effective_scan_preset = args.roster_preset or (existing_preset if existing_preset in ("lean", "full") else "lean")
            effective_subdir = (args.subdir or "").strip()
            if not effective_subdir and isinstance(seed_cfg, dict):
                seed_mono = seed_cfg.get("monorepo") if isinstance(seed_cfg.get("monorepo"), dict) else {}
                if seed_mono.get("enabled") and str(seed_mono.get("subdir") or "").strip():
                    effective_subdir = str(seed_mono["subdir"]).strip()
            tc_manifest = _resolve_toolchain_manifest(args.toolchain_manifest, effective_pack)
            payload = (
                detect_repo_drift(args.repo, tc_manifest, config_path=args.config, subdir=effective_subdir)
                if args.drift
                else scan_repository_facts(
                    args.repo,
                    tc_manifest,
                    pack=effective_pack,
                    track=args.track,
                    roster_preset=effective_scan_preset,
                    subdir=effective_subdir,
                )
            )
            if args.emit_draft and not args.drift:
                draft = build_draft_profile(
                    payload,
                    pack=args.pack,
                    track=args.track,
                    roster_preset=args.roster_preset if seed_cfg else effective_scan_preset,
                    existing_config=seed_cfg,
                    seed_provenance=seed_prov,
                )
                args.emit_draft.parent.mkdir(parents=True, exist_ok=True)
                args.emit_draft.write_text(yaml.safe_dump(draft, sort_keys=False), encoding="utf-8")
                payload["draft_profile_path"] = str(args.emit_draft)
                if seed_cfg_rel:
                    payload["seeded_from_existing_config"] = seed_cfg_rel
            encoded = (
                render_scan_sanity_check_markdown(payload)
                if (args.summary and not args.drift and not args.json)
                else json.dumps(payload, indent=2) + "\n"
            )
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(encoded, encoding="utf-8")
            else:
                print(encoded, end="")
            return 0

        if args.cmd == "wizard":
            if not args.repo.is_dir():
                raise ValueError(f"Repository directory does not exist: {args.repo}")
            tc_manifest = _resolve_toolchain_manifest(args.toolchain_manifest, args.pack)
            use_color = supports_ansi_color(sys.stderr, force=False if args.no_color else None)
            outcome = run_onboarding_wizard(
                args.repo,
                pack=args.pack,
                roster_preset=args.roster_preset,
                toolchain_manifest=tc_manifest,
                pack_image=args.pack_image,
                schema_path=args.schema,
                force_knowledge=args.force_knowledge,
                replace_existing=args.replace_existing,
                color=use_color,
                auto_yes=args.yes,
                open_pr=args.pr,
                confirmed_by=args.confirmed_by,
                mission=args.mission,
                diversity_profile=args.diversity_profile,
                claude_enabled=args.claude_enabled,
            )
            print(json.dumps(outcome, indent=2))
            if outcome["status"] == "applied":
                return 0
            return 1 if outcome["status"] == "pr_failed" else 2

        profile = load_yaml(args.profile)
        if not isinstance(profile, dict):
            raise ValueError(f"Profile must be a YAML mapping: {args.profile}")

        if args.cmd == "summary":
            summary = build_blueprint_summary(
                profile,
                repo_dir=args.repo,
                replace_existing=args.replace_existing,
            )
            if args.json or args.format == "json":
                print(json.dumps(summary, indent=2))
            else:
                print(render_blueprint_markdown(summary), end="")
            return 0

        if args.cmd == "check":
            schema_path = args.schema or (REPO_ROOT / "schemas" / "factory.schema.json")
            report = check_v2_readiness(profile, schema_path)
            print(json.dumps(report, indent=2))
            return 0 if report["ready"] else 1

        preview_stream = sys.stderr if args.interactive else sys.stdout
        use_color = supports_ansi_color(preview_stream, force=False if args.no_color else None)
        ack_hazards = args.acknowledge_workspace_hazards
        open_pr = args.pr
        emit_profile = profile
        if args.interactive and not args.dry_run:
            preview_report = emit_layer3_overlay(
                args.repo,
                profile,
                args.pack_image,
                args.schema,
                force_knowledge=args.force_knowledge,
                dry_run=True,
                acknowledge_hazards=ack_hazards,
                replace_existing=args.replace_existing,
            )
            decision, reviewed_digests = confirm_interactive_emit(
                preview_report, color=use_color, allow_pr=True, default_pr=args.pr
            )
            if decision == "abort":
                print(json.dumps({"ok": False, "aborted": True, "reason": "operator_declined"}, indent=2))
                return 2
            if reviewed_digests:
                emit_profile = bind_reviewed_hazard_digests(profile, reviewed_digests)
            # Interactive operator consent strictly governs local vs PR write (M7).
            open_pr = decision == "pr"

        result = emit_layer3_overlay(
            args.repo,
            emit_profile,
            args.pack_image,
            args.schema,
            force_knowledge=args.force_knowledge,
            dry_run=args.dry_run,
            acknowledge_hazards=ack_hazards,
            replace_existing=args.replace_existing,
        )
        if open_pr and args.dry_run:
            result["pr_landing"] = {"status": "skipped", "reason": "dry_run"}
        elif open_pr:
            base_branch = str((emit_profile.get("git_flow") or {}).get("base_branch") or "main")
            repo_abs = args.repo.resolve()
            extra_stage: list[str] = []
            for ov in emit_profile.get("overlay_skills") or []:
                if isinstance(ov, dict) and ov.get("dir") and (repo_abs / str(ov["dir"])).exists():
                    extra_stage.append(str(ov["dir"]))
            tc = emit_profile.get("toolchain") if isinstance(emit_profile.get("toolchain"), dict) else {}
            for df_key in ("dockerfile", "tester_dockerfile"):
                if tc.get(df_key) and (repo_abs / str(tc[df_key])).is_file():
                    extra_stage.append(str(tc[df_key]))
            result["pr_landing"] = open_onboarding_pr(
                repo_abs,
                str(emit_profile["slug"]),
                base_branch,
                list(dict.fromkeys([*result["emitted_files"], *extra_stage])),
                git_support_tier=str(emit_profile.get("git_support_tier") or "native_github"),
            )
        if args.dry_run and args.preview and not args.json:
            print(render_diff_preview(result, color=use_color), end="")
        else:
            print(json.dumps(result, indent=2))
        if args.dry_run and result.get("blocking_hazards") and not ack_hazards:
            return 2
        if open_pr and (result.get("pr_landing") or {}).get("status") in ("failed", "committed_push_failed", "pushed_pr_failed"):
            return 1
        return 0
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
