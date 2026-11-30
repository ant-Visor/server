# Worker runtime image: Python + dependencies only.
# The skeleton code is NOT copied in; it is bind-mounted read-only at /app/skeleton,
# together with the per-user data/ and modules/ directories.
# Rebuild only when skeleton/requirements.txt changes.
# The `skeleton` build context is provided by compose (additional_contexts).
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY --from=skeleton requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt \
    && useradd --create-home --uid 10001 ub

USER ub
HEALTHCHECK --interval=10s --timeout=3s --start-period=180s --retries=3 \
  CMD ["python", "-S", "-c", "from pathlib import Path; raise SystemExit(0 if Path('/tmp/ub-ready').is_file() else 1)"]
CMD ["python", "-m", "skeleton"]
