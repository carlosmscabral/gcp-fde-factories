#!/usr/bin/env python3
"""Split-SA Level 1 + Level 2 verification runner and Contract 5 Verdict emitter for packs/adk.

Enforces real split-SA separation:
- Level 1 (offline, scrubbed HOME/ADC): pytest, final-stage root Dockerfile contract check,
  and GE export bundle check. Emits 'static-check-only' when no tests executed and
  'unit-test-verified' only when pytest passes.
- Level 2 deploy phase (Deployer SA only): refuses non-sandbox targets, validates
  --reasoning-engine project binding, registers or PATCHes ephemeral GE agent, and writes
  an optional state handoff file for the evaluate phase.
- Level 2 evaluate phase (Evaluator SA only): serves the Evaluator OAuth token strictly over a
  loopback GCE metadata server so google-auth resolves real ADC, starts the agent from the pinned
  runtime interpreter (--url), and runs agents-cli eval run on native tests/eval/datasets/*.json
  (plus legacy adk eval whenever evals/synthetic/*.evalset.json also exists) with fail-closed
  threshold, metric-coverage, and case-count validation.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import math
import os
import pathlib
import re
import subprocess
import sys
import tempfile
from typing import Any

import yaml

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent.parent
for candidate in (REPO_ROOT, SCRIPT_DIR, pathlib.Path("/opt/gcp-fde")):
    if candidate.exists() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from scripts.lib.io_utils import sha256_tree
from scripts.lib.schema_validator import validate_against_schema

try:
    from packs.adk.scripts.lib.agent_engine_smoke import run_remote_agent_engine_smoke
    from packs.adk.scripts.lib.eval_runtime import (
        EvaluatorMetadataServer,
        LocalAdkServer,
        metric_names_match,
        redact_secret,
        resolve_agents_cli_app_name,
        validate_agents_cli_eval_config,
    )
    from packs.adk.scripts.lib.ge_payload import (
        default_ge_schema,
        export_ge_bundle,
        patch_ge_agent,
        register_ge_agent,
    )
except ModuleNotFoundError:
    from lib.agent_engine_smoke import run_remote_agent_engine_smoke
    from lib.eval_runtime import (
        EvaluatorMetadataServer,
        LocalAdkServer,
        metric_names_match,
        redact_secret,
        resolve_agents_cli_app_name,
        validate_agents_cli_eval_config,
    )
    from lib.ge_payload import (
        default_ge_schema,
        export_ge_bundle,
        patch_ge_agent,
        register_ge_agent,
    )

PASS_COUNT_RE = re.compile(r"Tests passed:\s*(\d+)", re.I)
FAIL_COUNT_RE = re.compile(r"Tests failed:\s*(\d+)", re.I)
AGENTS_CLI_PASS_RE = re.compile(r"(?m)^RESULT:\s*PASS\b")
AGENTS_CLI_FAIL_OR_UNGATED_RE = re.compile(r"(?m)^RESULT:\s*(?:FAIL|NOT GATED)\b")
DEFAULT_AGENTS_CLI_EVAL_CONFIG = (
    "metrics_to_run:\n"
    "  - multi_turn_task_success\n"
    "  - multi_turn_tool_use_quality\n"
    "thresholds:\n"
    "  multi_turn_task_success: 0.8\n"
    "  multi_turn_tool_use_quality: 0.8\n"
)
REASONING_ENGINE_RE = re.compile(
    r"^projects/([a-z0-9-]+)/locations/[a-z0-9-]+/reasoningEngines/[A-Za-z0-9_-]+$"
)
ALL_GATES = (
    "l1:pytest",
    "l1:dockerfile-contract",
    "l1:ge-export-bundle",
    "l2:ge-sandbox-register",
    "l2:agent-engine-remote-smoke",
    "l2:adk-eval",
)


def _default_verdict_schema() -> pathlib.Path:
    """Locates schemas/verdict.schema.json inside repo or container /opt/gcp-fde."""
    for cand in (
        REPO_ROOT / "schemas" / "verdict.schema.json",
        pathlib.Path("/opt/gcp-fde/schemas/verdict.schema.json"),
    ):
        if cand.is_file():
            return cand
    return REPO_ROOT / "schemas" / "verdict.schema.json"


def _default_diversity_profile(repo: pathlib.Path) -> str:
    """Reads diversity_profile from .factory/factory.yaml or falls back to cross-model."""
    cfg_path = repo / ".factory" / "factory.yaml"
    if cfg_path.is_file():
        try:
            data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                val = str(data.get("diversity_profile") or "")
                if val in ("cross-vendor", "cross-model", "single-family"):
                    return val
        except (OSError, yaml.YAMLError):
            pass
    return "cross-model"


def validate_dockerfile_contract(dockerfile: pathlib.Path) -> list[str]:
    """Verifies final FROM stage declares an explicit non-root USER and CMD or ENTRYPOINT."""
    raw_lines = [
        ln.strip()
        for ln in dockerfile.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    stages: list[list[str]] = []
    for ln in raw_lines:
        if ln.upper().startswith("FROM "):
            stages.append([ln])
        elif stages:
            stages[-1].append(ln)
    if not stages:
        return ["Dockerfile missing FROM instruction."]

    final_stage = stages[-1]
    errors: list[str] = []
    users = [
        ln.split(None, 1)[1].strip()
        for ln in final_stage
        if ln.upper().startswith("USER ") and len(ln.split(None, 1)) > 1
    ]
    if not users:
        errors.append("Final Dockerfile stage must declare a non-root USER instruction.")
    else:
        final_user = users[-1]
        user_part = final_user.split(":", 1)[0].strip().lower()
        if "$" in final_user:
            errors.append(f"Final Dockerfile USER '{final_user}' must be literal, not a variable.")
        elif user_part in ("root", "0", ""):
            errors.append(f"Final Dockerfile stage must end with a non-root USER, got '{final_user}'.")

    has_entrypoint = any(
        ln.upper().startswith(("CMD ", "CMD[", "ENTRYPOINT ", "ENTRYPOINT["))
        for ln in final_stage
    )
    if not has_entrypoint:
        errors.append("Final Dockerfile stage missing CMD or ENTRYPOINT instruction.")
    return errors


def run_cli(cmd: list[str], env: dict[str, str], cwd: pathlib.Path, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    """Runs an isolated subprocess command with DEVNULL stdin and a hard timeout.

    Detaching stdin stops ADK CLI interactive telemetry prompts from blocking under fresh HOME directories (HC-10 F7).
    """
    return subprocess.run(
        cmd,
        env=env,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=timeout,
    )


def parse_adk_eval_output(stdout: str, stderr: str) -> tuple[bool, int, int]:
    """Parses legacy adk eval stdout/stderr and fails closed when 0 tests ran or any case failed."""
    combined = f"{stdout}\n{stderr}"
    passed = sum(int(m) for m in PASS_COUNT_RE.findall(combined))
    failed = sum(int(m) for m in FAIL_COUNT_RE.findall(combined))
    return (passed > 0 and failed == 0), passed, failed


def _resolve_eval_layouts(repo: pathlib.Path) -> tuple[pathlib.Path, list[pathlib.Path], list[pathlib.Path]]:
    """Detects native agents-cli datasets and legacy adk evalsets independently so neither silences the other (PR3-02).

    Returns (canonical_evals_dir, native_datasets, legacy_evalsets). canonical_evals_dir matches
    adk-verdict-gate.yml EVALS_DIR across all six directory layouts (PR3-11).
    """
    native_root = repo / "tests" / "eval"
    native_datasets_dir = native_root / "datasets"
    native_datasets = sorted(native_datasets_dir.glob("*.json")) if native_datasets_dir.is_dir() else []

    legacy_root = repo / "evals"
    legacy_synth = legacy_root / "synthetic"
    legacy_evalsets = sorted(legacy_synth.glob("*.evalset.json")) if legacy_synth.is_dir() else []

    if native_datasets:
        evals_dir = native_root
    elif legacy_evalsets:
        evals_dir = legacy_root
    elif native_root.is_dir():
        evals_dir = native_root
    else:
        evals_dir = legacy_root
    return evals_dir, native_datasets, legacy_evalsets


def _count_dataset_cases(dataset_path: pathlib.Path) -> tuple[int, str | None]:
    """Counts eval_cases inside one agents-cli EvaluationDataset JSON file, failing closed if empty or malformed."""
    try:
        raw = json.loads(dataset_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return 0, f"Unreadable dataset '{dataset_path.name}': {exc}"
    if not isinstance(raw, dict):
        return 0, f"Dataset '{dataset_path.name}' must contain a top-level JSON object."
    cases = raw.get("eval_cases")
    if not isinstance(cases, list) or not cases or not all(isinstance(c, dict) for c in cases):
        return 0, f"Dataset '{dataset_path.name}' must define a non-empty eval_cases list of objects."
    return len(cases), None


def parse_agents_cli_eval_results(
    stdout: str,
    stderr: str,
    output_dir: pathlib.Path,
    expected_cases: int,
    *,
    required_metrics: list[str] | None = None,
) -> tuple[bool, int, str]:
    """Validates agents-cli eval run output and results_*.json fail-closed (F-02, PR3-01, PR3-09).

    Rejects RESULT: NOT GATED, RESULT: FAIL, missing artifacts, non-integer or positive error counts,
    missing configured metrics, per-case metric errors, and dropped inference cases.
    """
    if expected_cases <= 0:
        return False, 0, "Dataset declared 0 expected eval cases."
    combined = f"{stdout}\n{stderr}"
    if AGENTS_CLI_FAIL_OR_UNGATED_RE.search(combined):
        return False, 0, "agents-cli eval run reported RESULT: FAIL or RESULT: NOT GATED (explicit thresholds required)."
    if not AGENTS_CLI_PASS_RE.search(combined):
        return False, 0, "agents-cli eval run output lacked a 'RESULT: PASS' verdict line."

    result_files = sorted(output_dir.glob("results_*.json")) if output_dir.is_dir() else []
    if not result_files:
        return False, 0, f"agents-cli eval run produced no results_*.json artifact under {output_dir}."
    try:
        data = json.loads(result_files[-1].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, 0, f"Unreadable grade results JSON '{result_files[-1].name}': {exc}"
    if not isinstance(data, dict):
        return False, 0, f"Grade results JSON '{result_files[-1].name}' must be a JSON object."

    summaries = data.get("summary_metrics")
    if not isinstance(summaries, list) or not summaries:
        return False, 0, "Grade results JSON contains no summary_metrics."
    reported_metrics: list[str] = []
    for summary in summaries:
        if not isinstance(summary, dict):
            return False, 0, "Malformed non-object entry in summary_metrics."
        m_name = str(summary.get("metric_name") or "").strip()
        if not m_name:
            return False, 0, "Entry in summary_metrics is missing metric_name."
        raw_err = summary.get("num_cases_error", 0)
        if raw_err is None:
            num_err = 0
        elif isinstance(raw_err, bool) or not isinstance(raw_err, int):
            return False, 0, f"Metric '{m_name}' reported non-integer num_cases_error: {raw_err!r}."
        else:
            num_err = raw_err
        if num_err != 0:
            return False, 0, f"Metric '{m_name}' reported {num_err} errored case(s)."
        mean_score = summary.get("mean_score")
        if isinstance(mean_score, bool) or not isinstance(mean_score, (int, float)) or not math.isfinite(float(mean_score)):
            return False, 0, f"Metric '{m_name}' reported invalid mean_score: {mean_score!r}."
        reported_metrics.append(m_name)

    for req_metric in required_metrics or []:
        if not any(metric_names_match(req_metric, rep) for rep in reported_metrics):
            return (
                False,
                0,
                f"Configured metric '{req_metric}' missing from summary_metrics ({reported_metrics}).",
            )

    case_results = data.get("eval_case_results")
    if not isinstance(case_results, list) or not case_results:
        return False, 0, "Grade results JSON contains 0 eval_case_results."
    graded_indices: set[int] = set()
    for pos, case in enumerate(case_results):
        if not isinstance(case, dict):
            return False, 0, f"Malformed eval_case_results[{pos}] entry."
        raw_idx = case.get("eval_case_index")
        idx = raw_idx if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) else pos
        candidates = case.get("response_candidate_results")
        if not isinstance(candidates, list) or not candidates:
            return False, 0, f"Case {idx} has no response_candidate_results."
        for cand in candidates:
            if not isinstance(cand, dict):
                return False, 0, f"Case {idx} has malformed response_candidate_results entry."
            m_results = cand.get("metric_results")
            if not isinstance(m_results, dict) or not m_results:
                return False, 0, f"Case {idx} has empty metric_results."
            for m_name, m_val in m_results.items():
                if not isinstance(m_val, dict):
                    return False, 0, f"Case {idx} metric '{m_name}' is malformed."
                if m_val.get("error_message"):
                    return False, 0, f"Case {idx} metric '{m_name}' errored: {m_val['error_message']}"
                score = m_val.get("score")
                if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score)):
                    return False, 0, f"Case {idx} metric '{m_name}' returned invalid score: {score!r}."
        graded_indices.add(idx)

    if len(graded_indices) < expected_cases:
        return (
            False,
            len(graded_indices),
            f"Dropped inference cases detected: graded {len(graded_indices)} of {expected_cases} dataset cases.",
        )
    return True, len(graded_indices), ""


def _resolve_agent_dir(repo: pathlib.Path, requested: str) -> str:
    """Resolves the ADK agent directory from CLI flag, agents-cli-manifest.yaml, app/, or legacy agent/."""
    if requested.strip():
        return requested.strip()
    manifest_path = repo / "agents-cli-manifest.yaml"
    if manifest_path.is_file():
        try:
            raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            raw = None
        if isinstance(raw, dict):
            ad = raw.get("agent_directory")
            if isinstance(ad, str) and ad.strip():
                cand = pathlib.PurePosixPath(ad.strip())
                if not cand.is_absolute() and ".." not in cand.parts and (repo / ad.strip()).is_dir():
                    return ad.strip()
    if (repo / "app").is_dir():
        return "app"
    return "agent"


def _cli_diagnostic_tail(stdout: str, stderr: str, secret: str, limit: int = 360) -> str:
    """Extracts a compact redacted diagnostic tail from CLI stderr or stdout (PR3-08)."""
    raw = (stderr or "").strip() or (stdout or "").strip()
    if not raw:
        return ""
    compact = " ".join(raw.splitlines())
    return redact_secret(compact[-limit:], secret)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses CLI flags for the split-SA ADK + GE verification gate."""
    p = argparse.ArgumentParser(description="Run ADK Level 1 + Level 2 verification and GE export check.")
    p.add_argument("--repo-dir", required=True, type=pathlib.Path)
    p.add_argument("--agent-dir", default="", help="ADK agent package dir (auto-detects manifest, app/, then agent/).")
    p.add_argument("--ge-manifest", default="ge_manifest.json")
    p.add_argument("--ge-export-out", type=pathlib.Path, default=None)
    p.add_argument("--pr-number", required=True, type=int)
    p.add_argument("--issue-number", type=int, default=None, help="Optional tracking GitHub Issue number.")
    p.add_argument("--commit-sha", required=True)
    p.add_argument("--diversity-profile", default="", choices=["", "cross-vendor", "cross-model", "single-family"])
    p.add_argument("--mode", default="level1-only", choices=["level1-only", "sandbox-live"])
    p.add_argument("--phase", default="evaluate", choices=["deploy", "evaluate"])
    p.add_argument("--sandbox-project", default="")
    p.add_argument("--sandbox-project-number", default=os.environ.get("SANDBOX_PROJECT_NUMBER", ""))
    p.add_argument("--reasoning-engine", default="")
    p.add_argument("--sandbox-ge-agent", default="", help="Existing Sandbox GE agent resource to PATCH instead of POST.")
    p.add_argument("--ge-agent-state-file", type=pathlib.Path, default=None, help="JSON handoff file from deploy to evaluate phase.")
    p.add_argument("--expected-evaluator-sa", default="")
    p.add_argument(
        "--eval-config",
        default="",
        help="Optional path to trusted native eval config (also applies to legacy-only repos for compatibility).",
    )
    p.add_argument(
        "--no-repo-eval-config",
        action="store_true",
        help="Ignore repo-local native eval config and run with built-in defaults (CI mounts a read-only host config via --eval-config).",
    )
    p.add_argument(
        "--legacy-eval-config",
        default="",
        help="Optional path to trusted legacy evals/eval_config.json when legacy evalsets are present (PR3-02).",
    )
    p.add_argument(
        "--no-repo-legacy-eval-config",
        action="store_true",
        help="Ignore repo-local evals/eval_config.json when running legacy adk eval (PR3-02, N5).",
    )
    p.add_argument(
        "--eval-url",
        default="",
        help="Optional pre-started ADK server URL for agents-cli eval run --url (omitted starts pinned local server).",
    )
    p.add_argument("--remote-smoke-prompt", default="Hello, run a quick health status check.")
    p.add_argument("--skip-remote-smoke", action="store_true", help="Skips remote ReasoningEngine session smoke (unit tests only).")
    p.add_argument("--verdict-out", required=True, type=pathlib.Path)
    p.add_argument("--ge-schema", type=pathlib.Path, default=default_ge_schema(REPO_ROOT))
    p.add_argument("--verdict-schema", type=pathlib.Path, default=_default_verdict_schema())
    return p.parse_args(argv)


