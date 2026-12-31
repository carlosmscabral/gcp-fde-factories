"""Capability Suite (S1-S6) matrix, Ledger v2 validation, freshness engine, and Markdown reporter.

Loads schema_version '2' qualification runs (`Q-*`) from docs/hillclimbing-runs.jsonl,
computes S1-S6 freshness against compat.yaml's pinned Scion version, and renders the
deterministic docs/QUALIFICATION_STATUS.md report without HTML/JS dashboard machinery.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import subprocess
from typing import Any

import yaml

from scripts.lib.schema_validator import validate_against_schema

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_RUN_ID_RE = re.compile(r"^Q-\d{4}-\d{2}-\d{2}-\d{2}$")
_SCION_PIN_RE = re.compile(r"v\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?")
_FRESHNESS_MAX_ROUNDS = 3
_DEFAULT_MAX_COMMITS = 10
_PASSING_STATUSES = {"PASS", "PASS_WITH_FRICTION"}
_REGRESSED_STATUSES = {"FAIL", "PARTIAL"}

# Define the six permanent capability suites that govern L2/L3 GCP qualification.
PERMANENT_SUITES: dict[str, dict[str, str]] = {
    "S1": {"id": "S1", "short_label": "Generic / Shared-Hub", "name": "Generic Pack + No-Sandbox or Shared 3-Project Hub + Lite VM", "pack": "generic", "topology": "2-project (hub + inf) or shared 3-project Hub on Lite Single-VM", "surface": "scripts/ci-l1-smoke.sh, onboard, PR gate, Janitor"},
    "S2": {"id": "S2", "short_label": "ADK / Agent Engine", "name": "ADK Pack + 3-Project Sandbox + Agent Engine / Cloud Run", "pack": "adk", "topology": "3-project (hub + inf + sbx) with Agent Engine & Cloud Run", "surface": "ADK deploy, remote smoke, GE register, Verdict Gate, Janitor"},
    "S3": {"id": "S3", "short_label": "GECX / CES", "name": "GECX Pack + 3-Project Sandbox + CES runSession", "pack": "gecx", "topology": "3-project (hub + inf + sbx) with CES v1beta", "surface": "cxas deploy/eval, CES runSession verdict, GECX Janitor"},
    "S4": {"id": "S4", "short_label": "HA GKE / WI Substrate", "name": "External HA GKE Standard Substrate + Workload Identity + Filestore CSI", "pack": "gecx / adk", "topology": "External HA GKE Standard substrate (4 KSAs, WI, Filestore CSI/CRD)", "surface": "External GKE fixture (WI STS, Filestore CSI, flat-broker RBAC, CEL), optional Helm Hub/RWX"},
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


def extract_run_suites(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extracts normalized S1-S6 statuses for one schema_version '2' run."""
    suites = run.get("suites") if isinstance(run.get("suites"), dict) else {}
    return {sid: dict(suites.get(sid) or {"status": "NOT_RUN", "reason": "Missing suite entry."}) for sid in PERMANENT_SUITES}


def normalize_run_metrics(run: dict[str, Any]) -> dict[str, Any]:
    """Returns flat evolution and teardown cost metrics for a schema_version '2' run."""
    ev = run.get("evolution_metrics") or {}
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
    """Reads the pinned Scion binary version from compat.yaml."""
    root = repo_root or _REPO_ROOT
    compat = yaml.safe_load((root / "compat.yaml").read_text(encoding="utf-8"))
    url_match = _SCION_PIN_RE.search(str((compat.get("scion") or {}).get("binary_url") or ""))
    if url_match:
        return url_match.group(0)
    tested = (compat.get("scion") or {}).get("tested") or []
    return str(tested[0]) if tested else "unknown"


