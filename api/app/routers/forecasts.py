"""Slice 2 FastAPI router for Forecast Explorer series and paginated grid."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.core.context import CallerContext, require_roles
from app.db.mongo import get_db
from app.db.redis import get_redis
from app.schemas.common import PaginatedResponse
from app.schemas.forecasts import ForecastGridRow, ForecastSeriesResponse
from app.services.forecast_service import get_forecast_series, get_forecasts_grid

# --- Router ---
router = APIRouter(prefix="/v1/forecasts", tags=["forecasts"])


# --- Forecast Routes ---
@router.get("", response_model=ForecastSeriesResponse)
async def get_forecasts_route(
    caller: Annotated[CallerContext, Depends(require_roles("hq_ops", "ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
    outlet_id: Annotated[str, Query(alias="outletId")],
    item_id: Annotated[str, Query(alias="itemId")],
    start_date: Annotated[str | None, Query(alias="startDate")] = None,
    days: Annotated[int, Query(ge=1, le=7)] = 7,
) -> ForecastSeriesResponse:
    """Return 1-to-7 day hourly quantile + Newsvendor prep forecast series."""
    return await get_forecast_series(
        db=db,
        rds=rds,
        chain_id=caller.chain_id,
        outlet_id=outlet_id,
        item_id=item_id,
        start_date=start_date,
        days=days,
    )


@router.get("/grid", response_model=PaginatedResponse[ForecastGridRow])
async def get_forecasts_grid_route(
    caller: Annotated[CallerContext, Depends(require_roles("hq_ops"))],
    db: Annotated[Any, Depends(get_db)],
    outlet_id: Annotated[str | None, Query(alias="outletId")] = None,
    business_date: Annotated[str | None, Query(alias="businessDate")] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> PaginatedResponse[ForecastGridRow]:
    """Return cursor-paginated hourly forecast grid rows."""
    return await get_forecasts_grid(
        db=db,
        chain_id=caller.chain_id,
        outlet_id=outlet_id,
        business_date=business_date,
        cursor=cursor,
        limit=limit,
    )
