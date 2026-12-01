"""Pydantic schemas for Slice 4 waste logging and savings summary."""

from __future__ import annotations

from pydantic import Field

from app.schemas.common import SisaCamelModel, WasteReason


# --- Waste Log & Summary Schemas ---
class WasteLogCreateRequest(SisaCamelModel):
    """Input payload for POST /v1/waste-logs (myrLoss is computed server-side)."""

    outlet_id: str
    item_id: str
    qty_units: int = Field(ge=1, le=100_000)
    kg: float | None = Field(default=None, gt=0)
    reason: WasteReason
    notes: str | None = Field(default=None, max_length=500)
    business_date: str | None = None
    idempotency_key: str | None = None


class WasteLogEntry(SisaCamelModel):
    """Persisted waste entry matching web/src/types/domain.ts."""

    waste_log_id: str
    outlet_id: str
    item_id: str
    item_name: str | None = None
    station: str | None = None
    business_date: str
    kg: float
    qty_units: int
    unit_cost_myr_snapshot: float | None = None
    myr_loss: float
    reason: WasteReason
    notes: str | None = None
    logged_at: str
    idempotency_key: str | None = None


class WasteReasonSummary(SisaCamelModel):
    """Aggregated waste totals per waste reason."""

    reason: WasteReason
    label: str
    kg: float
    myr_loss: float
    entry_count: int


class WasteDaySummary(SisaCamelModel):
    """Daily waste aggregation bucket."""

    business_date: str
    kg: float
    myr_loss: float
    entry_count: int


class WasteSummaryResponse(SisaCamelModel):
    """Weekly/windowed waste and Newsvendor savings summary."""

    outlet_id: str | None = None
    days: int
    start_date: str
    end_date: str
    total_kg: float
    total_myr_loss: float
    estimated_savings_myr: float
    avoided_stockout_count: int
    entry_count: int
    top_reason: WasteReason | None = None
    by_reason: list[WasteReasonSummary]
    by_day: list[WasteDaySummary]
