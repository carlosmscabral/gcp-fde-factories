# Live GCP Qualification Status (`S1`–`S6` Freshness Matrix)

<!-- Generated deterministically by scripts/render-hillclimbing-report.py from docs/hillclimbing-runs.jsonl. Do not edit by hand. -->

- **Pinned Scion Version:** `v0.5.0`
- **Capability Freshness:** `0/6 FRESH`
- **Ledger Campaigns (Schema v2):** `10` (`Q-2026-12-03-01` -> `Q-2026-12-19-10`)
- **Teardown Integrity:** `$0.00 verified across all runs`
- **Ledger SHA-256:** `36701b4b4fc3425e` (`docs/hillclimbing-runs.jsonl`)

## 1. Permanent Capability Freshness Matrix (`S1`–`S6`)

| Suite | Capability Target | Freshness | Last Status | Last Verified Run | Commit | Date (BRT) | Scion Pin | Notes |
| :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- | :--- |
| **`S1`** | Generic / No-Sandbox | **STALE** | `PASS_WITH_FRICTION` | `Q-2026-12-19-10` | `2d0a37b` | 2026-12-19 | `v0.4.0` | Last passed on v0.4.0, behind current pin v0.5.0. |
| **`S2`** | ADK / Agent Engine | **STALE** | `PASS` | `Q-2026-12-19-10` | `2d0a37b` | 2026-12-19 | `v0.4.0` | Last passed on v0.4.0, behind current pin v0.5.0. |
| **`S3`** | GECX / CES | **STALE** | `PASS_WITH_FRICTION` | `Q-2026-12-19-10` | `2d0a37b` | 2026-12-19 | `v0.4.0` | Last passed on v0.4.0, behind current pin v0.5.0. |
| **`S4`** | HA GKE / WI | **STALE** | `PASS` | `Q-2026-12-14-09` | `—` | 2026-12-14 | `v0.4.0` | Last passed on v0.4.0, behind current pin v0.5.0. |
| **`S5`** | Delta Watcher / Kaizen | **STALE** | `PASS_WITH_FRICTION` | `Q-2026-12-19-10` | `2d0a37b` | 2026-12-19 | `v0.4.0` | Last passed on v0.4.0, behind current pin v0.5.0. |
| **`S6`** | Security / 403 / PT | **REGRESSED** | `PARTIAL` | `Q-2026-12-19-10` | `2d0a37b` | 2026-12-19 | `v0.4.0` | Latest run Q-2026-12-19-10 reported PARTIAL on v0.4.0. |

## 2. Qualification Campaigns (Ledger Schema v2)

| Run ID | Date (BRT) | Tier | Scion | Executed Suites | First-Pass | End-of-Round | Friction | Residual |
| :--- | :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: |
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
