"""Lean upstream pin drift checker and transactional bumper for `fde-factory bump` (W1-7, F-03).

Detects drift across pinned upstream dependencies, prevents Scion semver downgrades (H6),
fetches pinned upstream commit tarballs for atomic full-subtree replacement (adding, updating,
and deleting vendored skill/reference/template files plus refreshing upstream_skills listings),
recalculates SKILL.md sha256 and subtree tree_sha256 in skills.lock, and rolls back all disk
mutations (writes and deletes) if full verify_content=True validation fails.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import pathlib
import re
import sys
import tarfile
import traceback
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from scripts.lib.compat_checks import check_cross_pack_compat_parity, check_upstream_pin_consistency
from scripts.lib.io_utils import (
    assert_no_symlink_escape,
    atomic_write_bytes,
    is_ignored_skill_path,
    load_json,
    load_yaml,
    read_secret,
    redact_secrets,
)
from scripts.lib.lock_verifier import ALLOWED_LICENSES, SHA40_RE, SHA256_RE, VENDOR_ROOTS, verify_skills_lock

ALLOWED_HOSTS = {
    "api.github.com",
    "github.com",
    "codeload.github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}
SCION_SEMVER_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-(preview|alpha|beta|rc)\.(\d+))?$")
SCION_NIGHTLY_RE = re.compile(r"^nightly-(\d{8})$")
SKILL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
DEFAULT_TIMEOUT_S = 30
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
MAX_EXTRACTED_BYTES = 32 * 1024 * 1024

COMPONENT_REPOS: dict[str, str] = {
    "scion": "GoogleCloudPlatform/scion",
    "agent-team": "scion-frontiers/agent-team",
    "agents-cli": "google/agents-cli",
    "addyosmani": "addyosmani/agent-skills",
    "cxas-scrapi": "GoogleCloudPlatform/cxas-scrapi",
}
# Track published GA release tags for these components so vendored skills stay aligned with released packages.
TAG_RELEASE_COMPONENTS: frozenset[str] = frozenset({"agents-cli", "addyosmani", "cxas-scrapi"})
# Accept only strict GA version tags (optional PEP 440 .postN and SemVer +build) so PEP 440 or SemVer prereleases fail closed.
_GA_RELEASE_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:\.post(\d+))?(?:\+[0-9A-Za-z.-]+)?$")
_PRE_RANK = {"alpha": 1, "beta": 2, "preview": 3, "rc": 4}
BRT_TZ = dt.timezone(dt.timedelta(hours=-3))
SCION_URL_TAG_RE = re.compile(r"/releases/download/([^/]+)/")
WORKAROUND_PACKAGE_MAP: dict[str, tuple[str, ...]] = {
    "scion": ("scion",),
    "agent-team": ("agent-team", "scion-frontiers/agent-team"),
    "agents-cli": ("agents-cli", "google/agents-cli", "google-agents-cli"),
    "cxas-scrapi": ("cxas-scrapi", "GoogleCloudPlatform/cxas-scrapi"),
    "addyosmani": ("addyosmani", "addyosmani/agent-skills"),
}


def parse_scion_version(tag: str) -> tuple[int, int, int, int, int, int] | None:
    """Parses a valid Scion semver or nightly-YYYYMMDD tag into a sortable comparison tuple."""
    m = SCION_SEMVER_RE.match(tag.strip())
    if m:
        maj, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if m.group(4) is None:
            return (1, maj, minor, patch, 99, 0)
        return (1, maj, minor, patch, _PRE_RANK.get(m.group(4), 0), int(m.group(5)))
    nm = SCION_NIGHTLY_RE.match(tag.strip())
    if nm:
        return (0, int(nm.group(1)), 0, 0, 0, 0)
    return None


def is_newer_scion_tag(candidate: str, current: str) -> bool:
    """Returns True only when candidate parses cleanly and is strictly newer than current."""
    c_key = parse_scion_version(candidate)
    if c_key is None:
        return False
    cur_key = parse_scion_version(current)
    if cur_key is None:
        return candidate != current
    return c_key > cur_key


class _AllowlistedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Enforces HTTPS host allowlisting and strips Authorization across host boundaries (L12)."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        _assert_allowed_url(newurl)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            orig_host = urllib.parse.urlparse(req.full_url).hostname
            next_host = urllib.parse.urlparse(newurl).hostname
            if orig_host != next_host:
                new_req.remove_header("Authorization")
        return new_req


def _assert_allowed_url(url: str) -> None:
    """Rejects non-HTTPS URLs or hosts outside ALLOWED_HOSTS to prevent SSRF."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise ValueError(f"Blocked upstream URL outside GitHub HTTPS allowlist: {url}")


def _build_opener() -> urllib.request.OpenerDirector:
    """Creates an urllib opener enforcing allowlisted redirects without cross-host auth leaks."""
    return urllib.request.build_opener(_AllowlistedRedirectHandler())


def _github_headers(url: str, accept: str = "application/vnd.github+json") -> dict[str, str]:
    """Builds GitHub request headers, attaching a validated GITHUB_TOKEN only to api.github.com (B-12)."""
    headers = {"Accept": accept, "User-Agent": "gcp-fde-factories-upstream-sync/1.0"}
    token = read_secret("GITHUB_TOKEN", env_var="GITHUB_TOKEN")
    if token and urllib.parse.urlparse(url).hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_json(url: str, *, timeout: int = DEFAULT_TIMEOUT_S) -> Any:
    """Fetches and decodes JSON from an allowlisted GitHub API endpoint with secret redaction (B-12)."""
    _assert_allowed_url(url)
    req = urllib.request.Request(url, headers=_github_headers(url))
    try:
        with _build_opener().open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except ValueError as exc:
        raise ValueError(redact_secrets(str(exc))) from None


def fetch_bytes(url: str, *, timeout: int = DEFAULT_TIMEOUT_S, max_bytes: int = MAX_DOWNLOAD_BYTES) -> bytes:
    """Downloads bounded raw bytes from an allowlisted GitHub URL with secret redaction (B-12)."""
    _assert_allowed_url(url)
    req = urllib.request.Request(url, headers=_github_headers(url, accept="application/octet-stream"))
    chunks, total = [], 0
    try:
        with _build_opener().open(req, timeout=timeout) as resp:
            while buf := resp.read(65536):
                total += len(buf)
                if total > max_bytes:
                    raise ValueError(f"Upstream download exceeded {max_bytes} byte limit: {url}")
                chunks.append(buf)
    except ValueError as exc:
        raise ValueError(redact_secrets(str(exc))) from None
    return b"".join(chunks)


