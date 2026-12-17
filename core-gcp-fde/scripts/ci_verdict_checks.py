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
ALLOWED_DEPLOY_TARGETS = re.compile(r"^(none|cloud-run|custom|gke|agent-engine|ces)$")
REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
DIGITS_RE = re.compile(r"^[0-9]+$")
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
ALLOWED_LABELER_PERMS = frozenset({"admin", "maintain"})
# Refuse solo-PAT self-approval on break-glass labels so an agent cannot silence gates (C1).
BREAK_GLASS_LABELS = frozenset({"no-verdict-approved"})
MAX_EVENT_PAGES = 30
MAX_REVIEW_PAGES = 10
# Allow RFC 2606 reserved synthetic email domains so clean fixtures do not trigger false PII errors (L2).
RFC2606_EMAIL_EXACT_DOMAINS = frozenset({"example.com", "example.org", "example.net"})
RFC2606_EMAIL_SUFFIXES = (".example", ".invalid", ".test", ".localhost")

PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "cpf": re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"),
    "credit_card": re.compile(r"\b(?:\d{4}[- ]?){3}\d{4}\b"),
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b"),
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


def _is_rfc2606_email_domain(domain: str) -> bool:
    """Returns True when an email domain belongs to RFC 2606 reserved synthetic domains (L2)."""
    clean = domain.strip().lower().rstrip(".")
    if clean in RFC2606_EMAIL_EXACT_DOMAINS:
        return True
    return any(clean.endswith(sfx) for sfx in RFC2606_EMAIL_SUFFIXES)


def _effective_collaborator_role(perm_data: Any) -> str:
    """Returns the collaborator's effective role, preferring role_name so GitHub 'maintain' is recognized (N12)."""
    if not isinstance(perm_data, dict):
        return ""
    role_name = str(perm_data.get("role_name") or "").strip().lower()
    if role_name in ALLOWED_LABELER_PERMS:
        return role_name
    perm = str(perm_data.get("permission") or "").strip().lower()
    return perm or role_name


def verify_sha_approval(
    *,
    repo: str,
    pr_num: str,
    head_sha: str,
    pr_author: str,
    token: str,
    fetch_fn: Callable[[str, str], Any] = _fetch_github_json,
) -> tuple[bool, str]:
    """Confirms an independent human maintainer submitted an APPROVED review for the exact head_sha (C1, H1)."""
    clean_repo = repo.strip()
    clean_pr = pr_num.strip()
    clean_sha = head_sha.strip().lower()
    clean_author = pr_author.strip().lower()
    if not REPO_SLUG_RE.fullmatch(clean_repo):
        return False, f"Invalid GITHUB_REPOSITORY '{clean_repo}'."
    if not DIGITS_RE.fullmatch(clean_pr):
        return False, f"Invalid PR number '{clean_pr}'."
    if not SHA40_RE.fullmatch(clean_sha):
        return False, f"Invalid head_sha '{clean_sha}'. Expected 40-character lowercase hex SHA."
    if not clean_author:
        return False, "Missing PR author login."
    try:
        clean_token = _sanitize_token(token)
    except ValueError as exc:
        return False, str(exc)
    if not clean_token:
        return False, "Missing GH_TOKEN for SHA-bound review verification."

    # Track the latest decision per reviewer for head_sha so a later CHANGES_REQUESTED revokes approval.
    latest_by_reviewer: dict[str, tuple[str, str]] = {}
    truncated = False
    for page in range(1, MAX_REVIEW_PAGES + 1):
        reviews_url = f"https://api.github.com/repos/{clean_repo}/pulls/{clean_pr}/reviews?per_page=100&page={page}"
        reviews = fetch_fn(reviews_url, clean_token)
        if not isinstance(reviews, list):
            return False, "Unexpected non-list payload from GitHub pull request reviews API."
        for rev in reviews:
            if not isinstance(rev, dict):
                continue
            state = str(rev.get("state") or "").strip().upper()
            if state not in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
                continue
            user = rev.get("user") if isinstance(rev.get("user"), dict) else {}
            login = str(user.get("login") or "").strip()
            user_type = str(user.get("type") or "")
            commit_id = str(rev.get("commit_id") or "").strip().lower()
            if not login or user_type != "User" or login.endswith("[bot]"):
                continue
            if login.lower() == clean_author:
                continue
            latest_by_reviewer[login] = (state, commit_id)
        if len(reviews) < 100:
            break
        if page == MAX_REVIEW_PAGES:
            truncated = True

    if truncated:
        return False, f"Pull request #{clean_pr} exceeded {MAX_REVIEW_PAGES * 100} reviews. Failing closed."

    for login, (state, commit_id) in latest_by_reviewer.items():
        if state != "APPROVED" or commit_id != clean_sha:
            continue
        quoted_login = urllib.parse.quote(login, safe="")
        perm_url = f"https://api.github.com/repos/{clean_repo}/collaborators/{quoted_login}/permission"
        perm_data = fetch_fn(perm_url, clean_token)
        perm = _effective_collaborator_role(perm_data)
        if perm in ALLOWED_LABELER_PERMS:
            return True, f"SHA {clean_sha[:12]} approved by independent maintainer '{login}' ({perm})."

    return False, f"No independent maintainer APPROVED review matches head SHA {clean_sha}."


