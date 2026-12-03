"""Capability Suite (S1-S6) matrix, Ledger v2 normalization, and freshness engine.

Normalizes legacy v1 and new v2 qualification runs without rewriting immutable historical
JSONL lines, computes S1-S6 coverage freshness with regression tracking, and validates v2 runs.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
from typing import Any

import yaml

from scripts.lib.schema_validator import validate_against_schema

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_RUN_ID_RE = re.compile(r"^(HC|Q)-\d{4}-\d{2}-\d{2}-\d{2}$")
_SCION_PIN_RE = re.compile(r"v\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?")
_TOPOLOGY_SCION_RE = re.compile(r"\bscion\s+(v\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?)\b", re.IGNORECASE)
_FRESHNESS_MAX_ROUNDS = 3
_PASSING_STATUSES = {"PASS", "PASS_WITH_FRICTION"}
_REGRESSED_STATUSES = {"FAIL", "PARTIAL"}

# Define the six permanent capability suites that govern L2/L3 GCP qualification.
PERMANENT_SUITES: dict[str, dict[str, str]] = {
    "S1": {"id": "S1", "short_label": "Generic / No-Sandbox", "name": "Generic Pack + 2-Project No-Sandbox + Lite VM", "pack": "generic", "topology": "2-project (hub + inf) on Lite Single-VM", "surface": "scripts/ci-l1-smoke.sh, brownfield onboard, PR gate, Janitor"},
    "S2": {"id": "S2", "short_label": "ADK / Agent Engine", "name": "ADK Pack + 3-Project Sandbox + Agent Engine / Cloud Run", "pack": "adk", "topology": "3-project (hub + inf + sbx) with Agent Engine & Cloud Run", "surface": "ADK deploy, remote smoke, GE register, Verdict Gate, Janitor"},
    "S3": {"id": "S3", "short_label": "GECX / CES", "name": "GECX Pack + 3-Project Sandbox + CES runSession", "pack": "gecx", "topology": "3-project (hub + inf + sbx) with CES v1beta", "surface": "cxas deploy/eval, CES runSession verdict, GECX Janitor"},
    "S4": {"id": "S4", "short_label": "HA GKE / WI", "name": "HA GKE Standard + Workload Identity + Filestore RWX", "pack": "gecx / adk", "topology": "HA GKE Standard with 4 KSAs and HTTPS in-cluster Hub", "surface": "deploy/02-factory-runtime/ha-gke, WI STS, Filestore CSI"},
    "S5": {"id": "S5", "short_label": "Delta Watcher / Kaizen", "name": "External Delta Watcher + Kaizen + INV-18 Audit", "pack": "all", "topology": "Private Cloud Run + Cloud Scheduler OIDC + Agent Registry", "surface": "GitHub GraphQL intake, GCS CAS cursor, Kaizen metrics, INV-18"},
    "S6": {"id": "S6", "short_label": "Security / 403 / PT", "name": "Security Negative 403 + 9-SA PT Matrix + Andon", "pack": "all", "topology": "Negative IAM probes across Hub, Inference, and Sandbox SAs", "surface": "cross-project boundary 403s, zero-PII custom roles, PT harness"},
}

# Require concrete live verification tokens in checks when claiming S1-S6 PASS.
SUITE_REQUIRED_CHECK_TOKENS: dict[str, tuple[str, ...]] = {
    "S1": ("ci-l1",),
    "S2": ("remote-smoke", "verdict"),
    "S3": ("ces",),
    "S4": ("gke",),
    "S5": ("delta-watcher", "kaizen"),
    "S6": ("403",),
}

# Map immutable v1 rounds HC-01..HC-16 to executed suites and verifiable ledger paths.
HISTORICAL_V1_SUITES: dict[str, dict[str, str]] = {
    "HC-2026-11-24-01": {"S2": "live_proofs.track_b_adk", "S3": "live_proofs.track_a_gecx", "S4": "live_proofs.track_b_adk", "S6": "core_v1.gates"},
    "HC-2026-11-24-02": {"S2": "live_proofs.track_b_adk", "S3": "live_proofs.track_a_gecx", "S4": "live_proofs.track_b_adk", "S6": "core_v1.gates"},
    "HC-2026-11-24-03": {"S2": "live_proofs.track_b_adk", "S3": "live_proofs.track_a_gecx", "S4": "live_proofs.track_b_adk", "S6": "core_v1.gates"},
    "HC-2026-11-24-04": {"S2": "live_proofs.track_b_adk", "S3": "live_proofs.track_a_gecx", "S4": "live_proofs.track_b_adk", "S5": "live_proofs.kaizen_zero_token", "S6": "core_v1.gates"},
    "HC-2026-11-24-05": {"S2": "live_proofs.track_b_adk", "S3": "live_proofs.track_a_gecx", "S4": "live_proofs.track_b_adk", "S6": "core_v1.gates"},
    "HC-2026-11-25-06": {"S2": "live_proofs.track_b_adk", "S5": "live_proofs.kaizen_zero_token", "S6": "core_v1.gates"},
    "HC-2026-11-25-07": {"S2": "live_proofs.track_b_adk", "S3": "live_proofs.track_a_gecx", "S4": "live_proofs.track_b_adk", "S6": "core_v1.gates"},
    "HC-2026-11-25-08": {"S1": "live_proofs.track_a_generic", "S6": "core_v1.gates"},
    "HC-2026-11-26-09": {"S1": "live_proofs.track_a_multi_factory"},
    "HC-2026-11-26-10": {"S2": "live_proofs.track_a_adk_4sa", "S6": "core_v1.gates"},
    "HC-2026-11-26-11": {"S2": "live_proofs.track_a_adk_coldstart", "S3": "live_proofs.track_b_gecx_and_gke_wi", "S4": "live_proofs.track_b_gecx_and_gke_wi", "S6": "core_v1.gates"},
    "HC-2026-11-26-12": {"S2": "live_proofs.track_b_adk", "S5": "live_proofs.kaizen_zero_token", "S6": "additive_gates.v12_costela_release_sanity_and_adversarial_gate"},
    "HC-2026-11-28-13": {"S5": "additive_gates.v13_preview4_delta_watcher_and_registry", "S6": "core_v1.gates"},
    "HC-2026-11-28-14": {"S1": "additive_gates.v14_wave1_security_and_upstream_alignment", "S5": "findings"},
    "HC-2026-11-28-15": {"S1": "additive_gates.v15_wave2_lean_onboarding_and_multifactory"},
    "HC-2026-12-01-16": {"S1": "additive_gates.v16_cupim_upstream_finops_and_cli_hardening", "S5": "live_proofs.kaizen_zero_token", "S6": "core_v1.gates"},
}


def infer_scion_version(run: dict[str, Any]) -> str:
    """Returns the Scion version tested in a ledger entry, inferring from topology for v1 entries."""
    explicit = str(run.get("scion_version") or "").strip()
    if explicit:
        return explicit
    matches = _TOPOLOGY_SCION_RE.findall(str(run.get("topology") or ""))
    if matches:
        return matches[0]
    # Legacy v1 rounds HC-01..HC-12 preceded preview.4 and ran against preview.3.
    return "v0.4.0-preview.3"


def extract_run_suites(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extracts normalized S1-S6 statuses for either a v2 suite entry or an immutable v1 entry."""
    if str(run.get("schema_version") or "") == "2" and isinstance(run.get("suites"), dict):
        return {sid: dict(run["suites"].get(sid) or {"status": "NOT_RUN", "reason": "Missing suite entry."}) for sid in PERMANENT_SUITES}

    run_id = str(run.get("run_id") or "")
    executed = HISTORICAL_V1_SUITES.get(run_id, {})
    ev = (run.get("core_v1") or {}).get("evolution_metrics") or {}
    fail_cnt = int(ev.get("end_of_round_fail_count") or 0)
    partial_cnt = int(ev.get("end_of_round_partial_count") or 0)
    friction_total = int((ev.get("manual_friction_count") or {}).get("total") or 0)
    exec_status = "FAIL" if fail_cnt > 0 else ("PASS_WITH_FRICTION" if (friction_total > 0 or partial_cnt > 0) else "PASS")

    out: dict[str, dict[str, Any]] = {}
    for sid in PERMANENT_SUITES:
        if sid in executed:
            out[sid] = {"status": exec_status, "reason": f"Evidence: {executed[sid]}"}
        else:
            out[sid] = {"status": "NOT_RUN", "reason": "Not targeted in historical v1 round scope."}
    return out


