# ADR-022: Tiered Qualification Matrix (`L0`-`L3`), Shift-Left CI, and Verified Teardown

- **Status:** Accepted (consolidates former ADR-012)
- **Date:** 2026-12-02 (Consolidated: 2026-12-04)
- **Invariants:** [INV-16](../INVARIANTS.md#inv-16-tiered-qualification-l0-l3-shift-left-l1-smoke-and-verified-teardown)

## Context

Unit mocks alone miss live GCP IAM propagation, Scion Hub wiring, container PATH inheritance, and Vertex AI runtime escapes.
At the same time, running every live gate monolithically on every change wastes cloud quota, lets container packaging bugs slip past pull-request CI, and lets untested Capability Suites go stale silently after Scion upgrades.

## Decision

1. **Enforce a Four-Layer Qualification Pyramid (`L0`-`L3`):**
   - **L0 (`$0`, every PR):** Hermetic pytest unit suites organized into domain packages (`tests/<domain>/test_*.py`), static schema checks, public sanitizer checks, contract canaries, and `scripts/render-hillclimbing-report.py --check`.
   - **L1 (`$0`, every PR via `scripts/ci-l1-smoke.sh`):** Live `scion` CLI contract validation (`canaries/scion/check_cli_contract.py --live-scion`) plus real container builds and non-root runtime smoke probes across `base`, `generic`, `adk`, `gecx`, and `delta-watcher`.
   - **L2 (low-cost ephemeral GCP, feature merges):** Targeted live GCP tests covering only the suites modified by a pull request.
   - **L3 (ephemeral GCP matrix, release cuts):** Full qualification across stale suites in the six permanent Capability Suites (`S1`-`S6`) plus Phase 2 Agent Quality Benchmarks (`canaries/benchmarks/tasks.yaml`: `pass@1`, first-pass Verdict rate, and review rounds).
2. **Organize tests by domain with `@pytest.mark.regression("<ID>")` markers:**
   - Place tests inside domain packages under `tests/` (`stage01_terraform/`, `stage02_runtime/`, `stage03_bootstrap/`, `onboarding/`, `pack_runtimes/`, `delta_watcher/`, `kaizen/`, `catalog_governance/`) rather than chronological `test_hc*.py` files.
3. **Track active Schema v2 `Q-*` runs in a lean ledger and deterministic Markdown status page:**
   - Validate every record in `docs/hillclimbing-runs.jsonl` against `schemas/qualification-run.schema.json` (`schema_version: "2"`) with explicit `NOT_RUN` reasons for skipped suites. Legacy v1 `HC-01`-`HC-16` records remain archived in `v0.8.0` GitHub Releases.
   - Compute suite freshness (`FRESH`, `STALE`, `REGRESSED`) in `scripts/lib/hillclimbing_matrix.py` and render deterministic Markdown at `docs/QUALIFICATION_STATUS.md` via `scripts/render-hillclimbing-report.py` (synced into `docs-site`).
4. **Enforce verified `$0` teardown and lock every live escape:**
   - Every live GCP qualification run must delete all ephemeral projects and containers, delete or archive ephemeral test repositories, and convert every live failure into a permanent `L0`/`L1` regression test.

## Consequences

- Container packaging and Scion CLI regressions fail in GitHub Actions at `$0` before cloud spending.
- Live GCP qualification focuses cloud budget on changed features and stale `S1`-`S6` suites without false completeness claims.
- Qualification status stays lightweight, diffable in Markdown, and synced automatically with `docs-site`.

## Enforcement

- `docs/HILLCLIMBING_CHARTER.md`
- `docs/QUALIFICATION_STATUS.md`
- `scripts/ci-l1-smoke.sh`
- `scripts/render-hillclimbing-report.py`
- `scripts/lib/hillclimbing_matrix.py`
- `schemas/qualification-run.schema.json`
- `canaries/benchmarks/check_benchmark_catalog.py`
- `tests/catalog_governance/test_governance_docs_and_architecture.py`
- `tests/catalog_governance/test_qualification_dashboard.py`
