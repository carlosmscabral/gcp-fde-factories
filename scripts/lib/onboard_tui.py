"""Interactive stdlib TUI wizard and consent-gated emit helpers (Issue #19).

Composes scan, Blueprint Summary, terminal-safe diff previews, and digest-bound hazard
acknowledgements (H5) while routing interactive prompts to stderr so stdout JSON stays clean (M9).
"""
from __future__ import annotations

import pathlib
import sys
from typing import Any, Callable

from scripts.lib.io_utils import assert_read_path_inside_repo, load_json, load_yaml
from scripts.lib.model_family import claude_enablement_guidance
from scripts.lib.model_routing import RECOMMENDED_DIVERSITY_PROFILE, build_default_harnesses_and_routing
from scripts.lib.onboard_emitter import emit_layer3_overlay
from scripts.lib.onboard_factory_v2 import compute_config_seed_provenance, default_token_budgets
from scripts.lib.onboard_git_ops import open_onboarding_pr
from scripts.lib.onboard_preview import render_diff_preview, sanitize_terminal_text, summarize_diff_stats, supports_ansi_color
from scripts.lib.onboard_questions import build_draft_profile
from scripts.lib.onboard_scanner import scan_repository_facts
from scripts.lib.onboard_summary import build_blueprint_summary, render_blueprint_markdown, render_scan_sanity_check_markdown
from scripts.lib.onboard_validator import validate_confirmed_by

__all__ = [
    "bind_reviewed_hazard_digests", "confirm_interactive_emit", "load_wizard_schema_choices",
    "render_diff_preview", "run_onboarding_wizard", "sanitize_terminal_text", "summarize_diff_stats", "supports_ansi_color",
]


def _stderr_output(msg: str) -> None:
    """Writes interactive TUI prose to stderr so stdout remains clean for --json pipes (M9)."""
    print(msg, file=sys.stderr)

def _stderr_input(prompt: str) -> str:
    """Writes prompt to stderr and reads one line from stdin, raising EOFError at EOF (M9)."""
    sys.stderr.write(prompt)
    sys.stderr.flush()
    line = sys.stdin.readline()
    if line == "":
        raise EOFError()
    return line.rstrip("\r\n")

def load_wizard_schema_choices(schema_path: pathlib.Path | None = None) -> dict[str, tuple[str, ...]]:
    """Derives allowed autonomy and deploy_target enums directly from factory.schema.json (M6)."""
    target = schema_path or (pathlib.Path(__file__).resolve().parents[2] / "schemas" / "factory.schema.json")
    props = (load_json(target).get("properties") or {}) if target.is_file() else {}
    autonomy = tuple(str(x) for x in ((props.get("autonomy") or {}).get("enum") or ("supervised", "standard")))
    deploy_all = tuple(str(x) for x in ((props.get("deploy_target") or {}).get("enum") or ("cloud-run", "gke", "agent-engine", "ces", "custom", "none")))
    return {"autonomy": autonomy, "deploy_target_all": deploy_all, "deploy_target_generic": tuple(x for x in deploy_all if x not in ("agent-engine", "ces"))}

def bind_reviewed_hazard_digests(profile: dict[str, Any], reviewed_digests: list[str]) -> dict[str, Any]:
    """Returns a profile copy binding exact reviewed path@sha256 hazard digests to prevent TOCTOU races (H5)."""
    updated = dict(profile)
    existing = [str(x) for x in (updated.get("acknowledged_workspace_hazards") or [])]
    updated["acknowledged_workspace_hazards"] = sorted(set(existing + [str(d) for d in reviewed_digests if d]))
    return updated

def _prompt_value(
    label: str, default: str, *, choices: tuple[str, ...] | None = None,
    input_fn: Callable[[str], str] = _stderr_input, output_fn: Callable[[str], None] = _stderr_output,
) -> str:
    """Prompts until receiving an allowed value or returns default safely on EOF."""
    hint = f" ({'/'.join(choices)})" if choices else ""
    while True:
        try:
            raw = input_fn(f"{label}{hint} [{default}]: ").strip()
        except EOFError:
            return default
        val = raw or default
        if choices is None or val in choices:
            return val
        output_fn(f"Invalid option '{sanitize_terminal_text(val)}'. Choose one of: {', '.join(choices)}.")


