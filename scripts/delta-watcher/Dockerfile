# Non-root container image for the Provider-Agnostic External Delta Watcher (Cloud Run).
# Uses Python 3.12 standard library only with immutable digest pinning and read-only root-owned app files.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    PORT=8080

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin watcher

WORKDIR /app
COPY --chown=root:root adapters /app/adapters
COPY --chown=root:root intake_models.py intake_filter.py http_retry.py state_store.py hub_notifier.py watcher.py server.py /app/
RUN chmod -R a+rX,go-w /app && chmod 0555 /app/server.py /app/watcher.py

USER watcher
EXPOSE 8080

CMD ["python3", "/app/server.py"]
