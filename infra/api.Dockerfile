# --- Base Image & System Dependencies ---
FROM python:3.12-slim

# Install OpenMP runtime required by LightGBM wheels on slim Debian images
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    ca-certificates \
  && rm -rf /var/lib/apt/lists/*

# --- Environment & Workspace ---
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# --- Python Package Installation (/app/ml + /app/api) ---
COPY ml /app/ml
COPY api /app/api

# Install FastAPI, ARQ, Pandera, OpenTelemetry, and Prometheus dependencies
RUN pip install --no-cache-dir --upgrade pip \
  && pip install --no-cache-dir -e /app/ml -e /app/api

WORKDIR /app/api

# --- Network Ports, Healthcheck & Runtime ---
# 8000: FastAPI HTTP + /metrics; 9101: ARQ worker Prometheus exporter
EXPOSE 8000 9101

HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
