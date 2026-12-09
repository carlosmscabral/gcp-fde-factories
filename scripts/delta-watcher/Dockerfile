# Non-root Cloud Run v2 Job image for the Portable External Delta Watcher (ADR-018, P-7).
# Uses Python 3.12 standard library only with immutable digest pinning and read-only root-owned files.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin watcher

WORKDIR /app
COPY --chown=root:root intake_models.py intake_filter.py runtime_io.py github.py watcher.py /app/
RUN chmod -R a+rX,go-w /app && chmod 0555 /app/watcher.py

USER watcher

CMD ["python3", "/app/watcher.py"]
