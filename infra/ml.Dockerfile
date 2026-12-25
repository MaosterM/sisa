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

# --- ML Package Installation (/app/ml) ---
COPY ml /app/ml

# Install sisa_features, sisa_ml, Pandera, OpenTelemetry, and Prometheus dependencies
RUN pip install --no-cache-dir --upgrade pip \
  && pip install --no-cache-dir -e /app/ml

WORKDIR /app/ml

# --- Bootstrap Entrypoint ---
CMD ["python", "-m", "sisa_ml.bootstrap"]
