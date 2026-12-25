"""Public Prometheus /metrics scrape endpoint for Sisa API."""

from __future__ import annotations

from fastapi import APIRouter, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

# --- Router ---
router = APIRouter(tags=["observability"])


# --- Metrics Route ---
@router.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    """Expose Prometheus text exposition metrics without JWT auth or PII."""
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
