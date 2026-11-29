"""Markdown formatters for upfront Brownfield Sanity Check and Factory Blueprint Summary.

Separates human-readable Markdown rendering from structured summary assembly in
`scripts/lib/onboard_summary.py` so both modules remain focused and under 250 lines.
"""
from __future__ import annotations

import pathlib
from typing import Any


def _compact_list(items: list[Any], limit: int = 6) -> str:
    """Formats a list compactly with a (+N more) suffix so summary tables stay scannable."""
    vals = [str(item) for item in items if item]
    if not vals:
        return "none"
    if len(vals) <= limit:
        return ", ".join(vals)
    return ", ".join(vals[:limit]) + f" (+{len(vals) - limit} more)"


def render_scan_sanity_check_markdown(scan_facts: dict[str, Any]) -> str:
    """Renders an upfront Brownfield Discovery Sanity Check right after `scan` completes."""
    tier_a = scan_facts.get("tier_a") or {}
    gf = scan_facts.get("git_flow") or {}
    mono = scan_facts.get("monorepo") or {}
    rec = scan_facts.get("recommended_pack") or {}
    cmds = scan_facts.get("commands") or {}
    hazards = [f for f in (scan_facts.get("advisory_findings") or []) if isinstance(f, dict) and f.get("blocking")]

    mono_desc = f"yes (`{mono.get('tool') or 'custom'}`)" if mono.get("detected") else "no (single repo)"
    repo_name = pathlib.Path(str(scan_facts.get("repo_path") or ".")).name
    lines = [
        f"# Brownfield Discovery Sanity Check (`{repo_name}`)",
        "",
        "| Signal | Inferred by Tier-A Scan |",
        "| :--- | :--- |",
        f"| **Stacks & Runtime Pins** | `{', '.join(scan_facts.get('stacks') or []) or 'none'}` · pins: `{scan_facts.get('runtime_versions') or {}}` |",
        f"| **Repo & Monorepo Layout** | {mono_desc} · recommended pack: `{rec.get('pack') or scan_facts.get('selected_pack') or 'generic'}` · deploy: `{scan_facts.get('suggested_deploy_target') or 'none'}` |",
        f"| **Git & CI Structure** | host `{tier_a.get('remote_host') or 'unknown'}` (`{scan_facts.get('git_support_tier') or 'best_effort'}`) · base `{gf.get('base_branch') or 'main'}` · CI `{gf.get('ci_platform') or 'none'}` · workflows: `{len(tier_a.get('ci_workflow_pointers') or [])}` · wrappers: `{', '.join(tier_a.get('task_wrappers') or []) or 'none'}` |",
        f"| **Binaries (Detected / Missing / Heavy)** | detected: `{', '.join(scan_facts.get('detected_binaries') or []) or 'none'}` · missing: `{', '.join(scan_facts.get('missing_binaries') or []) or 'none'}` · heavy: `{', '.join(scan_facts.get('heavy_test_binaries') or []) or 'none'}` |",
        f"| **Inferred Commands** | lint: `{cmds.get('lint') or ''}` · test: `{cmds.get('test') or ''}` · build: `{cmds.get('build') or 'none'}` · e2e: `{cmds.get('e2e') or 'none'}` |",
        f"| **Pre-Existing AI Files & Collisions** | AI files: `{_compact_list(scan_facts.get('ai_files_detected') or [], 5)}` · skill collisions: `{_compact_list(scan_facts.get('skill_collisions') or [], 5)}` |",
        f"| **Workspace Hazards & Warnings** | blocking hazards: `{len(hazards)}` · local services: `{_compact_list(tier_a.get('local_services') or [], 5)}` · private registries: `{_compact_list(tier_a.get('private_registries') or [], 5)}` · Tier-C warnings: `{len(tier_a.get('tier_c_warnings') or [])}` |",
        f"| **Knowledge Sources** | `{_compact_list(scan_facts.get('knowledge_sources') or [], 6)}` |",
        "",
        "- **PO / Tech Lead Sanity Check:** Confirm whether any inferred stack, Git/CI structure, binary, or AI file above is wrong or missing before answering Block 1 and Block 2.",
    ]
    return "\n".join(lines) + "\n"