def _sha256_url(url: str, *, timeout: int = 60) -> str:
    """Streams an allowlisted GitHub tarball URL and returns its SHA-256 hex digest."""
    _assert_allowed_url(url)
    req = urllib.request.Request(url, headers=_github_headers(url, accept="application/octet-stream"))
    digest, total = hashlib.sha256(), 0
    with _build_opener().open(req, timeout=timeout) as resp:
        while buf := resp.read(65536):
            total += len(buf)
            if total > MAX_DOWNLOAD_BYTES:
                raise ValueError(f"Tarball exceeded {MAX_DOWNLOAD_BYTES} byte cap: {url}")
            digest.update(buf)
    return digest.hexdigest()


def _parse_checksums_asset(text: str, asset_name: str) -> str:
    """Extracts a 64-char SHA-256 digest for asset_name from a checksums manifest."""
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1].lstrip("*") == asset_name and SHA256_RE.match(parts[0].lower()):
            return parts[0].lower()
    return ""


def _validate_safe_rel_path(rel_path: str) -> str:
    """Normalizes and validates a POSIX relative path, rejecting traversal or control characters."""
    raw = str(rel_path or "")
    if "\x00" in raw or "\\" in raw:
        raise ValueError(f"Unsafe relative path in upstream snapshot: {rel_path!r}")
    clean = raw.lstrip("/")
    if not clean or clean.endswith("/"):
        raise ValueError(f"Empty or directory-only relative path in upstream snapshot: {rel_path!r}")
    parts = pathlib.PurePosixPath(clean).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Path traversal rejected in upstream snapshot: {rel_path!r}")
    return "/".join(parts)


def _sha256_tree_mapping(rel_to_bytes: dict[str, bytes]) -> str:
    """Computes a tree_sha256 digest over in-memory subtree bytes matching io_utils.sha256_tree path-part order (PR2-01)."""
    h = hashlib.sha256()
    for rel in sorted(rel_to_bytes, key=lambda item: pathlib.PurePosixPath(item).parts):
        if is_ignored_skill_path(pathlib.PurePosixPath(rel)):
            continue
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(rel_to_bytes[rel])
        h.update(b"\0")
    return h.hexdigest()


def extract_pinned_subtree_archive(
    tarball_bytes: bytes,
    skill_dirs: set[str],
    *,
    template_dirs: set[str] | None = None,
) -> dict[str, Any]:
    """Extracts tracked skill subtrees, template prompt files (agents.md, system-prompt.md), upstream_skills, and LICENSE.

    Ignores symlinks, hardlinks, and special files, rejects traversal paths inside tracked subtrees,
    and caps total extracted bytes (PR2-02, PR2-04).
    """
    norm_skill_dirs = {d.strip("/") for d in skill_dirs if d.strip("/")}
    norm_tpl_dirs = {d.strip("/") for d in (template_dirs or set()) if d.strip("/")}

    skill_files: dict[str, str] = {}
    template_files: dict[str, str] = {}
    upstream_skills: set[str] = set()
    license_text = ""
    extracted_total = 0

    with tarfile.open(fileobj=io.BytesIO(tarball_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            raw_parts = pathlib.PurePosixPath(member.name.lstrip("/")).parts
            if len(raw_parts) < 2:
                continue
            raw_rel = "/".join(raw_parts[1:])
            raw_pure = pathlib.PurePosixPath(raw_rel)

            # Record complete upstream skill directory inventory under skills/<name>/SKILL.md (R2-02).
            if len(raw_pure.parts) == 3 and raw_pure.parts[0] == "skills" and raw_pure.parts[2] == "SKILL.md":
                slug = raw_pure.parts[1]
                if SKILL_SLUG_RE.match(slug):
                    upstream_skills.add(slug)

            # Check tracked subtree membership before strict path validation so unrelated repo files do not abort extraction (PR2-04).
            candidate_skill = any(raw_rel.startswith(f"{sdir}/") for sdir in norm_skill_dirs)
            # Extract exactly the two eager prompt files release_kit.py composes so vendor/agent-team/templates stays a fixed point (PR2-02).
            candidate_tpl = (
                bool(norm_tpl_dirs)
                and raw_pure.parent.as_posix() in norm_tpl_dirs
                and raw_pure.name in ("agents.md", "system-prompt.md")
            )
            is_lic = raw_rel in ("LICENSE", "LICENSE.txt", "LICENSE.md")
            if not (candidate_skill or candidate_tpl or is_lic):
                continue

            rel = _validate_safe_rel_path(raw_rel)
            rel_pure = pathlib.PurePosixPath(rel)
            if is_ignored_skill_path(rel_pure):
                continue

            if member.size < 0 or extracted_total + member.size > MAX_EXTRACTED_BYTES:
                raise ValueError(f"Extracted upstream subtree exceeded {MAX_EXTRACTED_BYTES} byte safety cap.")
            fh = tf.extractfile(member)
            if fh is None:
                continue
            raw_bytes = fh.read(MAX_EXTRACTED_BYTES - extracted_total + 1)
            extracted_total += len(raw_bytes)
            if extracted_total > MAX_EXTRACTED_BYTES:
                raise ValueError(f"Extracted upstream subtree exceeded {MAX_EXTRACTED_BYTES} byte safety cap.")
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"Non-UTF-8 file '{rel}' found inside tracked upstream subtree.") from exc

            if candidate_skill:
                skill_files[rel] = text
            if candidate_tpl:
                template_files[rel] = text
            if is_lic and (not license_text or rel == "LICENSE"):
                license_text = text

    return {
        "skill_files": skill_files,
        "template_files": template_files,
        "upstream_skills": sorted(upstream_skills),
        "license_text": license_text,
        "subtree_complete": True,
    }


def fetch_latest_scion_release(*, include_nightly: bool = False) -> dict[str, str]:
    """Selects the highest GA Scion semver release, optionally including nightly-YYYYMMDD tags (H6).

    Rejects draft releases and semver prereleases by checking both the GitHub prerelease flag
    and the parsed tag suffix so fixtures without the boolean field remain strict GA.
    """
    candidates: list[tuple[tuple[int, int, int, int, int, int], dict[str, Any]]] = []
    for page in range(1, 4):
        releases = fetch_json(f"https://api.github.com/repos/GoogleCloudPlatform/scion/releases?per_page=100&page={page}")
        if not releases:
            break
        for rel in releases:
            if rel.get("draft"):
                continue
            tag = str(rel.get("tag_name") or "").strip()
            key = parse_scion_version(tag)
            if key is None:
                continue
            if key[0] == 0:
                if not include_nightly:
                    continue
            elif rel.get("prerelease") is True or key[4] < 99:
                continue
            candidates.append((key, rel))
        if len(releases) < 100:
            break
    if not candidates:
        raise ValueError("No qualifying GoogleCloudPlatform/scion release tag found across 300 releases.")

    selected = max(candidates, key=lambda pair: pair[0])[1]
    tag = str(selected["tag_name"]).strip()
    asset_name = "scion-linux-amd64.tar.gz"
    binary_url = f"https://github.com/GoogleCloudPlatform/scion/releases/download/{tag}/{asset_name}"
    checksum_url, sha256 = "", ""
    for asset in selected.get("assets") or []:
        name = str(asset.get("name") or "")
        if name == asset_name:
            if asset.get("browser_download_url"):
                binary_url = str(asset["browser_download_url"])
            raw_digest = str(asset.get("digest") or "")
            if raw_digest.startswith("sha256:") and SHA256_RE.match(raw_digest[7:].lower()):
                sha256 = raw_digest[7:].lower()
        if ("checksum" in name.lower() or "sha256sum" in name.lower()) and asset.get("browser_download_url"):
            checksum_url = str(asset["browser_download_url"])
    if not sha256 and checksum_url:
        try:
            sha256 = _parse_checksums_asset(fetch_bytes(checksum_url, max_bytes=1024 * 1024).decode("utf-8", errors="ignore"), asset_name)
        except (OSError, ValueError, urllib.error.URLError):
            sha256 = ""
    return {"tag": tag, "binary_url": binary_url, "binary_sha256": sha256 or _sha256_url(binary_url)}


def fetch_default_branch_head(repo_slug: str) -> dict[str, str]:
    """Resolves the latest default-branch commit SHA and SPDX license for a GitHub repository."""
    meta = fetch_json(f"https://api.github.com/repos/{repo_slug}")
    branch, spdx = str(meta.get("default_branch") or "main"), str((meta.get("license") or {}).get("spdx_id") or "")
    sha = str(fetch_json(f"https://api.github.com/repos/{repo_slug}/commits/{urllib.parse.quote(branch, safe='')}").get("sha") or "").lower()
    if not SHA40_RE.match(sha):
        raise ValueError(f"Invalid commit SHA returned for {repo_slug}: '{sha}'")
    return {"repository": repo_slug, "branch": branch, "commit": sha, "license": spdx}


def _ga_release_tag(rel: Any) -> tuple[str, tuple[int, int, int, int]] | None:
    """Returns `(tag, sort_key)` when a GitHub release object represents a published GA tag, else None."""
    if not isinstance(rel, dict) or rel.get("draft") is True or rel.get("prerelease") is True:
        return None
    tag = str(rel.get("tag_name") or "").strip()
    m = _GA_RELEASE_TAG_RE.match(tag)
    if not m:
        return None
    return tag, (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4) or 0))


