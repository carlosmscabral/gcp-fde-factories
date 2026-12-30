"""Streamlined 2-block /grill-me selector and pre-filled v2 draft factory.yaml builder.

Loads core-gcp-fde/data/grill-questions.yaml and generates pre-filled unified v2 factory.yaml
drafts so the LLM never re-asks Tier-A facts and surfaces the lean (5-role) vs full (agent-team)
tradeoff explicitly to the PO.
"""
from __future__ import annotations

import copy
import pathlib
import re
from typing import Any

from scripts.lib.dockerfile_linter import INSTALL_RECIPES
from scripts.lib.io_utils import assert_read_path_inside_repo, find_core_data_file, load_yaml
from scripts.lib.model_routing import RECOMMENDED_DIVERSITY_PROFILE, build_default_harnesses_and_routing
from scripts.lib.onboard_factory_v2 import (
    DEFAULT_FACTORY_INTAKE,
    SEED_PROVENANCE_KEY,
    default_token_budgets,
    effective_post_issue_updates,
)
from scripts.lib.onboard_roles import (
    default_pack_version,
    is_legacy_lean_kaizen_disable,
    propose_roles,
    recommend_pack,
    resolve_pack_deploy_target,
)
from scripts.lib.onboard_summary import DEFAULT_KAIZEN, DEFAULT_LIMITS, load_pack_skill_catalog

SLUG_CLEAN_RE = re.compile(r"[^a-z0-9-]+")


def _find_questions_yaml(explicit_path: pathlib.Path | None = None) -> pathlib.Path:
    """Locates grill-questions.yaml across explicit path, repo root, Release Kit, or container."""
    if explicit_path and explicit_path.is_file():
        return explicit_path
    return find_core_data_file("grill-questions.yaml")


def _sanitize_slug(raw_name: str) -> str:
    """Converts a directory name into a schema-valid lowercase slug (2..33 chars)."""
    cleaned = SLUG_CLEAN_RE.sub("-", raw_name.lower()).strip("-")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"app-{cleaned}" if cleaned else "app-factory"
    if len(cleaned) < 2:
        cleaned = f"{cleaned}-app"
    return cleaned[:33].rstrip("-") or "app-factory"


def _default_intake_from_scan(
    scan_facts: dict[str, Any], *, omit_best_effort_post_updates: bool = False
) -> dict[str, Any]:
    """Derives opt-in Delta Watcher and GitHub Issue commentary defaults from detected CI/hosting signals."""
    tier_a = scan_facts.get("tier_a") or {}
    remote_host = str(tier_a.get("remote_host") or "")
    ci_platform = str((scan_facts.get("git_flow") or {}).get("ci_platform") or "github-actions")
    provider_map = {
        "github-actions": "github",
        "azure-devops": "azure_devops",
        "gitlab-ci": "gitlab",
    }
    provider = remote_host if remote_host in ("github", "gitlab", "azure_devops") else provider_map.get(ci_platform, "github")
    post_updates = effective_post_issue_updates(scan_facts)
    intake = {
        **DEFAULT_FACTORY_INTAKE,
        "provider": provider,
        "post_issue_updates": post_updates,
    }
    # Omit post_issue_updates from best_effort drafts so tier-derived false never masks human opt-out across migrations (R2-M1).
    if omit_best_effort_post_updates and not post_updates:
        intake.pop("post_issue_updates", None)
    return intake


