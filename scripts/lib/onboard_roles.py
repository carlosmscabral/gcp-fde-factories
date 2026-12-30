"""Evidence-based Factory Pack recommender and SEP role curator (Wave 2 lean/full presets).

Defaults to the lean 5-role roster (coordinator, developer, code-reviewer, security-auditor,
test-engineer) backed by Kim et al. (arXiv:2512.08296) to cap error amplification and token
tax, while offering explicit opt-in to the full scion-frontiers/agent-team (SEP) roster for
complex multi-stream projects with clear PO tradeoffs and Day-2 upgradeability.
"""
from __future__ import annotations

import pathlib
import re
from typing import Any

LEAN_CORE_ROLES: tuple[str, ...] = (
    "coordinator",
    "developer",
    "code-reviewer",
    "security-auditor",
    "test-engineer",
)

CORE_SEP_ROLES: tuple[str, ...] = (
    "coordinator",
    "eng-manager",
    "architect",
    "developer",
    "code-reviewer",
    "security-auditor",
    "kaizen-analyst",
)

FULL_ONLY_ROLES: tuple[tuple[str, str], ...] = (
    ("eng-manager", "Full agent-team preset: coordinates multi-stream worktrees and PR queues."),
    ("architect", "Full agent-team preset: produces design RFCs and architectural boundaries."),
    ("investigator", "Full agent-team preset: deep root-cause triage for Chunky and Large issues."),
    ("doc-writer", "Full agent-team preset: maintains repository docs and ADRs without drift."),
    ("researcher", "Full agent-team preset: bounded external research and Kaizen skill discovery."),
    ("release-notes", "Full agent-team preset: generates daily and release changelogs from merged PRs."),
)

PACK_DEPLOYER_ROLES: dict[str, str] = {
    "adk": "adk-deployer",
    "gecx": "gecx-deployer",
    "generic": "generic-deployer",
}

PACK_EVAL_ROLES: dict[str, str] = {
    "adk": "adk-eval-tester",
    "gecx": "gecx-eval-tester",
}

PACK_PREFIXES: dict[str, str] = {
    "adk": "adk",
    "gecx": "gecx",
    "generic": "sw",
}


ALL_OPTIONAL_ROLES: tuple[str, ...] = (
    "eng-manager",
    "architect",
    "kaizen-analyst",
    "investigator",
    "doc-writer",
    "researcher",
    "release-notes",
    "web-builder",
    "qa-tester",
)


def resolve_pack_deploy_target(pack: str, signal: str | None) -> str:
    """Resolves the canonical deploy_target for a pack and detected deployment signal (M2)."""
    clean_signal = str(signal or "none").strip() or "none"
    if pack == "gecx":
        return "ces"
    if pack == "adk":
        return "cloud-run" if clean_signal == "cloud-run" else "agent-engine"
    return clean_signal


