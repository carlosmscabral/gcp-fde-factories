# `packs/adk` — ADK 2.16 + Dockerfile-First Factory Pack (`v0.12.0`)

Reusable autonomous software factory pack for **Google Cloud Agent Development Kit (`google-adk[eval,a2a]==2.17.1`)** built around an opinionated **container-first root `Dockerfile`** deployment contract (`agents-cli deploy`), **7 vendored upstream `google/agents-cli v1.19.0` skills**, CI-executed `agents-cli eval run` (`ADR-005`, with legacy `adk eval` Day-2 fallback), and **100% optional** deployment to **Vertex AI Agent Engine** or **Gemini Enterprise (`GE App`)**.

---

## 1. Deployment & Optional Gemini Enterprise (`GE App`) Export Topology

Every ADK agent repository follows the native **`google-agents-cli` (`adk_python`)** layout (ADR-014) with a non-root `Dockerfile` running `uvicorn app.fast_api_app:app` so one container serves **ADK HTTP** (`/apps/app/...`, `/run_sse`), **dynamic A2A** (`/a2a/app/.well-known/agent-card.json` + `/a2a/app` JSON-RPC v0.3/v1.0), and **Agent Engine Playground** (`/api/reasoning_engine`, `/api/stream_reasoning_engine`) across **Cloud Run**, **GKE**, or optional **Vertex AI Agent Engine Runtime**, with optional export to **Gemini Enterprise** via Discovery Engine `v1alpha` whenever `ge_manifest.json` is present.

```mermaid
flowchart LR
    subgraph REPO["Customer ADK Repository (Native agents-cli + Factory Overlay)"]
        PKG["app/ (Modular package)<br/>agent.py • config.py • prompts.py • tools.py<br/>fast_api_app.py • app_utils/"]
        DF["Root Dockerfile + pyproject.toml<br/>non-root USER + uvicorn app.fast_api_app:app"]
        MAN["agents-cli-manifest.yaml<br/>+ ge_manifest.json"]
        EVALS["tests/eval/datasets/*.json + eval_config.yaml<br/>+ tests/test_*.py"]
    end

    subgraph L1["Level 1 Offline Gate (0 Credentials)"]
        PYT["pytest tests/"]
        DFCHK["Final-stage Dockerfile Contract"]
        GEEXP["ge_export.py validate & export"]
    end

    subgraph TARGETS["Container Runtime Targets (agents-cli deploy)"]
        AE["Vertex AI Agent Engine<br/>(agent_runtime + /api/reasoning_engine)"]
        CR["Cloud Run / GKE<br/>(Dynamic /a2a/app/.well-known/agent-card.json)"]
    end

    subgraph GE["Gemini Enterprise (Discovery Engine v1alpha)"]
        GE_AE["export_mode: agent_engine<br/>adkAgentDefinition.provisionedReasoningEngine<br/>+ toolAuthorizations"]
        GE_A2A["export_mode: a2a<br/>a2aAgentDefinition.jsonAgentCard (A2A v0.3.0)<br/>+ agentAuthorization"]
    end

    PKG --> PYT
    DF --> DFCHK
    MAN --> GEEXP
    EVALS --> PYT
    PYT --> AE
    DFCHK --> AE
    DFCHK --> CR
    GEEXP -->|"POST or PATCH reuse"| GE_AE
    GEEXP -->|"A2A AgentCard"| GE_A2A
    AE --> GE_AE
    CR --> GE_A2A
```

---

## 2. Light-First CI (`l1-only`) & Optional CI-Executed `agents-cli eval run` (`ADR-005`)

By default (`git_flow.ci_gate: auto`), ADK repositories use zero-WIF `adk-l1-ci.yml` (Dockerfile non-root check + `pytest`, skipping gracefully on early spikes with zero tests). Opting into `git_flow.ci_gate: verdict-gate` adds `l2-adk-eval`, which executes `agents-cli eval run` directly under `adk-evaluator` SA via WIF whenever `tests/eval/datasets/*.json` files exist (falling back to legacy `adk eval` on pre-existing `evals/synthetic/*.evalset.json` repos, and skipping L2 cleanly on spikes without datasets). Both `ReasoningEngine` and `ge_manifest.json` are optional, and `.factory/verdicts/pr-N.json` is informational only (never blocking merge).

