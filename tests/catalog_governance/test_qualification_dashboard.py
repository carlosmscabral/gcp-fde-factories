"""Unit and parity tests for the Ledger v2 qualification matrix and Markdown status reporter."""
from __future__ import annotations

import copy
import subprocess
import sys

import pytest

from scripts.lib.hillclimbing_matrix import (
    PERMANENT_SUITES,
    compute_coverage_freshness,
    load_ledger,
    render_qualification_markdown,
    validate_v2_run,
)
from tests.helpers.paths import REPO_ROOT


@pytest.mark.regression("ADR-022")
def test_qualification_status_markdown_matches_ledger_v2() -> None:
    """Verifies docs/QUALIFICATION_STATUS.md matches docs/hillclimbing-runs.jsonl cleanly."""
    ledger_path = REPO_ROOT / "docs/hillclimbing-runs.jsonl"
    status_path = REPO_ROOT / "docs/QUALIFICATION_STATUS.md"
    assert not (REPO_ROOT / "docs/hillclimbing-dashboard.html").exists()

    runs, digest = load_ledger(ledger_path)
    assert len(runs) >= 6
    assert all(str(r.get("schema_version")) == "2" for r in runs)
    assert all(str(r.get("run_id", "")).startswith("Q-") for r in runs)

    rendered = render_qualification_markdown(runs, digest)
    assert status_path.is_file()
    assert status_path.read_text(encoding="utf-8") == rendered
    for sid in PERMANENT_SUITES:
        assert f"| **`{sid}`** |" in rendered

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/render-hillclimbing-report.py"), "--check"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr


def _latest_full_pass_run(runs: list[dict[str, object]]) -> dict[str, object]:
    """Returns the newest ledger entry where all six suites passed, avoiding fixture coupling to partial L2 runs."""
    for run in reversed(runs):
        suites = run.get("suites")
        if isinstance(suites, dict) and all(
            isinstance(item, dict) and item.get("status") in ("PASS", "PASS_WITH_FRICTION")
            for item in suites.values()
        ):
            return run
    raise AssertionError("Expected at least one full-pass 6/6 run in docs/hillclimbing-runs.jsonl.")


@pytest.mark.regression("ADR-022")
def test_freshness_detects_stale_pin_and_regressions() -> None:
    """Verifies freshness degrades to STALE on Scion upgrade and REGRESSED on suite FAIL."""
    from scripts.lib.hillclimbing_matrix import read_current_scion_pin

    current_pin = read_current_scion_pin()
    runs, _ = load_ledger(REPO_ROOT / "docs/hillclimbing-runs.jsonl")
    baseline = _latest_full_pass_run(runs)
    baseline_pin = str(baseline["scion_version"])
    fresh = compute_coverage_freshness([baseline], current_scion_version=baseline_pin)
    assert all(row["freshness"] == "FRESH" for row in fresh)

    live = compute_coverage_freshness(runs, current_scion_version=current_pin)
    if current_pin == baseline_pin:
        assert all(row["freshness"] in ("FRESH", "REGRESSED") for row in live)
    else:
        assert all(row["freshness"] in ("STALE", "REGRESSED") for row in live)

    stale = compute_coverage_freshness([baseline], current_scion_version="v0.9.9-future")
    assert all(row["freshness"] == "STALE" for row in stale)

    regressed_runs = copy.deepcopy(runs)
    regressed_runs[-1]["suites"]["S1"] = {"status": "FAIL", "reason": "Simulated regression."}
    reg = {row["id"]: row for row in compute_coverage_freshness(regressed_runs, current_scion_version=current_pin)}
    assert reg["S1"]["freshness"] == "REGRESSED"


@pytest.mark.regression("ADR-022")
def test_validate_v2_run_rejects_missing_reason_and_missing_check_tokens() -> None:
    """Ensures validate_v2_run rejects NOT_RUN without reason and PASS without live check tokens."""
    runs, _ = load_ledger(REPO_ROOT / "docs/hillclimbing-runs.jsonl")
    sample = copy.deepcopy(runs[-1])
    assert validate_v2_run(sample) == []

    bad_reason = copy.deepcopy(sample)
    bad_reason["suites"]["S2"] = {"status": "NOT_RUN", "reason": ""}
    assert validate_v2_run(bad_reason), "Expected schema error for empty NOT_RUN reason"

    bad_checks = copy.deepcopy(sample)
    bad_checks["suites"]["S6"] = {"status": "PASS", "checks": ["metadata-only-200"]}
    errs = validate_v2_run(bad_checks)
    assert any("requires check tokens" in e for e in errs)


