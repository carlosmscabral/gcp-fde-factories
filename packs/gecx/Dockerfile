# Runtime container layer for packs/gecx.
# Installs pinned cxas-scrapi==1.11.0 into /opt/gcp-fde/.venv, vendors Apache-2.0
# cxas-agent-foundry scripts into /opt/gecx-foundry/, and copies pack scripts into /opt/gecx-factory/.
# Keeps /opt/gcp-fde, /opt/gecx-foundry, and /opt/gecx-factory root-owned (0555/0444) against agent tampering.
ARG CORE_BASE_IMAGE=core-gcp-fde-base
FROM ${CORE_BASE_IMAGE}

USER root
ARG FINAL_USER=scion
ARG CXAS_VERSION=1.11.0
ARG FOUNDRY_COMMIT=2a9d1cf555e6085b2b5cefd2cd7771a1dcac0c7e
ARG FOUNDRY_TARBALL_SHA256=fbb11baa6e8d0572b0179f1866bd613d8dbf6946bf9aab4555a77e5c05584090

ENV GECX_FOUNDRY_DIR=/opt/gecx-foundry \
    GECX_FACTORY_DIR=/opt/gecx-factory

# Install pinned cxas-scrapi into the isolated Python 3.12 runtime environment.
RUN uv pip install --python "${VIRTUAL_ENV}/bin/python" --no-cache "cxas-scrapi==${CXAS_VERSION}"

# Vendor unmodified Apache-2.0 cxas-agent-foundry scripts, references, and assets at pinned commit + SHA-256 (ADV-M11).
COPY NOTICE "${GECX_FOUNDRY_DIR}/NOTICE"
COPY packs/gecx/toolchain-manifest.json "${GCP_FDE_DIR}/gecx-toolchain-manifest.json"
COPY packs/gecx/scripts/ "${GECX_FACTORY_DIR}/scripts/"
RUN mkdir -p /tmp/foundry-fetch "${GECX_FOUNDRY_DIR}" \
    && curl -fsSL "https://github.com/GoogleCloudPlatform/cxas-scrapi/archive/${FOUNDRY_COMMIT}.tar.gz" -o /tmp/foundry.tar.gz \
    && echo "${FOUNDRY_TARBALL_SHA256}  /tmp/foundry.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/foundry.tar.gz -C /tmp/foundry-fetch --strip-components=1 \
    && cp -r /tmp/foundry-fetch/.agents/skills/cxas-agent-foundry/scripts "${GECX_FOUNDRY_DIR}/scripts" \
    && cp -r /tmp/foundry-fetch/.agents/skills/cxas-agent-foundry/references "${GECX_FOUNDRY_DIR}/references" \
    && cp -r /tmp/foundry-fetch/.agents/skills/cxas-agent-foundry/assets "${GECX_FOUNDRY_DIR}/assets" \
    && rm -rf /tmp/foundry-fetch /tmp/foundry.tar.gz \
    && chmod 0555 "${GECX_FACTORY_DIR}/scripts/"*.sh "${GECX_FACTORY_DIR}/scripts/"*.py \
    && chmod 0444 "${GCP_FDE_DIR}/gecx-toolchain-manifest.json" "${GECX_FOUNDRY_DIR}/NOTICE" \
    && chown -R root:root "${GCP_FDE_DIR}" "${GECX_FOUNDRY_DIR}" "${GECX_FACTORY_DIR}" \
    && chmod -R a+rX,go-w "${GCP_FDE_DIR}" "${GECX_FOUNDRY_DIR}" "${GECX_FACTORY_DIR}" \
    && su -s /bin/sh scion -c 'PATH="/opt/gcp-fde/.venv/bin:$PATH" cxas --help >/dev/null && PATH="/opt/gcp-fde/.venv/bin:$PATH" python3 /opt/gecx-foundry/scripts/gate-check.py --help >/dev/null && PATH="/opt/gcp-fde/.venv/bin:$PATH" python3 /opt/gecx-factory/scripts/sandbox_janitor.py --help >/dev/null && PATH="/opt/gcp-fde/.venv/bin:$PATH" python3 /opt/gecx-factory/scripts/gecx_sandbox_gate.py --help >/dev/null'

USER ${FINAL_USER}
