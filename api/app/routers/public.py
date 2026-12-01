"""Slice 5 unauthenticated FastAPI router for public sample forecast and model card."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.db.mongo import get_db
from app.db.redis import get_redis
from app.schemas.forecasts import ForecastSeriesResponse
from app.schemas.models import PublicModelCardResponse
from app.services.public_service import (
    PUBLIC_DEFAULT_ITEM_ID,
    PUBLIC_DEFAULT_OUTLET_ID,
    get_public_model_card,
    get_public_sample_forecast,
)

# --- Router ---
router = APIRouter(prefix="/v1/public", tags=["public"])


# --- Public Showcase Routes ---
@router.get("/sample-forecast", response_model=ForecastSeriesResponse)
async def get_public_sample_forecast_route(
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
    outlet_id: Annotated[str, Query(alias="outletId")] = PUBLIC_DEFAULT_OUTLET_ID,
    item_id: Annotated[str, Query(alias="itemId")] = PUBLIC_DEFAULT_ITEM_ID,
    days: Annotated[int, Query(ge=1, le=7)] = 1,
) -> ForecastSeriesResponse:
    """Return live seeded sample forecast series without caller auth headers."""
    return await get_public_sample_forecast(
        db=db,
        rds=rds,
        outlet_id=outlet_id,
        item_id=item_id,
        days=days,
    )


@router.get("/model-card", response_model=PublicModelCardResponse)
async def get_public_model_card_route(
    db: Annotated[Any, Depends(get_db)],
) -> PublicModelCardResponse:
    """Return live champion model card and rolling backtest folds without auth headers."""
    return await get_public_model_card(db=db)