def _resolve_latest_ga_release_tag(repo_slug: str) -> str | None:
    """Returns the latest published GA release tag, falling back to a bounded releases scan if latest is non-GA."""
    latest = fetch_json(f"https://api.github.com/repos/{repo_slug}/releases/latest")
    parsed = _ga_release_tag(latest)
    if parsed is not None:
        return parsed[0]
    best: tuple[tuple[int, int, int, int], str] | None = None
    for page in range(1, 4):
        releases = fetch_json(f"https://api.github.com/repos/{repo_slug}/releases?per_page=100&page={page}")
        if not isinstance(releases, list) or not releases:
            break
        for rel in releases:
            cand = _ga_release_tag(rel)
            if cand is not None and (best is None or cand[1] > best[0]):
                best = (cand[1], cand[0])
        if len(releases) < 100:
            break
    return best[1] if best is not None else None


def fetch_latest_tag_release(repo_slug: str) -> dict[str, str]:
    """Resolves the latest published GA GitHub release tag and its exact commit SHA."""
    meta = fetch_json(f"https://api.github.com/repos/{repo_slug}")
    spdx = str((meta.get("license") or {}).get("spdx_id") or "")
    tag = _resolve_latest_ga_release_tag(repo_slug)
    if not tag:
        raise ValueError(f"No qualifying published GA GitHub release found for {repo_slug}.")
    sha = str(fetch_json(f"https://api.github.com/repos/{repo_slug}/commits/{urllib.parse.quote(tag, safe='')}").get("sha") or "").lower()
    if not SHA40_RE.match(sha):
        raise ValueError(f"Invalid tag commit SHA returned for {repo_slug}@{tag}: '{sha}'")
    return {"repository": repo_slug, "tag": tag, "commit": sha, "license": spdx}


def fetch_pinned_files(repo_slug: str, commit: str, paths: list[str]) -> dict[str, str]:
    """Fetches pinned raw repository files by immutable 40-char commit SHA with normalized keys."""
    if not SHA40_RE.match(commit):
        raise ValueError(f"Refusing to fetch file content with non-40-char SHA: '{commit}'")
    return {
        p.lstrip("/"): fetch_bytes(f"https://raw.githubusercontent.com/{repo_slug}/{commit}/{p.lstrip('/')}", max_bytes=2 * 1024 * 1024).decode("utf-8")
        for p in paths
    }


