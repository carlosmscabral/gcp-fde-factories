#!/usr/bin/env python3
"""Profile-driven Level 1 offline, Level 2 sandbox, and teardown gate CLI for packs/generic (ADR-016).

Delegates subprocess execution, environment scrubbing, and base-ref profile loading to
generic_gate_runner.py so both modules stay cleanly under 200 lines (ADV-M10).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import tempfile
from typing import Any

import yaml

_THIS_PATH = pathlib.Path(__file__).resolve()
_THIS_DIR = str(_THIS_PATH.parent)
_CAND_ROOT = _THIS_PATH.parents[2] if len(_THIS_PATH.parents) > 2 else _THIS_PATH.parent
for _cand in (_THIS_DIR, str(_CAND_ROOT), "/opt/gcp-fde"):
    if pathlib.Path(_cand).exists() and _cand not in sys.path:
        sys.path.insert(0, _cand)

from generic_gate_runner import (  # noqa: E402
    ALLOWED_DEPLOY_TARGETS,
    DEFAULT_STEP_TIMEOUT_SECONDS,
    PLACEHOLDER_MARKER,
    build_l1_offline_env,
    build_l2_sandbox_env,
    git_head_sha,
    load_profile,
    load_profile as _load_profile,
    run_step,
    validate_deploy_target,
)
from scripts.lib.kaizen_unit_economics_format import sanitize_verdict_optional_fields  # noqa: E402

__all__ = [
    "ALLOWED_DEPLOY_TARGETS",
    "DEFAULT_STEP_TIMEOUT_SECONDS",
    "PLACEHOLDER_MARKER",
    "build_l1_offline_env",
    "build_l2_sandbox_env",
    "main",
    "run_generic_gate",
    "run_generic_teardown",
]


def _resolve_work_dir(repo: pathlib.Path, profile: dict[str, Any]) -> pathlib.Path:
    """Resolves optional monorepo.subdir strictly inside repo root."""
    monorepo = profile.get("monorepo") if isinstance(profile.get("monorepo"), dict) else {}
    subdir = str(monorepo.get("subdir") or "").strip() if monorepo.get("enabled") else ""
    work_dir = (repo / subdir).resolve() if subdir else repo
    work_dir.relative_to(repo)
    return work_dir


def run_generic_gate(
    repo_dir: pathlib.Path,
    level: int = 1,
    base_ref: str = "",
    timeout_seconds: int | None = None,
    config_rel: str = "",
    pr_number: int | None = None,
) -> dict[str, Any]:
    """Runs Level 1 scrubbed offline checks or Level 2 sandbox E2E checks declared in factory config."""
    repo = repo_dir.resolve()
    commit_sha = git_head_sha(repo)
    try:
        profile = load_profile(repo, base_ref, config_rel=config_rel)
        deploy_target = validate_deploy_target(profile.get("deploy_target"))
        work_dir = _resolve_work_dir(repo, profile)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return {"ok": False, "level": level, "status": "error", "commit_sha": commit_sha, "error": str(exc), "steps": []}

    commands = profile.get("commands") or {}
    verification = profile.get("verification") if isinstance(profile.get("verification"), dict) else {}
    effective_timeout = int(
        timeout_seconds if timeout_seconds is not None else (verification.get("timeout_seconds") or DEFAULT_STEP_TIMEOUT_SECONDS)
    )
    extra_passthrough = list(verification.get("env_passthrough") or [])
    base_meta = {
        "commit_sha": commit_sha,
        "deploy_target": deploy_target,
        "work_dir": str(work_dir),
        "not_verifiable_in_sandbox": list(profile.get("not_verifiable_in_sandbox") or []),
    }
    if pr_number is not None:
        base_meta["pr_number"] = pr_number

    steps: list[dict[str, Any]] = []
    if level == 1:
        lint_cmd = str(commands.get("lint") or "").strip()
        test_cmd = str(commands.get("test") or "").strip()
        build_cmd = str(commands.get("build") or "").strip()
        if not lint_cmd or PLACEHOLDER_MARKER in lint_cmd:
            return {"ok": False, "level": 1, "status": "failed", "error": "commands.lint is empty or placeholder.", "steps": [], **base_meta}
        if not test_cmd:
            return {"ok": False, "level": 1, "status": "failed", "error": "commands.test is empty.", "steps": [], **base_meta}
        with tempfile.TemporaryDirectory(prefix="generic-l1-gcloud-") as empty_gcloud:
            env = build_l1_offline_env(dict(os.environ), pathlib.Path(empty_gcloud), extra_passthrough=extra_passthrough)
            if build_cmd:
                steps.append(run_step("build", build_cmd, work_dir, env, timeout_seconds=effective_timeout))
            steps.append(run_step("lint", lint_cmd, work_dir, env, timeout_seconds=effective_timeout))
            steps.append(run_step("test", test_cmd, work_dir, env, timeout_seconds=effective_timeout))
        all_ok = all(s["ok"] for s in steps)
        return {
            "ok": all_ok,
            "level": 1,
            "status": "passed" if all_ok else "failed",
            "verdict_status": "offline-verified" if all_ok else "failed",
            "verification_level": "unit-test-verified" if all_ok else "verifier-failed",
            "steps": steps,
            **base_meta,
        }

    if deploy_target == "none":
        return {
            "ok": True,
            "level": 2,
            "status": "skipped",
            "verdict_status": "offline-only-deploy-none",
            "verification_level": "static-check-only",
            "reason": "deploy_target is none.",
            "steps": [],
            **base_meta,
        }

    e2e_cmd = str(commands.get("e2e") or "").strip()
    if not e2e_cmd:
        return {
            "ok": False,
            "level": 2,
            "status": "failed",
            "verdict_status": "failed",
            "verification_level": "verifier-failed",
            "error": f"deploy_target is '{deploy_target}' but commands.e2e is empty. Configure an E2E check or set deploy_target: none.",
            "steps": [],
            **base_meta,
        }

    step = run_step("e2e", e2e_cmd, work_dir, build_l2_sandbox_env(dict(os.environ)), timeout_seconds=effective_timeout)
    return {
        "ok": step["ok"],
        "level": 2,
        "status": "passed" if step["ok"] else "failed",
        "verdict_status": "live-sandbox-verified" if step["ok"] else "failed",
        "verification_level": "live-gcp-verified" if step["ok"] else "verifier-failed",
        "steps": [step],
        **base_meta,
    }


def run_generic_teardown(
    repo: pathlib.Path,
    *,
    base_ref: str = "",
    timeout_seconds: int | None = None,
    config_rel: str = "",
) -> dict[str, Any]:
    """Runs PO-confirmed commands.teardown from base_ref for custom/gke deploy targets."""
    repo_root = repo.resolve()
    commit_sha = git_head_sha(repo_root)
    try:
        profile = load_profile(repo_root, base_ref, config_rel=config_rel)
        deploy_target = validate_deploy_target(profile.get("deploy_target"))
        work_dir = _resolve_work_dir(repo_root, profile)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return {"ok": False, "mode": "teardown", "status": "failed", "commit_sha": commit_sha, "error": str(exc), "steps": []}

    commands = profile.get("commands") if isinstance(profile.get("commands"), dict) else {}
    teardown_cmd = str(commands.get("teardown") or "").strip()
    if not teardown_cmd:
        return {
            "ok": True,
            "mode": "teardown",
            "status": "skipped",
            "reason": "commands.teardown is not configured.",
            "commit_sha": commit_sha,
            "deploy_target": deploy_target,
            "steps": [],
        }
    verification = profile.get("verification") if isinstance(profile.get("verification"), dict) else {}
    effective_timeout = int(timeout_seconds or verification.get("timeout_seconds") or DEFAULT_STEP_TIMEOUT_SECONDS)
    step = run_step("teardown", teardown_cmd, work_dir, build_l2_sandbox_env(dict(os.environ)), timeout_seconds=effective_timeout)
    return {
        "ok": step["ok"],
        "mode": "teardown",
        "status": "passed" if step["ok"] else "failed",
        "commit_sha": commit_sha,
        "deploy_target": deploy_target,
        "work_dir": str(work_dir),
        "steps": [step],
    }


def main(argv: list[str] | None = None) -> int:
    """Parses CLI arguments and prints structured JSON verification results."""
    parser = argparse.ArgumentParser(description="Run profile-driven Level 1, Level 2, or custom teardown generic checks.")
    parser.add_argument("--repo", type=pathlib.Path, default=pathlib.Path("."))
    parser.add_argument("--level", type=int, choices=(1, 2), default=1)
    parser.add_argument("--pr-number", type=int, default=None, help="Optional PR number forwarded by generic-eval-runner.sh (ADV-M7).")
    parser.add_argument("--issue-number", type=int, default=None, help="Optional tracking GitHub Issue number (ADR-023).")
    parser.add_argument("--tokenomics-summary-json", type=pathlib.Path, default=None, help="Optional Verdict tokenomics_summary JSON (ADR-023).")
    parser.add_argument("--teardown", action="store_true", help="Run commands.teardown from --base-ref (custom/gke deploy_target).")
    parser.add_argument("--base-ref", default="", help="Read commands from git ref (e.g. origin/main) to prevent PR self-certification.")
    parser.add_argument("--config", default="", help="Optional relative or absolute path to .factory/[<prefix>/]factory.yaml.")
    parser.add_argument("--timeout-seconds", type=int, default=None, help="Override per-step subprocess timeout in seconds.")
    parser.add_argument("--out", type=pathlib.Path, default=None)
    args = parser.parse_args(argv)

    if args.teardown:
        result = run_generic_teardown(
            args.repo, base_ref=args.base_ref, timeout_seconds=args.timeout_seconds, config_rel=args.config
        )
    else:
        result = run_generic_gate(
            args.repo,
            level=args.level,
            base_ref=args.base_ref,
            timeout_seconds=args.timeout_seconds,
            config_rel=args.config,
            pr_number=args.pr_number,
        )
        opt_fields, opt_warnings = sanitize_verdict_optional_fields(
            args.issue_number,
            args.tokenomics_summary_json,
            pr_number=args.pr_number,
        )
        for warn in opt_warnings:
            print(f"WARNING: {warn}", file=sys.stderr)
        result.update(opt_fields)
    encoded = json.dumps(result, indent=2) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(encoded, encoding="utf-8")
    else:
        print(encoded, end="")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
