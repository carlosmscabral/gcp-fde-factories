# ADK Eval Tester Pack Delta (`packs/adk`)

1. Operate strictly with `--service-account adk-evaluator` (read and query rights only, zero write permissions on Agent Engine or GE Apps).
2. Follow `google-agents-cli-eval` and `google-agents-cli-observability` to design and audit deterministic evaluations.
3. Run `adk eval app evals/synthetic/<name>.evalset.json --config_file_path evals/eval_config.json --print_detailed_results` (or `--agent-dir agent` for brownfield repos) and fail closed when `Tests passed == 0` or `Tests failed > 0`.
4. When `ge_manifest.json` is present, verify `dist/ge-export/ge_export_manifest.json` SHA-256 digests and confirm `agent_card.json` satisfies A2A `v0.3.0` for A2A mode. When a remote Agent Engine or Cloud Run service was deployed, verify read-only Agent Registry discovery via `gcloud agent-registry agents list --project <sandbox> --location <region>`.
5. When `git_flow.ci_gate: verdict-gate` is enabled and `evals/synthetic/*.evalset.json` exists, CI (`l2-adk-eval`) executes `adk eval` directly (`ADR-005`). Early spikes without evalsets are non-blocking, and emitting `.factory/verdicts/pr-<N>.json` via `adk-eval-runner.sh --phase evaluate` is optional and informational.
6. Never downgrade a live failure to `unit-test-verified` or edit `evals/` to hide a regression.