def confirm_interactive_emit(
    dry_report: dict[str, Any],
    *,
    color: bool = False,
    allow_pr: bool = True,
    default_pr: bool = False,
    input_fn: Callable[[str], str] = _stderr_input,
    output_fn: Callable[[str], None] = _stderr_output,
) -> tuple[str, list[str]]:
    """Displays sanitized diff previews and returns (decision, reviewed_hazard_digests) fail-closed (H5, M7)."""
    output_fn(render_diff_preview(dry_report, color=color).rstrip("\n"))
    reviewed_digests: list[str] = []
    hazards = list(dry_report.get("blocking_hazards") or [])
    if hazards:
        try:
            ack_raw = input_fn("Blocking workspace hazards detected. Type 'ack' to acknowledge reviewed digests or Enter to abort: ").strip().lower()
        except EOFError:
            return "abort", []
        if ack_raw != "ack":
            return "abort", []
        digests_map = dry_report.get("hazard_digests") or {}
        reviewed_digests = sorted(str(digests_map.get(h, h)) for h in hazards)

    if allow_pr:
        hint = "[y=write locally / P=write and open PR / n=abort]" if default_pr else "[y=write locally / p=write and open PR / N=abort]"
    else:
        hint = "[y=write locally / N=abort]"
    try:
        ans = input_fn(f"Apply overlay changes? {hint}: ").strip().lower()
    except EOFError:
        return "abort", reviewed_digests
    if not ans and allow_pr and default_pr:
        return "pr", reviewed_digests
    if ans in ("y", "yes"):
        return "apply", reviewed_digests
    if allow_pr and ans in ("p", "pr"):
        return "pr", reviewed_digests
    return "abort", reviewed_digests


def _apply_diversity_choice(
    draft: dict[str, Any], *, auto_yes: bool, diversity_profile: str, claude_enabled: bool,
    input_fn: Callable[[str], str], output_fn: Callable[[str], None],
) -> dict[str, Any] | None:
    """Selects diversity_profile with explicit Claude guidance and 1P Gemini fallback (ADR-025)."""
    chosen = diversity_profile or (str(draft.get("diversity_profile") or "cross-model") if auto_yes else RECOMMENDED_DIVERSITY_PROFILE)
    enabled = claude_enabled
    if not auto_yes:
        chosen = _prompt_value(
            "Diversity profile (recommended: cross-vendor = Gemini + Claude on Vertex)",
            chosen, choices=("cross-vendor", "cross-model", "single-family"), input_fn=input_fn, output_fn=output_fn,
        )
        if chosen == "cross-vendor" and not enabled:
            guide = claude_enablement_guidance()
            output_fn("\n".join(["", "Claude on Vertex AI Model Garden checklist (required for cross-vendor):", *guide["steps"], guide["gemini_only_fallback"], ""]))
            ans = _prompt_value("Is Claude already enabled in Model Garden on your Inference project? (y=continue / n=pause / cross-model=1P Gemini)", "n", choices=("y", "n", "cross-model"), input_fn=input_fn, output_fn=output_fn)
            if ans == "y":
                enabled = True
            elif ans == "cross-model":
                chosen = "cross-model"
            else:
                return {"status": "awaiting_claude_enablement", "claude_guidance": guide}
    harnesses, routing = build_default_harnesses_and_routing(chosen, raw_harnesses={**(draft.get("harnesses") or {}), "claude_model_garden_enabled": enabled})
    draft["diversity_profile"], draft["harnesses"], draft["model_routing"] = chosen, harnesses, routing
    return None


def _prompt_nonneg_int(label: str, default: int, input_fn: Callable[[str], str], output_fn: Callable[[str], None]) -> int:
    """Prompts for a non-negative integer token budget where 0 means unlimited (ADR-026)."""
    while True:
        raw = _prompt_value(label, str(default), input_fn=input_fn, output_fn=output_fn)
        if raw.isdigit():
            return int(raw)
        output_fn("Enter a non-negative integer (use 0 for unlimited).")

