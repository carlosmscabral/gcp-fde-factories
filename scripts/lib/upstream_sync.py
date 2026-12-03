"""Deterministic upstream pin drift planner and transactional two-phase applier (Issue #1).

Plans drift with semver downgrade protection (H6), verifies every shipped artifact payload in memory
before mutating disk (C1, M2, M3), preserves YAML comments (H7), and rolls back all modified files
if post-write validation fails.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
from typing import Any

from scripts.lib.compat_checks import check_cross_pack_compat_parity, check_upstream_pin_consistency
from scripts.lib.io_utils import atomic_write_bytes, load_yaml
from scripts.lib.lock_verifier import ALLOWED_LICENSES, SHA40_RE, SHA256_RE, verify_skills_lock
from scripts.lib.upstream_fetch import is_newer_scion_tag, parse_scion_version
from scripts.lib.upstream_patch import (
    patch_compat_text,
    patch_dockerfile_args,
    patch_notice_text,
    patch_pack_yaml_text,
    patch_skills_lock_text,
    patch_tf_scion_vars,
    patch_upstream_pin_yaml,
)
from scripts.lib.upstream_report import find_impacted_workarounds

BRT_TZ = dt.timezone(dt.timedelta(hours=-3))
SCION_URL_TAG_RE = re.compile(r"/releases/download/([^/]+)/")
VENDOR_ROOTS: dict[str, pathlib.Path] = {
    "scion-frontiers/agent-team": pathlib.Path("vendor/agent-team"),
    "google/agents-cli": pathlib.Path("vendor/agents-cli"),
}


def read_current_pins(repo_root: pathlib.Path) -> dict[str, dict[str, Any]]:
    """Reads all currently pinned upstream versions and commits from repository files."""
    compat = load_yaml(repo_root / "compat.yaml")
    lock_cfg = load_yaml(repo_root / "skills.lock")
    team_pin = load_yaml(repo_root / "vendor" / "agent-team" / "UPSTREAM_PIN.yaml")
    cli_pin = load_yaml(repo_root / "vendor" / "agents-cli" / "UPSTREAM_PIN.yaml")
    scion_cfg = compat.get("scion") or {}
    m_tag = SCION_URL_TAG_RE.search(str(scion_cfg.get("binary_url") or ""))
    scion_tag = m_tag.group(1) if m_tag else str((scion_cfg.get("tested") or ["unknown"])[0])
    repo_commits = {str(e["repository"]): str(e["commit"]) for e in reversed(lock_cfg.get("skills", []))}
    cxas_commit = str(((compat.get("toolchain") or {}).get("cxas_scrapi") or {}).get("skill_commit") or repo_commits.get("GoogleCloudPlatform/cxas-scrapi", ""))
    return {
        "scion": {"repository": "GoogleCloudPlatform/scion", "tag": scion_tag, "binary_url": str(scion_cfg.get("binary_url") or ""), "binary_sha256": str(scion_cfg.get("binary_sha256") or "")},
        "agent-team": {"repository": "scion-frontiers/agent-team", "commit": str(team_pin.get("commit") or (compat.get("agent_team") or {}).get("commit") or "")},
        "agents-cli": {"repository": "google/agents-cli", "tag": str(cli_pin.get("tag") or ""), "commit": str(cli_pin.get("commit") or repo_commits.get("google/agents-cli", ""))},
        "addyosmani": {"repository": "addyosmani/agent-skills", "commit": repo_commits.get("addyosmani/agent-skills", "")},
        "playwright-cli": {"repository": "microsoft/playwright-cli", "commit": repo_commits.get("microsoft/playwright-cli", "")},
        "cxas-scrapi": {"repository": "GoogleCloudPlatform/cxas-scrapi", "commit": cxas_commit},
    }


def plan_upstream_drift(repo_root: pathlib.Path, snapshot: dict[str, Any], *, fetch_errors: dict[str, str] | None = None) -> dict[str, Any]:
    """Compares local pins against an upstream snapshot, rejecting invalid SHAs and Scion downgrades (H6)."""
    current = read_current_pins(repo_root)
    items: list[dict[str, Any]] = []
    changed_components: list[str] = []

    for comp, target in snapshot.items():
        cur = current.get(comp) or {}
        if comp == "scion":
            cur_tag, new_tag = str(cur.get("tag") or ""), str(target.get("tag") or "").strip()
            new_sha = str(target.get("binary_sha256") or "").lower()
            if parse_scion_version(new_tag) is None or not SHA256_RE.match(new_sha):
                raise ValueError(f"Invalid scion snapshot target: tag='{new_tag}', sha256='{new_sha}'")
            # Prevent backport releases or stale snapshots from proposing downgrades (H6).
            changed = is_newer_scion_tag(new_tag, cur_tag) or (new_tag == cur_tag and new_sha != cur.get("binary_sha256"))
            cur_ref = f"{cur_tag} ({str(cur.get('binary_sha256', ''))[:12]})"
            new_ref = f"{new_tag} ({new_sha[:12]})"
            cmp_old, cmp_new = cur_tag, new_tag
        else:
            cur_ref, new_sha = str(cur.get("commit") or ""), str(target.get("commit") or "").lower()
            if not SHA40_RE.match(new_sha):
                raise ValueError(f"Component '{comp}' snapshot commit is not a 40-char lowercase SHA: '{new_sha}'")
            lic = str(target.get("license") or "")
            if lic and lic not in ALLOWED_LICENSES:
                raise ValueError(f"Component '{comp}' license '{lic}' violates allowed OSS set {sorted(ALLOWED_LICENSES)}.")
            changed = new_sha != cur_ref or (comp == "agents-cli" and str(target.get("tag") or "") != cur.get("tag"))
            new_ref = f"{target['tag']}@{new_sha[:12]}" if target.get("tag") else new_sha
            cmp_old, cmp_new = cur_ref, new_sha

        if changed:
            changed_components.append(comp)
        items.append({
            "component": comp,
            "repository": cur.get("repository") or str(target.get("repository") or ""),
            "current": cur_ref,
            "latest": new_ref,
            "current_compare_ref": cmp_old,
            "latest_compare_ref": cmp_new,
            "changed": changed,
        })

    return {
        "has_drift": bool(changed_components),
        "changed_components": changed_components,
        "components": items,
        "impacted_workarounds": find_impacted_workarounds(repo_root, changed_components),
        "fetch_errors": dict(fetch_errors or {}),
    }


def _stage_writes(repo_root: pathlib.Path, snapshot: dict[str, Any], changed: set[str], today_brt: str) -> tuple[list[tuple[pathlib.Path, bytes, str]], dict[str, str]]:
    """Computes all planned file mutations in memory and enforces full artifact parity before any write (C1, M2, M3)."""
    writes: list[tuple[pathlib.Path, bytes, str]] = []
    non_vendored_previews: dict[str, str] = {}
    filtered = {k: snapshot[k] for k in changed if k in snapshot}

    for cpath in [repo_root / "compat.yaml", *sorted((repo_root / "packs").glob("*/compat.yaml"))]:
        if cpath.is_file():
            orig = cpath.read_text(encoding="utf-8")
            patched = patch_compat_text(orig, filtered)
            if patched != orig:
                writes.append((cpath, patched.encode("utf-8"), cpath.relative_to(repo_root).as_posix()))

    if "scion" in changed:
        sc = snapshot["scion"]
        for rel, has_sha in (("deploy/02-factory-runtime/lite-vm/variables.tf", True), ("deploy/02-factory-runtime/ha-gke/variables.tf", False)):
            tf_path = repo_root / rel
            if tf_path.is_file():
                writes.append((tf_path, patch_tf_scion_vars(tf_path.read_text(encoding="utf-8"), str(sc["tag"]), str(sc["binary_sha256"]).lower(), has_sha=has_sha).encode("utf-8"), rel))
        contract_path = repo_root / "canaries" / "scion" / "cli_contract.json"
        if contract_path.is_file():
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
            contract["scion_version"] = str(sc["tag"])
            writes.append((contract_path, (json.dumps(contract, indent=2) + "\n").encode("utf-8"), "canaries/scion/cli_contract.json"))

    new_baselines: dict[str, int] | None = None
    if "agent-team" in changed:
        team_snap = snapshot["agent-team"]
        commit = str(team_snap["commit"]).lower()
        tpl_root = repo_root / "vendor" / "agent-team"
        expected_tpls = [p.relative_to(tpl_root).as_posix() for p in sorted((tpl_root / "templates").rglob("*.md"))] if (tpl_root / "templates").is_dir() else []
        fetched_tpls = {k.lstrip("/"): v for k, v in (team_snap.get("template_files") or {}).items()}
        missing_tpls = [rel for rel in expected_tpls if rel not in fetched_tpls]
        if missing_tpls:
            raise ValueError(f"Refusing label-only agent-team bump without re-vendored template_files ({len(missing_tpls)} missing, first: {missing_tpls[0]}).")
        for rel, text in sorted(fetched_tpls.items()):
            writes.append((tpl_root / rel, str(text).encode("utf-8"), f"vendor/agent-team/{rel}"))
        lock_baselines = (load_yaml(repo_root / "skills.lock").get("layer0_baseline_lines") or {})
        new_baselines = {}
        for role in lock_baselines:
            total = sum(len(str(fetched_tpls.get(f"templates/{role}/{fn}", "")).splitlines()) for fn in ("agents.md", "system-prompt.md"))
            if total > 0:
                new_baselines[str(role)] = total
        pin_path = tpl_root / "UPSTREAM_PIN.yaml"
        writes.append((pin_path, patch_upstream_pin_yaml(pin_path.read_text(encoding="utf-8"), commit).encode("utf-8"), "vendor/agent-team/UPSTREAM_PIN.yaml"))

    if "agents-cli" in changed:
        cli = snapshot["agents-cli"]
        cli_ver = str(cli.get("tag") or "").lstrip("v")
        if not cli_ver:
            raise ValueError("agents-cli snapshot requires a release tag (for example 'v1.17.0') to sync Dockerfile and pack.yaml.")
        pin_path = repo_root / "vendor" / "agents-cli" / "UPSTREAM_PIN.yaml"
        writes.append((pin_path, patch_upstream_pin_yaml(pin_path.read_text(encoding="utf-8"), str(cli["commit"]).lower(), str(cli["tag"])).encode("utf-8"), "vendor/agents-cli/UPSTREAM_PIN.yaml"))
        adk_df = repo_root / "packs" / "adk" / "Dockerfile"
        if adk_df.is_file():
            writes.append((adk_df, patch_dockerfile_args(adk_df.read_text(encoding="utf-8"), {"AGENTS_CLI_VERSION": cli_ver}).encode("utf-8"), "packs/adk/Dockerfile"))

    if "cxas-scrapi" in changed:
        cx = snapshot["cxas-scrapi"]
        tar_sha = str(cx.get("tarball_sha256") or "").lower()
        if not SHA256_RE.match(tar_sha):
            raise ValueError("Refusing cxas-scrapi bump without verified 64-char tarball_sha256 for packs/gecx/Dockerfile (C1).")
        gecx_df = repo_root / "packs" / "gecx" / "Dockerfile"
        if gecx_df.is_file():
            writes.append((gecx_df, patch_dockerfile_args(gecx_df.read_text(encoding="utf-8"), {"FOUNDRY_COMMIT": str(cx["commit"]).lower(), "FOUNDRY_TARBALL_SHA256": tar_sha}).encode("utf-8"), "packs/gecx/Dockerfile"))

    if changed & {"agent-team", "agents-cli", "cxas-scrapi"}:
        for pack_yaml in sorted((repo_root / "packs").glob("*/pack.yaml")):
            orig = pack_yaml.read_text(encoding="utf-8")
            patched = patch_pack_yaml_text(
                orig,
                agent_team_commit=str(snapshot["agent-team"]["commit"]).lower() if "agent-team" in changed else None,
                agents_cli_commit=str(snapshot["agents-cli"]["commit"]).lower() if "agents-cli" in changed else None,
                agents_cli_ver=str(snapshot["agents-cli"]["tag"]).lstrip("v") if "agents-cli" in changed else None,
                cxas_commit=str(snapshot["cxas-scrapi"]["commit"]).lower() if "cxas-scrapi" in changed else None,
            )
            if patched != orig:
                writes.append((pack_yaml, patched.encode("utf-8"), pack_yaml.relative_to(repo_root).as_posix()))

    notice_path = repo_root / "NOTICE"
    if notice_path.is_file():
        orig_notice = notice_path.read_text(encoding="utf-8")
        patched_notice = patch_notice_text(orig_notice, filtered)
        if patched_notice != orig_notice:
            writes.append((notice_path, patched_notice.encode("utf-8"), "NOTICE"))

    repo_updates = {str(snapshot[c].get("repository") or ""): snapshot[c] for c in changed if c != "scion" and c in snapshot}
    if repo_updates:
        lock_path = repo_root / "skills.lock"
        patched_lock = patch_skills_lock_text(lock_path.read_text(encoding="utf-8"), repo_updates, today_brt, new_baselines=new_baselines)
        writes.append((lock_path, patched_lock.encode("utf-8"), "skills.lock"))
        for repo_slug, upd in repo_updates.items():
            vendor_base = VENDOR_ROOTS.get(repo_slug)
            for rel_path, content in sorted((upd.get("skill_files") or {}).items()):
                clean = rel_path.lstrip("/")
                if vendor_base is not None and (repo_root / vendor_base / clean).is_file():
                    writes.append((repo_root / vendor_base / clean, str(content).encode("utf-8"), (vendor_base / clean).as_posix()))
                elif vendor_base is None:
                    excerpt = "\n".join(str(content).splitlines()[:25])
                    non_vendored_previews[f"{repo_slug}:{clean}"] = excerpt
    return writes, non_vendored_previews


def apply_upstream_snapshot(repo_root: pathlib.Path, snapshot: dict[str, Any], *, today_brt: str | None = None, fetch_errors: dict[str, str] | None = None) -> dict[str, Any]:
    """Stages all updates in memory, commits with rollback-on-failure, and enforces full pin parity (C1, M2)."""
    plan = plan_upstream_drift(repo_root, snapshot, fetch_errors=fetch_errors)
    if not plan["has_drift"]:
        return {**plan, "applied": False, "updated_files": [], "validation_errors": [], "non_vendored_skill_diffs": {}}

    changed = set(plan["changed_components"])
    date_str = today_brt or dt.datetime.now(BRT_TZ).strftime("%Y-%m-%d")
    writes, previews = _stage_writes(repo_root, snapshot, changed, date_str)
    originals = {path: (path.read_bytes() if path.exists() else None) for path, _, _ in writes}

    try:
        for path, payload, _ in writes:
            atomic_write_bytes(path, payload)
        val_errors = (
            verify_skills_lock(repo_root / "skills.lock", repo_root / "compat.yaml")
            + check_cross_pack_compat_parity(repo_root)
            + check_upstream_pin_consistency(repo_root)
        )
    except Exception:
        for path, orig_bytes in originals.items():
            atomic_write_bytes(path, orig_bytes) if orig_bytes is not None else (path.unlink() if path.exists() else None)
        raise

    if val_errors:
        for path, orig_bytes in originals.items():
            atomic_write_bytes(path, orig_bytes) if orig_bytes is not None else (path.unlink() if path.exists() else None)
        return {**plan, "applied": False, "updated_files": [], "validation_errors": val_errors, "non_vendored_skill_diffs": previews}

    return {
        **plan,
        "applied": True,
        "updated_files": sorted({rel for _, _, rel in writes}),
        "validation_errors": [],
        "non_vendored_skill_diffs": previews,
    }
