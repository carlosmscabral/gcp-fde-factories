"""Unit, Zero-PII, MERGE idempotency, eval parser, impersonation, and shallow /opt/* tests for ADR-024."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
from typing import Any

import pytest

from scripts.lib.bq_hooks import export_kaizen_snapshot_to_bq, export_verdict_to_bq
from scripts.lib.bq_normalizers import (
    classify_failure_category,
    normalize_kaizen_proposal_rows,
    normalize_pr_verdict_row,
    normalize_unit_economics_rows,
    parse_eval_report,
    parse_junit_xml,
)
from scripts.lib.bq_pii import sanitize_test_identifier
from scripts.lib.bq_schema import (
    TABLE_EVAL_CASES,
    TABLE_KAIZEN_PROPOSALS,
    TABLE_PR_VERDICTS,
    TABLE_SCHEMAS,
    TABLE_UNIT_ECONOMICS,
    build_merge_sql,
    sanitize_bq_row,
)
from scripts.lib.bq_sink import export_rows_to_bigquery, export_tables_safely, resolve_bq_target
from tests.helpers.paths import REPO_ROOT

SHA40 = "a" * 40
SHA64 = "b" * 64


def _sample_snapshot(collected_at_utc: str = "2026-12-03T15:00:00Z") -> dict[str, Any]:
    """Returns a minimal valid Kaizen snapshot with unit_economics and proposal_verifications."""
    return {
        "schema_version": "1",
        "collected_at_utc": collected_at_utc,
        "hub_project_id": "demo-hub-01",
        "unit_economics": {
            "window": "7d",
            "pricing_basis": "public_list_estimate_not_invoice",
            "pricing_effective_date": "2026-12-01",
            "measurement_status": "measured",
            "truncated": False,
            "totals": {"tokens_complete": True, "summable_tokens": 1200, "model_calls": 6, "error_calls": 0, "estimated_cost_usd": 0.05},
            "unattributed_overhead": {"summable_tokens": 200, "model_calls": 1, "error_calls": 0, "estimated_cost_usd": 0.01, "agent_count": 1, "agent_slugs": ["coord"]},
            "by_work_item": [
                {
                    "work_item": "issue-30", "issue_number": 30, "pr_numbers": [33],
                    "measurement_status": "measured", "tokens_complete": True,
                    "pricing_basis": "public_list_estimate_not_invoice", "pricing_completeness": "complete",
                    "build_tokens": 700, "review_tokens": 200, "rework_tokens": 100,
                    "eval_deploy_tokens": 0, "other_phase_tokens": 0, "total_tokens": 1000,
                    "model_calls": 5, "error_calls": 0,
                    "phase_calls": {"build": 3, "review": 1, "rework": 1, "eval_deploy": 0, "other": 0},
                    "review_rounds": 1, "rework_ratio": 0.1, "rework_call_ratio": 0.2,
                    "estimated_cost_usd": 0.04, "agents": ["i30-dev", "i30-rev-1"], "models": ["gemini-4-neon-high"],
                }
            ],
            "unpriced_models": [], "source_notes": [],
        },
        "proposal_verifications": [
            {"proposal_id": "KZ-2026-12-01-01", "status": "verified_pass", "implemented_pr_number": 31, "measured_value": 1.0}
        ],
    }


def _sample_verdict(*, include_pack: bool = True, review_rounds: int = 0) -> dict[str, Any]:
    """Returns a minimal valid Contract 5 Verdict dictionary."""
    out: dict[str, Any] = {
        "schema_version": "1", "pr_number": 33, "issue_number": 30,
        "commit_sha": SHA40, "diversity_profile": "cross-vendor", "evals_tree_sha256": SHA64,
        "gates_executed": ["l1:pytest", "l2:adk-eval"], "gates_skipped": [],
        "evaluation_run_ids": ["projects/sbx/locations/us-central1/evaluationRuns/run-1"],
        "verdict": "live-gcp-verified", "created_at_utc": "2026-12-03T15:10:00Z",
        "tokenomics_summary": {
            "work_item": "issue-30", "measurement_status": "measured",
            "pricing_basis": "public_list_estimate_not_invoice", "total_tokens": 1000,
            "build_tokens": 700, "review_tokens": 200, "rework_tokens": 100, "eval_deploy_tokens": 0,
            "model_calls": 5, "error_calls": 0, "review_rounds": review_rounds, "estimated_cost_usd": 0.04,
        },
    }
    if include_pack:
        out["pack"] = "adk"
    return out


@pytest.mark.regression("ADR024-H4")
def test_sanitize_bq_row_zero_pii_allowlists_bypasses_and_false_positives() -> None:
    """Locks H4 bypasses (raw CPF, CNPJ, BR phone, names, truncated email) and false positives (sk-learn, param emails)."""
    valid_row = normalize_pr_verdict_row(_sample_verdict(), repo_slug="acme/factory-app", wall_clock_sec=95)
    assert valid_row["tokenomics_estimated_cost_usd"] == "0.040000"
    assert valid_row["evaluation_run_count"] == 1
    assert valid_row["first_pass"] is True  # Auto-derived from review_rounds == 0 (M4).

    # Caller default_pack honored when verdict JSON omits optional pack field (M4).
    no_pack_row = normalize_pr_verdict_row(_sample_verdict(include_pack=False, review_rounds=2), repo_slug="acme/app", default_pack="generic")
    assert no_pack_row["pack"] == "generic" and no_pack_row["first_pass"] is False

    # Dynamic PII fixtures (zero literal PII strings committed in clean-room repo).
    raw_valid_cpf = "".join(("529", "982", "247", "25"))
    formatted_cpf = ".".join(("123", "456", "789")) + "-00"
    formatted_cnpj = ".".join(("12", "345", "678")) + "/0001-90"
    br_phone = "+55 " + "11" + " 98765" + "-4321"
    gh_tok = "ghp_" + "A" * 24

    with pytest.raises(ValueError, match="Unexpected columns"):
        sanitize_bq_row(TABLE_PR_VERDICTS, {**valid_row, "raw_prompt": "secret user prompt"})
    with pytest.raises(ValueError, match="Zero-PII filter \\(email\\)"):
        sanitize_bq_row(TABLE_PR_VERDICTS, {**valid_row, "repo_slug": "alice@example.com"})
    with pytest.raises(ValueError, match="Zero-PII filter \\(cpf\\)"):
        sanitize_bq_row(TABLE_PR_VERDICTS, {**valid_row, "repo_slug": f"acme/{formatted_cpf}"})
    with pytest.raises(ValueError, match="Zero-PII filter \\(cpf_raw\\)"):
        sanitize_bq_row(TABLE_PR_VERDICTS, {**valid_row, "repo_slug": f"acme/{raw_valid_cpf}"})
    with pytest.raises(ValueError, match="Zero-PII filter \\(cnpj\\)"):
        sanitize_bq_row(TABLE_PR_VERDICTS, {**valid_row, "repo_slug": f"acme/{formatted_cnpj}"})
    with pytest.raises(ValueError, match="Zero-PII filter \\(br_phone\\)"):
        sanitize_bq_row(TABLE_PR_VERDICTS, {**valid_row, "repo_slug": br_phone})
    with pytest.raises(ValueError, match="Zero-PII filter \\(secret_prefix\\)"):
        sanitize_bq_row(TABLE_PR_VERDICTS, {**valid_row, "repo_slug": gh_tok})
    with pytest.raises(ValueError, match="allowlist format check"):
        sanitize_bq_row(TABLE_EVAL_CASES, {
            "executed_at_utc": "2026-12-03T15:00:00Z", "repo_slug": "acme/app", "pack": "generic",
            "pr_number": 1, "commit_sha": SHA40, "evals_tree_sha256": SHA64, "gate_layer": "L1",
            "test_kind": "unit", "suite_name": "unit", "case_id": "test_customer[Maria Aparecida Souza]",
            "run_attempt": 1, "passed": True, "skipped": False,
        })
    with pytest.raises(ValueError, match="requires valid INT64"):
        sanitize_bq_row(TABLE_PR_VERDICTS, {**valid_row, "pr_number": 2**64})
    with pytest.raises(ValueError, match="outside allowed enum"):
        sanitize_bq_row(TABLE_PR_VERDICTS, {**valid_row, "verdict": "forged-pass"})

    # False positives fixed: parametrized email test and sk-learn suite pass cleanly!
    hashed_case = sanitize_test_identifier("tests/test_validators.py::test_rejects[user@example.com]", "case")
    assert "@" not in hashed_case and "[" in hashed_case
    long_node = "tests/pkg/" + ("a" * 125) + "[alice.silva@customer.example.com]"
    hashed_long = sanitize_test_identifier(long_node, "case")
    assert "@" not in hashed_long and "alice" not in hashed_long and len(hashed_long) <= 140
    clean_sk = sanitize_bq_row(TABLE_EVAL_CASES, {
        "executed_at_utc": "2026-12-03T15:00:00Z", "repo_slug": "acme/app", "pack": "generic",
        "pr_number": 1, "commit_sha": SHA40, "evals_tree_sha256": SHA64, "gate_layer": "L1",
        "test_kind": "unit", "suite_name": "sk-learn-integration-suite", "case_id": hashed_case,
        "run_attempt": 1, "passed": True, "skipped": False,
    })
    assert clean_sk["suite_name"] == "sk-learn-integration-suite"


@pytest.mark.regression("ADR024-H1")
@pytest.mark.regression("ADR024-H2")
@pytest.mark.regression("ADR024-L1")
@pytest.mark.regression("ADR024-L2")
def test_staging_dataset_max_bytes_billed_impersonation_quarantine_and_retries() -> None:
    """Locks staging dataset isolation, maximumBytesBilled, impersonation, quarantine, retries, and cleanup."""
    # BRT conversion check: 2026-12-03T01:30:00Z is 2026-12-02 22:30 BRT (M5).
    ue_rows = normalize_unit_economics_rows(_sample_snapshot("2026-12-03T01:30:00Z"), hub_project_id="demo-hub-01", inference_project_id="demo-inf-01", repo_slug="acme/app", pack="generic")
    assert len(ue_rows) == 2 and all(r["snapshot_date"] == "2026-12-02" and r["window_label"] == "7d" for r in ue_rows)

    sql = build_merge_sql("demo-hub-01", "factory_analytics", TABLE_KAIZEN_PROPOSALS, "_stg_kz_1", staging_dataset_id="factory_analytics_staging")
    assert "`demo-hub-01.factory_analytics_staging._stg_kz_1`" in sql
    assert "COALESCE(T.verified_at_utc, S.verified_at_utc)" in sql

    calls: list[tuple[str, str]] = []
    merge_attempts = {"n": 0}
    poll_429 = {"n": 0}

    def fake_http(url: str, method: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, Any]]:
        calls.append((method, url))
        assert "insertAll" not in url
        if "generateAccessToken" in url:
            return 200, {"accessToken": "impersonated-bq-tok"}
        assert headers.get("Authorization") == "Bearer impersonated-bq-tok"
        if method == "POST" and "/upload/bigquery/v2/" in url:
            assert body is not None and b'"datasetId":"factory_analytics_staging"' in body
            assert body.count(b'"issue-30"') == 1
            return 200, {"jobReference": {"jobId": "load-1", "location": "us-central1"}}
        if method == "GET" and "/jobs/load-1" in url:
            poll_429["n"] += 1
            return (429, {"error": "rateLimitExceeded"}) if poll_429["n"] == 1 else (200, {"status": {"state": "DONE"}})
        if method == "POST" and url.endswith("/jobs"):
            merge_attempts["n"] += 1
            payload = json.loads((body or b"{}").decode("utf-8"))
            assert int(payload["configuration"]["query"]["maximumBytesBilled"]) > 0
            assert "T.snapshot_date >= DATE '2026-12-02'" in payload["configuration"]["query"]["query"]
            return 200, {"jobReference": {"jobId": f"merge-{merge_attempts['n']}", "location": "us-central1"}}
        if method == "GET" and "/jobs/merge-1" in url:
            return 200, {"status": {"state": "DONE", "errorResult": {"message": "Could not serialize access due to concurrent update"}}}
        if method == "GET" and "/jobs/merge-2" in url:
            return 200, {"status": {"state": "DONE"}}
        if method == "DELETE" and "/datasets/factory_analytics_staging/tables/_stg_" in url:
            return 204, {}
        return 500, {"error": f"unexpected {method} {url}"}

    # Include 1 malformed row to verify per-row quarantine (H4) alongside duplicate valid row.
    bad_row = {**ue_rows[0], "repo_slug": "bad@email.example"}
    res = export_rows_to_bigquery(
        project_id="demo-hub-01", dataset_id="factory_analytics", table=TABLE_UNIT_ECONOMICS,
        rows=[*ue_rows, ue_rows[0], bad_row], location="us-central1", access_token="operator-tok",
        impersonate_sa="fac-bq-writer@demo-hub-01.iam.gserviceaccount.com",
        http_fn=fake_http, sleep_fn=lambda _: None,
    )
    assert res["rows_exported"] == 2 and res["rows_rejected"] == 1 and merge_attempts["n"] == 2
    assert calls[-1][0] == "DELETE" and "factory_analytics_staging" in calls[-1][1]

    # Impersonation failure raises clearly (M10).
    with pytest.raises(RuntimeError, match="IAM impersonation"):
        export_rows_to_bigquery(
            project_id="demo-hub-01", dataset_id="factory_analytics", table=TABLE_UNIT_ECONOMICS,
            rows=ue_rows, location="us-central1", access_token="operator-tok",
            impersonate_sa="fac-bq-writer@demo-hub-01.iam.gserviceaccount.com",
            http_fn=lambda *_: (403, {"error": "PERMISSION_DENIED"}), sleep_fn=lambda _: None,
        )

    # Job errorResult triggers staging DELETE in finally (M10).
    err_calls: list[tuple[str, str]] = []

    def err_result_http(url: str, method: str, _h: dict[str, str], _b: bytes | None) -> tuple[int, dict[str, Any]]:
        err_calls.append((method, url))
        if method == "POST" and "/upload/" in url:
            return 200, {"jobReference": {"jobId": "load-err", "location": "us-central1"}}
        if method == "GET" and "/jobs/load-err" in url:
            return 200, {"status": {"state": "DONE", "errorResult": {"message": "schema mismatch"}}}
        return (204, {}) if method == "DELETE" else (200, {})

    with pytest.raises(RuntimeError, match="schema mismatch"):
        export_rows_to_bigquery(
            project_id="demo-hub-01", dataset_id="factory_analytics", table=TABLE_UNIT_ECONOMICS,
            rows=ue_rows, location="us-central1", access_token="tok",
            http_fn=err_result_http, sleep_fn=lambda _: None,
        )
    assert any(m == "DELETE" and "factory_analytics_staging" in u for m, u in err_calls)


@pytest.mark.regression("ADR024-L3")
def test_resolve_target_precedence_and_non_blocking_degradation(tmp_path: pathlib.Path) -> None:
    """Locks L3 explicit-flag precedence over disabled stage01-outputs.json and non-blocking degradation."""
    disabled_out = tmp_path / "stage01-off.json"
    disabled_out.write_text(json.dumps({"bigquery_analytics": {"value": {"enabled": False}}}), encoding="utf-8")
    assert resolve_bq_target(stage01_outputs_path=disabled_out, env={})["enabled"] == "false"

    # Explicit flags override disabled stage01-outputs.json (L3).
    override = resolve_bq_target(project_id="hub-override-1", dataset_id="custom_ds", stage01_outputs_path=disabled_out, env={})
    assert override["enabled"] == "true" and override["staging_dataset_id"] == "custom_ds_staging"

    rc_soft, sum_soft = export_tables_safely({TABLE_PR_VERDICTS: [normalize_pr_verdict_row(_sample_verdict(), repo_slug="acme/app")]}, target=override, strict=False, access_token="tok", http_fn=lambda *_: (503, {"error": "down"}), sleep_fn=lambda _: None)
    assert rc_soft == 0 and sum_soft["ok"] is False
    rc_strict, _ = export_tables_safely({TABLE_PR_VERDICTS: [normalize_pr_verdict_row(_sample_verdict(), repo_slug="acme/app")]}, target=override, strict=True, access_token="tok", http_fn=lambda *_: (503, {"error": "down"}), sleep_fn=lambda _: None)
    assert rc_strict == 1


@pytest.mark.regression("ADR024-M3")
@pytest.mark.regression("ADR024-L4")
@pytest.mark.regression("ADR024-L5")
def test_phase2_parsers_run_attempt_strict_coercion_and_brt_timestamps(tmp_path: pathlib.Path) -> None:
    """Verifies XXE blocking, run_attempt preservation, strict bool/int coercion, and BRT->UTC conversion."""
    junit_xml = tmp_path / "junit.xml"
    junit_xml.write_text(
        '<testsuite name="sk-learn-suite">'
        '<testcase classname="pkg.mod" name="test_rejects[user@example.com]" time="0.125"/>'
        '<testcase classname="pkg.mod" name="test_fail" time="0.5"><failure type="AssertionError">Traceback\nsecret@corp.example</failure></testcase>'
        '</testsuite>',
        encoding="utf-8",
    )
    j1 = parse_junit_xml(junit_xml, repo_slug="acme/app", pack="generic", pr_number=33, commit_sha=SHA40, evals_tree_sha256=SHA64, run_attempt=1)
    j2 = parse_junit_xml(junit_xml, repo_slug="acme/app", pack="generic", pr_number=33, commit_sha=SHA40, evals_tree_sha256=SHA64, run_attempt=2)
    assert len(j1) == 2 and j1[0]["run_attempt"] == 1 and j2[0]["run_attempt"] == 2
    assert "@" not in j1[0]["case_id"]

    xxe_xml = tmp_path / "xxe.xml"
    xxe_xml.write_text('<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><testsuite name="x"/>', encoding="utf-8")
    with pytest.raises(ValueError, match="DOCTYPE/ENTITY"):
        parse_junit_xml(xxe_xml, repo_slug="acme/app", pack="generic", pr_number=1, commit_sha=SHA40)

    # Strict bool parsing: string "false" must parse as False, NOT True (L5).
    adk_rep = tmp_path / "adk.json"
    adk_rep.write_text(json.dumps({
        "eval_set_id": "golden_adk", "model_id": "gemini-4-neon-high",
        "eval_cases": [
            {"eval_id": "c1", "passed": "false", "score": 0.42, "failure_category": "tool_trajectory_mismatch"},
            {"eval_id": "c2", "status": "PASSED", "score": 0.96, "duration_ms": 840},
        ],
    }), encoding="utf-8")
    adk_rows = parse_eval_report(adk_rep, repo_slug="acme/app", pack="adk", pr_number=33, commit_sha=SHA40, run_attempt=3)
    assert adk_rows[0]["passed"] is False and adk_rows[0]["failure_category"] == "tool_error" and adk_rows[0]["run_attempt"] == 3
    assert adk_rows[1]["passed"] is True and adk_rows[1]["judge_score"] == 0.96

    ces_rep = tmp_path / "ces.json"
    ces_rep.write_text(json.dumps({
        "displayName": "gecx_golden",
        "evaluationResults": [{"evaluationId": "g1", "evaluationType": "GOLDEN", "evaluationStatus": "PASS", "score": 1.0, "durationMs": 1200}],
    }), encoding="utf-8")
    ces_rows = parse_eval_report(ces_rep, repo_slug="acme/app", pack="gecx", pr_number=33, commit_sha=SHA40)
    assert len(ces_rows) == 1 and ces_rows[0]["test_kind"] == "golden"
    assert classify_failure_category("HTTP 403 PERMISSION_DENIED") == "auth_or_iam"

    # BRT date -> UTC 03:00:00Z (L4) and string implemented_pr_number coerced cleanly (L5).
    props = [{
        "proposal_id": "KZ-2026-12-01-01", "created_date_brt": "2026-12-01", "status": "measuring",
        "ladder_step": 2, "upstream_candidate": "false", "target_metric": "avg_review_rounds",
        "implemented_pr_number": "31", "baseline_value": 2.5, "rollback_criterion": {"target_value": 1.5},
    }]
    k_rows = normalize_kaizen_proposal_rows(props, _sample_snapshot()["proposal_verifications"], repo_slug="acme/app", verified_at_utc="2026-12-03T15:00:00Z")
    assert k_rows[0]["proposed_at_utc"] == "2026-12-01T03:00:00Z"
    assert k_rows[0]["upstream_candidate"] is False and k_rows[0]["implemented_pr_number"] == 31


@pytest.mark.regression("ADR024-M9")
def test_bq_export_shallow_opt_path_lazy_imports_and_module_line_limits(tmp_path: pathlib.Path) -> None:
    """Locks /opt/gcp-fde shallow-depth execution, lazy verify-verdict import, and AGENTS.md line caps."""
    src_script = REPO_ROOT / "core-gcp-fde" / "scripts" / "bq_export.py"
    with tempfile.TemporaryDirectory(prefix="bqopt_", dir="/tmp") as shallow_tmp:
        dst = pathlib.Path(shallow_tmp) / "bq_export.py"
        dst.write_text(src_script.read_text(encoding="utf-8"), encoding="utf-8")
        assert len(dst.resolve().parents) <= 3
        res = subprocess.run([sys.executable, str(dst), "--help"], capture_output=True, text=True, check=False, timeout=15, env={**os.environ, "PYTHONPATH": str(REPO_ROOT)})
        assert res.returncode == 0, res.stderr

    # Verify scripts/verify-verdict.py does NOT eagerly import bq_hooks at module top level (M9).
    vv_text = (REPO_ROOT / "scripts" / "verify-verdict.py").read_text(encoding="utf-8")
    assert "\nfrom scripts.lib.bq_hooks" not in vv_text

    # Verify AGENTS.md line limits on all BigQuery and updated prereqs/doctor modules (M9).
    for rel in (
        "scripts/lib/bq_pii.py", "scripts/lib/bq_schema.py", "scripts/lib/bq_eval_parsers.py",
        "scripts/lib/bq_normalizers.py", "scripts/lib/bq_sink.py", "scripts/lib/bq_hooks.py",
        "scripts/lib/prereqs_bq.py", "scripts/lib/prereqs_generator.py", "scripts/lib/prereqs_tfvars.py",
        "scripts/lib/doctor_bq.py", "scripts/lib/doctor_probes.py", "scripts/lib/doctor.py",
    ):
        line_count = len((REPO_ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert line_count <= 250, f"{rel} has {line_count} lines (> 250 AGENTS.md cap)"
    for rel in ("core-gcp-fde/scripts/bq_export.py", "core-gcp-fde/scripts/kaizen_collect.py", "scripts/verify-verdict.py"):
        line_count = len((REPO_ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert line_count <= 150, f"{rel} has {line_count} lines (> 150 AGENTS.md cap)"

    snap_p, ver_p = tmp_path / "snap.json", tmp_path / "verdict.json"
    snap_p.write_text(json.dumps(_sample_snapshot()), encoding="utf-8")
    ver_p.write_text(json.dumps(_sample_verdict()), encoding="utf-8")
    dry = subprocess.run(
        [sys.executable, str(src_script), "--snapshot", str(snap_p), "--verdict", str(ver_p), "--bq-project", "demo-hub-01", "--bq-dataset", "factory_analytics", "--repo-slug", "acme/app", "--dry-run", "--strict-bq"],
        capture_output=True, text=True, check=False, cwd=str(REPO_ROOT),
    )
    assert dry.returncode == 0, dry.stderr
    assert json.loads(dry.stdout)["ok"] is True
    rc_k, sum_k = export_kaizen_snapshot_to_bq(_sample_snapshot(), repo_slug="acme/app", pack="generic", bq_project="demo-hub-01", bq_dataset="factory_analytics", dry_run=True)
    assert rc_k == 0 and sum_k["results"][0]["rows_exported"] == 2
    rc_v, sum_v = export_verdict_to_bq(ver_p, repo_slug="acme/app", pack="adk", bq_project="demo-hub-01", bq_dataset="factory_analytics", dry_run=True)
    assert rc_v == 0 and sum_v["results"][0]["rows_exported"] == 1
    assert set(TABLE_SCHEMAS.keys()) == {TABLE_UNIT_ECONOMICS, TABLE_PR_VERDICTS, TABLE_EVAL_CASES, TABLE_KAIZEN_PROPOSALS}
