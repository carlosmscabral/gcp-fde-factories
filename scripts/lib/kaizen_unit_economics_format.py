"""Formatting, validation, and safe Verdict projection helpers for PR Unit Economics (ADR-023).

Converts build_unit_economics() work-item records into:
- Non-blocking optional Verdict fields validated independently before merging (C1/M4/M5)
- Markdown-escaped PR Unit Economics tables carrying <!-- scion-factory --> (H6/INV-19)
- Phase 2 qualification quality_metrics payloads (schemas/qualification-run.schema.json)
"""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any

from scripts.lib.kaizen_pricing import PRICING_BASIS, opt_nonneg_int

_WORK_ITEM_RE = re.compile(r"^(?:issue|pr)-[1-9]\d{0,9}$|^wave-\d{1,4}-[a-z0-9]{1,16}$")
_ALLOWED_STATUSES = frozenset({"measured", "partial", "calls_only", "unmeasured", "stale"})
_MD_UNSAFE_RE = re.compile(r"[`|<>[\]@\r\n\\]")
_SUMMARY_REQUIRED_KEYS = (
    "work_item", "measurement_status", "pricing_basis", "total_tokens",
    "build_tokens", "review_tokens", "rework_tokens", "eval_deploy_tokens",
    "model_calls", "error_calls", "review_rounds", "estimated_cost_usd",
)


def _escape_md_inline(raw: Any, max_len: int = 64) -> str:
    """Strips Markdown control, HTML, and @mention metacharacters from untrusted label text (H6)."""
    cleaned = " ".join(str(raw or "").split())[:max_len]
    return _MD_UNSAFE_RE.sub("", cleaned)


def select_work_item(
    unit_economics: dict[str, Any] | None,
    *,
    work_item: str = "",
    issue_number: int | None = None,
    pr_number: int | None = None,
) -> dict[str, Any] | None:
    """Finds one attributed work-item entry by canonical work_item, issue_number, or pr_number."""
    rows = (unit_economics or {}).get("by_work_item")
    if not isinstance(rows, list):
        return None
    target_wi = work_item.strip().lower()
    if target_wi:
        return next((r for r in rows if isinstance(r, dict) and str(r.get("work_item") or "").lower() == target_wi), None)
    if issue_number is not None:
        return next((r for r in rows if isinstance(r, dict) and r.get("issue_number") == issue_number), None)
    if pr_number is not None:
        return next((r for r in rows if isinstance(r, dict) and pr_number in (r.get("pr_numbers") or [])), None)
    return None


def to_verdict_tokenomics_summary(item: dict[str, Any]) -> dict[str, Any]:
    """Extracts the compact informational tokenomics_summary object for schemas/verdict.schema.json."""
    return {
        "work_item": str(item["work_item"]).lower(),
        "measurement_status": str(item["measurement_status"]),
        "pricing_basis": PRICING_BASIS,
        "total_tokens": item.get("total_tokens"),
        "build_tokens": item.get("build_tokens"),
        "review_tokens": item.get("review_tokens"),
        "rework_tokens": item.get("rework_tokens"),
        "eval_deploy_tokens": item.get("eval_deploy_tokens"),
        "model_calls": int(item.get("model_calls", 0)),
        "error_calls": int(item.get("error_calls", 0)),
        "review_rounds": item.get("review_rounds"),
        "estimated_cost_usd": item.get("estimated_cost_usd"),
    }


