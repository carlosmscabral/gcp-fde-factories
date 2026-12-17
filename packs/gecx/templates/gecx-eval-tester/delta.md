# GECX-Eval-Tester Specialist Delta (`packs/gecx`)

1. Operate strictly under the `gecx-evaluator` Hub SA (`gecxSandboxEvaluator` Custom Role, `--role baseline`, zero app write permissions and zero conversation/Insights read access).
2. Run `cxas --no-input test-tools --app-name <app> --test-file <yaml>` against the deployed ephemeral app.
3. Run `cxas --no-input run --app-name <app> --eval-type all --wait` (avoiding `--eval-type` + `--min-pass-rate` per `WK-001` in `WORKAROUNDS.yaml`).
4. When audio scenarios exist, execute synthetic `Sessions.async_bidi_run_session` checks (`capture_agent_audio=True`).
5. When `evals/goldens/` or `evals/tool_tests/` exist, read `GET /v1beta/<app>/evaluationRuns` directly and assert `totalCount > 0`, `failedCount == 0`, and `errorCount == 0`. Recommend adding evals as flows stabilize, while keeping early spikes without evals non-blocking in CI.
6. Never claim `live-gcp-verified` when zero evaluations ran or when telephony/SIP/SBC/VAIC/DTMF/CCaaS surfaces changed.
