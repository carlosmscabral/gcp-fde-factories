"""GitHub REST API upstream resolver, semver comparator, and checksum fetcher (Issue #1).

Queries pinned upstream repositories over an HTTPS host allowlist, strips Authorization on
cross-host redirects, ranks Scion releases by semver to prevent downgrades, and isolates
per-component fetch errors so one broken upstream never blocks the rest.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from scripts.lib.io_utils import read_secret, redact_secrets

from scripts.lib.io_utils import load_yaml

ALLOWED_HOSTS = {"api.github.com", "github.com", "codeload.github.com", "raw.githubusercontent.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SCION_SEMVER_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-(preview|alpha|beta|rc)\.(\d+))?$")
SCION_NIGHTLY_RE = re.compile(r"^nightly-(\d{8})$")
DEFAULT_TIMEOUT_S = 30
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024

COMPONENT_REPOS: dict[str, str] = {
    "scion": "GoogleCloudPlatform/scion", "agent-team": "scion-frontiers/agent-team",
    "agents-cli": "google/agents-cli", "addyosmani": "addyosmani/agent-skills",
    "playwright-cli": "microsoft/playwright-cli", "cxas-scrapi": "GoogleCloudPlatform/cxas-scrapi",
}
_PRE_RANK = {"alpha": 1, "beta": 2, "preview": 3, "rc": 4}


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


def fetch_latest_scion_release(*, include_nightly: bool = False) -> dict[str, str]:
    """Paginates Scion releases and selects the highest semver tag rather than newest date (H6)."""
    candidates: list[tuple[tuple[int, int, int, int, int, int], dict[str, Any]]] = []
    for page in range(1, 4):
        releases = fetch_json(f"https://api.github.com/repos/GoogleCloudPlatform/scion/releases?per_page=100&page={page}")
        if not releases:
            break
        for rel in releases:
            if rel.get("draft"):
                continue
            tag = str(rel.get("tag_name") or "").strip()
            if not include_nightly and tag.startswith("nightly-"):
                continue
            key = parse_scion_version(tag)
            if key is not None:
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


def fetch_latest_tag_release(repo_slug: str) -> dict[str, str]:
    """Resolves the latest non-draft GitHub release tag and its exact commit SHA."""
    meta = fetch_json(f"https://api.github.com/repos/{repo_slug}")
    spdx = str((meta.get("license") or {}).get("spdx_id") or "")
    tag = str(fetch_json(f"https://api.github.com/repos/{repo_slug}/releases/latest").get("tag_name") or "").strip()
    if not tag:
        raise ValueError(f"Missing release tag for {repo_slug}.")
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
    """Collects live upstream pins and raw artifacts per component, isolating individual failures (H6)."""
    lock_cfg = load_yaml(repo_root / "skills.lock")
    paths_by_repo: dict[str, list[str]] = {}
    for entry in lock_cfg.get("skills", []):
        paths_by_repo.setdefault(str(entry["repository"]), []).append(str(entry["path"]).lstrip("/"))
    tpl_root = repo_root / "vendor" / "agent-team"
    team_tpl_paths = [p.relative_to(tpl_root).as_posix() for p in sorted((tpl_root / "templates").rglob("*.md"))] if (tpl_root / "templates").is_dir() else []

    snapshot: dict[str, Any] = {}
    fetch_errors: dict[str, str] = {}
    for comp in components:
        try:
            if comp == "scion":
                snapshot["scion"] = fetch_latest_scion_release(include_nightly=include_nightly)
            elif comp == "agents-cli":
                info = fetch_latest_tag_release(COMPONENT_REPOS[comp])
                info["skill_files"] = fetch_pinned_files(info["repository"], info["commit"], paths_by_repo.get(info["repository"], []))
                snapshot[comp] = info
            elif comp in COMPONENT_REPOS:
                info = fetch_default_branch_head(COMPONENT_REPOS[comp])
                info["skill_files"] = fetch_pinned_files(info["repository"], info["commit"], paths_by_repo.get(info["repository"], []))
                if comp == "agent-team" and team_tpl_paths:
                    info["template_files"] = fetch_pinned_files(info["repository"], info["commit"], team_tpl_paths)
                if comp == "cxas-scrapi":
                    info["tarball_sha256"] = _sha256_url(f"https://github.com/GoogleCloudPlatform/cxas-scrapi/archive/{info['commit']}.tar.gz")
                snapshot[comp] = info
            else:
                raise ValueError(f"Unknown upstream component: {comp}")
        except Exception as exc:  # noqa: BLE001
            fetch_errors[comp] = str(exc)
    return snapshot, fetch_errors
