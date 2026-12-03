# ADR-022: Tiered Qualification Matrix (L0-L3) and Shift-Left CI

- **Status:** Accepted (amends [ADR-012](ADR-012-functional-hillclimbing-e2e-qualification.md))
- **Date:** 2026-12-02
- **Invariants:** [INV-16](../INVARIANTS.md#inv-16-functional-e2e-qualification-and-clean-teardown)

## Context

After sixteen live Google Cloud qualification campaigns (`HC-01` through `HC-16`), core infrastructure reached 83.3% cold-start first-pass stability and 18/18 end-of-round pass consistency.
Running all 18 `core_v1` gates and growing `additive_gates` in one monolithic live campaign creates three problems.
First, container runtime regressions (such as `venv` PATH inheritance in login shells or shallow `/opt/*` container paths) escape to expensive live GCP campaigns instead of failing at `$0` in pull-request CI.
Second, flat chronological files under `tests/test_*.py` mix regression locks across unrelated domains.
Third, `core_v1` forces every live round to score all 18 gates even when a release campaign targets a subset of packs or topologies, while old suites silently go stale after Scion upgrades.

## Decision

1. **Enforce a Four-Layer Qualification Pyramid (`L0`–`L3`):**
   - **L0 (`$0`, every PR):** Fast hermetic pytest unit suites under domain packages (`tests/<domain>/test_*.py`), static schema checks, public sanitizer checks, and dashboard sync (`scripts/render-hillclimbing-report.py --check`) with optional coverage reporting (`./build.sh --test --cov`).
   - **L1 (`$0`, every PR via `scripts/ci-l1-smoke.sh`):** Live `scion` CLI contract validation (`canaries/scion/check_cli_contract.py --live-scion` and `server start --help`) plus real container builds and non-root runtime smoke probes across `base`, `generic`, `adk`, `gecx`, and `delta-watcher`.
   - **L2 (low-cost ephemeral GCP, feature merges):** Targeted live GCP tests covering only the suites modified by a pull request.
   - **L3 (ephemeral GCP matrix, release cuts):** Full qualification across stale suites in the six permanent Capability Suites (`S1`–`S6`) plus Phase 2 Quality Benchmark tasks (`pass@1`, first-pass Verdict rate, and review rounds).
2. **Compact `tests/` into Eight Domain Packages:** Organize automated tests under `stage01_terraform/`, `stage02_runtime/`, `stage03_bootstrap/`, `onboarding/`, `pack_runtimes/`, `delta_watcher/`, `kaizen/`, and `catalog_governance/` with `@pytest.mark.regression("<ID>")` markers rather than chronological `test_hc*.py` files.
3. **Adopt Ledger Schema v2 and Explicit `NOT_RUN` Reporting:** Define `schemas/qualification-run.schema.json` (`schema_version: "2"`) tracking `S1`–`S6` status (`PASS`, `PASS_WITH_FRICTION`, `PARTIAL`, `FAIL`, `NOT_RUN` with mandatory `reason` and suite-specific required check tokens) while keeping historical v1 lines `HC-01`–`HC-16` immutable in `docs/hillclimbing-runs.jsonl` and traceable via `HISTORICAL_V1_SUITES` evidence paths. Enforce `validate_v2_run()` automatically inside `load_ledger()` before rendering or `--check`.
4. **Enforce Coverage Freshness & Regression Tracking (`scripts/lib/hillclimbing_matrix.py`):** Mark each suite `S1`–`S6` as `FRESH` only when verified on the pinned `compat.yaml` Scion version within 3 rounds without a subsequent failure, `REGRESSED` when the latest executed status is `FAIL` or `PARTIAL`, and `STALE` otherwise. Authorize Phase 2 agent Quality Benchmarks (`quality_metrics`) immediately alongside `S1`–`S6` release maintenance (superseding [ADR-012](ADR-012-functional-hillclimbing-e2e-qualification.md) Decision 3 deferral).

## Consequences

- Container packaging and Scion CLI regressions fail in GitHub Actions at `$0` before live GCP deployment.
- Live GCP qualification campaigns focus cloud budget on changed features and stale `S1`–`S6` suites without false completeness claims.
- Engineers navigate regression locks by domain architecture while keeping historical `HC-*` traceability through pytest markers.

## Enforcement

- `scripts/ci-l1-smoke.sh` and `.github/workflows/ci.yml`
- `schemas/qualification-run.schema.json` and `scripts/lib/hillclimbing_matrix.py`
- `tests/catalog_governance/test_governance_docs_and_architecture.py`
- `tests/catalog_governance/test_qualification_dashboard.py`