def _validate_summary_struct(data: Any) -> list[str]:
    """Performs deterministic sub-schema checks on tokenomics_summary even when verdict.schema.json is absent."""
    if not isinstance(data, dict):
        return ["tokenomics_summary must be a JSON object."]
    errs: list[str] = []
    extra = sorted(set(data) - set(_SUMMARY_REQUIRED_KEYS))
    if extra:
        errs.append(f"tokenomics_summary has unexpected keys: {extra}.")
    for key in _SUMMARY_REQUIRED_KEYS:
        if key not in data:
            errs.append(f"tokenomics_summary missing required key '{key}'.")
    wi = str(data.get("work_item") or "")
    if not _WORK_ITEM_RE.fullmatch(wi):
        errs.append(f"tokenomics_summary.work_item '{wi}' fails canonical pattern.")
    if str(data.get("measurement_status") or "") not in _ALLOWED_STATUSES:
        errs.append(f"tokenomics_summary.measurement_status '{data.get('measurement_status')}' is invalid.")
    if data.get("pricing_basis") != PRICING_BASIS:
        errs.append(f"tokenomics_summary.pricing_basis must equal '{PRICING_BASIS}'.")
    for k in ("total_tokens", "build_tokens", "review_tokens", "rework_tokens", "eval_deploy_tokens", "review_rounds"):
        v = data.get(k)
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
            errs.append(f"tokenomics_summary.{k} must be a non-negative integer or null.")
    for k in ("model_calls", "error_calls"):
        v = data.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            errs.append(f"tokenomics_summary.{k} must be a non-negative integer.")
    usd = data.get("estimated_cost_usd")
    if usd is not None and (not isinstance(usd, (int, float)) or isinstance(usd, bool) or usd < 0):
        errs.append("tokenomics_summary.estimated_cost_usd must be a non-negative number or null.")
    return errs


