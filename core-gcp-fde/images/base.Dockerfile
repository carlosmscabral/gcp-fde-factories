# Core FDE factory base container image.
# Supports either python:3.12-slim-bookworm (lean CI, FINAL_USER=scion) or an upstream
# Scion harness base (scion-antigravity / scion-claude on Debian Trixie, FINAL_USER=root
# so sciontool init PID 1 can configure metadata interception and drop privileges to scion).
# Packages /opt/gcp-fde/ (0-token Kaizen collector, brownfield scanner, Verdict verifier, schemas).
ARG BASE_IMAGE=python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
FROM ghcr.io/astral-sh/uv:0.6.14@sha256:3362a526af7eca2fcd8604e6a07e873fb6e4286d8837cb753503558ce1213664 AS uv_bin
FROM ${BASE_IMAGE}

USER root
ARG FINAL_USER=scion
ARG GIT_LFS_VERSION=3.8.1
ARG GIT_LFS_SHA256_AMD64=e72cf723a4a660438862282e8aecf3885fc8123e88bfcad534cf6b941a354b75
ARG GIT_LFS_SHA256_ARM64=67895dd77b63329796bc5efdd47b57f218e1f7b98717ebaf936a8238dbcaec0f
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HUSKY=0 \
    GCP_FDE_DIR=/opt/gcp-fde \
    PYTHONPATH=/opt/gcp-fde \
    UV_PYTHON_INSTALL_DIR=/opt/gcp-fde/python \
    VIRTUAL_ENV=/opt/gcp-fde/.venv \
    PATH="/opt/gcp-fde/.venv/bin:${PATH}"

