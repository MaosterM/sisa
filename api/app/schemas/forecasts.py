"""Pydantic schemas for Slice 2 Forecast Explorer and grid endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.schemas.common import FreshnessMeta, MenuItemUnit, SisaCamelModel


# --- Forecast Series & Grid Row Schemas ---
class HourlyForecastPoint(SisaCamelModel):
    """Single hourly quantile + Newsvendor prep point."""

    hour: int
    ts_myt: str
    p10: float
    p50: float
    p90: float
    actual: float | None = None
    last_week_actual: float | None = None
    recommended_prep_qty: int
    drivers: list[str] = Field(default_factory=list)


class ForecastSeriesResponse(SisaCamelModel):
    """1-to-7 day hourly forecast series for one outlet x item."""

    outlet_id: str
    item_id: str
    timezone: Literal["Asia/Kuala_Lumpur"] = "Asia/Kuala_Lumpur"
    model_version_id: str
    critical_ratio: float
    is_fallback: bool = False
    freshness: FreshnessMeta
    points: list[HourlyForecastPoint] = Field(default_factory=list)


class ForecastGridRow(SisaCamelModel):
    """Flattened forecast row for paginated Forecast Explorer tables."""

    outlet_id: str
    outlet_code: str
    item_id: str
    item_name: str
    sku_code: str
    station: str
    unit: MenuItemUnit
    target_date: str
    model_version_id: str
    critical_ratio: float
    hour: int
    ts_myt: str
    p10: float
    p50: float
    p90: float
    actual: float | None = None
    last_week_actual: float | None = None
    recommended_prep_qty: int
    drivers: list[str] = Field(default_factory=list)
