#!/usr/bin/env python3
"""Container-packaged CI checks for customer Verdict Gate workflows (W1-5b).

Packages GitHub label provenance verification, synthetic-data PII scanning,
AI-instruction bridge parity checks, and fail-closed deploy_target parsing
inside /opt/gcp-fde/ so customer repositories stay air-gap safe without
duplicating inline Python across pack workflows.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

ALLOWED_GITHUB_API_HOST = "api.github.com"
ALLOWED_DEPLOY_TARGETS = re.compile(r"^(none|cloud-run|custom|gke)$")
REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
DIGITS_RE = re.compile(r"^[0-9]+$")
ALLOWED_LABELER_PERMS = frozenset({"admin", "maintain"})

PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "cpf": re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"),
    "credit_card": re.compile(r"\b(?:\d{4}[- ]?){3}\d{4}\b"),
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "bearer_token": re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}"),
}


def _sanitize_token(raw: str) -> str:
    """Strips surrounding whitespace first and rejects embedded CR or LF bytes in tokens (Q05-F2, B-12)."""
    clean = raw.strip()
    if "\r" in clean or "\n" in clean:
        raise ValueError("GH_TOKEN contains embedded CR or LF characters.")
    return clean


def _redact_secret(message: str, secret: str) -> str:
    """Replaces any secret token occurrences before emitting errors."""
    if not secret:
        return message
    return message.replace(secret, "[REDACTED]")


def _assert_github_api_url(url: str) -> None:
    """Enforces HTTPS requests to api.github.com only."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != ALLOWED_GITHUB_API_HOST:
        raise ValueError(f"Blocked non-GitHub API URL: {url}")


def _fetch_github_json(url: str, token: str, *, timeout: int = 20) -> Any:
    """Fetches a GitHub REST JSON document with strict host and header controls."""
    _assert_github_api_url(url)
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "gcp-fde-factories-ci-verdict-checks/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise RuntimeError(_redact_secret(f"GitHub API request failed: {exc}", token)) from None


def verify_label_provenance(
    *,
    label: str,
    repo: str,
    pr_num: str,
    pr_author: str,
    token: str,
    allow_same_author_admin: bool = False,
    fetch_fn: Callable[[str, str], Any] = _fetch_github_json,
) -> tuple[bool, str]:
    """Confirms a human maintainer applied the requested PR label (ADV-H1).

    By default, the function rejects labels applied by the PR author.
    Set allow_same_author_admin=True only when a solo maintainer uses a shared PAT.
    """
    clean_label = label.strip()
    clean_repo = repo.strip()
    clean_pr = pr_num.strip()
    clean_author = pr_author.strip().lower()
    if not clean_label:
        return False, "Missing label name."
    if not REPO_SLUG_RE.fullmatch(clean_repo):
        return False, f"Invalid GITHUB_REPOSITORY '{clean_repo}'."
    if not DIGITS_RE.fullmatch(clean_pr):
        return False, f"Invalid PR number '{clean_pr}'."
    if not clean_author:
        return False, "Missing PR author login."
    try:
        clean_token = _sanitize_token(token)
    except ValueError as exc:
        return False, str(exc)
    if not clean_token:
        return False, "Missing GH_TOKEN for GitHub label provenance verification."

    actor: dict[str, Any] | None = None
    for page in range(1, 6):
        events_url = f"https://api.github.com/repos/{clean_repo}/issues/{clean_pr}/events?per_page=100&page={page}"
        events = fetch_fn(events_url, clean_token)
        if not isinstance(events, list):
            return False, "Unexpected non-list payload from GitHub issue events API."
        for ev in events:
            if ev.get("event") == "labeled" and (ev.get("label") or {}).get("name") == clean_label:
                actor = ev.get("actor") or {}
        if len(events) < 100:
            break

    login = str((actor or {}).get("login") or "").strip()
    actor_type = str((actor or {}).get("type") or "")
    # Reject bot accounts unconditionally so automated identities never self-approve protected labels.
    if not login or actor_type != "User" or login.endswith("[bot]"):
        return False, f"Label '{clean_label}' must be applied by an independent human maintainer (got '{login}')."
    same_author = login.lower() == clean_author
    if same_author and not allow_same_author_admin:
        return False, f"Label '{clean_label}' must be applied by an independent human maintainer (got '{login}')."

    quoted_login = urllib.parse.quote(login, safe="")
    perm_url = f"https://api.github.com/repos/{clean_repo}/collaborators/{quoted_login}/permission"
    perm_data = fetch_fn(perm_url, clean_token)
    perm = str((perm_data or {}).get("permission") or "") if isinstance(perm_data, dict) else ""
    if perm not in ALLOWED_LABELER_PERMS:
        return False, f"Labeler '{login}' holds '{perm}' permission (requires admin or maintain)."

    if same_author:
        return (
            True,
            f"Label '{clean_label}' verified via solo/PAT opt-in (--allow-same-author-admin): "
            f"applied by maintainer '{login}' ({perm}). Configure a GitHub App on the Hub for independent provenance.",
        )
    return True, f"Label '{clean_label}' verified: applied by independent maintainer '{login}' ({perm})."