def verify_label_provenance(
    *,
    label: str,
    repo: str,
    pr_num: str,
    pr_author: str,
    token: str,
    head_sha: str = "",
    allow_same_author_admin: bool = False,
    fetch_fn: Callable[[str, str], Any] = _fetch_github_json,
) -> tuple[bool, str]:
    """Confirms a human maintainer applied the requested PR label and binds approval to head_sha when supplied (C1, H1).

    By default, the function rejects labels applied by the PR author.
    Break-glass labels refuse allow_same_author_admin unconditionally to prevent solo-PAT self-bypass.
    """
    clean_label = label.strip()
    clean_repo = repo.strip()
    clean_pr = pr_num.strip()
    clean_author = pr_author.strip().lower()
    clean_sha = head_sha.strip().lower()
    if not clean_label:
        return False, "Missing label name."
    if allow_same_author_admin and clean_label in BREAK_GLASS_LABELS:
        return (
            False,
            f"Break-glass label '{clean_label}' refuses --allow-same-author-admin. "
            "Use native GitHub ruleset bypass_actors or an independent maintainer approval.",
        )
    if not REPO_SLUG_RE.fullmatch(clean_repo):
        return False, f"Invalid GITHUB_REPOSITORY '{clean_repo}'."
    if not DIGITS_RE.fullmatch(clean_pr):
        return False, f"Invalid PR number '{clean_pr}'."
    if not clean_author:
        return False, "Missing PR author login."
    if clean_sha and not SHA40_RE.fullmatch(clean_sha):
        return False, f"Invalid head_sha '{clean_sha}'. Expected 40-character lowercase hex SHA."
    try:
        clean_token = _sanitize_token(token)
    except ValueError as exc:
        return False, str(exc)
    if not clean_token:
        return False, "Missing GH_TOKEN for GitHub label provenance verification."

    actor: dict[str, Any] | None = None
    truncated = False
    for page in range(1, MAX_EVENT_PAGES + 1):
        events_url = f"https://api.github.com/repos/{clean_repo}/issues/{clean_pr}/events?per_page=100&page={page}"
        events = fetch_fn(events_url, clean_token)
        if not isinstance(events, list):
            return False, "Unexpected non-list payload from GitHub issue events API."
        for ev in events:
            if ev.get("event") == "labeled" and (ev.get("label") or {}).get("name") == clean_label:
                actor = ev.get("actor") or {}
        if len(events) < 100:
            break
        if page == MAX_EVENT_PAGES:
            truncated = True

    if truncated:
        return False, f"Issue #{clean_pr} exceeded {MAX_EVENT_PAGES * 100} events. Failing closed on label provenance."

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
    perm = _effective_collaborator_role(perm_data)
    if perm not in ALLOWED_LABELER_PERMS:
        return False, f"Labeler '{login}' holds '{perm}' permission (requires admin or maintain)."

    # Bind label provenance to head_sha via an independent APPROVED review whenever head_sha is supplied (C1, H1).
    if clean_sha and not same_author:
        ok_sha, sha_msg = verify_sha_approval(
            repo=clean_repo,
            pr_num=clean_pr,
            head_sha=clean_sha,
            pr_author=clean_author,
            token=clean_token,
            fetch_fn=fetch_fn,
        )
        if not ok_sha:
            return False, f"Label '{clean_label}' lacks SHA-bound review approval for {clean_sha[:12]}: {sha_msg}"

    if same_author:
        return (
            True,
            f"Label '{clean_label}' verified via solo/PAT opt-in (--allow-same-author-admin): "
            f"applied by maintainer '{login}' ({perm}). Configure a GitHub App on the Hub for independent provenance.",
        )
    if clean_sha:
        return True, f"Label '{clean_label}' verified for SHA {clean_sha[:12]}: applied by independent maintainer '{login}' ({perm})."
    return True, f"Label '{clean_label}' verified: applied by independent maintainer '{login}' ({perm})."


