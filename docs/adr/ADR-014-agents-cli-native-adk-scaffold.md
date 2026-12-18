# ADR-014: Native `google-agents-cli` Dockerfile-First ADK Pack and Dual GE Export

- **Status:** Accepted (consolidates former ADR-009)
- **Date:** 2026-11-24 (Consolidated: 2026-12-04, Amended: 2026-12-18)
- **Invariants:** [INV-12](../INVARIANTS.md#inv-12-non-destructive-brownfield-onboarding-unified-factoryyaml-and-strict-day-0-validators)

## Context

`packs/adk` embeds seven upstream `google-agents-cli` (`v1.18.0`, pinned in root `compat.yaml`) skills (`workflow`, `scaffold`, `adk-code`, `eval`, `deploy`, `publish`, `observability`).
Using `cloudpickle` serialization breaks portability across Python versions and blocks container security scanning.
Static `agent/agent.json` layouts also drift from runtime Cloud Run URLs (`APP_URL`) and omit `/api/reasoning_engine` routes required by Vertex AI Agent Engine Playground.

## Decision

1. **Adopt Dockerfile-first packaging with native `google-agents-cli` (`adk_python`) layout:**
   - Ship `app/` (`agent.py`, `config.py`, `prompts.py`, `tools.py`, `fast_api_app.py`, `app_utils/`), `agents-cli-manifest.yaml`, and `pyproject.toml` inside `packs/adk/repo-scaffold/`.
   - Package agents via a non-root `Dockerfile` (`uv` + `uvicorn app.fast_api_app:app --host 0.0.0.0 --port ${PORT:-8080}` under `USER appuser` UID 1000) serving ADK HTTP, dynamic A2A `AgentCard`, and Agent Engine Playground routes. Never default to `cloudpickle`.
   - Omit duplicate `deployment/terraform/` from the scaffold because Stage 01 (`deploy/01-landing-zone/`) owns VPCs, Zero-PII custom roles, Split-SA IAM, and WIF.
2. **Preserve factory governance overlay and brownfield ADK adoption:**
   - Retain unified `.factory/factory.yaml`, `.github/workflows/adk-verdict-gate.yml`, `tests/eval/` (`datasets/basic-dataset.json` + declarative `eval_config.yaml` with explicit `thresholds` for `agents-cli eval run`, keeping legacy `evals/synthetic/*.evalset.json` Day-2 fallback in `adk_sandbox_gate.py`), `ge_manifest.json`, `knowledge-plane/INDEX.md`, and root `AGENTS.md` with `@AGENTS.md` bridges in `CLAUDE.md` and `GEMINI.md`.
   - Auto-detect `app/` first and fall back to `agent/` in `packs/adk/scripts/adk_sandbox_gate.py` so brownfield ADK repositories keep working without forced rewrites.
3. **Provide dual Gemini Enterprise export targeting Discovery Engine `v1alpha`:**
   - `packs/adk/scripts/ge_export.py` emits both `ge_export_manifest.json` (with `dry_run_curl` and SHA-256 digest) and `ge_registration_payload.json` using numeric project numbers and Discovery Engine `v1alpha` endpoints, validated by `canaries/adk/check_ge_contract.py`.

## Consequences

- All seven vendored `google-agents-cli-*` skills match the `packs/adk/repo-scaffold/` file tree, commands, and HTTP routes directly.
- One non-root container image serves Cloud Run, GKE, and Vertex AI Agent Engine with dynamic A2A `AgentCard` generation.
- Brownfield ADK repositories using `agent/` continue operating cleanly through `factory-onboard` (`INV-12`).

## Enforcement

- `packs/adk/repo-scaffold/agents-cli-manifest.yaml`
- `packs/adk/repo-scaffold/pyproject.toml`
- `packs/adk/repo-scaffold/Dockerfile`
- `packs/adk/scripts/adk_sandbox_gate.py`
- `packs/adk/scripts/ge_export.py`
- `canaries/adk/check_ge_contract.py`
- `scripts/lib/onboard_parsers.py`
- `tests/pack_runtimes/test_adk_pack_and_agent_engine.py`