def render_blueprint_markdown(summary: dict[str, Any]) -> str:
    """Renders a structured Blueprint Summary into a single-screen Markdown sign-off readout."""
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

    lines = [
        f"# Factory Blueprint Summary (`{ident['slug']}`)",
        "",
        "## 1. Brownfield Discovery Sanity Check (Inferred from Repo)",
        f"- **Git & CI:** host `{bf['git_host']}` (`{bf['git_support_tier']}`) | base `{bf['base_branch']}` | CI `{bf['ci_platform']}` | workflows `{len(bf['ci_workflows'])}` | wrappers `{', '.join(bf['task_wrappers']) or 'none'}`",
        f"- **Repo Structure:** monorepo `{str(bf['monorepo_detected']).lower()}` (`{bf['monorepo_tool'] or 'single-repo'}`) | runtime pins `{bf['runtime_versions'] or {}}`",
        f"- **Binaries:** detected `{', '.join(bf['detected_binaries']) or 'none'}` | missing `{', '.join(bf['missing_binaries']) or 'none'}` | heavy `{', '.join(bf['heavy_test_binaries']) or 'none'}`",
        f"- **Pre-Existing AI & Hazards:** AI files `{', '.join(bf['ai_files_detected']) or 'none'}` | acknowledged hazards `{len(bf['acknowledged_workspace_hazards'])}` | local services `{', '.join(bf['local_services']) or 'none'}` | private registries `{', '.join(bf['private_registries']) or 'none'}`",
        "",
        "## 2. Identity, Scope, and Cloud Boundary",
        f"- **Pack:** `{ident['pack']}@{ident['pack_version']}` | **Mode:** `{ident['mode']}` | **Deploy:** `{ident['deploy_target']}` | **Autonomy:** `{ident['autonomy']}`",
        f"- **Hub Topology:** `existing_hub={str(ident['existing_hub']).lower()}` | **Harness Prefix:** `{ident['harness_config_prefix']}` | **Diversity:** `{ident['diversity_profile']}`",
        f"- **Default Harness:** `{summary['harnesses']['default']}` (Claude Model Garden: `{str(summary['harnesses']['claude_model_garden_enabled']).lower()}`)",
        f"- **Mission:** {ident['mission']}",
        f"- **Non-Goals:** {', '.join(ident['non_goals']) if ident['non_goals'] else '(none declared)'}",
        f"- **Approver (`confirmed_by`):** `{ident['confirmed_by']}`",
        "",
        f"## 3. Team Roster, Harnesses, and Per-Role Model Routing (`preset: {rm['preset']}`, `max_wip: {rm['max_wip']}`, `reviewer_replicas: {rm['reviewer_replicas']}`)",
        "| Role | Template | Harness | Model Tier / ID | Thinking |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for row in rm["enabled"]:
        lines.append(f"| `{row['role']}` | `{row['template']}` | `{row['harness']}` | `{row['model']}` | `{row['thinking_level']}` |")
    if rm["disabled"]:
        lines.append(f"- **Disabled Roles ({len(rm['disabled'])}):** {', '.join(f'`{d['role']}`' for d in rm['disabled'])}")

    lines.extend([
        "",
        "## 4. Cost Controls, Limits, Intake, and Schedules",
        f"- **Agent Limits:** `max_duration={lim['default_max_duration']}` | `max_turns={lim['default_max_turns']}` | `max_model_calls={lim['default_max_model_calls']}` | `auto_suspend_idle={str(lim['auto_suspend_idle']).lower()}`",
    ])
    if cl["shared_hub_limits_warning"]:
        lines.append(f"- **Shared-Hub Warning:** {cl['shared_hub_limits_warning']}")
    lines.append(f"- **Kaizen Schedule:** `enabled={str(kz.get('enabled', True)).lower()}` | `{kz.get('schedule_cron')}` ({kz.get('time_zone')}) -> `{kz.get('coordinator_agent')}`")
    if intake.get("enabled"):
        lines.append(f"- **External Delta Watcher:** `enabled=true` | provider `{intake.get('provider')}` | label `{intake.get('release_label')}` | cap `{intake.get('max_concurrent_issues')}` | cron `{intake.get('cadence_cron')}`")
    else:
        lines.append("- **External Delta Watcher:** `enabled=false` (manual trigger via Scion Hub Chat)")

    lines.extend([
        "",
        "## 5. Effective Skills",
        f"- **Project-Wide Pack Skills:** {', '.join(f'`{s}`' for s in sk['project_skills']) or '(none)'}",
        f"- **Overlay Skills:** {', '.join(f'`{s}`' for s in sk['overlay_skills']) or '(none)'}",
        f"- **Excluded Skills:** {', '.join(f'`{s}`' for s in sk['excluded_skills']) or '(none)'}",
    ])
    if sk["role_skills"]:
        lines.append(f"- **Role-Scoped Skills:** {' | '.join(f'`{r}`: {', '.join(sl)}' for r, sl in sk['role_skills'].items())}")

    lines.extend([
        "",
        "## 6. Commands, Toolchain, Backlog, and Planned Outputs",
        f"- **Commands:** lint `{cmds.get('lint', '')}` | test `{cmds.get('test', '')}` | build `{cmds.get('build') or 'none'}` | e2e `{cmds.get('e2e') or 'none'}`",
        f"- **Custom Dockerfile:** `{vt['toolchain'].get('dockerfile') or 'none (pack runtime image)'}` | **Verify Binaries:** `{vt['toolchain'].get('verify_binaries') or []}`",
        f"- **Backlog & Guardrails:** `wave_0` open={bl['wave_0_open']} | `wave_1` tasks={bl['wave_1_tasks']} | invariants={len(bl['invariants'])}",
        f"- **Files To Emit:** {', '.join(f'`{p}`' for p in summary['planned_outputs'])}",
        "",
        f"## 7. Scion Platform Defaults (Read-Only Transparency — {sd.get('hub_scope_note', 'applied automatically')})",
        f"- **Hub Experiments:** {', '.join(f'`{e}`' for e in (sd.get('hub_experiments') or []))}",
        f"- **Hub Governance & Telemetry:** IAM `{sd_gov.get('gcp_iam_check_mode', '')}` | identity `{sd_gov.get('default_gcp_identity_mode', '')}` | role `{sd_gov.get('default_agent_role', '')}` | `{sd_gov.get('telemetry', '')}`",
        f"- **Coordinator & Vertex Env:** `{sd_proj.get('coordinator_startup', '')}` | env `{sd_proj.get('vertex_env_injection', '')}`",
        f"- **Container & Intake RBAC:** `{sd_proj.get('container_isolation', '')}` | Delta Watcher RBAC: `{sd_proj.get('delta_watcher_rbac', '')}`",
        "",
        "## 8. Sign-Off Gate (Adjust Anything Before Emit)",
        "- Review the inferred brownfield facts (Section 1), planned factory choices (Sections 2-6), and Scion defaults applied automatically (Section 7).",
        "- You can adjust ANY field in Sections 1-6 (inferred commands/binaries, mission, roles, harnesses, per-role models or thinking levels, cost limits, skills, intake, or autonomy) before anything is written or deployed.",
        "- Reply with adjustments to regenerate this summary, or reply **approve** to proceed to `emit --dry-run` / `emit --pr`.",
    ])
    return "\n".join(lines) + "\n"