def _remaining_gates(executed: list[str], extra_skipped: list[str] | None = None) -> list[str]:
    """Computes deterministic gates_skipped list from ALL_GATES plus any explicit skip markers."""
    seen = set(executed)
    out = [g for g in ALL_GATES if g not in seen]
    for item in extra_skipped or []:
        if item not in out and item not in seen:
            out.append(item)
    return out


def _write_verdict(
    args: argparse.Namespace,
    diversity_profile: str,
    evals_dir: pathlib.Path,
    gates_executed: list[str],
    gates_skipped: list[str],
    verdict: str,
    ge_agent_resource: str | None = None,
    exit_code: int = 0,
) -> int:
    """Validates and writes a Contract 5 Verdict JSON record, returning exit_code."""
    payload: dict[str, Any] = {
        "schema_version": "1",
        "pack": "adk",
        "pr_number": args.pr_number,
        "commit_sha": args.commit_sha,
        "diversity_profile": diversity_profile,
        "ephemeral_app_name": args.reasoning_engine or None,
        "ge_agent_resource": ge_agent_resource,
        "evaluation_run_ids": [],
        "expected_evaluator_sa": args.expected_evaluator_sa or None,
        "evals_tree_sha256": sha256_tree(evals_dir),
        "gates_executed": gates_executed,
        "gates_skipped": gates_skipped,
        "not_verifiable_surfaces": [],
        "verdict": verdict,
        "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    issue_num = getattr(args, "issue_number", None)
    if isinstance(issue_num, int) and not isinstance(issue_num, bool) and issue_num >= 1:
        payload["issue_number"] = issue_num
    schema_errs = validate_against_schema(payload, args.verdict_schema)
    if schema_errs:
        print("INTERNAL VERDICT SCHEMA ERROR: " + " | ".join(schema_errs), file=sys.stderr)
        payload["verdict"] = "verifier-failed"
        exit_code = 1
    args.verdict_out.parent.mkdir(parents=True, exist_ok=True)
    args.verdict_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return exit_code


def _validate_reasoning_engine_project(
    reasoning_engine: str,
    sandbox_project: str,
    sandbox_project_number: str = "",
) -> str | None:
    """Verifies --reasoning-engine belongs to sandbox_project ID or explicit numeric sandbox_project_number."""
    if not reasoning_engine:
        return None
    m = REASONING_ENGINE_RE.match(reasoning_engine)
    if not m:
        return f"Invalid --reasoning-engine resource format: '{reasoning_engine}'."
    allowed = {p for p in (sandbox_project.strip(), sandbox_project_number.strip()) if p}
    if m.group(1) not in allowed:
        return (
            f"Refusing cross-project --reasoning-engine '{m.group(1)}' != sandbox '{sandbox_project}'"
            + (f" or number '{sandbox_project_number}'." if sandbox_project_number else " (pass --sandbox-project-number for numeric GCP paths).")
        )
    return None


def _build_eval_env(
    eval_home: str,
    sandbox_project: str,
    evaluator_tok: str,
    metadata_host_port: str,
) -> dict[str, str]:
    """Constructs the scrubbed evaluation environment wired strictly to the loopback Evaluator metadata server."""
    no_proxy_parts = [p.strip() for p in os.environ.get("NO_PROXY", "").split(",") if p.strip()]
    for host in ("127.0.0.1", "localhost"):
        if host not in no_proxy_parts:
            no_proxy_parts.append(host)
    no_proxy_val = ",".join(no_proxy_parts)
    eval_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": eval_home,
        "CLOUDSDK_CONFIG": str(pathlib.Path(eval_home) / ".gcloud"),
        "XDG_CONFIG_HOME": str(pathlib.Path(eval_home) / ".config"),
        "LANG": "C.UTF-8",
        "NO_PROXY": no_proxy_val,
        "no_proxy": no_proxy_val,
        "GOOGLE_CLOUD_PROJECT": sandbox_project,
        "GOOGLE_CLOUD_LOCATION": os.environ.get("GOOGLE_CLOUD_LOCATION", "global"),
        "GOOGLE_GENAI_USE_VERTEXAI": "1",
        "GCE_METADATA_HOST": metadata_host_port,
        "GCE_METADATA_ROOT": metadata_host_port,
        "GCE_METADATA_IP": metadata_host_port,
        "CLOUDSDK_AUTH_ACCESS_TOKEN": evaluator_tok,
        "ADK_EVALUATOR_OAUTH_TOKEN": evaluator_tok,
        "AGENTS_CLI_TELEMETRY": "0",
        "AGENTS_CLI_DISABLE_OVERRIDES": "1",
        "BUILD_ID": "scion",
    }
    for passthrough in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        if os.environ.get(passthrough):
            eval_env[passthrough] = os.environ[passthrough]
    return eval_env


