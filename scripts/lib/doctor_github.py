"""GitHub control-plane, CODEOWNERS, and Day-2 ruleset delta checks for `fde-factory doctor` (ADR-005).

Verifies the real boundaries that protect CI workflows from branch-side tampering (C2, C1, H1, M3):
- Local repository `.github/CODEOWNERS` coverage over `.github/`, `.factory/`, and `evals/`.
- Day-2 ruleset required-check deltas and human-modified legacy workflow migration hints.
- Live GitHub API checks (when a token or injectable fetcher is provided) for GitHub App
  `permissions.workflows` absence, PAT `X-OAuth-Scopes` absence of `workflow`, and SHA-bound
  branch rulesets (`dismiss_stale_reviews_on_push`, `require_last_push_approval`,
  `require_code_owner_review`).
"""
from __future__ import annotations

import base64
import json
import os
import pathlib
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from scripts.lib.ci_gate import PR_HYGIENE_CHECK_NAME, SDD_GATE_CHECK_NAME
from scripts.lib.doctor_probes import make_check
from scripts.lib.iap_sa_auth import redact_auth_secrets
from scripts.lib.io_utils import NoRedirectHandler, read_secret
from scripts.lib.onboard_tier_a import read_git_origin_url
from scripts.lib.prereqs_tfvars import parse_github_slug

ALLOWED_GITHUB_API_HOST = "api.github.com"
REQUIRED_CODEOWNERS_PATTERNS = (".github", ".factory", "evals")
_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")

# Returns (http_status, lowercase_headers_dict, parsed_json_body).
GithubGetFn = Callable[[str, dict[str, str]], tuple[int, dict[str, str], Any]]


def default_github_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], Any]:
    """Sends a bounded no-redirect HTTPS GET to api.github.com and returns status, headers, and JSON."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != ALLOWED_GITHUB_API_HOST:
        return 0, {}, {"error": f"Blocked non-GitHub API URL: {url}"}
    opener = urllib.request.build_opener(NoRedirectHandler)
    req = urllib.request.Request(url, headers=headers)
    try:
        with opener.open(req, timeout=15) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            raw = resp.read().decode("utf-8", errors="replace")
            body = json.loads(raw) if raw.strip() else {}
            return resp.status, hdrs, body
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else ())}
        try:
            body = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            body = {}
        return exc.code, hdrs, body
    except Exception as exc:
        return 0, {}, {"error": redact_auth_secrets(str(exc))}


def _b64url(data: bytes) -> str:
    """Encodes bytes using unpadded URL-safe Base64 for GitHub App RS256 JWT tokens."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def sign_github_app_jwt(
    app_id: str,
    private_key_path: pathlib.Path,
    *,
    now_epoch: int | None = None,
) -> tuple[str, str | None]:
    """Signs a short-lived RS256 GitHub App JWT using openssl so GET /repos/{slug}/installation works (N3)."""
    clean_id = app_id.strip()
    if not clean_id or "\r" in clean_id or "\n" in clean_id:
        return "", "GITHUB_APP_ID is empty or contains CR/LF characters."
    if not private_key_path.is_file():
        return "", f"GitHub App private key not found: {private_key_path}"
    now = int(time.time()) if now_epoch is None else int(now_epoch)
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload = _b64url(
        json.dumps({"iat": now - 60, "exp": now + 540, "iss": clean_id}, separators=(",", ":")).encode("utf-8")
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    try:
        proc = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(private_key_path)],
            input=signing_input,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "", f"Could not run openssl to sign GitHub App JWT: {exc}"
    if proc.returncode != 0 or not proc.stdout:
        err = redact_auth_secrets(proc.stderr.decode("utf-8", errors="replace").strip()[:160])
        return "", f"openssl RS256 signing failed for GitHub App JWT: {err or 'empty signature'}"
    return f"{header}.{payload}.{_b64url(proc.stdout)}", None


