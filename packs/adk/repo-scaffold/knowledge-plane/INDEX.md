# Knowledge Plane Index (`packs/adk`)

- Agent composition root: `app/agent.py` (`app/config.py`, `app/prompts.py`, `app/tools.py`)
- Unified HTTP/A2A/Playground server: `app/fast_api_app.py` (`app/app_utils/`)
- Native `agents-cli` manifest and dependencies: `agents-cli-manifest.yaml`, `pyproject.toml`
- Gemini Enterprise export contract: `ge_manifest.json`
- Evaluation suite and config: `tests/eval/datasets/basic-dataset.json`, `tests/eval/eval_config.yaml`
- Factory overlay config: `.factory/[<prefix>/]factory.yaml`