def scan_pii(paths: list[pathlib.Path]) -> list[str]:
    """Scans files and directories for synthetic-data PII or bearer token leaks."""
    hits: list[str] = []
    for root in paths:
        targets = [root] if root.is_file() else (sorted(root.rglob("*")) if root.is_dir() else [])
        for file_path in targets:
            if not file_path.is_file():
                continue
            text = file_path.read_text(encoding="utf-8", errors="ignore")
            for name, pattern in PII_PATTERNS.items():
                if pattern.search(text):
                    hits.append(f"Blocked pattern '{name}' detected in {file_path}")
    return hits


def check_ai_bridge(root: pathlib.Path) -> list[str]:
    """Confirms AGENTS.md exists and any present CLAUDE.md or GEMINI.md matches or includes @AGENTS.md."""
    errors: list[str] = []
    agents_file = root / "AGENTS.md"
    if not agents_file.is_file():
        return ["Missing required AI instruction file: AGENTS.md"]
    agents_bytes = agents_file.read_bytes()
    # Greenfield factory-onboard repos emit AGENTS.md and CLAUDE.md without requiring GEMINI.md.
    for sibling_name in ("CLAUDE.md", "GEMINI.md"):
        sibling = root / sibling_name
        if not sibling.is_file():
            continue
        sib_bytes = sibling.read_bytes()
        if sib_bytes == agents_bytes:
            continue
        lines = [ln.strip() for ln in sib_bytes.decode("utf-8", errors="ignore").splitlines()]
        if "@AGENTS.md" not in lines:
            errors.append(f"{sibling_name} must either match AGENTS.md or include an @AGENTS.md bridge.")
    return errors


def read_deploy_target(raw_yaml: str) -> str:
    """Parses a factory YAML document and returns a validated deploy_target value."""
    import yaml

    data = yaml.safe_load(raw_yaml)
    if not isinstance(data, dict):
        raise ValueError("Factory config must contain a YAML mapping.")
    target = str(data.get("deploy_target") or "none").strip()
    if not ALLOWED_DEPLOY_TARGETS.fullmatch(target):
        raise ValueError(f"Invalid deploy_target '{target}'. Allowed: none, cloud-run, custom, gke.")
    return target


def _build_parser() -> argparse.ArgumentParser:
    """Builds the CLI parser for container-packaged Verdict Gate checks."""
    parser = argparse.ArgumentParser(description="Container-packaged checks for Verdict Gate workflows.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_label = sub.add_parser("verify-label", help="Verify human maintainer provenance for a PR label.")
    p_label.add_argument("--label", required=True, help="Exact PR label name to verify.")
    p_label.add_argument("--repo", default="", help="Override GITHUB_REPOSITORY (owner/repo).")
    p_label.add_argument("--pr", default="", help="Override PR_NUM.")
    p_label.add_argument("--author", default="", help="Override PR_AUTHOR.")
    p_label.add_argument(
        "--allow-same-author-admin",
        action="store_true",
        help="Allow a human admin or maintainer to satisfy a label on their own PR (solo/PAT fallback).",
    )

    p_pii = sub.add_parser("scan-pii", help="Scan evals or manifest paths for PII and bearer tokens.")
    p_pii.add_argument("--paths", nargs="+", required=True, type=pathlib.Path, help="Files or directories to scan.")

    p_bridge = sub.add_parser("check-ai-bridge", help="Enforce AGENTS.md, CLAUDE.md, and GEMINI.md parity.")
    p_bridge.add_argument("--root", type=pathlib.Path, default=pathlib.Path("."), help="Repository root directory.")

    p_target = sub.add_parser("read-deploy-target", help="Parse and validate deploy_target from stdin or --file.")
    p_target.add_argument("--file", type=pathlib.Path, default=None, help="YAML file path (reads stdin when omitted).")

    return parser


def main(argv: list[str] | None = None) -> int:
    """Dispatches Verdict Gate CI checks and exits non-zero on policy failure."""
    args = _build_parser().parse_args(argv)
    if args.command == "verify-label":
        try:
            ok, msg = verify_label_provenance(
                label=args.label,
                repo=args.repo or os.environ.get("GITHUB_REPOSITORY", ""),
                pr_num=args.pr or os.environ.get("PR_NUM", ""),
                pr_author=args.author or os.environ.get("PR_AUTHOR", ""),
                token=os.environ.get("GH_TOKEN", ""),
                allow_same_author_admin=bool(args.allow_same_author_admin),
            )
        except RuntimeError as exc:
            print(f"::error::{exc}", file=sys.stderr)
            return 1
        if not ok:
            print(f"::error::{msg}", file=sys.stderr)
            return 1
        print(msg)
        return 0

    if args.command == "scan-pii":
        hits = scan_pii(list(args.paths))
        if hits:
            for item in hits:
                print(f"::error::{item}", file=sys.stderr)
            return 1
        print("PII and secret scan clean.")
        return 0

    if args.command == "check-ai-bridge":
        errors = check_ai_bridge(args.root)
        if errors:
            for err in errors:
                print(f"::error::{err}", file=sys.stderr)
            return 1
        print("AI instruction bridge parity clean.")
        return 0

    if args.command == "read-deploy-target":
        raw = args.file.read_text(encoding="utf-8") if args.file is not None else sys.stdin.read()
        try:
            print(read_deploy_target(raw))
        except (ValueError, Exception) as exc:
            print(f"::error::{exc}", file=sys.stderr)
            return 1
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