def fetch_live_snapshot(repo_root: pathlib.Path, components: list[str], *, include_nightly: bool = False) -> tuple[dict[str, Any], dict[str, str]]:
    """Collects live upstream pins and full vendored subtrees per component from pinned commit tarballs (H6, F-03)."""
    lock_cfg = load_yaml(repo_root / "skills.lock")
    paths_by_repo: dict[str, list[str]] = {}
    skill_dirs_by_repo: dict[str, set[str]] = {}
    for entry in lock_cfg.get("skills", []):
        repo_slug = str(entry["repository"])
        rel = str(entry["path"]).lstrip("/")
        paths_by_repo.setdefault(repo_slug, []).append(rel)
        skill_dirs_by_repo.setdefault(repo_slug, set()).add(pathlib.PurePosixPath(rel).parent.as_posix())
    team_tpl_dirs = {
        str(tpl["path"]).lstrip("/")
        for tpl in (lock_cfg.get("templates") or [])
        if isinstance(tpl, dict) and tpl.get("repository") == "scion-frontiers/agent-team" and tpl.get("path")
    }

    snapshot: dict[str, Any] = {}
    fetch_errors: dict[str, str] = {}
    for comp in components:
        try:
            if comp == "scion":
                snapshot["scion"] = fetch_latest_scion_release(include_nightly=include_nightly)
            elif comp in ("agents-cli", "agent-team", "addyosmani"):
                info = (
                    fetch_latest_tag_release(COMPONENT_REPOS[comp])
                    if comp in TAG_RELEASE_COMPONENTS
                    else fetch_default_branch_head(COMPONENT_REPOS[comp])
                )
                repo_slug, commit = info["repository"], info["commit"]
                tar_bytes = fetch_bytes(f"https://github.com/{repo_slug}/archive/{commit}.tar.gz", timeout=60)
                extracted = extract_pinned_subtree_archive(
                    tar_bytes,
                    skill_dirs_by_repo.get(repo_slug, set()),
                    template_dirs=team_tpl_dirs if comp == "agent-team" else None,
                )
                info["skill_files"] = extracted["skill_files"]
                info["upstream_skills"] = extracted["upstream_skills"]
                info["subtree_complete"] = True
                if extracted["license_text"]:
                    info["license_text"] = extracted["license_text"]
                if comp == "agent-team":
                    info["template_files"] = extracted["template_files"]
                snapshot[comp] = info
            elif comp == "cxas-scrapi":
                info = fetch_latest_tag_release(COMPONENT_REPOS[comp])
                info["skill_files"] = fetch_pinned_files(info["repository"], info["commit"], paths_by_repo.get(info["repository"], []))
                info["tarball_sha256"] = _sha256_url(f"https://github.com/GoogleCloudPlatform/cxas-scrapi/archive/{info['commit']}.tar.gz")
                snapshot[comp] = info
            else:
                raise ValueError(f"Unknown upstream component: {comp}")
        except Exception as exc:  # noqa: BLE001
            fetch_errors[comp] = str(exc)
    return snapshot, fetch_errors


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
    addy_pin_path = repo_root / "vendor" / "addyosmani-agent-skills" / "UPSTREAM_PIN.yaml"
    addy_pin = load_yaml(addy_pin_path) if addy_pin_path.is_file() else {}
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
        "addyosmani": {"repository": "addyosmani/agent-skills", "commit": str(addy_pin.get("commit") or repo_commits.get("addyosmani/agent-skills", ""))},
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


def _patch_upstream_pin_yaml(
    raw: str,
    *,
    label: str,
    commit: str,
    tag: str | None = None,
    upstream_skills: list[str] | None = None,
) -> str:
    """Updates commit, optional tag, and optional upstream_skills inventory in UPSTREAM_PIN.yaml (R2-02)."""
    out = _sub_required(r'(^commit:\s*"?)([0-9a-f]{40})("?)', lambda m: f"{m.group(1)}{commit}{m.group(3)}", raw, f"{label} commit")
    if tag is not None:
        out = _sub_required(r'(^tag:\s*"?)([^"\n]+)("?)', lambda m: f"{m.group(1)}{tag}{m.group(3)}", out, f"{label} tag")
    if upstream_skills is not None:
        clean_skills = sorted({str(s).strip() for s in upstream_skills if str(s).strip()})
        if not clean_skills or any(not SKILL_SLUG_RE.match(s) for s in clean_skills):
            raise ValueError(f"Invalid upstream_skills list for {label}: {clean_skills!r}")
        rendered = "upstream_skills:\n" + "".join(f"  - {s}\n" for s in clean_skills)
        # Match optional trailing newline on the final bullet so files lacking a trailing LF never leave stale items (PR2-09).
        if re.search(r"^upstream_skills:\n(?:  - [^\n]+(?:\n|$))*", out, flags=re.MULTILINE):
            out = re.sub(r"^upstream_skills:\n(?:  - [^\n]+(?:\n|$))*", rendered, out, count=1, flags=re.MULTILINE)
        else:
            out = out.rstrip("\n") + "\n" + rendered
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
    """Updates pinned versions and 40-char commits inside NOTICE regardless of item numbering."""
    out = raw
    if "scion" in snapshot:
        tag = str(snapshot["scion"]["tag"])
        out = _sub_required(r"(\d+\. GoogleCloudPlatform/scion\n   - License: [^\n]+\n   - Version: )([^\s(]+)", lambda m: f"{m.group(1)}{tag}", out, "NOTICE scion")
    if "agent-team" in snapshot:
        c = str(snapshot["agent-team"]["commit"]).lower()
        out = _sub_required(r"(\d+\. scion-frontiers/agent-team\n   - License: [^\n]+\n   - Commit: )([0-9a-f]{40})", lambda m: f"{m.group(1)}{c}", out, "NOTICE agent-team")
    if "cxas-scrapi" in snapshot:
        c = str(snapshot["cxas-scrapi"]["commit"]).lower()
        out = _sub_required(r"(\d+\. GoogleCloudPlatform/cxas-scrapi[^\n]*\n   - License: [^\n]+\n   - Version: [^\n]+\(Commit )([0-9a-f]{40})(\))", lambda m: f"{m.group(1)}{c}{m.group(3)}", out, "NOTICE cxas-scrapi")
    if "addyosmani" in snapshot:
        c = str(snapshot["addyosmani"]["commit"]).lower()
        out = _sub_required(r"(\d+\. addyosmani/agent-skills\n   - License: [^\n]+\n   - Commit: )([0-9a-f]{40})", lambda m: f"{m.group(1)}{c}", out, "NOTICE addyosmani")
    if "agents-cli" in snapshot and snapshot["agents-cli"].get("tag"):
        c, tag = str(snapshot["agents-cli"]["commit"]).lower(), str(snapshot["agents-cli"]["tag"])
        out = _sub_required(r"(\d+\. google/agents-cli[^\n]*\n   - License: [^\n]+\n   - Version: )([^\s]+)( \(Commit )([0-9a-f]{40})(\))", lambda m: f"{m.group(1)}{tag}{m.group(3)}{c}{m.group(5)}", out, "NOTICE agents-cli")
    return out