def main(argv: list[str] | None = None) -> int:
    """Executes credential-scrubbed Level 1 checks and strict split-SA Level 2 phases."""
    args = parse_args(argv)
    repo = args.repo_dir.resolve()
    diversity_profile = args.diversity_profile or _default_diversity_profile(repo)
    evals_dir, native_datasets, legacy_evalsets = _resolve_eval_layouts(repo)
    evals_hash = sha256_tree(evals_dir)
    gates_executed: list[str] = []

    with tempfile.TemporaryDirectory(prefix="adk-l1-home-") as tmp_home:
        off_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": tmp_home,
            "CLOUDSDK_CONFIG": str(pathlib.Path(tmp_home) / ".gcloud"),
            "XDG_CONFIG_HOME": str(pathlib.Path(tmp_home) / ".config"),
            "LANG": "C.UTF-8",
            "GOOGLE_APPLICATION_CREDENTIALS": "/dev/null",
            "GCE_METADATA_HOST": "127.0.0.1:1",
            "AGENTS_CLI_TELEMETRY": "0",
            "AGENTS_CLI_DISABLE_OVERRIDES": "1",
            "BUILD_ID": "scion",
        }
        pytest_ran = False
        if (repo / "tests").is_dir() and any((repo / "tests").rglob("test_*.py")):
            res = run_cli([sys.executable, "-m", "pytest", "tests/", "-q"], off_env, repo)
            gates_executed.append("l1:pytest")
            pytest_ran = True
            if res.returncode != 0:
                return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)

        dockerfile = repo / "Dockerfile"
        if dockerfile.is_file():
            df_errs = validate_dockerfile_contract(dockerfile)
            gates_executed.append("l1:dockerfile-contract")
            if df_errs:
                for err in df_errs:
                    print(f"DOCKERFILE CONTRACT FAILED: {err}", file=sys.stderr)
                return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)

        ge_manifest_path = repo / args.ge_manifest
        spec: dict[str, Any] | None = None
        if ge_manifest_path.is_file():
            try:
                spec = json.loads(ge_manifest_path.read_text(encoding="utf-8"))
                if not isinstance(spec, dict):
                    raise ValueError("ge_manifest.json must contain a JSON object.")
                out_dir = args.ge_export_out or (repo / "dist" / "ge-export")
                export_ge_bundle(
                    spec, out_dir, args.ge_schema, commit_sha=args.commit_sha, evals_tree_sha256=evals_hash
                )
                gates_executed.append("l1:ge-export-bundle")
            except (OSError, json.JSONDecodeError, ValueError, KeyError) as exc:
                print(f"GE EXPORT FAILED: {exc}", file=sys.stderr)
                return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)

    if args.mode == "level1-only":
        lvl = "unit-test-verified" if pytest_ran else "static-check-only"
        return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), lvl, exit_code=0)

    # Level 2 Phase A: Deployer SA only (registers or PATCHes ephemeral Sandbox GE agent).
    if args.phase == "deploy":
        deployer_tok = os.environ.get("ADK_DEPLOYER_OAUTH_TOKEN", "").strip()
        if not (args.sandbox_project and deployer_tok and spec is not None):
            return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed, ["l2:missing-deployer-inputs"]), "verifier-blocked", exit_code=1)
        if spec["gemini_enterprise"]["project_id"] != args.sandbox_project:
            print(
                f"REFUSED: ge_manifest project '{spec['gemini_enterprise']['project_id']}' != sandbox '{args.sandbox_project}'.",
                file=sys.stderr,
            )
            return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-blocked", exit_code=1)
        re_err = _validate_reasoning_engine_project(args.reasoning_engine, args.sandbox_project, args.sandbox_project_number)
        if re_err:
            print(f"REFUSED: {re_err}", file=sys.stderr)
            return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-blocked", exit_code=1)

        ephemeral_name = f"[CI] PR-{args.pr_number}-{args.commit_sha} {spec['display_name']}"[:120]
        try:
            if args.sandbox_ge_agent:
                st, body = patch_ge_agent(
                    args.sandbox_ge_agent,
                    spec,
                    deployer_tok,
                    args.sandbox_project,
                    ephemeral_name,
                    args.reasoning_engine,
                    quota_project_number=args.sandbox_project_number,
                )
            else:
                st, body = register_ge_agent(
                    spec, deployer_tok, args.sandbox_project, ephemeral_name, args.reasoning_engine
                )
        except ValueError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-blocked", exit_code=1)
        gates_executed.append("l2:ge-sandbox-register")
        if st in (0, 401, 403, 429) or st >= 500:
            return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-blocked", exit_code=1)
        if not (200 <= st < 300):
            return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)
        ge_res = str(body.get("name") or args.sandbox_ge_agent or "") or None
        handoff = {"ge_agent_resource": ge_res, "reused": bool(args.sandbox_ge_agent), "status": st}
        if args.ge_agent_state_file:
            args.ge_agent_state_file.parent.mkdir(parents=True, exist_ok=True)
            args.ge_agent_state_file.write_text(json.dumps(handoff, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(handoff, indent=2))
        return 0

    # Level 2 Phase B: Evaluator SA only (runs scrubbed evals behind loopback metadata ADC and emits live-gcp-verified Verdict).
    evaluator_tok = os.environ.get("ADK_EVALUATOR_OAUTH_TOKEN", "").strip()
    resolved_ge_agent = args.sandbox_ge_agent
    if not resolved_ge_agent and args.ge_agent_state_file and args.ge_agent_state_file.is_file():
        try:
            state = json.loads(args.ge_agent_state_file.read_text(encoding="utf-8"))
            if isinstance(state, dict) and state.get("ge_agent_resource"):
                resolved_ge_agent = str(state["ge_agent_resource"])
        except (OSError, json.JSONDecodeError):
            pass

    if not (args.sandbox_project and evaluator_tok and args.expected_evaluator_sa):
        return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed, ["l2:missing-evaluator-inputs"]), "verifier-blocked", exit_code=1)
    re_err = _validate_reasoning_engine_project(args.reasoning_engine, args.sandbox_project, args.sandbox_project_number)
    if re_err:
        print(f"REFUSED: {re_err}", file=sys.stderr)
        return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-blocked", exit_code=1)
    # Both Vertex AI Agent Engine (--reasoning-engine) and Gemini Enterprise (--sandbox-ge-agent) are optional.
    # Standalone evaluation runs against the agent package using the least-privilege Evaluator SA (ADR-005).

    # Verify the deployed Vertex AI Agent Engine handles real session creation and streamed replies remotely (HC-11).
    # Never allow --skip-remote-smoke in production; even under ADK_GATE_UNIT_TEST=1 it downgrades the verdict.
    remote_smoke_skipped = False
    if args.reasoning_engine:
        if args.skip_remote_smoke:
            if os.environ.get("ADK_GATE_UNIT_TEST") != "1":
                print(
                    "REFUSED: --skip-remote-smoke requires ADK_GATE_UNIT_TEST=1 and cannot emit live-gcp-verified.",
                    file=sys.stderr,
                )
                return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-blocked", exit_code=1)
            remote_smoke_skipped = True
        else:
            ok_remote, remote_info = run_remote_agent_engine_smoke(
                reasoning_engine=args.reasoning_engine,
                access_token=evaluator_tok,
                quota_project=args.sandbox_project,
                prompt=args.remote_smoke_prompt,
            )
            gates_executed.append("l2:agent-engine-remote-smoke")
            if not ok_remote:
                print(f"REMOTE AGENT ENGINE SMOKE FAILED: {remote_info}", file=sys.stderr)
                return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)

    if not native_datasets and not legacy_evalsets:
        return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed, ["l2:no-evalsets"]), "verifier-failed", exit_code=1)

    try:
        meta_ctx = EvaluatorMetadataServer(
            access_token=evaluator_tok,
            service_account_email=args.expected_evaluator_sa,
            project_id=args.sandbox_project,
            project_number=args.sandbox_project_number,
        )
    except ValueError as exc:
        print(f"REFUSED: {redact_secret(str(exc), evaluator_tok)}", file=sys.stderr)
        return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-blocked", exit_code=1)

    # Scrub ambient credentials, bind google-auth strictly to the loopback Evaluator metadata server (PR3-04),
    # and disable agents-cli telemetry, background npx drift checks, and project-root extension overrides (PR3-01, F-07).
    total_passed = 0
    with tempfile.TemporaryDirectory(prefix="adk-l2-eval-") as eval_home, meta_ctx as meta_srv:
        eval_env = _build_eval_env(eval_home, args.sandbox_project, evaluator_tok, meta_srv.host_port)
        agent_dir = _resolve_agent_dir(repo, args.agent_dir)

        if native_datasets and legacy_evalsets:
            print(
                "NOTE: Both native tests/eval/datasets/*.json and legacy evals/synthetic/*.evalset.json exist; "
                "executing both evaluation engines so neither layout can silence the other.",
                file=sys.stderr,
            )

        if native_datasets:
            if not (repo / "agents-cli-manifest.yaml").is_file():
                gates_executed.append("l2:adk-eval")
                print(
                    "Missing agents-cli-manifest.yaml at repository root (required by agents-cli eval run).",
                    file=sys.stderr,
                )
                return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)

            if args.eval_config:
                cfg_path = pathlib.Path(args.eval_config)
                if not cfg_path.is_file():
                    print(f"Trusted --eval-config file not found: {cfg_path}", file=sys.stderr)
                    return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)
            elif args.no_repo_eval_config:
                # Write a clean declarative built-in config inside eval_home so agents-cli never loads untrusted PR config or Python (N5).
                cfg_path = pathlib.Path(eval_home) / "trusted_default_eval_config.yaml"
                cfg_path.write_text(DEFAULT_AGENTS_CLI_EVAL_CONFIG, encoding="utf-8")
                cfg_path.chmod(0o444)
            else:
                native_root = repo / "tests" / "eval"
                yaml_cfg = native_root / "eval_config.yaml"
                json_cfg = native_root / "eval_config.json"
                if yaml_cfg.is_file():
                    cfg_path = yaml_cfg
                elif json_cfg.is_file():
                    cfg_path = json_cfg
                else:
                    print(
                        "Missing tests/eval/eval_config.yaml (with explicit thresholds) for agents-cli eval run.",
                        file=sys.stderr,
                    )
                    return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)

            required_metrics, cfg_err = validate_agents_cli_eval_config(cfg_path)
            if cfg_err:
                gates_executed.append("l2:adk-eval")
                print(f"Invalid agents-cli eval config: {cfg_err}", file=sys.stderr)
                return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)

            eval_region = os.environ.get("ADK_EVAL_REGION", "global").strip() or "global"
            app_name = resolve_agents_cli_app_name(repo, agent_dir, args.agent_dir)
            raw_srv_timeout = os.environ.get("ADK_LOCAL_SERVER_TIMEOUT", "60").strip()
            try:
                srv_timeout = max(5.0, float(raw_srv_timeout))
            except ValueError:
                srv_timeout = 60.0

            server_cm: contextlib.AbstractContextManager[Any]
            if args.eval_url.strip():
                server_cm = contextlib.nullcontext(args.eval_url.strip())
            else:
                server_cm = LocalAdkServer(
                    repo,
                    agent_dir,
                    eval_env,
                    startup_timeout=srv_timeout,
                    secret_to_redact=evaluator_tok,
                )

            try:
                with server_cm as srv_handle:
                    server_url = srv_handle if isinstance(srv_handle, str) else srv_handle.url
                    for idx, ds in enumerate(native_datasets):
                        expected_cases, ds_err = _count_dataset_cases(ds)
                        if ds_err:
                            gates_executed.append("l2:adk-eval")
                            print(f"agents-cli eval dataset invalid ({ds.name}): {ds_err}", file=sys.stderr)
                            return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)
                        ds_out = pathlib.Path(eval_home) / f"grade-results-{idx}"
                        ds_out.mkdir(parents=True, exist_ok=True)
                        cmd = [
                            "agents-cli",
                            "eval",
                            "run",
                            "--url",
                            server_url,
                            "--app-name",
                            app_name,
                            "--dataset",
                            str(ds),
                            "--config",
                            str(cfg_path),
                            "--output",
                            str(ds_out),
                            "--project",
                            args.sandbox_project,
                            "--region",
                            eval_region,
                        ]
                        try:
                            res = run_cli(cmd, eval_env, repo, timeout=300)
                        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                            print(f"agents-cli eval run blocked: {exc}", file=sys.stderr)
                            return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-blocked", exit_code=1)
                        ok, graded_cnt, reason = parse_agents_cli_eval_results(
                            res.stdout,
                            res.stderr,
                            ds_out,
                            expected_cases,
                            required_metrics=required_metrics,
                        )
                        total_passed += graded_cnt
                        if res.returncode != 0 or not ok:
                            gates_executed.append("l2:adk-eval")
                            cli_tail = _cli_diagnostic_tail(res.stdout, res.stderr, evaluator_tok)
                            detail = reason
                            if cli_tail:
                                detail = f"{reason} | cli_output: {cli_tail}" if detail else cli_tail
                            print(
                                f"agents-cli eval run failed on {ds.name} (rc={res.returncode}, graded={graded_cnt}/{expected_cases}): {detail}",
                                file=sys.stderr,
                            )
                            return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)
            except (RuntimeError, OSError) as exc:
                gates_executed.append("l2:adk-eval")
                print(
                    f"agents-cli eval local server failed: {redact_secret(str(exc), evaluator_tok)}",
                    file=sys.stderr,
                )
                return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)

        if legacy_evalsets:
            # Day-2 backward compatibility for pre-PR3 brownfield repos still using evals/synthetic/*.evalset.json.
            # Runs alongside native datasets when both exist so adding one native dataset cannot bypass legacy suites (PR3-02).
            print(
                "DEPRECATED: Running legacy adk eval on evals/synthetic/*.evalset.json; "
                "migrate to tests/eval/datasets/*.json, tests/eval/eval_config.yaml, and agents-cli-manifest.yaml per google-agents-cli-eval.",
                file=sys.stderr,
            )
            legacy_cfg: pathlib.Path | None
            if args.legacy_eval_config:
                legacy_cfg = pathlib.Path(args.legacy_eval_config)
                if not legacy_cfg.is_file():
                    print(f"Trusted --legacy-eval-config file not found: {legacy_cfg}", file=sys.stderr)
                    return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)
            elif args.no_repo_legacy_eval_config:
                legacy_cfg = None
            elif not native_datasets and args.eval_config:
                legacy_cfg = pathlib.Path(args.eval_config)
                if not legacy_cfg.is_file():
                    print(f"Trusted --eval-config file not found: {legacy_cfg}", file=sys.stderr)
                    return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)
            elif not native_datasets and args.no_repo_eval_config:
                legacy_cfg = None
            else:
                legacy_cfg = repo / "evals" / "eval_config.json"

            for es in legacy_evalsets:
                cmd = ["adk", "eval", agent_dir, str(es), "--print_detailed_results"]
                if legacy_cfg is not None and legacy_cfg.is_file():
                    cmd.extend(["--config_file_path", str(legacy_cfg)])
                try:
                    res = run_cli(cmd, eval_env, repo, timeout=300)
                except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                    print(f"adk eval blocked: {exc}", file=sys.stderr)
                    return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-blocked", exit_code=1)
                ok, p_cnt, f_cnt = parse_adk_eval_output(res.stdout, res.stderr)
                total_passed += p_cnt
                if res.returncode != 0 or not ok:
                    gates_executed.append("l2:adk-eval")
                    cli_tail = _cli_diagnostic_tail(res.stdout, res.stderr, evaluator_tok)
                    suffix = f" | cli_output: {cli_tail}" if cli_tail else ""
                    print(f"adk eval failed on {es.name}: passed={p_cnt}, failed={f_cnt}{suffix}", file=sys.stderr)
                    return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)

    gates_executed.append("l2:adk-eval")
    if total_passed <= 0:
        return _write_verdict(args, diversity_profile, evals_dir, gates_executed, _remaining_gates(gates_executed), "verifier-failed", exit_code=1)
    final_verdict = "unit-test-verified" if remote_smoke_skipped else "live-gcp-verified"
    # Emit a sanitized summary line (counts only, zero secrets or prompts) so CI logs prove executed scope (Q10-GA7).
    print(
        "ADK_EVAL_SUMMARY="
        + json.dumps(
            {
                "native_datasets": [ds.name for ds in native_datasets],
                "legacy_evalsets": [es.name for es in legacy_evalsets],
                "passed_cases": total_passed,
                "verdict": final_verdict,
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return _write_verdict(
        args,
        diversity_profile,
        evals_dir,
        gates_executed,
        _remaining_gates(gates_executed),
        final_verdict,
        ge_agent_resource=resolved_ge_agent or None,
        exit_code=0,
    )


if __name__ == "__main__":
    raise SystemExit(main())
