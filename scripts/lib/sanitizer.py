"""Public repository sanitization gate (Stage 2 of the two-stage clean-room pipeline).

Checks generic internal-link regexes, corp domains and emails, PII patterns, optional
workstation-only Tier-C denylist patterns loaded at runtime (never committed in source),
salted n-gram hashes, and mandatory `source:` citations on normative pack and core skills.
"""
from __future__ import annotations

import functools
import hashlib
import os
import pathlib
import re

INTERNAL_PATTERNS: dict[str, re.Pattern[str]] = {
    "go_shortlink": re.compile(r"(?<![A-Za-z0-9_/-])go/(?!no-go\b)[A-Za-z0-9][A-Za-z0-9_-]{1,}\b", re.I),
    "buganizer_link": re.compile(r"(?<![A-Za-z0-9_/-])b/\d{5,}\b", re.I),
    "cl_link": re.compile(r"(?<![A-Za-z0-9_/-])cl/\d{6,}\b", re.I),
    "xid_link": re.compile(r"(?<![A-Za-z0-9_/-])xid/\d{5,}\b", re.I),
    "corp_domain": re.compile(r"\b[a-z0-9-]+\.corp\.google\.com\b", re.I),
    "googlers_host": re.compile(r"\b[a-z0-9-]+\.c\.googlers\.com\b", re.I),
    "google_email": re.compile(r"\b[A-Za-z0-9._%+-]+@(?:corp\.)?google\.com\b", re.I),
    "altostrat_email": re.compile(r"\b[A-Za-z0-9._%+-]+@(?:[a-z0-9-]+\.)?altostrat\.com\b", re.I),
    "gtemp_email": re.compile(r"\b[A-Za-z0-9._%+-]+@gtempaccount\.com\b", re.I),
    "google3_path": re.compile(r"(?:/google/src/files/|//depot/google3/)"),
    "workstation_home_path": re.compile(r"/usr/local/google/home/[a-z0-9._-]+", re.I),
    "internal_sandbox_org": re.compile(r"\bargolis\b", re.I),
    "internal_ge_license": re.compile(r"\binternal_gemini_ent(?:_[a-z0-9_]+)?\b", re.I),
}