```mermaid
sequenceDiagram
    autonumber
    participant L1 as l1-ci (Zero WIF)
    participant CI as l2-adk-eval (WIF)
    participant Eval as adk-evaluator SA
    participant GCP as Vertex AI Sandbox
    participant Jan as adk-janitor SA

    L1->>L1: pytest tests/ + Dockerfile non-root contract (0 cloud creds)
    CI->>CI: Independent detect-bootstrap + SHA-bound review guard + PII/optional GE check
    CI->>Eval: Authenticate via WIF (sandboxEvaluatorPredict only)
    Eval->>GCP: Execute agents-cli eval run inside pinned runtime image
    GCP-->>Eval: RESULT: PASS + all dataset cases graded + 0 errors
    CI->>Jan: if: always() DELETE optional PR-bound & expired [CI] resources
```

---

## 3. Roles & Hub Skill Bank Breakdown (16 Templates, 22 Skills)

| Category | Count | Included Items | Context Strategy |
| :--- | :--- | :--- | :--- |
| **Templates (`adk-*`)** | **16** | 13 SEP roles (`scion-frontiers/agent-team@421b5ca7`) + `adk-deployer` + `adk-eval-tester` + `adk-kaizen-analyst` | All 16 roles strictly `<= 45 KB` eager context (`max_eager_bytes_per_role`) + G1/G2 closure |
| **Project-Attached Skills** | **5** | `gcp-fde-guardrails`, `gcp-sandbox-contract`, `gcp-kaizen-light`, `adk-domain-guardrails`, `adk-ge-export-contract` | Attached to every role via `scion project skills add` |
| **SEP & Kaizen Role Skills** | **7** | `software-engineering-process`, `code-review`, `artifact-durability`, `agent-state-continuity`, `docs-update`, `release-notes-daily`, `gcp-kaizen-analyst` | Role-scoped via `skill://scion/global/<name>` |
| **Vendored `addyosmani/agent-skills`** | **3** | `test-driven-development`, `debugging-and-error-recovery`, `security-and-hardening` (MIT, synced via `fde-factory bump`) | Role-scoped to `developer`, `code-reviewer`, `test-engineer`, `investigator`, `security-auditor` |
| **Vendored `google/agents-cli` Skills** | **7** | `google-agents-cli-workflow`, `scaffold`, `adk-code`, `eval`, `deploy`, `publish`, `observability` (Apache-2.0 `v1.19.0` @ `e03bee12`) | Co-mounted as one coherent set on every ADK role that uses `agents-cli` (`architect`, `investigator`, `developer`, `code-reviewer`, `test-engineer`, `adk-deployer`, `adk-eval-tester`, `kaizen-analyst`) |

---

## 4. Key Commands

```bash
# 1. Validate pack schema, lockfile, budgets, and clean-room rules
./build.sh --check packs/adk

# 2. Build self-contained offline Release Kit
./build.sh --release-kit packs/adk --out /tmp/adk-kit

# 3. Validate and export a Gemini Enterprise registration bundle
.venv/bin/python packs/adk/scripts/ge_export.py export \
  --manifest packs/adk/repo-scaffold/ge_manifest.json \
  --out /tmp/ge-export

# 4. Run Level 1 offline verification (pytest + Dockerfile contract + GE bundle)
.venv/bin/python packs/adk/scripts/adk_sandbox_gate.py \
  --repo-dir packs/adk/repo-scaffold \
  --pr-number 1 \
  --commit-sha 0123456789abcdef0123456789abcdef01234567 \
  --mode level1-only \
  --verdict-out /tmp/adk-l1-verdict.json

# 5. Run Discovery Engine v1alpha + A2A v0.3.0 contract canary
.venv/bin/python canaries/adk/check_ge_contract.py
```