def _patch_skills_lock(
    raw: str,
    repo_updates: dict[str, dict[str, Any]],
    today_brt: str,
    new_baselines: dict[str, int] | None,
    *,
    skill_tree_digests: dict[tuple[str, str], str] | None = None,
    template_tree_digests: dict[str, str] | None = None,
) -> str:
    """Updates changed skills.lock skill and template blocks in place with recalculated sha256 and tree_sha256."""
    out = _sub_required(r"(^generated_date_brt:\s*')([^']+)(')", lambda m: f"{m.group(1)}{today_brt}{m.group(3)}", raw, "skills.lock generated_date_brt")
    for role, count in (new_baselines or {}).items():
        out = _sub_required(rf"(^  {re.escape(role)}:\s*)(\d+)", lambda m, c=count: f"{m.group(1)}{c}", out, f"skills.lock baseline {role}")

    m_tpl = re.search(r"^templates:\n", out, flags=re.MULTILINE)
    skills_part = out[: m_tpl.start()] if m_tpl else out
    templates_part = out[m_tpl.start() :] if m_tpl else ""

    tree_map = skill_tree_digests or {}
    blocks = re.split(r"(?=^- name: )", skills_part, flags=re.MULTILINE)
    patched: list[str] = [blocks[0]]
    for blk in blocks[1:]:
        m_name = re.search(r"^- name:\s*([^\n]+)$", blk, re.MULTILINE)
        m_repo = re.search(r"^  repository:\s*([^\n]+)$", blk, re.MULTILINE)
        m_path = re.search(r"^  path:\s*([^\n]+)$", blk, re.MULTILINE)
        m_up = re.search(r"^  upstream_uri:\s*([^\n]+)$", blk, re.MULTILINE)
        repo_slug = m_repo.group(1).strip() if m_repo else ""
        if repo_slug not in repo_updates or not m_path or not m_up or not m_name:
            patched.append(blk)
            continue
        upd = repo_updates[repo_slug]
        skill_name = m_name.group(1).strip().strip("'\"")
        rel_path = m_path.group(1).strip().lstrip("/")
        skill_files = {_validate_safe_rel_path(k): v for k, v in (upd.get("skill_files") or {}).items()}
        if rel_path not in skill_files:
            raise ValueError(f"Missing skill_files content for changed lock entry '{repo_slug}:{rel_path}'.")
        content = str(skill_files[rel_path])
        new_commit = str(upd["commit"]).lower()
        new_lines = len(content.splitlines())
        new_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        up_uri = m_up.group(1).strip()
        pinned = f"{up_uri}@{new_commit}" if up_uri.startswith("gh://") else re.sub(r"/tree/[^/]+/", f"/tree/{new_commit}/", up_uri)
        blk = _sub_required(r"(^  pinned_uri:\s*)([^\n]+)", lambda m, v=pinned: f"{m.group(1)}{v}", blk, f"{rel_path} pinned_uri")
        blk = _sub_required(r"(^  commit:\s*)([0-9a-f]{40})", lambda m, v=new_commit: f"{m.group(1)}{v}", blk, f"{rel_path} commit")
        blk = _sub_required(r"(^  lines:\s*)(\d+)", lambda m, v=new_lines: f"{m.group(1)}{v}", blk, f"{rel_path} lines")
        blk = _sub_required(r"(^  sha256:\s*)([0-9a-f]{64})", lambda m, v=new_sha: f"{m.group(1)}{v}", blk, f"{rel_path} sha256")
        if (repo_slug, skill_name) in tree_map:
            new_tree = tree_map[(repo_slug, skill_name)]
            blk = _sub_required(r"(^  tree_sha256:\s*)([0-9a-f]{64})", lambda m, v=new_tree: f"{m.group(1)}{v}", blk, f"{rel_path} tree_sha256")
        patched.append(blk)

    patched_templates = templates_part
    if templates_part and "scion-frontiers/agent-team" in repo_updates:
        team_commit = str(repo_updates["scion-frontiers/agent-team"]["commit"]).lower()
        tpl_digests = template_tree_digests or {}
        t_blocks = re.split(r"(?=^- name: )", templates_part, flags=re.MULTILINE)
        t_out: list[str] = [t_blocks[0]]
        for tblk in t_blocks[1:]:
            m_tname = re.search(r"^- name:\s*([^\n]+)$", tblk, re.MULTILINE)
            if not m_tname:
                t_out.append(tblk)
                continue
            tname = m_tname.group(1).strip().strip("'\"")
            if tname not in tpl_digests:
                raise ValueError(f"Missing computed template tree_sha256 for changed template '{tname}'.")
            tblk = _sub_required(r"(^  commit:\s*)([0-9a-f]{40})", lambda m, v=team_commit: f"{m.group(1)}{v}", tblk, f"template {tname} commit")
            tblk = _sub_required(r"(^  tree_sha256:\s*)([0-9a-f]{64})", lambda m, v=tpl_digests[tname]: f"{m.group(1)}{v}", tblk, f"template {tname} tree_sha256")
            t_out.append(tblk)
        patched_templates = "".join(t_out)

    return "".join(patched) + patched_templates


