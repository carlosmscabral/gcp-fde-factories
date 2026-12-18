# Runtime container layer for packs/adk (ADK 2.16.1 + google-agents-cli 1.18.0 + Gemini Enterprise export).
# Pins verified co-installable via `uv pip compile --python-version 3.12`.
# Keeps /opt/gcp-fde and /opt/adk-factory root-owned (0555/0444) so agent containers cannot tamper with gates.
ARG CORE_BASE_IMAGE=core-gcp-fde-base
FROM ${CORE_BASE_IMAGE}

USER root
ARG FINAL_USER=scion
ARG ADK_VERSION=2.16.1
ARG AIPLATFORM_VERSION=2.10.0
ARG A2A_SDK_VERSION=1.3.1
ARG AGENTS_CLI_VERSION=1.18.0
ARG FASTAPI_VERSION=0.141.0
ARG PYTEST_VERSION=9.2.0

# Disable google-agents-cli telemetry, project-root extension command overrides (PR3-01), and background npx skills drift checks (F-07, WK-010).
ENV ADK_FACTORY_DIR=/opt/adk-factory \
    AGENTS_CLI_TELEMETRY=0 \
    AGENTS_CLI_DISABLE_OVERRIDES=1 \
    BUILD_ID=scion

# Install resolved ADK runtime with [eval,a2a,mcp] extras, google-agents-cli, Agent Platform adapter, Vertex AI SDK, and test tools.
RUN uv pip install --python "${VIRTUAL_ENV}/bin/python" --no-cache \
      "google-adk[eval,a2a,mcp]==${ADK_VERSION}" \
      "google-cloud-aiplatform==${AIPLATFORM_VERSION}" \
      "google-cloud-agentplatform[agent-engines]==${AIPLATFORM_VERSION}" \
      "fastapi==${FASTAPI_VERSION}" \
      "a2a-sdk==${A2A_SDK_VERSION}" \
      "google-agents-cli==${AGENTS_CLI_VERSION}" \
      "pytest==${PYTEST_VERSION}"

# Package ADK verification gate, GE exporter, Janitor, and toolchain manifest.
COPY packs/adk/scripts/ "${ADK_FACTORY_DIR}/"
COPY packs/adk/toolchain-manifest.json "${GCP_FDE_DIR}/adk-toolchain-manifest.json"
COPY NOTICE "${ADK_FACTORY_DIR}/NOTICE"
RUN chmod 0555 "${ADK_FACTORY_DIR}/ge_export.py" "${ADK_FACTORY_DIR}/adk_sandbox_gate.py" \
      "${ADK_FACTORY_DIR}/adk-eval-runner.sh" "${ADK_FACTORY_DIR}/sandbox_janitor.py" \
    && chmod 0444 "${GCP_FDE_DIR}/adk-toolchain-manifest.json" "${ADK_FACTORY_DIR}/NOTICE" \
    && chown -R root:root "${GCP_FDE_DIR}" "${ADK_FACTORY_DIR}" \
    && chmod -R a+rX,go-w "${GCP_FDE_DIR}" "${ADK_FACTORY_DIR}" \
    && su -s /bin/sh scion -c 'PATH="/opt/gcp-fde/.venv/bin:$PATH" adk --version >/dev/null && PATH="/opt/gcp-fde/.venv/bin:$PATH" adk eval --help >/dev/null && PATH="/opt/gcp-fde/.venv/bin:$PATH" python3 -c "import mcp, uvicorn; from google.adk.tools.mcp_tool import McpToolset" && PATH="/opt/gcp-fde/.venv/bin:$PATH" agents-cli --version >/dev/null && PATH="/opt/gcp-fde/.venv/bin:$PATH" agents-cli eval run --help >/dev/null && PATH="/opt/gcp-fde/.venv/bin:$PATH" python3 /opt/adk-factory/adk_sandbox_gate.py --help >/dev/null && PATH="/opt/gcp-fde/.venv/bin:$PATH" python3 /opt/adk-factory/ge_export.py --help >/dev/null && PATH="/opt/gcp-fde/.venv/bin:$PATH" python3 /opt/adk-factory/sandbox_janitor.py --help >/dev/null'

USER ${FINAL_USER}
