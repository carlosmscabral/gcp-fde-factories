"""Markdown formatters for upfront Brownfield Sanity Check and Factory Blueprint Summary.

Separates human-readable Markdown rendering from structured summary assembly in
`scripts/lib/onboard_summary.py` and neutralizes control characters, invisible Unicode,
newlines, table pipes, and backtick breakouts across every repo-derived string (M5).
"""
from __future__ import annotations

import pathlib
import re
import unicodedata
from typing import Any

_BACKTICK_RUN_RE = re.compile(r"`+")


def _strip_unsafe_chars(value: Any) -> str:
    """Removes CR/LF, ASCII/C1 control chars, and invisible Unicode format/bidi/tag characters (M5)."""
    raw = str(value).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    cleaned = "".join(
        ch for ch in raw if unicodedata.category(ch) not in ("Cc", "Cf", "Zl", "Zp")
    )
    return " ".join(cleaned.split())


def _md_cell(value: Any) -> str:
    """Formats untrusted prose safely for single-line Markdown bullets or table cells (M5)."""
    return _strip_unsafe_chars(value).replace("|", r"\|")


def _md_code(value: Any, *, in_table: bool = False) -> str:
    """Wraps untrusted text in an adaptive CommonMark backtick fence that cannot break out (M5)."""
    text = _strip_unsafe_chars(value)
    if in_table:
        text = text.replace("|", r"\|")
    runs = _BACKTICK_RUN_RE.findall(text)
    fence = "`" * (max((len(r) for r in runs), default=0) + 1)
    if text.startswith("`") or text.endswith("`") or (len(fence) > 1 and (text.startswith(" ") or text.endswith(" "))):
        return f"{fence} {text} {fence}"
    return f"{fence}{text}{fence}"


def _compact_list(items: list[Any], limit: int = 6) -> str:
    """Formats a list compactly with a (+N more) suffix so summary tables stay scannable."""
    vals = [_strip_unsafe_chars(item) for item in items if item]
    vals = [v for v in vals if v]
    if not vals:
        return "none"
    if len(vals) <= limit:
        return ", ".join(vals)
    return ", ".join(vals[:limit]) + f" (+{len(vals) - limit} more)"


def _format_kv_map(mapping: dict[str, Any] | None) -> str:
    """Formats a small key/value dict cleanly without injecting newlines or raw control chars."""
    if not mapping:
        return "{}"
    parts = [f"{_strip_unsafe_chars(k)}={_strip_unsafe_chars(v)}" for k, v in mapping.items()]
    return "{" + ", ".join(parts) + "}"


