"""Live GCP Sandbox API provenance verifiers for GECX, ADK, and Generic packs (Contract 5).

Reads back live CES evaluationRuns, Vertex AI ReasoningEngine, Cloud Run v2 services,
and Discovery Engine Gemini Enterprise agents under the read-only Sandbox Evaluator SA.
"""
from __future__ import annotations

import re
import urllib.parse
from typing import Any

from scripts.lib.verdict_live_common import (
    FetchFn,
    default_sandbox_get,
    extract_location,
    extract_project,
    is_safe_resource_path,
    matches_pr_tag,
    project_matches,
    resource_name_matches,
    verify_cloud_run_service,
)

__all__ = [
    "FetchFn",
    "default_sandbox_get",
    "project_matches",
    "verify_adk_live",
    "verify_ces_runs",
    "verify_generic_live",
]

_PRINCIPAL_PREFIX_RE = re.compile(r"^(?:serviceAccount|user):", re.IGNORECASE)


def _normalize_principal(raw: str) -> str:
    """Strips IAM member prefixes so principal equality cannot be bypassed via substring matches (ADV-M6)."""
    return _PRINCIPAL_PREFIX_RE.sub("", (raw or "").strip()).lower()


def _list_ces_runs_paginated(
    base_url: str, access_token: str, sandbox_project: str, fetch_fn: FetchFn
) -> tuple[bool, list[dict[str, Any]], str]:
    """Fetches all pages of CES evaluationRuns under an ephemeral Sandbox app."""
    runs: list[dict[str, Any]] = []
    page_token = ""
    for _ in range(20):
        url = f"{base_url}?pageToken={urllib.parse.quote(page_token)}" if page_token else base_url
        status, body = fetch_fn(url, access_token, sandbox_project)
        if status != 200:
            return False, [], f"CES API GET {url} returned HTTP {status}."
        runs.extend(body.get("evaluationRuns", []) or [])
        page_token = str(body.get("nextPageToken") or "")
        if not page_token:
            return True, runs, ""
    return True, runs, ""


def verify_ces_runs(
    verdict: dict[str, Any],
    sandbox_project: str,
    expected_evaluator_sa: str,
    access_token: str,
    fetch_fn: FetchFn,
    sandbox_project_number: str = "",
) -> list[str]:
    """Verifies ephemeral CES app PR/commit binding and paginated evaluationRuns fail-closed (ADV-M6)."""
    errors: list[str] = []
    app_name = str(verdict.get("ephemeral_app_name") or "")
    if not app_name:
        return ["GECX live-gcp-verified requires non-empty ephemeral_app_name."]
    if not is_safe_resource_path(app_name):
        return [f"Malformed CES app resource path: '{app_name}'."]
    if not project_matches(extract_project(app_name), sandbox_project, sandbox_project_number):
        return [f"CES app project '{extract_project(app_name)}' != sandbox_project '{sandbox_project}'."]

    v_sa = str(verdict.get("expected_evaluator_sa") or "").strip()
    if expected_evaluator_sa and v_sa != expected_evaluator_sa:
        errors.append(f"Verdict expected_evaluator_sa '{v_sa}' != CI evaluator SA '{expected_evaluator_sa}'.")
    target_sa = (expected_evaluator_sa or v_sa).strip()
    if not target_sa:
        errors.append("GECX live-gcp-verified requires --expected-evaluator-sa or expected_evaluator_sa.")

    pr_num = int(verdict["pr_number"])
    pr_tag = f"PR-{pr_num}"
    sha7 = str(verdict["commit_sha"])[:7]
    app_url = f"https://ces.googleapis.com/v1beta/{app_name}"
    app_status, app_body = fetch_fn(app_url, access_token, sandbox_project)
    if app_status != 200 or not isinstance(app_body, dict):
        errors.append(f"CES app GET {app_url} failed provenance check (HTTP {app_status}).")
    else:
        if not resource_name_matches(str(app_body.get("name") or ""), app_name, sandbox_project, sandbox_project_number):
            errors.append(f"CES app GET {app_url} returned mismatched name '{app_body.get('name') or ''}'.")
        disp = str(app_body.get("displayName") or "").strip()
        if not disp or not matches_pr_tag(disp, pr_num) or sha7 not in disp:
            errors.append(f"CES app displayName '{disp}' is not bound to {pr_tag} and commit {sha7}.")

    ok, all_runs, err = _list_ces_runs_paginated(
        f"https://ces.googleapis.com/v1beta/{app_name}/evaluationRuns",
        access_token,
        sandbox_project,
        fetch_fn,
    )
    if not ok:
        errors.append(err)
        return errors

    runs_by_name = {r.get("name"): r for r in all_runs if isinstance(r, dict)}
    for run_id in verdict["evaluation_run_ids"]:
        run = runs_by_name.get(run_id)
        if not run:
            errors.append(f"Claimed evaluationRun '{run_id}' does not exist in CES Sandbox.")
            continue
        state = str(run.get("state") or "").strip().upper()
        if state not in ("SUCCEEDED", "COMPLETED"):
            errors.append(f"evaluationRun '{run_id}' ended in state '{state or 'MISSING'}' (expected SUCCEEDED or COMPLETED).")
        prog = run.get("progress") or {}
        if int(prog.get("totalCount", 0) or 0) <= 0:
            errors.append(f"evaluationRun '{run_id}' executed 0 test cases.")
        if int(prog.get("failedCount", 0) or 0) > 0:
            errors.append(f"evaluationRun '{run_id}' recorded {prog['failedCount']} failed case(s).")
        initiated = str(run.get("initiatedBy") or "").strip()
        if target_sa:
            if not initiated or _normalize_principal(initiated) != _normalize_principal(target_sa):
                errors.append(f"evaluationRun '{run_id}' initiatedBy '{initiated or 'MISSING'}' != expected SA '{target_sa}'.")
    return errors


