"""Pydantic schemas for Slice 2 Today Prep checklist and checkoffs."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.schemas.common import FreshnessMeta, PrepTaskStatus, SisaCamelModel


# --- Prep Task & Today Checklist Schemas ---
class PrepTask(SisaCamelModel):
    """Single station/hour prep recommendation and completion state."""

    task_id: str
    outlet_id: str
    item_id: str
    item_name: str
    station: str
    hour: int
    recommended_prep_qty: int
    p10: float
    p50: float
    p90: float
    critical_ratio: float
    drivers: list[str] = Field(default_factory=list)
    status: PrepTaskStatus = "pending"
    actual_prepped_qty: int | None = None
    updated_at: str | None = None
    idempotency_key: str | None = None


class PrepTodayResponse(SisaCamelModel):
    """Today kitchen prep response aligned with web/src/types/domain.ts."""

    outlet_id: str
    business_date: str
    timezone: Literal["Asia/Kuala_Lumpur"] = "Asia/Kuala_Lumpur"
    model_version_id: str
    is_fallback: bool = False
    freshness: FreshnessMeta
    tasks: list[PrepTask] = Field(default_factory=list)


class PrepTaskPatchRequest(SisaCamelModel):
    """Supervisor checkoff update payload for PATCH /v1/prep/tasks/{taskId}."""

    outlet_id: str | None = None
    business_date: str | None = None
    status: PrepTaskStatus | None = None
    actual_prepped_qty: int | None = Field(default=None, ge=0)
    idempotency_key: str | None = None