def normalize_run_metrics(run: dict[str, Any]) -> dict[str, Any]:
    """Returns flat evolution and cost metrics for both schema v1 and schema v2 runs."""
    ev = (run.get("evolution_metrics") if str(run.get("schema_version") or "") == "2" else (run.get("core_v1") or {}).get("evolution_metrics")) or {}
    fr = ev.get("manual_friction_count") or {}
    td = run.get("teardown") or {}
    raw_res = td.get("residual_usd") if td.get("residual_usd") is not None else td.get("residual_cost_usd")
    return {
        "cold_start_first_pass_rate_pct": float(ev.get("cold_start_first_pass_rate_pct") or 0.0),
        "end_of_round_pass_rate_pct": float(ev.get("end_of_round_pass_rate_pct") or 0.0),
        "friction_total": int(fr.get("total") or 0),
        "friction_showstoppers": int(fr.get("showstoppers") or 0),
        "friction_minor": int(fr.get("minor") or 0),
        "residual_usd": float(raw_res or 0.0),
    }


def read_current_scion_pin(repo_root: pathlib.Path | None = None) -> str:
    """Lazily reads the pinned Scion binary version from compat.yaml."""
    root = repo_root or _REPO_ROOT
    compat = yaml.safe_load((root / "compat.yaml").read_text(encoding="utf-8"))
    url_match = _SCION_PIN_RE.search(str((compat.get("scion") or {}).get("binary_url") or ""))
    if url_match:
        return url_match.group(0)
    tested = (compat.get("scion") or {}).get("tested") or []
    return str(tested[0]) if tested else "unknown"


