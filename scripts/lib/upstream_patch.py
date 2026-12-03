"""Comment-preserving surgical patchers for upstream pin files (C1, H7, M1, L8).

Updates YAML manifests, Dockerfiles, Terraform defaults, NOTICE, and skills.lock in place via
anchored line replacements so reviewable pull-request diffs stay small and preserve documentation.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

TF_SCION_VER_RE = re.compile(r'(variable\s+"scion_version"\s*\{[^}]*?default\s*=\s*")([^"]+)(")', re.DOTALL)
TF_SCION_SHA_RE = re.compile(r'(variable\s+"scion_binary_sha256"\s*\{[^}]*?default\s*=\s*")([^"]+)(")', re.DOTALL)


def _sub_required(pattern: str, repl: str, text: str, label: str, *, flags: int = re.MULTILINE) -> str:
    """Replaces exactly one anchored match or raises ValueError to prevent silent drift."""
    updated, count = re.subn(pattern, repl, text, count=1, flags=flags)
    if count != 1:
        raise ValueError(f"Could not surgically patch {label} (matched {count} times).")
    return updated


def patch_tf_scion_vars(raw: str, tag: str, sha: str, *, has_sha: bool) -> str:
    """Updates pinned scion_version and optional scion_binary_sha256 defaults in Terraform HCL."""
    out, c1 = TF_SCION_VER_RE.subn(lambda m: f"{m.group(1)}{tag}{m.group(3)}", raw, count=1)
    if c1 != 1:
        raise ValueError("Could not locate variable scion_version default in Terraform file.")
    if has_sha:
        out, c2 = TF_SCION_SHA_RE.subn(lambda m: f"{m.group(1)}{sha}{m.group(3)}", out, count=1)
        if c2 != 1:
            raise ValueError("Could not locate variable scion_binary_sha256 default in Terraform file.")
    return out


def patch_compat_text(raw: str, snapshot: dict[str, Any]) -> str:
    """Surgically updates scion, agent_team, and toolchain pins inside compat.yaml without reformatting."""
    out = raw
    if "scion" in snapshot:
        sc = snapshot["scion"]
        tag, url, sha = str(sc["tag"]), str(sc["binary_url"]), str(sc["binary_sha256"]).lower()
        tested_re = re.compile(r"(^  tested:\n)((?:  - [^\n]+\n)+)", re.MULTILINE)
        m = tested_re.search(out)
        if not m:
            raise ValueError("Could not locate scion.tested block in compat.yaml.")
        existing = [ln.strip()[2:].strip().strip("'\"") for ln in m.group(2).splitlines() if ln.strip().startswith("- ")]
        # Keep the two most recent tested pins per CHANGELOG convention (L8).
        merged = [tag, *[t for t in existing if t != tag]][:2]
        block = "".join(f"  - {item}\n" for item in merged)
        out = out[: m.start()] + m.group(1) + block + out[m.end() :]
        out = _sub_required(r"(^  binary_url:\s*)([^\n]+)", lambda m: f"{m.group(1)}{url}", out, "compat scion.binary_url")
        out = _sub_required(r"(^  binary_sha256:\s*)([^\n]+)", lambda m: f"{m.group(1)}{sha}", out, "compat scion.binary_sha256")

    if "agent-team" in snapshot:
        commit = str(snapshot["agent-team"]["commit"]).lower()
        if re.search(r"^agent_team:\n", out, re.MULTILINE):
            out = _sub_required(
                r"(^agent_team:\n(?:  [^\n]+\n)*?  commit:\s*)([0-9a-f]{40})",
                lambda m: f"{m.group(1)}{commit}",
                out,
                "compat agent_team.commit",
            )
        if re.search(r"^  core_base:\n", out, re.MULTILINE):
            out = _sub_required(
                r"(^  core_base:\n(?:    [^\n]+\n)*?    skill_commit:\s*)([0-9a-f]{40})",
                lambda m: f"{m.group(1)}{commit}",
                out,
                "compat core_base.skill_commit",
            )

    if "agents-cli" in snapshot and re.search(r"^  google_agents_cli:\n", out, re.MULTILINE):
        cli = snapshot["agents-cli"]
        commit = str(cli["commit"]).lower()
        out = _sub_required(
            r"(^  google_agents_cli:\n(?:    [^\n]+\n)*?    skill_commit:\s*)([0-9a-f]{40})",
            lambda m: f"{m.group(1)}{commit}",
            out,
            "compat google_agents_cli.skill_commit",
        )
        if cli.get("tag"):
            ver = str(cli["tag"]).lstrip("v")
            out = _sub_required(
                r"(^  google_agents_cli:\n(?:    [^\n]+\n)*?    pip_version:\s*)([^\n]+)",
                lambda m: f"{m.group(1)}{ver}",
                out,
                "compat google_agents_cli.pip_version",
            )

    if "cxas-scrapi" in snapshot and re.search(r"^  cxas_scrapi:\n", out, re.MULTILINE):
        commit = str(snapshot["cxas-scrapi"]["commit"]).lower()
        out = _sub_required(
            r"(^  cxas_scrapi:\n(?:    [^\n]+\n)*?    skill_commit:\s*)([0-9a-f]{40})",
            lambda m: f"{m.group(1)}{commit}",
            out,
            "compat cxas_scrapi.skill_commit",
        )
    return out


def patch_upstream_pin_yaml(raw: str, commit: str, tag: str | None = None) -> str:
    """Surgically updates commit and optional tag in vendor/*/UPSTREAM_PIN.yaml."""
    out = _sub_required(r'(^commit:\s*"?)([0-9a-f]{40})("?)', lambda m: f"{m.group(1)}{commit}{m.group(3)}", raw, "UPSTREAM_PIN.yaml commit")
    if tag and re.search(r"^tag:\s*", out, re.MULTILINE):
        out = _sub_required(r'(^tag:\s*"?)([^"\n]+)("?)', lambda m: f"{m.group(1)}{tag}{m.group(3)}", out, "UPSTREAM_PIN.yaml tag")
    return out


def patch_pack_yaml_text(
    raw: str,
    *,
    agent_team_commit: str | None = None,
    agents_cli_commit: str | None = None,
    agents_cli_ver: str | None = None,
    cxas_commit: str | None = None,
) -> str:
    """Surgically updates commit and skill version pins in packs/*/pack.yaml preserving all comments (H7)."""
    out = raw
    if agent_team_commit and re.search(r"agent_team_commit:", out):
        out = _sub_required(
            r'(^  agent_team_commit:\s*"?)([0-9a-f]{40})("?)',
            lambda m: f"{m.group(1)}{agent_team_commit}{m.group(3)}",
            out,
            "pack.yaml agent_team_commit",
        )
    if agents_cli_commit and "google/agents-cli" in out:
        out = _sub_required(
            r'(upstream_repo:\s*"?google/agents-cli"?\n\s+commit:\s*"?)([0-9a-f]{40})("?)',
            lambda m: f"{m.group(1)}{agents_cli_commit}{m.group(3)}",
            out,
            "pack.yaml google/agents-cli vendored commit",
        )
    if agents_cli_ver and "google-agents-cli-" in out:
        out = re.sub(
            r'(- name:\s*"?google-agents-cli-[a-z0-9-]+"?\n\s+local_dir:\s*[^\n]+\n\s+version:\s*"?)([^"\n]+)("?)',
            lambda m: f"{m.group(1)}{agents_cli_ver}{m.group(3)}",
            out,
        )
    if cxas_commit and "GoogleCloudPlatform/cxas-scrapi" in out:
        out = _sub_required(
            r'(upstream_repo:\s*"?GoogleCloudPlatform/cxas-scrapi"?\n\s+commit:\s*"?)([0-9a-f]{40})("?)',
            lambda m: f"{m.group(1)}{cxas_commit}{m.group(3)}",
            out,
            "pack.yaml cxas-scrapi vendored commit",
        )
    return out


def patch_dockerfile_args(raw: str, replacements: dict[str, str]) -> str:
    """Surgically updates pinned Dockerfile ARG values while keeping comments and layers intact (C1)."""
    out = raw
    for arg_name, value in replacements.items():
        out = _sub_required(
            rf"(^ARG\s+{re.escape(arg_name)}=)([^\s]+)",
            lambda m, v=value: f"{m.group(1)}{v}",
            out,
            f"Dockerfile ARG {arg_name}",
        )
    return out


def patch_notice_text(raw: str, snapshot: dict[str, Any]) -> str:
    """Updates pinned versions and 40-char commits inside NOTICE to keep attribution truthful (C1)."""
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
    if "agents-cli" in snapshot:
        c = str(snapshot["agents-cli"]["commit"]).lower()
        tag = str(snapshot["agents-cli"].get("tag") or "")
        if tag:
            out = _sub_required(r"(6\. google/agents-cli[^\n]*\n   - License: [^\n]+\n   - Version: )([^\s]+)( \(Commit )([0-9a-f]{40})(\))", lambda m: f"{m.group(1)}{tag}{m.group(3)}{c}{m.group(5)}", out, "NOTICE agents-cli")
    return out


def patch_skills_lock_text(
    raw: str,
    repo_updates: dict[str, dict[str, Any]],
    today_brt: str,
    new_baselines: dict[str, int] | None = None,
) -> str:
    """Surgically updates skills.lock entries without reformatting untouched blocks (H7, M1, M3)."""
    out = _sub_required(r"(^generated_date_brt:\s*')([^']+)(')", lambda m: f"{m.group(1)}{today_brt}{m.group(3)}", raw, "skills.lock generated_date_brt")
    if new_baselines:
        for role, count in new_baselines.items():
            out = _sub_required(rf"(^  {re.escape(role)}:\s*)(\d+)", lambda m, c=count: f"{m.group(1)}{c}", out, f"skills.lock baseline {role}")

    blocks = re.split(r"(?=^- name: )", out, flags=re.MULTILINE)
    patched_blocks: list[str] = [blocks[0]]
    for blk in blocks[1:]:
        m_repo = re.search(r"^  repository:\s*([^\n]+)$", blk, re.MULTILINE)
        m_path = re.search(r"^  path:\s*([^\n]+)$", blk, re.MULTILINE)
        m_up = re.search(r"^  upstream_uri:\s*([^\n]+)$", blk, re.MULTILINE)
        repo_slug = m_repo.group(1).strip() if m_repo else ""
        if repo_slug not in repo_updates or not m_path or not m_up:
            patched_blocks.append(blk)
            continue
        upd = repo_updates[repo_slug]
        rel_path = m_path.group(1).strip().lstrip("/")
        skill_files = {k.lstrip("/"): v for k, v in (upd.get("skill_files") or {}).items()}
        if rel_path not in skill_files:
            raise ValueError(f"Missing skill_files content for changed lock entry '{repo_slug}:{rel_path}' (M3).")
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
        patched_blocks.append(blk)
    return "".join(patched_blocks)