def _apply_token_budgets_choice(
    draft: dict[str, Any], *, auto_yes: bool, input_fn: Callable[[str], str], output_fn: Callable[[str], None],
) -> bool:
    """Collects project-scoped Scion native token budgets and discloses estimated-only USD metrics (ADR-026)."""
    limits = dict(draft.get("limits") or {})
    tb = dict(limits.get("token_budgets") or default_token_budgets(str((draft.get("roster") or {}).get("preset") or "lean")))
    if not auto_yes:
        output_fn("FinOps note (ADR-026): USD figures in PR comments and Kaizen snapshots are public Vertex AI list-price estimates only (not Cloud Billing invoices).")
        tb["project_daily_tokens"] = _prompt_nonneg_int("Project daily token budget (0=unlimited, resets 21:00 BRT)", int(tb.get("project_daily_tokens") or 0), input_fn, output_fn)
        tb["project_monthly_tokens"] = _prompt_nonneg_int("Project monthly token budget (0=unlimited, resets 1st 00:00 UTC / 21:00 BRT)", int(tb.get("project_monthly_tokens") or 0), input_fn, output_fn)
        tb["action"] = _prompt_value("Token budget action on exhaustion", str(tb.get("action") or "pause_new"), choices=("pause_new", "suspend_and_pause", "notify_only"), input_fn=input_fn, output_fn=output_fn) if (tb["project_daily_tokens"] > 0 or tb["project_monthly_tokens"] > 0) else "notify_only"
    limits["token_budgets"] = tb
    draft["limits"] = limits
    return not auto_yes


