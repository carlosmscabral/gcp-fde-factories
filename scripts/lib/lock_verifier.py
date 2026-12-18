"""Dependency lockfile verifier enforcing 40-char Git SHAs, full-subtree SHA-256 digests (G3), and lock closure (G4).

Rejects floating @main, @master, @HEAD, or unpinned gh:// URIs across skills.lock and pack files,
verifies SKILL.md and full directory tree digests across every vendored skill and template subtree,
and ensures every skills.lock entry is wired into at least one pack manifest.
"""
from __future__ import annotations

import pathlib
import re

from scripts.lib.io_utils import load_yaml, sha256_file, sha256_tree

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_LICENSES = {"MIT", "Apache-2.0"}
FLOATING_GH_URL_RE = re.compile(r"https://github\.com/[^\s\"'`]+/(?:tree|blob)/(?:main|master|HEAD)\b")

# Canonical mapping from upstream GitHub repository slug to local vendor root (single owner, F-16).
VENDOR_ROOTS: dict[str, pathlib.Path] = {
    "scion-frontiers/agent-team": pathlib.Path("vendor/agent-team"),
    "google/agents-cli": pathlib.Path("vendor/agents-cli"),
    "addyosmani/agent-skills": pathlib.Path("vendor/addyosmani-agent-skills"),
}


def verify_vendored_skill_file(
    skill_md: pathlib.Path,
    skill_name: str,
    expected_sha: str,
) -> list[str]:
    """Verifies a single vendored SKILL.md matches its pinned SHA-256 digest in skills.lock (T3)."""
    if not expected_sha:
        return [f"Vendored skill '{skill_name}' is missing an entry in skills.lock."]
    if not skill_md.is_file():
        return [f"Missing vendored SKILL.md for '{skill_name}' at {skill_md}."]
    actual_sha = sha256_file(skill_md)
    if actual_sha != expected_sha:
        return [f"Vendored skill '{skill_name}' SHA-256 mismatch: got {actual_sha}, expected {expected_sha}."]
    return []


def verify_vendored_tree(
    tree_dir: pathlib.Path,
    label: str,
    expected_tree_sha: str,
) -> list[str]:
    """Verifies every file inside a vendored skill or template subtree matches tree_sha256 (G3)."""
    if not expected_tree_sha:
        return [f"Vendored subtree '{label}' is missing tree_sha256 in skills.lock."]
    if not SHA256_RE.match(expected_tree_sha):
        return [f"Vendored subtree '{label}' tree_sha256 '{expected_tree_sha}' is not a 64-char hex digest."]
    if not tree_dir.is_dir():
        return [f"Missing vendored subtree directory for '{label}' at {tree_dir}."]
    actual_tree_sha = sha256_tree(tree_dir, ignore_junk=True)
    if actual_tree_sha != expected_tree_sha:
        return [
            f"Vendored subtree '{label}' tree_sha256 mismatch: got {actual_tree_sha}, expected {expected_tree_sha}."
        ]
    return []


def verify_vendored_skill_dir(
    skill_dir: pathlib.Path,
    skill_name: str,
    expected_sha: str,
    expected_tree_sha: str,
) -> list[str]:
    """Verifies both SKILL.md sha256 and full subtree tree_sha256 for one vendored skill directory (T3, G3)."""
    errors = verify_vendored_skill_file(skill_dir / "SKILL.md", skill_name, expected_sha)
    errors.extend(verify_vendored_tree(skill_dir, f"skill:{skill_name}", expected_tree_sha))
    return errors


def _collect_wired_pack_assets(packs_root: pathlib.Path) -> tuple[set[str], set[str]]:
    """Collects all project_skills and vendored_image_assets names referenced across packs/*/pack.yaml."""
    wired_skills: set[str] = set()
    wired_image_assets: set[str] = set()
    for pack_yaml in sorted(packs_root.glob("*/pack.yaml")):
        pcfg = load_yaml(pack_yaml)
        for item in pcfg.get("project_skills") or []:
            if isinstance(item, dict) and item.get("name"):
                wired_skills.add(str(item["name"]))
        for asset in pcfg.get("vendored_image_assets") or []:
            if isinstance(asset, dict) and asset.get("name"):
                wired_image_assets.add(str(asset["name"]))
    return wired_skills, wired_image_assets


