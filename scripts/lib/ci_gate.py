"""Proportional GitHub Actions CI gate resolver, managed workflow markers, and L1 workflow renderer.

Resolves git_flow.ci_gate across onboarding emit, Blueprint Summary, validator, prereqs,
doctor, and Stage 03 parser from one single source of truth so all five surfaces stay aligned.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import tomllib
from typing import Any

import yaml

from scripts.lib.io_utils import (
    assert_no_symlink_escape,
    normalize_relative_subdir,
    validate_safe_relative_path,
)
from scripts.lib.onboard_roles import PACK_PREFIXES

VALID_CI_GATES: tuple[str, ...] = ("auto", "l1-only", "verdict-gate", "none")
# Retained as an empty set for import compatibility; all packs now allow light-first l1-only, opt-in verdict-gate, or none (ADR-005).
STRICT_VERDICT_PACKS: frozenset[str] = frozenset()
MANAGED_WORKFLOW_PREFIX = "# gcp-fde-managed-workflow:"
MANAGED_HEADER_RE = re.compile(
    r"^# gcp-fde-managed-workflow:\s*(?P<pack>[a-z0-9-]+)/(?P<gate>l1-only|verdict-gate|pr-hygiene|sdd-gate)\s+sha256:(?P<sha>[0-9a-f]{64})\s*$"
)
PR_HYGIENE_CHECK_NAME = "require-linked-issue"
SDD_GATE_CHECK_NAME = "require-mini-spec"
# Body-text PR hygiene checks are excluded from Kaizen CI pass-rate rollups so a passing body check never masks missing build CI.
HYGIENE_CHECK_NAMES: frozenset[str] = frozenset({PR_HYGIENE_CHECK_NAME, "pr-hygiene", SDD_GATE_CHECK_NAME})
# Non-CI-gate managed workflows never count as unmanaged build CI when resolving git_flow.ci_gate=auto.
NON_CI_GATE_KINDS: frozenset[str] = frozenset({"pr-hygiene", "sdd-gate"})
NON_CI_GATE_PATHS: frozenset[str] = frozenset({
    ".github/workflows/factory-pr-hygiene.yml",
    ".github/workflows/factory-sdd-gate.yml",
})
ACTIONS_CHECKOUT_REF = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
ACTIONS_SETUP_NODE_REF = "actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1"
ACTIONS_SETUP_PYTHON_REF = "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"
ACTIONS_EXPRESSION_RE = re.compile(r"\$\{\{")

# Canonical GitHub Actions job check names per pack and gate kind for Day-2 ruleset delta guidance (M3).
GATE_CHECK_NAMES: dict[tuple[str, str], tuple[str, ...]] = {
    ("generic", "l1-only"): ("l1-ci",),
    ("generic", "verdict-gate"): ("l1-ci", "verify-verdict"),
    ("generic", "legacy-verdict-gate"): ("l1-offline-gate", "verify-verdict"),
    ("adk", "l1-only"): ("l1-ci",),
    ("adk", "verdict-gate"): ("l1-ci", "l2-adk-eval"),
    ("adk", "legacy-verdict-gate"): ("verify-adk-verdict-and-ge-export",),
    ("gecx", "l1-only"): ("l1-ci",),
    ("gecx", "verdict-gate"): ("l1-ci", "l2-ces-eval"),
    ("gecx", "legacy-verdict-gate"): ("verify-pr-verdict",),
}

# Frozen CRLF-normalized SHA-256 digests of historical pre-marker verdict-gate scaffolds (R2-H2).
# Allows Day-2 re-onboarding to upgrade or supersede unmodified legacy factory gates safely (INV-12).
LEGACY_MANAGED_WORKFLOW_SHA256S: dict[str, frozenset[str]] = {
    ".github/workflows/generic-verdict-gate.yml": frozenset({
        "0fa5101329eeec64a909777fafb42eb8439cbc6ceb0e391a3b848b2343e7e808",
        "a8c415620368fef46d25d24a509d2e18948f45c4f5ac2d28ae8b5861152af572",
        "1cd51f503e73a5d11ba5bdaa2d6743705b24614c4aa129da70e88374927c1916",
        "6b20e6fba92e229acbc4447c9c2e057e462f3726234c98132d8a56e6634afb81",
        "0d0368aacfea06f5b88807630c4c3aa8b5dd7fae1214539731d2c9210fc84d53",
        "c0058aa4863cd9442bb53f685e51d52ac068b734804d7289c5ca273e61b44d19",
        "a8933538be3d2146233055f60f514fb33b5dbb16fb005e93f3c34ba9629a5e31",
    }),
    ".github/workflows/gecx-verdict-gate.yml": frozenset({
        "df5a727d8c44f4c62e6c5fcf8b3dabed8bf7a92fe0d24266c62859a5cafc126b",
        "ab42a44799a90309074da3ec8e87290180d2e8ad212023ae318feadebdedc8b4",
        "fbaa3a268c043a59014f29fb42405a6181096150c7045f73ac1373cb41aafb30",
        "98e202dc67301b0a9736c21bb60eeedfac772eaeb0f409cc4f3c1d271e305281",
        "838c2bb6bed03d80d26763843d9c335f21f7691bf0b4c09f2873e584369d6112",
        "7a6a145b4ab40f36254b0db5050cb261774b470f4f3891afa8abd969770902c9",
        "5b7963b32cc1d28ea7f04b8cf68d859e90c1ad1f6a738fae0e9fa75fb6d0b8ea",
        "83623b2a9c3591922845fdfa8481a687573a69e59e8a017213109aad77b962ba",
        "c0cc612e6e08084422dc2e0d46be8558986f4974cbd9d1a816f8fcf146db3efa",
    }),
    ".github/workflows/adk-verdict-gate.yml": frozenset({
        "effa5c8287635073f9f2189fa76b62312d167c6a48e97037a0668860dbd2b6c6",
        "fc0a910bd61b9b11d3f33551036f9a7cdb9f30af787b81ce32eaf9df99925992",
        "198f40081892b64e74786f59ed66664830a3625e99311a6766182b5b7b497a67",
        "bdc53acf663d4bad723951a5637f265ca24a560e78e7b7c9c3aa4c64a60f1f70",
        "49bb31309975f601da5388cbc9410d4155e1fdf2e39dee99f7c0f5107e80f46e",
        "13af56845e1283711aae9a76229a3a8b6359412ad7f9e029b48c8fc2d3dc0e4e",
        "6b7045c7910b21a58f8566e5cc91e4b8beef6d627e2d162fdb86ebd07f65b7f9",
        "5bb617e2dbb91971cbfaffba211f0fe4f4fae7c2a2c6dc87817a7de0e60bb65c",
        "6cc566f3ff8b22dc667fb41efa3a02f1495be60b65ee3c73ab0ecef7657a125b",
        "787f30f3336482145c968438fbd2ac1b09d7457dc3814dfa31926c3d72a334fa",
        "e96dc343c8e03e855ab067a26f55760f3c46cf93ccab8971f068428b35e5e303",
        "0ce6905283ddd22a09cb5ed3cd9bc96ea4d720bd48906ff73d3b80ba3b1829f6",
        "f787a29bec3ed7c1f67dd5c5dbcf036f2b461dbefa57dd062f5d897a79ec2235",
        "9cd1184a5190e7d24d715caddcae6aea4861ca1e4f2c431c5f1fc33b9c612f78",
        "73885ae09f3d8db7bfacb94d97581103110bb3a6af6eda0476b7f68b2b2c5a35",
    }),
}
LEGACY_WORKFLOW_PACKS: dict[str, str] = {
    ".github/workflows/generic-verdict-gate.yml": "generic",
    ".github/workflows/gecx-verdict-gate.yml": "gecx",
    ".github/workflows/adk-verdict-gate.yml": "adk",
}


def wrap_managed_workflow(pack: str, gate_kind: str, body: bytes | str) -> bytes:
    """Prepends a deterministic managed header and SHA-256 hash over the workflow body.

    The emitter uses this marker on Day-2 re-runs to distinguish unmodified factory workflows
    from human-authored or human-edited CI files (INV-12).
    """
    if gate_kind not in ("l1-only", "verdict-gate", "pr-hygiene", "sdd-gate"):
        raise ValueError(f"Unsupported managed workflow gate_kind '{gate_kind}'.")
    raw_text = body.decode("utf-8") if isinstance(body, bytes) else str(body)
    lines = raw_text.splitlines(keepends=True)
    if lines and MANAGED_HEADER_RE.match(lines[0].rstrip("\r\n")):
        raw_text = "".join(lines[1:])
    body_bytes = raw_text.encode("utf-8")
    # Normalize CRLF before hashing so digests stay stable across Git autocrlf checkouts.
    digest = hashlib.sha256(body_bytes.replace(b"\r\n", b"\n")).hexdigest()
    header = f"{MANAGED_WORKFLOW_PREFIX} {pack}/{gate_kind} sha256:{digest}\n".encode("utf-8")
    return header + body_bytes


def inspect_managed_workflow(
    path: pathlib.Path,
    *,
    listed_workflows: set[str] | None = None,
    rel_path: str = "",
) -> dict[str, Any]:
    """Inspects a workflow file to verify whether it is an unmodified factory-managed workflow.

    Recognizes both modern SHA-256 marker workflows and unmodified legacy pre-marker scaffolds
    whose CRLF-normalized SHA-256 matches LEGACY_MANAGED_WORKFLOW_SHA256S (R2-H2).
    """
    result: dict[str, Any] = {
        "exists": False,
        "has_marker": False,
        "is_legacy": False,
        "is_legacy_modified": False,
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
    first_line = (raw[:nl_idx] if nl_idx != -1 else raw).decode("utf-8", errors="ignore").rstrip("\r")
    match = MANAGED_HEADER_RE.match(first_line)
    if match and nl_idx != -1:
        body = raw[nl_idx + 1 :]
        expected_sha = match.group("sha")
        # Normalize CRLF before hashing to match the legacy scaffold digest path on Windows checkouts.
        actual_sha = hashlib.sha256(body.replace(b"\r\n", b"\n")).hexdigest()
        result["has_marker"] = True
        result["pack"] = match.group("pack")
        result["gate_kind"] = match.group("gate")
        result["unmodified"] = actual_sha == expected_sha
        result["is_managed"] = bool(result["unmodified"])
        return result

    legacy_digests = LEGACY_MANAGED_WORKFLOW_SHA256S.get(rel_path)
    if legacy_digests is not None:
        norm_sha = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        if norm_sha in legacy_digests:
            result["is_legacy"] = True
            result["unmodified"] = True
            result["is_managed"] = True
            result["pack"] = LEGACY_WORKFLOW_PACKS[rel_path]
            result["gate_kind"] = "verdict-gate"
        else:
            result["is_legacy_modified"] = True
            result["pack"] = LEGACY_WORKFLOW_PACKS[rel_path]
            result["gate_kind"] = "verdict-gate"
    return result


def workflow_rel_path_for_gate(
    pack: str,
    gate_kind: str,
    *,
    cfg: dict[str, Any] | None = None,
) -> str:
    """Returns the canonical GitHub Actions workflow path for a pack, gate kind, and monorepo prefix (R2-L5)."""
    clean_pack = (pack or "generic").strip().lower() or "generic"
    if gate_kind == "l1-only":
        mono = cfg.get("monorepo") if isinstance(cfg, dict) and isinstance(cfg.get("monorepo"), dict) else {}
        if mono.get("enabled"):
            prefix = str(mono.get("agent_prefix") or "").strip().lower()
            if prefix:
                return f".github/workflows/{clean_pack}-{prefix}-l1-ci.yml"
        return f".github/workflows/{clean_pack}-l1-ci.yml"
    if gate_kind == "verdict-gate":
        return f".github/workflows/{clean_pack}-verdict-gate.yml"
    return ""


def validate_ci_gate_and_commands(profile: dict[str, Any]) -> list[str]:
    """Validates git_flow.ci_gate values across all packs and blocks GitHub Actions expression injection.

    Every pack (generic, adk, gecx) permits auto, l1-only, verdict-gate, and none so teams can start
    with lightweight zero-WIF L1 checks on early spikes and opt into CI-executed L2 evals when ready (ADR-005).
    All commands.* entries still reject ${{ }} expressions fail-closed.
    """
    errors: list[str] = []
    gf = profile.get("git_flow") if isinstance(profile.get("git_flow"), dict) else {}
    raw_gate = str(gf.get("ci_gate") or "auto").strip().lower()
    if raw_gate not in VALID_CI_GATES:
        errors.append(
            f"git_flow.ci_gate '{raw_gate}' is invalid. Expected one of: {', '.join(VALID_CI_GATES)}."
        )

    cmds = profile.get("commands") if isinstance(profile.get("commands"), dict) else {}
    for cmd_key in ("install", "build", "lint", "test", "e2e", "teardown"):
        val = str(cmds.get(cmd_key) or "")
        if val and ACTIONS_EXPRESSION_RE.search(val):
            errors.append(
                f"commands.{cmd_key} contains forbidden GitHub Actions expression syntax '${{{{'."
            )
    return errors


def _scan_existing_workflows(
    repo: pathlib.Path | None,
    listed_workflows: set[str],
) -> tuple[list[str], list[dict[str, Any]], list[str]]:
    """Classifies .github/workflows/*.y*ml files into unmanaged, unmodified managed, and modified legacy lists."""
    if repo is None or not repo.is_dir():
        return [], [], []
    wf_dir = repo / ".github" / "workflows"
    if not wf_dir.is_dir() or wf_dir.is_symlink():
        return [], [], []
    unmanaged: list[str] = []
    managed: list[dict[str, Any]] = []
    modified_legacy: list[str] = []
    for path in sorted(wf_dir.glob("*.y*ml")):
        if path.suffix not in (".yml", ".yaml"):
            continue
        rel = path.relative_to(repo).as_posix()
        info = inspect_managed_workflow(path, listed_workflows=listed_workflows, rel_path=rel)
        if info["is_managed"]:
            managed.append({**info, "rel_path": rel})
        elif (
            (info.get("has_marker") and info.get("gate_kind") in NON_CI_GATE_KINDS)
            or rel in NON_CI_GATE_PATHS
        ):
            # Exclude PR-hygiene and SDD-gate workflows from unmanaged CI gates so editing one never flips ci_gate=auto to none.
            continue
        else:
            unmanaged.append(rel)
            if info.get("is_legacy_modified"):
                modified_legacy.append(rel)
    return unmanaged, managed, modified_legacy


def _owned_managed_workflow_paths(pack: str, cfg: dict[str, Any], target_wf: str) -> set[str]:
    """Returns workflow paths owned by this factory so monorepo siblings never supersede each other (R2-L5)."""
    owned: set[str] = {f".github/workflows/{pack}-verdict-gate.yml"}
    if target_wf:
        owned.add(target_wf)
    l1_path = workflow_rel_path_for_gate(pack, "l1-only", cfg=cfg)
    if l1_path:
        owned.add(l1_path)
    return owned


def resolve_effective_ci_gate(
    repo: pathlib.Path | None,
    cfg: dict[str, Any],
    *,
    known_listed_workflows: set[str] | None = None,
) -> dict[str, Any]:
    """Resolves the effective CI gate, target workflow path, and Day-2 replacement plan.

    Returns a dictionary containing:
    - requested: raw git_flow.ci_gate ('auto' | 'l1-only' | 'verdict-gate' | 'none')
    - resolved_gate: effective gate ('verdict-gate' | 'verdict-gate-manual' | 'l1-only' | 'none')
    - emit_workflow: True when emit should write target_workflow
    - target_workflow: repo-relative path to write, or ''
    - reason: concise human explanation for Blueprint Summary and prereqs
    - requires_wif_and_vars: True when resolved_gate is 'verdict-gate' or 'verdict-gate-manual'
    - inv07_manual_wiring_required: True when brownfield gecx/adk lacks a verdict-gate workflow (R2-M2)
    - manual_verdict_gate_source: scaffold path for manual INV-07 wiring when applicable
    - downgraded_with_deploy_target: True when generic auto chose l1-only despite cloud deploy_target
    - preserved_unmanaged_target: target workflow path left untouched because a human owns it
    - modified_legacy_workflows: human-modified pre-marker verdict-gate workflows needing manual migration
    - superseded_managed_workflows: unmodified managed workflows to remove manually via git rm
    - unmanaged_workflows: brownfield human workflows detected under .github/workflows/
    """
    pack = str(cfg.get("pack") or "generic").strip().lower()
    git_tier = str(cfg.get("git_support_tier") or "native_github").strip().lower()
    gf = cfg.get("git_flow") if isinstance(cfg.get("git_flow"), dict) else {}
    ci_plat = str(gf.get("ci_platform") or "none").strip().lower()
    requested = str(gf.get("ci_gate") or "auto").strip().lower()

    listed = set(known_listed_workflows or set())
    for item in gf.get("workflows") or []:
        s = str(item or "").strip()
        if s:
            listed.add(s)

    unmanaged, managed, modified_legacy = _scan_existing_workflows(repo, listed)
    has_unmanaged = bool(unmanaged)

    if git_tier != "native_github" or ci_plat not in ("", "none", "github-actions"):
        return {
            "requested": requested,
            "resolved_gate": "none",
            "emit_workflow": False,
            "target_workflow": "",
            "reason": f"Skipped GitHub Actions gate (git_support_tier={git_tier}, ci_platform={ci_plat}).",
            "requires_wif_and_vars": False,
            "inv07_manual_wiring_required": False,
            "manual_verdict_gate_source": "",
            "downgraded_with_deploy_target": False,
            "preserved_unmanaged_target": "",
            "modified_legacy_workflows": modified_legacy,
            "superseded_managed_workflows": [],
            "required_check_delta": {"remove": [], "add": []},
            "unmanaged_workflows": unmanaged,
        }

    downgraded_with_deploy_target = False
    inv07_manual_wiring_required = False
    manual_verdict_gate_source = ""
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
        reason = "Explicitly configured for native-toolchain L1 CI via git_flow.ci_gate=l1-only."
    else:
        # Auto mode preserves unmanaged brownfield workflows untouched (INV-12) and defaults all packs
        # to lightweight zero-WIF l1-only CI; teams opt into verdict-gate explicitly when ready for CI L2 evals (ADR-005).
        if has_unmanaged:
            resolved_gate = "none"
            reason = (
                f"Preserved {len(unmanaged)} existing unmanaged workflow(s) in .github/workflows/ (INV-12). "
                "Set git_flow.ci_gate explicitly ('l1-only' or 'verdict-gate') to opt into a factory-managed workflow."
            )
        else:
            resolved_gate = "l1-only"
            reason = (
                f"Pack '{pack}' defaults to lightweight zero-WIF l1-only CI (no cloud WIF or mandatory eval gate on spikes). "
                "Set git_flow.ci_gate='verdict-gate' explicitly to opt into CI-executed Sandbox L2 evals and Janitor teardown."
            )

    target_wf = workflow_rel_path_for_gate(pack, resolved_gate, cfg=cfg)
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

    owned_paths = _owned_managed_workflow_paths(pack, cfg, target_wf)
    superseded: list[dict[str, str]] = []
    old_checks: list[str] = []
    for m_item in managed:
        m_rel = str(m_item["rel_path"])
        if m_rel != target_wf and m_rel in owned_paths:
            superseded.append({
                "path": m_rel,
                "gate_kind": str(m_item["gate_kind"]),
                "command": f"git rm {m_rel}",
            })
            old_key = (
                str(m_item.get("pack") or pack),
                "legacy-verdict-gate" if m_item.get("is_legacy") else str(m_item["gate_kind"]),
            )
            old_checks.extend(GATE_CHECK_NAMES.get(old_key, ()))
        elif m_rel == target_wf and m_item.get("is_legacy"):
            old_checks.extend(GATE_CHECK_NAMES.get((pack, "legacy-verdict-gate"), ()))

    new_checks = list(GATE_CHECK_NAMES.get((pack, resolved_gate), ()))
    remove_checks = sorted(set(old_checks) - set(new_checks)) if old_checks else []
    add_checks = sorted(set(new_checks) - set(old_checks)) if old_checks else []

    return {
        "requested": requested,
        "resolved_gate": resolved_gate,
        "emit_workflow": emit_workflow,
        "target_workflow": target_wf,
        "reason": reason,
        "requires_wif_and_vars": resolved_gate in ("verdict-gate", "verdict-gate-manual"),
        "inv07_manual_wiring_required": inv07_manual_wiring_required,
        "manual_verdict_gate_source": manual_verdict_gate_source,
        "downgraded_with_deploy_target": downgraded_with_deploy_target,
        "preserved_unmanaged_target": preserved_unmanaged_target,
        "modified_legacy_workflows": modified_legacy,
        "superseded_managed_workflows": superseded,
        "required_check_delta": {"remove": remove_checks, "add": add_checks},
        "unmanaged_workflows": unmanaged,
    }


def _infer_uv_sync_flags(pyproject_path: pathlib.Path, *, frozen: bool) -> str | None:
    """Inspects pyproject.toml via tomllib so uv sync never fails on missing [dependency-groups].dev (R3-1)."""
    try:
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return "--frozen" if frozen else ""
    if "project" not in data and isinstance(data.get("tool"), dict) and "poetry" in data["tool"]:
        return None
    flags = ["--frozen"] if frozen else []
    dep_groups = data.get("dependency-groups") if isinstance(data.get("dependency-groups"), dict) else {}
    opt_deps = (data.get("project") or {}).get("optional-dependencies") if isinstance(data.get("project"), dict) else {}
    if "dev" in dep_groups:
        flags.extend(["--group", "dev"])
    elif isinstance(opt_deps, dict) and "dev" in opt_deps:
        flags.extend(["--extra", "dev"])
    return " ".join(flags)


def _detect_l1_toolchain(
    cfg: dict[str, Any],
    repo_dir: pathlib.Path | None,
    subdir: str,
) -> tuple[bool, bool, str]:
    """Detects Node/Python setup needs and an optional default dependency install command for L1 CI."""
    cmds = cfg.get("commands") if isinstance(cfg.get("commands"), dict) else {}
    combined_cmds = " ".join(
        str(cmds.get(k) or "") for k in ("install", "lint", "test", "build")
    ).lower()
    det_bins = {str(b).strip().lower() for b in (cfg.get("detected_binaries") or []) if str(b).strip()}
    work_root = (repo_dir / subdir) if (repo_dir and subdir) else repo_dir

    has_pkg_json = bool(work_root and (work_root / "package.json").is_file())
    has_pkg_lock = bool(work_root and (work_root / "package-lock.json").is_file())
    has_yarn_lock = bool(work_root and (work_root / "yarn.lock").is_file())
    has_pnpm_lock = bool(work_root and (work_root / "pnpm-lock.yaml").is_file())
    has_uv_lock = bool(work_root and (work_root / "uv.lock").is_file())
    has_pyproject_toml = bool(work_root and (work_root / "pyproject.toml").is_file())
    has_req_dev = bool(work_root and (work_root / "requirements-dev.txt").is_file())
    has_req_txt = bool(work_root and (work_root / "requirements.txt").is_file())
    has_pyproject = has_pyproject_toml or has_req_dev or has_req_txt

    needs_node = (
        has_pkg_json
        or any(tok in det_bins for tok in ("node", "npm", "npx", "pnpm", "yarn"))
        or any(tok in combined_cmds for tok in ("npm ", "npx ", "node ", "pnpm ", "yarn ", "vitest", "jest"))
    )
    needs_python = (
        has_pyproject
        or str(cfg.get("pack") or "").strip().lower() == "adk"
        or any(tok in det_bins for tok in ("python", "python3", "pytest", "uv", "ruff"))
        or any(tok in combined_cmds for tok in ("pytest", "python", "ruff", "uv "))
    )

    explicit_install = str(cmds.get("install") or "").strip()
    if explicit_install:
        return needs_node, needs_python, explicit_install
    if has_pkg_lock:
        return needs_node, needs_python, "npm ci"
    if has_pnpm_lock:
        return needs_node, needs_python, "pnpm install --frozen-lockfile"
    if has_yarn_lock:
        return needs_node, needs_python, "yarn install --frozen-lockfile"
    if has_pkg_json:
        return needs_node, needs_python, "npm install"
    # Infer Python dependency install so ADK l1-only and Python repos never fail with missing pytest (N7, R3-1).
    if has_uv_lock and work_root is not None:
        uv_flags = _infer_uv_sync_flags(work_root / "pyproject.toml", frozen=True) if has_pyproject_toml else "--frozen"
        if uv_flags is not None:
            sync_cmd = f"uv sync {uv_flags}".strip()
            return needs_node, needs_python, f"command -v uv >/dev/null 2>&1 || python3 -I -m pip install --quiet uv; {sync_cmd}"
        return needs_node, needs_python, "python3 -I -m pip install --quiet pytest"
    if has_pyproject_toml and work_root is not None:
        uv_flags = _infer_uv_sync_flags(work_root / "pyproject.toml", frozen=False)
        if uv_flags is not None:
            sync_cmd = f"uv sync {uv_flags}".strip()
            return needs_node, needs_python, f"command -v uv >/dev/null 2>&1 || python3 -I -m pip install --quiet uv; {sync_cmd}"
        return needs_node, needs_python, "python3 -I -m pip install --quiet pytest"
    if has_req_dev:
        return needs_node, needs_python, "python3 -I -m pip install --quiet -r requirements-dev.txt pytest"
    if has_req_txt:
        return needs_node, needs_python, "python3 -I -m pip install --quiet -r requirements.txt pytest"
    if needs_python:
        return needs_node, needs_python, "python3 -I -m pip install --quiet pytest"
    return needs_node, needs_python, ""


def render_generic_l1_ci_workflow(
    cfg: dict[str, Any],
    *,
    repo_dir: pathlib.Path | None = None,
) -> bytes:
    """Renders a hardened, zero-WIF GitHub Actions L1 workflow with real-toolchain dependency installation.

    Passes repository commands exclusively through step env variables and serializes YAML
    via yaml.safe_dump so special YAML characters and Actions expressions cannot inject code.
    """
    errs = validate_ci_gate_and_commands(cfg)
    cmd_errs = [e for e in errs if e.startswith("commands.")]
    if cmd_errs:
        raise ValueError("Cannot render l1-ci workflow: " + " | ".join(cmd_errs))

    pack = str(cfg.get("pack") or "generic").strip().lower() or "generic"
    cmds = cfg.get("commands") if isinstance(cfg.get("commands"), dict) else {}
    mono = cfg.get("monorepo") if isinstance(cfg.get("monorepo"), dict) else {}
    raw_subdir = str(mono.get("subdir") or "") if mono.get("enabled") else ""
    subdir_err = validate_safe_relative_path(raw_subdir, "monorepo.subdir") if raw_subdir else None
    if subdir_err:
        raise ValueError(subdir_err)
    subdir = normalize_relative_subdir(raw_subdir)
    slug = str(cfg.get("slug") or f"{pack}-factory").strip()
    needs_node, needs_python, install_cmd = _detect_l1_toolchain(cfg, repo_dir, subdir)

    steps: list[dict[str, Any]] = [
        {
            "name": "Checkout PR head (no persisted git credentials)",
            "uses": ACTIONS_CHECKOUT_REF,
            "with": {"persist-credentials": False},
        }
    ]
    if needs_node:
        node_step: dict[str, Any] = {
            "name": "Setup Node.js runtime",
            "uses": ACTIONS_SETUP_NODE_REF,
            "with": {"node-version": "22"},
        }
        if repo_dir is not None:
            work_root = (repo_dir / subdir) if subdir else repo_dir
            if (work_root / "package-lock.json").is_file():
                # Skip npm cache when subdir uses leading '~' or @actions/glob extglob tokens ('+(' or '@(').
                unsafe_cache_path = bool(subdir) and (subdir.startswith("~") or bool(re.search(r"[+@]\(", subdir)))
                if not unsafe_cache_path:
                    node_step["with"]["cache"] = "npm"
                    if subdir:
                        node_step["with"]["cache-dependency-path"] = f"{subdir}/package-lock.json"
        steps.append(node_step)
    if needs_python or pack == "gecx":
        steps.append({
            "name": "Setup Python runtime",
            "uses": ACTIONS_SETUP_PYTHON_REF,
            "with": {"python-version": "3.12"},
        })
    if pack == "gecx":
        steps.append({
            "name": "Run zero-WIF JSON and symlink hygiene checks",
            "run": (
                "python3 -I - <<'PY'\n"
                "import json, pathlib, sys\n"
                "root = pathlib.Path.cwd().resolve()\n"
                "for rel in ('gecx-config.json', 'environment.sandbox.json'):\n"
                "    p = root / rel\n"
                "    if p.exists():\n"
                "        if p.is_symlink() or not p.resolve().is_relative_to(root):\n"
                "            sys.exit(f'Unsafe symlink path: {rel}')\n"
                "        json.loads(p.read_text(encoding='utf-8'))\n"
                "for folder in ('evals', '.factory'):\n"
                "    base = root / folder\n"
                "    if not base.is_dir():\n"
                "        continue\n"
                "    for item in base.rglob('*'):\n"
                "        if item.is_symlink():\n"
                "            sys.exit(f'Symlink rejected under {folder}/: {item.relative_to(root)}')\n"
                "        if item.is_file() and item.suffix == '.json':\n"
                "            json.loads(item.read_text(encoding='utf-8'))\n"
                "PY"
            ),
        })
    if pack == "adk":
        steps.append({
            "name": "Verify non-root Dockerfile contract (if Dockerfile exists)",
            "run": (
                "if [[ -f Dockerfile ]]; then\n"
                "  python3 -I - Dockerfile <<'PY'\n"
                "import pathlib, sys\n"
                "lines = [ln.strip() for ln in pathlib.Path(sys.argv[1]).read_text(encoding='utf-8').splitlines() if ln.strip() and not ln.strip().startswith('#')]\n"
                "stages = []\n"
                "for ln in lines:\n"
                "    if ln.upper().startswith('FROM '):\n"
                "        stages.append([ln])\n"
                "    elif stages:\n"
                "        stages[-1].append(ln)\n"
                "if not stages:\n"
                "    sys.exit('Dockerfile missing FROM instruction.')\n"
                "final = stages[-1]\n"
                "users = [ln.split(None, 1)[1].strip() for ln in final if ln.upper().startswith('USER ') and len(ln.split(None, 1)) > 1]\n"
                "if not users or '$' in users[-1] or users[-1].split(':', 1)[0].strip().lower() in ('root', '0', ''):\n"
                "    sys.exit(f'Final Dockerfile stage must declare a literal non-root USER, got {users[-1:]!r}.')\n"
                "if not any(ln.upper().startswith(('CMD ', 'CMD[', 'ENTRYPOINT ', 'ENTRYPOINT[')) for ln in final):\n"
                "    sys.exit('Final Dockerfile stage missing CMD or ENTRYPOINT instruction.')\n"
                "PY\n"
                "fi"
            ),
        })
    if install_cmd:
        steps.append({
            "name": "Install dependencies",
            "env": {"CMD_INSTALL": install_cmd},
            "run": 'bash -euo pipefail -c "$CMD_INSTALL"\nif [[ -d .venv/bin ]]; then echo "$PWD/.venv/bin" >> "$GITHUB_PATH"; fi',
        })
    for label, cmd_key, env_var in (
        ("Run lint command", "lint", "CMD_LINT"),
        ("Run test command", "test", "CMD_TEST"),
        ("Run build command", "build", "CMD_BUILD"),
    ):
        cmd_val = str(cmds.get(cmd_key) or "").strip()
        if not cmd_val:
            continue
        if pack == "gecx" and re.search(r"\bcxas\b", cmd_val):
            run_script = (
                'if command -v cxas >/dev/null 2>&1; then\n'
                f'  bash -euo pipefail -c "${env_var}"\n'
                'else\n'
                '  echo "::notice::cxas CLI is not installed on stock ubuntu-latest; skipping cxas command in l1-only mode (opt into git_flow.ci_gate=verdict-gate for containerized cxas lint and optional CES evals)."\n'
                'fi'
            )
        elif pack == "adk" and cmd_key == "test" and "pytest" in cmd_val:
            run_script = (
                'if [[ -d tests ]] && [[ -n "$(find tests -type f -name \'test_*.py\' -print -quit 2>/dev/null || true)" ]]; then\n'
                f'  bash -euo pipefail -c "${env_var}"\n'
                'else\n'
                '  echo "::notice::No tests/**/test_*.py files found yet (early spike). Add unit tests as the agent stabilizes."\n'
                'fi'
            )
        else:
            run_script = f'bash -euo pipefail -c "${env_var}"'
        steps.append({
            "name": label,
            "env": {env_var: cmd_val},
            "run": run_script,
        })

    mono_prefix = str(mono.get("agent_prefix") or "").strip().lower() if mono.get("enabled") else ""
    job: dict[str, Any] = {
        **({"name": f"l1-ci ({mono_prefix})"} if mono_prefix else {}),
        "runs-on": "ubuntu-latest",
        "permissions": {"contents": "read"},
    }
    if subdir:
        job["defaults"] = {"run": {"working-directory": subdir}}
    job["steps"] = steps

    git_flow = cfg.get("git_flow") if isinstance(cfg.get("git_flow"), dict) else {}
    base_branch = str(git_flow.get("base_branch") or "main").strip() or "main"
    conc_scope = mono_prefix or slug
    workflow_doc: dict[str, Any] = {
        "name": f"Factory L1 CI ({slug})",
        "on": {
            "pull_request": {
                "branches": [base_branch],
                "types": ["opened", "synchronize", "reopened"],
            }
        },
        "concurrency": {
            "group": f"${{{{ github.workflow }}}}-{conc_scope}-${{{{ github.event.pull_request.number || github.ref }}}}",
            "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
        },
        "permissions": {"contents": "read"},
        "jobs": {"l1-ci": job},
    }
    safe_branch_comment = json.dumps(base_branch)
    preamble = (
        "# Lightweight Level 1 PR workflow (zero cloud WIF or Sandbox variables required).\n"
        "# Commands execute via step env variables to prevent GitHub Actions expression injection.\n"
        f"# NOTE: pull_request runs target branches: [{safe_branch_comment}] only. If a ruleset requires l1-ci on other base branches, add them here.\n"
    )
    body = preamble + yaml.safe_dump(workflow_doc, sort_keys=False, width=120)
    return wrap_managed_workflow(pack, "l1-only", body)


__all__ = [
    "ACTIONS_CHECKOUT_REF",
    "ACTIONS_SETUP_NODE_REF",
    "ACTIONS_SETUP_PYTHON_REF",
    "GATE_CHECK_NAMES",
    "HYGIENE_CHECK_NAMES",
    "LEGACY_MANAGED_WORKFLOW_SHA256S",
    "LEGACY_WORKFLOW_PACKS",
    "MANAGED_HEADER_RE",
    "MANAGED_WORKFLOW_PREFIX",
    "NON_CI_GATE_KINDS",
    "NON_CI_GATE_PATHS",
    "PACK_PREFIXES",
    "PR_HYGIENE_CHECK_NAME",
    "SDD_GATE_CHECK_NAME",
    "STRICT_VERDICT_PACKS",
    "VALID_CI_GATES",
    "inspect_managed_workflow",
    "render_generic_l1_ci_workflow",
    "resolve_effective_ci_gate",
    "validate_ci_gate_and_commands",
    "workflow_rel_path_for_gate",
    "wrap_managed_workflow",
]
