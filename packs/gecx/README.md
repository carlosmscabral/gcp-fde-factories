# `packs/gecx` — CX Agent Studio Autonomous Factory Pack (`v0.12.0`)

Reusable autonomous software factory pack for **Google Cloud Customer Engagement Suite (CES) / CX Agent Studio (GECX)** supporting text, callback unit tests, golden/simulation evaluations, and synthetic `BidiRunSession` audio verification.

---

## 1. Architecture & 16-Role SEP Hierarchy

`packs/gecx` composes all 13 upstream roles from `scion-frontiers/agent-team@421b5ca7` (read-only Layer 0) with 3 domain/operations specialists (`gecx-deployer`, `gecx-eval-tester`, `gecx-kaizen-analyst`). Every role stays under the **45 KB eager-context byte budget** (`max_eager_bytes_per_role`) and G1/G2 closure checks enforced by `./build.sh --check packs/gecx`.

```mermaid
flowchart TD
    Human(["Customer Principal / PO"]) -->|"--task-file"| Coord["gecx-coordinator<br/>role: full • SA: factory-coordinator"]
    Coord -->|"Depth-3"| EM["gecx-eng-manager<br/>role: full • SA: factory-worker"]

    subgraph DISCOVERY["Discovery & Design (baseline • factory-worker)"]
        Inv["gecx-investigator"]
        Arch["gecx-architect"]
        Res["gecx-researcher"]
    end

    subgraph BUILD["Build, Review & Security (baseline • factory-worker)"]
        Dev["gecx-developer"]
        Rev["gecx-code-reviewer<br/>Blind cross-model/vendor"]
        Test["gecx-test-engineer"]
        Sec["gecx-security-auditor"]
        Support["qa-tester • doc-writer<br/>release-notes • web-builder"]
    end

    subgraph SANDBOX["Split-SA Sandbox Verification (baseline)"]
        Dep["gecx-deployer<br/>SA: gecx-deployer<br/>Role: gecxSandboxDeployer"]
        Eval["gecx-eval-tester<br/>SA: gecx-evaluator<br/>Role: gecxSandboxEvaluator"]
    end

    subgraph KAIZEN["Closed-Loop Kaizen (daily-kaizen 00:00 BRT --wake)"]
        KZ["gecx-kaizen-analyst<br/>role: baseline • SA: factory-worker"]
    end

    Coord --> Inv
    Coord --> Arch
    Coord --> Res
    Coord --> KZ
    EM --> Dev
    EM --> Rev
    EM --> Test
    EM --> Sec
    EM --> Support
    EM --> Dep
    EM --> Eval
    Dep -->|"App resource name"| Eval
    Eval -->|"Contract 5 Verdict JSON"| Human
```

---

## 2. Light-First CI (`l1-only`) & Optional CI-Executed CES Evals (`ADR-005`)

By default (`git_flow.ci_gate: auto`), GECX repositories use lightweight zero-WIF `gecx-l1-ci.yml` (JSON and symlink hygiene with zero WIF variables required on early spikes). Opting into `git_flow.ci_gate: verdict-gate` adds `l2-ces-eval` using two strictly separated Service Accounts in the disposable Sandbox project (`gecx-deployer` and `gecx-evaluator`, neither inheriting the 79 `contactcenterinsights.*` or `ces.conversations.*` permissions in predefined `roles/ces.*`). When `evals/goldens/` or `evals/tool_tests/` exist and `vars.GECX_DEPLOYER_SA_EMAIL` is configured, CI deploys `[CI] PR-<N>-<commit_sha>-ci` and executes `cxas run` directly with zero Verdict JSON commits required (skipping L2 cleanly with a notice on early spikes that have no eval files yet, and keeping hardened `verify-verdict.py` readback as a Day-2 fallback when evals exist without `GECX_DEPLOYER_SA_EMAIL`).

```mermaid
sequenceDiagram
    autonumber
    participant L1 as l1-ci (Zero WIF)
    participant CI as l2-ces-eval (WIF)
    participant Dep as gecx-deployer SA
    participant Eval as gecx-evaluator SA
    participant CES as CES Sandbox API
    participant Jan as gecx-janitor SA

    L1->>L1: Static JSON/YAML & symlink hygiene (0 cloud creds)
    CI->>CI: Offline cxas lint, callbacks, PII & duplicate-eval check (--network none)
    CI->>Dep: cxas push + push-eval from trusted base_ref (PR-N-sha40)
    Dep->>CES: Import ephemeral [CI] PR-N-sha40-ci app
    CES-->>Dep: Return app resource name
    CI->>Eval: Run cxas test-tools and cxas run --eval-type all --wait
    Eval->>CES: Execute tool tests, goldens, and synthetic audio
    Eval->>CES: GET /v1beta/app/evaluationRuns (all runs verified)
    CES-->>Eval: Confirm totalCount > 0, failedCount == 0, and errorCount == 0
    CI->>Jan: if: always() DELETE ?force=true + sweep expired [CI] apps
    Jan->>CES: Delete ephemeral [CI] app
```

---

## 3. Hub Skill Bank Breakdown (15 Skills)

| Attachment Scope | Skills | Purpose |
| :--- | :--- | :--- |
| **Project-Attached (5)** | `gcp-fde-guardrails`, `gcp-sandbox-contract`, `gcp-kaizen-light`, `gecx-foundry-adapter`, `gecx-domain-guardrails` | Mounted on every role via `scion project skills add` (core rules, 6-level Verdict ladder, `cxas 1.12.0` guardrails, `/opt/gecx-foundry` adapter) |
| **Role-Scoped (10)** | `software-engineering-process`, `code-review`, `artifact-durability`, `agent-state-continuity`, `docs-update`, `release-notes-daily`, `gcp-kaizen-analyst`, plus 3 vendored `addyosmani/agent-skills` (`test-driven-development`, `debugging-and-error-recovery`, `security-and-hardening`) | Mounted via `skill://scion/global/<name>` strictly on roles that need them, keeping `gecx-deployer` and `gecx-eval-tester` lean |

---

## 4. Honest Sandbox Boundary (`not-verifiable-in-sandbox`)

The GECX Sandbox verifies **text flows**, **offline Python callbacks**, **tool unit tests**, **golden/simulation evals**, and **synthetic `BidiRunSession` audio**. Changes touching **SIP trunks, SBCs, AudioCodes VAIC, carrier 8 kHz audio, DTMF, or live CCaaS transfers** must emit `not-verifiable-in-sandbox` with explicit `not_verifiable_surfaces` for human sign-off.

---

## 5. Key Commands

```bash
# Validate pack schema, SHA-40 lockfile, eager-byte budgets, G1/G2 closure, TTLs, and clean-room rules
./build.sh --check packs/gecx

# Build self-contained offline Release Kit
./build.sh --release-kit packs/gecx --out /tmp/gecx-kit

# Verify cxas-scrapi 1.12.0 CLI contract canary
.venv/bin/python canaries/gecx/check_cli_contract.py

# Run Level 1 offline checks on the starter scaffold
.venv/bin/python packs/gecx/scripts/gecx_sandbox_gate.py \
  --repo-dir packs/gecx/repo-scaffold \
  --app-rel-dir cxas_app/Starter_App \
  --pr-number 1 \
  --commit-sha 0123456789abcdef0123456789abcdef01234567 \
  --mode level1-only \
  --verdict-out /tmp/gecx-l1-verdict.json
```