def resolve_effective_roster(
    raw: dict[str, Any],
    pack: str = "",
    *,
    strict_kaizen: bool = False,
    cfg_label: str = "factory.yaml",
) -> tuple[list[str], list[str], bool]:
    """Computes effective normalized (enabled_roles, disabled_roles, legacy_kaizen_migrated) shared by Stage 03 and routing (M1)."""
    eff_pack = str(pack or raw.get("pack") or "generic")
    raw_roster = raw.get("roster") if isinstance(raw.get("roster"), dict) else {}
    preset = str(raw_roster.get("preset") or "lean")
    raw_kz = raw.get("kaizen") if isinstance(raw.get("kaizen"), dict) else {}
    kz_enabled = True if raw_kz.get("enabled") is None else bool(raw_kz.get("enabled"))

    enabled_roles = [
        normalize_overlay_role(str(r), eff_pack)
        for r in (raw_roster.get("enabled_roles") or [])
        if str(r or "").strip()
    ]
    raw_disabled_entries = list(raw_roster.get("disabled_roles") or [])
    kaizen_disabled_entries = [
        d
        for d in raw_disabled_entries
        if normalize_overlay_role(str(d["role"] if isinstance(d, dict) else d), eff_pack) == "kaizen-analyst"
    ]
    filtered_disabled_entries = raw_disabled_entries
    legacy_kaizen_migrated = False
    if kz_enabled and kaizen_disabled_entries:
        if all(is_legacy_lean_kaizen_disable(d, preset, eff_pack) for d in kaizen_disabled_entries):
            legacy_kaizen_migrated = True
            filtered_disabled_entries = [
                d for d in raw_disabled_entries if not is_legacy_lean_kaizen_disable(d, preset, eff_pack)
            ]
        elif strict_kaizen:
            raise ValueError(
                f"{cfg_label}: kaizen.enabled is true while 'kaizen-analyst' is in roster.disabled_roles. "
                "Remove 'kaizen-analyst' from roster.disabled_roles (recommended, zero idle cost) "
                "or explicitly set kaizen.enabled: false."
            )

    explicit_disabled = [
        normalize_overlay_role(str(d["role"] if isinstance(d, dict) else d), eff_pack)
        for d in filtered_disabled_entries
        if str(d["role"] if isinstance(d, dict) else d).strip()
    ]
    explicit_disabled_set = set(explicit_disabled)
    disabled_roles = sorted(explicit_disabled_set)
    # Under lean preset, disable optional SEP roles not in enabled_roles while keeping ephemeral kaizen-analyst active (P0-4, M1).
    if preset == "lean":
        lean_optional = set(ALL_OPTIONAL_ROLES) - ({"kaizen-analyst"} if kz_enabled else set())
        disabled_roles = sorted((lean_optional - set(enabled_roles)) | explicit_disabled_set)
    # Keep full preset symmetric with lean when the customer explicitly opts out via kaizen.enabled=false (L-3, M1).
    if not kz_enabled and "kaizen-analyst" not in enabled_roles:
        disabled_roles = sorted(set(disabled_roles) | {"kaizen-analyst"})
    return enabled_roles, disabled_roles, legacy_kaizen_migrated


def valid_roles_for_pack(pack: str) -> frozenset[str]:
    """Returns the canonical set of short template role names valid for a Factory Pack."""
    roles = (
        set(LEAN_CORE_ROLES)
        | set(CORE_SEP_ROLES)
        | {role for role, _ in FULL_ONLY_ROLES}
        | {"web-builder", "qa-tester"}
    )
    if pack in PACK_DEPLOYER_ROLES:
        roles.add(PACK_DEPLOYER_ROLES[pack])
    if pack in PACK_EVAL_ROLES:
        roles.add(PACK_EVAL_ROLES[pack])
    return frozenset(roles)


def normalize_overlay_role(raw_role: str, pack: str) -> str:
    """Normalizes a short role or pack-prefixed template name to its canonical short role."""
    clean = str(raw_role or "").strip()
    valid = valid_roles_for_pack(pack)
    if clean in valid:
        return clean
    prefix = PACK_PREFIXES.get(pack, pack)
    if prefix and clean.startswith(f"{prefix}-"):
        short = clean[len(prefix) + 1 :]
        if short in valid:
            return short
    return clean


LEGACY_LEAN_KAIZEN_REASON_PREFIX = "Deferred under lean preset"


def is_legacy_lean_kaizen_disable(entry: Any, preset: str, pack: str = "") -> bool:
    """Detects the auto-generated v0.9.0 lean disabled_roles entry for kaizen-analyst (H-4 migration)."""
    if preset != "lean" or not isinstance(entry, dict):
        return False
    role = str(entry.get("role") or "").strip()
    prefix = PACK_PREFIXES.get(pack, pack)
    if role != "kaizen-analyst" and (not prefix or role != f"{prefix}-kaizen-analyst"):
        return False
    reason = str(entry.get("reason") or "").strip()
    return reason.startswith(LEGACY_LEAN_KAIZEN_REASON_PREFIX)

_PACK_VERSION_RE = re.compile(r'^\s*pack_version\s*:\s*["\']?([0-9]+\.[0-9]+\.[0-9]+)["\']?\s*$', re.MULTILINE)


