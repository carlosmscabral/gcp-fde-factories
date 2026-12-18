# Developer Pack Delta (`packs/adk`)

1. Follow `google-agents-cli-adk-code` and `google-agents-cli-scaffold` for modular ADK 2.16+ packages and container-based layout.
2. Keep `app/agent.py` as a clean composition root exporting `root_agent` and `app = App(root_agent=root_agent, name="app")`. Place prompts in `app/prompts.py`, config in `app/config.py`, and tools in `app/tools.py`.
3. Maintain the root non-root `Dockerfile` (`uvicorn app.fast_api_app:app`), `agents-cli-manifest.yaml`, and `pyproject.toml` without adding duplicate `deployment/terraform/`.
4. Set `tool_list_cache_ttl_seconds` on `McpToolset` and pass static headers with `header_provider`.
5. If `ge_manifest.json` is present, update it whenever agent capabilities, A2A skills (`tags` mandatory), or OAuth authorizations change.
6. Run `pytest tests/ -q` (and `python3 /opt/adk-factory/ge_export.py validate --manifest ge_manifest.json` when `ge_manifest.json` exists) before requesting review.
7. Treat the dispatch brief as the approved spec. Write the PR body `## Mini-Spec`, do not create `.agents-cli-spec.md` or pause for interactive approval, and author new evaluation suites in `agents-cli eval run` format (`tests/eval/datasets/*.json` + `tests/eval/eval_config.yaml`) matching CI.