def _plan_vendored_subtree_replacement(
    repo_root: pathlib.Path,
    vendor_rel: pathlib.Path,
    managed_subdirs: dict[str, str],
    incoming_files: dict[str, str],
    *,
    required_files_per_subdir: dict[str, tuple[str, ...]],
    label: str,
) -> tuple[list[tuple[pathlib.Path, bytes, str]], list[tuple[pathlib.Path, str]], dict[str, str]]:
    """Computes atomic writes, stale-file deletes, and exact tree_sha256 per managed vendored subtree (F-03)."""
    norm_incoming: dict[str, bytes] = {}
    for raw_rel, content in incoming_files.items():
        clean = _validate_safe_rel_path(raw_rel)
        if not any(clean.startswith(f"{sdir}/") for sdir in managed_subdirs.values()):
            raise ValueError(
                f"Refusing unexpected file '{clean}' outside managed {label} subtrees ({sorted(managed_subdirs.values())})."
            )
        norm_incoming[clean] = str(content).encode("utf-8")

    writes: list[tuple[pathlib.Path, bytes, str]] = []
    deletes: list[tuple[pathlib.Path, str]] = []
    tree_digests: dict[str, str] = {}
    vendor_root = repo_root / vendor_rel

    for item_name, subdir_rel in sorted(managed_subdirs.items()):
        prefix = f"{subdir_rel}/"
        subtree_incoming = {
            rel[len(prefix) :]: data
            for rel, data in norm_incoming.items()
            if rel.startswith(prefix)
        }
        for req_name in required_files_per_subdir.get(item_name, ()):
            if req_name not in subtree_incoming:
                raise ValueError(
                    f"Refusing label-only {label} bump without re-vendored '{subdir_rel}/{req_name}'."
                )

        tree_digests[item_name] = _sha256_tree_mapping(subtree_incoming)

        for rel_inside, payload in sorted(subtree_incoming.items()):
            rel_under_vendor = f"{subdir_rel}/{rel_inside}"
            abs_dst = assert_no_symlink_escape(repo_root, vendor_root / rel_under_vendor)
            writes.append((abs_dst, payload, (vendor_rel / rel_under_vendor).as_posix()))

        disk_subdir = vendor_root / subdir_rel
        if disk_subdir.is_dir():
            for existing in sorted(p for p in disk_subdir.rglob("*") if p.is_file()):
                rel_inside = existing.relative_to(disk_subdir).as_posix()
                if is_ignored_skill_path(pathlib.PurePosixPath(rel_inside)):
                    continue
                if rel_inside not in subtree_incoming:
                    abs_del = assert_no_symlink_escape(repo_root, existing)
                    deletes.append((abs_del, existing.relative_to(repo_root).as_posix()))

    return writes, deletes, tree_digests


def _require_complete_vendored_snapshot(comp: str, snap: dict[str, Any]) -> list[str]:
    """Refuses legacy or partial offline snapshots lacking subtree_complete=True and upstream_skills (PR2-03)."""
    if snap.get("subtree_complete") is not True:
        raise ValueError(
            f"Refusing incomplete or legacy snapshot for '{comp}' (missing subtree_complete: true). "
            "Re-fetch the snapshot with `fde-factory bump --check --snapshot-out` so nested references are not deleted."
        )
    raw_inv = snap.get("upstream_skills")
    if not isinstance(raw_inv, list) or not raw_inv:
        raise ValueError(
            f"Refusing snapshot for '{comp}' missing non-empty 'upstream_skills' inventory (R2-02, PR2-03)."
        )
    return [str(s) for s in raw_inv]