def run_onboarding_wizard(
    repo_dir: pathlib.Path, *, pack: str | None = None, roster_preset: str | None = None,
    toolchain_manifest: pathlib.Path | None = None, pack_image: str = "", schema_path: pathlib.Path | None = None,
    force_knowledge: bool = False, replace_existing: bool = False, color: bool = False, auto_yes: bool = False,
    open_pr: bool = False, confirmed_by: str = "", mission: str = "", diversity_profile: str = "",
    claude_enabled: bool = False, input_fn: Callable[[str], str] = _stderr_input, output_fn: Callable[[str], None] = _stderr_output,
) -> dict[str, Any]:
    """Guides an operator through scan, schema-aligned prompts, Blueprint Summary, diff preview, and emit."""
    seed_cfg: dict[str, Any] | None = None
    seed_prov = ""
    repo_abs = repo_dir.resolve()
    root_factory_cfg = repo_abs / ".factory" / "factory.yaml"
    if not replace_existing and root_factory_cfg.is_file():
        safe_seed_path = assert_read_path_inside_repo(repo_abs, root_factory_cfg)
        loaded_seed = load_yaml(safe_seed_path)
        if isinstance(loaded_seed, dict) and str(loaded_seed.get("schema_version") or "") == "2":
            seed_cfg = loaded_seed
            seed_prov = compute_config_seed_provenance(repo_abs, safe_seed_path)
    seed_preset = str(((seed_cfg or {}).get("roster") or {}).get("preset") or "")
    effective_scan_preset = roster_preset or (seed_preset if seed_preset in ("lean", "full") else "lean")
    effective_scan_pack = pack or (str(seed_cfg.get("pack") or "") if seed_cfg else None) or None

    facts = scan_repository_facts(repo_dir, toolchain_manifest, pack=effective_scan_pack, roster_preset=effective_scan_preset)
    output_fn(sanitize_terminal_text(render_scan_sanity_check_markdown(facts).rstrip("\n")))

    choices = load_wizard_schema_choices((schema_path.parent / "factory.schema.json") if schema_path else None)
    rec_pack = effective_scan_pack or str((facts.get("recommended_pack") or {}).get("pack") or "generic")
    chosen_pack = rec_pack if auto_yes else _prompt_value("Factory pack", rec_pack, choices=("generic", "adk", "gecx"), input_fn=input_fn, output_fn=output_fn)
    chosen_preset = effective_scan_preset if auto_yes else _prompt_value("Roster preset", effective_scan_preset, choices=("lean", "full"), input_fn=input_fn, output_fn=output_fn)
    # Preserve Day-2 roster on auto_yes unless the operator explicitly passed --roster-preset (H-1).
    seed_override_preset = roster_preset if (auto_yes and seed_cfg is not None) else chosen_preset
    draft = build_draft_profile(
        facts,
        pack=chosen_pack,
        roster_preset=seed_override_preset,
        schema_version="2",
        existing_config=seed_cfg,
        seed_provenance=seed_prov,
    )

    pause_outcome = _apply_diversity_choice(
        draft, auto_yes=auto_yes, diversity_profile=diversity_profile, claude_enabled=claude_enabled, input_fn=input_fn, output_fn=output_fn
    )
    if pause_outcome is not None:
        return pause_outcome

    if not auto_yes:
        draft["slug"] = _prompt_value("Factory slug", str(draft.get("slug") or repo_dir.name), input_fn=input_fn, output_fn=output_fn)
        cur_auto = str(draft.get("autonomy") or choices["autonomy"][0])
        if cur_auto not in choices["autonomy"]:
            cur_auto = choices["autonomy"][0]
        draft["autonomy"] = _prompt_value("Autonomy mode", cur_auto, choices=choices["autonomy"], input_fn=input_fn, output_fn=output_fn)
        if chosen_pack == "generic":
            draft["deploy_target"] = _prompt_value("Generic deploy target", str(draft.get("deploy_target") or "none"), choices=choices["deploy_target_generic"], input_fn=input_fn, output_fn=output_fn)
        cmds = dict(draft.get("commands") or {})
        cmds["lint"] = _prompt_value("Lint command", str(cmds.get("lint") or "ruff check ."), input_fn=input_fn, output_fn=output_fn)
        cmds["test"] = _prompt_value("Test command", str(cmds.get("test") or "pytest -q"), input_fn=input_fn, output_fn=output_fn)
        cmds["build"] = _prompt_value("Build command (optional)", str(cmds.get("build") or ""), input_fn=input_fn, output_fn=output_fn)
        draft["commands"] = cmds
    explicit_tb = _apply_token_budgets_choice(draft, auto_yes=auto_yes, input_fn=input_fn, output_fn=output_fn)
    default_mission = mission or str((seed_cfg or {}).get("mission") or "").strip() or f"Autonomous software factory for {draft['slug']}."
    draft["mission"] = default_mission if auto_yes else _prompt_value("Factory mission", default_mission, input_fn=input_fn, output_fn=output_fn)
    approver = confirmed_by
    if not approver:
        if auto_yes:
            raise ValueError("--confirmed-by is required when running wizard with --yes.")
        for _ in range(5):
            try:
                raw_approver = input_fn("Approver (human name or email for confirmed_by) []: ").strip()
            except EOFError:
                return {"status": "aborted", "reason": "eof_during_confirmed_by"}
            errs = validate_confirmed_by({"confirmed_by": raw_approver})
            if not errs:
                approver = raw_approver
                break
            output_fn(errs[0])
        else:
            return {"status": "aborted", "reason": "invalid_confirmed_by"}
    draft["confirmed_by"] = approver
    output_fn(sanitize_terminal_text(render_blueprint_markdown(build_blueprint_summary(draft, repo_dir=repo_dir, replace_existing=replace_existing, explicit_token_budgets=explicit_tb)).rstrip("\n")))
    effective_pack_image = pack_image
    needs_df = bool((draft.get("missing_binaries") or draft.get("heavy_test_binaries")) and not (draft.get("toolchain") or {}).get("dockerfile"))
    if needs_df and not effective_pack_image and not auto_yes:
        effective_pack_image = _prompt_value("Digest-pinned --pack-image (@sha256:...) for Layer-3 Dockerfile", "", input_fn=input_fn, output_fn=output_fn)
    dry_report = emit_layer3_overlay(repo_dir, draft, effective_pack_image, schema_path, force_knowledge=force_knowledge, dry_run=True, replace_existing=replace_existing, explicit_token_budgets=explicit_tb)
    if auto_yes:
        output_fn(render_diff_preview(dry_report, color=color).rstrip("\n"))
        if dry_report.get("blocking_hazards"):
            return {"status": "aborted_hazards", "dry_run": dry_report}
        decision, reviewed_digests = ("pr" if open_pr else "apply"), []
    else:
        decision, reviewed_digests = confirm_interactive_emit(dry_report, color=color, allow_pr=True, default_pr=open_pr, input_fn=input_fn, output_fn=output_fn)
        if decision == "abort":
            return {"status": "aborted", "dry_run": dry_report}
    final_profile = bind_reviewed_hazard_digests(draft, reviewed_digests) if reviewed_digests else draft
    # Keep acknowledge_hazards=False so emitter re-hashes hazards and fails closed on TOCTOU changes (H5).
    result = emit_layer3_overlay(repo_dir, final_profile, effective_pack_image, schema_path, force_knowledge=force_knowledge, dry_run=False, acknowledge_hazards=False, replace_existing=replace_existing, explicit_token_budgets=explicit_tb)
    status = "applied"
    if decision == "pr":
        base_branch = str((final_profile.get("git_flow") or {}).get("base_branch") or "main")
        pr_info = open_onboarding_pr(
            repo_dir.resolve(),
            str(final_profile["slug"]),
            base_branch,
            result["emitted_files"],
            git_support_tier=str(final_profile.get("git_support_tier") or "native_github"),
        )
        result["pr_landing"] = pr_info
        if pr_info.get("status") in ("failed", "committed_push_failed", "pushed_pr_failed"):
            status = "pr_failed"
    return {"status": status, "decision": decision, "result": result}
