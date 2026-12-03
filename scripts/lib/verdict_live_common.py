"""Shared HTTP, resource-path validation, and Cloud Run v2 provenance helpers for Verdict verification.

Keeps verdict_live.py under the 250-line module budget while enforcing strict regex fullmatch
resource paths (ADV-L1), exact PR-tag word boundaries (ADV-L2), and Cloud Run v2 readiness,
revision parity, and Artifact Registry image provenance (ADV-H2, ADV-L3).
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any, Callable

FetchFn = Callable[[str, str, str], tuple[int, dict[str, Any]]]
LOCATION_RE = re.compile(r"/locations/([a-z0-9-]+)(?:/|$)")
SAFE_RESOURCE_RE = re.compile(r"^projects/[A-Za-z0-9._-]+/locations/[a-z0-9-]+/[A-Za-z0-9._/-]+\Z")
AR_IMAGE_RE = re.compile(r"^[a-z0-9-]+-docker\.pkg\.dev/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/.+\Z")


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

    Why: the live CES v1beta API reports a case that crashed as errorCount and omits zero-valued
    counters. A COMPLETED run with {"totalCount": 1, "errorCount": 1} has no failedCount, so a check
    on failedCount alone accepts a run that passed 0 cases.
    """
    total = int(progress.get("totalCount", 0) or 0)
    failed = int(progress.get("failedCount", 0) or 0)
    errored = int(progress.get("errorCount", 0) or 0)
    errors: list[str] = []
    if failed > 0:
        errors.append(f"evaluationRun '{run_id}' recorded {failed} failed case(s).")
    if errored > 0:
        errors.append(f"evaluationRun '{run_id}' recorded {errored} errored case(s).")
    # If the API reports passedCount, every executed case must have passed.
    if "passedCount" in progress and int(progress.get("passedCount") or 0) < total:
        errors.append(f"evaluationRun '{run_id}' passed {int(progress.get('passedCount') or 0)} of {total} case(s).")
    return errors


def project_matches(actual_project: str, sandbox_project: str, sandbox_project_number: str = "") -> bool:
    """Checks whether actual_project matches sandbox_project ID or explicit numeric project number."""
    num = sandbox_project_number.strip()
    valid_num = num if num.isdigit() else ""
    allowed = {p for p in (sandbox_project.strip(), valid_num) if p}
    return bool(actual_project and actual_project in allowed)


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
    sha7: str,
    sandbox_project: str,
    sandbox_project_number: str,
    access_token: str,
    fetch_fn: FetchFn,
    require_factory_ci_label: bool = True,
) -> list[str]:
    """Verifies Cloud Run v2 service readiness, PR/commit labels, revision parity, and AR image provenance (ADV-H2)."""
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
    if pr_label != expected_pr_label or commit_label != sha7.lower():
        errors.append(
            f"Cloud Run service labels (pr='{pr_label}', commit='{commit_label}') are not bound to {expected_pr_label} and commit {sha7}."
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