def verify_adk_live(
    verdict: dict[str, Any],
    sandbox_project: str,
    expected_evaluator_sa: str,
    access_token: str,
    fetch_fn: FetchFn,
    sandbox_project_number: str = "",
) -> list[str]:
    """Verifies ADK Sandbox ReasoningEngine, Cloud Run, and Gemini Enterprise provenance."""
    errors: list[str] = []
    v_sa = str(verdict.get("expected_evaluator_sa") or "").strip()
    if not v_sa:
        errors.append("ADK live-gcp-verified requires non-empty expected_evaluator_sa.")
    if expected_evaluator_sa and v_sa != expected_evaluator_sa:
        errors.append(f"Verdict expected_evaluator_sa '{v_sa}' != CI evaluator SA '{expected_evaluator_sa}'.")
    gates_exec = verdict.get("gates_executed") or []
    gates_skip = verdict.get("gates_skipped") or []
    if "l2:adk-eval" not in gates_exec:
        errors.append("ADK live-gcp-verified requires 'l2:adk-eval' in gates_executed.")

    pr_num = int(verdict["pr_number"])
    pr_tag = f"PR-{pr_num}"
    sha7 = str(verdict["commit_sha"])[:7]
    app_name = str(verdict.get("ephemeral_app_name") or "")
    ge_agent = str(verdict.get("ge_agent_resource") or "")

    if app_name and "/reasoningEngines/" in app_name:
        if "l2:agent-engine-remote-smoke" not in gates_exec or "l2:agent-engine-remote-smoke" in gates_skip:
            errors.append(
                "ADK ReasoningEngine live-gcp-verified requires 'l2:agent-engine-remote-smoke' in gates_executed and not in gates_skipped."
            )

    if app_name:
        if not is_safe_resource_path(app_name):
            errors.append(f"Malformed ADK runtime resource path: '{app_name}'.")
        elif not project_matches(extract_project(app_name), sandbox_project, sandbox_project_number):
            errors.append(f"Ephemeral ADK runtime project '{extract_project(app_name)}' != sandbox_project '{sandbox_project}'.")
        elif "/services/" in app_name:
            errors.extend(
                verify_cloud_run_service(
                    app_name,
                    pr_tag,
                    sha7,
                    sandbox_project,
                    sandbox_project_number,
                    access_token,
                    fetch_fn,
                    require_factory_ci_label=True,
                )
            )
        else:
            loc = extract_location(app_name)
            if not loc:
                errors.append(f"ReasoningEngine resource path is missing '/locations/<region>/': '{app_name}'.")
            else:
                url = f"https://{loc}-aiplatform.googleapis.com/v1beta1/{app_name}"
                status, body = fetch_fn(url, access_token, sandbox_project)
                if status != 200 or not resource_name_matches(
                    str(body.get("name") or ""), app_name, sandbox_project, sandbox_project_number
                ):
                    errors.append(f"Vertex AI Agent Engine GET {url} failed verification (HTTP {status}).")
                else:
                    disp = str(body.get("displayName") or "")
                    if not matches_pr_tag(disp, pr_num) or sha7 not in disp:
                        errors.append(f"ReasoningEngine displayName '{disp}' is not bound to {pr_tag} and commit {sha7}.")

    if ge_agent:
        if not is_safe_resource_path(ge_agent):
            errors.append(f"Malformed Gemini Enterprise agent resource path: '{ge_agent}'.")
        elif not project_matches(extract_project(ge_agent), sandbox_project, sandbox_project_number):
            errors.append(f"Gemini Enterprise agent project '{extract_project(ge_agent)}' != sandbox_project '{sandbox_project}'.")
        else:
            loc = extract_location(ge_agent)
            if not loc:
                errors.append(f"Gemini Enterprise agent path is missing '/locations/<loc>/': '{ge_agent}'.")
            else:
                prefix = "" if loc == "global" else f"{loc}-"
                url = f"https://{prefix}discoveryengine.googleapis.com/v1alpha/{ge_agent}"
                status, body = fetch_fn(url, access_token, sandbox_project)
                if status != 200 or not resource_name_matches(
                    str(body.get("name") or ""), ge_agent, sandbox_project, sandbox_project_number
                ):
                    errors.append(f"Gemini Enterprise GET {url} failed verification (HTTP {status}).")
                else:
                    disp = str(body.get("displayName") or "")
                    if "[CI]" not in disp or not matches_pr_tag(disp, pr_num) or sha7 not in disp:
                        errors.append(
                            f"Gemini Enterprise agent displayName '{disp}' is not bound to [CI], {pr_tag}, and commit {sha7}."
                        )
    return errors


