"""Slice 5 unauthenticated public showcase services reading live seeded data."""

from __future__ import annotations

from typing import Any

from app.core.errors import ForbiddenError, NotFoundError
from app.core.time import today_myt_str
from app.schemas.forecasts import ForecastSeriesResponse
from app.schemas.models import PublicModelCardResponse
from app.services.forecast_service import get_forecast_series
from app.services.model_service import get_model_backtests, list_models

# --- Showcase Tenant Constants ---
PUBLIC_CHAIN_ID = "chn_kopi_kawan"
PUBLIC_DEFAULT_OUTLET_ID = "out_bangsar_01"
PUBLIC_DEFAULT_ITEM_ID = "itm_curry_puff"
PUBLIC_SAMPLE_DAYS = 1


# --- Public Service Functions ---
async def get_public_sample_forecast(
    db: Any,
    rds: Any,
    outlet_id: str = PUBLIC_DEFAULT_OUTLET_ID,
    item_id: str = PUBLIC_DEFAULT_ITEM_ID,
    days: int = PUBLIC_SAMPLE_DAYS,
) -> ForecastSeriesResponse:
    """Serve strictly the curated chn_kopi_kawan showcase forecast sample without auth."""
    # --- Curated Public Showcase Allowlist Guard ---
    # Prevent unauthenticated enumeration of other outlets, SKUs, or 7-day actuals
    if (
        outlet_id != PUBLIC_DEFAULT_OUTLET_ID
        or item_id != PUBLIC_DEFAULT_ITEM_ID
        or days != PUBLIC_SAMPLE_DAYS
    ):
        raise ForbiddenError(
            detail="Public sample forecast is restricted to the curated showcase sample",
            code="PUBLIC_SAMPLE_RESTRICTED",
        )

    today_str = today_myt_str()
    series = await get_forecast_series(
        db=db,
        rds=rds,
        chain_id=PUBLIC_CHAIN_ID,
        outlet_id=outlet_id,
        item_id=item_id,
        start_date=today_str,
        days=days,
    )
    if series.points:
        return series

    # If today's date has no seeded forecasts yet, fall back to latest horizon_day=1 forecast
    latest_doc = await db["forecasts"].find_one(
        {
            "chain_id": PUBLIC_CHAIN_ID,
            "outlet_id": outlet_id,
            "item_id": item_id,
            "horizon_day": 1,
        },
        sort=[("target_date", -1), ("run_date", -1)],
    )
    if latest_doc is None:
        latest_doc = await db["forecasts"].find_one(
            {
                "chain_id": PUBLIC_CHAIN_ID,
                "outlet_id": outlet_id,
                "item_id": item_id,
            },
            sort=[("target_date", -1), ("run_date", -1)],
        )
    if latest_doc is None:
        raise NotFoundError(
            detail="No seeded public sample forecast available in MongoDB",
            code="PUBLIC_FORECAST_UNAVAILABLE",
        )

    return await get_forecast_series(
        db=db,
        rds=rds,
        chain_id=PUBLIC_CHAIN_ID,
        outlet_id=outlet_id,
        item_id=item_id,
        start_date=str(latest_doc["target_date"]),
        days=days,
    )


async def get_public_model_card(db: Any) -> PublicModelCardResponse:
    """Serve live chn_kopi_kawan / __global__ champion and backtest evidence."""
    models_resp = await list_models(db=db, chain_id=PUBLIC_CHAIN_ID)
    if not models_resp.versions or not models_resp.champion_model_id:
        raise NotFoundError(
            detail="No model versions available for public model card",
            code="MODEL_NOT_FOUND",
        )

    champion = next(
        (v for v in models_resp.versions if v.model_version_id == models_resp.champion_model_id),
        models_resp.versions[0],
    )
    backtests = await get_model_backtests(
        db=db,
        chain_id=PUBLIC_CHAIN_ID,
        model_version_id=champion.model_version_id,
    )
    return PublicModelCardResponse(
        champion=champion,
        versions=models_resp.versions,
        folds=backtests.folds,
        drift=backtests.drift,
    )
