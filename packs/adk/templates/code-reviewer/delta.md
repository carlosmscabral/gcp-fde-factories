# Code Reviewer Pack Delta (`packs/adk`)

1. Follow `google-agents-cli-adk-code` when auditing ADK 2.16+ patterns, tools, callbacks, and state management.
2. Block any PR that mixes prompts, config, or tool implementations monolithically inside `app/agent.py` instead of cohesive modules, or breaks `app/fast_api_app.py` / `agents-cli-manifest.yaml` alignment.
3. Block any PR that breaks the root non-root `Dockerfile` contract (`uvicorn app.fast_api_app:app`), adds duplicate `deployment/terraform/`, or removes pinned ranges from `pyproject.toml`.
4. Block any PR that configures `McpToolset` without `tool_list_cache_ttl_seconds` or introduces un-gated per-step memory calls.
5. If `ge_manifest.json` is present, verify it omits undefined `toolSettings`, includes `tags` on A2A skills, and uses `agent_authorization` for A2A OAuth.
6. Verify `tests/eval/` (and legacy `evals/` if present) contains synthetic data only, declares explicit `thresholds` in `eval_config.yaml`, and requires SHA-bound CODEOWNERS maintainer approval when existing eval files or metric scripts are modified.
