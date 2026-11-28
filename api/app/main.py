"""FastAPI entrypoint for Sisa API (Milestone M1 skeleton)."""

from fastapi import FastAPI
from pydantic import BaseModel

# --- Operational Constants ---
SISA_TIMEZONE = "Asia/Kuala_Lumpur"  # Fixed MYT timezone (UTC+8, zero DST)


# --- Health Response Schema ---
class HealthResponse(BaseModel):
    """Public /healthz payload aligned with PROJECT.md interface contract."""

    status: str
    mongo: str
    redis: str
    mlflow: str
    timezone: str


# --- FastAPI Application ---
app = FastAPI(title="Sisa API", version="0.1.0")


@app.get("/healthz", response_model=HealthResponse, tags=["health"])
async def healthz() -> HealthResponse:
    """Return service health stub (M3 wires live MongoDB, Redis, and MLflow probes)."""
    return HealthResponse(
        status="ok",
        mongo="stub",  # M3 replaces with pymongo.AsyncMongoClient admin ping
        redis="stub",  # M3 replaces with Redis ping
        mlflow="stub",  # M3 replaces with MLflow /health probe
        timezone=SISA_TIMEZONE,
    )
