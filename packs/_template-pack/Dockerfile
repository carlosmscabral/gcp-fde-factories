# Skeleton runtime Dockerfile for a new Google Cloud FDE Factory Pack.
# Supports FINAL_USER=scion (CI runtime) and FINAL_USER=root (Scion harness PID 1 privilege drop, ADR-004).
ARG CORE_BASE_IMAGE=core-gcp-fde-base:0.8.0
FROM ${CORE_BASE_IMAGE}

ARG FINAL_USER=scion
USER scion
RUN python3 --version
USER ${FINAL_USER}
