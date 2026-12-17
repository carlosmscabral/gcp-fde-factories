"""Anti-forgery Verdict verification engine and live Sandbox API provenance verifiers (Contract 5).

Verifies JSON Schema conformance, pack match, commit SHA, evals/ tree SHA-256 integrity,
authorized not-verifiable surfaces, and live Sandbox API readback (CES evaluationRuns,
Vertex AI ReasoningEngine, Cloud Run v2 services, and Discovery Engine Gemini Enterprise agents)
under the read-only Sandbox Evaluator SA.
"""
from __future__ import annotations

import json
import pathlib
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from scripts.lib.io_utils import load_json, sha256_tree
from scripts.lib.schema_validator import validate_against_schema

FetchFn = Callable[[str, str, str], tuple[int, dict[str, Any]]]
LOCATION_RE = re.compile(r"/locations/([a-z0-9-]+)(?:/|$)")
SAFE_RESOURCE_RE = re.compile(r"^projects/[A-Za-z0-9._-]+/locations/[a-z0-9-]+/[A-Za-z0-9._/-]+\Z")
AR_IMAGE_RE = re.compile(r"^[a-z0-9-]+-docker\.pkg\.dev/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/.+\Z")
_PRINCIPAL_PREFIX_RE = re.compile(r"^(?:serviceAccount|user):", re.IGNORECASE)


def default_sandbox_get(url: str, access_token: str, quota_project: str) -> tuple[int, dict[str, Any]]:
    """Executes an authenticated REST GET against CES, Vertex AI, Cloud Run, or Discovery Engine."""
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "x-goog-user-project": quota_project,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError, OSError) as exc:
        code = exc.code if isinstance(exc, urllib.error.HTTPError) else 0
        return code, {"error": str(exc)}


def extract_project(resource_name: str) -> str:
    """Extracts the GCP project segment from a projects/<project>/... resource path."""
    parts = resource_name.split("/")
    if len(parts) >= 2 and parts[0] == "projects":
        return parts[1]
    return ""


def extract_location(resource_name: str) -> str:
    """Extracts the GCP location segment safely without raising IndexError on malformed paths."""
    match = LOCATION_RE.search(resource_name)
    return match.group(1) if match else ""


def is_safe_resource_path(resource_name: str) -> bool:
    """Validates that a GCP resource path contains no traversal, newline, query, or host-injection chars."""
    if not resource_name or ".." in resource_name:
        return False
    return bool(SAFE_RESOURCE_RE.fullmatch(resource_name))


def matches_pr_tag(display_name: str, pr_number: int) -> bool:
    """Matches exact PR-<number> token boundaries so PR-1 never matches PR-12 (ADV-L2)."""
    return bool(re.search(rf"\bPR-{int(pr_number)}(?!\d)", display_name or ""))


def ces_progress_errors(run_id: str, progress: dict[str, Any]) -> list[str]:
    """Returns fail-closed errors for one CES evaluationRun progress block (Q04-A-F1).

    The live CES v1beta API reports crashed cases under errorCount and omits zero-valued counters.
    Checking errorCount and passedCount ensures a 0-pass COMPLETED run never passes verification.
    """
    total = int(progress.get("totalCount", 0) or 0)
    failed = int(progress.get("failedCount", 0) or 0)
    errored = int(progress.get("errorCount", 0) or 0)
    errors: list[str] = []
    if failed > 0:
        errors.append(f"evaluationRun '{run_id}' recorded {failed} failed case(s).")
    if errored > 0:
        errors.append(f"evaluationRun '{run_id}' recorded {errored} errored case(s).")
    if "passedCount" in progress and int(progress.get("passedCount") or 0) < total:
        errors.append(f"evaluationRun '{run_id}' passed {int(progress.get('passedCount') or 0)} of {total} case(s).")
    return errors


