# Live GCP Qualification Status (`S1`–`S6` Freshness Matrix)

<!-- Generated deterministically by scripts/render-hillclimbing-report.py from docs/hillclimbing-runs.jsonl. Do not edit by hand. -->

- **Pinned Scion Version:** `v0.5.0`
- **Capability Freshness:** `6/6 FRESH`
- **Ledger Campaigns (Schema v2):** `11` (`Q-2026-12-03-01` -> `Q-2026-12-30-11`)
- **Teardown Integrity:** `$0.00 verified across all runs`
- **Ledger SHA-256:** `98cde71529cab641` (`docs/hillclimbing-runs.jsonl`)

## 1. Permanent Capability Freshness Matrix (`S1`–`S6`)

| Suite | Capability Target | Freshness | Last Status | Last Verified Run | Commit | Date (BRT) | Scion Pin | Notes |
| :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- | :--- |
| **`S1`** | Generic / Shared-Hub | **FRESH** | `PASS_WITH_FRICTION` | `Q-2026-12-30-11` | `ac02226` | 2026-12-30 | `v0.5.0` | Verified on v0.5.0 (0 round(s) ago). Shared 3-project Hub split evidence. See ledger. |
| **`S2`** | ADK / Agent Engine | **FRESH** | `PASS` | `Q-2026-12-30-11` | `ac02226` | 2026-12-30 | `v0.5.0` | Verified on v0.5.0 (0 round(s) ago). |
| **`S3`** | GECX / CES | **FRESH** | `PASS_WITH_FRICTION` | `Q-2026-12-30-11` | `ac02226` | 2026-12-30 | `v0.5.0` | Verified on v0.5.0 (0 round(s) ago). |
| **`S4`** | HA GKE / WI Substrate | **FRESH** | `PASS_WITH_FRICTION` | `Q-2026-12-30-11` | `ac02226` | 2026-12-30 | `v0.5.0` | Verified on v0.5.0 (0 round(s) ago). Substrate-only scope (no Helm Hub pod or live RWX mount). See ledger. |
| **`S5`** | Delta Watcher / Kaizen | **FRESH** | `PASS` | `Q-2026-12-30-11` | `ac02226` | 2026-12-30 | `v0.5.0` | Verified on v0.5.0 (0 round(s) ago). |
| **`S6`** | Security / 403 / PT | **FRESH** | `PASS_WITH_FRICTION` | `Q-2026-12-30-11` | `ac02226` | 2026-12-30 | `v0.5.0` | Verified on v0.5.0 (0 round(s) ago). |

Scope rules and `PASS_WITH_FRICTION` caveats (including `S1` split evidence, `S4` substrate-only coverage, and raw `INV-18` counts) live in [HILLCLIMBING_CHARTER.md](HILLCLIMBING_CHARTER.md) section 3.1 and `docs/hillclimbing-runs.jsonl`.

## 2. Qualification Campaigns (Ledger Schema v2)