def _prefill_for_field(field_path: str, scan_facts: dict[str, Any], pack: str, roster: dict[str, Any]) -> Any:
    """Extracts pre-filled Tier-A scan evidence so /grill-me never re-asks discovered facts."""
    tier_a = scan_facts.get("tier_a") or {}
    default_harnesses, default_routing = build_default_harnesses_and_routing("cross-model")
    pack_skills = load_pack_skill_catalog(pack)
    mapping: dict[str, Any] = {
        "mission": {
            "recommended_pack": pack,
            "monorepo": scan_facts.get("monorepo"),
            "git_support_tier": scan_facts.get("git_support_tier", "native_github"),
        },
        "pack": pack,
        "commands": {
            "commands": scan_facts.get("commands"),
            "ci_workflow_pointers": tier_a.get("ci_workflow_pointers", []),
            "task_wrappers": tier_a.get("task_wrappers", []),
            "package_json_script_keys": tier_a.get("package_json_script_keys", []),
        },
        "monorepo": scan_facts.get("monorepo"),
        "toolchain": {
            "runtime_versions": scan_facts.get("runtime_versions", {}),
            "missing_binaries": scan_facts.get("missing_binaries", []),
            "heavy_test_binaries": scan_facts.get("heavy_test_binaries", []),
            "unsupported_binaries": scan_facts.get("unsupported_binaries", []),
            "private_registries": tier_a.get("private_registries", []),
            "env_example_keys": tier_a.get("env_example_keys", []),
            "local_services": tier_a.get("local_services", []),
            "tier_c_warnings": tier_a.get("tier_c_warnings", []),
        },
        "absorbed_conventions": {
            "pack_project_skills": pack_skills["project_skills"],
            "overlay_skills": [],
            "exclude_skills": [],
            "ai_files_detected": scan_facts.get("ai_files_detected", []),
            "skill_collisions": scan_facts.get("skill_collisions", []),
            "advisory_findings": scan_facts.get("advisory_findings", []),
            "detected_sdd_framework": scan_facts.get("detected_sdd_framework"),
            "recommended_sdd_mode": "lite" if scan_facts.get("is_greenfield") else "none",
        },
        "mode": {
            "mode": "sandbox-direct",
            "deploy_target": scan_facts.get("suggested_deploy_target"),
            "diversity_profile": "cross-model",
            "recommended_diversity_profile": RECOMMENDED_DIVERSITY_PROFILE,
            "harnesses": default_harnesses,
            "model_routing": default_routing,
            "limits": {
                **DEFAULT_LIMITS,
                "token_budgets": default_token_budgets(str(roster.get("preset") or "lean")),
            },
            "kaizen": dict(DEFAULT_KAIZEN),
        },
        "roster": roster,
        "intake": _default_intake_from_scan(scan_facts),
        "invariants": {"modernization_gaps_for_wave_0": scan_facts.get("modernization_gaps", [])},
    }
    return mapping.get(field_path)


def select_grill_questions(
    pack: str,
    track: str = "complete",
    scan_facts: dict[str, Any] | None = None,
    questions_path: pathlib.Path | None = None,
    roster_preset: str = "lean",
) -> list[dict[str, Any]]:
    """Returns the streamlined 2-block /grill-me interview pre-filled with Tier-A evidence."""
    facts = scan_facts or {}
    raw = load_yaml(_find_questions_yaml(questions_path))
    questions = raw.get("questions") if isinstance(raw, dict) else []
    roster = propose_roles(facts, pack=pack, track=track, roster_preset=roster_preset)

    selected: list[dict[str, Any]] = []
    for item in questions:
        if not isinstance(item, dict):
            continue
        packs = item.get("applies_to_packs") or ["all"]
        if "all" not in packs and pack not in packs:
            continue
        entry: dict[str, Any] = {
            "id": str(item["id"]),
            "block": str(item.get("block") or "po"),
            "pillar": str(item["pillar"]),
            "field_path": str(item["field_path"]),
            "prompt": str(item["prompt"]),
            "why_we_ask": str(item["why_we_ask"]),
            "challenge_prompt": str(item["challenge_prompt"]),
        }
        prefilled = _prefill_for_field(entry["field_path"], facts, pack, roster)
        if prefilled is not None:
            entry["prefilled_from_scan"] = prefilled
        selected.append(entry)
    return selected


def _derive_recipe_verify_commands(binaries: list[Any]) -> list[str]:
    """Derives verify smoke commands strictly from INSTALL_RECIPES so strict Dockerfile linting matches (M5)."""
    cmds: list[str] = []
    for binary in binaries:
        recipe = INSTALL_RECIPES.get(str(binary))
        if recipe:
            for part in recipe.smoke_cmd.split("&&"):
                cmd = " ".join(part.strip().split())
                if cmd and cmd not in cmds:
                    cmds.append(cmd)
    return cmds


