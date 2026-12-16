"""Proportional GitHub Actions CI gate resolver, managed workflow markers, and L1 workflow renderer.

Resolves git_flow.ci_gate across onboarding emit, Blueprint Summary, validator, prereqs,
doctor, and Stage 03 parser from one single source of truth so all five surfaces stay aligned.
"""
from __future__ import annotations

import hashlib
import pathlib
import re
from typing import Any

import yaml

from scripts.lib.io_utils import assert_no_symlink_escape
from scripts.lib.onboard_roles import PACK_PREFIXES, normalize_overlay_role

VALID_CI_GATES: tuple[str, ...] = ("auto", "l1-only", "verdict-gate", "none")
STRICT_VERDICT_PACKS: frozenset[str] = frozenset({"gecx", "adk"})
MANAGED_WORKFLOW_PREFIX = "# gcp-fde-managed-workflow:"
MANAGED_HEADER_RE = re.compile(
    r"^# gcp-fde-managed-workflow:\s*(?P<pack>[a-z0-9-]+)/(?P<gate>l1-only|verdict-gate)\s+sha256:(?P<sha>[0-9a-f]{64})\s*$"
)
ACTIONS_CHECKOUT_REF = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
ACTIONS_EXPRESSION_RE = re.compile(r"\$\{\{")


def wrap_managed_workflow(pack: str, gate_kind: str, body: bytes | str) -> bytes:
    """Prepends a deterministic managed header and SHA-256 hash over the workflow body.

    The emitter uses this marker on Day-2 re-runs to distinguish unmodified factory workflows
    from human-authored or human-edited CI files (INV-12).
    """
    if gate_kind not in ("l1-only", "verdict-gate"):
        raise ValueError(f"Unsupported managed workflow gate_kind '{gate_kind}'.")
    raw_text = body.decode("utf-8") if isinstance(body, bytes) else str(body)
    lines = raw_text.splitlines(keepends=True)
    if lines and MANAGED_HEADER_RE.match(lines[0].rstrip("\r\n")):
        raw_text = "".join(lines[1:])
    body_bytes = raw_text.encode("utf-8")
    digest = hashlib.sha256(body_bytes).hexdigest()
    header = f"{MANAGED_WORKFLOW_PREFIX} {pack}/{gate_kind} sha256:{digest}\n".encode("utf-8")
    return header + body_bytes


def inspect_managed_workflow(
    path: pathlib.Path,
    *,
    listed_workflows: set[str] | None = None,
    rel_path: str = "",
) -> dict[str, Any]:
    """Inspects a workflow file to verify whether it is an unmodified factory-managed workflow.

    A file counts as factory-managed only when it carries a valid marker whose SHA-256 hash
    matches the exact body below line 1, and when listed_workflows is supplied, its repo-relative
    path appears in git_flow.workflows.
    """
    result: dict[str, Any] = {
        "exists": False,
        "has_marker": False,
        "unmodified": False,
        "listed": True if listed_workflows is None else (rel_path in listed_workflows),
        "is_managed": False,
        "pack": "",
        "gate_kind": "",
    }
    if not path.is_file() or path.is_symlink():
        return result
    result["exists"] = True
    try:
        raw = path.read_bytes()
    except OSError:
        return result
    nl_idx = raw.find(b"\n")
    if nl_idx == -1:
        return result
    first_line = raw[:nl_idx].decode("utf-8", errors="ignore").rstrip("\r")
    match = MANAGED_HEADER_RE.match(first_line)
    if not match:
        return result
    body = raw[nl_idx + 1 :]
    expected_sha = match.group("sha")
    actual_sha = hashlib.sha256(body).hexdigest()
    result["has_marker"] = True
    result["pack"] = match.group("pack")
    result["gate_kind"] = match.group("gate")
    result["unmodified"] = actual_sha == expected_sha
    result["is_managed"] = bool(result["unmodified"] and result["listed"])
    return result


def workflow_rel_path_for_gate(pack: str, gate_kind: str) -> str:
    """Returns the canonical GitHub Actions workflow path for a pack and gate kind."""
    if gate_kind == "l1-only":
        return ".github/workflows/generic-l1-ci.yml"
    if gate_kind == "verdict-gate":
        return f".github/workflows/{pack}-verdict-gate.yml"
    return ""


