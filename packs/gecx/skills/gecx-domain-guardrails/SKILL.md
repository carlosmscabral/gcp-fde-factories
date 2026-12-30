---
name: gecx-domain-guardrails
description: Distilled Google Cloud CX Agent Studio (GECX / CES) engineering guardrails backed by public sources and canary proofs. Use when editing, reviewing, evaluating, or deploying CX Agent Studio apps, tools, callbacks, or audio evaluations.
---

# GECX Domain Guardrails

## 1. Staging Bucket Requirement for Audio Evaluations
- Set `audioRecordingConfig.gcsBucket` in `app.json` to the Sandbox staging bucket from `environment.sandbox.json` during Sandbox pushes.
- Confirm the CES Service Agent holds `roles/storage.objectUser` on that bucket so `cxas push` exits cleanly without warnings.
- source: https://cloud.google.com/customer-engagement-ai/conversational-agents/ps/reference/rest

## 2. Deterministic Callbacks vs. LLM Prompting
- Implement strict state transitions, silence counters, session-start greetings, and deterministic escalation payloads in `before_model_callbacks` rather than relying solely on prompt prose.
- Provide matching `evals/callback_tests/tests/<agent>/<type>/<name>/test.py` tests and sync them via `sync-callbacks.py --from-local` before running `cxas test-callbacks`.
- source: https://github.com/GoogleCloudPlatform/cxas-scrapi/tree/34223288c6301a113f20412376724c4e03abdd22/.agents/skills/cxas-agent-foundry

## 3. Zero-PII Sandbox and Evaluation Hygiene
- Never use predefined `roles/ces.*` for factory agents because all 11 predefined roles include `contactcenterinsights.*` and `ces.conversations.*` permissions.
- Keep `evals/` 100% synthetic. Recommend adding `evals/goldens/` and `evals/tool_tests/` as flows stabilize, while keeping absent evals non-blocking on early spikes (once evals exist on `main`, modifying or deleting them requires SHA-bound maintainer `APPROVED` review).
- source: https://cloud.google.com/iam/docs/understanding-roles

## 4. Telephony Boundary Honesty
- Classify changes touching SIP trunks, SBCs, AudioCodes VAIC, carrier 8 kHz audio, DTMF signaling, or live CCaaS handoff as `not-verifiable-in-sandbox`.
- Pilot 1 validates text evaluations and synthetic `Sessions.async_bidi_run_session` audio only.
- source: https://github.com/GoogleCloudPlatform/cxas-scrapi

## 5. Runtime State, Security, and Session Traps Outside `cxas lint`
- Declare every client `SessionInput.variables` key in `app.json` (`variableDeclarations`), declare IDs and postal codes as `STRING` (`NUMBER` arrives as Python `float` such as `94107.0`), and compare boolean flags with `.lower() == "true"` (`"false"` is truthy).
- Assign one writer tool per session variable because `App.toolExecutionMode` defaults to `PARALLEL` with a shared `ToolContext` (`cxas-scrapi 1.12.0` `V105` emits `WARNING` and exits `0` by default).
- Treat `VpcScSettings.allowedOrigins` as exact-origin allowlisting for OpenAPI tools only. It does not cover Python tool direct HTTP egress.
- Send `variables` and `text` as separate `SessionInput` items (`oneof input_type`), send `SessionConfig` first on `BidiRunSession`, and half-close after `EndSession`.
- Set `ChannelProfile.disableBargeInControl` instead of deprecated `BargeInConfig.disableBargeIn`, and use `Part.from_customized_response(..., disable_barge_in=True)` for per-turn locks.
- Verify matching-region Cloud DLP templates and CES service-agent IAM roles in staging because missing templates (`NOT_FOUND`) or missing IAM (`PERMISSION_DENIED`) fail open and store raw PII unredacted.
- Treat `RedactionConfig` as persistence-only redaction for logs, history, and audio. Inject sensitive variables deterministically via `context.variables.get()`, `$context.variables`, or `before_tool_callback` instead of referencing them in instructions.
- source: https://docs.cloud.google.com/customer-engagement-ai/conversational-agents/ps/reference/rpc/google.cloud.ces.v1
- source: https://docs.cloud.google.com/gemini-enterprise-cx/cx-agent-studio/redaction
- source: https://docs.cloud.google.com/gemini-enterprise-cx/cx-agent-studio/variable
- source: https://ces.googleapis.com/$discovery/rest?version=v1
- source: https://github.com/GoogleCloudPlatform/cxas-scrapi/blob/34223288c6301a113f20412376724c4e03abdd22/.agents/skills/cxas-agent-foundry/references/callback-api.md