SECRET_PATTERNS: dict[str, re.Pattern[str]] = {
    "gcp_api_key": re.compile(r"\bAIza[0-9A-Za-z\-_]{25,}\b"),
    "github_pat": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{12,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    "oauth_access_token": re.compile(r"\bya29\.[0-9A-Za-z\-_]{15,}\b"),
    "private_key_block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}

PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "cpf": re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"),
    "credit_card": re.compile(r"\b(?:\d{4}[- ]?){3}\d{4}\b"),
}

TOKEN_RE = re.compile(r"[a-z0-9]+")
NGRAM_TOKEN_RE = re.compile(r"[a-z0-9_-]+")
TEST_FIXTURE_ALLOW_MARKER = "sanitizer: allow-negative-test"
SELF_REL_PATH = "scripts/lib/sanitizer.py"

SOURCE_LINE_RE = re.compile(r"^\s*-\s*source:\s*(https://\S+|canaries/\S+)\s*$")
TEXT_SUFFIXES = {
    ".md", ".mdx", ".yaml", ".yml", ".json", ".jsonl", ".html", ".tf", ".tftpl", ".tfvars",
    ".sh", ".py", ".txt", ".toml", ".lock", ".Dockerfile", ".mjs", ".astro", ".ts", ".css",
}
TEXT_FILENAMES = {"Dockerfile", "NOTICE", "Makefile", ".gitignore"}
SKIP_DIRS = {".git", ".venv", "__pycache__", ".terraform", "dist", ".pytest_cache", "node_modules", ".astro"}

# Salted SHA-256 single-token hashes block internal tool codenames without naming them in public source.
INTERNAL_CODENAME_SALT = "gcp-fde-factories-cleanroom-v1"
BLOCKED_INTERNAL_TOKEN_HASHES: frozenset[str] = frozenset({
    "32afa9eba9a4a2f89027ae7af786878d8b777ce23f9787cf900f71b0f4ded39a",
    "3ba60c1453c6561a491fab4bcbd44737d7d3baa0cfe978b8413b52ecc8bc8894",
})


@functools.lru_cache(maxsize=16384)
def _salted_token_digest(token_salt: str, token: str) -> str:
    """Computes and caches the salted SHA-256 hex digest for one lowercase token."""
    return hashlib.sha256(f"{token_salt}:{token}".encode("utf-8")).hexdigest()


def _is_scannable_file(path: pathlib.Path) -> bool:
    """Returns True when path matches a scannable text suffix or exact filename."""
    return (
        path.suffix in TEXT_SUFFIXES
        or path.name in TEXT_FILENAMES
        or path.name.endswith(".Dockerfile")
        or path.name.endswith(".tfvars.example")
    )


def load_runtime_denylist(denylist_path: pathlib.Path | None = None) -> list[re.Pattern[str]]:
    """Loads optional untracked Tier-C denylist regexes from SANITIZER_DENYLIST_FILE or path."""
    target = denylist_path
    if target is None:
        env_path = os.environ.get("SANITIZER_DENYLIST_FILE", "").strip()
        target = pathlib.Path(env_path) if env_path else None
    if not (target and target.is_file()):
        return []
    patterns: list[re.Pattern[str]] = []
    for raw in target.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        patterns.append(re.compile(re.escape(line), re.I))
    return patterns


def scan_text_for_leaks(
    text: str,
    rel_path: str,
    salted_ngram_hashes: set[str] | None = None,
    salt: str = "",
    extra_denylist: list[re.Pattern[str]] | None = None,
    blocked_token_hashes: frozenset[str] | set[str] = BLOCKED_INTERNAL_TOKEN_HASHES,
    token_salt: str = INTERNAL_CODENAME_SALT,
) -> list[str]:
    """Scans a single text payload for internal Google references, PII, denylist hits, and salted hashes."""
    findings: list[str] = []
    denylist = load_runtime_denylist() if extra_denylist is None else extra_denylist
    is_test_file = rel_path.startswith("tests/")

    for line_no, line in enumerate(text.splitlines(), 1):
        # Allow explicitly marked negative-test fixtures strictly inside tests/ so CI can scan all test files.
        if is_test_file and TEST_FIXTURE_ALLOW_MARKER in line:
            continue
        for label, pat in INTERNAL_PATTERNS.items():
            if pat.search(line):
                findings.append(f"{rel_path}:{line_no} matched prohibited internal pattern '{label}'.")
        for label, pat in SECRET_PATTERNS.items():
            if pat.search(line):
                findings.append(f"{rel_path}:{line_no} matched prohibited secret pattern '{label}'.")
        for label, pat in PII_PATTERNS.items():
            if pat.search(line):
                findings.append(f"{rel_path}:{line_no} matched prohibited PII pattern '{label}'.")
        for idx, pat in enumerate(denylist, 1):
            if pat.search(line):
                findings.append(f"{rel_path}:{line_no} matched runtime Tier-C denylist rule #{idx}.")
        if blocked_token_hashes:
            for tok in set(TOKEN_RE.findall(line.lower())):
                digest = _salted_token_digest(token_salt, tok)
                if digest in blocked_token_hashes:
                    findings.append(
                        f"{rel_path}:{line_no} matched prohibited internal codename hash {digest[:12]}."
                    )

    if salted_ngram_hashes:
        tokens = NGRAM_TOKEN_RE.findall(text.lower())
        for i in range(max(0, len(tokens) - 2)):
            ngram = " ".join(tokens[i : i + 3])
            digest = hashlib.sha256(f"{salt}:{ngram}".encode("utf-8")).hexdigest()
            if digest in salted_ngram_hashes:
                findings.append(f"{rel_path}: matched blocked salted 3-gram hash {digest[:12]}.")

    return findings


def check_skill_sources(skill_md: pathlib.Path, rel_path: str) -> list[str]:
    """Verifies that every H2 section in a pack or core skill declares at least one `source:` line."""
    findings: list[str] = []
    lines = skill_md.read_text(encoding="utf-8").splitlines()
    current_heading: str | None = None
    has_source = False

    for line in lines:
        if line.startswith("## "):
            if current_heading and not has_source:
                findings.append(
                    f"{rel_path}: section '{current_heading}' lacks a '- source: <url|canaries/...>' citation."
                )
            current_heading = line[3:].strip()
            has_source = False
        elif SOURCE_LINE_RE.match(line):
            has_source = True

    if current_heading and not has_source:
        findings.append(
            f"{rel_path}: section '{current_heading}' lacks a '- source: <url|canaries/...>' citation."
        )
    return findings


def scan_repository(
    repo_root: pathlib.Path,
    scan_tests: bool = True,
    denylist_path: pathlib.Path | None = None,
) -> list[str]:
    """Scans repository files for public sanitization violations and missing skill citations."""
    findings: list[str] = []
    extra_denylist = load_runtime_denylist(denylist_path)
    root = repo_root.resolve()

    # Prune ignored directories in-place so os.walk never traverses .git, node_modules, or .venv.
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        cur_dir = pathlib.Path(dirpath)
        rel_dir = cur_dir.relative_to(root)
        if not scan_tests and rel_dir.parts and rel_dir.parts[0] == "tests":
            dirnames[:] = []
            continue

        for fname in sorted(filenames):
            path = cur_dir / fname
            if not _is_scannable_file(path):
                continue
            rel = path.relative_to(root).as_posix()
            # Skip only the exact sanitizer implementation file, never arbitrary files named sanitizer.py.
            if rel == SELF_REL_PATH:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            findings.extend(scan_text_for_leaks(text, rel, extra_denylist=extra_denylist))

            if fname == "SKILL.md" and (rel.startswith("packs/") or rel.startswith("core-gcp-fde/")):
                findings.extend(check_skill_sources(path, rel))

    return findings
