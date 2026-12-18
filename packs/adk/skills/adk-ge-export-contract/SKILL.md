---
name: adk-ge-export-contract
description: Deterministic Gemini Enterprise (GE App) export and registration contract supporting Vertex AI Agent Engine and A2A v0.3.0 modes. Use when the repository opts into Gemini Enterprise via ge_manifest.json or exports an ADK agent for GE App registration.
---

# Gemini Enterprise (`GE App`) Export Contract (Optional)

NOTE: Gemini Enterprise registration (`ge_manifest.json`) and Vertex AI Agent Engine (`ReasoningEngine`) are strictly optional for `packs/adk`. Apply this contract only when the repository opts into Gemini Enterprise via `ge_manifest.json`.

## 1. Dual Registration Modes (`Discovery Engine v1alpha`)
- Support two explicit `export_mode` targets in `ge_manifest.json`, validated against `schemas/ge-export.schema.json`:
  - **`agent_engine`:** emits `adkAgentDefinition.provisionedReasoningEngine.reasoningEngine` targeting an optional Vertex AI Agent Engine resource. Never emit undefined `toolSettings`.
  - **`a2a`:** emits a valid A2A `v0.3.0` `AgentCard` (including mandatory `tags` per skill) and wraps it in `a2aAgentDefinition.jsonAgentCard` for Cloud Run, GKE, or custom HTTPS endpoints.
- Use `https://{endpoint_prefix}discoveryengine.googleapis.com/v1alpha/projects/{project_id}/locations/{location}/collections/default_collection/engines/{app_id}/assistants/{assistant_id}/agents` where `endpoint_prefix` matches `location` (`""` for `global`, `"us-"` for `us`, `"eu-"` for `eu`).
- source: https://cloud.google.com/agentspace/docs/register-agents

## 2. Deterministic Bundle Export and OAuth Contracts
- When `ge_manifest.json` is present, run `python3 /opt/adk-factory/ge_export.py export --manifest ge_manifest.json --out dist/ge-export` on every PR.
- Use `authorizationConfig.toolAuthorizations` for `agent_engine` tool OAuth and `authorizationConfig.agentAuthorization` for `a2a` invocation OAuth.
- For Google end-user OAuth (`serverSideOauth2`), register both `https://vertexaisearch.cloud.google.com/oauth-redirect` and `https://vertexaisearch.cloud.google.com/static/oauth/oauth.html`, include `access_type=offline` in `authorizationUri` (missing returns HTTP `400`), and create one `authorizations` resource per registered agent.
- Read end-user OAuth tokens via `tool_context.state["temp:<auth_id>"]` (on `google-cloud-aiplatform >= 2.0.1`), or pass `external_access_token_key` on built-in Google toolsets.
- For cross-project ADK agents, grant `roles/discoveryengine.serviceAgent` to `service-<GE_APP_PROJECT_NUMBER>@gcp-sa-discoveryengine.iam.gserviceaccount.com` in the agent project.
- Never embed client secrets, OAuth tokens, or real user PII in `ge_manifest.json` or exported bundles.
- source: https://google.github.io/adk-docs/a2a/
- source: https://docs.cloud.google.com/gemini/enterprise/docs/register-and-manage-an-adk-agent
- source: https://docs.cloud.google.com/gemini/enterprise/docs/configure-cross-project-adk-agents

## 3. Sandbox Registration Quota, License Preflight, and Production Promotion Boundary
- Run `python3 /opt/adk-factory/ge_export.py preflight --manifest ge_manifest.json` before calling `register` or `patch`. If the Sandbox project has zero active `licenseConfigs` or disabled `default_user_store` auto-registration (exit code `2`), deliver `dist/ge-export/` cleanly without retrying `agents:create`.
- Prefer `ge_export.py patch --agent-name <sandbox-agent>` over per-PR `POST` creation to avoid Gemini Enterprise daily agent-creation `HTTP 429` quotas.
- Allow `adk-deployer` to register or patch `[CI]` agents strictly inside the disposable Sandbox project (`project_id == --sandbox-project`).
- Promote DEV, HML, and PRD Gemini Enterprise registrations exclusively via customer CI/CD with WIF (using a licensed principal or dedicated seated SA) after human PR approval.
- source: https://cloud.google.com/agentspace/docs/register-agents