# Install minimal APT tools without overwriting pre-installed Scion binaries (Chainguard git >= 2.55 and gh).
# Debian git-lfs depends on distro git (2.47.3 on Trixie), which overwrites Scion's vendored /usr/bin/git.
# Install git-lfs from the pinned upstream tarball with SHA-256 verification and verify git version fail-closed.
# Neutralize repo-level Git hooks via core.hooksPath=/dev/null while keeping LFS filters and npm scripts active.
RUN set -eu; \
    PRE_GIT_VER=""; \
    if command -v git >/dev/null 2>&1; then PRE_GIT_VER="$(git --version)"; fi; \
    EXTRA_PKGS=""; \
    command -v gh >/dev/null 2>&1 || EXTRA_PKGS="${EXTRA_PKGS} gh"; \
    command -v git >/dev/null 2>&1 || EXTRA_PKGS="${EXTRA_PKGS} git"; \
    apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      jq \
      python3-yaml \
      ${EXTRA_PKGS} \
    && ARCH="$(dpkg --print-architecture)" \
    && case "${ARCH}" in \
         amd64) LFS_SHA="${GIT_LFS_SHA256_AMD64}" ;; \
         arm64) LFS_SHA="${GIT_LFS_SHA256_ARM64}" ;; \
         *) echo "Unsupported architecture for git-lfs: ${ARCH}" >&2; exit 1 ;; \
       esac \
    && TMP_LFS="$(mktemp -d)" \
    && curl -fsSL "https://github.com/git-lfs/git-lfs/releases/download/v${GIT_LFS_VERSION}/git-lfs-linux-${ARCH}-v${GIT_LFS_VERSION}.tar.gz" -o "${TMP_LFS}/git-lfs.tar.gz" \
    && echo "${LFS_SHA}  ${TMP_LFS}/git-lfs.tar.gz" | sha256sum -c - \
    && tar -xzf "${TMP_LFS}/git-lfs.tar.gz" -C "${TMP_LFS}" "git-lfs-${GIT_LFS_VERSION}/git-lfs" \
    && install -o root -g root -m 0755 "${TMP_LFS}/git-lfs-${GIT_LFS_VERSION}/git-lfs" /usr/local/bin/git-lfs \
    && rm -rf "${TMP_LFS}" \
    && if [ -n "${PRE_GIT_VER}" ]; then \
         CUR_GIT_VER="$(git --version)"; \
         [ "${CUR_GIT_VER}" = "${PRE_GIT_VER}" ] || { echo "ERROR: apt overwrote pre-installed git (${PRE_GIT_VER} -> ${CUR_GIT_VER})" >&2; exit 1; }; \
       fi \
    && if command -v sciontool >/dev/null 2>&1; then \
         GIT_VER="$(git --version | sed -n 's/^git version \([0-9][0-9.]*\).*/\1/p')"; \
         [ -n "${GIT_VER}" ] && dpkg --compare-versions "${GIT_VER}" ge 2.48.0 || { echo "ERROR: Scion harness base requires git >= 2.48.0, found '${GIT_VER:-unknown}'" >&2; exit 1; }; \
       fi \
    && git config --system core.hooksPath /dev/null \
    && git lfs install --system --skip-repo \
    && rm -rf /var/lib/apt/lists/*

# Ensure the non-root scion user (UID 1000) exists when built on top of a plain Debian Python image.
RUN id -u scion >/dev/null 2>&1 || useradd --uid 1000 --create-home --shell /bin/bash scion

# Install pinned uv binary without requiring system pip (Debian Trixie Scion bases omit pip).
COPY --from=uv_bin /uv /uvx /usr/local/bin/

# Create a dedicated Python 3.12 venv and install pinned core schema validation libraries.
RUN mkdir -p "${GCP_FDE_DIR}" \
    && uv venv --python 3.12 "${VIRTUAL_ENV}" \
    && uv pip install --python "${VIRTUAL_ENV}/bin/python" --no-cache \
       PyYAML==6.0.4 jsonschema==4.23.0 pytest==9.2.0

# Package reusable Layer 1 0-token tools (Kaizen collector, brownfield scanner, interview bank, verifier, schemas).
COPY core-gcp-fde/scripts/ "${GCP_FDE_DIR}/"
COPY core-gcp-fde/data/ "${GCP_FDE_DIR}/data/"
COPY scripts/lib/ "${GCP_FDE_DIR}/scripts/lib/"
COPY scripts/verify-verdict.py "${GCP_FDE_DIR}/verify-verdict.py"
COPY schemas/ "${GCP_FDE_DIR}/schemas/"
COPY WORKAROUNDS.yaml "${GCP_FDE_DIR}/WORKAROUNDS.yaml"
# Ship the pinned model catalog so the in-image cross-model gate resolves tier aliases (ADR-025).
COPY compat.yaml "${GCP_FDE_DIR}/compat.yaml"
# Persist /opt/gcp-fde/.venv/bin on PATH across bash AND zsh login/interactive shells so /etc/profile
# and /etc/zsh/zprofile never hide PyYAML/pytest inside Scion tmux panes, zsh, or bash -lc (HC14-F2, HC15-F1).
RUN printf 'export VIRTUAL_ENV=/opt/gcp-fde/.venv\nexport PATH="/opt/gcp-fde/.venv/bin:$PATH"\n' > /etc/profile.d/gcp-fde.sh \
    && chmod 0644 /etc/profile.d/gcp-fde.sh \
    && if [ -f /etc/bash.bashrc ] && ! grep -q '/opt/gcp-fde/.venv/bin' /etc/bash.bashrc; then \
         printf '\n# Persist core-gcp-fde venv on interactive bash shells (HC14-F2)\nexport PATH="/opt/gcp-fde/.venv/bin:$PATH"\n' >> /etc/bash.bashrc; \
       fi \
    && mkdir -p /etc/zsh \
    && for zf in /etc/zsh/zshenv /etc/zsh/zprofile; do \
         if ! grep -qs '/opt/gcp-fde/.venv/bin' "$zf"; then \
           printf '\n# Persist core-gcp-fde venv on zsh shells (HC15-F1)\nexport VIRTUAL_ENV=/opt/gcp-fde/.venv\nexport PATH="/opt/gcp-fde/.venv/bin:$PATH"\n' >> "$zf"; \
         fi; \
       done \
    && chmod 0555 "${GCP_FDE_DIR}/ci_verdict_checks.py" "${GCP_FDE_DIR}/kaizen_collect.py" "${GCP_FDE_DIR}/pr_unit_economics.py" "${GCP_FDE_DIR}/factory_onboard.py" "${GCP_FDE_DIR}/verify-verdict.py" \
    && chown -R root:root "${GCP_FDE_DIR}" \
    && chmod -R a+rX,go-w "${GCP_FDE_DIR}" \
    && su -l scion -c 'gh --version >/dev/null && git lfs version >/dev/null && python3 -c "import yaml" && pytest --version >/dev/null && python3 /opt/gcp-fde/ci_verdict_checks.py --help >/dev/null && python3 /opt/gcp-fde/kaizen_collect.py --help >/dev/null && python3 /opt/gcp-fde/pr_unit_economics.py --help >/dev/null && python3 /opt/gcp-fde/factory_onboard.py --help >/dev/null' \
    && su -s /bin/bash -l scion -c 'python3 -c "import yaml" && pytest --version >/dev/null' \
    && su -s /bin/sh scion -c '/usr/bin/python3 -c "import yaml"'

USER ${FINAL_USER}