| Run ID | Date (BRT) | Tier | Scion | Executed Suites | First-Pass | End-of-Round | Friction | Residual |
| :--- | :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: |
| `Q-2026-12-30-11` | 2026-12-30 | `L3_release_matrix` | `v0.5.0` | S1:PASS_WITH_FRICTION, S2:PASS, S3:PASS_WITH_FRICTION, S4:PASS_WITH_FRICTION, S5:PASS, S6:PASS_WITH_FRICTION | 33% | 100% | 6 (0S/6M) | `$0.00` |
| `Q-2026-12-19-10` | 2026-12-19 | `L2_pr_merge` | `v0.4.0` | S1:PASS_WITH_FRICTION, S2:PASS, S3:PASS_WITH_FRICTION, S5:PASS_WITH_FRICTION, S6:PARTIAL | 20% | 80% | 11 (1S/10M) | `$0.00` |
| `Q-2026-12-14-09` | 2026-12-14 | `L3_release_matrix` | `v0.4.0` | S1:PASS_WITH_FRICTION, S2:PASS, S3:PASS, S4:PASS, S5:PASS, S6:PASS_WITH_FRICTION | 67% | 100% | 2 (0S/2M) | `$0.00` |
| `Q-2026-12-10-08` | 2026-12-10 | `L2_pr_merge` | `v0.4.0` | S1:PASS_WITH_FRICTION, S5:PASS, S6:PASS | 67% | 100% | 3 (0S/3M) | `$0.00` |
| `Q-2026-12-08-07` | 2026-12-08 | `L3_release_matrix` | `v0.4.0` | S1:PASS_WITH_FRICTION, S2:PASS_WITH_FRICTION, S3:PASS, S4:PASS, S5:PASS, S6:PASS | 67% | 100% | 7 (7S/0M) | `$0.00` |
| `Q-2026-12-04-06` | 2026-12-04 | `L2_pr_merge` | `v0.4.0-preview.5` | S1:PASS_WITH_FRICTION, S6:PASS | 50% | 100% | 1 (0S/1M) | `$0.00` |
| `Q-2026-12-04-05` | 2026-12-04 | `L3_release_matrix` | `v0.4.0-preview.5` | S1:PASS_WITH_FRICTION, S2:PASS_WITH_FRICTION, S3:PASS, S4:PASS, S5:PASS_WITH_FRICTION, S6:PASS | 50% | 100% | 3 (1S/2M) | `$0.00` |
| `Q-2026-12-03-04` | 2026-12-03 | `L3_release_matrix` | `v0.4.0-preview.5` | S1:PASS, S2:PASS, S3:PASS, S4:PASS, S5:PASS_WITH_FRICTION, S6:PASS_WITH_FRICTION | 17% | 100% | 10 (2S/8M) | `$0.00` |
| `Q-2026-12-03-03` | 2026-12-03 | `L2_pr_merge` | `v0.4.0-preview.5` | S6:PASS_WITH_FRICTION | 0% | 100% | 3 (1S/2M) | `$0.00` |
| `Q-2026-12-03-02` | 2026-12-03 | `L2_pr_merge` | `v0.4.0-preview.5` | S1:PASS, S5:PASS, S6:PASS | 67% | 100% | 4 (1S/3M) | `$0.00` |
| `Q-2026-12-03-01` | 2026-12-03 | `L3_quality_benchmark` | `v0.4.0-preview.5` | S2:PASS, S3:PASS, S4:PASS, S6:PASS | 100% | 100% | 2 (0S/2M) | `$0.00` |

## 3. Phase 2 Agent Quality Benchmarks

| Run ID | Task ID | Pass@1 | First-Pass Verdict | Review Rounds | Wall Clock | Verdict Level |
| :--- | :--- | :---: | ---: | ---: | ---: | :--- |
| `Q-2026-12-30-11` | `BM-ADK-01` | `PASS` | 100% | 1 | 11.80 min | `live-gcp-verified` |
| `Q-2026-12-14-09` | `BM-ADK-01` | `PASS` | 100% | 1 | 15.10 min | `live-gcp-verified` |
| `Q-2026-12-08-07` | `BM-GENERIC-01` | `PASS` | 100% | 1 | 11.50 min | `offline-verified` |
| `Q-2026-12-04-05` | `BM-ADK-01` | `PASS` | 100% | 1 | 7.05 min | `live-gcp-verified` |
| `Q-2026-12-03-04` | `BM-ADK-01` | `PASS` | 100% | 0 | 1.60 min | `live-gcp-verified` |
| `Q-2026-12-03-02` | `BM-GENERIC-01` | `PASS` | 100% | 1 | 10.50 min | `offline-verified` |
| `Q-2026-12-03-01` | `BM-ADK-01` | `PASS` | 100% | 0 | 4.10 min | `live-gcp-verified` |

---

Regenerate after appending a new `Q-*` run to `docs/hillclimbing-runs.jsonl`:

```bash
python3 scripts/render-hillclimbing-report.py
python3 scripts/render-hillclimbing-report.py --check
python3 scripts/render-hillclimbing-report.py --status  # live commit delta vs HEAD
```