def project_matches(actual_project: str, sandbox_project: str, sandbox_project_number: str = "") -> bool:
    """Checks whether actual_project matches sandbox_project ID or explicit numeric project number."""
    num = sandbox_project_number.strip()
    valid_num = num if num.isdigit() else ""
    allowed = {p for p in (sandbox_project.strip(), valid_num) if p}
    return bool(actual_project and actual_project in allowed)


_project_matches = project_matches


def resource_name_matches(
    returned_name: str,
    expected_name: str,
    sandbox_project: str,
    sandbox_project_number: str = "",
) -> bool:
    """Verifies an API resource name matches expected_name across project ID and numeric forms."""
    if not returned_name:
        return False
    if returned_name == expected_name:
        return True
    ret_parts = returned_name.split("/", 2)
    exp_parts = expected_name.split("/", 2)
    if len(ret_parts) == 3 and len(exp_parts) == 3 and ret_parts[0] == "projects" and exp_parts[0] == "projects":
        return ret_parts[2] == exp_parts[2] and project_matches(ret_parts[1], sandbox_project, sandbox_project_number)
    return False


def verify_cloud_run_service(
    app_name: str,
    pr_tag: str,
    expected_commit: str,
    sandbox_project: str,
    sandbox_project_number: str,
    access_token: str,
    fetch_fn: FetchFn,
    require_factory_ci_label: bool = True,
) -> list[str]:
    """Verifies Cloud Run v2 service readiness, full-SHA PR/commit labels, revision parity, and AR provenance (ADV-H2, M1)."""
    errors: list[str] = []
    if not is_safe_resource_path(app_name) or "/services/" not in app_name:
        return [f"Malformed Cloud Run service resource path: '{app_name}'."]
    if not project_matches(extract_project(app_name), sandbox_project, sandbox_project_number):
        return [f"Cloud Run service project '{extract_project(app_name)}' != sandbox_project '{sandbox_project}'."]
    url = f"https://run.googleapis.com/v2/{app_name}"
    status, body = fetch_fn(url, access_token, sandbox_project)
    if status != 200 or not resource_name_matches(
        str(body.get("name") or ""), app_name, sandbox_project, sandbox_project_number
    ):
        return [f"Cloud Run GET {url} failed verification (HTTP {status})."]

    labels = body.get("labels") if isinstance(body.get("labels"), dict) else {}
    if require_factory_ci_label and str(labels.get("factory_ci") or "").lower() != "true":
        errors.append("Cloud Run service is missing required 'factory_ci=true' label.")
    pr_label = str(labels.get("pr") or "").lower()
    commit_label = str(labels.get("commit") or "").lower()
    expected_pr_label = pr_tag.lower()
    expected_sha = expected_commit.strip().lower()
    if pr_label != expected_pr_label or commit_label != expected_sha:
        errors.append(
            f"Cloud Run service labels (pr='{pr_label}', commit='{commit_label}') are not bound to {expected_pr_label} and commit {expected_sha}."
        )

    term = body.get("terminalCondition") if isinstance(body.get("terminalCondition"), dict) else {}
    if str(term.get("state") or "").upper() != "CONDITION_SUCCEEDED":
        errors.append(
            f"Cloud Run service terminalCondition.state is '{term.get('state') or 'missing'}' (expected CONDITION_SUCCEEDED)."
        )
    ready_rev = str(body.get("latestReadyRevision") or "").strip()
    created_rev = str(body.get("latestCreatedRevision") or "").strip()
    if not ready_rev:
        errors.append("Cloud Run service is missing latestReadyRevision.")
    elif created_rev and ready_rev != created_rev:
        errors.append(f"Cloud Run latestReadyRevision '{ready_rev}' != latestCreatedRevision '{created_rev}'.")

    svc_uri = str(body.get("uri") or "").strip()
    if not svc_uri.startswith("https://"):
        errors.append(f"Cloud Run service uri '{svc_uri}' must be an HTTPS endpoint.")

    tpl = body.get("template") if isinstance(body.get("template"), dict) else {}
    containers = tpl.get("containers") if isinstance(tpl.get("containers"), list) else []
    image = str(containers[0].get("image") or "").strip() if containers and isinstance(containers[0], dict) else ""
    if not image or not AR_IMAGE_RE.fullmatch(image):
        errors.append(
            f"Cloud Run container image '{image or 'missing'}' must come from Google Artifact Registry (*-docker.pkg.dev/...)."
        )
    return errors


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
    commit_sha = str(verdict["commit_sha"]).strip().lower()
    app_url = f"https://ces.googleapis.com/v1beta/{app_name}"
    app_status, app_body = fetch_fn(app_url, access_token, sandbox_project)
    if app_status != 200 or not isinstance(app_body, dict):
        errors.append(f"CES app GET {app_url} failed provenance check (HTTP {app_status}).")
    else:
        if not resource_name_matches(str(app_body.get("name") or ""), app_name, sandbox_project, sandbox_project_number):
            errors.append(f"CES app GET {app_url} returned mismatched name '{app_body.get('name') or ''}'.")
        disp = str(app_body.get("displayName") or "").strip()
        if not disp or not matches_pr_tag(disp, pr_num) or commit_sha not in disp.lower():
            errors.append(f"CES app displayName '{disp}' is not bound to {pr_tag} and commit {commit_sha}.")

    ok, all_runs, err = _list_ces_runs_paginated(
        f"https://ces.googleapis.com/v1beta/{app_name}/evaluationRuns",
        access_token,
        sandbox_project,
        fetch_fn,
    )
    if not ok:
        errors.append(err)
        return errors

    runs_by_name = {str(r.get("name") or ""): r for r in all_runs if isinstance(r, dict) and r.get("name")}
    claimed_ids = {str(rid) for rid in verdict["evaluation_run_ids"] if str(rid)}
    actual_ids = set(runs_by_name.keys())
    # Require every CES evaluationRun under the app to be accounted for and pass so agents cannot cherry-pick runs (H4).
    unclaimed = sorted(actual_ids - claimed_ids)
    if unclaimed:
        errors.append(
            f"CES app '{app_name}' contains {len(unclaimed)} unclaimed evaluationRun(s) omitted from Verdict: {unclaimed[:5]}."
        )
    missing = sorted(claimed_ids - actual_ids)
    for run_id in missing:
        errors.append(f"Claimed evaluationRun '{run_id}' does not exist in CES Sandbox.")
    if not actual_ids and not missing:
        errors.append(f"CES app '{app_name}' recorded 0 evaluationRuns in Sandbox.")

    for run_id, run in sorted(runs_by_name.items()):
        state = str(run.get("state") or "").strip().upper()
        if state not in ("SUCCEEDED", "COMPLETED"):
            errors.append(f"evaluationRun '{run_id}' ended in state '{state or 'MISSING'}' (expected SUCCEEDED or COMPLETED).")
        prog = run.get("progress") or {}
        if int(prog.get("totalCount", 0) or 0) <= 0:
            errors.append(f"evaluationRun '{run_id}' executed 0 test cases.")
        errors.extend(ces_progress_errors(str(run_id), prog))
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
    commit_sha = str(verdict["commit_sha"]).strip().lower()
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
                    commit_sha,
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
                    if not matches_pr_tag(disp, pr_num) or commit_sha not in disp.lower():
                        errors.append(f"ReasoningEngine displayName '{disp}' is not bound to {pr_tag} and commit {commit_sha}.")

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
                    if "[CI]" not in disp or not matches_pr_tag(disp, pr_num) or commit_sha not in disp.lower():
                        errors.append(
                            f"Gemini Enterprise agent displayName '{disp}' is not bound to [CI], {pr_tag}, and commit {commit_sha}."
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
    commit_sha = str(verdict["commit_sha"]).strip().lower()
    errors.extend(
        verify_cloud_run_service(
            app_name,
            pr_tag,
            commit_sha,
            sandbox_project,
            sandbox_project_number,
            access_token,
            fetch_fn,
            require_factory_ci_label=True,
        )
    )
    return errors


def verify_verdict(
    verdict_path: pathlib.Path,
    schema_path: pathlib.Path,
    expected_commit: str,
    evals_dir: pathlib.Path,
    sandbox_project: str = "",
    expected_evaluator_sa: str = "",
    access_token: str = "",
    fetch_fn: FetchFn = default_sandbox_get,
    expected_pack: str = "",
    expected_pr_number: int | None = None,
    allowed_surfaces: set[str] | None = None,
    require_live: bool = False,
    sandbox_project_number: str = "",
) -> list[str]:
    """Verifies a Verdict file against schema, local git/evals integrity, policy, and live Sandbox APIs."""
    verdict = load_json(verdict_path)
    errors = validate_against_schema(verdict, schema_path)
    if errors:
        return errors

    verdict_pack = str(verdict.get("pack") or "gecx")
    if expected_pack and verdict_pack != expected_pack:
        errors.append(f"Verdict pack '{verdict_pack}' != expected pack '{expected_pack}'.")
    if expected_pr_number is not None and int(verdict["pr_number"]) != expected_pr_number:
        errors.append(f"Verdict pr_number {verdict['pr_number']} != expected PR #{expected_pr_number}.")
    if verdict["commit_sha"] != expected_commit:
        errors.append(f"Commit SHA mismatch: verdict has {verdict['commit_sha']}, PR head is {expected_commit}.")

    actual_evals_hash = sha256_tree(evals_dir)
    if verdict["evals_tree_sha256"] != actual_evals_hash:
        errors.append(
            f"evals/ tree SHA-256 mismatch: verdict has {verdict['evals_tree_sha256']}, repo has {actual_evals_hash}."
        )

    level = verdict["verdict"]
    if level in ("verifier-failed", "verifier-blocked"):
        errors.append(f"Verdict '{level}' blocks PR merge.")
        return errors

    if require_live and level != "live-gcp-verified":
        errors.append(f"CI requires 'live-gcp-verified', but verdict downgraded to '{level}'.")
        return errors

    if level == "not-verifiable-in-sandbox" and allowed_surfaces is not None:
        invalid = [s for s in verdict.get("not_verifiable_surfaces", []) if s not in allowed_surfaces]
        if invalid:
            errors.append(f"Unauthorized not_verifiable_surfaces: {invalid}. Allowed: {sorted(allowed_surfaces)}.")

    if level == "unit-test-verified" and not (verdict.get("gates_executed") or []):
        errors.append("unit-test-verified requires at least one executed test gate in gates_executed.")

    if level == "live-gcp-verified":
        if not access_token or not sandbox_project:
            errors.append("live-gcp-verified requires live Sandbox API verification with access_token and sandbox_project.")
            return errors
        if verdict_pack == "gecx":
            errors.extend(
                verify_ces_runs(
                    verdict,
                    sandbox_project,
                    expected_evaluator_sa,
                    access_token,
                    fetch_fn,
                    sandbox_project_number=sandbox_project_number,
                )
            )
        elif verdict_pack == "adk":
            errors.extend(
                verify_adk_live(
                    verdict,
                    sandbox_project,
                    expected_evaluator_sa,
                    access_token,
                    fetch_fn,
                    sandbox_project_number=sandbox_project_number,
                )
            )
        elif verdict_pack == "generic":
            errors.extend(
                verify_generic_live(
                    verdict,
                    sandbox_project,
                    expected_evaluator_sa,
                    access_token,
                    fetch_fn,
                    sandbox_project_number=sandbox_project_number,
                )
            )
        else:
            errors.append(f"Unsupported pack '{verdict_pack}' for live verification.")

    return errors


__all__ = [
    "FetchFn",
    "_project_matches",
    "ces_progress_errors",
    "default_sandbox_get",
    "extract_location",
    "extract_project",
    "is_safe_resource_path",
    "matches_pr_tag",
    "project_matches",
    "resource_name_matches",
    "verify_adk_live",
    "verify_ces_runs",
    "verify_cloud_run_service",
    "verify_generic_live",
    "verify_verdict",
]