def _suite_scope_suffix(sid: str, suite_info: dict[str, Any]) -> str:
    """Returns a concise Markdown-safe scope suffix when a passing suite records split or substrate-only coverage."""
    proofs = suite_info.get("proofs") if isinstance(suite_info.get("proofs"), dict) else {}
    reason_text = str(suite_info.get("reason") or "").lower()
    notes: list[str] = []
    if sid == "S4":
        if "substrate_only" in proofs:
            is_sub = proofs["substrate_only"] is True
        else:
            is_sub = proofs.get("substrate_only_matches_q09") is True
        if is_sub:
            notes.append("Substrate-only scope (no Helm Hub pod or live RWX mount).")
    if sid == "S1":
        if "shared_hub_split_evidence" in proofs:
            is_split = proofs["shared_hub_split_evidence"] is True
        else:
            # Narrow legacy text fallback for pre-flag ledger rows (such as Q-11) without matching negations.
            is_split = (
                "on the shared 3-project hub" in reason_text
                and "not on the shared 3-project hub" not in reason_text
            )
        if is_split:
            notes.append("Shared 3-project Hub split evidence.")
    if not notes:
        return ""
    return " " + " ".join(notes) + " See ledger."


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
        scion_ver = str(run.get("scion_version") or "unknown").strip()
        for sid, info in suites.items():
            st = str(info.get("status") or "NOT_RUN")
            if st != "NOT_RUN":
                latest_exec[sid] = (idx, run, scion_ver, st)
            if st in _PASSING_STATUSES:
                latest_pass[sid] = (idx, run, scion_ver, st)

    matrix: list[dict[str, Any]] = []
    for sid, meta in PERMANENT_SUITES.items():
        if sid not in latest_exec:
            matrix.append({**meta, "freshness": "NEVER_RUN", "last_status": "NEVER_RUN", "last_run_id": None, "last_date_brt": None, "last_scion_version": None, "last_commit": None, "last_release_tag": None, "target_scion_version": target_scion, "rounds_since_run": None, "reason": "Suite has no executed qualification round in the ledger."})
            continue
        ex_idx, ex_run, ex_scion, ex_st = latest_exec[sid]
        ex_commit = str(ex_run.get("commit") or "").strip() or None
        ex_tag = str(ex_run.get("release_tag") or "").strip() or None
        if ex_st in _REGRESSED_STATUSES or sid not in latest_pass:
            matrix.append({**meta, "freshness": "REGRESSED", "last_status": ex_st, "last_run_id": ex_run.get("run_id"), "last_date_brt": ex_run.get("date_brt"), "last_scion_version": ex_scion, "last_commit": ex_commit, "last_release_tag": ex_tag, "target_scion_version": target_scion, "rounds_since_run": (total_runs - 1) - ex_idx, "reason": f"Latest run {ex_run.get('run_id')} reported {ex_st} on {ex_scion}."})
            continue
        p_idx, p_run, p_scion, p_st = latest_pass[sid]
        p_info = extract_run_suites(p_run)[sid]
        p_commit = str(p_run.get("commit") or "").strip() or None
        p_tag = str(p_run.get("release_tag") or "").strip() or None
        rounds_ago = (total_runs - 1) - p_idx
        if p_scion == target_scion and rounds_ago <= _FRESHNESS_MAX_ROUNDS:
            freshness, reason = "FRESH", f"Verified on {target_scion} ({rounds_ago} round(s) ago).{_suite_scope_suffix(sid, p_info)}"
        elif p_scion != target_scion:
            freshness, reason = "STALE", f"Last passed on {p_scion}, behind current pin {target_scion}."
        else:
            freshness, reason = "STALE", f"Last passed {rounds_ago} rounds ago (limit: {_FRESHNESS_MAX_ROUNDS})."
        matrix.append({**meta, "freshness": freshness, "last_status": p_st, "last_run_id": p_run.get("run_id"), "last_date_brt": p_run.get("date_brt"), "last_scion_version": p_scion, "last_commit": p_commit, "last_release_tag": p_tag, "target_scion_version": target_scion, "rounds_since_run": rounds_ago, "reason": reason})
    return matrix