def sanitize_verdict_optional_fields(
    issue_number: int | None,
    tokenomics_summary_path: pathlib.Path | None,
    *,
    pr_number: int | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Validates optional Verdict telemetry fields independently so invalid telemetry never blocks a Verdict (C1/M4)."""
    fields: dict[str, Any] = {}
    warnings: list[str] = []

    valid_issue: int | None = None
    if issue_number is not None:
        if isinstance(issue_number, int) and not isinstance(issue_number, bool) and issue_number >= 1:
            valid_issue = issue_number
            fields["issue_number"] = valid_issue
        else:
            warnings.append(f"Ignored invalid --issue-number '{issue_number}' (must be >= 1).")

    if tokenomics_summary_path is not None:
        if not tokenomics_summary_path.is_file():
            warnings.append(f"Ignored missing --tokenomics-summary-json '{tokenomics_summary_path}'.")
            return fields, warnings
        try:
            raw = json.loads(tokenomics_summary_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            warnings.append(f"Ignored unreadable --tokenomics-summary-json '{tokenomics_summary_path}': {exc}")
            return fields, warnings
        struct_errs = _validate_summary_struct(raw)
        if struct_errs:
            warnings.append(f"Ignored invalid tokenomics_summary: {' '.join(struct_errs[:3])}")
            return fields, warnings
        wi = str(raw["work_item"])
        if valid_issue is not None and wi.startswith("issue-") and wi != f"issue-{valid_issue}":
            warnings.append(f"Ignored tokenomics_summary: work_item '{wi}' mismatches --issue-number {valid_issue}.")
            return fields, warnings
        if pr_number is not None and wi.startswith("pr-") and wi != f"pr-{pr_number}":
            warnings.append(f"Ignored tokenomics_summary: work_item '{wi}' mismatches --pr-number {pr_number}.")
            return fields, warnings
        fields["tokenomics_summary"] = raw

    return fields, warnings


def validate_unit_economics_payload(ue: Any, schema_path: pathlib.Path | None) -> list[str]:
    """Validates a loaded unit_economics object against kaizen-snapshot.schema.json sub-schema (M7)."""
    if not isinstance(ue, dict):
        return ["unit_economics payload must be a JSON object."]
    if schema_path and schema_path.is_file():
        import jsonschema

        full_schema = json.loads(schema_path.read_text(encoding="utf-8"))
        ue_sub = (full_schema.get("properties") or {}).get("unit_economics")
        if isinstance(ue_sub, dict):
            sub_schema = {"$schema": full_schema.get("$schema", "https://json-schema.org/draft/2020-12/schema"), **ue_sub}
            validator = jsonschema.Draft202012Validator(sub_schema, format_checker=jsonschema.FormatChecker())
            return [
                f"{schema_path.name} [unit_economics.{'.'.join(str(p) for p in e.path) or '<root>'}]: {e.message}"
                for e in sorted(validator.iter_errors(ue), key=lambda err: list(err.path))
            ]
    return [] if isinstance(ue.get("by_work_item"), list) else ["unit_economics missing by_work_item list."]


def _fmt_tokens(value: Any) -> str:
    """Formats nullable token counts without ever fabricating zero for unknown buckets."""
    parsed = opt_nonneg_int(value)
    return "—" if parsed is None else f"{parsed:,}"


def _fmt_usd(value: Any) -> str:
    """Formats nullable USD list-price estimates without fabricating $0.0000 for unknown rows."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return "—"
    return f"${float(value):.4f}"


def render_pr_unit_economics_markdown(item: dict[str, Any], *, pricing_effective_date: str = "") -> str:
    """Renders a Markdown-safe PR Unit Economics table carrying <!-- scion-factory --> (H6/INV-19)."""
    safe_wi = _escape_md_inline(item.get("work_item"), 64) or "unknown"
    raw_status = str(item.get("measurement_status") or "").strip().lower()
    safe_status = raw_status if raw_status in _ALLOWED_STATUSES else "unmeasured"
    safe_date = _escape_md_inline(pricing_effective_date, 16)
    pr_ints = [n for n in (item.get("pr_numbers") or []) if isinstance(n, int) and not isinstance(n, bool) and n >= 1]
    prs = ", ".join(f"#{n}" for n in pr_ints) or "—"
    pc = item.get("phase_calls") if isinstance(item.get("phase_calls"), dict) else {}
    rounds = opt_nonneg_int(item.get("review_rounds"))
    rounds_str = str(rounds) if rounds is not None else "—"
    card_note = f" (rate card `{safe_date}`)" if safe_date else ""
    lines = [
        "<!-- scion-factory -->",
        f"### Unit Economics — `{safe_wi}` (PR: {prs})",
        "",
        (
            f"- **Measurement Status:** `{safe_status}` · "
            f"**Review Rounds:** `{rounds_str}` · "
            f"**Estimated Cost (Public List):** {_fmt_usd(item.get('estimated_cost_usd'))}"
        ),
        "",
        "| Phase | Tokens | Model Calls |",
        "| :--- | ---: | ---: |",
        f"| Build | {_fmt_tokens(item.get('build_tokens'))} | {opt_nonneg_int(pc.get('build')) or 0} |",
        f"| Review | {_fmt_tokens(item.get('review_tokens'))} | {opt_nonneg_int(pc.get('review')) or 0} |",
        f"| Rework | {_fmt_tokens(item.get('rework_tokens'))} | {opt_nonneg_int(pc.get('rework')) or 0} |",
        f"| Eval / Deploy | {_fmt_tokens(item.get('eval_deploy_tokens'))} | {opt_nonneg_int(pc.get('eval_deploy')) or 0} |",
        f"| **Total** | **{_fmt_tokens(item.get('total_tokens'))}** | **{opt_nonneg_int(item.get('model_calls')) or 0}** |",
        "",
        (
            f"> *Pricing basis: `{PRICING_BASIS}`{card_note}. "
            "Public Google Cloud Vertex AI list-price estimate only — not a Cloud Billing invoice.*"
        ),
    ]
    return "\n".join(lines) + "\n"


def extract_benchmark_quality_metrics(
    unit_economics: dict[str, Any] | None,
    work_item: str,
    *,
    task_id: str,
    pass_at_1: bool,
    first_pass_verdict_rate_pct: float,
    verdict_level: str,
    wall_clock_min: float | None = None,
) -> dict[str, Any]:
    """Builds a schemas/qualification-run.schema.json quality_metrics entry from a work-item rollup."""
    matched = select_work_item(unit_economics, work_item=work_item)
    rounds = opt_nonneg_int(matched.get("review_rounds")) if matched else None
    out: dict[str, Any] = {
        "task_id": task_id,
        "pass_at_1": bool(pass_at_1),
        "first_pass_verdict_rate_pct": float(first_pass_verdict_rate_pct),
        "review_rounds": rounds if rounds is not None else 0,
        "verdict_level": verdict_level,
    }
    if wall_clock_min is not None:
        out["wall_clock_min"] = round(float(wall_clock_min), 2)
    if matched and (tok := opt_nonneg_int(matched.get("total_tokens"))) is not None:
        out["tokens_total"] = tok
    if matched and isinstance(matched.get("estimated_cost_usd"), (int, float)) and not isinstance(matched.get("estimated_cost_usd"), bool):
        out["cost_usd"] = round(float(matched["estimated_cost_usd"]), 6)
    return out