def scan_pii(paths: list[pathlib.Path]) -> list[str]:
    """Scans files and directories for PII or bearer token leaks while allowing RFC 2606 synthetic emails (L2)."""
    hits: list[str] = []
    for root in paths:
        targets = [root] if root.is_file() else (sorted(root.rglob("*")) if root.is_dir() else [])
        for file_path in targets:
            if not file_path.is_file():
                continue
            text = file_path.read_text(encoding="utf-8", errors="ignore")
            for name, pattern in PII_PATTERNS.items():
                if name == "email":
                    bad_emails = [
                        m.group(0)
                        for m in pattern.finditer(text)
                        if not _is_rfc2606_email_domain(m.group(1))
                    ]
                    if bad_emails:
                        hits.append(f"Blocked pattern 'email' detected in {file_path}")
                elif pattern.search(text):
                    hits.append(f"Blocked pattern '{name}' detected in {file_path}")
    return hits


def check_duplicate_eval_names(
    evals_dir: pathlib.Path,
    *,
    app_dir: pathlib.Path | None = None,
) -> list[str]:
    """Detects duplicate evaluation display names and hidden app-dir evaluations folders (M6)."""
    import yaml

    errors: list[str] = []
    if app_dir is not None and (app_dir / "evaluations").exists():
        errors.append(
            f"Disallowed hidden evaluations directory '{app_dir / 'evaluations'}'. Keep all evaluations under evals/."
        )
    for sub_name in ("goldens", "tool_tests"):
        sub_dir = evals_dir / sub_name
        if not sub_dir.is_dir():
            continue
        seen: dict[str, str] = {}
        for yaml_file in sorted(sub_dir.glob("*.y*ml")):
            if not yaml_file.is_file():
                continue
            try:
                docs = list(yaml.safe_load_all(yaml_file.read_text(encoding="utf-8")))
            except (OSError, yaml.YAMLError) as exc:
                errors.append(f"Unreadable eval YAML {yaml_file}: {exc}")
                continue
            for doc in docs:
                if not isinstance(doc, dict):
                    continue
                entries = doc.get("evaluations") if isinstance(doc.get("evaluations"), list) else [doc]
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    raw_name = (
                        entry.get("displayName")
                        or entry.get("display_name")
                        or entry.get("evaluationName")
                        or entry.get("evaluation_name")
                        or entry.get("name")
                        or ""
                    )
                    norm = str(raw_name).strip().lower()
                    if not norm:
                        continue
                    rel = yaml_file.name
                    if norm in seen:
                        errors.append(
                            f"Duplicate evaluation name '{raw_name}' in {sub_name}/{rel} shadows {sub_name}/{seen[norm]} (M6)."
                        )
                    else:
                        seen[norm] = rel
    return errors


def read_allowed_surfaces(raw_yaml: str) -> str:
    """Parses not_verifiable_in_sandbox from a factory YAML document into a single-line CSV string (N14)."""
    import yaml

    data = yaml.safe_load(raw_yaml)
    if not isinstance(data, dict):
        raise ValueError("Factory config must contain a YAML mapping.")
    raw_items = data.get("not_verifiable_in_sandbox") or []
    if not isinstance(raw_items, list):
        raise ValueError("not_verifiable_in_sandbox must be a list of strings.")
    cleaned: list[str] = []
    for item in raw_items:
        val = str(item).strip()
        if not val:
            continue
        if "\r" in val or "\n" in val:
            raise ValueError("not_verifiable_in_sandbox entries must not contain CR or LF characters.")
        cleaned.append(val)
    return ",".join(cleaned)