def render_scan_sanity_check_markdown(scan_facts: dict[str, Any]) -> str:
    """Renders an upfront Brownfield Discovery Sanity Check right after `scan` completes."""
    tier_a = scan_facts.get("tier_a") or {}
    gf = scan_facts.get("git_flow") or {}
    mono = scan_facts.get("monorepo") or {}
    rec = scan_facts.get("recommended_pack") or {}
    cmds = scan_facts.get("commands") or {}
    hazards = [f for f in (scan_facts.get("advisory_findings") or []) if isinstance(f, dict) and f.get("blocking")]

    mono_desc = f"yes ({_md_code(mono.get('tool') or 'custom', in_table=True)})" if mono.get("detected") else "no (single repo)"
    repo_name = pathlib.Path(str(scan_facts.get("repo_path") or ".")).name
    stacks_txt = ", ".join(_strip_unsafe_chars(s) for s in (scan_facts.get("stacks") or [])) or "none"
    wrappers_txt = ", ".join(_strip_unsafe_chars(w) for w in (tier_a.get("task_wrappers") or [])) or "none"
    det_bins = ", ".join(_strip_unsafe_chars(b) for b in (scan_facts.get("detected_binaries") or [])) or "none"
    miss_bins = ", ".join(_strip_unsafe_chars(b) for b in (scan_facts.get("missing_binaries") or [])) or "none"
    heavy_bins = ", ".join(_strip_unsafe_chars(b) for b in (scan_facts.get("heavy_test_binaries") or [])) or "none"

    is_greenfield = bool(scan_facts.get("is_greenfield"))
    heading = (
        f"# Greenfield Target Check ({_md_code(repo_name)})"
        if is_greenfield
        else f"# Brownfield Discovery Sanity Check ({_md_code(repo_name)})"
    )
    check_prompt = (
        "- **PO / Tech Lead Greenfield Check:** Repository has no existing stack manifests or CI workflows yet. Confirm the target stack, commands, deploy target, and Wave-0 scaffold before answering Block 1 and Block 2."
        if is_greenfield
        else "- **PO / Tech Lead Sanity Check:** Confirm whether any inferred stack, Git/CI structure, binary, or AI file above is wrong or missing before answering Block 1 and Block 2."
    )
    sel_pack = scan_facts.get("selected_pack") or rec.get("pack") or "generic"
    rec_pack = rec.get("pack") or sel_pack
    pack_txt = (
        f"selected pack: {_md_code(sel_pack, in_table=True)} (recommended: {_md_code(rec_pack, in_table=True)})"
        if sel_pack != rec_pack
        else f"recommended pack: {_md_code(sel_pack, in_table=True)}"
    )
    lines = [
        heading,
        "",
        "| Signal | Inferred by Tier-A Scan |",
        "| :--- | :--- |",
        f"| **Stacks & Runtime Pins** | {_md_code(stacks_txt, in_table=True)} · pins: {_md_code(_format_kv_map(scan_facts.get('runtime_versions')), in_table=True)} |",
        f"| **Repo & Monorepo Layout** | {mono_desc} · {pack_txt} · deploy: {_md_code(scan_facts.get('suggested_deploy_target') or 'none', in_table=True)} |",
        f"| **Git & CI Structure** | host {_md_code(tier_a.get('remote_host') or 'unknown', in_table=True)} ({_md_code(scan_facts.get('git_support_tier') or 'best_effort', in_table=True)}) · base {_md_code(gf.get('base_branch') or 'main', in_table=True)} · CI {_md_code(gf.get('ci_platform') or 'none', in_table=True)} · workflows: `{len(tier_a.get('ci_workflow_pointers') or [])}` · wrappers: {_md_code(wrappers_txt, in_table=True)} |",
        f"| **Binaries (Detected / Missing / Heavy)** | detected: {_md_code(det_bins, in_table=True)} · missing: {_md_code(miss_bins, in_table=True)} · heavy: {_md_code(heavy_bins, in_table=True)} |",
        f"| **Inferred Commands** | lint: {_md_code(cmds.get('lint') or '', in_table=True)} · test: {_md_code(cmds.get('test') or '', in_table=True)} · build: {_md_code(cmds.get('build') or 'none', in_table=True)} · e2e: {_md_code(cmds.get('e2e') or 'none', in_table=True)} |",
        f"| **Pre-Existing AI Files & Collisions** | AI files: {_md_code(_compact_list(scan_facts.get('ai_files_detected') or [], 5), in_table=True)} · skill collisions: {_md_code(_compact_list(scan_facts.get('skill_collisions') or [], 5), in_table=True)} |",
        f"| **Workspace Hazards & Warnings** | blocking hazards: `{len(hazards)}` · local services: {_md_code(_compact_list(tier_a.get('local_services') or [], 5), in_table=True)} · private registries: {_md_code(_compact_list(tier_a.get('private_registries') or [], 5), in_table=True)} · Tier-C warnings: `{len(tier_a.get('tier_c_warnings') or [])}` |",
        f"| **Knowledge Sources** | {_md_code(_compact_list(scan_facts.get('knowledge_sources') or [], 6), in_table=True)} |",
        "",
        check_prompt,
    ]
    return "\n".join(lines) + "\n"


