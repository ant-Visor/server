FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Application code (./app) is bind-mounted read-only at /app/app by compose.

EXPOSE 8090
CMD ["uvicorn", "app.orchestrator:app", "--host", "0.0.0.0", "--port", "8090"]