def read_e2e_flag(raw_yaml: str) -> str:
    """Returns 'true' when commands.e2e is non-empty in factory YAML, otherwise 'false' (N1)."""
    import yaml

    data = yaml.safe_load(raw_yaml)
    if not isinstance(data, dict):
        raise ValueError("Factory config must contain a YAML mapping.")
    cmds = data.get("commands") if isinstance(data.get("commands"), dict) else {}
    return "true" if str(cmds.get("e2e") or "").strip() else "false"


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
        raise ValueError(f"Invalid deploy_target '{target}'. Allowed: none, cloud-run, custom, gke, agent-engine, ces.")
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
    p_label.add_argument("--head-sha", default="", help="Require an independent APPROVED review bound to this 40-char commit SHA.")
    p_label.add_argument(
        "--allow-same-author-admin",
        action="store_true",
        help="Allow a human admin or maintainer to satisfy a non-break-glass label on their own PR (solo/PAT fallback).",
    )

    p_review = sub.add_parser("verify-review", help="Verify an independent maintainer APPROVED review bound to head SHA.")
    p_review.add_argument("--repo", default="", help="Override GITHUB_REPOSITORY (owner/repo).")
    p_review.add_argument("--pr", default="", help="Override PR_NUM.")
    p_review.add_argument("--author", default="", help="Override PR_AUTHOR.")
    p_review.add_argument("--head-sha", default="", help="40-character PR head commit SHA (defaults to PR_HEAD_SHA).")

    p_pii = sub.add_parser("scan-pii", help="Scan evals or manifest paths for PII and bearer tokens.")
    p_pii.add_argument("--paths", nargs="+", required=True, type=pathlib.Path, help="Files or directories to scan.")

    p_evals = sub.add_parser("check-eval-names", help="Reject duplicate evaluation names or hidden app-dir evaluations.")
    p_evals.add_argument("--evals-dir", type=pathlib.Path, default=pathlib.Path("evals"), help="Path to evals directory.")
    p_evals.add_argument("--app-dir", type=pathlib.Path, default=None, help="Optional CXAS app directory to inspect.")

    p_bridge = sub.add_parser("check-ai-bridge", help="Enforce AGENTS.md, CLAUDE.md, and GEMINI.md parity.")
    p_bridge.add_argument("--root", type=pathlib.Path, default=pathlib.Path("."), help="Repository root directory.")

    p_target = sub.add_parser("read-deploy-target", help="Parse and validate deploy_target from stdin or --file.")
    p_target.add_argument("--file", type=pathlib.Path, default=None, help="YAML file path (reads stdin when omitted).")

    p_surf = sub.add_parser("read-allowed-surfaces", help="Parse not_verifiable_in_sandbox from stdin or --file.")
    p_surf.add_argument("--file", type=pathlib.Path, default=None, help="YAML file path (reads stdin when omitted).")

    p_e2e = sub.add_parser("read-e2e-flag", help="Print 'true' when commands.e2e is configured, else 'false'.")
    p_e2e.add_argument("--file", type=pathlib.Path, default=None, help="YAML file path (reads stdin when omitted).")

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
                head_sha=args.head_sha or os.environ.get("PR_HEAD_SHA", ""),
                allow_same_author_admin=bool(args.allow_same_author_admin),
            )
        except RuntimeError as exc:
            print(f"::error::{exc}", file=sys.stderr)
            return 1
        if not ok:
            print(f"::error::{msg}", file=sys.stderr)
            return 1
        if "solo/PAT opt-in" in msg:
            print(f"::warning::{msg}")
        else:
            print(msg)
        return 0

    if args.command == "verify-review":
        try:
            ok, msg = verify_sha_approval(
                repo=args.repo or os.environ.get("GITHUB_REPOSITORY", ""),
                pr_num=args.pr or os.environ.get("PR_NUM", ""),
                head_sha=args.head_sha or os.environ.get("PR_HEAD_SHA", ""),
                pr_author=args.author or os.environ.get("PR_AUTHOR", ""),
                token=os.environ.get("GH_TOKEN", ""),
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

    if args.command == "check-eval-names":
        errs = check_duplicate_eval_names(args.evals_dir, app_dir=args.app_dir)
        if errs:
            for err in errs:
                print(f"::error::{err}", file=sys.stderr)
            return 1
        print("Evaluation names clean.")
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

    if args.command == "read-allowed-surfaces":
        raw = args.file.read_text(encoding="utf-8") if args.file is not None else sys.stdin.read()
        try:
            print(read_allowed_surfaces(raw))
        except (ValueError, Exception) as exc:
            print(f"::error::{exc}", file=sys.stderr)
            return 1
        return 0

    if args.command == "read-e2e-flag":
        raw = args.file.read_text(encoding="utf-8") if args.file is not None else sys.stdin.read()
        try:
            print(read_e2e_flag(raw))
        except (ValueError, Exception) as exc:
            print(f"::error::{exc}", file=sys.stderr)
            return 1
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