def default_pack_version(pack: str, repo_root: pathlib.Path | None = None) -> str:
    """Reads the current pack_version from root compat.yaml without requiring PyYAML (Q05-F3, INV-24).

    Fails closed when compat.yaml is unavailable or omits pack_version so stale hardcoded
    version literals never silently drift across releases.
    """
    parents = pathlib.Path(__file__).resolve().parents
    inferred_root = parents[2] if len(parents) > 2 else parents[-1]
    roots = [repo_root] if repo_root else [inferred_root]
    candidates: list[pathlib.Path] = [root / "compat.yaml" for root in roots]
    if repo_root is None:
        candidates.append(pathlib.Path("/opt/gcp-fde/compat.yaml"))
    pack_block_re = re.compile(
        rf"^\s{{2}}{re.escape(pack)}:\s*\n(?:\s{{4}}.*\n)*?\s{{4}}pack_version\s*:\s*[\"']?([0-9]+\.[0-9]+\.[0-9]+)[\"']?",
        re.MULTILINE,
    )
    for path in candidates:
        if path.is_file():
            raw = path.read_text(encoding="utf-8", errors="ignore")
            match = pack_block_re.search(raw) or _PACK_VERSION_RE.search(raw)
            if match:
                return match.group(1)
    raise FileNotFoundError(
        f"Cannot resolve pack_version for pack '{pack}': no compat.yaml with pack_version found in {candidates}."
    )

ROSTER_PRESET_TRADEOFFS: dict[str, str] = {
    "lean": (
        "Default lean roster (5 delivery roles: coordinator, developer, code-reviewer, security-auditor, "
        "test-engineer, plus ephemeral daily kaizen-analyst at zero idle cost): fastest Day-0 setup, "
        "lowest token burn, and ~4.4x error cap. Upgrade to 'full' on Day 2 anytime, or set kaizen.enabled: false to opt out."
    ),
    "full": (
        "Full scion-frontiers/agent-team SEP roster (adds eng-manager, architect, investigator, doc-writer, "
        "qa-tester, web-builder, researcher, release-notes): suited for complex multi-stream projects, "
        "needs more tuning time, and carries higher token cost."
    ),
}


def recommend_pack(scan_facts: dict[str, Any]) -> dict[str, str]:
    """Recommends adk, gecx, or generic based on detected manifests and stacks."""
    stacks = set(scan_facts.get("stacks") or [])
    if "adk" in stacks:
        return {
            "pack": "adk",
            "prefix": PACK_PREFIXES["adk"],
            "reason": "Detected Google ADK dependencies or agents-cli / Gemini Enterprise manifests.",
        }
    if "gecx" in stacks:
        return {
            "pack": "gecx",
            "prefix": PACK_PREFIXES["gecx"],
            "reason": "Detected CES / GECX app directory or cxas dependency.",
        }
    return {
        "pack": "generic",
        "prefix": PACK_PREFIXES["generic"],
        "reason": "No ADK or GECX manifests detected. Recommended generic software factory (sw-*).",
    }


