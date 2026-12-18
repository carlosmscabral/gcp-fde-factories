"""Deterministic Readiness Gate, atomic AGENTS.md merge, and Layer 3 overlay emitter (v0.6.0).

Pre-validates every target path against symlink escapes before writing any file on disk,
writes each artifact atomically via os.replace, and preserves agent-authored Dockerfiles
and Knowledge Plane files across re-emissions.
"""
from __future__ import annotations

import hashlib
import pathlib
import re
from typing import Any

import yaml

from scripts.lib.ci_gate import (
    render_generic_l1_ci_workflow,
    resolve_effective_ci_gate,
    wrap_managed_workflow,
)
from scripts.lib.dockerfile_linter import render_conditional_dockerfile
from scripts.lib.github_preset import (
    PR_HYGIENE_WORKFLOW_REL,
    plan_github_preset,
    plan_shared_pr_template,
    validate_github_preset,
)
from scripts.lib.io_utils import (
    assert_no_symlink_escape,
    atomic_write_bytes,
    normalize_relative_subdir,
    validate_safe_relative_path,
)
from scripts.lib.onboard_factory_v2 import (
    GENERATED_DOCKERFILE_HEADER,
    build_unified_factory_yaml,
    check_v2_readiness,
    ensure_scion_gitignore_bytes,
    plan_optional_v2_knowledge_files,
    render_surgical_agents_block,
    resolve_conventions_skill_dir,
    resolve_factory_dir_rel,
)
from scripts.lib.onboard_git_ops import compute_unified_diffs
from scripts.lib.onboard_parsers import detect_sdd_framework, detect_spec_knowledge_sources
from scripts.lib.onboard_security import compute_hazard_digests, detect_hooks_and_ai_divergence
from scripts.lib.onboard_summary import build_blueprint_summary
from scripts.lib.onboard_tier_a import read_git_origin_url
from scripts.lib.onboard_validator import (
    FACTORY_BLOCK_MAX_BYTES,
    check_monorepo_sibling_collisions,
    inspect_factory_blocks,
    measure_factory_block_bytes,
)
from scripts.lib.prereqs_tfvars import parse_github_slug
from scripts.lib.schema_validator import validate_against_schema
from scripts.lib.sdd_preset import (
    SDD_GATE_WORKFLOW_REL,
    plan_sdd_preset,
    render_sdd_conventions_section,
    resolve_sdd_mode,
    validate_sdd_preset,
)

START_MARKER = "<!-- gcp-fde-factory:start -->"
END_MARKER = "<!-- gcp-fde-factory:end -->"


def _find_unquoted_marker_spans(text: str, marker: str) -> list[tuple[int, int]]:
    """Finds line-anchored marker spans while ignoring line-anchored CommonMark fenced code blocks (L3)."""
    spans: list[tuple[int, int]] = []
    fence_char = ""
    fence_len = 0
    offset = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        if not fence_char:
            fm = re.match(r" {0,3}(`{3,}|~{3,})(.*)$", body)
            if fm and (fm.group(1)[0] == "~" or "`" not in fm.group(2)):
                fence_char = fm.group(1)[0]
                fence_len = len(fm.group(1))
            elif body.strip() == marker:
                spans.append((offset, offset + len(body)))
        elif re.match(r" {0,3}" + re.escape(fence_char) + r"{" + str(fence_len) + r",}[ \t]*$", body):
            fence_char = ""
            fence_len = 0
        offset += len(line)
    return spans


def compute_merged_agents_md(existing: str | None, block_body: str, scope_id: str = "") -> str:
    """Computes an idempotent, CRLF-preserving delimited merge without corrupting customer prose or code fences.

    Uses scoped markers (`<!-- gcp-fde-factory:<scope_id>:start -->`) when scope_id is provided so
    multiple sibling factories inside one monorepo coexist cleanly in root AGENTS.md.
    """
    start_m = f"<!-- gcp-fde-factory:{scope_id}:start -->" if scope_id else START_MARKER
    end_m = f"<!-- gcp-fde-factory:{scope_id}:end -->" if scope_id else END_MARKER

    eol = "\r\n" if (existing and "\r\n" in existing) else "\n"
    normalized_body = eol.join(block_body.strip().splitlines())
    wrapped = f"{start_m}{eol}{normalized_body}{eol}{end_m}{eol}"

    if existing is None or not existing.strip():
        return wrapped

    starts = _find_unquoted_marker_spans(existing, start_m)
    ends = _find_unquoted_marker_spans(existing, end_m)
    if len(starts) != len(ends) or len(starts) > 1:
        raise ValueError(
            "AGENTS.md has malformed factory markers (orphan or duplicate markers). Repair markers manually before emit."
        )
    if len(starts) == 1:
        if ends[0][0] < starts[0][1]:
            raise ValueError("AGENTS.md has END marker before START marker. Repair markers manually before emit.")
        before = existing[: starts[0][0]].rstrip("\r\n")
        after = existing[ends[0][1] :].lstrip("\r\n")
        prefix = (before + eol + eol) if before else ""
        suffix = (eol + after) if after else ""
        return prefix + wrapped + suffix

    return existing.rstrip("\r\n") + eol + eol + wrapped