@pytest.mark.regression("WAVE1-FRESHNESS")
def test_optional_commit_schema_and_live_status_cli(tmp_path: object) -> None:
    """Validates optional commit SHA, deterministic Markdown commit display, and --status --json commit delta."""
    import json
    import pathlib

    from scripts.lib.hillclimbing_matrix import compute_commit_freshness

    tmp = pathlib.Path(str(tmp_path))
    runs, digest = load_ledger(REPO_ROOT / "docs/hillclimbing-runs.jsonl")
    sample = copy.deepcopy(runs[-1])
    sample["commit"] = "127c54c"
    assert validate_v2_run(sample) == []
    sample_full = copy.deepcopy(runs[-1])
    sample_full["commit"] = "a" * 40
    assert validate_v2_run(sample_full) == []
    for bad_sha in ("123456", "ABCDEF1", "zzzzzzz", "a" * 41):
        bad = copy.deepcopy(runs[-1])
        bad["commit"] = bad_sha
        assert validate_v2_run(bad), f"Expected schema error for commit={bad_sha!r}"

    rendered = render_qualification_markdown([sample], digest)
    assert "| `127c54c` |" in rendered
    assert "commits_since_last_run" not in rendered

    # Build a small disposable Git repository to exercise FRESH, STALE, tag fallback, and UNKNOWN.
    repo = tmp / "repo"
    repo.mkdir()

    def _git(*args: str) -> str:
        res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
        return res.stdout.strip()

    _git("init", "-q")
    _git("config", "user.email", "test@example.invalid")
    _git("config", "user.name", "Test User")
    (repo / "f.txt").write_text("0\n", encoding="utf-8")
    _git("add", "f.txt")
    _git("commit", "-qm", "c0")
    sha0 = _git("rev-parse", "HEAD")
    _git("tag", "granito")
    for idx in (1, 2, 3):
        (repo / "f.txt").write_text(f"{idx}\n", encoding="utf-8")
        _git("add", "f.txt")
        _git("commit", "-qm", f"c{idx}")
    sha3 = _git("rev-parse", "HEAD")

    baseline = _latest_full_pass_run(runs)
    r_fresh = copy.deepcopy(baseline)
    r_fresh["commit"] = sha3
    m_fresh = compute_commit_freshness(compute_coverage_freshness([r_fresh], current_scion_version=r_fresh["scion_version"]), repo, max_commits=2)
    assert all(row["commits_since_last_run"] == 0 and row["commit_freshness"] == "FRESH" for row in m_fresh)

    r_stale = copy.deepcopy(baseline)
    r_stale["commit"] = sha0
    m_stale = compute_commit_freshness(compute_coverage_freshness([r_stale], current_scion_version=r_stale["scion_version"]), repo, max_commits=2)
    assert all(row["commits_since_last_run"] == 3 and row["commit_freshness"] == "STALE" for row in m_stale)

    r_tag = copy.deepcopy(baseline)
    r_tag.pop("commit", None)
    r_tag["release_tag"] = "granito"
    m_tag = compute_commit_freshness(compute_coverage_freshness([r_tag], current_scion_version=r_tag["scion_version"]), repo, max_commits=2)
    assert all(row["base_ref_source"] == "release_tag" and row["commits_since_last_run"] == 3 and row["commit_freshness"] == "STALE" for row in m_tag)

    r_unknown = copy.deepcopy(baseline)
    r_unknown["commit"] = "deadbee"
    m_unknown = compute_commit_freshness(compute_coverage_freshness([r_unknown], current_scion_version=r_unknown["scion_version"]), repo, max_commits=2)
    assert all(row["commits_since_last_run"] is None and row["commit_freshness"] == "UNKNOWN" for row in m_unknown)

    ledger_tmp = tmp / "runs.jsonl"
    ledger_tmp.write_text(json.dumps(r_stale) + "\n", encoding="utf-8")
    out_tmp = tmp / "STATUS.md"
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts/render-hillclimbing-report.py"),
            "--ledger", str(ledger_tmp),
            "--out", str(out_tmp),
            "--repo-root", str(repo),
            "--status", "--json", "--max-commits", "2",
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not out_tmp.exists(), "--status must not write --out"
    payload = json.loads(proc.stdout)
    assert payload["max_commits"] == 2
    assert all(row["commits_since_last_run"] == 3 and row["commit_freshness"] == "STALE" for row in payload["suites"])


@pytest.mark.regression("D1-01")
def test_qualification_status_surfaces_s1_and_s4_scope_caveats() -> None:
    """Locks rendered scope caveats for S1 shared-Hub split evidence and S4 substrate-only runs."""
    runs, digest = load_ledger(REPO_ROOT / "docs/hillclimbing-runs.jsonl")
    q11 = next(r for r in runs if r["run_id"] == "Q-2026-12-30-11")
    matrix = {row["id"]: row for row in compute_coverage_freshness([q11], current_scion_version="v0.5.0")}
    assert "Shared 3-project Hub split evidence" in matrix["S1"]["reason"]
    assert "Substrate-only scope" in matrix["S4"]["reason"]
    assert "Substrate-only" not in matrix["S2"]["reason"]

    rendered = render_qualification_markdown([q11], digest, current_scion_version="v0.5.0")
    assert "Generic / Shared-Hub" in rendered
    assert "HA GKE / WI Substrate" in rendered
    assert "[HILLCLIMBING_CHARTER.md](HILLCLIMBING_CHARTER.md) section 3.1" in rendered

    # A full-Helm S4 entry without substrate_only proof must not be labeled substrate-only,
    # explicit false booleans override legacy reason text, and negated text or string 'false' do not match.
    full_run = copy.deepcopy(q11)
    full_run["suites"]["S4"]["proofs"].pop("substrate_only_matches_q09", None)
    full_run["suites"]["S1"]["reason"] = "All checks passed, not on the shared 3-project Hub."
    full_matrix = {row["id"]: row for row in compute_coverage_freshness([full_run], current_scion_version="v0.5.0")}
    assert "Substrate-only" not in full_matrix["S4"]["reason"]
    assert "Shared 3-project Hub" not in full_matrix["S1"]["reason"]

    override_run = copy.deepcopy(q11)
    override_run["suites"]["S1"]["proofs"]["shared_hub_split_evidence"] = False
    override_run["suites"]["S4"]["proofs"]["substrate_only"] = "false"
    override_matrix = {row["id"]: row for row in compute_coverage_freshness([override_run], current_scion_version="v0.5.0")}
    assert "Shared 3-project Hub" not in override_matrix["S1"]["reason"]
    assert "Substrate-only" not in override_matrix["S4"]["reason"]