def _git_commits_since(repo_root: pathlib.Path, ref: str) -> int | None:
    """Counts commits reachable from HEAD after ref, returning None when ref cannot be resolved."""
    clean_ref = ref.strip()
    if not clean_ref or clean_ref.startswith("-") or ".." in clean_ref:
        return None
    try:
        verify = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", f"{clean_ref}^{{commit}}"],
            capture_output=True, text=True, check=False, timeout=15,
        )
        if verify.returncode != 0:
            return None
        count = subprocess.run(
            ["git", "-C", str(repo_root), "rev-list", "--count", f"{clean_ref}..HEAD"],
            capture_output=True, text=True, check=False, timeout=15,
        )
        if count.returncode != 0:
            return None
        return int(count.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def compute_commit_freshness(
    matrix: list[dict[str, Any]],
    repo_root: pathlib.Path | None = None,
    *,
    max_commits: int = _DEFAULT_MAX_COMMITS,
) -> list[dict[str, Any]]:
    """Enriches S1-S6 freshness rows with live Git commit distance against HEAD outside checked-in Markdown."""
    if max_commits < 0:
        raise ValueError("max_commits must be non-negative.")
    root = repo_root or _REPO_ROOT
    cache: dict[str, int | None] = {}
    enriched: list[dict[str, Any]] = []
    for row in matrix:
        commit_ref = row.get("last_commit")
        tag_ref = row.get("last_release_tag")
        base_ref = str(commit_ref or tag_ref or "").strip() or None
        base_source = "commit" if commit_ref else ("release_tag" if tag_ref else "none")
        if base_ref is None:
            commits_since: int | None = None
        else:
            if base_ref not in cache:
                cache[base_ref] = _git_commits_since(root, base_ref)
            commits_since = cache[base_ref]
        ledger_state = str(row.get("freshness") or "NEVER_RUN")
        if ledger_state in ("NEVER_RUN", "REGRESSED", "STALE"):
            commit_state = ledger_state
        elif commits_since is None:
            commit_state = "UNKNOWN"
        elif commits_since > max_commits:
            commit_state = "STALE"
        else:
            commit_state = "FRESH"
        enriched.append({
            **row,
            "base_ref": base_ref,
            "base_ref_source": base_source,
            "commits_since_last_run": commits_since,
            "max_commits": max_commits,
            "commit_freshness": commit_state,
        })
    return enriched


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
    """Loads, validates, and verifies chronological order across schema_version '2' JSONL runs."""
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
            raise ValueError(f"Line {idx} in {jsonl_path} has invalid v2 run_id '{rid}' (expected Q-YYYY-MM-DD-NN).")
        if rid in seen_ids:
            raise ValueError(f"Line {idx} in {jsonl_path} duplicates run_id '{rid}'.")
        seen_ids.add(rid)
        date_brt = str(obj.get("date_brt") or "")
        if prev_date and date_brt and date_brt < prev_date:
            raise ValueError(f"Line {idx} in {jsonl_path} moves date_brt backwards ({date_brt} < {prev_date}).")
        prev_date = date_brt or prev_date
        if str(obj.get("schema_version") or "") != "2":
            raise ValueError(f"Line {idx} ({rid}) must use schema_version='2'.")
        v2_errs = validate_v2_run(obj)
        if v2_errs:
            raise ValueError(f"Line {idx} ({rid}) failed qualification-run v2 validation: {v2_errs}")
        runs.append(obj)
    if not runs:
        raise ValueError(f"Ledger {jsonl_path} contains zero qualification runs.")
    return runs, digest


def render_qualification_markdown(
    runs: list[dict[str, Any]],
    digest: str,
    *,
    current_scion_version: str | None = None,
) -> str:
    """Renders docs/QUALIFICATION_STATUS.md deterministically from the v2 qualification ledger."""
    target_scion = current_scion_version or read_current_scion_pin()
    matrix = compute_coverage_freshness(runs, current_scion_version=target_scion)
    fresh_cnt = sum(1 for row in matrix if row["freshness"] == "FRESH")
    latest = runs[-1]
    zero_residual = all(normalize_run_metrics(r)["residual_usd"] == 0.0 for r in runs)

    lines = [
        "# Live GCP Qualification Status (`S1`–`S6` Freshness Matrix)",
        "",
        "<!-- Generated deterministically by scripts/render-hillclimbing-report.py from docs/hillclimbing-runs.jsonl. Do not edit by hand. -->",
        "",
        f"- **Pinned Scion Version:** `{target_scion}`",
        f"- **Capability Freshness:** `{fresh_cnt}/{len(matrix)} FRESH`",
        f"- **Ledger Campaigns (Schema v2):** `{len(runs)}` (`{runs[0]['run_id']}` -> `{latest['run_id']}`)",
        f"- **Teardown Integrity:** `{'$0.00 verified across all runs' if zero_residual else 'NON-ZERO RESIDUAL DETECTED'}`",
        f"- **Ledger SHA-256:** `{digest[:16]}` (`docs/hillclimbing-runs.jsonl`)",
        "",
        "## 1. Permanent Capability Freshness Matrix (`S1`–`S6`)",
        "",
        "| Suite | Capability Target | Freshness | Last Status | Last Verified Run | Commit | Date (BRT) | Scion Pin | Notes |",
        "| :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- | :--- |",
    ]
    for row in matrix:
        short_commit = str(row["last_commit"])[:7] if row.get("last_commit") else "—"
        lines.append(
            f"| **`{row['id']}`** | {row['short_label']} | **{row['freshness']}** | `{row['last_status']}` | "
            f"`{row['last_run_id'] or '—'}` | `{short_commit}` | {row['last_date_brt'] or '—'} | `{row['last_scion_version'] or '—'}` | {row['reason']} |"
        )

    lines.extend([
        "",
        "Scope rules and `PASS_WITH_FRICTION` caveats (including `S1` split evidence, `S4` substrate-only coverage, and raw `INV-18` counts) live in [HILLCLIMBING_CHARTER.md](HILLCLIMBING_CHARTER.md) section 3.1 and `docs/hillclimbing-runs.jsonl`.",
        "",
        "## 2. Qualification Campaigns (Ledger Schema v2)",
        "",
        "| Run ID | Date (BRT) | Tier | Scion | Executed Suites | First-Pass | End-of-Round | Friction | Residual |",
        "| :--- | :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: |",
    ])
    for run in reversed(runs):
        m = normalize_run_metrics(run)
        suites = extract_run_suites(run)
        exec_list = ", ".join(
            f"{sid}:{info['status']}" for sid, info in suites.items() if info.get("status") != "NOT_RUN"
        ) or "none"
        lines.append(
            f"| `{run['run_id']}` | {run.get('date_brt', '—')} | `{run.get('tier', '—')}` | `{run.get('scion_version', '—')}` | "
            f"{exec_list} | {m['cold_start_first_pass_rate_pct']:.0f}% | {m['end_of_round_pass_rate_pct']:.0f}% | "
            f"{m['friction_total']} ({m['friction_showstoppers']}S/{m['friction_minor']}M) | `${m['residual_usd']:.2f}` |"
        )

    bench_rows = [r for r in runs if isinstance(r.get("quality_metrics"), dict)]
    if bench_rows:
        lines.extend([
            "",
            "## 3. Phase 2 Agent Quality Benchmarks",
            "",
            "| Run ID | Task ID | Pass@1 | First-Pass Verdict | Review Rounds | Wall Clock | Verdict Level |",
            "| :--- | :--- | :---: | ---: | ---: | ---: | :--- |",
        ])
        for run in reversed(bench_rows):
            qm = run["quality_metrics"]
            wc = f"{float(qm['wall_clock_min']):.2f} min" if qm.get("wall_clock_min") is not None else "—"
            lines.append(
                f"| `{run['run_id']}` | `{qm['task_id']}` | `{'PASS' if qm.get('pass_at_1') else 'FAIL'}` | "
                f"{float(qm.get('first_pass_verdict_rate_pct', 0.0)):.0f}% | {qm.get('review_rounds', 0)} | {wc} | `{qm.get('verdict_level', '—')}` |"
            )

    lines.extend([
        "",
        "---",
        "",
        "Regenerate after appending a new `Q-*` run to `docs/hillclimbing-runs.jsonl`:",
        "",
        "```bash",
        "python3 scripts/render-hillclimbing-report.py",
        "python3 scripts/render-hillclimbing-report.py --check",
        "python3 scripts/render-hillclimbing-report.py --status  # live commit delta vs HEAD",
        "```",
        "",
    ])
    return "\n".join(lines)
