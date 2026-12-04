"""Read-only zero-token Anthropic Claude readiness probe for `fde-factory doctor` (ADR-025).

Why: `cross-vendor` (Gemini writes, Claude on Vertex AI Model Garden reviews) is the
recommended factory profile, so operators need a deterministic pre-flight check before
provisioning a Hub. Sending an intentionally empty `rawPredict` payload (`max_tokens=0`,
`messages=[]`) crosses IAM, Organization Policies, and Model Garden enablement, then stops
at Anthropic's request validator (`HTTP 400 invalid_request_error`) at zero tokens and $0.
"""
from __future__ import annotations

from typing import Any

from scripts.lib.doctor_probes import HttpPostFn, default_http_post, make_check
from scripts.lib.model_family import claude_enablement_guidance, resolve_claude_review_model

_ZERO_TOKEN_PAYLOAD: dict[str, Any] = {
    "anthropic_version": "vertex-2023-10-16",
    "max_tokens": 0,
    "messages": [],
}


def _vertex_anthropic_url(project_id: str, region: str, model_id: str) -> str:
    """Returns the Vertex AI `rawPredict` URL for `global` or a regional endpoint."""
    loc = (region or "global").strip() or "global"
    host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
    return f"https://{host}/v1/projects/{project_id}/locations/{loc}/publishers/anthropic/models/{model_id}:rawPredict"


def _is_anthropic_validator_reply(body: dict[str, Any]) -> bool:
    """Returns True when the response came from Anthropic's serving validator (model enabled)."""
    if str(body.get("error_type") or "") == "invalid_request_error":
        return True
    if str(body.get("request_id") or "").startswith("req_vrtx_"):
        return True
    if body.get("type") != "error":
        return False
    inner = body.get("error")
    return isinstance(inner, dict) and str(inner.get("type") or "") == "invalid_request_error"


def _extract_error_message(body: dict[str, Any]) -> str:
    """Extracts a compact error summary from GCP or Anthropic JSON error envelopes."""
    err = body.get("error")
    if isinstance(err, dict):
        msg = str(err.get("message") or err.get("status") or "")
        return msg[:220]
    if isinstance(err, str):
        return err[:220]
    return str(body.get("status") or "")[:220]


def probe_vertex_claude_readiness(
    inference_project: str,
    token: str,
    *,
    claude_region: str = "global",
    required: bool = False,
    check_name: str = "claude_model_garden",
    model_id: str = "",
    http_post_fn: HttpPostFn = default_http_post,
) -> dict[str, Any]:
    """Probes Claude availability on Vertex AI Model Garden at zero token cost ($0).

    When `required` is True (`diversity_profile: cross-vendor`), missing opt-in or Org Policy
    denials report `fail` with explicit remediation steps and the 1P Gemini fallback. When
    `required` is False (proactive pre-hub check), they report `warn` so 1P customers stay unblocked.
    """
    proj = inference_project.strip()
    region = (claude_region or "global").strip() or "global"
    target_model = model_id.strip() or resolve_claude_review_model()
    guide = claude_enablement_guidance(proj, region=region)
    fail_status = "fail" if required else "warn"

    if not token:
        return make_check(
            check_name,
            "warn",
            f"Skipped live Vertex AI Claude probe on {proj} (no access token). Enable Claude at {guide['console_url']} for cross-vendor review, or use 1P Gemini cross-model.",
        )

    url = _vertex_anthropic_url(proj, region, target_model)
    headers = {"Authorization": f"Bearer {token}", "x-goog-user-project": proj}
    code, body = http_post_fn(url, headers, _ZERO_TOKEN_PAYLOAD)

    if code == 200 or (code == 400 and _is_anthropic_validator_reply(body)):
        return make_check(
            check_name,
            "pass",
            f"Anthropic Claude ({target_model}) is enabled and reachable on {proj} ({region}) at zero token cost (cross-vendor ready).",
        )

    reason = _extract_error_message(body)
    if code == 404:
        return make_check(
            check_name,
            fail_status,
            f"Anthropic Claude ({target_model}) is not enabled on {proj} ({region}) (HTTP 404: {reason}). "
            f"Enable it in Vertex AI Model Garden ({guide['console_url']}), verify Org Policies, and re-run doctor; "
            f"{guide['gemini_only_fallback']}",
        )

    if code in (400, 403):
        return make_check(
            check_name,
            fail_status,
            f"Anthropic Claude ({target_model}) was blocked on {proj} ({region}) (HTTP {code}: {reason}). "
            f"Check caller IAM (`aiplatform.endpoints.predict`) and Org Policies `constraints/vertexai.allowedModels` + "
            f"`constraints/vertexai.allowedPartnerModelFeatures`, then enable Claude at {guide['console_url']}. "
            f"{guide['gemini_only_fallback']}",
        )

    return make_check(
        check_name,
        "warn",
        f"Could not verify Anthropic Claude ({target_model}) on {proj} ({region}) (HTTP {code}: {reason}). "
        f"Enable Claude at {guide['console_url']} for cross-vendor review, or use 1P Gemini cross-model.",
    )