def compute_coverage_freshness(
    runs: list[dict[str, Any]],
    current_scion_version: str | None = None,
) -> list[dict[str, Any]]:
    """Computes S1-S6 freshness against current Scion pin, round distance, and regressions."""
    target_scion = current_scion_version or read_current_scion_pin()
    total_runs = len(runs)
    latest_pass: dict[str, tuple[int, dict[str, Any], str, str]] = {}
    latest_exec: dict[str, tuple[int, dict[str, Any], str, str]] = {}

    for idx, run in enumerate(runs):
        suites = extract_run_suites(run)
        scion_ver = infer_scion_version(run)
        for sid, info in suites.items():
            st = str(info.get("status") or "NOT_RUN")
            if st != "NOT_RUN":
                latest_exec[sid] = (idx, run, scion_ver, st)
            if st in _PASSING_STATUSES:
                latest_pass[sid] = (idx, run, scion_ver, st)

    matrix: list[dict[str, Any]] = []
    for sid, meta in PERMANENT_SUITES.items():
        if sid not in latest_exec:
            matrix.append({**meta, "freshness": "NEVER_RUN", "last_status": "NEVER_RUN", "last_run_id": None, "last_date_brt": None, "last_scion_version": None, "target_scion_version": target_scion, "rounds_since_run": None, "reason": "Suite has no executed qualification round in the ledger."})
            continue

        ex_idx, ex_run, ex_scion, ex_st = latest_exec[sid]
        if ex_st in _REGRESSED_STATUSES or sid not in latest_pass:
            matrix.append({**meta, "freshness": "REGRESSED", "last_status": ex_st, "last_run_id": ex_run.get("run_id"), "last_date_brt": ex_run.get("date_brt"), "last_scion_version": ex_scion, "target_scion_version": target_scion, "rounds_since_run": (total_runs - 1) - ex_idx, "reason": f"Latest run {ex_run.get('run_id')} reported {ex_st} on {ex_scion}."})
            continue

        p_idx, p_run, p_scion, p_st = latest_pass[sid]
        rounds_ago = (total_runs - 1) - p_idx
        if p_scion == target_scion and rounds_ago <= _FRESHNESS_MAX_ROUNDS:
            freshness, reason = "FRESH", f"Verified on {target_scion} ({rounds_ago} round(s) ago)."
        elif p_scion != target_scion:
            freshness, reason = "STALE", f"Last passed on {p_scion}, behind current pin {target_scion}."
        else:
            freshness, reason = "STALE", f"Last passed {rounds_ago} rounds ago (limit: {_FRESHNESS_MAX_ROUNDS})."
        matrix.append({**meta, "freshness": freshness, "last_status": p_st, "last_run_id": p_run.get("run_id"), "last_date_brt": p_run.get("date_brt"), "last_scion_version": p_scion, "target_scion_version": target_scion, "rounds_since_run": rounds_ago, "reason": reason})
    return matrix