def _render_conventions_skill(
    profile: dict[str, Any],
    *,
    skill_name: str = "",
    preserved_sdd_workflows: list[str] | None = None,
) -> str:
    """Renders skills/<slug>[-<prefix>]-repo-conventions/SKILL.md matching its directory name."""
    slug = profile["slug"]
    resolved_name = skill_name or f"{slug}-repo-conventions"
    gf = profile["git_flow"]
    cmds = profile["commands"]
    ai_list = ", ".join(profile.get("ai_files_detected") or []) or "none"
    absorbed = profile.get("absorbed_conventions") or []
    absorbed_lines = (
        "".join(f"- {rule}\n" for rule in absorbed)
        if absorbed
        else "- Reconcile pre-existing repository AI files against SEP guardrails before execution. If a repo rule conflicts with PR-only workflow or Verification Gates, SEP guardrails win.\n"
    )
    issue_driven_section = ""
    git_tier = str(profile.get("git_support_tier") or "native_github").strip().lower()
    issue_driven_active = str(gf.get("github_preset") or "none").strip().lower() == "issue-driven" and git_tier == "native_github"
    if issue_driven_active:
        intake = profile.get("intake") if isinstance(profile.get("intake"), dict) else {}
        intake_enabled = bool(intake.get("enabled"))
        rel_lbl = str(intake.get("release_label") or "factory:ready").strip()
        chat_rule = (
            f"- If a coordinator starts work from chat without an issue number, create the tracking issue first without `{rel_lbl}`.\n"
            if intake_enabled
            else "- If a coordinator starts work from chat without an issue number, create the tracking issue first.\n"
        )
        dep_rule = (
            "- Declare blocking order with `Depends on #<N>` in the issue body so External Delta Watcher waits for every dependency to close before dispatching.\n"
            if intake_enabled
            else "- Declare blocking order with `Depends on #<N>` in the issue body.\n"
        )
        boundary_rule = (
            f"- Convention: do not apply `{rel_lbl}` to `type:epic` or `owner:human` issues.\n"
            if intake_enabled
            else "- Use `type:epic` for multi-issue tracking and `owner:human` for human-only tasks.\n"
        )
        issue_driven_section = (
            "\n## 3. Issue-Driven Workflow (Mandatory)\n"
            "- Every pull request (including docs, spec, and chore edits) must link an existing GitHub Issue with `Closes #<N>`, `Fixes #<N>`, `Resolves #<N>`, or `Refs #<N>`.\n"
            f"{chat_rule}"
            f"{dep_rule}"
            "- Use the repository's existing label style first (or `priority:p0`–`priority:p2`, `type:epic`, `owner:human`, and optional `wave:<N>`). Never invent non-SEP status labels.\n"
            f"{boundary_rule}"
            "- source: https://github.com/GoogleCloudPlatform/scion\n"
        )
    sdd_section = render_sdd_conventions_section(
        profile,
        section_number=4 if issue_driven_active else 3,
        preserved_workflows=preserved_sdd_workflows,
    )
    return (
        f"---\nname: {resolved_name}\n"
        f"description: Repository commands, Git Flow rules, and absorbed conventions for {slug}.\n---\n\n"
        f"# Repository Conventions (`{slug}`)\n\n"
        f"## 1. Canonical Repository Commands\n"
        f"- Lint command: `{cmds['lint']}`\n"
        f"- Test command: `{cmds['test']}`\n"
        f"- Build command: `{cmds.get('build') or 'not configured'}`\n"
        f"- E2E command: `{cmds.get('e2e') or 'see pack verification gate'}`\n"
        f"- source: https://github.com/GoogleCloudPlatform/scion\n\n"
        f"## 2. Git Flow and Absorbed Rules\n"
        f"- Base branch: `{gf['base_branch']}`\n"
        f"- Branch naming pattern: `{gf['branch_pattern']}`\n"
        f"- Commit convention: `{gf['commit_convention']}`\n"
        f"- CI platform: `{gf['ci_platform']}` (PR template: `{gf.get('pr_template') or 'none'}`)\n"
        f"- Pre-existing AI coding files preserved in place: `{ai_list}`\n"
        f"{absorbed_lines}"
        f"- source: https://github.com/scion-frontiers/agent-team\n"
        f"{issue_driven_section}"
        f"{sdd_section}"
    )


def _content_semver(skill_text: str) -> str:
    """Derives a deterministic SemVer patch version from skill content for immutable Scion publishes."""
    patch = int(hashlib.sha256(skill_text.encode("utf-8")).hexdigest()[:6], 16) % 9000 + 1
    return f"1.0.{patch}"


_ensure_scion_gitignore_bytes = ensure_scion_gitignore_bytes


