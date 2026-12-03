#!/usr/bin/env python3
"""Canary verifier for the versioned Phase 2 Quality Benchmark catalog (ADR-022).

Validates task IDs, pack-to-prefix and pack-to-suite alignment, numeric thresholds (including 0
review rounds), and bidirectional alignment with schemas/qualification-run.schema.json (M10, L1).
"""
from __future__ import annotations

import pathlib
import re
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.lib.hillclimbing_matrix import PERMANENT_SUITES
from scripts.lib.io_utils import load_json, load_yaml

TASK_ID_RE = re.compile(r"^BM-(GENERIC|ADK|GECX)-\d{2}$")
PACK_EXPECTED_SUITE: dict[str, str] = {"generic": "S1", "adk": "S2", "gecx": "S3"}
ALLOWED_VERDICT_LEVELS = {"offline-verified", "live-gcp-verified"}


def _as_number(value: object, label: str, errors: list[str]) -> float | None:
    """Coerces a YAML scalar to float safely without raising on invalid types (L1)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.append(f"{label} must be a number.")
        return None
    return float(value)


def validate_benchmark_catalog(catalog_path: pathlib.Path | None = None) -> list[str]:
    """Checks tasks.yaml structure, pack-suite consistency, and schema enum alignment (M10, L1)."""
    target = catalog_path or (REPO_ROOT / "canaries" / "benchmarks" / "tasks.yaml")
    if not target.is_file():
        return [f"Missing benchmark catalog: {target}"]
    try:
        cfg = load_yaml(target)
    except Exception as exc:  # noqa: BLE001
        return [f"Invalid benchmark catalog YAML mapping at {target}: {exc}"]

    errors: list[str] = []
    if str(cfg.get("schema_version") or "") != "1":
        errors.append("Benchmark catalog schema_version must equal '1'.")

    targets = cfg.get("targets")
    if not isinstance(targets, dict):
        errors.append("Benchmark catalog must define a 'targets' mapping.")
    else:
        min_rate = _as_number(targets.get("first_pass_verdict_rate_pct_min"), "targets.first_pass_verdict_rate_pct_min", errors)
        if min_rate is not None and min_rate < 85:
            errors.append("targets.first_pass_verdict_rate_pct_min must be >= 85 per HILLCLIMBING_CHARTER.md.")
        raw_rounds = targets.get("review_rounds_max")
        max_rounds = _as_number(raw_rounds, "targets.review_rounds_max", errors)
        if max_rounds is not None and (max_rounds < 0 or max_rounds > 2 or not float(max_rounds).is_integer()):
            errors.append("targets.review_rounds_max must be an integer between 0 and 2 per HILLCLIMBING_CHARTER.md.")

    tasks = cfg.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return [*errors, "Benchmark catalog must define a non-empty tasks list."]

    seen_ids: set[str] = set()
    covered_packs: set[str] = set()
    for idx, item in enumerate(tasks):
        if not isinstance(item, dict):
            errors.append(f"Task entry at index {idx} must be a YAML mapping.")
            continue
        tid = str(item.get("task_id") or "")
        m_tid = TASK_ID_RE.match(tid)
        if not m_tid:
            errors.append(f"Invalid benchmark task_id '{tid}'. Expected BM-<PACK>-<NN>.")
        if tid in seen_ids:
            errors.append(f"Duplicate benchmark task_id '{tid}'.")
        seen_ids.add(tid)

        pack = str(item.get("pack") or "")
        if pack not in PACK_EXPECTED_SUITE:
            errors.append(f"Task '{tid}' has unsupported pack '{pack}'.")
        else:
            covered_packs.add(pack)
            if m_tid and m_tid.group(1) != pack.upper():
                errors.append(f"Task '{tid}' prefix '{m_tid.group(1)}' does not match pack '{pack}' (M10).")

        suite = str(item.get("suite") or "")
        if suite not in PERMANENT_SUITES:
            errors.append(f"Task '{tid}' references unknown suite '{suite}'.")
        elif pack in PACK_EXPECTED_SUITE and suite != PACK_EXPECTED_SUITE[pack]:
            errors.append(f"Task '{tid}' pack '{pack}' must map to suite '{PACK_EXPECTED_SUITE[pack]}', got '{suite}' (M10).")

        level = str(item.get("expected_verdict_level") or "")
        if level not in ALLOWED_VERDICT_LEVELS:
            errors.append(f"Task '{tid}' has unsupported expected_verdict_level '{level}'.")

        wc = _as_number(item.get("max_wall_clock_min"), f"Task '{tid}' max_wall_clock_min", errors)
        if wc is not None and wc <= 0:
            errors.append(f"Task '{tid}' max_wall_clock_min must be > 0.")

        if not str(item.get("prompt") or "").strip():
            errors.append(f"Task '{tid}' must define a non-empty prompt.")
        checks = item.get("acceptance_checks")
        if not isinstance(checks, list) or len(checks) < 2:
            errors.append(f"Task '{tid}' must define at least 2 acceptance_checks.")

    missing_packs = set(PACK_EXPECTED_SUITE.keys()) - covered_packs
    if missing_packs:
        errors.append(f"Benchmark catalog must cover all active packs; missing: {sorted(missing_packs)}.")

    schema = load_json(REPO_ROOT / "schemas" / "qualification-run.schema.json")
    qm_props = ((schema.get("properties") or {}).get("quality_metrics") or {}).get("properties") or {}
    if not qm_props.get("task_id", {}).get("pattern"):
        errors.append("qualification-run.schema.json quality_metrics.task_id must enforce BM-* pattern (M10).")
    if set(qm_props.get("verdict_level", {}).get("enum") or []) != ALLOWED_VERDICT_LEVELS:
        errors.append("qualification-run.schema.json quality_metrics.verdict_level enum disagrees with benchmark canary (M10).")
    return errors


def main() -> int:
    """Runs Phase 2 benchmark catalog validation and exits non-zero on contract failures."""
    errors = validate_benchmark_catalog()
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1
    print("BENCHMARK CANARY PASS: canaries/benchmarks/tasks.yaml validated across generic, adk, and gecx.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