def _stage_writes(
    repo_root: pathlib.Path,
    snapshot: dict[str, Any],
    changed: set[str],
    today_brt: str,
) -> tuple[list[tuple[pathlib.Path, bytes, str]], list[tuple[pathlib.Path, str]]]:
    """Computes all planned pin and subtree updates in memory before touching disk."""
    writes: list[tuple[pathlib.Path, bytes, str]] = []
    deletes: list[tuple[pathlib.Path, str]] = []
    filtered = {k: snapshot[k] for k in changed if k in snapshot}
    lock_cfg = load_yaml(repo_root / "skills.lock")

    compat_path = repo_root / "compat.yaml"
    orig_compat = compat_path.read_text(encoding="utf-8")
    patched_compat = _patch_root_compat(orig_compat, filtered)
    if patched_compat != orig_compat:
        writes.append((compat_path, patched_compat.encode("utf-8"), "compat.yaml"))

    if "scion" in changed:
        tag = str(snapshot["scion"]["tag"])
        contract_path = repo_root / "canaries/scion/cli_contract.json"
        if contract_path.is_file():
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
            contract["scion_version"] = tag
            writes.append((contract_path, (json.dumps(contract, indent=2) + "\n").encode("utf-8"), "canaries/scion/cli_contract.json"))
        walkthrough_path = repo_root / "docs/HANDS_ON_WALKTHROUGH.md"
        if walkthrough_path.is_file():
            orig_wt = walkthrough_path.read_text(encoding="utf-8")
            patched_wt = re.sub(r'^SCION_VER="[^"]*"', lambda _: f'SCION_VER="{tag}"', orig_wt, flags=re.MULTILINE)
            new_sha = str(snapshot["scion"].get("binary_sha256") or "").strip()
            if new_sha:
                patched_wt = re.sub(r'^SCION_SHA="[^"]*"', lambda _: f'SCION_SHA="{new_sha}"', patched_wt, flags=re.MULTILINE)
            if patched_wt != orig_wt:
                writes.append((walkthrough_path, patched_wt.encode("utf-8"), "docs/HANDS_ON_WALKTHROUGH.md"))

    new_baselines: dict[str, int] | None = None
    template_tree_digests: dict[str, str] = {}
    if "agent-team" in changed:
        team_snap = snapshot["agent-team"]
        team_inv = _require_complete_vendored_snapshot("agent-team", team_snap)
        commit = str(team_snap["commit"]).lower()
        tpl_root = repo_root / VENDOR_ROOTS["scion-frontiers/agent-team"]
        locked_tpls = {
            str(t["name"]): str(t["path"]).lstrip("/")
            for t in (lock_cfg.get("templates") or [])
            if isinstance(t, dict) and t.get("repository") == "scion-frontiers/agent-team"
        }
        req_tpl_files = {name: ("agents.md", "system-prompt.md") for name in locked_tpls}
        fetched_tpls = dict(team_snap.get("template_files") or {})
        t_writes, t_deletes, template_tree_digests = _plan_vendored_subtree_replacement(
            repo_root,
            VENDOR_ROOTS["scion-frontiers/agent-team"],
            locked_tpls,
            fetched_tpls,
            required_files_per_subdir=req_tpl_files,
            label="agent-team template_files",
        )
        writes.extend(t_writes)
        deletes.extend(t_deletes)

        norm_tpls = {_validate_safe_rel_path(k): str(v) for k, v in fetched_tpls.items()}
        lock_baselines = lock_cfg.get("layer0_baseline_lines") or {}
        new_baselines = {
            str(role): total
            for role in lock_baselines
            if (total := sum(len(norm_tpls.get(f"templates/{role}/{fn}", "").splitlines()) for fn in ("agents.md", "system-prompt.md"))) > 0
        }
        pin_path = tpl_root / "UPSTREAM_PIN.yaml"
        pin_out = _patch_upstream_pin_yaml(
            pin_path.read_text(encoding="utf-8"),
            label="agent-team UPSTREAM_PIN.yaml",
            commit=commit,
            upstream_skills=team_inv,
        )
        writes.append((pin_path, pin_out.encode("utf-8"), "vendor/agent-team/UPSTREAM_PIN.yaml"))
        if team_snap.get("license_text"):
            writes.append((tpl_root / "LICENSE", str(team_snap["license_text"]).encode("utf-8"), "vendor/agent-team/LICENSE"))

    if "agents-cli" in changed:
        cli = snapshot["agents-cli"]
        cli_inv = _require_complete_vendored_snapshot("agents-cli", cli)
        cli_ver = str(cli.get("tag") or "").lstrip("v")
        if not cli_ver:
            raise ValueError("agents-cli snapshot requires a release tag (for example 'v1.18.0').")
        cli_root = repo_root / VENDOR_ROOTS["google/agents-cli"]
        pin_path = cli_root / "UPSTREAM_PIN.yaml"
        pin_out = _patch_upstream_pin_yaml(
            pin_path.read_text(encoding="utf-8"),
            label="agents-cli UPSTREAM_PIN.yaml",
            commit=str(cli["commit"]).lower(),
            tag=str(cli["tag"]),
            upstream_skills=cli_inv,
        )
        writes.append((pin_path, pin_out.encode("utf-8"), "vendor/agents-cli/UPSTREAM_PIN.yaml"))
        if cli.get("license_text"):
            writes.append((cli_root / "LICENSE", str(cli["license_text"]).encode("utf-8"), "vendor/agents-cli/LICENSE"))
        adk_df = repo_root / "packs/adk/Dockerfile"
        if adk_df.is_file():
            df_out = _sub_required(r"(^ARG\s+AGENTS_CLI_VERSION=)([^\s]+)", lambda m: f"{m.group(1)}{cli_ver}", adk_df.read_text(encoding="utf-8"), "adk Dockerfile AGENTS_CLI_VERSION")
            writes.append((adk_df, df_out.encode("utf-8"), "packs/adk/Dockerfile"))

    if "addyosmani" in changed:
        addy_snap = snapshot["addyosmani"]
        addy_inv = _require_complete_vendored_snapshot("addyosmani", addy_snap)
        addy_root = repo_root / VENDOR_ROOTS["addyosmani/agent-skills"]
        addy_pin_path = addy_root / "UPSTREAM_PIN.yaml"
        if addy_pin_path.is_file():
            addy_pin_out = _patch_upstream_pin_yaml(
                addy_pin_path.read_text(encoding="utf-8"),
                label="addyosmani UPSTREAM_PIN.yaml",
                commit=str(addy_snap["commit"]).lower(),
                upstream_skills=addy_inv,
            )
            writes.append((addy_pin_path, addy_pin_out.encode("utf-8"), "vendor/addyosmani-agent-skills/UPSTREAM_PIN.yaml"))
        if addy_snap.get("license_text"):
            writes.append((addy_root / "LICENSE", str(addy_snap["license_text"]).encode("utf-8"), "vendor/addyosmani-agent-skills/LICENSE"))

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
    skill_tree_digests: dict[tuple[str, str], str] = {}
    if repo_updates:
        for repo_slug, upd in repo_updates.items():
            vendor_rel = VENDOR_ROOTS.get(repo_slug)
            if vendor_rel is None:
                continue
            managed_skills: dict[str, str] = {}
            req_per_skill: dict[str, tuple[str, ...]] = {}
            for entry in lock_cfg.get("skills", []):
                if str(entry.get("repository") or "") != repo_slug:
                    continue
                sname = str(entry["name"])
                rel_md = pathlib.PurePosixPath(str(entry["path"]).lstrip("/"))
                managed_skills[sname] = rel_md.parent.as_posix()
                req_per_skill[sname] = (rel_md.name,)
            s_writes, s_deletes, s_digests = _plan_vendored_subtree_replacement(
                repo_root,
                vendor_rel,
                managed_skills,
                dict(upd.get("skill_files") or {}),
                required_files_per_subdir=req_per_skill,
                label=f"{repo_slug} skill_files",
            )
            writes.extend(s_writes)
            deletes.extend(s_deletes)
            for sname, td in s_digests.items():
                skill_tree_digests[(repo_slug, sname)] = td

        lock_path = repo_root / "skills.lock"
        patched_lock = _patch_skills_lock(
            lock_path.read_text(encoding="utf-8"),
            repo_updates,
            today_brt,
            new_baselines,
            skill_tree_digests=skill_tree_digests,
            template_tree_digests=template_tree_digests,
        )
        writes.append((lock_path, patched_lock.encode("utf-8"), "skills.lock"))

    return writes, deletes


def _prune_empty_dirs(start_dir: pathlib.Path, stop_root: pathlib.Path) -> None:
    """Removes empty directories upward from start_dir while staying strictly below stop_root."""
    cur = start_dir
    stop = stop_root.resolve()
    while cur.exists() and cur.is_dir() and cur.resolve() != stop and cur.resolve().is_relative_to(stop):
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _rollback_fs(originals: dict[pathlib.Path, tuple[bytes, int] | None], repo_root: pathlib.Path) -> None:
    """Restores overwritten or deleted files with original modes and removes newly created files plus empty dirs (PR2-05)."""
    vendor_base = repo_root / "vendor"
    for path, orig_entry in originals.items():
        if orig_entry is not None:
            orig_bytes, orig_mode = orig_entry
            atomic_write_bytes(path, orig_bytes, mode=orig_mode)
        elif path.exists():
            path.unlink()
            if vendor_base.is_dir():
                _prune_empty_dirs(path.parent, vendor_base)