def _render_codeowners_scaffold(repo: pathlib.Path) -> tuple[bytes, bool]:
    """Builds a starter .github/CODEOWNERS protecting factory control-plane and evals paths (C2, N8).

    Emits a placeholder team handle (`@<owner>/factory-maintainers` or `@ORG/factory-maintainers`)
    because git remote URLs do not distinguish GitHub users from organizations where bare `@org`
    is rejected by GitHub CODEOWNERS. Returns uses_real_owner=False so operators replace it explicitly.
    """
    slug = parse_github_slug(read_git_origin_url(repo))
    if slug and "/" in slug:
        owner_prefix = slug.split("/", 1)[0]
        owner = f"@{owner_prefix}/factory-maintainers"
        note = (
            f"# Replace {owner} with your human GitHub handle (for example @{owner_prefix}) "
            "or a real organization team slug.\n"
        )
    else:
        owner = "@ORG/factory-maintainers"
        note = "# Replace @ORG/factory-maintainers with your human maintainers team or GitHub handle.\n"
    body = (
        "# Factory control-plane and evaluation governance (ADR-005, INV-07).\n"
        + note
        + f"/.github/ {owner}\n"
        + f"/.github/CODEOWNERS {owner}\n"
        + f"/.factory/ {owner}\n"
        + f"/evals/ {owner}\n"
        + f"/tests/eval/ {owner}\n"
    )
    return body.encode("utf-8"), False


def _has_existing_codeowners(repo: pathlib.Path) -> bool:
    """Returns True when any standard CODEOWNERS file already exists in the repository (INV-12)."""
    for rel in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"):
        cand = repo / rel
        if cand.exists() or cand.is_symlink():
            return True
    return False


