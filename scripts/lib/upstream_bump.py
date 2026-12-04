"""Lean upstream pin drift checker and transactional bumper for `fde-factory bump` (W1-7).

Detects drift across pinned upstream dependencies, prevents Scion semver downgrades (H6),
patches the single root compat.yaml plus lock/Dockerfile/Terraform/NOTICE sites in place
while preserving comments, and rolls back disk mutations if parity validation fails.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import pathlib
import re
import sys
import traceback
from typing import Any

from scripts.lib.compat_checks import check_cross_pack_compat_parity, check_upstream_pin_consistency
from scripts.lib.io_utils import atomic_write_bytes, load_json, load_yaml
from scripts.lib.lock_verifier import ALLOWED_LICENSES, SHA40_RE, SHA256_RE, verify_skills_lock
from scripts.lib.upstream_fetch import COMPONENT_REPOS, fetch_live_snapshot, is_newer_scion_tag, parse_scion_version

BRT_TZ = dt.timezone(dt.timedelta(hours=-3))
SCION_URL_TAG_RE = re.compile(r"/releases/download/([^/]+)/")
TF_SCION_VER_RE = re.compile(r'(variable\s+"scion_version"\s*\{[^}]*?default\s*=\s*")([^"]+)(")', re.DOTALL)
TF_SCION_SHA_RE = re.compile(r'(variable\s+"scion_binary_sha256"\s*\{[^}]*?default\s*=\s*")([^"]+)(")', re.DOTALL)
VENDOR_ROOTS: dict[str, pathlib.Path] = {
    "scion-frontiers/agent-team": pathlib.Path("vendor/agent-team"),
    "google/agents-cli": pathlib.Path("vendor/agents-cli"),
}
WORKAROUND_PACKAGE_MAP: dict[str, tuple[str, ...]] = {
    "scion": ("scion",),
    "agent-team": ("agent-team", "scion-frontiers/agent-team"),
    "agents-cli": ("agents-cli", "google/agents-cli"),
    "cxas-scrapi": ("cxas-scrapi", "GoogleCloudPlatform/cxas-scrapi"),
    "addyosmani": ("addyosmani", "addyosmani/agent-skills"),
    "playwright-cli": ("playwright-cli", "microsoft/playwright-cli"),
}


def _sub_required(pattern: str, repl: Any, text: str, label: str, *, count: int = 1) -> str:
    """Replaces expected anchored matches or raises ValueError to prevent silent drift."""
    updated, hits = re.subn(pattern, repl, text, count=count, flags=re.MULTILINE)
    if hits == 0 or (count > 0 and hits != count):
        raise ValueError(f"Could not surgically patch {label} (matched {hits} times).")
    return updated


def find_impacted_workarounds(repo_root: pathlib.Path, changed_components: list[str]) -> list[dict[str, str]]:
    """Returns WORKAROUNDS.yaml entries whose exact package prefix matches a changed component."""
    wk_path = repo_root / "WORKAROUNDS.yaml"
    if not wk_path.is_file() or not changed_components:
        return []
    raw = load_yaml(wk_path) or {}
    pkgs = {pkg.lower() for comp in changed_components for pkg in WORKAROUND_PACKAGE_MAP.get(comp, (comp,))}
    impacted: list[dict[str, str]] = []
    for entry in raw.get("workarounds") or []:
        if not isinstance(entry, dict):
            continue
        comp_val = str(entry.get("component") or "").strip()
        base_pkg = re.split(r"==|>=|<=|~=|!=|@|\s", comp_val.lower(), maxsplit=1)[0]
        if base_pkg in pkgs:
            impacted.append({
                "id": str(entry.get("id") or ""),
                "component": comp_val,
                "removal_test": str(entry.get("removal_test") or ""),
            })
    return impacted


def read_current_pins(repo_root: pathlib.Path) -> dict[str, dict[str, Any]]:
    """Reads all currently pinned upstream versions and commits from root compat.yaml and lock files."""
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
        "scion": {
            "repository": "GoogleCloudPlatform/scion",
            "tag": scion_tag,
            "binary_url": str(scion_cfg.get("binary_url") or ""),
            "binary_sha256": str(scion_cfg.get("binary_sha256") or ""),
        },
        "agent-team": {"repository": "scion-frontiers/agent-team", "commit": str(team_pin.get("commit") or (compat.get("agent_team") or {}).get("commit") or "")},
        "agents-cli": {"repository": "google/agents-cli", "tag": str(cli_pin.get("tag") or ""), "commit": str(cli_pin.get("commit") or repo_commits.get("google/agents-cli", ""))},
        "addyosmani": {"repository": "addyosmani/agent-skills", "commit": repo_commits.get("addyosmani/agent-skills", "")},
        "playwright-cli": {"repository": "microsoft/playwright-cli", "commit": repo_commits.get("microsoft/playwright-cli", "")},
        "cxas-scrapi": {"repository": "GoogleCloudPlatform/cxas-scrapi", "commit": cxas_commit},
    }


def plan_upstream_drift(
    repo_root: pathlib.Path,
    snapshot: dict[str, Any],
    *,
    fetch_errors: dict[str, str] | None = None,
) -> dict[str, Any]:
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
            changed = is_newer_scion_tag(new_tag, cur_tag) or (new_tag == cur_tag and new_sha != cur.get("binary_sha256"))
            cur_ref, new_ref = f"{cur_tag} ({str(cur.get('binary_sha256', ''))[:12]})", f"{new_tag} ({new_sha[:12]})"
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


def _patch_root_compat(raw: str, snapshot: dict[str, Any]) -> str:
    """Surgically updates scion, agent_team, and pack toolchain pins inside the single root compat.yaml."""
    out = raw
    if "scion" in snapshot:
        sc = snapshot["scion"]
        tag, url, sha = str(sc["tag"]), str(sc["binary_url"]), str(sc["binary_sha256"]).lower()
        m = re.search(r"(^  tested:\n)((?:  - [^\n]+\n)+)", out, re.MULTILINE)
        if not m:
            raise ValueError("Could not locate scion.tested block in compat.yaml.")
        existing = [ln.strip()[2:].strip().strip("'\"") for ln in m.group(2).splitlines() if ln.strip().startswith("- ")]
        merged = [tag, *[t for t in existing if t != tag]][:2]
        out = out[: m.start()] + m.group(1) + "".join(f"  - {item}\n" for item in merged) + out[m.end() :]
        out = _sub_required(r"(^  binary_url:\s*)([^\n]+)", lambda x: f"{x.group(1)}{url}", out, "compat scion.binary_url")
        out = _sub_required(r"(^  binary_sha256:\s*)([^\n]+)", lambda x: f"{x.group(1)}{sha}", out, "compat scion.binary_sha256")

    if "agent-team" in snapshot:
        commit = str(snapshot["agent-team"]["commit"]).lower()
        out = _sub_required(
            r"(^agent_team:\n(?:  [^\n]+\n)*?  commit:\s*)([0-9a-f]{40})",
            lambda x: f"{x.group(1)}{commit}",
            out,
            "compat agent_team.commit",
        )
        if re.search(r"^[ ]+core_base:\n", out, re.MULTILINE):
            out = _sub_required(
                r"(^[ ]+core_base:\n(?:[ ]+[^\n]+\n)*?[ ]+skill_commit:\s*)([0-9a-f]{40})",
                lambda x: f"{x.group(1)}{commit}",
                out,
                "compat core_base.skill_commit",
                count=0,
            )

    if "agents-cli" in snapshot and re.search(r"^[ ]+google_agents_cli:\n", out, re.MULTILINE):
        cli = snapshot["agents-cli"]
        commit = str(cli["commit"]).lower()
        out = _sub_required(
            r"(^[ ]+google_agents_cli:\n(?:[ ]+[^\n]+\n)*?[ ]+skill_commit:\s*)([0-9a-f]{40})",
            lambda x: f"{x.group(1)}{commit}",
            out,
            "compat google_agents_cli.skill_commit",
            count=0,
        )
        if cli.get("tag"):
            ver = str(cli["tag"]).lstrip("v")
            out = _sub_required(
                r"(^[ ]+google_agents_cli:\n(?:[ ]+[^\n]+\n)*?[ ]+pip_version:\s*)([^\n]+)",
                lambda x: f"{x.group(1)}{ver}",
                out,
                "compat google_agents_cli.pip_version",
                count=0,
            )

    if "cxas-scrapi" in snapshot and re.search(r"^[ ]+cxas_scrapi:\n", out, re.MULTILINE):
        commit = str(snapshot["cxas-scrapi"]["commit"]).lower()
        out = _sub_required(
            r"(^[ ]+cxas_scrapi:\n(?:[ ]+[^\n]+\n)*?[ ]+skill_commit:\s*)([0-9a-f]{40})",
            lambda x: f"{x.group(1)}{commit}",
            out,
            "compat cxas_scrapi.skill_commit",
            count=0,
        )
    return out


def _patch_pack_yaml(raw: str, snapshot: dict[str, Any], changed: set[str]) -> str:
    """Surgically updates vendored commits and skill versions in packs/*/pack.yaml."""
    out = raw
    if "agent-team" in changed and "agent_team_commit:" in out:
        c = str(snapshot["agent-team"]["commit"]).lower()
        out = _sub_required(r'(^  agent_team_commit:\s*"?)([0-9a-f]{40})("?)', lambda m: f"{m.group(1)}{c}{m.group(3)}", out, "pack.yaml agent_team_commit")
    if "agents-cli" in changed and "google/agents-cli" in out:
        c = str(snapshot["agents-cli"]["commit"]).lower()
        v = str(snapshot["agents-cli"]["tag"]).lstrip("v")
        out = _sub_required(r'(upstream_repo:\s*"?google/agents-cli"?\n\s+commit:\s*"?)([0-9a-f]{40})("?)', lambda m: f"{m.group(1)}{c}{m.group(3)}", out, "pack.yaml agents-cli commit")
        out = re.sub(r'(- name:\s*"?google-agents-cli-[a-z0-9-]+"?\n\s+local_dir:\s*[^\n]+\n\s+version:\s*"?)([^"\n]+)("?)', lambda m: f"{m.group(1)}{v}{m.group(3)}", out)
    if "cxas-scrapi" in changed and "GoogleCloudPlatform/cxas-scrapi" in out:
        c = str(snapshot["cxas-scrapi"]["commit"]).lower()
        out = _sub_required(r'(upstream_repo:\s*"?GoogleCloudPlatform/cxas-scrapi"?\n\s+commit:\s*"?)([0-9a-f]{40})("?)', lambda m: f"{m.group(1)}{c}{m.group(3)}", out, "pack.yaml cxas-scrapi commit")
    return out


def _patch_notice(raw: str, snapshot: dict[str, Any]) -> str:
    """Updates pinned versions and 40-char commits inside NOTICE."""
    out = raw
    if "scion" in snapshot:
        tag = str(snapshot["scion"]["tag"])
        out = _sub_required(r"(1\. GoogleCloudPlatform/scion\n   - License: [^\n]+\n   - Version: )([^\s(]+)", lambda m: f"{m.group(1)}{tag}", out, "NOTICE scion")
    if "agent-team" in snapshot:
        c = str(snapshot["agent-team"]["commit"]).lower()
        out = _sub_required(r"(2\. scion-frontiers/agent-team\n   - License: [^\n]+\n   - Commit: )([0-9a-f]{40})", lambda m: f"{m.group(1)}{c}", out, "NOTICE agent-team")
    if "cxas-scrapi" in snapshot:
        c = str(snapshot["cxas-scrapi"]["commit"]).lower()
        out = _sub_required(r"(3\. GoogleCloudPlatform/cxas-scrapi[^\n]*\n   - License: [^\n]+\n   - Version: [^\n]+\(Commit )([0-9a-f]{40})(\))", lambda m: f"{m.group(1)}{c}{m.group(3)}", out, "NOTICE cxas-scrapi")
    if "addyosmani" in snapshot:
        c = str(snapshot["addyosmani"]["commit"]).lower()
        out = _sub_required(r"(4\. addyosmani/agent-skills\n   - License: [^\n]+\n   - Commit: )([0-9a-f]{40})", lambda m: f"{m.group(1)}{c}", out, "NOTICE addyosmani")
    if "playwright-cli" in snapshot:
        c = str(snapshot["playwright-cli"]["commit"]).lower()
        out = _sub_required(r"(5\. microsoft/playwright-cli\n   - License: [^\n]+\n   - Commit: )([0-9a-f]{40})", lambda m: f"{m.group(1)}{c}", out, "NOTICE playwright-cli")
    if "agents-cli" in snapshot and snapshot["agents-cli"].get("tag"):
        c, tag = str(snapshot["agents-cli"]["commit"]).lower(), str(snapshot["agents-cli"]["tag"])
        out = _sub_required(r"(6\. google/agents-cli[^\n]*\n   - License: [^\n]+\n   - Version: )([^\s]+)( \(Commit )([0-9a-f]{40})(\))", lambda m: f"{m.group(1)}{tag}{m.group(3)}{c}{m.group(5)}", out, "NOTICE agents-cli")
    return out


def _patch_skills_lock(raw: str, repo_updates: dict[str, dict[str, Any]], today_brt: str, new_baselines: dict[str, int] | None) -> str:
    """Updates changed skills.lock blocks in place with recalculated SHA-256 digests and line counts."""
    out = _sub_required(r"(^generated_date_brt:\s*')([^']+)(')", lambda m: f"{m.group(1)}{today_brt}{m.group(3)}", raw, "skills.lock generated_date_brt")
    for role, count in (new_baselines or {}).items():
        out = _sub_required(rf"(^  {re.escape(role)}:\s*)(\d+)", lambda m, c=count: f"{m.group(1)}{c}", out, f"skills.lock baseline {role}")

    blocks = re.split(r"(?=^- name: )", out, flags=re.MULTILINE)
    patched: list[str] = [blocks[0]]
    for blk in blocks[1:]:
        m_repo = re.search(r"^  repository:\s*([^\n]+)$", blk, re.MULTILINE)
        m_path = re.search(r"^  path:\s*([^\n]+)$", blk, re.MULTILINE)
        m_up = re.search(r"^  upstream_uri:\s*([^\n]+)$", blk, re.MULTILINE)
        repo_slug = m_repo.group(1).strip() if m_repo else ""
        if repo_slug not in repo_updates or not m_path or not m_up:
            patched.append(blk)
            continue
        upd = repo_updates[repo_slug]
        rel_path = m_path.group(1).strip().lstrip("/")
        skill_files = {k.lstrip("/"): v for k, v in (upd.get("skill_files") or {}).items()}
        if rel_path not in skill_files:
            raise ValueError(f"Missing skill_files content for changed lock entry '{repo_slug}:{rel_path}'.")
        content = str(skill_files[rel_path])
        new_commit = str(upd["commit"]).lower()
        new_lines = len(content.splitlines())
        new_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        up_uri = m_up.group(1).strip()
        pinned = f"{up_uri}@{new_commit}" if up_uri.startswith("gh://") else re.sub(r"/tree/[^/]+/", f"/tree/{new_commit}/", up_uri)
        blk = _sub_required(r"(^  pinned_uri:\s*)([^\n]+)", lambda m: f"{m.group(1)}{pinned}", blk, f"{rel_path} pinned_uri")
        blk = _sub_required(r"(^  commit:\s*)([0-9a-f]{40})", lambda m: f"{m.group(1)}{new_commit}", blk, f"{rel_path} commit")
        blk = _sub_required(r"(^  lines:\s*)(\d+)", lambda m: f"{m.group(1)}{new_lines}", blk, f"{rel_path} lines")
        blk = _sub_required(r"(^  sha256:\s*)([0-9a-f]{64})", lambda m: f"{m.group(1)}{new_sha}", blk, f"{rel_path} sha256")
        patched.append(blk)
    return "".join(patched)


def _stage_writes(repo_root: pathlib.Path, snapshot: dict[str, Any], changed: set[str], today_brt: str) -> list[tuple[pathlib.Path, bytes, str]]:
    """Computes all planned pin updates in memory and enforces full artifact parity before any write."""
    writes: list[tuple[pathlib.Path, bytes, str]] = []
    filtered = {k: snapshot[k] for k in changed if k in snapshot}

    compat_path = repo_root / "compat.yaml"
    orig_compat = compat_path.read_text(encoding="utf-8")
    patched_compat = _patch_root_compat(orig_compat, filtered)
    if patched_compat != orig_compat:
        writes.append((compat_path, patched_compat.encode("utf-8"), "compat.yaml"))

    if "scion" in changed:
        sc = snapshot["scion"]
        tag, sha = str(sc["tag"]), str(sc["binary_sha256"]).lower()
        tf_path = repo_root / "deploy/02-factory-runtime/lite-vm/variables.tf"
        if tf_path.is_file():
            tf_raw = tf_path.read_text(encoding="utf-8")
            tf_raw, c1 = TF_SCION_VER_RE.subn(lambda m: f"{m.group(1)}{tag}{m.group(3)}", tf_raw, count=1)
            tf_raw, c2 = TF_SCION_SHA_RE.subn(lambda m: f"{m.group(1)}{sha}{m.group(3)}", tf_raw, count=1)
            if c1 != 1 or c2 != 1:
                raise ValueError("Could not locate scion_version or scion_binary_sha256 defaults in lite-vm/variables.tf.")
            writes.append((tf_path, tf_raw.encode("utf-8"), "deploy/02-factory-runtime/lite-vm/variables.tf"))
        contract_path = repo_root / "canaries/scion/cli_contract.json"
        if contract_path.is_file():
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
            contract["scion_version"] = tag
            writes.append((contract_path, (json.dumps(contract, indent=2) + "\n").encode("utf-8"), "canaries/scion/cli_contract.json"))

    new_baselines: dict[str, int] | None = None
    if "agent-team" in changed:
        team_snap = snapshot["agent-team"]
        commit = str(team_snap["commit"]).lower()
        tpl_root = repo_root / "vendor/agent-team"
        expected_tpls = [p.relative_to(tpl_root).as_posix() for p in sorted((tpl_root / "templates").rglob("*.md"))] if (tpl_root / "templates").is_dir() else []
        fetched_tpls = {k.lstrip("/"): v for k, v in (team_snap.get("template_files") or {}).items()}
        missing_tpls = [rel for rel in expected_tpls if rel not in fetched_tpls]
        if missing_tpls:
            raise ValueError(f"Refusing label-only agent-team bump without re-vendored template_files ({len(missing_tpls)} missing, first: {missing_tpls[0]}).")
        for rel, text in sorted(fetched_tpls.items()):
            writes.append((tpl_root / rel, str(text).encode("utf-8"), f"vendor/agent-team/{rel}"))
        lock_baselines = load_yaml(repo_root / "skills.lock").get("layer0_baseline_lines") or {}
        new_baselines = {
            str(role): total
            for role in lock_baselines
            if (total := sum(len(str(fetched_tpls.get(f"templates/{role}/{fn}", "")).splitlines()) for fn in ("agents.md", "system-prompt.md"))) > 0
        }
        pin_path = tpl_root / "UPSTREAM_PIN.yaml"
        pin_out = _sub_required(r'(^commit:\s*"?)([0-9a-f]{40})("?)', lambda m: f"{m.group(1)}{commit}{m.group(3)}", pin_path.read_text(encoding="utf-8"), "agent-team UPSTREAM_PIN.yaml")
        writes.append((pin_path, pin_out.encode("utf-8"), "vendor/agent-team/UPSTREAM_PIN.yaml"))

    if "agents-cli" in changed:
        cli = snapshot["agents-cli"]
        cli_ver = str(cli.get("tag") or "").lstrip("v")
        if not cli_ver:
            raise ValueError("agents-cli snapshot requires a release tag (for example 'v1.17.0').")
        pin_path = repo_root / "vendor/agents-cli/UPSTREAM_PIN.yaml"
        pin_raw = pin_path.read_text(encoding="utf-8")
        pin_raw = _sub_required(r'(^commit:\s*"?)([0-9a-f]{40})("?)', lambda m: f"{m.group(1)}{str(cli['commit']).lower()}{m.group(3)}", pin_raw, "agents-cli commit")
        pin_raw = _sub_required(r'(^tag:\s*"?)([^"\n]+)("?)', lambda m: f"{m.group(1)}{cli['tag']}{m.group(3)}", pin_raw, "agents-cli tag")
        writes.append((pin_path, pin_raw.encode("utf-8"), "vendor/agents-cli/UPSTREAM_PIN.yaml"))
        adk_df = repo_root / "packs/adk/Dockerfile"
        if adk_df.is_file():
            df_out = _sub_required(r"(^ARG\s+AGENTS_CLI_VERSION=)([^\s]+)", lambda m: f"{m.group(1)}{cli_ver}", adk_df.read_text(encoding="utf-8"), "adk Dockerfile AGENTS_CLI_VERSION")
            writes.append((adk_df, df_out.encode("utf-8"), "packs/adk/Dockerfile"))

    if "cxas-scrapi" in changed:
        cx = snapshot["cxas-scrapi"]
        tar_sha = str(cx.get("tarball_sha256") or "").lower()
        if not SHA256_RE.match(tar_sha):
            raise ValueError("Refusing cxas-scrapi bump without verified 64-char tarball_sha256 for packs/gecx/Dockerfile.")
        gecx_df = repo_root / "packs/gecx/Dockerfile"
        if gecx_df.is_file():
            df_raw = gecx_df.read_text(encoding="utf-8")
            df_raw = _sub_required(r"(^ARG\s+FOUNDRY_COMMIT=)([^\s]+)", lambda m: f"{m.group(1)}{str(cx['commit']).lower()}", df_raw, "gecx Dockerfile FOUNDRY_COMMIT")
            df_raw = _sub_required(r"(^ARG\s+FOUNDRY_TARBALL_SHA256=)([^\s]+)", lambda m: f"{m.group(1)}{tar_sha}", df_raw, "gecx Dockerfile FOUNDRY_TARBALL_SHA256")
            writes.append((gecx_df, df_raw.encode("utf-8"), "packs/gecx/Dockerfile"))

    if changed & {"agent-team", "agents-cli", "cxas-scrapi"}:
        for pack_yaml in sorted((repo_root / "packs").glob("*/pack.yaml")):
            orig = pack_yaml.read_text(encoding="utf-8")
            patched = _patch_pack_yaml(orig, snapshot, changed)
            if patched != orig:
                writes.append((pack_yaml, patched.encode("utf-8"), pack_yaml.relative_to(repo_root).as_posix()))

    notice_path = repo_root / "NOTICE"
    if notice_path.is_file():
        orig_notice = notice_path.read_text(encoding="utf-8")
        patched_notice = _patch_notice(orig_notice, filtered)
        if patched_notice != orig_notice:
            writes.append((notice_path, patched_notice.encode("utf-8"), "NOTICE"))

    repo_updates = {str(snapshot[c].get("repository") or ""): snapshot[c] for c in changed if c != "scion" and c in snapshot}
    if repo_updates:
        lock_path = repo_root / "skills.lock"
        patched_lock = _patch_skills_lock(lock_path.read_text(encoding="utf-8"), repo_updates, today_brt, new_baselines)
        writes.append((lock_path, patched_lock.encode("utf-8"), "skills.lock"))
        for repo_slug, upd in repo_updates.items():
            vendor_base = VENDOR_ROOTS.get(repo_slug)
            if vendor_base is None:
                continue
            for rel_path, content in sorted((upd.get("skill_files") or {}).items()):
                clean = rel_path.lstrip("/")
                if (repo_root / vendor_base / clean).is_file():
                    writes.append((repo_root / vendor_base / clean, str(content).encode("utf-8"), (vendor_base / clean).as_posix()))
    return writes


