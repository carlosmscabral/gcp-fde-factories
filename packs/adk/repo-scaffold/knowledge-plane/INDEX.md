# Knowledge Plane Index (`packs/adk`)

- Agent composition root: `app/agent.py` (`app/config.py`, `app/prompts.py`, `app/tools.py`)
- Unified HTTP/A2A/Playground server: `app/fast_api_app.py` (`app/app_utils/`)
- Native `agents-cli` manifest and dependencies: `agents-cli-manifest.yaml`, `pyproject.toml`
- Gemini Enterprise export contract: `ge_manifest.json`
- Evaluation config: `evals/eval_config.json`
- Factory overlay config: `.factory/[<prefix>/]factory.yaml` (or legacy `.factory/hub-project.yaml`)
