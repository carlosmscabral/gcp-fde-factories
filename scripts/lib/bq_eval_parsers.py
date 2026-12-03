"""Zero-PII parsers for JUnit XML, pytest-json, ADK eval, and CES evaluationRuns reports (ADR-024).

Enforces pre-read size limits (L5), blocks XML DOCTYPE/ENTITY payloads, hashes parametrized
test brackets before truncation (H4/M3), tracks `run_attempt` (M3), and maps error types into
a closed Zero-PII failure_category enum.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
from typing import Any
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from scripts.lib.bq_pii import sanitize_test_identifier, strict_bool, strict_opt_int
from scripts.lib.bq_schema import TABLE_EVAL_CASES, VALID_FAILURE_CATEGORIES, sanitize_bq_row

MAX_REPORT_BYTES = 20 * 1024 * 1024
_XML_DANGEROUS_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.I)


def normalize_utc_timestamp(
    raw: Any,
    fallback: str | None = None,
    *,
    date_tz: str = "UTC",
    strict: bool = True,
) -> str:
    """Normalizes an ISO-8601 timestamp or date string to RFC3339 UTC, rejecting malformed non-empty values (L4)."""
    text = str(raw or "").strip()
    if not text:
        return fallback or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        parsed_date = dt.date.fromisoformat(text)
        local_dt = dt.datetime(parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=ZoneInfo(date_tz))
        return local_dt.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        utc_dt = parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed.astimezone(dt.timezone.utc)
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        if strict:
            raise ValueError(f"Unparsable timestamp value: {text!r}") from exc
        return fallback or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_bounded_text(path: pathlib.Path, label: str) -> str:
    """Checks file size before reading to prevent memory exhaustion on oversized reports (L5)."""
    size = path.stat().st_size
    if size > MAX_REPORT_BYTES:
        raise ValueError(f"{label} '{path}' ({size} bytes) exceeds {MAX_REPORT_BYTES} bytes limit.")
    return path.read_bytes().decode("utf-8")


def _resolve_run_attempt(run_attempt: int | None) -> int:
    """Resolves positive CI run attempt counter from argument or GITHUB_RUN_ATTEMPT env (M3)."""
    raw = run_attempt if run_attempt is not None else os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    val = strict_opt_int(raw, "run_attempt")
    return max(1, val if val is not None else 1)


def classify_failure_category(raw_hint: Any) -> str:
    """Maps raw error type names or statuses into the closed Zero-PII failure_category enum."""
    low = str(raw_hint or "").strip().lower()
    if not low:
        return "unknown_failure"
    if low in VALID_FAILURE_CATEGORIES:
        return low
    rules = (
        (("timeout", "deadline"), "timeout"),
        (("tool", "trajectory"), "tool_error"),
        (("permission", "403", "401", "auth", "iam"), "auth_or_iam"),
        (("schema", "validation", "json"), "schema_error"),
        (("threshold", "score", "metric", "eval"), "eval_threshold"),
        (("assert", "mismatch", "expect"), "assertion_error"),
        (("setup", "fixture", "import", "collect"), "setup_error"),
        (("http", "network", "connection", "503", "429"), "infra_error"),
        (("error", "exception"), "runtime_error"),
    )
    for needles, category in rules:
        if any(n in low for n in needles):
            return category
    return "unknown_failure"


def parse_junit_xml(
    xml_path: pathlib.Path,
    *,
    repo_slug: str,
    pack: str,
    pr_number: int,
    commit_sha: str,
    evals_tree_sha256: str | None = None,
    gate_layer: str = "L1",
    test_kind: str = "unit",
    run_attempt: int | None = None,
    executed_at_utc: str | None = None,
) -> list[dict[str, Any]]:
    """Parses JUnit XML safely (blocking DOCTYPE/ENTITY) into Zero-PII `eval_and_test_cases` rows."""
    xml_text = _read_bounded_text(xml_path, "JUnit XML")
    if _XML_DANGEROUS_RE.search(xml_text):
        raise ValueError(f"JUnit XML '{xml_path}' rejected because DOCTYPE/ENTITY declarations are forbidden.")
    root = ET.fromstring(xml_text)
    suites = [root] if root.tag == "testsuite" else list(root.findall(".//testsuite"))
    ts, attempt = normalize_utc_timestamp(executed_at_utc), _resolve_run_attempt(run_attempt)
    rows: list[dict[str, Any]] = []
    for suite in suites:
        suite_name = sanitize_test_identifier(suite.attrib.get("name"), xml_path.stem)
        for tc in suite.findall("testcase"):
            cls, name = tc.attrib.get("classname", "").strip(), tc.attrib.get("name", "").strip() or "unnamed_case"
            case_id = sanitize_test_identifier(f"{cls}::{name}" if cls else name, "unnamed_case")
            skipped_el, fail_el, err_el = tc.find("skipped"), tc.find("failure"), tc.find("error")
            skipped = skipped_el is not None
            passed = (fail_el is None) and (err_el is None) and (not skipped)
            dur_ms: int | None = None
            if tc.attrib.get("time") is not None:
                try:
                    dur_ms = max(0, int(round(float(tc.attrib["time"]) * 1000)))
                except ValueError:
                    dur_ms = None
            fail_cat = None
            if fail_el is not None:
                fail_cat = classify_failure_category(fail_el.attrib.get("type") or "assertion_error")
            elif err_el is not None:
                fail_cat = classify_failure_category(err_el.attrib.get("type") or "runtime_error")
            rows.append(sanitize_bq_row(TABLE_EVAL_CASES, {
                "executed_at_utc": ts, "repo_slug": repo_slug, "pack": pack,
                "pr_number": pr_number, "commit_sha": commit_sha.lower(),
                "evals_tree_sha256": evals_tree_sha256.lower() if evals_tree_sha256 else None,
                "gate_layer": gate_layer, "test_kind": test_kind, "suite_name": suite_name,
                "case_id": case_id, "run_attempt": attempt, "passed": passed, "skipped": skipped,
                "duration_ms": dur_ms, "judge_score": None, "model_id": None, "failure_category": fail_cat,
            }))
    return rows


def parse_eval_report(
    report_path: pathlib.Path,
    *,
    repo_slug: str,
    pack: str,
    pr_number: int,
    commit_sha: str,
    evals_tree_sha256: str | None = None,
    gate_layer: str = "L2",
    run_attempt: int | None = None,
    executed_at_utc: str | None = None,
) -> list[dict[str, Any]]:
    """Normalizes pytest-json, ADK eval, CES evaluationRuns, or canonical JSON reports into Zero-PII rows."""
    data = json.loads(_read_bounded_text(report_path, "Eval report"))
    ts, attempt = normalize_utc_timestamp(executed_at_utc), _resolve_run_attempt(run_attempt)
    default_suite = sanitize_test_identifier(report_path.stem, "eval_suite")
    entries: list[tuple[str, str, str, bool, bool, int | None, float | None, str | None, str | None]] = []

    if isinstance(data, dict) and isinstance(data.get("tests"), list):
        for t in data["tests"]:
            if not isinstance(t, dict):
                continue
            outcome = str(t.get("outcome") or "").lower()
            passed, skipped = outcome == "passed", outcome == "skipped"
            dur = (t.get("call") or {}).get("duration") if isinstance(t.get("call"), dict) else t.get("duration")
            dur_ms = max(0, int(round(float(dur) * 1000))) if isinstance(dur, (int, float)) else None
            entries.append(("unit", default_suite, sanitize_test_identifier(t.get("nodeid"), "test"), passed, skipped, dur_ms, None, None, None if (passed or skipped) else classify_failure_category(outcome)))
    elif isinstance(data, dict) and isinstance(data.get("eval_cases"), list):
        suite = sanitize_test_identifier(data.get("eval_set_id") or data.get("suite_name"), default_suite)
        model_id = str(data.get("model_id") or "").strip()[:80] or None
        for c in data["eval_cases"]:
            if not isinstance(c, dict):
                continue
            status = str(c.get("status") or c.get("final_eval_status") or "").upper()
            passed = strict_bool(c["passed"], "passed") if "passed" in c else status in ("PASSED", "PASS", "1")
            skipped = strict_bool(c.get("skipped"), "skipped", default=False) or status == "SKIPPED"
            score = float(c["score"]) if isinstance(c.get("score"), (int, float)) else (float(c["judge_score"]) if isinstance(c.get("judge_score"), (int, float)) else None)
            dur_ms = strict_opt_int(c.get("duration_ms"), "duration_ms")
            c_model = str(c.get("model_id") or "").strip()[:80] or model_id
            entries.append(("adk_eval", suite, sanitize_test_identifier(c.get("eval_id") or c.get("case_id"), "case"), passed, skipped, dur_ms, score, c_model, None if (passed or skipped) else classify_failure_category(c.get("failure_category") or "eval_threshold")))
    elif isinstance(data, dict) and isinstance(data.get("evaluationResults"), list):
        suite = sanitize_test_identifier(data.get("displayName") or data.get("name"), default_suite)
        for r in data["evaluationResults"]:
            if not isinstance(r, dict):
                continue
            status = str(r.get("evaluationStatus") or "").upper()
            passed, skipped = status == "PASS", status == "SKIPPED"
            kind = "golden" if str(r.get("evaluationType") or "").upper() == "GOLDEN" else "ces_eval"
            score = float(r["score"]) if isinstance(r.get("score"), (int, float)) else None
            dur_ms = strict_opt_int(r.get("durationMs"), "duration_ms")
            entries.append((kind, suite, sanitize_test_identifier(r.get("evaluationId") or r.get("name"), "ces_case"), passed, skipped, dur_ms, score, str(r.get("modelId") or "").strip()[:80] or None, None if (passed or skipped) else classify_failure_category(r.get("errorCategory") or "eval_threshold")))
    elif isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            passed = strict_bool(item.get("passed"), "passed", default=False)
            skipped = strict_bool(item.get("skipped"), "skipped", default=False)
            score = float(item["judge_score"]) if isinstance(item.get("judge_score"), (int, float)) else None
            dur_ms = strict_opt_int(item.get("duration_ms"), "duration_ms")
            entries.append((str(item.get("test_kind") or "smoke"), sanitize_test_identifier(item.get("suite_name"), default_suite), sanitize_test_identifier(item.get("case_id"), "case"), passed, skipped, dur_ms, score, str(item.get("model_id") or "").strip()[:80] or None, None if (passed or skipped) else classify_failure_category(item.get("failure_category"))))
    else:
        raise ValueError(f"Unrecognized eval report structure in '{report_path}'.")

    return [
        sanitize_bq_row(TABLE_EVAL_CASES, {
            "executed_at_utc": ts, "repo_slug": repo_slug, "pack": pack,
            "pr_number": pr_number, "commit_sha": commit_sha.lower(),
            "evals_tree_sha256": evals_tree_sha256.lower() if evals_tree_sha256 else None,
            "gate_layer": gate_layer, "test_kind": kind, "suite_name": suite,
            "case_id": case_id, "run_attempt": attempt, "passed": passed, "skipped": skipped,
            "duration_ms": dur_ms, "judge_score": score, "model_id": model_id, "failure_category": fail_cat,
        })
        for kind, suite, case_id, passed, skipped, dur_ms, score, model_id, fail_cat in entries
    ]
