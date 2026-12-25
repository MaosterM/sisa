"""Public /healthz endpoint probing MongoDB, Redis, and MLflow."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from app.config import get_settings
from app.core.time import SISA_TIMEZONE
from app.db.mongo import ping_mongo
from app.db.redis import ping_redis

# --- Router ---
router = APIRouter(tags=["health"])


# --- Response Schema ---
class HealthResponse(BaseModel):
    """Public /healthz payload aligned with PROJECT.md interface contract."""

    status: str
    mongo: str
    redis: str
    mlflow: str
    timezone: str


# --- MLflow Probe Helper ---
async def _ping_mlflow(tracking_uri: str, timeout_s: float = 0.5) -> str:
    """Probe MLflow /health endpoint with short non-blocking timeout."""
    if not tracking_uri.startswith(("http://", "https://")):
        return "ok"
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.get(f"{tracking_uri.rstrip('/')}/health")
            return "ok" if resp.status_code < 400 else "unavailable"
    except Exception:
        return "unavailable"


# --- Health Route ---
@router.get("/healthz", response_model=HealthResponse)
async def healthz(request: Request, response: Response) -> HealthResponse:
    """Return service liveness and live Mongo/Redis/MLflow probe statuses."""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    response.headers["X-Sisa-Release-Color"] = settings.sisa_release_color
    db = getattr(request.app.state, "db", None)
    rds = getattr(request.app.state, "redis", None)

    mongo_status = await ping_mongo(db)
    redis_status = await ping_redis(rds)
    mlflow_status = await _ping_mlflow(settings.mlflow_tracking_uri)

    return HealthResponse(
        status="ok",
        mongo=mongo_status,
        redis=redis_status,
        mlflow=mlflow_status,
        timezone=SISA_TIMEZONE,
    )