def emit_layer3_overlay(
    repo_dir: pathlib.Path,
    profile: dict[str, Any],
    pack_image_ref: str = "",
    profile_schema_path: pathlib.Path | None = None,
    *,
    force_knowledge: bool = False,
    dry_run: bool = False,
    acknowledge_hazards: bool = False,
    replace_existing: bool = False,
    explicit_token_budgets: bool = False,
) -> dict[str, Any]:
    """Pre-validates security hazards, paths, and symlinks, then emits or previews Layer 3 files.

    Emits a single consolidated .factory/[<prefix>/]factory.yaml (schema_version 2), a surgical
    <6 KB AGENTS.md block, and zero empty Day-0 Knowledge Plane placeholders. Requires a
    digest-pinned pack_image_ref only when missing_binaries or heavy_test_binaries triggers
    Layer-3 Dockerfile generation.
    """
    repo = repo_dir.resolve()
    if not repo.is_dir():
        raise ValueError(f"Target repository directory does not exist: {repo}")

    if str(profile.get("schema_version") or "") != "2":
        raise ValueError("Only schema_version '2' (.factory/factory.yaml) profiles are supported.")

    if profile_schema_path is None:
        effective_schema = pathlib.Path(__file__).resolve().parent.parent.parent / "schemas" / "factory.schema.json"
    elif profile_schema_path.name == "factory.schema.json":
        effective_schema = profile_schema_path
    else:
        effective_schema = profile_schema_path.parent / "factory.schema.json"

    gate = check_v2_readiness(profile, effective_schema)
    if not gate["ready"]:
        raise ValueError("Readiness Gate failed: " + " | ".join(gate["missing_or_weak"]))

    detected_hazards, _, _ = detect_hooks_and_ai_divergence(repo)
    hazard_digests = compute_hazard_digests(repo, detected_hazards)
    # Require exact content-addressed path@sha256 digests so bare paths cannot bypass TOCTOU checks (G-1, H5).
    acknowledged = {str(h) for h in (profile.get("acknowledged_workspace_hazards") or []) if "@sha256:" in str(h)}
    unacknowledged_hazards = [
        h
        for h in detected_hazards
        if hazard_digests[h] not in acknowledged
    ]
    if unacknowledged_hazards and not acknowledge_hazards and not dry_run:
        expected_tokens = [hazard_digests[h] for h in unacknowledged_hazards]
        raise ValueError(
            "Blocking untrusted workspace hazards detected: "
            + ", ".join(expected_tokens)
            + ". Review them and pass --acknowledge-workspace-hazards or list exact path@sha256 digests in profile.acknowledged_workspace_hazards."
        )

    factory_dir_rel = resolve_factory_dir_rel(profile)
    tc_cfg = profile.get("toolchain") if isinstance(profile.get("toolchain"), dict) else {}
    default_core_rel = f"{factory_dir_rel}/Dockerfile.customer"
    default_tester_rel = f"{factory_dir_rel}/Dockerfile.customer-tester"
    decl_core = str(tc_cfg.get("dockerfile") or "").strip()
    decl_tester = str(tc_cfg.get("tester_dockerfile") or "").strip()

    def _has_hand_authored_dockerfile(rel_path: str) -> bool:
        """Returns True when a non-generated custom Dockerfile already exists on disk."""
        cand = assert_no_symlink_escape(repo, repo / rel_path)
        if not cand.is_file():
            return False
        return not cand.read_text(encoding="utf-8", errors="ignore").startswith(GENERATED_DOCKERFILE_HEADER)

    # Generate recipe Dockerfiles unless a hand-authored file exists on disk or a custom non-default path is declared.
    skip_core_recipe = bool(decl_core and (decl_core != default_core_rel or _has_hand_authored_dockerfile(decl_core)))
    skip_tester_recipe = bool(
        decl_tester and (decl_tester != default_tester_rel or _has_hand_authored_dockerfile(decl_tester))
    )
    recipe_missing = [b for b in (profile.get("missing_binaries") or []) if not skip_core_recipe]
    recipe_heavy = [b for b in (profile.get("heavy_test_binaries") or []) if not skip_tester_recipe]
    if (recipe_missing or recipe_heavy) and not pack_image_ref:
        raise ValueError(
            "--pack-image (<registry>/<image>@sha256:<64-hex>) is required when missing_binaries or heavy_test_binaries generates a Layer-3 Dockerfile."
        )
    core_df_text = render_conditional_dockerfile(pack_image_ref, recipe_missing, tester_only=False) if recipe_missing else None
    core_df_rel = default_core_rel if core_df_text else None
    # Emit ARG BASE_IMAGE + FROM ${BASE_IMAGE} for tester Dockerfiles so Stage 03 chains onto the built core image cleanly.
    tester_df_text = (
        render_conditional_dockerfile(pack_image_ref, recipe_heavy, tester_only=True, allow_local_stage_ref=False)
        if recipe_heavy
        else None
    )
    tester_df_rel = default_tester_rel if tester_df_text else None

    conv_dir_rel = resolve_conventions_skill_dir(profile)
    skill_text = _render_conventions_skill(profile, skill_name=pathlib.PurePosixPath(conv_dir_rel).name)
    skill_ver = _content_semver(skill_text)

    # Phase 1: Validate all paths/symlinks and compute every payload BEFORE writing any file on disk.
    writes: list[tuple[pathlib.Path, bytes, str]] = []
    unlinks: list[pathlib.Path] = []
    preserved_custom_dockerfiles: list[str] = []

    unified_cfg, coordinator_name = build_unified_factory_yaml(
        repo,
        profile,
        factory_dir_rel=factory_dir_rel,
        conv_dir_rel=conv_dir_rel,
        skill_ver=skill_ver,
        core_df_rel=core_df_rel,
        tester_df_rel=tester_df_rel,
        factory_schema_path=effective_schema,
        replace_existing=replace_existing,
        explicit_token_budgets=explicit_token_budgets,
    )
    # Emit or refresh the proportional factory-managed GitHub Actions workflow without clobbering
    # human-edited workflows or silently deleting superseded files (INV-12, H4).
    # Resolve before planning the Coordinator brief so GAP-VERDICT-CI status stays in sync.
    existing_listed_wfs: set[str] = set()
    existing_github_preset = ""
    existing_sdd_mode = ""
    existing_git_support_tier = "native_github"
    existing_has_knowledge_sources = False
    cfg_rel = f"{factory_dir_rel}/factory.yaml"
    existing_cfg_file = assert_no_symlink_escape(repo, repo / cfg_rel)
    if existing_cfg_file.is_file():
        try:
            loaded_ex = yaml.safe_load(existing_cfg_file.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            loaded_ex = None
        if isinstance(loaded_ex, dict):
            if isinstance(loaded_ex.get("git_flow"), dict):
                existing_listed_wfs.update(
                    str(w).strip() for w in (loaded_ex["git_flow"].get("workflows") or []) if str(w).strip()
                )
                existing_github_preset = str(loaded_ex["git_flow"].get("github_preset") or "").strip().lower()
            # Capture on-disk sdd.mode, git_support_tier, and knowledge_sources presence before replacement.
            existing_sdd_mode = resolve_sdd_mode(loaded_ex)
            existing_git_support_tier = str(loaded_ex.get("git_support_tier") or "native_github").strip().lower()
            existing_has_knowledge_sources = (not replace_existing) and ("knowledge_sources" in loaded_ex)

    ci_gate_plan = resolve_effective_ci_gate(repo, unified_cfg, known_listed_workflows=existing_listed_wfs)
    ci_wf_write: tuple[pathlib.Path, bytes, str] | None = None
    preserved_workflows: list[str] = []
    if ci_gate_plan["preserved_unmanaged_target"]:
        preserved_workflows.append(str(ci_gate_plan["preserved_unmanaged_target"]))
    if ci_gate_plan["emit_workflow"]:
        pack_name = str(unified_cfg.get("pack") or "")
        resolved_gate = str(ci_gate_plan["resolved_gate"])
        wf_rel = str(ci_gate_plan["target_workflow"])
        if resolved_gate == "l1-only":
            wf_bytes = render_generic_l1_ci_workflow(unified_cfg, repo_dir=repo)
            ci_wf_write = (assert_no_symlink_escape(repo, repo / wf_rel), wf_bytes, wf_rel)
        elif resolved_gate == "verdict-gate":
            wf_name = f"{pack_name}-verdict-gate.yml"
            parents = pathlib.Path(__file__).resolve().parents
            catalog_root = parents[2] if len(parents) > 2 else parents[-1]
            for wf_src in (
                catalog_root / "packs" / pack_name / "repo-scaffold" / ".github" / "workflows" / wf_name,
                catalog_root / "repo-scaffold" / ".github" / "workflows" / wf_name,
            ):
                if wf_src.is_file():
                    wf_bytes = wrap_managed_workflow(pack_name, "verdict-gate", wf_src.read_bytes())
                    ci_wf_write = (assert_no_symlink_escape(repo, repo / wf_rel), wf_bytes, wf_rel)
                    break
        if ci_wf_write is not None:
            gf_mut = dict(unified_cfg.get("git_flow") or {}) if isinstance(unified_cfg.get("git_flow"), dict) else {}
            wfs = list(gf_mut.get("workflows") or [])
            if wf_rel not in wfs:
                wfs.append(wf_rel)
            gf_mut["workflows"] = sorted(set(wfs))
            if str(gf_mut.get("ci_platform") or "none") in ("", "none"):
                gf_mut["ci_platform"] = "github-actions"
            unified_cfg["git_flow"] = gf_mut
            # Mark GAP-VERDICT-CI done only when emit writes a verdict-gate workflow (never for l1-only).
            if resolved_gate == "verdict-gate" and isinstance(unified_cfg.get("wave_0"), list):
                unified_cfg["wave_0"] = [
                    {**g, "status": "done"} if isinstance(g, dict) and g.get("id") == "GAP-VERDICT-CI" else g
                    for g in unified_cfg["wave_0"]
                ]
    superseded_managed_workflows: list[dict[str, str]] = list(ci_gate_plan["superseded_managed_workflows"])

    gp_plan = plan_github_preset(
        repo,
        unified_cfg,
        existing_github_preset=existing_github_preset,
        current_config_rel=cfg_rel,
        manage_pr_template=False,
    )
    preserved_github_files: list[str] = list(gp_plan["preserved_files"])
    preserved_workflows.extend(w for w in gp_plan["preserved_workflows"] if w not in preserved_workflows)
    superseded_managed_workflows.extend(gp_plan["superseded_managed_workflows"])
    if gp_plan["emit_workflow"] is not None:
        gf_gp = dict(unified_cfg.get("git_flow") or {}) if isinstance(unified_cfg.get("git_flow"), dict) else {}
        gp_wfs = list(gf_gp.get("workflows") or [])
        if PR_HYGIENE_WORKFLOW_REL not in gp_wfs:
            gp_wfs.append(PR_HYGIENE_WORKFLOW_REL)
        gf_gp["workflows"] = sorted(set(gp_wfs))
        if str(gf_gp.get("ci_platform") or "none") in ("", "none"):
            gf_gp["ci_platform"] = "github-actions"
        unified_cfg["git_flow"] = gf_gp

    # Emit starter .github/CODEOWNERS on native GitHub repos when no CODEOWNERS exists yet (C2, INV-12).
    codeowners_write: tuple[pathlib.Path, bytes, str] | None = None
    if str(unified_cfg.get("git_support_tier") or "native_github") == "native_github" and not _has_existing_codeowners(repo):
        co_bytes, co_real_owner = _render_codeowners_scaffold(repo)
        codeowners_write = (assert_no_symlink_escape(repo, repo / ".github" / "CODEOWNERS"), co_bytes, ".github/CODEOWNERS")
        if co_real_owner:
            gf_co = dict(unified_cfg.get("git_flow") or {}) if isinstance(unified_cfg.get("git_flow"), dict) else {}
            gf_co["has_codeowners"] = True
            unified_cfg["git_flow"] = gf_co
            if isinstance(unified_cfg.get("wave_0"), list):
                unified_cfg["wave_0"] = [
                    {**g, "status": "done"} if isinstance(g, dict) and g.get("id") == "GAP-CODEOWNERS" else g
                    for g in unified_cfg["wave_0"]
                ]

    kp_plan = plan_optional_v2_knowledge_files(
        repo,
        unified_cfg,
        factory_dir_rel,
        coordinator_name,
        force_knowledge=force_knowledge,
    )

    mono_eff = unified_cfg.get("monorepo") if isinstance(unified_cfg.get("monorepo"), dict) else {}
    raw_mono_sub = str(mono_eff.get("subdir") or "") if mono_eff.get("enabled") else ""
    eff_subdir = (
        normalize_relative_subdir(raw_mono_sub)
        if raw_mono_sub and not validate_safe_relative_path(raw_mono_sub, "monorepo.subdir")
        else ""
    )
    detected_specs = detect_spec_knowledge_sources(repo, subdir=eff_subdir) if resolve_sdd_mode(unified_cfg) != "none" else []
    detected_sdd_fw = detect_sdd_framework(repo, subdir=eff_subdir) if resolve_sdd_mode(unified_cfg) != "none" else None
    sdd_plan = plan_sdd_preset(
        repo,
        unified_cfg,
        existing_sdd_mode=existing_sdd_mode,
        current_config_rel=cfg_rel,
        detected_specs=detected_specs,
        detected_sdd_framework=detected_sdd_fw,
    )
    preserved_workflows.extend(w for w in sdd_plan["preserved_workflows"] if w not in preserved_workflows)
    superseded_managed_workflows.extend(sdd_plan["superseded_managed_workflows"])
    if sdd_plan["emit_workflow"] is not None:
        gf_sdd = dict(unified_cfg.get("git_flow") or {}) if isinstance(unified_cfg.get("git_flow"), dict) else {}
        sdd_wfs = list(gf_sdd.get("workflows") or [])
        if SDD_GATE_WORKFLOW_REL not in sdd_wfs:
            sdd_wfs.append(SDD_GATE_WORKFLOW_REL)
        gf_sdd["workflows"] = sorted(set(sdd_wfs))
        if str(gf_sdd.get("ci_platform") or "none") in ("", "none"):
            gf_sdd["ci_platform"] = "github-actions"
        unified_cfg["git_flow"] = gf_sdd
    # Auto-register detected spec files only when neither the draft nor the existing config defines knowledge_sources.
    if sdd_plan["active"] and detected_specs and profile.get("knowledge_sources") is None and not existing_has_knowledge_sources:
        cur_ks = [str(x) for x in (unified_cfg.get("knowledge_sources") or []) if str(x).strip()]
        for src in detected_specs:
            if src not in cur_ks and len(src) <= 160 and not any(ch in src for ch in ("\r", "\n", "`")):
                cur_ks.append(src)
        unified_cfg["knowledge_sources"] = cur_ks

    pr_tpl_plan = plan_shared_pr_template(
        repo,
        unified_cfg,
        current_config_rel=cfg_rel,
        existing_github_preset=existing_github_preset,
        existing_sdd_mode=existing_sdd_mode,
        existing_git_support_tier=existing_git_support_tier,
    )
    superseded_managed_workflows.extend(pr_tpl_plan.get("superseded_files") or [])
    for note in pr_tpl_plan["preserved_files"]:
        if note not in preserved_github_files:
            preserved_github_files.append(note)
    if pr_tpl_plan["effective_pr_template"]:
        gf_tpl = dict(unified_cfg.get("git_flow") or {}) if isinstance(unified_cfg.get("git_flow"), dict) else {}
        if not gf_tpl.get("pr_template"):
            gf_tpl["pr_template"] = pr_tpl_plan["effective_pr_template"]
            unified_cfg["git_flow"] = gf_tpl

    if resolve_sdd_mode(unified_cfg) == "none":
        unified_cfg.pop("sdd", None)

    # Re-render the conventions skill after ci_gate, github_preset, sdd_preset, and CODEOWNERS finalize git_flow fields.
    skill_text = _render_conventions_skill(
        unified_cfg,
        skill_name=pathlib.PurePosixPath(conv_dir_rel).name,
        preserved_sdd_workflows=list(sdd_plan["preserved_workflows"]),
    )
    skill_ver = _content_semver(skill_text)
    for ov in unified_cfg.get("overlay_skills") or []:
        if isinstance(ov, dict) and ov.get("dir") == conv_dir_rel:
            ov["version"] = skill_ver

    # Re-validate unified_cfg after ci_gate, github_preset, sdd_preset, CODEOWNERS, and skill_ver mutations before Phase 2.
    if effective_schema.is_file():
        post_errs = validate_against_schema(unified_cfg, effective_schema)
        post_errs.extend(validate_github_preset(unified_cfg))
        post_errs.extend(validate_sdd_preset(unified_cfg, repo=repo))
        if post_errs:
            raise ValueError("Generated factory.yaml failed post-mutation validation: " + " | ".join(post_errs))

    # Fail closed in emit too if this config collides with an existing sibling (duplicate prefix or singleton intake, M-6).
    sibling_errs = check_monorepo_sibling_collisions(repo, pending_config=(cfg_rel, unified_cfg))
    if sibling_errs:
        raise ValueError("Sibling factory collision detected: " + " | ".join(sibling_errs))
    writes.append((assert_no_symlink_escape(repo, repo / cfg_rel), yaml.safe_dump(unified_cfg, sort_keys=False).encode("utf-8"), cfg_rel))
    agents_scope = (
        str((unified_cfg.get("monorepo") or {}).get("agent_prefix") or "").strip()
        if isinstance(unified_cfg.get("monorepo"), dict) and unified_cfg["monorepo"].get("enabled")
        else ""
    )
    agents_path = assert_no_symlink_escape(repo, repo / "AGENTS.md")
    existing_agents_raw = agents_path.read_bytes() if agents_path.exists() else None
    existing_agents_str = existing_agents_raw.decode("utf-8") if existing_agents_raw is not None else None
    # Measure both the merged AGENTS.md and the freshly wrapped block using the validator's exact helper.
    # Compact labels and drop the Fast checks line first, then fail closed on hidden, unbalanced, or oversized blocks.
    merged_agents_str = ""
    measured_bytes: int | None = None
    used_compact = False
    for compact in (False, True):
        block = render_surgical_agents_block(unified_cfg, factory_dir_rel, conv_dir_rel, compact=compact)
        merged_agents_str = compute_merged_agents_md(existing_agents_str, block, scope_id=agents_scope)
        all_tags, blocks, _ = inspect_factory_blocks(merged_agents_str)
        if len(all_tags) != len(blocks) * 2:
            raise ValueError(
                "Merged AGENTS.md has unbalanced or malformed gcp-fde-factory markers outside code spans "
                f"(found {len(all_tags)} marker tag(s) for {len(blocks)} complete block(s)). "
                "Repair existing AGENTS.md markers or remove stray triple backticks before emit."
            )
        merged_size = measure_factory_block_bytes(merged_agents_str, scope_id=agents_scope)
        wrapped_only = compute_merged_agents_md(None, block, scope_id=agents_scope)
        wrapped_size = measure_factory_block_bytes(wrapped_only, scope_id=agents_scope)
        if merged_size is None or wrapped_size is None:
            raise ValueError(
                "Emitted AGENTS.md factory block could not be measured after merge "
                "(likely hidden by an unclosed fenced code block or inline/odd triple backticks in existing AGENTS.md). "
                "Repair the fence in AGENTS.md before emit."
            )
        measured_bytes = max(merged_size, wrapped_size)
        used_compact = compact
        if measured_bytes <= FACTORY_BLOCK_MAX_BYTES:
            break
    if measured_bytes is None or measured_bytes > FACTORY_BLOCK_MAX_BYTES:
        inv_bytes = sum(len(str(x).encode("utf-8")) for x in (unified_cfg.get("invariants") or [])[:5])
        ng_bytes = sum(len(str(x).encode("utf-8")) for x in (unified_cfg.get("non_goals") or [])[:3])
        raise ValueError(
            f"Rendered AGENTS.md factory block measures {measured_bytes} UTF-8 prose bytes "
            f"(excluding fenced and inline code spans, max {FACTORY_BLOCK_MAX_BYTES} bytes) even in compact mode "
            f"(invariants: {inv_bytes} UTF-8 bytes, non_goals: {ng_bytes} UTF-8 bytes). "
            "Shorten 'invariants' or 'non_goals' in .factory/factory.yaml instead of dropping hard invariants."
        )
    merged_agents_bytes = merged_agents_str.encode("utf-8")
    mirror_siblings = (
        existing_agents_raw is not None
        and (repo / "CLAUDE.md").is_file()
        and (repo / "GEMINI.md").is_file()
        and not (repo / "CLAUDE.md").is_symlink()
        and not (repo / "GEMINI.md").is_symlink()
        and (repo / "CLAUDE.md").read_bytes() == existing_agents_raw
        and (repo / "GEMINI.md").read_bytes() == existing_agents_raw
    )

    gitignore_path = assert_no_symlink_escape(repo, repo / ".gitignore")
    updated_gi_bytes = _ensure_scion_gitignore_bytes(gitignore_path.read_bytes() if gitignore_path.exists() else None)

    for rel_df, content, skip_custom in (
        (decl_core or default_core_rel, core_df_text, skip_core_recipe),
        (decl_tester or default_tester_rel, tester_df_text, skip_tester_recipe),
    ):
        df_path = assert_no_symlink_escape(repo, repo / rel_df)
        is_generated = df_path.is_file() and df_path.read_text(encoding="utf-8", errors="ignore").startswith(GENERATED_DOCKERFILE_HEADER)
        if content:
            if df_path.is_file() and not is_generated:
                preserved_custom_dockerfiles.append(rel_df)
            else:
                writes.append((df_path, content.encode("utf-8"), rel_df))
        elif skip_custom and df_path.is_file() and not is_generated:
            # Record hand-authored Dockerfiles skipped by recipe generation so dry-run and emit summaries stay accurate (P2-22).
            preserved_custom_dockerfiles.append(rel_df)
        elif is_generated and not skip_custom:
            unlinks.append(df_path)

    skill_path = assert_no_symlink_escape(repo, repo / conv_dir_rel / "SKILL.md")
    writes.append((skill_path, skill_text.encode("utf-8"), f"{conv_dir_rel}/SKILL.md"))
    writes.extend(kp_plan["writes"])
    if codeowners_write is not None:
        writes.append(codeowners_write)
    if ci_wf_write is not None:
        writes.append(ci_wf_write)
    for gp_path, gp_bytes, gp_rel in gp_plan["emit_files"]:
        if gp_path is not None:
            writes.append((gp_path, gp_bytes, gp_rel))
    if gp_plan["emit_workflow"] is not None and gp_plan["emit_workflow"][0] is not None:
        writes.append((gp_plan["emit_workflow"][0], gp_plan["emit_workflow"][1], gp_plan["emit_workflow"][2]))
    if pr_tpl_plan["emit_file"] is not None and pr_tpl_plan["emit_file"][0] is not None:
        writes.append((pr_tpl_plan["emit_file"][0], pr_tpl_plan["emit_file"][1], pr_tpl_plan["emit_file"][2]))
    if sdd_plan["emit_workflow"] is not None and sdd_plan["emit_workflow"][0] is not None:
        writes.append((sdd_plan["emit_workflow"][0], sdd_plan["emit_workflow"][1], sdd_plan["emit_workflow"][2]))

    writes.append((agents_path, merged_agents_bytes, "AGENTS.md"))
    if updated_gi_bytes is not None:
        writes.append((gitignore_path, updated_gi_bytes, ".gitignore"))
    skipped_bridges: list[str] = []
    if mirror_siblings:
        for sib in ("CLAUDE.md", "GEMINI.md"):
            writes.append((assert_no_symlink_escape(repo, repo / sib), merged_agents_bytes, sib))
    else:
        # Bridge pre-existing CLAUDE.md preserving CRLF/LF (BG-H6, H5), or create @AGENTS.md when absent (greenfield cross-vendor).
        claude_path = repo / "CLAUDE.md"
        if claude_path.is_file() and not claude_path.is_symlink():
            claude_raw_bytes = claude_path.read_bytes()
            if existing_agents_raw is not None and claude_raw_bytes == existing_agents_raw:
                writes.append((assert_no_symlink_escape(repo, claude_path), merged_agents_bytes, "CLAUDE.md"))
            else:
                try:
                    claude_raw = claude_raw_bytes.decode("utf-8", errors="strict")
                except UnicodeDecodeError:
                    skipped_bridges.append("CLAUDE.md (non-UTF-8 encoding preserved untouched)")
                else:
                    if "@AGENTS.md" not in claude_raw:
                        bridged_claude = compute_merged_agents_md(claude_raw, "@AGENTS.md").encode("utf-8")
                        writes.append((assert_no_symlink_escape(repo, claude_path), bridged_claude, "CLAUDE.md"))
        elif not claude_path.exists() and not claude_path.is_symlink():
            writes.append((assert_no_symlink_escape(repo, claude_path), b"@AGENTS.md\n", "CLAUDE.md"))

    config_rel = f"{factory_dir_rel}/factory.yaml"
    if dry_run:
        diffs = compute_unified_diffs(repo, writes, unlinks)
        return {
            "dry_run": True,
            "config_path": config_rel,
            "would_emit_files": [rel for _, _, rel in writes],
            "would_unlink_files": [p.relative_to(repo).as_posix() for p in unlinks],
            "blocking_hazards": unacknowledged_hazards,
            "hazard_digests": hazard_digests,
            "skipped_bridges": skipped_bridges,
            "preserved_knowledge_files": kp_plan["preserved"],
            "preserved_custom_dockerfiles": preserved_custom_dockerfiles,
            "preserved_workflows": preserved_workflows,
            "preserved_github_files": preserved_github_files,
            "resolved_ci_gate": ci_gate_plan["resolved_gate"],
            "github_preset": gp_plan["requested"] if gp_plan["active"] else "none",
            "github_preset_check_name": gp_plan["check_name"],
            "sdd_mode": sdd_plan["requested"] if sdd_plan["active"] else "none",
            "sdd_check_name": sdd_plan["check_name"],
            "preserved_sdd_workflows": list(sdd_plan["preserved_workflows"]),
            "pr_template_action": pr_tpl_plan["action"],
            "superseded_managed_workflows": superseded_managed_workflows,
            "coordinator_agent": coordinator_name,
            "agents_md_compacted": used_compact,
            "diffs": diffs,
            "blueprint_summary": build_blueprint_summary(unified_cfg, repo_dir=repo),
        }

    # Phase 2: All checks passed. Commit atomically via temp-file rename.
    created: list[str] = []
    for path in unlinks:
        path.unlink()
    for path, data, rel in writes:
        atomic_write_bytes(path, data)
        created.append(rel)

    return {
        "config_path": config_rel,
        "emitted_files": created,
        "preserved_knowledge_files": kp_plan["preserved"],
        "preserved_custom_dockerfiles": preserved_custom_dockerfiles,
        "preserved_workflows": preserved_workflows,
        "preserved_github_files": preserved_github_files,
        "resolved_ci_gate": ci_gate_plan["resolved_gate"],
        "github_preset": gp_plan["requested"] if gp_plan["active"] else "none",
        "github_preset_check_name": gp_plan["check_name"],
        "sdd_mode": sdd_plan["requested"] if sdd_plan["active"] else "none",
        "sdd_check_name": sdd_plan["check_name"],
        "preserved_sdd_workflows": list(sdd_plan["preserved_workflows"]),
        "pr_template_action": pr_tpl_plan["action"],
        "superseded_managed_workflows": superseded_managed_workflows,
        "acknowledged_hazards": detected_hazards,
        "hazard_digests": hazard_digests,
        "skipped_bridges": skipped_bridges,
        "coordinator_agent": coordinator_name,
        "agents_md_compacted": used_compact,
        "custom_dockerfile": core_df_rel,
        "tester_dockerfile": tester_df_rel,
        "conventions_skill_version": skill_ver,
    }