def _seed_draft_from_existing(
    existing_config: dict[str, Any],
    scan_facts: dict[str, Any],
    *,
    pack: str | None = None,
    track: str = "complete",
    pack_version: str | None = None,
    roster_preset: str | None = None,
    seed_provenance: str = "",
) -> dict[str, Any]:
    """Seeds a Day-2 draft from an existing v2 factory.yaml while refreshing only static scan facts (P0-1, N-1)."""
    draft = copy.deepcopy(existing_config)
    draft["schema_version"] = "2"
    if seed_provenance:
        draft[SEED_PROVENANCE_KEY] = seed_provenance
    if pack_version:
        draft["pack_version"] = pack_version

    # Refresh static repository discovery signals without clobbering Day-2 PO or Engineering choices.
    draft["detected_binaries"] = list(scan_facts.get("detected_binaries") or [])
    draft["missing_binaries"] = list(scan_facts.get("missing_binaries") or [])
    draft["heavy_test_binaries"] = list(scan_facts.get("heavy_test_binaries") or [])
    draft["ai_files_detected"] = list(scan_facts.get("ai_files_detected") or [])

    existing_ks = [str(x) for x in (draft.get("knowledge_sources") or []) if str(x).strip()]
    for src in (scan_facts.get("knowledge_sources") or []):
        src_s = str(src).strip()
        if src_s and src_s not in existing_ks:
            existing_ks.append(src_s)
    draft["knowledge_sources"] = existing_ks

    scan_gf = scan_facts.get("git_flow") if isinstance(scan_facts.get("git_flow"), dict) else {}
    if isinstance(draft.get("git_flow"), dict):
        if scan_gf.get("workflows"):
            draft["git_flow"]["workflows"] = list(scan_gf["workflows"])
        cur_tpl = str(draft["git_flow"].get("pr_template") or "").strip()
        repo_path = str(scan_facts.get("repo_path") or "")
        still_there = False
        if cur_tpl and not pathlib.Path(cur_tpl).is_absolute():
            if repo_path:
                try:
                    safe_tpl = assert_read_path_inside_repo(pathlib.Path(repo_path), pathlib.Path(cur_tpl))
                    still_there = safe_tpl.exists()
                except (OSError, ValueError):
                    still_there = False
            else:
                # Preserve the operator value when synthetic scan facts omit repo_path.
                still_there = True
        # Keep an operator-selected template that still exists inside the repo (including GitLab/ADO paths).
        if not still_there and "pr_template" in scan_gf:
            draft["git_flow"]["pr_template"] = scan_gf["pr_template"]

    # Union newly detected recipe smoke commands into toolchain without wiping operator overrides.
    tc = dict(draft.get("toolchain") or {}) if isinstance(draft.get("toolchain"), dict) else {}
    verify_bins = [str(x) for x in (tc.get("verify_binaries") or []) if str(x).strip()]
    for cmd in _derive_recipe_verify_commands(draft["missing_binaries"]):
        if cmd not in verify_bins:
            verify_bins.append(cmd)
    tc["verify_binaries"] = verify_bins
    tester_verify_bins = [str(x) for x in (tc.get("tester_verify_binaries") or []) if str(x).strip()]
    for cmd in _derive_recipe_verify_commands(draft["heavy_test_binaries"]):
        if cmd not in tester_verify_bins:
            tester_verify_bins.append(cmd)
    if tester_verify_bins:
        tc["tester_verify_binaries"] = tester_verify_bins
    draft["toolchain"] = tc

    # Keep PO-curated wave_0 statuses and append newly discovered modernization gaps by ID.
    existing_w0 = [dict(g) for g in (draft.get("wave_0") or []) if isinstance(g, dict)]
    seen_w0 = {str(g.get("id") or "") for g in existing_w0}
    for gap in (scan_facts.get("modernization_gaps") or []):
        if isinstance(gap, dict) and str(gap.get("id") or "") not in seen_w0:
            existing_w0.append(dict(gap))
            seen_w0.add(str(gap.get("id") or ""))
    draft["wave_0"] = existing_w0

    # Auto-migrate legacy v0.9.0 lean configs that auto-disabled kaizen-analyst while kaizen.enabled=true (H-4).
    existing_roster = draft.get("roster") if isinstance(draft.get("roster"), dict) else {}
    existing_preset = str(existing_roster.get("preset") or "")
    existing_kz = draft.get("kaizen") if isinstance(draft.get("kaizen"), dict) else {}
    kz_enabled = True if existing_kz.get("enabled") is None else bool(existing_kz.get("enabled"))
    seed_pack = str(draft.get("pack") or recommend_pack(scan_facts)["pack"])
    if kz_enabled and existing_preset == "lean" and isinstance(existing_roster.get("disabled_roles"), list):
        kept_disabled = [
            entry
            for entry in existing_roster["disabled_roles"]
            if not is_legacy_lean_kaizen_disable(entry, existing_preset, seed_pack)
        ]
        if len(kept_disabled) != len(existing_roster["disabled_roles"]):
            existing_roster["disabled_roles"] = kept_disabled
            en_roles = [str(r) for r in (existing_roster.get("enabled_roles") or [])]
            if "kaizen-analyst" not in en_roles:
                en_roles.append("kaizen-analyst")
            existing_roster["enabled_roles"] = en_roles
            draft["roster"] = existing_roster

    # Recompute proposed roles only when the caller explicitly requests a different roster preset.
    if roster_preset and roster_preset in ("lean", "full") and (not existing_roster or roster_preset != existing_preset):
        chosen_pack = str(pack or seed_pack)
        existing_intake = draft.get("intake") if isinstance(draft.get("intake"), dict) else {}
        raw_conc = existing_intake.get("max_concurrent_issues")
        conc_issues = raw_conc if (isinstance(raw_conc, int) and not isinstance(raw_conc, bool)) else 4
        proposed = propose_roles(
            scan_facts,
            pack=chosen_pack,
            deploy_target=str(draft.get("deploy_target") or "none"),
            mode=str(draft.get("mode") or "sandbox-direct"),
            track=track,
            max_concurrent_issues=conc_issues,
            roster_preset=roster_preset,
            kaizen_enabled=kz_enabled,
        )
        draft["roster"] = {
            "preset": proposed["preset"],
            "enabled_roles": [r["role"] for r in proposed["enabled_roles"]],
            "disabled_roles": proposed["disabled_roles"],
            "reviewer_replicas": proposed["reviewer_replicas"],
        }
        if "max_wip" in existing_roster:
            # Keep legacy roster.max_wip on preset switch so the validator prints the migration error instead of dropping it silently.
            draft["roster"]["max_wip"] = existing_roster["max_wip"]
        # Scale untouched default token_budgets to match the newly requested preset while keeping custom caps (L-4).
        limits_cfg = draft.get("limits") if isinstance(draft.get("limits"), dict) else {}
        cur_tb = limits_cfg.get("token_budgets") if isinstance(limits_cfg.get("token_budgets"), dict) else None
        if cur_tb is not None and existing_preset in ("lean", "full") and cur_tb == default_token_budgets(existing_preset):
            limits_cfg["token_budgets"] = default_token_budgets(roster_preset)
            draft["limits"] = limits_cfg
    return draft