def _resolve_github_app_jwt(
    explicit_jwt: str | None = None,
    app_id: str = "",
    private_key_path: pathlib.Path | None = None,
) -> tuple[str, str | None]:
    """Resolves an optional GitHub App JWT from explicit inputs or GITHUB_APP_* environment variables (N3)."""
    if explicit_jwt is not None:
        clean = explicit_jwt.strip()
        if "\r" in clean or "\n" in clean:
            return "", "GitHub App JWT contains embedded CR or LF characters."
        if clean:
            return clean, None
    if os.environ.get("GITHUB_APP_JWT"):
        try:
            tok = read_secret("GITHUB_APP_JWT", env_var="GITHUB_APP_JWT")
        except ValueError as exc:
            return "", str(exc)
        if tok:
            return tok, None
    eff_app_id = app_id.strip() or os.environ.get("GITHUB_APP_ID", "").strip()
    raw_key_path = str(private_key_path) if private_key_path is not None else os.environ.get("GITHUB_APP_PRIVATE_KEY_PATH", "").strip()
    if eff_app_id and raw_key_path:
        return sign_github_app_jwt(eff_app_id, pathlib.Path(raw_key_path))
    return "", None


def _resolve_github_token(explicit_token: str | None = None) -> tuple[str, str | None]:
    """Reads an optional GitHub token with whitespace stripping and CR/LF rejection (Q05-F2)."""
    if explicit_token is not None:
        clean = explicit_token.strip()
        if "\r" in clean or "\n" in clean:
            return "", "GitHub token contains embedded CR or LF characters."
        return clean, None
    for env_key in ("GH_TOKEN", "GITHUB_TOKEN"):
        if os.environ.get(env_key):
            try:
                tok = read_secret(env_key, env_var=env_key)
            except ValueError as exc:
                return "", str(exc)
            if tok:
                return tok, None
    return "", None


