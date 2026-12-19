#!/usr/bin/env python3
"""Split-SA Level 1 + Level 2 verification runner and schema-validated Verdict emitter for packs/gecx.

Executes credential-scrubbed Level 1 checks (cxas lint + optional callback tests), then
explicit split-SA Level 2 Sandbox deploy/eval with paginated CES evaluationRuns verification,
and self-validates the Verdict JSON against schemas/verdict.schema.json before writing.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Iterable

import yaml

_HERE = pathlib.Path(__file__).resolve()
SCRIPT_DIR = _HERE.parent
REPO_ROOT = _HERE.parents[3] if len(_HERE.parents) > 3 else SCRIPT_DIR
for cand in (str(REPO_ROOT), "/opt/gcp-fde"):
    if pathlib.Path(cand).exists() and cand not in sys.path:
        sys.path.insert(0, cand)

from scripts.lib.io_utils import redact_secrets, sha256_tree
from scripts.lib.schema_validator import validate_against_schema
from scripts.lib.verdict_checker import _normalize_principal, ces_progress_errors

ALL_GATES = (
    "l1:cxas-lint",
    "l1:cxas-test-callbacks",
    "l2:deployer-push",
    "l2:deployer-push-eval",
    "l2:evaluator-test-tools",
    "l2:evaluator-run",
)
# Bound REST reconciliation after `cxas run --wait` exits 0 because CES may briefly report RUNNING (Q10-F4).
EVAL_RUN_POLL_TIMEOUT_S = 30.0
EVAL_RUN_POLL_INTERVAL_S = 3.0
_PENDING_RUN_STATES = frozenset({"", "STATE_UNSPECIFIED", "PENDING", "RUNNING"})


def _default_verdict_schema() -> pathlib.Path:
    """Locates schemas/verdict.schema.json inside repo or container /opt/gcp-fde."""
    for cand in (
        REPO_ROOT / "schemas" / "verdict.schema.json",
        pathlib.Path("/opt/gcp-fde/schemas/verdict.schema.json"),
    ):
        if cand.is_file():
            return cand
    return REPO_ROOT / "schemas" / "verdict.schema.json"


def _read_diversity_default(repo: pathlib.Path) -> str:
    """Reads diversity_profile from .factory/factory.yaml, defaulting to cross-model."""
    cfg_path = repo / ".factory" / "factory.yaml"
    if cfg_path.is_file():
        try:
            data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("diversity_profile") in ("cross-vendor", "cross-model", "single-family"):
                return str(data["diversity_profile"])
        except (OSError, yaml.YAMLError):
            pass
    return "cross-model"


def ces_rest_get(url: str, token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
    """Executes an authenticated GET against the CES v1beta REST API with safe error handling."""
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "x-goog-user-project": quota_project},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        code = exc.code if isinstance(exc, urllib.error.HTTPError) else 0
        return code, {"error": str(exc)}


def _ces_list_paginated(base_url: str, key: str, token: str, quota_project: str) -> tuple[bool, list[dict[str, Any]]]:
    """Fetches all pages for a CES v1beta list endpoint."""
    items: list[dict[str, Any]] = []
    page_token = ""
    for _ in range(20):
        url = f"{base_url}?pageToken={urllib.parse.quote(page_token)}" if page_token else base_url
        st, body = ces_rest_get(url, token, quota_project)
        if st != 200:
            return False, []
        items.extend(body.get(key, []) or [])
        page_token = str(body.get("nextPageToken") or "")
        if not page_token:
            return True, items
    # Return False when pagination hits the cap with nextPageToken still present so callers never infer completeness (C3).
    return False, items


def evaluate_rest_runs(
    runs: list[dict[str, Any]], expected_evaluator_sa: str | None = None
) -> tuple[bool, list[str], list[str]]:
    """Enforces fail-closed per-run pass criteria aligned with verdict_checker.py (Q10-GA8)."""
    reasons: list[str] = []
    run_names: list[str] = []
    if not runs:
        return False, [], ["CES evaluationRuns returned 0 runs (fail-closed)."]

    target_sa = str(expected_evaluator_sa or "").strip()
    for run in runs:
        name = str(run.get("name", ""))
        label = name or "<unnamed>"
        if name:
            run_names.append(name)
        state = str(run.get("state") or "").strip().upper()
        if state not in ("SUCCEEDED", "COMPLETED"):
            reasons.append(f"Run {label} ended in non-passing state '{state or 'MISSING'}' (expected SUCCEEDED or COMPLETED).")
        progress = run.get("progress") or {}
        if int(progress.get("totalCount", 0) or 0) <= 0:
            reasons.append(f"Run {label} executed 0 total test cases (fail-closed).")
        reasons.extend(ces_progress_errors(label, progress))
        if target_sa:
            initiated_by = str(run.get("initiatedBy") or "").strip()
            if not initiated_by or _normalize_principal(initiated_by) != _normalize_principal(target_sa):
                reasons.append(f"Run {label} initiatedBy '{initiated_by or 'MISSING'}' does not match '{target_sa}'.")

    return len(reasons) == 0, run_names, reasons


def run_cli(cmd: list[str], env: dict[str, str], cwd: pathlib.Path, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    """Runs a subprocess command with explicit environment and hard timeout."""
    return subprocess.run(cmd, env=env, cwd=str(cwd), text=True, capture_output=True, timeout=timeout)


def _new_run_tag() -> str:
    """Returns a short unique hex suffix isolating concurrent CES runs on the same PR and SHA (C3)."""
    return uuid.uuid4().hex[:8]


def _cli_diagnostic_tail(stdout: str, stderr: str, secrets: Iterable[str] = (), limit: int = 360) -> str:
    """Returns a normalized, redacted diagnostic tail combining stderr and stdout (Q10-F2, C-07)."""
    parts = [s.strip() for s in (stderr, stdout) if s and s.strip()]
    if not parts:
        return ""
    raw = " | ".join(parts)
    # Normalize and scrub before slicing so a token crossing the boundary cannot leak a suffix.
    clean = unicodedata.normalize("NFKC", " ".join(raw.splitlines()))
    for secret in secrets:
        tok = unicodedata.normalize("NFKC", str(secret or "")).strip()
        if not tok:
            continue
        if tok in clean:
            clean = clean.replace(tok, "[REDACTED]")
        if len(tok) >= 12 and tok in "".join(clean.split()):
            # Refuse to emit text containing a line-wrapped secret whose halves split across whitespace.
            return "[REDACTED_WRAPPED_SECRET]"
    clean = redact_secrets(clean)
    return clean[-limit:]


def _emit_cli_failure(label: str, res: subprocess.CompletedProcess[str], secrets: Iterable[str] = ()) -> None:
    """Prints a compact redacted stderr message when a cxas or helper subprocess exits non-zero (Q10-F2)."""
    tail = _cli_diagnostic_tail(res.stdout, res.stderr, secrets=secrets)
    suffix = f": {tail}" if tail else ""
    print(f"{label} failed (rc={res.returncode}){suffix}", file=sys.stderr)


def _find_new_matching_apps(
    apps_url: str, display_name: str, pre_app_names: set[str], token: str, quota_project: str
) -> tuple[bool, list[dict[str, Any]]]:
    """Lists CES apps with exact display_name created after the pre-push snapshot (Q10-F3, C3)."""
    ok_apps, apps = _ces_list_paginated(apps_url, "apps", token, quota_project)
    if not ok_apps:
        return False, []
    matches = sorted(
        (
            a for a in apps
            if str(a.get("displayName", "")) == display_name
            and str(a.get("name", "")) not in pre_app_names
        ),
        key=lambda a: str(a.get("createTime", "")),
        reverse=True,
    )
    return True, matches


def _poll_evaluation_runs(
    runs_url: str,
    token: str,
    quota_project: str,
    *,
    timeout_s: float = EVAL_RUN_POLL_TIMEOUT_S,
    interval_s: float = EVAL_RUN_POLL_INTERVAL_S,
) -> tuple[bool, list[dict[str, Any]]]:
    """Polls CES evaluationRuns briefly while any run stays pending or running after cxas --wait (Q10-F4)."""
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        ok_runs, runs = _ces_list_paginated(runs_url, "evaluationRuns", token, quota_project)
        if not ok_runs or not runs:
            return ok_runs, runs
        if not any(str(r.get("state") or "").strip().upper() in _PENDING_RUN_STATES for r in runs):
            return True, runs
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True, runs
        time.sleep(min(max(0.0, interval_s), remaining))


def append_ledger(ledger_path: pathlib.Path, entry: dict[str, Any]) -> None:
    """Appends one JSONL audit entry to the Sandbox ledger."""
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses CLI flags for the split-SA GECX verification gate."""
    p = argparse.ArgumentParser(description="Run GECX split-SA Level 1 + Level 2 verification.")
    p.add_argument("--repo-dir", required=True, type=pathlib.Path)
    p.add_argument("--app-rel-dir", required=True, help="Relative path to cxas_app/<AppName>.")
    p.add_argument("--pr-number", required=True, type=int)
    p.add_argument("--issue-number", type=int, default=None, help="Optional tracking GitHub Issue number.")
    p.add_argument("--commit-sha", required=True)
    p.add_argument("--diversity-profile", default="", choices=["", "cross-vendor", "cross-model", "single-family"])
    p.add_argument("--sandbox-project", default="")
    p.add_argument("--location", default="us")
    p.add_argument("--agent-name", default="gecx-eval-tester")
    p.add_argument("--mode", default="level1-only", choices=["level1-only", "sandbox-live"])
    p.add_argument("--keep-app-for-ci", action="store_true")
    p.add_argument("--expected-evaluator-sa", default="")
    p.add_argument("--verdict-out", required=True, type=pathlib.Path)
    p.add_argument("--verdict-schema", type=pathlib.Path, default=_default_verdict_schema())
    p.add_argument("--evals-dir", type=pathlib.Path, default=None, help="Optional trusted evals directory override (defaults to <repo-dir>/evals).")
    p.add_argument("--cxas-bin", default="cxas")
    return p.parse_args(argv)


