# `schemas/` — Machine-Enforced Factory Contracts (`JSON Schema Draft 2020-12`)

Every interface between the catalog builder, customer overlays, Sandbox gates, Gemini Enterprise export, and the closed-loop Kaizen engine is governed by an explicit JSON Schema validated offline with `jsonschema.Draft202012Validator`.

---

## 1. Contract Flow Map

```mermaid
flowchart LR
    subgraph BUILD["Catalog & Pack Build"]
        PACK["pack.schema.json"]
        COMPAT["compat.schema.json"]
    end

    subgraph ONBOARD["Brownfield & Project Overlay"]
        FACT["factory.schema.json (v2 unified)"]
    end

    subgraph VERIFY["PR Verification & GE Export"]
        GE["ge-export.schema.json"]
        VERD["verdict.schema.json"]
    end

    subgraph KAIZEN["Closed-Loop Kaizen & Qualification"]
        SNAP["kaizen-snapshot.schema.json"]
        PROP["kaizen-proposal.schema.json"]
        QUAL["qualification-run.schema.json"]
    end

    PACK -->|"scripts/build.py"| FACT
    COMPAT -->|"scripts/build.py"| FACT
    FACT -->|"onboard_factory_v2.py"| VERD
    GE -->|"ge_export.py & adk_sandbox_gate.py"| VERD
    VERD -->|"verify-verdict.py & kaizen_collect.py"| SNAP
    PROP -->|"kaizen_verifier.py"| SNAP
    QUAL -->|"hillclimbing_matrix.py"| SNAP
```

---

## 2. Schema Registry (8 Schemas)

| Schema File | Primary Producer | Enforcing Consumer(s) | Key Invariants Enforced |
| :--- | :--- | :--- | :--- |
| [`pack.schema.json`](pack.schema.json) | Pack author (`packs/<pack>/pack.yaml`) | `scripts/build.py --check`, `release_kit.py` | Required `prefix`, `specialist_templates`, `runtime_image.dockerfile`, context budget caps |
| [`compat.schema.json`](compat.schema.json) | Catalog maintainer (root `compat.yaml`) | `scripts/build.py --check`, `bootstrap-hub-project.sh`, `upstream_bump.py` | Closed `scion.tested` version list, 64-hex `binary_sha256`, pinned toolchains & images, per-pack overrides (`packs:`), required `models.tier_aliases` for the zero-hardcode cross-model / cross-vendor gate (`ADR-025`) |
| [`factory.schema.json`](factory.schema.json) | `factory_onboard.py scan`/`emit` (`.factory/[<prefix>/]factory.yaml`) | `factory_onboard.py validate`, `parse_hub_project.py`, `onboard_factory_v2.py` | Unified v2 config: human `confirmed_by`, `roster.preset` (`lean`/`full`), `git_flow.github_preset` (`none`/`issue-driven`), optional `sdd` (`none`/`lite`, omitted when `none`), monorepo isolation, folded `wave_0`, `limits.token_budgets` (`ADR-026`), `toolchain.verify_binaries`, `intake` (incl. `post_issue_updates`, default `true` on `native_github`), and `kaizen` (`enabled: true` default, optional `operator_senders` allowlist) |
| [`ge-export.schema.json`](ge-export.schema.json) | Customer ADK repo (`ge_manifest.json`) | `ge_export.py`, `adk_sandbox_gate.py`, `build.py` | Conditional `agent_engine` (`provisionedReasoningEngine`) vs. `a2a` (A2A `v0.3.0` skills + tags) |
| [`verdict.schema.json`](verdict.schema.json) | `gecx_sandbox_gate.py`, `adk_sandbox_gate.py`, `generic_sandbox_gate.py` | `scripts/verify-verdict.py`, PR Verdict Gate CI | 6-level Verdict ladder, `pack` (`gecx`/`adk`/`generic`), `commit_sha`, `evals_tree_sha256`, `expected_evaluator_sa`, optional `issue_number` (`ADR-026`) |
| [`kaizen-snapshot.schema.json`](kaizen-snapshot.schema.json) | `core-gcp-fde/scripts/kaizen_collect.py` | `kaizen_collector.py`, `pr_unit_economics.py`, `kaizen-analyst` | Bounded source statuses, `tool_error_rates <= 1.0`, `repo_drift.notes <= 200` chars, optional redacted `operator_feedback` (`explicit_directives`, `human_chat_signals`, `decided_prompts`), `proposal_verifications`, `unit_economics.by_work_item[]` |
| [`kaizen-proposal.schema.json`](kaizen-proposal.schema.json) | `kaizen-analyst` (`proposals.jsonl`) | `scripts/lib/kaizen_verifier.py` | Machine-evaluable `rollback_criterion`, optional `origin` / `directive_refs`, `standing_invariant` requiring `standing_check`, `anti_reward_hacking_attestation`, `MIT`/`Apache-2.0` Skill Sheet, mandatory `merged_at_utc` when `implemented`/`measuring` |
| [`qualification-run.schema.json`](qualification-run.schema.json) | Qualification operator (`docs/hillclimbing-runs.jsonl`) | `scripts/lib/hillclimbing_matrix.py`, `scripts/render-hillclimbing-report.py` | Ledger v2 (`ADR-022`): `S1`–`S6` suite statuses, mandatory `reason` for `NOT_RUN`/`FAIL`/`PARTIAL`, arithmetic suite counts, Phase 2 `quality_metrics` (`task_id` in `tasks.yaml`), verified `$0` teardown |
