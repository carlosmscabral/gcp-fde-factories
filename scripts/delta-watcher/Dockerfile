# Non-root container image for the Provider-Agnostic External Delta Watcher (Cloud Run).
# Uses Python 3.12 standard library only with immutable digest pinning and read-only root-owned app files.
FROM python:3.15-slim-bookworm@sha256:498829c717b1e59fc42f0e7865eafe4e04ca0f70a3769d4ae70ba218df54507c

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