def propose_roles(
    scan_facts: dict[str, Any],
    pack: str,
    deploy_target: str | None = None,
    mode: str = "sandbox-direct",
    track: str = "complete",
    max_concurrent_issues: int = 4,
    roster_preset: str = "lean",
    kaizen_enabled: bool = True,
) -> dict[str, Any]:
    """Proposes enabled and disabled roles for lean (5 delivery roles + ephemeral Kaizen) or full presets."""
    preset = roster_preset if roster_preset in ("lean", "full") else "lean"
    frontend = list(scan_facts.get("frontend_frameworks") or [])
    heavy_tests = list(scan_facts.get("heavy_test_binaries") or [])
    deploy_signals = list(scan_facts.get("deploy_signals") or [])
    effective_deploy = deploy_target or str(
        scan_facts.get("suggested_deploy_target") or ("none" if pack == "generic" else "cloud-run")
    )
    commands = scan_facts.get("commands") or {}

    enabled: list[dict[str, str]] = []
    disabled: list[dict[str, str]] = []

    deployer_role = PACK_DEPLOYER_ROLES.get(pack)
    eval_role = PACK_EVAL_ROLES.get(pack)

    if preset == "lean":
        for role in LEAN_CORE_ROLES:
            enabled.append({"role": role, "reason": "Lean 5-role backbone (coordinator, developer, review, security, test)."})
        # Keep ephemeral daily kaizen-analyst enabled by default in lean so daily-kaizen never targets a missing template (P0-4).
        if kaizen_enabled:
            enabled.append({
                "role": "kaizen-analyst",
                "reason": "Ephemeral scheduled daily Kaizen/FinOps analyst (zero idle cost, disable via kaizen.enabled=false).",
            })
        else:
            disabled.append({
                "role": "kaizen-analyst",
                "reason": "Daily Kaizen schedule explicitly disabled (kaizen.enabled=false).",
            })
        # Only attach cloud deployer/eval roles in lean mode when sandbox-direct actually deploys a cloud target.
        if deployer_role:
            if mode == "ci-only":
                disabled.append({"role": deployer_role, "reason": "Execution mode is ci-only so CI owns deployments."})
            elif pack == "generic" and effective_deploy == "none":
                disabled.append({"role": deployer_role, "reason": "No cloud deployment target configured (deploy_target=none)."})
            else:
                detail = ", ".join(deploy_signals) if deploy_signals else effective_deploy
                enabled.append({"role": deployer_role, "reason": f"Sandbox deployment role for target ({detail})."})
        if eval_role:
            if mode == "ci-only":
                disabled.append({"role": eval_role, "reason": "Execution mode is ci-only so CI runs live evaluations."})
            else:
                enabled.append({"role": eval_role, "reason": f"Live Sandbox evaluation specialist for pack '{pack}'."})
        for role, _ in FULL_ONLY_ROLES:
            disabled.append({
                "role": role,
                "reason": "Deferred under lean preset (enable via roster.preset: full when project complexity warrants).",
            })
        for opt_role in ("web-builder", "qa-tester"):
            disabled.append({
                "role": opt_role,
                "reason": "Deferred under lean preset (developer and test-engineer cover UI/QA until preset: full).",
            })
    else:
        for role in CORE_SEP_ROLES:
            if role == "kaizen-analyst" and not kaizen_enabled:
                disabled.append({
                    "role": "kaizen-analyst",
                    "reason": "Daily Kaizen schedule explicitly disabled (kaizen.enabled=false).",
                })
                continue
            enabled.append({"role": role, "reason": "Core scion-frontiers/agent-team (SEP) and FDE governance backbone."})
        if frontend:
            enabled.append({"role": "web-builder", "reason": f"Detected frontend stack ({', '.join(frontend)})."})
        else:
            disabled.append({"role": "web-builder", "reason": "No frontend UI framework detected in repository."})
        if pack == "generic" or track == "complete" or heavy_tests or commands.get("e2e"):
            enabled.append({"role": "test-engineer", "reason": "Automated unit, integration, or E2E test engineering."})
        else:
            disabled.append({"role": "test-engineer", "reason": "Omitted without E2E test suite."})
        if effective_deploy != "none" or frontend or heavy_tests:
            enabled.append({"role": "qa-tester", "reason": f"Live verification enabled for deploy_target={effective_deploy}."})
        else:
            disabled.append({"role": "qa-tester", "reason": "Library or CLI target without deployed service or UI (deploy_target=none)."})
        if deployer_role:
            if mode == "ci-only":
                disabled.append({"role": deployer_role, "reason": "Execution mode is ci-only so CI pipelines own deployments."})
            elif pack == "generic" and effective_deploy == "none":
                disabled.append({"role": deployer_role, "reason": "No cloud deployment target configured (deploy_target=none)."})
            else:
                detail = ", ".join(deploy_signals) if deploy_signals else effective_deploy
                enabled.append({"role": deployer_role, "reason": f"Sandbox deployment role for target ({detail})."})
        if eval_role:
            if mode == "ci-only":
                disabled.append({"role": eval_role, "reason": "Execution mode is ci-only so CI runs live evaluations."})
            else:
                enabled.append({"role": eval_role, "reason": f"Live Sandbox evaluation specialist for pack '{pack}'."})
        for role, complete_reason in (
            ("investigator", "Root-cause investigation for Chunky and Large SEP issues."),
            ("doc-writer", "Maintains repository docs and ADRs without drift."),
            ("researcher", "Bounded external research and Kaizen Option A skill discovery."),
            ("release-notes", "Generates daily and release changelogs from merged PRs."),
        ):
            enabled.append({"role": role, "reason": complete_reason})

    reviewer_replicas = 2 if max_concurrent_issues >= 4 else 1
    sizing_note = (
        f"intake.max_concurrent_issues={max_concurrent_issues} >= 4: configure reviewer_replicas=2 so code review stays ahead of developers."
        if max_concurrent_issues >= 4
        else f"intake.max_concurrent_issues={max_concurrent_issues}: 1 code-reviewer replica is sufficient."
    )
    return {
        "pack": pack,
        "pack_prefix": PACK_PREFIXES.get(pack, pack),
        "preset": preset,
        "preset_tradeoff": ROSTER_PRESET_TRADEOFFS[preset],
        "enabled_roles": enabled,
        "disabled_roles": disabled,
        "reviewer_replicas": reviewer_replicas,
        "sizing_note": sizing_note,
    }