def apply_upstream_bump(
    repo_root: pathlib.Path,
    snapshot: dict[str, Any],
    *,
    today_brt: str | None = None,
    fetch_errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Stages all pin updates in memory, commits atomically, and rolls back if validation fails."""
    plan = plan_upstream_drift(repo_root, snapshot, fetch_errors=fetch_errors)
    if not plan["has_drift"]:
        return {**plan, "applied": False, "updated_files": [], "validation_errors": []}

    changed = set(plan["changed_components"])
    date_str = today_brt or dt.datetime.now(BRT_TZ).strftime("%Y-%m-%d")
    writes = _stage_writes(repo_root, snapshot, changed, date_str)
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
        return {**plan, "applied": False, "updated_files": [], "validation_errors": val_errors}

    return {**plan, "applied": True, "updated_files": sorted({rel for _, _, rel in writes}), "validation_errors": []}


def render_drift_issue_markdown(report: dict[str, Any]) -> str:
    """Renders a concise Markdown alert body for weekly upstream drift issues."""
    changed_items = [item for item in report.get("components", []) if item.get("changed")]
    lines = ["## Upstream Pin Drift Detected", "", "| Component | Current | Latest | Diff |", "| --- | --- | --- | --- |"]
    for item in changed_items:
        repo = item.get("repository") or ""
        old_ref, new_ref = item.get("current_compare_ref", ""), item.get("latest_compare_ref", "")
        diff_link = f"[compare](https://github.com/{repo}/compare/{old_ref}...{new_ref})" if repo and old_ref and new_ref else "-"
        lines.append(f"| `{item['component']}` | `{item['current']}` | `{item['latest']}` | {diff_link} |")
    if report.get("impacted_workarounds"):
        lines.extend(["", "### Impacted Workarounds (`WORKAROUNDS.yaml`)"])
        for wk in report["impacted_workarounds"]:
            lines.append(f"- **{wk['id']}** (`{wk['component']}`): {wk['removal_test']}")
    if report.get("fetch_errors"):
        lines.extend(["", "### Fetch Warnings"])
        for comp, err in sorted(report["fetch_errors"].items()):
            lines.append(f"- `{comp}`: {err}")
    comps_arg = ",".join(report.get("changed_components") or ["all"])
    lines.extend([
        "",
        "### How to Apply",
        "```bash",
        f"fde-factory bump --apply --component {comps_arg}",
        "./build.sh --check && ./build.sh --test && ./scripts/ci-l1-smoke.sh --live-scion",
        "```",
        "",
    ])
    return "\n".join(lines)


def _parse_components(raw_values: list[str]) -> list[str]:
    """Expands --component arguments into an ordered deduplicated component list."""
    all_names = list(COMPONENT_REPOS.keys())
    if not raw_values:
        return all_names
    selected: list[str] = []
    for item in raw_values:
        for token in item.split(","):
            name = token.strip().lower()
            if not name:
                continue
            if name == "all":
                return all_names
            if name not in COMPONENT_REPOS:
                raise ValueError(f"Unsupported component '{name}'. Choose from: all, {', '.join(all_names)}.")
            if name not in selected:
                selected.append(name)
    return selected or all_names


def cli_main(argv: list[str] | None = None, *, default_repo_root: pathlib.Path | None = None) -> int:
    """CLI entrypoint powering `fde-factory bump` and the weekly drift watch workflow."""
    repo_default = default_repo_root or pathlib.Path(__file__).resolve().parent.parent.parent
    parser = argparse.ArgumentParser(prog="fde-factory bump", description="Check or apply pinned upstream dependency bumps.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Inspect upstream drift without modifying files.")
    mode.add_argument("--apply", action="store_true", help="Apply upstream pin bumps transactionally with rollback on failure.")
    parser.add_argument("--repo-root", type=pathlib.Path, default=repo_default)
    parser.add_argument("--component", action="append", default=[], help="Target component (repeatable or comma-separated; default: all).")
    parser.add_argument("--snapshot", type=pathlib.Path, default=None, help="Offline JSON snapshot overriding live GitHub API calls.")
    parser.add_argument("--snapshot-out", type=pathlib.Path, default=None, help="Write fetched snapshot JSON for deterministic replay.")
    parser.add_argument("--include-nightly", action="store_true", help="Include Scion nightly-YYYYMMDD pre-releases.")
    parser.add_argument("--fail-on-drift", action="store_true", help="Exit with code 3 when --check detects drift.")
    parser.add_argument("--issue-body-out", type=pathlib.Path, default=None, help="Write Markdown alert body for GitHub Issues.")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    try:
        repo_root = args.repo_root.resolve()
        components = _parse_components(args.component)
        fetch_errors: dict[str, str] = {}
        if args.snapshot is not None:
            raw_snap = load_json(args.snapshot)
            snapshot = {k: v for k, v in raw_snap.items() if k in components}
        else:
            snapshot, fetch_errors = fetch_live_snapshot(repo_root, components, include_nightly=args.include_nightly)
            if not snapshot and fetch_errors:
                raise RuntimeError(f"All upstream fetches failed: {fetch_errors}")
        if args.snapshot_out is not None:
            args.snapshot_out.parent.mkdir(parents=True, exist_ok=True)
            args.snapshot_out.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")
        report = (
            apply_upstream_bump(repo_root, snapshot, fetch_errors=fetch_errors)
            if args.apply
            else plan_upstream_drift(repo_root, snapshot, fetch_errors=fetch_errors)
        )
    except Exception as exc:  # noqa: BLE001
        if args.as_json:
            traceback.print_exc(file=sys.stderr)
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.issue_body_out is not None:
        args.issue_body_out.parent.mkdir(parents=True, exist_ok=True)
        args.issue_body_out.write_text(render_drift_issue_markdown(report), encoding="utf-8")

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print("Upstream Pin Drift Check:")
        for item in report.get("components", []):
            marker = "DRIFT" if item["changed"] else "OK   "
            print(f"  [{marker}] {item['component']:15s} {item['current']} -> {item['latest']}")
        if report.get("updated_files"):
            print(f"Updated files ({len(report['updated_files'])}): {', '.join(report['updated_files'])}")
        for err in report.get("validation_errors") or []:
            print(f"  [FAIL] {err}")

    if report.get("validation_errors"):
        return 1
    if args.check and args.fail_on_drift and report.get("has_drift"):
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main())