def validate_v2_run(run: dict[str, Any], schema_path: pathlib.Path | None = None) -> list[str]:
    """Validates a schema_version '2' ledger entry against schema, arithmetic invariants, and suite checks."""
    errors = validate_against_schema(run, schema_path or (_REPO_ROOT / "schemas" / "qualification-run.schema.json"))
    if errors:
        return errors

    suites, ev = run["suites"], run["evolution_metrics"]
    not_run_cnt = sum(1 for item in suites.values() if item["status"] == "NOT_RUN")
    exec_cnt = len(suites) - not_run_cnt
    if ev["not_run_suites_count"] != not_run_cnt or ev["executed_suites_count"] != exec_cnt:
        errors.append("evolution_metrics suite counts do not match S1-S6 statuses.")
    if ev["cold_start_first_pass_count"] > exec_cnt or ev["end_of_round_pass_count"] > exec_cnt:
        errors.append("evolution_metrics pass counts exceed executed_suites_count.")
    if exec_cnt > 0:
        if abs(ev["cold_start_first_pass_rate_pct"] - (ev["cold_start_first_pass_count"] * 100.0) / exec_cnt) > 0.2:
            errors.append("cold_start_first_pass_rate_pct does not match count / executed_suites_count.")
        if abs(ev["end_of_round_pass_rate_pct"] - (ev["end_of_round_pass_count"] * 100.0) / exec_cnt) > 0.2:
            errors.append("end_of_round_pass_rate_pct does not match count / executed_suites_count.")
    fr, esc = ev["manual_friction_count"], ev["mock_to_reality_escape_rate"]
    if fr["total"] != fr["showstoppers"] + fr["minor"]:
        errors.append("manual_friction_count.total must equal showstoppers + minor.")
    if esc["count"] != len(esc["finding_ids"]):
        errors.append("mock_to_reality_escape_rate.count must equal len(finding_ids).")

    for sid, info in suites.items():
        if info["status"] in _PASSING_STATUSES:
            checks_blob = " ".join(str(c).lower() for c in (info.get("checks") or []))
            missing = [tok for tok in SUITE_REQUIRED_CHECK_TOKENS[sid] if tok not in checks_blob]
            if missing:
                errors.append(f"Suite {sid} status {info['status']} requires check tokens: {missing}.")

    qm = run.get("quality_metrics")
    bench_path = _REPO_ROOT / "canaries" / "benchmarks" / "tasks.yaml"
    if isinstance(qm, dict) and bench_path.is_file():
        tasks = (yaml.safe_load(bench_path.read_text(encoding="utf-8")) or {}).get("tasks") or []
        known_ids = {str(t.get("task_id") or "") for t in tasks if isinstance(t, dict)}
        if str(qm.get("task_id") or "") not in known_ids:
            errors.append(f"quality_metrics.task_id '{qm.get('task_id')}' is not registered in canaries/benchmarks/tasks.yaml.")
    return errors


def load_ledger(jsonl_path: pathlib.Path) -> tuple[list[dict[str, Any]], str]:
    """Loads, validates, and verifies chronological order across v1 and v2 JSONL runs."""
    raw = jsonl_path.read_text(encoding="utf-8")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    runs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    prev_date = ""
    for idx, line in enumerate(raw.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        obj = json.loads(stripped)
        rid = str(obj.get("run_id") or "")
        if not _RUN_ID_RE.match(rid):
            raise ValueError(f"Line {idx} in {jsonl_path} has invalid run_id '{rid}'.")
        if rid in seen_ids:
            raise ValueError(f"Line {idx} in {jsonl_path} duplicates run_id '{rid}'.")
        seen_ids.add(rid)
        date_brt = str(obj.get("date_brt") or "")
        if prev_date and date_brt and date_brt < prev_date:
            raise ValueError(f"Line {idx} in {jsonl_path} moves date_brt backwards ({date_brt} < {prev_date}).")
        prev_date = date_brt or prev_date
        if str(obj.get("schema_version") or "") == "2":
            v2_errs = validate_v2_run(obj)
            if v2_errs:
                raise ValueError(f"Line {idx} ({rid}) failed qualification-run v2 validation: {v2_errs}")
        elif "core_v1" not in obj:
            raise ValueError(f"Line {idx} in {jsonl_path} lacks required core_v1 or schema_version='2' fields.")
        runs.append(obj)
    if not runs:
        raise ValueError(f"Ledger {jsonl_path} contains zero qualification runs.")
    return runs, digest