def render_blueprint_markdown(summary: dict[str, Any]) -> str:
    """Renders a structured Blueprint Summary into a sanitized single-screen Markdown sign-off readout."""
    ident = summary["identity"]
    bf = summary["brownfield_inferred"]
    rm = summary["roles_and_models"]
    cl = summary["cost_and_limits"]
    lim = cl["limits"]
    kz = cl["kaizen"]
    intake = cl["intake"]
    sk = summary["skills"]
    vt = summary["verification_and_toolchain"]
    cmds = vt["commands"]
    bl = summary["backlog"]
    sd = summary.get("scion_platform_defaults") or {}
    sd_gov = sd.get("hub_governance") or {}
    sd_proj = sd.get("project_and_container_defaults") or {}
    preserved_day2 = list(summary.get("preserved_day2_overrides") or [])
    val_warnings = list(summary.get("validation_warnings") or [])

    pack_ref = f"{ident['pack']}@{ident['pack_version']}"
    non_goals_txt = ", ".join(_md_cell(ng) for ng in ident["non_goals"]) if ident["non_goals"] else "(none declared)"
    is_greenfield = bool(bf.get("is_greenfield"))
    sec1_heading = (
        "## 1. Greenfield Target Check (Inferred from Repo)"
        if is_greenfield
        else "## 1. Brownfield Discovery Sanity Check (Inferred from Repo)"
    )
    mono_ident = ident.get("monorepo") if isinstance(ident.get("monorepo"), dict) else {}
    mono_scope_lines = (
        [
            f"- **Monorepo Scope:** subdir {_md_code(mono_ident.get('subdir') or '(repo root)')} | agent_prefix {_md_code(mono_ident.get('agent_prefix') or '(unset)')}"
        ]
        if mono_ident.get("enabled")
        else []
    )
    lines = [
        f"# Factory Blueprint Summary ({_md_code(ident['slug'])})",
        "",
        sec1_heading,
        f"- **Git & CI:** host {_md_code(bf['git_host'])} ({_md_code(bf['git_support_tier'])}) | base {_md_code(bf['base_branch'])} | CI {_md_code(bf['ci_platform'])} | workflows `{len(bf['ci_workflows'])}` | wrappers {_md_code(', '.join(_strip_unsafe_chars(w) for w in bf['task_wrappers']) or 'none')}",
        f"- **Repo Structure:** monorepo `{str(bf['monorepo_detected']).lower()}` ({_md_code(bf['monorepo_tool'] or 'single-repo')}) | runtime pins {_md_code(_format_kv_map(bf['runtime_versions']))}",
        f"- **Binaries:** detected {_md_code(', '.join(_strip_unsafe_chars(b) for b in bf['detected_binaries']) or 'none')} | missing {_md_code(', '.join(_strip_unsafe_chars(b) for b in bf['missing_binaries']) or 'none')} | heavy {_md_code(', '.join(_strip_unsafe_chars(b) for b in bf['heavy_test_binaries']) or 'none')}",
        f"- **Pre-Existing AI & Hazards:** AI files {_md_code(', '.join(_strip_unsafe_chars(a) for a in bf['ai_files_detected']) or 'none')} | acknowledged hazards `{len(bf['acknowledged_workspace_hazards'])}` | local services {_md_code(', '.join(_strip_unsafe_chars(s) for s in bf['local_services']) or 'none')} | private registries {_md_code(', '.join(_strip_unsafe_chars(r) for r in bf['private_registries']) or 'none')}",
        "",
        "## 2. Identity, Scope, and Cloud Boundary",
        f"- **Pack:** {_md_code(pack_ref)} | **Mode:** {_md_code(ident['mode'])} | **Deploy:** {_md_code(ident['deploy_target'])} | **Autonomy:** {_md_code(ident['autonomy'])}",
        *mono_scope_lines,
        f"- **Hub Topology:** `existing_hub={str(ident['existing_hub']).lower()}` | **Harness Prefix:** {_md_code(ident['harness_config_prefix'])} | **Diversity:** {_md_code(ident['diversity_profile'])}",
        f"- **Default Harness:** {_md_code(summary['harnesses']['default'])} (Claude Model Garden: `{str(summary['harnesses']['claude_model_garden_enabled']).lower()}`)",
        *(
            [
                "- **Diversity Recommendation (`ADR-025`):** `cross-vendor` (Gemini writes + Claude on Vertex Model Garden reviews, zero hardcoded model IDs) is recommended for production. Keep `cross-model` (`extra-large` vs `medium`) when partner models are restricted, or run `fde-factory doctor --mode pre-hub` to verify Claude readiness."
            ]
            if ident["diversity_profile"] == "cross-model"
            else []
        ),
        f"- **Mission:** {_md_cell(ident['mission'])}",
        f"- **Non-Goals:** {non_goals_txt}",
        f"- **Approver (`confirmed_by`):** {_md_code(ident['confirmed_by'])}",
        "",
        f"## 3. Team Roster, Harnesses, and Per-Role Model Routing (`preset: {_strip_unsafe_chars(rm['preset'])}`, `max_wip: {rm['max_wip']}`, `reviewer_replicas: {rm['reviewer_replicas']}`)",
        "| Role | Template | Harness | Model Tier / ID | Thinking |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for row in rm["enabled"]:
        lines.append(
            f"| {_md_code(row['role'], in_table=True)} | {_md_code(row['template'], in_table=True)} | "
            f"{_md_code(row['harness'], in_table=True)} | {_md_code(row['model'], in_table=True)} | "
            f"{_md_code(row['thinking_level'], in_table=True)} |"
        )
    if rm["disabled"]:
        lines.append(f"- **Disabled Roles ({len(rm['disabled'])}):** {', '.join(_md_code(d['role']) for d in rm['disabled'])}")

    tb = cl.get("token_budgets") if isinstance(cl.get("token_budgets"), dict) else {}
    daily_cap = tb.get("project_daily_tokens")
    monthly_cap = tb.get("project_monthly_tokens")
    daily_txt = f"{daily_cap:,}" if isinstance(daily_cap, int) and daily_cap > 0 else "unlimited"
    monthly_txt = f"{monthly_cap:,}" if isinstance(monthly_cap, int) and monthly_cap > 0 else "unlimited"
    tb_action = _strip_unsafe_chars(tb.get("action") or "pause_new")
    tb_unmeasured = _strip_unsafe_chars(tb.get("unmeasured_harness_policy") or "allow")
    tb_reset = _strip_unsafe_chars(tb.get("reset_window") or "00:00 UTC (21:00 BRT)")
    usd_note = cl.get("usd_pricing_disclosure") or (
        "All USD figures in PR comments and Kaizen snapshots are public Vertex AI list-price estimates only and are not Cloud Billing invoices (ADR-026)."
    )

    lines.extend([
        "",
        "## 4. Cost Controls, Limits, Intake, and Schedules",
        f"- **Agent Limits:** `max_duration={_strip_unsafe_chars(lim['default_max_duration'])}` | `max_turns={_strip_unsafe_chars(lim['default_max_turns'])}` | `max_model_calls={_strip_unsafe_chars(lim['default_max_model_calls'])}` | `auto_suspend_idle={str(lim['auto_suspend_idle']).lower()}`",
        f"- **Scion Native Token Budgets (`ADR-026`):** `daily={daily_txt}` | `monthly={monthly_txt}` | `action={tb_action}` | `unmeasured={tb_unmeasured}` (resets `{tb_reset}`)",
        f"- **USD Estimate Disclosure:** {_md_cell(usd_note)}",
    ])
    if cl["shared_hub_limits_warning"]:
        lines.append(f"- **Shared-Hub Warning:** {_md_cell(cl['shared_hub_limits_warning'])}")
    lines.append(
        f"- **Kaizen Schedule:** `enabled={str(kz.get('enabled', True)).lower()}` | {_md_code(kz.get('schedule_cron'))} ({_md_cell(kz.get('time_zone'))}) -> {_md_code(kz.get('coordinator_agent'))}"
    )
    if intake.get("enabled"):
        scope_suffix = f" | scope {_md_code(intake['scope_label'])}" if str(intake.get("scope_label") or "").strip() else ""
        lines.append(
            f"- **External Delta Watcher:** `enabled=true` | provider {_md_code(intake.get('provider'))} | label {_md_code(intake.get('release_label'))}{scope_suffix} | cap {_md_code(intake.get('max_concurrent_issues'))} | cron {_md_code(intake.get('cadence_cron'))}"
        )
        if ident.get("existing_hub") or bf.get("monorepo_detected"):
            lines.append(
                "- **Delta Watcher Singleton Limit:** Stage 02 deploys one External Delta Watcher per Hub deployment. Keep `intake.enabled=true` on at most one factory per Hub and trigger sibling factories via Scion Hub Chat."
            )
    else:
        lines.append("- **External Delta Watcher:** `enabled=false` (manual trigger via Scion Hub Chat)")

    lines.extend([
        "",
        "## 5. Effective Skills",
        f"- **Project-Wide Pack Skills:** {', '.join(_md_code(s) for s in sk['project_skills']) or '(none)'}",
        f"- **Overlay Skills:** {', '.join(_md_code(s) for s in sk['overlay_skills']) or '(none)'}",
        f"- **Excluded Skills:** {', '.join(_md_code(s) for s in sk['excluded_skills']) or '(none)'}",
    ])
    if sk["role_skills"]:
        lines.append(
            "- **Role-Scoped Skills:** "
            + " | ".join(f"{_md_code(r)}: {', '.join(_md_cell(x) for x in sl)}" for r, sl in sk["role_skills"].items())
        )

    verify_bins = [_strip_unsafe_chars(v) for v in (vt["toolchain"].get("verify_binaries") or [])]
    tester_verify_bins = [_strip_unsafe_chars(v) for v in (vt["toolchain"].get("tester_verify_binaries") or [])]
    core_df = vt["toolchain"].get("dockerfile") or (
        f"{vt['planned_dockerfile']} (planned)" if vt.get("planned_dockerfile") else ""
    )
    tester_df = vt["toolchain"].get("tester_dockerfile") or (
        f"{vt['planned_tester_dockerfile']} (planned)" if vt.get("planned_tester_dockerfile") else ""
    )
    teardown_suffix = f" | teardown {_md_code(cmds['teardown'])}" if str(cmds.get("teardown") or "").strip() else ""
    not_verifiable = [str(item) for item in (vt.get("not_verifiable_in_sandbox") or []) if str(item).strip()]
    lines.extend([
        "",
        "## 6. Commands, Toolchain, Backlog, and Planned Outputs",
        f"- **Commands:** lint {_md_code(cmds.get('lint', ''))} | test {_md_code(cmds.get('test', ''))} | build {_md_code(cmds.get('build') or 'none')} | e2e {_md_code(cmds.get('e2e') or 'none')}{teardown_suffix}",
        *(
            [f"- **Not Verifiable in Sandbox:** {', '.join(_md_cell(item) for item in not_verifiable)}"]
            if not_verifiable
            else []
        ),
        f"- **Custom Dockerfile (`antigravity-vertex` only, `claude-vertex` uses pack image):** {_md_code(core_df or 'none (pack runtime image)')} | **Verify Binaries:** {_md_code(verify_bins)}",
        *(
            [
                f"- **Tester Dockerfile (`qa-tester` / `test-engineer`):** {_md_code(tester_df)} | **Tester Verify Binaries:** {_md_code(tester_verify_bins)}"
            ]
            if tester_df
            else []
        ),
        f"- **Backlog & Guardrails:** `wave_0` open={bl['wave_0_open']} | `wave_1` tasks={bl['wave_1_tasks']} | invariants={len(bl['invariants'])}",
        f"- **Files To Emit:** {', '.join(_md_code(p) for p in summary['planned_outputs'])}",
        "",
        f"## 7. Scion Platform Defaults (Read-Only Transparency — {_md_cell(sd.get('hub_scope_note', 'applied automatically'))})",
        f"- **Hub Experiments:** {', '.join(_md_code(e) for e in (sd.get('hub_experiments') or []))}",
        f"- **Hub Governance & Telemetry:** IAM {_md_code(sd_gov.get('gcp_iam_check_mode', ''))} | identity {_md_code(sd_gov.get('default_gcp_identity_mode', ''))} | role {_md_code(sd_gov.get('default_agent_role', ''))} | {_md_code(sd_gov.get('telemetry', ''))}",
        f"- **Coordinator & Vertex Env:** {_md_code(sd_proj.get('coordinator_startup', ''))} | env {_md_code(sd_proj.get('vertex_env_injection', ''))}",
        f"- **Container & Intake RBAC:** {_md_code(sd_proj.get('container_isolation', ''))} | Delta Watcher RBAC: {_md_code(sd_proj.get('delta_watcher_rbac', ''))}",
    ])
    gcp_prereqs = summary.get("gcp_prerequisites")
    if isinstance(gcp_prereqs, dict) and gcp_prereqs.get("compact_lines"):
        lines.extend([
            "",
            "### GCP Landing Zone & Access Delta",
            *[str(item) for item in gcp_prereqs["compact_lines"]],
        ])
    if preserved_day2:
        lines.extend([
            "",
            "### Day-2 Values Preserved from Existing factory.yaml",
            *[f"- {_md_cell(note)}" for note in preserved_day2],
            "- To overwrite these Day-2 values with draft defaults, pass `--replace-existing` to both `summary` and `emit`.",
        ])
    if val_warnings:
        lines.extend([
            "",
            "### Validation Warnings (Resolve Before Emit)",
            *[f"- {_md_cell(warn)}" for warn in val_warnings],
        ])
    sec8_scope = "inferred greenfield target" if is_greenfield else "inferred brownfield facts"
    lines.extend([
        "",
        "## 8. Sign-Off Gate (Adjust Anything Before Emit)",
        f"- Review the {sec8_scope} (Section 1), planned factory choices (Sections 2-6), and Scion defaults applied automatically (Section 7).",
        "- You can adjust ANY field in Sections 1-6 (inferred commands/binaries, mission, roles, harnesses, per-role models or thinking levels, cost limits, skills, intake, or autonomy) before anything is written or deployed.",
        "- Reply with adjustments to regenerate this summary, or reply **approve** to proceed to `emit --dry-run` / `emit --pr`.",
    ])
    profile_sha = str(summary.get("profile_sha256") or "").strip()
    if profile_sha:
        lines.extend(["", f"> Draft SHA-256 (`--expect-sha`): `{_strip_unsafe_chars(profile_sha)}`"])
    return "\n".join(lines) + "\n"