def build_draft_profile(
    scan_facts: dict[str, Any],
    pack: str | None = None,
    track: str = "complete",
    pack_version: str | None = None,
    roster_preset: str | None = "lean",
    schema_version: str = "2",
    existing_config: dict[str, Any] | None = None,
    seed_provenance: str = "",
) -> dict[str, Any]:
    """Builds a pre-filled unified factory.yaml (v2) draft, seeding from existing_config on Day-2 re-runs (P0-1)."""
    if schema_version != "2":
        raise ValueError(f"Unsupported schema_version '{schema_version}'. Only schema_version '2' is supported.")
    if isinstance(existing_config, dict) and str(existing_config.get("schema_version") or "") == "2":
        return _seed_draft_from_existing(
            existing_config,
            scan_facts,
            pack=pack,
            track=track,
            pack_version=pack_version,
            roster_preset=roster_preset,
            seed_provenance=seed_provenance,
        )

    effective_preset = roster_preset if roster_preset in ("lean", "full") else "lean"
    rec = recommend_pack(scan_facts)
    chosen_pack = pack or rec["pack"]
    version = pack_version or default_pack_version(chosen_pack)
    repo_name = pathlib.Path(str(scan_facts.get("repo_path") or "app-factory")).name
    slug = _sanitize_slug(repo_name)

    deploy_target = resolve_pack_deploy_target(chosen_pack, scan_facts.get("suggested_deploy_target"))

    proposed = propose_roles(
        scan_facts,
        pack=chosen_pack,
        deploy_target=deploy_target,
        track=track,
        roster_preset=effective_preset,
        kaizen_enabled=bool(DEFAULT_KAIZEN.get("enabled", True)),
    )
    monorepo_info = scan_facts.get("monorepo") or {}
    l2_default = {
        "generic": "python3 /opt/generic-factory/generic_sandbox_gate.py --level 2",
        "adk": "python3 /opt/adk-factory/adk_sandbox_gate.py",
        "gecx": "python3 /opt/gecx-foundry/gecx_sandbox_gate.py",
    }.get(chosen_pack, "python3 /opt/generic-factory/generic_sandbox_gate.py --level 2")

    git_flow = scan_facts.get("git_flow") or {
        "base_branch": "main",
        "branch_pattern": "feat/<issue>-<slug>",
        "commit_convention": "conventional-commits",
        "ci_platform": "none",
        "pr_template": None,
        "workflows": [],
        "has_codeowners": False,
    }
    commands = scan_facts.get("commands") or {
        "build": "",
        "lint": "echo 'configure lint command'",
        "test": "",
        "e2e": "",
    }
    detected_stacks = [str(s) for s in (scan_facts.get("stacks") or [])]
    # Never inject pytest -q on non-Python stacks (Go, Node, Java, Rust) when no test command was detected (P1-10).
    default_l1_offline = str(commands.get("test") or "")
    if not default_l1_offline and ("python" in detected_stacks or (not detected_stacks and chosen_pack in ("adk", "gecx"))):
        default_l1_offline = "pytest -q"

    verify_bins = _derive_recipe_verify_commands(list(scan_facts.get("missing_binaries") or []))
    tester_verify_bins = _derive_recipe_verify_commands(list(scan_facts.get("heavy_test_binaries") or []))
    default_harnesses, default_routing = build_default_harnesses_and_routing("cross-model")
    draft: dict[str, Any] = {
        "schema_version": "2",
        "slug": slug,
        "pack": chosen_pack,
        "pack_version": version,
        "confirmed_by": "",
        "existing_hub": False,
        "mode": "sandbox-direct",
        "deploy_target": deploy_target,
        "diversity_profile": "cross-model",
        "autonomy": "supervised",
        "git_support_tier": str(scan_facts.get("git_support_tier") or "native_github"),
        "mission": "",
        "non_goals": [],
        "git_flow": git_flow,
        "commands": commands,
        "toolchain": {
            "dockerfile": None,
            "tester_dockerfile": None,
            "verify_binaries": verify_bins,
            **({"tester_verify_binaries": tester_verify_bins} if tester_verify_bins else {}),
            "pinned_image": None,
        },
        "detected_binaries": list(scan_facts.get("detected_binaries") or []),
        "missing_binaries": list(scan_facts.get("missing_binaries") or []),
        "heavy_test_binaries": list(scan_facts.get("heavy_test_binaries") or []),
        "ai_files_detected": list(scan_facts.get("ai_files_detected") or []),
        "acknowledged_workspace_hazards": [],
        "absorbed_conventions": [],
        "knowledge_sources": list(scan_facts.get("knowledge_sources") or []),
        "requirements": [],
        "invariants": [],
        "decisions": [],
        "glossary": [],
        "evaluation_pyramid": {
            "l1_offline": default_l1_offline,
            **({} if deploy_target == "none" else {"l2_sandbox": l2_default}),
        },
        "not_verifiable_in_sandbox": [],
        "roster": {
            "preset": proposed["preset"],
            "enabled_roles": [r["role"] for r in proposed["enabled_roles"]],
            "disabled_roles": proposed["disabled_roles"],
            "reviewer_replicas": proposed["reviewer_replicas"],
        },
        "limits": {
            **DEFAULT_LIMITS,
            "token_budgets": default_token_budgets(str(proposed.get("preset") or effective_preset)),
        },
        "harnesses": default_harnesses,
        "model_routing": default_routing,
        "exclude_skills": [],
        "overlay_skills": [],
        "kaizen": {
            **DEFAULT_KAIZEN,
            "coordinator_agent": f"{proposed['pack_prefix']}-coordinator",
        },
        "wave_0": list(scan_facts.get("modernization_gaps") or []),
        "waves": [],
        "intake": _default_intake_from_scan(scan_facts, omit_best_effort_post_updates=True),
    }
    if monorepo_info.get("detected") or monorepo_info.get("subdir"):
        # Leave agent_prefix empty so PO chooses a unique subproject prefix instead of colliding on pack_prefix (H3).
        draft["monorepo"] = {
            "enabled": True,
            "tool": str(monorepo_info.get("tool") or "custom"),
            "subdir": str(monorepo_info.get("subdir") or ""),
            "agent_prefix": "",
        }
    return draft