def verify_generic_live(
    verdict: dict[str, Any],
    sandbox_project: str,
    expected_evaluator_sa: str,
    access_token: str,
    fetch_fn: FetchFn,
    sandbox_project_number: str = "",
) -> list[str]:
    """Verifies packs/generic live-gcp-verified verdicts against Sandbox Cloud Run v2 provenance."""
    errors: list[str] = []
    v_sa = str(verdict.get("expected_evaluator_sa") or "").strip()
    if expected_evaluator_sa and v_sa != expected_evaluator_sa:
        errors.append(f"Verdict expected_evaluator_sa '{v_sa}' != CI evaluator SA '{expected_evaluator_sa}'.")
    gates_exec = verdict.get("gates_executed") or []
    if not any(str(g).startswith("l2:") for g in gates_exec):
        errors.append("Generic live-gcp-verified requires at least one 'l2:*' gate in gates_executed.")
    app_name = str(verdict.get("ephemeral_app_name") or "")
    if not app_name:
        errors.append("Generic live-gcp-verified requires non-empty ephemeral_app_name (Cloud Run v2 service path).")
        return errors
    pr_tag = f"PR-{verdict['pr_number']}"
    sha7 = str(verdict["commit_sha"])[:7]
    errors.extend(
        verify_cloud_run_service(
            app_name,
            pr_tag,
            sha7,
            sandbox_project,
            sandbox_project_number,
            access_token,
            fetch_fn,
            require_factory_ci_label=True,
        )
    )
    return errors