def _disabled_role_set(cfg: dict[str, Any], pack: str) -> set[str]:
    """Collects normalized disabled role names from roster.disabled_roles."""
    roster = cfg.get("roster") if isinstance(cfg.get("roster"), dict) else {}
    out: set[str] = set()
    for entry in roster.get("disabled_roles") or []:
        raw = str(entry["role"] if isinstance(entry, dict) else entry).strip()
        if raw:
            out.add(normalize_overlay_role(raw, pack))
    return out


def validate_ci_gate_and_commands(profile: dict[str, Any]) -> list[str]:
    """Enforces pack-conditional ci_gate security rules and blocks GitHub Actions expression injection.

    Both Shift-Left validate and Stage 03 apply call this helper so GECX and ADK cannot weaken
    INV-07 to l1-only or none on native GitHub repositories, and commands.* cannot inject ${{ }}.
    """
    errors: list[str] = []
    pack = str(profile.get("pack") or "").strip().lower()
    git_tier = str(profile.get("git_support_tier") or "native_github").strip().lower()
    gf = profile.get("git_flow") if isinstance(profile.get("git_flow"), dict) else {}
    raw_gate = str(gf.get("ci_gate") or "auto").strip().lower()
    if raw_gate not in VALID_CI_GATES:
        errors.append(
            f"git_flow.ci_gate '{raw_gate}' is invalid. Expected one of: {', '.join(VALID_CI_GATES)}."
        )
    elif pack in STRICT_VERDICT_PACKS and git_tier == "native_github" and raw_gate in ("l1-only", "none"):
        errors.append(
            f"Pack '{pack}' with git_support_tier='native_github' requires git_flow.ci_gate='verdict-gate' or 'auto'. "
            f"Cannot weaken INV-07 security posture to '{raw_gate}' (applies to both sandbox-direct and ci-only)."
        )

    cmds = profile.get("commands") if isinstance(profile.get("commands"), dict) else {}
    for cmd_key in ("build", "lint", "test", "e2e", "teardown"):
        val = str(cmds.get(cmd_key) or "")
        if val and ACTIONS_EXPRESSION_RE.search(val):
            errors.append(
                f"commands.{cmd_key} contains forbidden GitHub Actions expression syntax '${{{{'."
            )
    return errors


