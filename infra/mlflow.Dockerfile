# --- Base Image & MLflow Installation ---
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Pin sqlalchemy <2.1 so MLflow 2.x SQLite backend avoids 2.1 incompatibilities
RUN pip install --no-cache-dir --upgrade pip \
  && pip install --no-cache-dir "mlflow>=2.17,<3.0" "sqlalchemy>=2.0,<2.1"

# --- Persistent SQLite & Artifact Storage ---
RUN mkdir -p /mlflow/artifacts
WORKDIR /mlflow

# --- Network, Healthcheck & Server Command ---
EXPOSE 5000

HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/health', timeout=3)"]

CMD ["mlflow", "server", "--serve-artifacts", "--artifacts-destination", "/mlflow/artifacts", "--default-artifact-root", "mlflow-artifacts:/", "--backend-store-uri", "sqlite:////mlflow/mlflow.db", "--host", "0.0.0.0", "--port", "5000"]
