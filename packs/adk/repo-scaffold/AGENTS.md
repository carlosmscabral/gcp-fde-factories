# Repository Agent Instructions (`packs/adk` Scaffold — Native `google-agents-cli` Layout)

NOTE: `CLAUDE.md` and `GEMINI.md` import this file via `@AGENTS.md`. Edit `AGENTS.md` as the single source of truth.

- **Deployment Standard (ADR-014):** Follow the native `google-agents-cli` (`adk_python`) layout (`app/`, `agents-cli-manifest.yaml`, `pyproject.toml`, root `Dockerfile` running `uvicorn app.fast_api_app:app` as non-root `USER appuser`). Omit `deployment/terraform/` because Stage 01 Landing Zone owns VPC and IAM.
- **Modular Layout:** Keep `app/agent.py` clean and modular, exporting `root_agent` and `app = App(root_agent=root_agent, name="app")`. Place prompts in `app/prompts.py`, config in `app/config.py`, and tools in `app/tools.py`.
- **A2A & Playground Surfaces:** Keep `app/fast_api_app.py` and `app/app_utils/` intact so one container serves ADK HTTP (`/apps/app/...`), dynamic A2A (`/a2a/app/.well-known/agent-card.json` using `APP_URL`), and Agent Engine Playground (`/api/reasoning_engine`). Never hand-write static `agent.json`.
- **MCP and Telemetry:** Set `tool_list_cache_ttl_seconds` on `McpToolset` and set `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT="SPAN_AND_EVENT"`.
- **Optional Deployment Targets & Gemini Enterprise Export:** Both Vertex AI Agent Engine (`ReasoningEngine`) and Gemini Enterprise (`ge_manifest.json`) are strictly optional. ADK agents may deploy to Cloud Run, GKE, Agent Engine, custom targets, or `none`. If `ge_manifest.json` is present, keep it schema-valid (`agent_engine` or `a2a` with A2A `v0.3.0` skill `tags`). Never deploy to PROD from agent containers.
- **Verification:** Run `pytest tests/ -q` and `agents-cli eval run` (`tests/eval/datasets/*.json` + `tests/eval/eval_config.yaml`, plus `ge_export.py validate` when `ge_manifest.json` exists) on every PR. Keep `tests/eval/` 100% synthetic.