def _write_and_exit(
    args: argparse.Namespace,
    diversity: str,
    evals_dir: pathlib.Path,
    gates_executed: list[str],
    app_resource: str | None,
    run_ids: list[str],
    verdict: str,
    exit_code: int,
) -> int:
    """Validates and writes a Contract 5 Verdict JSON matching schemas/verdict.schema.json."""
    skipped = [g for g in ALL_GATES if g not in gates_executed]
    payload: dict[str, Any] = {
        "schema_version": "1",
        "pack": "gecx",
        "pr_number": args.pr_number,
        "commit_sha": args.commit_sha,
        "diversity_profile": diversity,
        "ephemeral_app_name": app_resource,
        "evaluation_run_ids": run_ids,
        "expected_evaluator_sa": args.expected_evaluator_sa or None,
        "evals_tree_sha256": sha256_tree(evals_dir),
        "gates_executed": gates_executed,
        "gates_skipped": skipped,
        "not_verifiable_surfaces": [],
        "verdict": verdict,
        "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    issue_num = getattr(args, "issue_number", None)
    if isinstance(issue_num, int) and not isinstance(issue_num, bool) and issue_num >= 1:
        payload["issue_number"] = issue_num
    if args.verdict_schema.is_file():
        schema_errs = validate_against_schema(payload, args.verdict_schema)
        if schema_errs:
            print("GECX VERDICT SELF-VALIDATION FAILED:", "; ".join(schema_errs), file=sys.stderr)
            payload["verdict"] = "verifier-failed"
            exit_code = 1
    args.verdict_out.parent.mkdir(parents=True, exist_ok=True)
    args.verdict_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return exit_code


def main(argv: list[str] | None = None) -> int:
    """Runs configured verification levels and writes a schema-validated Verdict JSON."""
    args = parse_args(argv)
    repo = args.repo_dir.resolve()
    diversity = args.diversity_profile or _read_diversity_default(repo)
    app_dir = (repo / args.app_rel_dir).resolve()
    evals_dir = args.evals_dir.resolve() if args.evals_dir else (repo / "evals")
    foundry_dir = pathlib.Path(os.environ.get("GECX_FOUNDRY_DIR", "/opt/gecx-foundry"))
    gates_executed: list[str] = []

    with tempfile.TemporaryDirectory(prefix="gecx-l1-home-") as tmp_home:
        off_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": tmp_home,
            "LANG": "C.UTF-8",
            "GOOGLE_APPLICATION_CREDENTIALS": "/dev/null",
            "GCE_METADATA_HOST": "127.0.0.1:1",
        }
        lint_res = run_cli([args.cxas_bin, "--no-input", "lint", "--app-dir", str(app_dir)], off_env, repo)
        gates_executed.append("l1:cxas-lint")
        if lint_res.returncode != 0:
            _emit_cli_failure("cxas lint", lint_res)
            return _write_and_exit(args, diversity, evals_dir, gates_executed, None, [], "verifier-failed", 1)

        callbacks_ran = False
        sync_script = foundry_dir / "scripts" / "sync-callbacks.py"
        cb_dir = evals_dir / "callback_tests"
        if sync_script.exists() and cb_dir.exists():
            sync_res = run_cli([sys.executable, str(sync_script), "--from-local", str(app_dir)], off_env, repo)
            if sync_res.returncode != 0:
                _emit_cli_failure("sync-callbacks", sync_res)
                return _write_and_exit(args, diversity, evals_dir, gates_executed, None, [], "verifier-failed", 1)
            cb_res = run_cli([args.cxas_bin, "--no-input", "test-callbacks", "--app-dir", str(cb_dir)], off_env, repo)
            gates_executed.append("l1:cxas-test-callbacks")
            callbacks_ran = True
            if cb_res.returncode != 0:
                _emit_cli_failure("cxas test-callbacks", cb_res)
                return _write_and_exit(args, diversity, evals_dir, gates_executed, None, [], "verifier-failed", 1)

    if args.mode == "level1-only":
        lvl = "unit-test-verified" if callbacks_ran else "static-check-only"
        return _write_and_exit(args, diversity, evals_dir, gates_executed, None, [], lvl, 0)

    deployer_tok = os.environ.get("GECX_DEPLOYER_OAUTH_TOKEN", "")
    evaluator_tok = os.environ.get("GECX_EVALUATOR_OAUTH_TOKEN", "")
    janitor_tok = os.environ.get("GECX_JANITOR_OAUTH_TOKEN", deployer_tok)
    if not (args.sandbox_project and deployer_tok and evaluator_tok and args.expected_evaluator_sa):
        return _write_and_exit(args, diversity, evals_dir, gates_executed, None, [], "verifier-blocked", 1)

    sbx_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": "C.UTF-8",
        "GOOGLE_CLOUD_QUOTA_PROJECT": args.sandbox_project,
        "GOOGLE_CLOUD_PROJECT": args.sandbox_project,
    }
    base_display_name = f"[CI] PR-{args.pr_number}-{args.commit_sha}-{args.agent_name}"[:111]
    display_name = f"{base_display_name}-{_new_run_tag()}"
    app_resource: str | None = None
    cleanup_apps: list[str] = []
    passed = False
    active_secrets = (deployer_tok, evaluator_tok, janitor_tok)

    apps_url = f"https://ces.googleapis.com/v1beta/projects/{args.sandbox_project}/locations/{args.location}/apps"
    ok_pre, pre_apps = _ces_list_paginated(apps_url, "apps", evaluator_tok, args.sandbox_project)
    if not ok_pre:
        print("Failed to list pre-existing CES apps before push (fail-closed).", file=sys.stderr)
        return _write_and_exit(args, diversity, evals_dir, gates_executed, None, [], "verifier-blocked", 1)
    # Record existing app IDs before push so re-runs never bind a stale leftover app (Q10-GA8).
    pre_app_names = {str(a.get("name", "")) for a in pre_apps if a.get("name")}

    try:
        push_cmd = [
            args.cxas_bin, "--no-input", "--oauth-token", deployer_tok, "push",
            "--app-dir", str(app_dir), "--project-id", args.sandbox_project,
            "--location", args.location, "--display-name", display_name,
        ]
        try:
            push_res = run_cli(push_cmd, sbx_env, repo)
        except subprocess.TimeoutExpired as exc:
            out_s = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else str(exc.stdout or "")
            err_s = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else str(exc.stderr or "")
            push_res = subprocess.CompletedProcess(push_cmd, 124, out_s, f"TimeoutExpired after {exc.timeout}s. {err_s}")
        gates_executed.append("l2:deployer-push")
        if push_res.returncode != 0:
            _emit_cli_failure("cxas push", push_res, secrets=active_secrets)
            # Queue one exact newly created partial app for cleanup. Refuse blind deletion when ambiguous or truncated (Q10-F3, C3).
            ok_partial, partial = _find_new_matching_apps(apps_url, display_name, pre_app_names, evaluator_tok, args.sandbox_project)
            if not ok_partial:
                print("WARNING: Could not list CES apps completely after failed cxas push; skipping inferred cleanup.", file=sys.stderr)
            elif len(partial) == 1 and partial[0].get("name"):
                cleanup_apps = [str(partial[0]["name"])]
            elif len(partial) > 1:
                print(f"WARNING: Found {len(partial)} new CES apps with exact displayName '{display_name}'; skipping ambiguous cleanup.", file=sys.stderr)
            return _write_and_exit(args, diversity, evals_dir, gates_executed, None, [], "verifier-failed", 1)

        ok_matches, matches = _find_new_matching_apps(apps_url, display_name, pre_app_names, evaluator_tok, args.sandbox_project)
        if not ok_matches or not matches:
            return _write_and_exit(args, diversity, evals_dir, gates_executed, None, [], "verifier-failed", 1)
        app_resource = str(matches[0]["name"])
        cleanup_apps = [app_resource]

        ledger = os.environ.get("GECX_SANDBOX_LEDGER")
        if ledger:
            append_ledger(pathlib.Path(ledger), {
                "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                "pr_number": args.pr_number,
                "commit_sha": args.commit_sha,
                "display_name": display_name,
                "app_resource": app_resource,
            })

        golden_files = sorted(
            p for grp in ((evals_dir / "goldens").glob("*.yaml"), (evals_dir / "goldens").glob("*.yml"))
            for p in grp
        ) if (evals_dir / "goldens").exists() else []
        for eval_file in golden_files:
            pe_res = run_cli(
                [args.cxas_bin, "--no-input", "--oauth-token", deployer_tok, "push-eval",
                 "--app-name", app_resource, "--file", str(eval_file)],
                sbx_env, repo,
            )
            if pe_res.returncode != 0:
                _emit_cli_failure(f"cxas push-eval ({eval_file.name})", pe_res, secrets=active_secrets)
                return _write_and_exit(args, diversity, evals_dir, gates_executed, app_resource, [], "verifier-failed", 1)
        gates_executed.append("l2:deployer-push-eval")

        tool_files = sorted(
            p for grp in ((evals_dir / "tool_tests").glob("*.yaml"), (evals_dir / "tool_tests").glob("*.yml"))
            for p in grp
        ) if (evals_dir / "tool_tests").exists() else []
        for tool_file in tool_files:
            tt_res = run_cli(
                [args.cxas_bin, "--no-input", "--oauth-token", evaluator_tok, "test-tools",
                 "--app-name", app_resource, "--test-file", str(tool_file)],
                sbx_env, repo,
            )
            if tt_res.returncode != 0:
                _emit_cli_failure(f"cxas test-tools ({tool_file.name})", tt_res, secrets=active_secrets)
                return _write_and_exit(args, diversity, evals_dir, gates_executed, app_resource, [], "verifier-failed", 1)
        gates_executed.append("l2:evaluator-test-tools")

        # Workaround WK-001: omit --min-pass-rate with --eval-type all and gate via REST evaluationRuns.
        run_res = run_cli(
            [args.cxas_bin, "--no-input", "--oauth-token", evaluator_tok, "run",
             "--app-name", app_resource, "--eval-type", "all", "--wait"],
            sbx_env, repo,
        )
        gates_executed.append("l2:evaluator-run")

        runs_url = f"https://ces.googleapis.com/v1beta/{app_resource}/evaluationRuns"
        if run_res.returncode == 0:
            ok_runs, runs = _poll_evaluation_runs(runs_url, evaluator_tok, args.sandbox_project)
        else:
            _emit_cli_failure("cxas run", run_res, secrets=active_secrets)
            ok_runs, runs = _ces_list_paginated(runs_url, "evaluationRuns", evaluator_tok, args.sandbox_project)
        passed, run_ids, reasons = evaluate_rest_runs(runs if ok_runs else [], args.expected_evaluator_sa)
        if run_res.returncode != 0:
            passed = False
            reasons.insert(0, f"cxas run exited with non-zero status {run_res.returncode}.")
        if not passed:
            print("REST evaluationRuns gate failed:", "; ".join(reasons), file=sys.stderr)
            return _write_and_exit(args, diversity, evals_dir, gates_executed, app_resource, run_ids, "verifier-failed", 1)

        # Emit a sanitized summary line (counts and IDs only, zero tokens) so CI logs prove CES run coverage (Q10-GA9).
        run_summaries = [
            {
                "name": str(r.get("name", "")),
                "state": str(r.get("state", "")),
                "total": int((r.get("progress") or {}).get("totalCount", 0) or 0),
                "passed": (r.get("progress") or {}).get("passedCount"),
            }
            for r in (runs if ok_runs else [])
        ]
        print("GECX_EVAL_SUMMARY=" + json.dumps({"runs": run_summaries, "verdict": "live-gcp-verified"}, sort_keys=True), flush=True)
        return _write_and_exit(args, diversity, evals_dir, gates_executed, app_resource, run_ids, "live-gcp-verified", 0)
    finally:
        if cleanup_apps and janitor_tok and not (passed and args.keep_app_for_ci):
            for target_app in dict.fromkeys(cleanup_apps):
                del_res = run_cli(
                    [args.cxas_bin, "--no-input", "--oauth-token", janitor_tok, "delete",
                     "--app-name", target_app, "--force"],
                    sbx_env, repo,
                )
                if del_res.returncode != 0:
                    _emit_cli_failure(f"cxas delete ({target_app})", del_res, secrets=active_secrets)


if __name__ == "__main__":
    raise SystemExit(main())