def check_local_codeowners(target_repo: pathlib.Path) -> dict[str, Any]:
    """Verifies that CODEOWNERS exists and protects .github/, .factory/, and evals/ (C2)."""
    found: pathlib.Path | None = None
    for rel in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"):
        cand = target_repo / rel
        if cand.is_file() and not cand.is_symlink():
            found = cand
            break
    if found is None:
        return make_check(
            "github_codeowners",
            "warn",
            "Missing .github/CODEOWNERS. Emit or add CODEOWNERS covering /.github/, /.github/CODEOWNERS, /.factory/, and /evals/.",
        )
    text = found.read_text(encoding="utf-8", errors="ignore")
    active_rules = [
        ln.strip()
        for ln in text.splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
    missing: list[str] = []
    for key in REQUIRED_CODEOWNERS_PATTERNS:
        if not any(re.search(rf"(^|/){re.escape(key)}(/|\s|$)", rule) for rule in active_rules):
            missing.append(f"/{key}/")
    if missing:
        return make_check(
            "github_codeowners",
            "warn",
            f"{found.relative_to(target_repo).as_posix()} does not protect {', '.join(missing)}. Add maintainer review rules for control-plane paths.",
        )
    if any("@ORG/" in rule or "@factory-maintainers" in rule or "/factory-maintainers" in rule for rule in active_rules):
        return make_check(
            "github_codeowners",
            "warn",
            f"{found.relative_to(target_repo).as_posix()} still contains a placeholder owner handle. Replace it with a real GitHub user or team.",
        )
    return make_check(
        "github_codeowners",
        "pass",
        f"{found.relative_to(target_repo).as_posix()} protects .github/, .factory/, and evals/.",
    )


def check_day2_ci_gate_deltas(ci_gate_plan: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Emits actionable Day-2 ruleset required-check deltas and modified-legacy workflow hints (M3)."""
    if not isinstance(ci_gate_plan, dict):
        return []
    checks: list[dict[str, Any]] = []
    delta = ci_gate_plan.get("required_check_delta")
    if isinstance(delta, dict) and (delta.get("remove") or delta.get("add")):
        rem = ", ".join(str(x) for x in (delta.get("remove") or [])) or "none"
        add = ", ".join(str(x) for x in (delta.get("add") or [])) or "none"
        rm_cmds = ", ".join(
            str(item.get("command") or "")
            for item in (ci_gate_plan.get("superseded_managed_workflows") or [])
            if isinstance(item, dict) and item.get("command")
        )
        suffix = f" Run `{rm_cmds}` after updating branch rulesets." if rm_cmds else ""
        rem_items = {str(x) for x in (delta.get("remove") or [])}
        downgrade_note = (
            " Removing the Verdict Gate downgrades INV-07 from CI L2 to L1-only. "
            "Set `git_flow.ci_gate: verdict-gate` in factory.yaml to keep it."
            if ci_gate_plan.get("resolved_gate") == "l1-only"
            and any("verdict" in item or item.startswith("l2-") for item in rem_items)
            else ""
        )
        checks.append(
            make_check(
                "github_ruleset_check_delta",
                "warn",
                f"Day-2 CI gate transition detected. Update GitHub ruleset required checks: remove [{rem}], add [{add}].{suffix}{downgrade_note}",
            )
        )
    for mod_wf in ci_gate_plan.get("modified_legacy_workflows") or []:
        checks.append(
            make_check(
                "github_modified_legacy_workflow",
                "warn",
                f"Human-modified legacy factory workflow '{mod_wf}' diverges from the current catalog scaffold. "
                "Diff it against packs/<pack>/repo-scaffold/.github/workflows/ or remove it before re-emitting.",
            )
        )
    return checks


def _expected_hygiene_checks(profile: dict[str, Any] | None) -> list[str]:
    """Returns active PR-body hygiene check names expected on native_github for profile."""
    if not isinstance(profile, dict):
        return []
    if str(profile.get("git_support_tier") or "native_github").strip().lower() != "native_github":
        return []
    expected: list[str] = []
    gf = profile.get("git_flow") if isinstance(profile.get("git_flow"), dict) else {}
    if str(gf.get("github_preset") or "none").strip().lower() == "issue-driven":
        expected.append(PR_HYGIENE_CHECK_NAME)
    sdd = profile.get("sdd") if isinstance(profile.get("sdd"), dict) else {}
    ci_plat = str(gf.get("ci_platform") or "none").strip().lower()
    if str(sdd.get("mode") or "none").strip().lower() == "lite" and ci_plat in ("", "none", "github-actions"):
        expected.append(SDD_GATE_CHECK_NAME)
    return expected


def check_hygiene_ruleset_guidance(
    profile: dict[str, Any] | None,
    *,
    required_contexts: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Reports ruleset enforcement status for active require-linked-issue and require-mini-spec checks."""
    expected = _expected_hygiene_checks(profile)
    if not expected:
        return []
    base_branch = "main"
    if isinstance(profile, dict) and isinstance(profile.get("git_flow"), dict):
        base_branch = str(profile["git_flow"].get("base_branch") or "main").strip() or "main"
    mq_note = " Note: require-mini-spec does not run on merge_group merge queues." if SDD_GATE_CHECK_NAME in expected else ""
    if required_contexts is not None:
        missing = [name for name in expected if name not in required_contexts]
        if not missing:
            return [
                make_check(
                    "github_hygiene_ruleset_checks",
                    "pass",
                    f"Branch '{base_branch}' requires active PR hygiene check(s): {', '.join(expected)}.{mq_note}",
                )
            ]
        return [
            make_check(
                "github_hygiene_ruleset_checks",
                "warn",
                f"Active PR hygiene check(s) [{', '.join(missing)}] are not required on '{base_branch}'. "
                f"Add them to a GitHub Ruleset paired with CODEOWNERS or verdict-gate (otherwise advisory only).{mq_note}",
            )
        ]
    return [
        make_check(
            "github_hygiene_ruleset_checks",
            "warn",
            f"Active PR hygiene check(s) [{', '.join(expected)}] are advisory until added to a GitHub Ruleset on '{base_branch}' "
            f"paired with CODEOWNERS or verdict-gate.{mq_note}",
        )
    ]


def check_github_control_plane(
    *,
    target_repo: pathlib.Path | None = None,
    profile: dict[str, Any] | None = None,
    ci_gate_plan: dict[str, Any] | None = None,
    github_repo: str = "",
    github_token: str | None = None,
    github_app_jwt: str | None = None,
    github_app_id: str = "",
    github_app_private_key_path: pathlib.Path | None = None,
    github_get_fn: GithubGetFn | None = None,
) -> list[dict[str, Any]]:
    """Checks local CODEOWNERS, Day-2 ruleset deltas, and live GitHub App/PAT/ruleset controls (C1, C2, M3, N3, N8)."""
    checks: list[dict[str, Any]] = []
    if target_repo is not None and target_repo.is_dir():
        checks.append(check_local_codeowners(target_repo))
    checks.extend(check_day2_ci_gate_deltas(ci_gate_plan))

    slug = github_repo.strip()
    if not slug and target_repo is not None and target_repo.is_dir():
        slug = parse_github_slug(read_git_origin_url(target_repo.resolve()))
    if not slug or not _SLUG_RE.fullmatch(slug):
        checks.extend(check_hygiene_ruleset_guidance(profile))
        return checks

    token, tok_err = _resolve_github_token(github_token)
    if tok_err:
        checks.append(make_check("github_token_workflow_scope", "fail", tok_err))
        checks.extend(check_hygiene_ruleset_guidance(profile))
        return checks
    app_jwt, jwt_err = _resolve_github_app_jwt(
        explicit_jwt=github_app_jwt,
        app_id=github_app_id,
        private_key_path=github_app_private_key_path,
    )
    if jwt_err:
        checks.append(make_check("github_token_workflow_scope", "fail", jwt_err))
        checks.extend(check_hygiene_ruleset_guidance(profile))
        return checks
    if not token and not app_jwt and github_get_fn is None:
        # Never stay silent when no live GitHub credential is supplied (N3).
        checks.append(
            make_check(
                "github_token_workflow_scope",
                "warn",
                f"Live GitHub C2 and SHA-bound ruleset checks were not verified for {slug} (no GH_TOKEN or GitHub App JWT supplied). "
                "Export GH_TOKEN or GITHUB_APP_ID + GITHUB_APP_PRIVATE_KEY_PATH and re-run `fde-factory doctor`.",
            )
        )
        checks.extend(check_hygiene_ruleset_guidance(profile))
        return checks

    getter = github_get_fn or default_github_get
    base_headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "gcp-fde-factories-doctor/1.0",
    }
    headers = {**base_headers, **({"Authorization": f"Bearer {token}"} if token else {})}
    app_headers = {**base_headers, **({"Authorization": f"Bearer {app_jwt}"} if app_jwt else {})}

    # C2: Inspect GitHub App installation permissions using App JWT (required by GET /repos/{slug}/installation, N3),
    # or fall back to injected mock / PAT X-OAuth-Scopes inspection.
    inst_code = 0
    inst_hdrs: dict[str, str] = {}
    inst_body: Any = {}
    if app_jwt or github_get_fn is not None:
        probe_hdrs = app_headers if app_jwt else headers
        inst_code, inst_hdrs, inst_body = getter(f"https://api.github.com/repos/{slug}/installation", probe_hdrs)
    if inst_code == 200 and isinstance(inst_body, dict):
        perms = inst_body.get("permissions") if isinstance(inst_body.get("permissions"), dict) else {}
        wf_perm = str(perms.get("workflows") or "").strip().lower()
        if wf_perm and wf_perm != "none":
            checks.append(
                make_check(
                    "github_token_workflow_scope",
                    "fail",
                    f"GitHub App installation on {slug} grants permissions.workflows='{wf_perm}' (C2). "
                    "Remove the Workflows permission from the Hub GitHub App so agents cannot modify CI gates.",
                )
            )
        else:
            checks.append(
                make_check(
                    "github_token_workflow_scope",
                    "pass",
                    f"GitHub App installation on {slug} grants zero 'workflows' permission (C2 enforced).",
                )
            )
    elif token or github_get_fn is not None:
        user_code, user_hdrs, _ = getter("https://api.github.com/user", headers)
        norm_user_hdrs = {k.lower(): v for k, v in (user_hdrs or {}).items()}
        norm_inst_hdrs = {k.lower(): v for k, v in (inst_hdrs or {}).items()}
        raw_scopes = str(norm_user_hdrs.get("x-oauth-scopes") or norm_inst_hdrs.get("x-oauth-scopes") or "")
        scopes = {s.strip().lower() for s in raw_scopes.split(",") if s.strip()}
        if "workflow" in scopes:
            checks.append(
                make_check(
                    "github_token_workflow_scope",
                    "fail",
                    f"Active GitHub PAT carries the 'workflow' OAuth scope on {slug} (C2). "
                    "Migrate the Hub to a GitHub App without Workflows permission or drop the 'workflow' scope.",
                )
            )
        elif user_code == 200 and raw_scopes:
            checks.append(
                make_check(
                    "github_token_workflow_scope",
                    "pass",
                    f"Active GitHub PAT on {slug} omits the 'workflow' OAuth scope (migrate to a GitHub App for independent review provenance).",
                )
            )
        else:
            checks.append(
                make_check(
                    "github_token_workflow_scope",
                    "warn",
                    f"C2 workflow permission not verified live on {slug} (no App JWT and token exposes no X-OAuth-Scopes header). "
                    "Export GITHUB_APP_ID + GITHUB_APP_PRIVATE_KEY_PATH (or GITHUB_APP_JWT) to audit App installation permissions.",
                )
            )
    else:
        checks.append(
            make_check(
                "github_token_workflow_scope",
                "warn",
                f"GitHub App JWT probe returned HTTP {inst_code} on {slug}. Verify the App is installed and omits Workflows permission.",
            )
        )

    if not token and github_get_fn is None:
        checks.extend(check_hygiene_ruleset_guidance(profile))
        return checks

    # N8: Verify GitHub parses CODEOWNERS without unknown-owner or syntax errors (catches invalid @org handles).
    co_err_code, _, co_err_body = getter(f"https://api.github.com/repos/{slug}/codeowners/errors", headers)
    if co_err_code == 200 and isinstance(co_err_body, dict):
        co_errors = co_err_body.get("errors") if isinstance(co_err_body.get("errors"), list) else []
        if co_errors:
            sample = "; ".join(
                f"L{e.get('line', '?')} {e.get('kind', 'error')}: {e.get('message', '')}".strip()
                for e in co_errors[:3]
                if isinstance(e, dict)
            )
            checks.append(
                make_check(
                    "github_codeowners_errors",
                    "fail",
                    f"GitHub reported {len(co_errors)} CODEOWNERS error(s) on {slug} ({sample}). "
                    "Replace invalid organization handles with a real user or @org/team slug.",
                )
            )

    # R-1: Warn explicitly when solo-PAT VERDICT_ALLOW_SELF_LABEL=true is active on the repository.
    var_code, _, var_body = getter(f"https://api.github.com/repos/{slug}/actions/variables/VERDICT_ALLOW_SELF_LABEL", headers)
    if var_code == 200 and isinstance(var_body, dict):
        if str(var_body.get("value") or "").strip().lower() == "true":
            checks.append(
                make_check(
                    "github_self_label_opt_in",
                    "warn",
                    f"Repository variable VERDICT_ALLOW_SELF_LABEL=true is active on {slug} (advisory solo-PAT fallback, not SHA-bound when self-applied). "
                    "Migrate the Hub to a GitHub App and unset this variable for independent review provenance.",
                )
            )

    # C1 / H1: Inspect branch rulesets (or classic branch protection) for SHA-bound approvals.
    base_branch = "main"
    if isinstance(profile, dict) and isinstance(profile.get("git_flow"), dict):
        base_branch = str(profile["git_flow"].get("base_branch") or "main").strip() or "main"
    quoted_branch = urllib.parse.quote(base_branch, safe="")
    rules_code, _, rules_body = getter(f"https://api.github.com/repos/{slug}/rules/branches/{quoted_branch}", headers)
    dismiss_stale = False
    last_push = False
    code_owner = False
    inspected = False
    required_contexts: set[str] = set()
    if rules_code == 200 and isinstance(rules_body, list):
        inspected = True
        for rule in rules_body:
            if not isinstance(rule, dict):
                continue
            params = rule.get("parameters") if isinstance(rule.get("parameters"), dict) else {}
            if rule.get("type") == "pull_request":
                dismiss_stale = dismiss_stale or bool(params.get("dismiss_stale_reviews_on_push"))
                last_push = last_push or bool(params.get("require_last_push_approval"))
                code_owner = code_owner or bool(params.get("require_code_owner_review"))
            elif rule.get("type") == "required_status_checks":
                for entry in params.get("required_status_checks") or []:
                    if isinstance(entry, dict) and entry.get("context"):
                        required_contexts.add(str(entry["context"]).strip())
    expected_hygiene = _expected_hygiene_checks(profile)
    missing_hygiene = [name for name in expected_hygiene if name not in required_contexts]
    if not (dismiss_stale and last_push and code_owner) or missing_hygiene:
        prot_code, _, prot_body = getter(f"https://api.github.com/repos/{slug}/branches/{quoted_branch}/protection", headers)
        if prot_code == 200 and isinstance(prot_body, dict):
            inspected = True
            pr_rev = prot_body.get("required_pull_request_reviews")
            if isinstance(pr_rev, dict):
                dismiss_stale = dismiss_stale or bool(pr_rev.get("dismiss_stale_reviews"))
                last_push = last_push or bool(pr_rev.get("require_last_push_approval"))
                code_owner = code_owner or bool(pr_rev.get("require_code_owner_reviews"))
            req_sc = prot_body.get("required_status_checks")
            if isinstance(req_sc, dict):
                for ctx in req_sc.get("contexts") or []:
                    if ctx:
                        required_contexts.add(str(ctx).strip())
    if inspected:
        missing_rules = [
            name
            for name, ok in (
                ("dismiss_stale_reviews_on_push", dismiss_stale),
                ("require_last_push_approval", last_push),
                ("require_code_owner_review", code_owner),
            )
            if not ok
        ]
        if missing_rules:
            checks.append(
                make_check(
                    "github_branch_ruleset_sha_binding",
                    "warn",
                    f"Branch '{base_branch}' on {slug} lacks SHA-bound review rules ({', '.join(missing_rules)}). "
                    "Enable them in GitHub Repository Rulesets to block approve-then-swap tampering (C1, H1).",
                )
            )
        else:
            checks.append(
                make_check(
                    "github_branch_ruleset_sha_binding",
                    "pass",
                    f"Branch '{base_branch}' on {slug} enforces dismiss_stale_reviews_on_push, require_last_push_approval, and require_code_owner_review.",
                )
            )
    checks.extend(check_hygiene_ruleset_guidance(profile, required_contexts=required_contexts if inspected else None))
    return checks


__all__ = [
    "GithubGetFn",
    "check_day2_ci_gate_deltas",
    "check_github_control_plane",
    "check_hygiene_ruleset_guidance",
    "check_local_codeowners",
    "default_github_get",
    "sign_github_app_jwt",
]