def _scan_existing_workflows(
    repo: pathlib.Path | None,
    listed_workflows: set[str],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Classifies existing .github/workflows/*.y*ml files into unmanaged and unmodified managed lists."""
    if repo is None or not repo.is_dir():
        return [], []
    wf_dir = repo / ".github" / "workflows"
    if not wf_dir.is_dir() or wf_dir.is_symlink():
        return [], []
    unmanaged: list[str] = []
    managed: list[dict[str, Any]] = []
    for path in sorted(wf_dir.glob("*.y*ml")):
        if path.suffix not in (".yml", ".yaml"):
            continue
        rel = path.relative_to(repo).as_posix()
        info = inspect_managed_workflow(path, listed_workflows=listed_workflows, rel_path=rel)
        if info["is_managed"]:
            managed.append({**info, "rel_path": rel})
        else:
            unmanaged.append(rel)
    return unmanaged, managed


def resolve_effective_ci_gate(
    repo: pathlib.Path | None,
    cfg: dict[str, Any],
    *,
    known_listed_workflows: set[str] | None = None,
) -> dict[str, Any]:
    """Resolves the effective CI gate, target workflow path, and Day-2 replacement plan.

    Returns a dictionary containing:
    - requested: raw git_flow.ci_gate ('auto' | 'l1-only' | 'verdict-gate' | 'none')
    - resolved_gate: effective gate ('verdict-gate' | 'l1-only' | 'none')
    - emit_workflow: True when emit should write target_workflow
    - target_workflow: repo-relative path to write, or ''
    - reason: concise human explanation for Blueprint Summary and prereqs
    - requires_wif_and_vars: True only when resolved_gate == 'verdict-gate'
    - downgraded_with_deploy_target: True when generic auto chose l1-only despite cloud deploy_target
    - preserved_unmanaged_target: target workflow path left untouched because a human owns it
    - superseded_managed_workflows: unmodified managed workflows to remove manually via git rm
    - unmanaged_workflows: brownfield human workflows detected under .github/workflows/
    """
    pack = str(cfg.get("pack") or "generic").strip().lower()
    git_tier = str(cfg.get("git_support_tier") or "native_github").strip().lower()
    gf = cfg.get("git_flow") if isinstance(cfg.get("git_flow"), dict) else {}
    ci_plat = str(gf.get("ci_platform") or "none").strip().lower()
    requested = str(gf.get("ci_gate") or "auto").strip().lower()
    deploy_target = str(cfg.get("deploy_target") or "none").strip().lower()
    cmds = cfg.get("commands") if isinstance(cfg.get("commands"), dict) else {}
    has_e2e = bool(str(cmds.get("e2e") or "").strip())
    disabled_roles = _disabled_role_set(cfg, pack)
    test_engineer_enabled = "test-engineer" not in disabled_roles

    listed = set(known_listed_workflows or set())
    for item in gf.get("workflows") or []:
        s = str(item or "").strip()
        if s:
            listed.add(s)

    unmanaged, managed = _scan_existing_workflows(repo, listed)
    has_unmanaged = bool(unmanaged)

    if git_tier != "native_github" or ci_plat not in ("", "none", "github-actions"):
        return {
            "requested": requested,
            "resolved_gate": "none",
            "emit_workflow": False,
            "target_workflow": "",
            "reason": f"Skipped GitHub Actions gate (git_support_tier={git_tier}, ci_platform={ci_plat}).",
            "requires_wif_and_vars": False,
            "downgraded_with_deploy_target": False,
            "preserved_unmanaged_target": "",
            "superseded_managed_workflows": [],
            "unmanaged_workflows": unmanaged,
        }

    downgraded_with_deploy_target = False
    resolved_gate = "none"
    reason = ""

    if requested == "none":
        resolved_gate = "none"
        reason = "Explicitly disabled via git_flow.ci_gate=none."
    elif requested == "verdict-gate":
        resolved_gate = "verdict-gate"
        reason = "Explicitly enabled via git_flow.ci_gate=verdict-gate."
    elif requested == "l1-only":
        resolved_gate = "l1-only"
        reason = "Explicitly configured for fast lint/test/build checks via git_flow.ci_gate=l1-only."
    else:
        # Auto mode preserves unmanaged brownfield workflows when inspecting a repo on disk (INV-12).
        if has_unmanaged:
            resolved_gate = "none"
            reason = (
                f"Preserved {len(unmanaged)} existing unmanaged workflow(s) in .github/workflows/ (INV-12). "
                "Set git_flow.ci_gate explicitly to opt into a factory-managed workflow."
            )
        elif pack in STRICT_VERDICT_PACKS:
            resolved_gate = "verdict-gate"
            reason = f"Pack '{pack}' enforces anti-forgery Verdict Gate on native GitHub repositories (INV-07)."
        else:
            has_cloud_deploy = deploy_target not in ("", "none")
            if test_engineer_enabled and (has_e2e or has_cloud_deploy):
                resolved_gate = "verdict-gate"
                reason = (
                    f"Pack 'generic' resolved to verdict-gate because test-engineer is enabled "
                    f"and deploy_target={deploy_target or 'none'} / commands.e2e is active."
                )
            else:
                resolved_gate = "l1-only"
                if has_cloud_deploy and not test_engineer_enabled:
                    downgraded_with_deploy_target = True
                    reason = (
                        f"Resolved to l1-only despite deploy_target='{deploy_target}' because 'test-engineer' "
                        "is disabled (no Verdict producer). Confirm l1-only or enable test-engineer / set "
                        "git_flow.ci_gate: verdict-gate."
                    )
                else:
                    reason = (
                        "Resolved to l1-only because deploy_target='none' and commands.e2e is empty "
                        "(zero cloud WIF variables needed)."
                    )

    target_wf = workflow_rel_path_for_gate(pack, resolved_gate)
    emit_workflow = bool(target_wf)
    preserved_unmanaged_target = ""

    if emit_workflow and repo is not None and repo.is_dir():
        target_path = assert_no_symlink_escape(repo, repo / target_wf)
        if target_path.exists():
            info = inspect_managed_workflow(target_path, listed_workflows=listed, rel_path=target_wf)
            if not info["is_managed"]:
                emit_workflow = False
                preserved_unmanaged_target = target_wf
                reason = (
                    f"Preserved existing unmanaged or human-edited '{target_wf}' untouched (INV-12). "
                    "Remove or migrate it manually if you want factory-managed updates."
                )

    superseded: list[dict[str, str]] = []
    for m_item in managed:
        m_rel = str(m_item["rel_path"])
        if m_rel != target_wf:
            superseded.append({
                "path": m_rel,
                "gate_kind": str(m_item["gate_kind"]),
                "command": f"git rm {m_rel}",
            })

    return {
        "requested": requested,
        "resolved_gate": resolved_gate,
        "emit_workflow": emit_workflow,
        "target_workflow": target_wf,
        "reason": reason,
        "requires_wif_and_vars": resolved_gate == "verdict-gate",
        "downgraded_with_deploy_target": downgraded_with_deploy_target,
        "preserved_unmanaged_target": preserved_unmanaged_target,
        "superseded_managed_workflows": superseded,
        "unmanaged_workflows": unmanaged,
    }


def render_generic_l1_ci_workflow(cfg: dict[str, Any]) -> bytes:
    """Renders a hardened, zero-WIF GitHub Actions L1 workflow for packs/generic.

    Passes repository commands exclusively through step env variables and serializes YAML
    via yaml.safe_dump so special YAML characters and Actions expressions cannot inject code.
    """
    errs = validate_ci_gate_and_commands(cfg)
    cmd_errs = [e for e in errs if e.startswith("commands.")]
    if cmd_errs:
        raise ValueError("Cannot render generic-l1-ci.yml: " + " | ".join(cmd_errs))

    cmds = cfg.get("commands") if isinstance(cfg.get("commands"), dict) else {}
    mono = cfg.get("monorepo") if isinstance(cfg.get("monorepo"), dict) else {}
    subdir = str(mono.get("subdir") or "").strip() if mono.get("enabled") else ""
    slug = str(cfg.get("slug") or "generic-factory").strip()

    steps: list[dict[str, Any]] = [
        {
            "name": "Checkout PR head (no persisted git credentials)",
            "uses": ACTIONS_CHECKOUT_REF,
            "with": {"persist-credentials": False},
        }
    ]
    for label, cmd_key, env_var in (
        ("Run lint command", "lint", "CMD_LINT"),
        ("Run test command", "test", "CMD_TEST"),
        ("Run build command", "build", "CMD_BUILD"),
    ):
        cmd_val = str(cmds.get(cmd_key) or "").strip()
        if not cmd_val:
            continue
        steps.append({
            "name": label,
            "env": {env_var: cmd_val},
            "run": f'bash -euo pipefail -c "${env_var}"',
        })

    job: dict[str, Any] = {
        "runs-on": "ubuntu-latest",
        "permissions": {"contents": "read"},
    }
    if subdir:
        job["defaults"] = {"run": {"working-directory": subdir}}
    job["steps"] = steps

    workflow_doc: dict[str, Any] = {
        "name": f"Factory L1 CI ({slug})",
        "on": {
            "pull_request": {
                "types": ["opened", "synchronize", "reopened"],
            }
        },
        "permissions": {"contents": "read"},
        "jobs": {"l1-ci": job},
    }
    preamble = (
        "# Lightweight Level 1 PR workflow (zero cloud WIF or Sandbox variables required).\n"
        "# Commands execute via step env variables to prevent GitHub Actions expression injection.\n"
    )
    body = preamble + yaml.safe_dump(workflow_doc, sort_keys=False, width=120)
    return wrap_managed_workflow("generic", "l1-only", body)


__all__ = [
    "ACTIONS_CHECKOUT_REF",
    "MANAGED_HEADER_RE",
    "MANAGED_WORKFLOW_PREFIX",
    "PACK_PREFIXES",
    "STRICT_VERDICT_PACKS",
    "VALID_CI_GATES",
    "inspect_managed_workflow",
    "render_generic_l1_ci_workflow",
    "resolve_effective_ci_gate",
    "validate_ci_gate_and_commands",
    "workflow_rel_path_for_gate",
    "wrap_managed_workflow",
]
