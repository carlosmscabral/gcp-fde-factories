# `core-gcp-fde` — Shared FDE Factory Core (Layer 1)

Layer 1 holds every reusable capability shared across all domain packs (`packs/gecx`, `packs/adk`, `packs/generic`, and future packs): **Vertex AI-first harness configs**, **5 core skills**, **base container image (`/opt/gcp-fde/`)**, **closed-loop Kaizen (`daily-kaizen` 00:00 BRT)**, and **Wave 2 lean 80/20 Brownfield onboarding**.

---

## 1. Layer 1 Component Map

```mermaid
flowchart TB
    subgraph IMG["Base Container Image (images/base.Dockerfile)"]
        OPT["/opt/gcp-fde/<br/>kaizen_collect.py • pr_unit_economics.py • factory_onboard.py<br/>verify-verdict.py • bq_export.py (opt-in) • data/model-pricing.yaml • schemas/ • WORKAROUNDS.yaml"]
    end

    subgraph HC["Vertex AI Harness Configs (harness-configs/)"]
        AG["antigravity-vertex.yaml<br/>auth: vertex-ai • default: extra-large<br/>GOOGLE_CLOUD_LOCATION=global"]
        CL["claude-vertex.yaml<br/>CLAUDE_CODE_USE_VERTEX=1 • default: large<br/>CLOUD_ML_REGION=global (manual opt-in)"]
    end

    subgraph SKILLS["5 Core Skills (skills/)"]
        S1["gcp-fde-guardrails<br/>(Wake, Diversity, IAM, FinOps)"]
        S2["gcp-sandbox-contract<br/>(6-level Verdict, Anti-Forgery, Zero-PII)"]
        S3["gcp-kaizen-light<br/>(2nd-occurrence Poka-Yoke)"]
        S4["gcp-kaizen-analyst<br/>(4-Step Ladder, Option A, [CATALOG-CANDIDATE])"]
        S5["factory-onboard<br/>(2-Block / 8-Q /grill-me, TUI wizard, preview)"]
    end

    subgraph TPL["Core Template Deltas (templates/)"]
        TD["kaizen-analyst/delta.md<br/>Composed before pack delta"]
    end

    OPT --> S4
    OPT --> S5
    AG --> S1
    CL --> S1
    TD --> S4
```

---

## 2. Closed-Loop Kaizen State Machine (`kaizen_collect.py` + `kaizen_verifier.py`)

`bootstrap-hub-project.sh apply` schedules `daily-kaizen` (`0 0 * * * America/Sao_Paulo`, daily 00:00 BRT) automatically on every project unless `kaizen.enabled: false` is set. Every cycle collects 0-token telemetry, archives a dated snapshot under `.factory/kaizen/snapshots/`, persists `proposals.state.json`, and evaluates previously merged proposals tagged with `Kaizen-Ref: KZ-YYYY-MM-DD-NN`.

```mermaid
stateDiagram-v2
    [*] --> proposed: Analyst appends proposal JSONL
    proposed --> implemented: Collector matches Kaizen-Ref in PR title, body, or commits
    implemented --> measuring: Post-merge PRs < window_merged_prs
    measuring --> measuring: Collect more post-merge PRs
    measuring --> invalidated_regression: live_gcp_verified_rate dropped > 0.05 (min 2 verdicts)
    measuring --> verified_pass: Metric satisfies rollback operator & target
    measuring --> rollback_triggered: Metric violates rollback threshold
    rollback_triggered --> [*]: Emit exact git revert command
    invalidated_regression --> [*]: Emit immediate git revert command
    verified_pass --> [*]: Improvement confirmed in baseline
```

---

## 3. Zero-Overwrite Brownfield Onboarding (`factory_onboard.py`)

1. **`scan` (0 tokens):** inspects manifests, linters, tests, Git Flow, CI workflows, existing AI coding files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.cursorrules`, Copilot), and diffs detected binaries against `packs/<pack>/toolchain-manifest.json` (separating installable recipes from unsupported binaries).
2. **`wizard` & `emit` (Atomic Layer 3 + Diff Preview):** run `factory_onboard.py wizard --repo <dir>` for an interactive terminal TUI (recommends `cross-vendor` Gemini + Claude with an explicit Model Garden enablement pause or 1P `cross-model` fallback; supports `--yes --diversity-profile ... --claude-enabled` for CI/non-TTY) or `emit --dry-run --preview` / `--interactive` to inspect unified diffs before writing `.factory/[<prefix>/]factory.yaml` (validated against `schemas/factory.schema.json` with `wave_0` folded in and zero empty Day-0 Knowledge Plane placeholders; v1 `hub-project.yaml`/`factory-profile.yaml` kept as legacy compat shim), surgical `<= 6 KB` `AGENTS.md` + `CLAUDE.md` `@AGENTS.md` bridge, `skills/<slug>-repo-conventions/SKILL.md`, and conditional `.factory/Dockerfile.customer` (`--dry-run` / `--pr`).
3. **`validate` (Unified Fail-Closed Gate):** single `factory_onboard.py validate --repo <dir> [--config .factory/<prefix>/factory.yaml]` checking schema, human `confirmed_by`, `AGENTS.md <= 6 KB`, links, skill collisions, strict 4-rule Dockerfile lint, and the cross-model model-family gate (`ADR-025`).
4. **`routing` (Gated Spawn Resolver):** `factory_onboard.py routing --repo <dir> --role <role>` prints the exact `harness`, `model`, `thinking_level`, resolved model ID, and model family for one role. Coordinators and eng-managers call it before every `scion start`. If a reviewer shares the author model family, the command exits `1` and the coordinator spawns nothing (`INV-24`).
5. **Catalog Distillation (`[CATALOG-CANDIDATE]`):** `gcp-kaizen-analyst` flags repo-agnostic improvements with `[CATALOG-CANDIDATE]` so maintainers can promote proven patterns back into `core-gcp-fde/` or `packs/<pack>/` ([docs/UPGRADE_AND_MAINTENANCE.md](../docs/UPGRADE_AND_MAINTENANCE.md)).

---

## 4. Quick Commands

```bash
# Run 0-token Kaizen telemetry collection + closed-loop verification
.venv/bin/python core-gcp-fde/scripts/kaizen_collect.py \
  --repo packs/gecx/repo-scaffold \
  --toolchain-manifest packs/gecx/toolchain-manifest.json \
  --out /tmp/kaizen-snapshot.json