def apply_upstream_bump(
    repo_root: pathlib.Path,
    snapshot: dict[str, Any],
    *,
    today_brt: str | None = None,
    fetch_errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Stages all pin and full-subtree updates in memory, commits atomically, and rolls back if validation fails."""
    plan = plan_upstream_drift(repo_root, snapshot, fetch_errors=fetch_errors)
    if not plan["has_drift"]:
        return {**plan, "applied": False, "updated_files": [], "deleted_files": [], "validation_errors": []}

    changed = set(plan["changed_components"])
    date_str = today_brt or dt.datetime.now(BRT_TZ).strftime("%Y-%m-%d")
    writes, deletes = _stage_writes(repo_root, snapshot, changed, date_str)
    effective_writes: list[tuple[pathlib.Path, bytes, str, int]] = []
    originals: dict[pathlib.Path, tuple[bytes, int] | None] = {}
    for path, payload, rel in writes:
        if path.is_file():
            cur_bytes = path.read_bytes()
            cur_mode = path.stat().st_mode & 0o777
            # Skip no-op writes so unchanged vendored files keep exact mtime/mode and are not misreported (PR2-05).
            if cur_bytes == payload:
                continue
            originals.setdefault(path, (cur_bytes, cur_mode))
            effective_writes.append((path, payload, rel, cur_mode))
        else:
            originals.setdefault(path, None)
            effective_writes.append((path, payload, rel, 0o644))
    for path, _ in deletes:
        if path.is_file():
            originals.setdefault(path, (path.read_bytes(), path.stat().st_mode & 0o777))
        else:
            originals.setdefault(path, None)

    vendor_base = repo_root / "vendor"
    try:
        for path, payload, _, mode in effective_writes:
            atomic_write_bytes(path, payload, mode=mode)
        for path, _ in deletes:
            if path.exists():
                path.unlink()
                if vendor_base.is_dir():
                    _prune_empty_dirs(path.parent, vendor_base)
        val_errors = (
            verify_skills_lock(
                repo_root / "skills.lock",
                repo_root / "compat.yaml",
                repo_root=repo_root,
                verify_content=True,
            )
            + check_cross_pack_compat_parity(repo_root)
            + check_upstream_pin_consistency(repo_root)
        )
    except Exception:
        _rollback_fs(originals, repo_root)
        raise

    if val_errors:
        _rollback_fs(originals, repo_root)
        return {**plan, "applied": False, "updated_files": [], "deleted_files": [], "validation_errors": val_errors}

    return {
        **plan,
        "applied": True,
        "updated_files": sorted({rel for _, _, rel, _ in effective_writes}),
        "deleted_files": sorted({rel for _, rel in deletes}),
        "validation_errors": [],
    }


def fetch_advisory_pip_notices(
    repo_root: pathlib.Path,
    snapshot: dict[str, Any],
    *,
    components: list[str] | None = None,
    fetch_remote: bool = False,
) -> list[str]:
    """Collects non-mutating advisory notices for pinned cxas-scrapi and google-adk pip versions.

    Reads compat.yaml and compares already-fetched cxas-scrapi release tags without modifying
    packages or failing the check. Queries google/adk-python on GitHub only when fetch_remote
    is True and agents-cli is part of the checked scope.
    """
    compat_path = repo_root / "compat.yaml"
    if not compat_path.is_file():
        return []
    compat = load_yaml(compat_path) or {}
    packs = compat.get("packs") or {}
    notices: list[str] = []

    cx_target = snapshot.get("cxas-scrapi") if isinstance(snapshot, dict) else None
    cx_tag = str(cx_target.get("tag") or "").strip() if isinstance(cx_target, dict) else ""
    if cx_tag:
        cx_blocks = [
            ((packs.get("gecx") or {}).get("toolchain") or {}).get("cxas_scrapi") or {},
            (compat.get("toolchain") or {}).get("cxas_scrapi") or {},
        ]
        cx_pips = sorted({str(cfg.get("pip_version") or "").strip() for cfg in cx_blocks if str(cfg.get("pip_version") or "").strip()})
        cx_rel_ver = cx_tag.removeprefix("v")
        mismatched = [ver for ver in cx_pips if ver != cx_rel_ver]
        if cx_rel_ver and mismatched:
            notices.append(
                f"cxas-scrapi: pinned pip_version {', '.join(mismatched)} differs from release tag {cx_tag} "
                "(verify PyPI and update both compat.yaml blocks, packs/gecx/Dockerfile, "
                "packs/gecx/toolchain-manifest.json, and NOTICE manually)."
            )

    scope = set(components or snapshot.keys())
    if fetch_remote and "agents-cli" in scope:
        adk_cfg = ((packs.get("adk") or {}).get("toolchain") or {}).get("google_adk") or {}
        adk_pip = str(adk_cfg.get("pip_version") or "").strip()
        if adk_pip:
            try:
                tag = _resolve_latest_ga_release_tag("google/adk-python")
                if tag and tag.removeprefix("v") != adk_pip:
                    notices.append(
                        f"google-adk: pinned pip_version {adk_pip} differs from release tag {tag} "
                        "(verify PyPI and update compat.yaml, packs/adk/Dockerfile, and packs/adk/toolchain-manifest.json manually)."
                    )
            except Exception as exc:  # noqa: BLE001
                # Keep advisory lookup best-effort so transient GitHub errors never mask real drift.
                notices.append(f"google-adk: release lookup failed ({type(exc).__name__}).")
    return notices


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
    if report.get("pip_notices"):
        lines.extend(["", "### Advisory Pip Notices (Manual Verification)"])
        for notice in report["pip_notices"]:
            lines.append(f"- {notice}")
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

    if args.check:
        try:
            report["pip_notices"] = fetch_advisory_pip_notices(
                repo_root,
                snapshot,
                components=components,
                fetch_remote=args.snapshot is None,
            )
        except Exception as exc:  # noqa: BLE001
            # Isolate advisory read errors so an already computed drift report still renders and keeps its exit code.
            report["pip_notices"] = [f"advisory pip notice check failed ({type(exc).__name__})."]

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
        if report.get("deleted_files"):
            print(f"Deleted stale files ({len(report['deleted_files'])}): {', '.join(report['deleted_files'])}")
        for notice in report.get("pip_notices") or []:
            print(f"  [INFO] {notice}")
        for err in report.get("validation_errors") or []:
            print(f"  [FAIL] {err}")

    if report.get("validation_errors"):
        return 1
    if report.get("fetch_errors"):
        return 4
    if args.check and args.fail_on_drift and report.get("has_drift"):
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main())
