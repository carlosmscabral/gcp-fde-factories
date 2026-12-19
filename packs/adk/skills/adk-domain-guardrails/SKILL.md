---
name: adk-domain-guardrails
description: Native google-agents-cli (adk_python) Dockerfile-first ADK 2.16+ layout, modular app packages, dynamic A2A, MCP caching, and fail-closed eval. Use when creating, editing, reviewing, evaluating, or deploying any Python ADK agent in a packs/adk factory.
---

# ADK Domain Guardrails (`packs/adk`)

## 1. Native `google-agents-cli` (`adk_python`) Container Contract (ADR-014)
- Standardize every greenfield ADK project on the native `google-agents-cli` (`adk_python`) layout (`app/`, `agents-cli-manifest.yaml`, `pyproject.toml`, root `Dockerfile` running `uvicorn app.fast_api_app:app` under non-root `USER appuser`).
- Follow the mounted upstream `google-agents-cli-*` skills (`workflow`, `scaffold`, `adk-code`, `eval`, `deploy`, `publish`, `observability`) as the primary reference.
- Treat the dispatch brief as the approved spec in headless Scion containers. Write the 5-line `## Mini-Spec` in the PR body, do not create `.agents-cli-spec.md` or wait for interactive approval, and escalate open questions to the dispatcher while continuing.
- Keep `app/agent.py` as a thin composition root lazily exporting `root_agent` and `app = App(root_agent=root_agent, name="app")`, with prompts in `app/prompts.py`, config in `app/config.py`, and tools in `app/tools.py`.
- Keep `agents-cli-manifest.yaml` aligned with `app/config.py` (`agent_directory: "app"`, `app_name: "app"`, matching `root_agent_name`) so `/apps/app`, `/a2a/app`, and `agents-cli eval run` resolve consistently.
- Preserve `app/fast_api_app.py` and `app/app_utils/{a2a.py,services.py,reasoning_engine_adapter.py}` so one container serves ADK HTTP, dynamic A2A (`/a2a/app/.well-known/agent-card.json` with v0.3 JSON-RPC compat), and Agent Engine Playground (`/api/reasoning_engine`) without static `agent.json`.
- Omit `deployment/terraform/` from agent repositories because Stage 01 Landing Zone (`deploy/01-landing-zone/`) owns VPC, zero-PII Custom Roles, split SAs, and FinOps budgets.
- When deploying ephemeral Cloud Run A2A services for Contract 5 CI verification, label the service with `factory_ci=true`, `pr=pr-<N>`, and `commit=<full_40_hex_sha>`, attach the same-project `<prefix>-adk-runtime@<sandbox_project_id>` SA (HC-02 F10, HC-03 F5), and pass `APP_URL=<https-service-url>` so the dynamic `AgentCard` advertises the real HTTPS endpoint.
- Validate the root `Dockerfile` contract (non-root literal `USER`, `uvicorn app.fast_api_app:app`, pinned `pyproject.toml` deps via `uv`) before any Sandbox deploy.
- source: https://github.com/google/agents-cli

## 2. MCP Toolsets, Memory Gating, and Model Location
- On `google-adk 2.16.1`, set `tool_list_cache_ttl_seconds` on `McpToolset` and pass static headers with `header_provider`.
- Gate `PreloadMemoryTool` or `VertexAiMemoryBankService` queries by `invocation_id` to prevent per-step memory storms.
- For Gemini 4 models on Agent Engine, set `GOOGLE_CLOUD_LOCATION=global` for inference and non-reserved `ADK_AGENT_ENGINE_REGION=<region>` (such as `us-central1`) so `app/app_utils/services.py` binds `VertexAiSessionService` regionally while rejecting `global` (HC-10 F9, HC-11 F4/F5).
- Never pass reserved GCP project env vars (`GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_QUOTA_PROJECT`) in Vertex AI Agent Engine `deploymentSpec.env` (returns HTTP `400 FAILED_PRECONDITION`). Prefer `agents-cli deploy` and use non-reserved app env vars for cross-project inference.
- Enable `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT="SPAN_AND_EVENT"` for container telemetry.
- source: https://google.github.io/adk-docs/tools/mcp-tools/

## 3. Two-Tier ADK Verification and Split-SA Discipline
- Level 1 runs offline with scrubbed credentials (`pytest`, `Dockerfile` check, optional `ge_export.py validate`). Default CI (`git_flow.ci_gate: auto`) stays lightweight zero-WIF `l1-only`.
- Level 2 separates Deployer (`adk-deployer` SA) and Evaluator (`adk-evaluator` SA). CI standardizes on `agents-cli eval run` with `tests/eval/datasets/*.json` and `tests/eval/eval_config.yaml` (absent datasets remain non-blocking on early spikes; legacy `evals/synthetic/*.evalset.json` repos stay supported as a Day-2 fallback).
- When datasets exist, run `agents-cli eval run --dataset tests/eval/datasets/<name>.json --config tests/eval/eval_config.yaml`, declare explicit `thresholds` in `eval_config.yaml` (failing closed on `RESULT: NOT GATED`, `RESULT: FAIL`, or any errored case), and verify every dataset case appears in `artifacts/grade_results/results_*.json`.
- Pair `multi_turn_task_success` with `multi_turn_tool_use_quality` (or explicit rubric/judge metrics with thresholds) instead of leaving runs ungated.
- For brownfield ADK repositories adopted via the FDE onboarding CLI using a legacy `agent/` directory or `evals/synthetic/*.evalset.json`, rely on `adk_sandbox_gate.py` auto-detection without forcing an immediate rewrite.
- source: https://github.com/google/agents-cli
- source: https://google.github.io/adk-docs/evaluate/

## 4. Gemini 3+/4 and ADK Silent Runtime Traps
- Use `thinking_level` instead of deprecated `thinking_budget` on Gemini 3+/4 models. Never pass both fields together, and remove `presence_penalty`/`frequency_penalty` and prefilled `model` turns (HTTP `400` on Gemini 4).
- Preserve `thought_signature` on `functionCall` parts in custom turn history and return one grouped `functionResponse` per parallel `functionCall` (omission or mismatch returns HTTP `400`).
- Keep Gemini 4 `thinking_level`, tool declarations (which serialize before `system_instruction`), and `system_instruction` static. Put volatile IDs or timestamps in the final user turn to preserve implicit prefix cache hits.
- In `FunctionTool` signatures, assign a default value to every optional parameter (`Optional[T]` alone stays `required` in the LLM JSON Schema) and avoid `**kwargs` (silently omitted).
- Guard `after_model_callback` against `llm_response.partial`, `function_call` parts, and exceptions (`try...except`) because unhandled callback errors abort the response stream.
- Reserve `temp:` session state keys for single-turn data (cleared on the next turn) and bare keys for per-session state (`user:` and `app:` persist across sessions).
- source: https://docs.cloud.google.com/gemini/platform/models/capabilities/thinking/thought-signatures
- source: https://docs.cloud.google.com/gemini/platform/models/capabilities/context-caching
- source: https://docs.cloud.google.com/gemini/platform/models/migrate
- source: https://adk.dev/tools-custom/function-tools/
- source: https://adk.dev/sessions/state/