# Optional Tier-B GCP observability payload (pre-fetched JSON object)
.venv/bin/python core-gcp-fde/scripts/kaizen_collect.py \
  --repo . \
  --enable-gcp-obs --gcp-obs-json /tmp/gcp-obs-summary.json \
  --out /tmp/kaizen-snapshot.json

# Run 0-token per-PR Unit Economics attribution (Markdown + Verdict summary + quality_metrics)
.venv/bin/python core-gcp-fde/scripts/pr_unit_economics.py \
  --repo . --hub-url http://127.0.0.1:18080 --project-id <PROJ_UUID> \
  --since auto --pr-number 42 \
  --out-md /tmp/pr-42-economics.md \
  --out-verdict-summary /tmp/pr-42-verdict-summary.json

# Scan any customer repository statically before Day-0 onboarding
python3 core-gcp-fde/scripts/factory_onboard.py scan \
  --repo /path/to/repo \
  --pack generic --roster-preset lean --emit-draft /tmp/factory-draft.yaml --json

# Interactive TUI wizard with unified diff preview before writing files
python3 core-gcp-fde/scripts/factory_onboard.py wizard --repo /path/to/repo --pack generic
```

---

## 5. Optional BigQuery Analytical Export (`bq_export.py`, `ADR-024`, `INV-23`)

`core-gcp-fde/scripts/bq_export.py` ships as `/opt/gcp-fde/bq_export.py` in every pack runtime image. It runs only when the Hub enables `enable_bigquery_analytics = true`. It normalizes Kaizen snapshots, Verdicts, Kaizen proposals, JUnit XML, and eval reports into the 4 core tables (`unit_economics_work_items`, `pr_verdicts`, `eval_and_test_cases`, `kaizen_proposals_lifecycle`).

```bash
# Preview sanitized rows and the partition-bounded MERGE SQL without network calls
python3 core-gcp-fde/scripts/bq_export.py \
  --stage01-outputs /tmp/landing-zone-outputs.json \
  --repo-slug owner/repo --pack generic \
  --snapshot .factory/kaizen/snapshots/2026-12-01.json \
  --verdict .factory/verdicts/pr-17.json \
  --junit-xml reports/junit.xml --gate-layer L1 --test-kind unit \
  --eval-report reports/adk-eval.json \
  --run-attempt 1 \
  --impersonate-sa <prefix>-bq-writer@<HUB_PROJECT_ID>.iam.gserviceaccount.com \
  --dry-run

# Operator-only Kaizen export (never inside agent containers, where agent SAs cannot write)
.venv/bin/python core-gcp-fde/scripts/kaizen_collect.py \
  --repo /path/to/repo --out /tmp/kaizen-snapshot.json \
  --export-bq --stage01-outputs /tmp/landing-zone-outputs.json \
  --impersonate-sa <prefix>-bq-writer@<HUB_PROJECT_ID>.iam.gserviceaccount.com
```

- **Ingestion contract:** The sink runs free `NEWLINE_DELIMITED_JSON` batch load jobs into `<dataset>_staging` and then an idempotent `MERGE` capped by `maximumBytesBilled`. It never calls streaming inserts. It deletes the staging table in a `finally` block, and the 1-hour staging TTL deletes any leftover.
- **Zero-PII filter:** Column allowlists, enums, CPF/CNPJ/phone and secret detection run before upload. Without `--strict-bq`, an invalid row goes to quarantine (`rows_rejected`) and the export continues. With `--strict-bq`, the first invalid row or BigQuery error returns a non-zero exit code.
- **Non-blocking by default:** `kaizen_collect.py --export-bq` and `verify-verdict.py --export-bq` import the sink lazily, only when the caller passes the flag. A BigQuery failure never invalidates the local snapshot or the Verdict. Git JSON stays the system of record.
- **Identity:** The script resolves a base token from `GCP_ACCESS_TOKEN`, the metadata server, or `gcloud auth print-access-token`. If `--impersonate-sa` (or `writer_sa_email` from `--stage01-outputs`) names the writer SA, the script mints a short-lived BigQuery token through the IAM Credentials API. The caller then needs `roles/iam.serviceAccountTokenCreator` on the writer SA (`analytics_writer_operator_members`).
