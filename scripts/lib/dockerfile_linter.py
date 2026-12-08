"""Deterministic 4-rule security and smoke-check linter for customer Dockerfiles.

Validates every stage FROM and COPY --from digest pin, enforces a literal non-root
final USER, blocks supply-chain shell-pipe installs and baked secrets or .env files,
and verifies post-USER smoke checks for all declared verify_binaries commands.
"""
from __future__ import annotations

import json
import pathlib
import re
import shlex
from typing import Any

DIGEST_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9./:_-]*@sha256:[0-9a-f]{64}$")
BASE_ARG_FROM_RE = re.compile(r"^\$\{?BASE_IMAGE\}?$")
INSTR_RE = re.compile(r"^\s*([A-Za-z]+)(?:\s+(.*))?$")
HEREDOC_RE = re.compile(r"<<-?\s*['\"]?([A-Za-z0-9_]+)['\"]?")
SHELL_PIPE_RE = re.compile(
    r"(?:\b(?:curl|wget)\b[^\n]*\|[^\n]*\b(?:sudo(?:\s+-\S+)*\s+)?(?:ba|da|z|k)?sh\b"
    r"|\b(?:ba|da|z|k)?sh\b[^\n]*<\(\s*(?:curl|wget)\b)",
    re.IGNORECASE,
)
SECRET_KEY_RE = re.compile(
    r"^(?:[A-Z0-9_]*_)?(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|ACCESS_KEY)(?:_[A-Z0-9_]*)?$",
    re.IGNORECASE,
)
SAFE_SECRET_KEY_SUFFIXES = (
    "_URL", "_URI", "_ENDPOINT", "_PATH", "_FILE", "_DIR", "_HEADER", "_NAME", "_ID", "_EXPIRY", "_TTL",
)
DOTENV_BASENAME_RE = re.compile(r"^\.env(?:\..+)?$", re.IGNORECASE)
SAFE_DOTENV_SUFFIXES = (".example", ".sample", ".template", ".dist")
MIN_TRIXIE_PLAYWRIGHT = (1, 55)
SHELL_PREFIX_KW_RE = re.compile(r"^\s*(?:(?:if|then|elif|else|do|!)\s+)+", re.IGNORECASE)
PLAYWRIGHT_PKG_INSTALL_RE = re.compile(
    r"^\s*(?:(?:\S+=\S+\s+)*(?:(?:sudo|env)(?:\s+(?:-\S+|\S+=\S+))*\s+)*)*"
    r"(?:(?:python3?(?:\.\d+)?\s+-m\s+)?(?:pip3?\s+install|pipx\s+install|uv\s+(?:pip\s+)?install|poetry\s+add)"
    r"|(?:npm|pnpm|bun)(?:\s+(?:-g|--global|--prefix(?:\s+\S+|=\S+)|-C\s+\S+))*\s+(?:i|install|add|exec|dlx)"
    r"|yarn(?:\s+global)?\s+(?:add|dlx)|(?:npx|bunx)(?:\s+--yes|\s+-y)?)\b",
    re.IGNORECASE,
)
PLAYWRIGHT_ECHO_RE = re.compile(r"^\s*(?:echo|printf)\b", re.IGNORECASE)
PLAYWRIGHT_BARE_PACKAGES = frozenset({"playwright", "@playwright/test", "playwright-core"})
PLAYWRIGHT_NPM_SPEC_RE = re.compile(r"^(@playwright/test|playwright-core|playwright)@(.+)$", re.IGNORECASE)
PLAYWRIGHT_PY_SPEC_RE = re.compile(r"^playwright(?:\[[^\]]+\])?\s*([<>=!~].+)$", re.IGNORECASE)
PLAYWRIGHT_VER_PAIR_RE = re.compile(r"([<>=!~^]*)\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def _parse_dockerfile_instructions(text: str) -> list[tuple[str, str]]:
    """Parses Dockerfile text into (INSTRUCTION, body) pairs collapsing continuations and heredocs."""
    lines = text.splitlines()
    result: list[tuple[str, str]] = []
    idx = 0
    while idx < len(lines):
        raw = lines[idx]
        stripped = raw.strip()
        idx += 1
        if not stripped or stripped.startswith("#"):
            continue
        combined = stripped
        while combined.endswith("\\") and idx < len(lines):
            nxt = lines[idx].strip()
            idx += 1
            if nxt.startswith("#"):
                continue
            combined = combined[:-1].rstrip() + " " + nxt
        match = INSTR_RE.match(combined)
        if not match:
            continue
        instr = match.group(1).upper()
        body = (match.group(2) or "").strip()
        # Capture heredoc body lines so curl|sh pipes cannot hide inside RUN heredocs.
        hd_match = HEREDOC_RE.search(body)
        if hd_match and instr in ("RUN", "COPY"):
            delim = hd_match.group(1)
            hd_lines: list[str] = []
            while idx < len(lines):
                candidate = lines[idx]
                idx += 1
                if candidate.strip() == delim:
                    break
                hd_lines.append(candidate)
            if hd_lines:
                body = body + "\n" + "\n".join(hd_lines)
        result.append((instr, body))
    return result


def _is_non_root_user(user_body: str) -> bool:
    """Returns True only for a literal non-root USER value, rejecting root, UID 0, and variables."""
    user_part = user_body.strip().split(":", 1)[0].strip()
    if not user_part or "$" in user_part:
        return False
    if user_part.lower() == "root":
        return False
    if user_part.isdigit():
        return int(user_part) != 0
    return True


def _check_secret_leak(body: str) -> bool:
    """Detects baked secret literals in ENV or ARG declarations without flagging URLs or paths."""
    try:
        tokens = shlex.split(body)
    except ValueError:
        tokens = body.split()
    if not tokens:
        return False
    pairs: list[tuple[str, str]] = []
    if all("=" in tok for tok in tokens):
        for tok in tokens:
            key, val = tok.split("=", 1)
            pairs.append((key, val))
    elif "=" in tokens[0]:
        for tok in tokens:
            if "=" in tok:
                key, val = tok.split("=", 1)
                pairs.append((key, val))
    elif len(tokens) >= 2:
        pairs.append((tokens[0], " ".join(tokens[1:])))
    for key, val in pairs:
        val_clean = val.strip().strip("'\"")
        if not val_clean or val_clean.startswith(("http://", "https://", "/")):
            continue
        upper_k = key.strip().upper()
        if any(upper_k.endswith(suf) for suf in SAFE_SECRET_KEY_SUFFIXES):
            continue
        if SECRET_KEY_RE.match(upper_k):
            return True
    return False


def _check_copy_dotenv(body: str) -> tuple[bool, str | None]:
    """Parses COPY or ADD sources for .env files or globs and returns (has_dotenv, copy_from_ref)."""
    copy_from: str | None = None
    first_line = body.splitlines()[0]
    try:
        raw_tokens = shlex.split(first_line)
    except ValueError:
        raw_tokens = first_line.split()
    non_flag: list[str] = []
    for tok in raw_tokens:
        if tok.startswith("--from="):
            copy_from = tok.split("=", 1)[1].strip()
        elif not tok.startswith("--"):
            non_flag.append(tok)

    # Support JSON exec form such as COPY [".env", "/app/"].
    stripped_first = first_line.strip()
    if stripped_first.startswith("["):
        try:
            arr = json.loads(stripped_first)
            if isinstance(arr, list):
                non_flag = [str(item) for item in arr]
        except json.JSONDecodeError:
            pass

    sources = non_flag[:-1] if len(non_flag) >= 2 else non_flag
    for src in sources:
        base = pathlib.PurePosixPath(src.rstrip("/")).name
        low = base.lower()
        if any(low.endswith(suf) for suf in SAFE_DOTENV_SUFFIXES):
            continue
        if DOTENV_BASENAME_RE.match(base) or low.startswith(".env*"):
            return True, copy_from
    return False, copy_from


def _is_trixie_safe_npm_spec(spec: str) -> bool:
    """Returns True only when an npm Playwright version spec constrains versions to >= 1.55 (M6)."""
    clean = spec.strip()
    if not clean or clean.lower() in ("latest", "next", "canary", "beta", "*"):
        return False
    # Reject ranges with upper bounds below 1.55 or loose major-only specs like @1 or @1.x.
    matches = list(PLAYWRIGHT_VER_PAIR_RE.finditer(clean))
    if not matches:
        return False
    has_safe_lower = False
    for m in matches:
        op, maj_s, min_s = m.group(1), m.group(2), m.group(3)
        if min_s is None:
            return False
        ver = (int(maj_s), int(min_s))
        if op in ("<", "<="):
            if ver <= MIN_TRIXIE_PLAYWRIGHT:
                return False
        elif ver < MIN_TRIXIE_PLAYWRIGHT:
            return False
        else:
            has_safe_lower = True
    return has_safe_lower


def _is_trixie_safe_py_spec(spec: str) -> bool:
    """Returns True only when a Python Playwright specifier pins or lower-bounds >= 1.55 (M6)."""
    clauses = [c.strip() for c in spec.split(",") if c.strip()]
    if not clauses:
        return False
    has_safe_lower = False
    for clause in clauses:
        m = re.match(r"^(==|~=|>=|<=|<|!=)\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?", clause)
        if not m:
            return False
        op, maj_s, min_s = m.group(1), m.group(2), m.group(3)
        if min_s is None:
            return False
        ver = (int(maj_s), int(min_s))
        if op in ("==", "~=", ">="):
            if ver < MIN_TRIXIE_PLAYWRIGHT:
                return False
            has_safe_lower = True
        elif op in ("<", "<="):
            if ver <= MIN_TRIXIE_PLAYWRIGHT:
                return False
        elif op == "!=":
            continue
    return has_safe_lower


def _tokenize_run_subcommands(body: str) -> list[tuple[str, list[str]]]:
    """Splits a RUN body (shell or JSON exec form) into (clean_subcmd, tokens) pairs (R1)."""
    stripped = body.strip()
    if stripped.startswith("["):
        try:
            arr = json.loads(stripped)
            if isinstance(arr, list) and arr and all(isinstance(x, str) for x in arr):
                joined = " ".join(arr)
                return [(joined, [str(x) for x in arr])]
        except json.JSONDecodeError:
            pass
    out: list[tuple[str, list[str]]] = []
    for raw_sub in re.split(r"(?:&&|\|\||;|\n)", body):
        clean_sub = SHELL_PREFIX_KW_RE.sub("", raw_sub).strip()
        if not clean_sub or clean_sub.lower() in ("fi", "done"):
            continue
        try:
            toks = shlex.split(clean_sub)
        except ValueError:
            toks = clean_sub.split()
        if toks:
            out.append((clean_sub, toks))
    return out


def _check_playwright_trixie_compat(body: str) -> list[str]:
    """Detects unpinned or < 1.55 Playwright package installs that break on Debian 13 Trixie base images (P1-12, M6, R1)."""
    issues: list[str] = []
    seen: set[str] = set()

    def _add(msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            issues.append(msg)

    for clean_sub, tokens in _tokenize_run_subcommands(body):
        if PLAYWRIGHT_ECHO_RE.search(clean_sub):
            continue
        is_install_cmd = bool(PLAYWRIGHT_PKG_INSTALL_RE.search(clean_sub))
        is_runner_exec = any(tok.lower() in ("npx", "bunx", "dlx", "exec") for tok in tokens[:5])
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx].strip()
            low = tok.lower()
            idx += 1
            if low in PLAYWRIGHT_BARE_PACKAGES:
                # Join split pip operator tokens such as `pip install playwright == 1.50.1` regardless of verb.
                if idx < len(tokens) and tokens[idx].strip().startswith(("==", "~=", ">=", "<=", "<", "!=")):
                    spec = tokens[idx].strip()
                    idx += 1
                    if spec in ("==", "~=", ">=", "<=", "<", "!=") and idx < len(tokens):
                        spec = spec + tokens[idx].strip()
                        idx += 1
                    if not _is_trixie_safe_py_spec(spec):
                        _add(
                            f"Detected Playwright '{tok} {spec}' in RUN. Debian 13 (Trixie) base images lack ttf-unifont "
                            "and fail Cloud Build below 1.55. Pin >= 1.55 (catalog recipe uses 1.65.3)."
                        )
                    continue
                # Flag unpinned bare package names only on install commands (allowing `npx playwright install` after pinned install).
                if is_install_cmd and not (is_runner_exec and low == "playwright"):
                    _add(
                        f"Detected unpinned Playwright package '{tok}' in RUN install. Pin an explicit version >= 1.55 "
                        "(catalog recipe uses 1.65.2 for Node or 1.65.3 for Python) for Debian 13 (Trixie) compatibility."
                    )
                continue
            npm_m = PLAYWRIGHT_NPM_SPEC_RE.match(tok)
            if npm_m:
                if not _is_trixie_safe_npm_spec(npm_m.group(2)):
                    _add(
                        f"Detected Playwright '{tok}' in RUN. Debian 13 (Trixie) base images lack ttf-unifont "
                        "and fail Cloud Build below 1.55. Pin an explicit version >= 1.55 (catalog recipe uses 1.65.2)."
                    )
                continue
            py_m = PLAYWRIGHT_PY_SPEC_RE.match(tok)
            if py_m:
                if not _is_trixie_safe_py_spec(py_m.group(1)):
                    _add(
                        f"Detected Playwright '{tok}' in RUN. Debian 13 (Trixie) base images lack ttf-unifont "
                        "and fail Cloud Build below 1.55. Pin an explicit version >= 1.55 (catalog recipe uses 1.65.3)."
                    )
    return issues


def validate_customer_dockerfile(
    dockerfile_path: pathlib.Path,
    *,
    strict: bool = False,
    verify_binaries: list[str] | None = None,
    allow_base_arg: bool = True,
    require_pinned_base_arg: bool = False,
) -> dict[str, Any]:
    """Validates a customer Dockerfile against all 4 deterministic security and smoke-check rules."""
    structural_errors: list[str] = []
    advisory_findings: list[dict[str, str]] = []

    if not dockerfile_path.is_file():
        structural_errors.append(f"Dockerfile does not exist: {dockerfile_path}")
        return {
            "ok": False,
            "mode": "strict" if strict else "advisory",
            "structural_errors": structural_errors,
            "advisory_findings": advisory_findings,
        }

    instructions = _parse_dockerfile_instructions(dockerfile_path.read_text(encoding="utf-8"))
    global_base_arg = ""
    stages: list[list[tuple[str, str]]] = []
    stage_aliases: set[str] = set()

    for instr, body in instructions:
        if not stages and instr == "ARG" and body.upper().startswith("BASE_IMAGE="):
            global_base_arg = body.split("=", 1)[1].strip().strip("'\"")
        if instr == "FROM":
            stages.append([(instr, body)])
        elif stages:
            stages[-1].append((instr, body))

    if not stages:
        structural_errors.append("Dockerfile missing FROM instruction.")
        return {
            "ok": False,
            "mode": "strict" if strict else "advisory",
            "structural_errors": structural_errors,
            "advisory_findings": advisory_findings,
        }

    # Rule 1: Verify every stage FROM digest pin while resolving prior stage aliases.
    for stage in stages:
        tokens = stage[0][1].split()
        filtered = [tok for tok in tokens if not tok.startswith("--")]
        base_ref = filtered[0] if filtered else ""
        alias = filtered[2].lower() if len(filtered) >= 3 and filtered[1].upper() == "AS" else ""
        if base_ref.lower() in stage_aliases:
            pass
        elif BASE_ARG_FROM_RE.match(base_ref) and allow_base_arg:
            if global_base_arg and not DIGEST_IMAGE_RE.match(global_base_arg):
                advisory_findings.append({
                    "code": "BASE_IMAGE_NOT_DIGEST_PINNED",
                    "severity": "high",
                    "message": f"ARG BASE_IMAGE default '{global_base_arg}' is not digest-pinned (@sha256:<64-hex>).",
                })
            elif not global_base_arg and require_pinned_base_arg:
                advisory_findings.append({
                    "code": "BASE_IMAGE_NOT_DIGEST_PINNED",
                    "severity": "medium",
                    "message": "ARG BASE_IMAGE has no digest-pinned default.",
                })
        elif not DIGEST_IMAGE_RE.match(base_ref):
            advisory_findings.append({
                "code": "BASE_IMAGE_NOT_DIGEST_PINNED",
                "severity": "high",
                "message": f"Stage FROM '{base_ref}' is not digest-pinned (@sha256:<64-hex>).",
            })
        if alias:
            stage_aliases.add(alias)

    # Rule 3: Block shell-pipe installs, baked secrets, COPY .env files, and unpinned COPY --from refs.
    for instr, body in instructions:
        if instr == "RUN" and SHELL_PIPE_RE.search(body):
            advisory_findings.append({
                "code": "SHELL_PIPE_INSTALL_DETECTED",
                "severity": "high",
                "message": f"Detected shell-pipe installer in RUN '{body.splitlines()[0][:100]}'. Prefer pinned package manager installs.",
            })
        if instr == "RUN":
            for pw_msg in _check_playwright_trixie_compat(body):
                advisory_findings.append({
                    "code": "PLAYWRIGHT_VERSION_INCOMPATIBLE_TRIXIE",
                    "severity": "high",
                    "message": pw_msg,
                })
        if instr in ("ENV", "ARG") and _check_secret_leak(body):
            advisory_findings.append({
                "code": "BAKED_SECRET_DETECTED",
                "severity": "high",
                "message": f"Detected potential secret literal in {instr} '{body[:80]}'. Inject secrets at runtime via Scion Hub.",
            })
        if instr in ("COPY", "ADD"):
            has_dotenv, copy_from = _check_copy_dotenv(body)
            if has_dotenv:
                advisory_findings.append({
                    "code": "COPY_DOTENV_DETECTED",
                    "severity": "high",
                    "message": f"Refusing {instr} '{body[:80]}'. Never bake .env files into container images.",
                })
            if copy_from and copy_from.lower() not in stage_aliases and not copy_from.isdigit() and not DIGEST_IMAGE_RE.match(copy_from):
                advisory_findings.append({
                    "code": "BASE_IMAGE_NOT_DIGEST_PINNED",
                    "severity": "high",
                    "message": f"{instr} --from='{copy_from}' is neither a stage alias nor a digest-pinned image.",
                })

    # Rule 2 and Rule 4: Enforce a literal non-root final USER and post-USER smoke checks.
    final_stage = stages[-1]
    last_user_idx = -1
    last_user_val = ""
    for idx, (instr, body) in enumerate(final_stage):
        if instr == "USER":
            last_user_idx = idx
            last_user_val = body

    if last_user_idx == -1 or not _is_non_root_user(last_user_val):
        advisory_findings.append({
            "code": "FINAL_STAGE_NON_ROOT_USER_MISSING",
            "severity": "high",
            "message": f"Final stage must end with a literal non-root USER (found '{last_user_val or 'none'}').",
        })
    else:
        post_user_runs = [body for instr, body in final_stage[last_user_idx + 1 :] if instr == "RUN"]
        if not post_user_runs:
            advisory_findings.append({
                "code": "MISSING_POST_USER_SMOKE_CHECK",
                "severity": "low",
                "message": "Add a non-root smoke check RUN command after the final USER instruction.",
            })
        elif verify_binaries:
            combined = "\n".join(post_user_runs)
            for req_cmd in verify_binaries:
                clean_cmd = " ".join(str(req_cmd).strip().split())
                if not clean_cmd:
                    continue
                # Require command-position execution so 'RUN echo ruff --version' fails validation.
                pattern = r"(?:^|[;&|\n(])\s*" + re.escape(clean_cmd) + r"(?:$|[;&|\n)\s])"
                if not re.search(pattern, combined):
                    advisory_findings.append({
                        "code": "VERIFY_BINARY_NOT_SMOKE_TESTED",
                        "severity": "medium",
                        "message": f"Declared verify_binaries command '{clean_cmd}' is not executed in any post-USER RUN.",
                    })

    ok = (not structural_errors) and (not strict or not advisory_findings)
    return {
        "ok": ok,
        "mode": "strict" if strict else "advisory",
        "structural_errors": structural_errors,
        "advisory_findings": advisory_findings,
    }
