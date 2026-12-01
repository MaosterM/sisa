"""Pydantic schemas for Slice 1 CSV and POS webhook ingestion."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.schemas.common import PosProvider, SisaCamelModel


# --- CSV Data Quality Report Schemas ---
class InvalidReasons(SisaCamelModel):
    """Breakdown of invalid CSV row rejection causes."""

    bad_dates: int = 0
    bad_quantities: int = 0
    bad_prices: int = 0
    missing_required_values: int = 0


class DataQualityReport(SisaCamelModel):
    """CSV validation & ingestion summary matching web/src/types/domain.ts."""

    total_rows: int
    valid_rows: int
    invalid_rows: int
    duplicate_rows: int
    date_span_days: int
    timezone_assumed: Literal["Asia/Kuala_Lumpur", "naive_tz_assumed_myt"]
    unmapped_skus: list[str]
    pos_provider: PosProvider = "csv"
    column_mapping: dict[str, str]
    invalid_reasons: InvalidReasons
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    mapped_outlets: list[str] = Field(default_factory=list)
    min_date_myt: str | None = None
    max_date_myt: str | None = None
    total_units_sold: float = 0.0
    total_revenue_myr: float = 0.0
    is_ready_to_complete: bool = False


# --- POS Webhook Schemas ---
class PosWebhookBatchRequest(SisaCamelModel):
    """POS webhook batch payload accepting vendor-native or canonical events."""

    provider: Literal["storehub", "feedme", "qashier", "loyverse"] = "storehub"
    events: list[dict[str, Any]] = Field(default_factory=list)
    lines: list[dict[str, Any]] | None = None
    receipts: list[dict[str, Any]] | None = None


class PosWebhookError(SisaCamelModel):
    """Per-event rejection detail for POS webhook batches."""

    index: int
    reason: str
    pos_tx_id: str | None = None


class PosWebhookResponse(SisaCamelModel):
    """POS webhook ingestion result summary."""

    accepted_count: int
    deduplicated_count: int
    rejected_count: int
    errors: list[PosWebhookError] = Field(default_factory=list)