def verify_skills_lock(
    lock_path: pathlib.Path,
    compat_path: pathlib.Path | None = None,
    *,
    repo_root: pathlib.Path | None = None,
    verify_content: bool = False,
) -> list[str]:
    """Validates skills.lock for 40-char SHAs, OSS licenses, compat alignment, full-subtree digests (G3), and lock closure (G4)."""
    errors: list[str] = []
    data = load_yaml(lock_path)
    skills = data.get("skills")
    if not isinstance(skills, list) or not skills:
        return ["skills.lock must contain a non-empty 'skills' list."]

    base_root = repo_root if repo_root is not None else lock_path.resolve().parent

    expected_team_commit = ""
    expected_cli_commit = ""
    expected_cxas_commit = ""
    if compat_path and compat_path.exists():
        compat = load_yaml(compat_path)
        expected_team_commit = str((compat.get("agent_team") or {}).get("commit") or "")
        packs_map = compat.get("packs") if isinstance(compat.get("packs"), dict) else {}
        expected_cli_commit = str(
            (((packs_map.get("adk") or {}).get("toolchain") or {}).get("google_agents_cli") or {}).get("skill_commit")
            or ""
        )
        expected_cxas_commit = str(
            (((packs_map.get("gecx") or {}).get("toolchain") or {}).get("cxas_scrapi") or {}).get("skill_commit")
            or ""
        )

    packs_root = base_root / "packs"
    wired_skills: set[str] = set()
    wired_image_assets: set[str] = set()
    check_pack_closure = verify_content and packs_root.is_dir()
    if check_pack_closure:
        wired_skills, wired_image_assets = _collect_wired_pack_assets(packs_root)

    seen_names: set[str] = set()
    locked_vendored_skill_dirs: dict[str, set[str]] = {repo: set() for repo in VENDOR_ROOTS}
    for idx, entry in enumerate(skills):
        if not isinstance(entry, dict):
            errors.append(f"skills.lock skills[{idx}] must be a mapping.")
            continue
        name = str(entry.get("name", f"index-{idx}"))
        if name in seen_names:
            errors.append(f"Duplicate skill name in skills.lock: '{name}'.")
        seen_names.add(name)

        repo_slug = str(entry.get("repository", ""))
        commit = str(entry.get("commit", ""))
        if not SHA40_RE.match(commit):
            errors.append(f"Skill '{name}' commit '{commit}' is not a 40-char lowercase SHA.")

        pinned_uri = str(entry.get("pinned_uri", ""))
        if commit not in pinned_uri:
            errors.append(f"Skill '{name}' pinned_uri '{pinned_uri}' does not embed its 40-char SHA.")

        if expected_team_commit and repo_slug == "scion-frontiers/agent-team" and commit != expected_team_commit:
            errors.append(
                f"Skill '{name}' commit '{commit}' != compat.yaml agent_team.commit '{expected_team_commit}'."
            )
        if expected_cli_commit and repo_slug == "google/agents-cli" and commit != expected_cli_commit:
            errors.append(
                f"Skill '{name}' commit '{commit}' != compat.yaml packs.adk google_agents_cli.skill_commit '{expected_cli_commit}'."
            )
        if expected_cxas_commit and repo_slug == "GoogleCloudPlatform/cxas-scrapi" and commit != expected_cxas_commit:
            errors.append(
                f"Skill '{name}' commit '{commit}' != compat.yaml packs.gecx cxas_scrapi.skill_commit '{expected_cxas_commit}'."
            )

        digest = str(entry.get("sha256", ""))
        tree_digest = str(entry.get("tree_sha256", ""))
        vendor_rel = VENDOR_ROOTS.get(repo_slug)
        if not SHA256_RE.match(digest):
            errors.append(f"Skill '{name}' sha256 '{digest}' is not a 64-char hex digest.")
        if vendor_rel is not None and not SHA256_RE.match(tree_digest):
            errors.append(f"Vendored skill '{name}' tree_sha256 '{tree_digest}' is not a 64-char hex digest (G3).")

        rel_path = str(entry.get("path", "")).lstrip("/")
        if vendor_rel is not None and rel_path:
            skill_rel_dir = pathlib.PurePosixPath(rel_path).parent.as_posix()
            locked_vendored_skill_dirs[repo_slug].add(skill_rel_dir)
            if verify_content and SHA256_RE.match(digest):
                cand_md = base_root / vendor_rel / rel_path
                errors.extend(verify_vendored_skill_dir(cand_md.parent, name, digest, tree_digest))

        lic = str(entry.get("license", ""))
        if lic not in ALLOWED_LICENSES:
            errors.append(f"Skill '{name}' license '{lic}' is not in allowed set {sorted(ALLOWED_LICENSES)}.")

        if check_pack_closure:
            delivery = str(entry.get("delivery") or "").strip()
            if delivery.startswith("image-vendored:"):
                if name not in wired_image_assets:
                    errors.append(
                        f"G4 lock closure: image-vendored skill '{name}' in skills.lock is not referenced in any pack vendored_image_assets."
                    )
            elif name not in wired_skills:
                errors.append(
                    f"G4 lock closure: skill '{name}' in skills.lock is not wired in any packs/*/pack.yaml project_skills."
                )

    # G3: Verify vendored upstream template subtrees under vendor/agent-team/templates/.
    templates = data.get("templates")
    if not isinstance(templates, list) or not templates:
        errors.append("skills.lock must contain a non-empty 'templates' list with tree_sha256 digests (G3).")
    else:
        seen_tpls: set[str] = set()
        locked_tpl_dirs: set[str] = set()
        for idx, tpl in enumerate(templates):
            if not isinstance(tpl, dict):
                errors.append(f"skills.lock templates[{idx}] must be a mapping.")
                continue
            tname = str(tpl.get("name", f"index-{idx}"))
            if tname in seen_tpls:
                errors.append(f"Duplicate template name in skills.lock: '{tname}'.")
            seen_tpls.add(tname)

            t_repo = str(tpl.get("repository", ""))
            t_commit = str(tpl.get("commit", ""))
            t_path = str(tpl.get("path", "")).lstrip("/")
            t_lic = str(tpl.get("license", ""))
            t_tree_sha = str(tpl.get("tree_sha256", ""))
            if not SHA40_RE.match(t_commit):
                errors.append(f"Template '{tname}' commit '{t_commit}' is not a 40-char lowercase SHA.")
            if expected_team_commit and t_repo == "scion-frontiers/agent-team" and t_commit != expected_team_commit:
                errors.append(
                    f"Template '{tname}' commit '{t_commit}' != compat.yaml agent_team.commit '{expected_team_commit}'."
                )
            if t_lic not in ALLOWED_LICENSES:
                errors.append(f"Template '{tname}' license '{t_lic}' is not in allowed set {sorted(ALLOWED_LICENSES)}.")
            if not SHA256_RE.match(t_tree_sha):
                errors.append(f"Template '{tname}' tree_sha256 '{t_tree_sha}' is not a 64-char hex digest (G3).")
            vendor_rel = VENDOR_ROOTS.get(t_repo)
            if vendor_rel is None:
                errors.append(f"Template '{tname}' repository '{t_repo}' has no mapped vendor root.")
                continue
            if t_path:
                locked_tpl_dirs.add(t_path)
            if verify_content and t_path and SHA256_RE.match(t_tree_sha):
                errors.extend(verify_vendored_tree(base_root / vendor_rel / t_path, f"template:{tname}", t_tree_sha))

        if verify_content:
            tpl_root = base_root / VENDOR_ROOTS["scion-frontiers/agent-team"] / "templates"
            if tpl_root.is_dir():
                disk_tpl_dirs = {
                    f"templates/{d.name}"
                    for d in sorted(tpl_root.iterdir())
                    if d.is_dir() and not d.name.startswith(".")
                }
                for unpinned in sorted(disk_tpl_dirs - locked_tpl_dirs):
                    errors.append(
                        f"G3 template lock gap: vendored directory 'vendor/agent-team/{unpinned}' is missing from skills.lock templates."
                    )

    # G4 on disk: refuse unpinned skill directories lingering inside any vendor root.
    if verify_content:
        for repo_slug, vendor_rel in VENDOR_ROOTS.items():
            skills_root = base_root / vendor_rel / "skills"
            if not skills_root.is_dir():
                continue
            disk_skill_dirs = {
                f"skills/{d.name}"
                for d in sorted(skills_root.iterdir())
                if d.is_dir() and not d.name.startswith(".")
            }
            for unpinned in sorted(disk_skill_dirs - locked_vendored_skill_dirs[repo_slug]):
                errors.append(
                    f"G4 lock closure: vendored directory '{vendor_rel.as_posix()}/{unpinned}' is missing from skills.lock."
                )

    return errors


def scan_for_floating_uris(root: pathlib.Path, exclude_files: set[str] | None = None) -> list[str]:
    """Scans YAML and Markdown files under root for floating @main/@HEAD or unpinned gh:// URIs."""
    errors: list[str] = []
    skip = exclude_files or set()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name in skip:
            continue
        if path.suffix not in {".yaml", ".yml", ".md"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for line_no, line in enumerate(text.splitlines(), 1):
            if "upstream_uri:" in line:
                continue
            if "gh://" in line:
                for token in re.findall(r"gh://[^\s\"'`]+", line):
                    if not re.search(r"@[0-9a-f]{40}$", token):
                        errors.append(f"{path}:{line_no} contains unpinned gh:// URI: {token}")
            if FLOATING_GH_URL_RE.search(line):
                errors.append(f"{path}:{line_no} contains floating GitHub tree/blob main, master, or HEAD URL.")
    return errors
