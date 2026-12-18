# Test Engineer Pack Delta (`packs/adk`)

1. Build deterministic offline unit tests with fake tool backends and validate the root `Dockerfile` container contract in an isolated subprocess.
2. Author synthetic `agents-cli eval run` datasets (`tests/eval/datasets/*.json`) and declarative `tests/eval/eval_config.yaml` with explicit `thresholds` covering `multi_turn_task_success` and `multi_turn_tool_use_quality` without real customer PII once agent behavior stabilizes (recommended best practice, non-blocking on initial spikes).
3. If `ge_manifest.json` is present, add contract tests validating `ge_manifest.json`, `ge_registration_payload.json`, and A2A `agent_card.json` outputs from `ge_export.py`.
4. Graduate any defect that appears twice in code review or Sandbox runs into a permanent deterministic pytest check.
5. Keep all offline tests passing under zero network egress (`--network=none`).
