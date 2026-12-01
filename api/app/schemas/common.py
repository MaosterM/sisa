"""Shared Pydantic v2 camelCase schemas and domain literal types."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

# --- Shared Domain Literals ---
WeekendPattern = Literal["SAT_SUN", "FRI_SAT"]
SchoolGroup = Literal["A", "B"]
HalalStatus = Literal["halal_certified", "muslim_friendly", "non_halal"]
PosProvider = Literal["storehub", "feedme", "qashier", "loyverse", "csv"]
MenuItemUnit = Literal["pcs", "cups", "portions", "bowls"]
PrepTaskStatus = Literal["pending", "completed", "skipped"]
WasteReason = Literal[
    "end_of_day_unsold",
    "burnt_spoiled",
    "over_prepped",
    "quality_reject",
    "other",
]
ModelAlgorithm = Literal["seasonal_naive", "ets", "lgbm_quantile"]
ModelStatus = Literal["champion", "challenger", "archived"]
FreshnessStatus = Literal[
    "READY",
    "FALLBACK_PRIOR_HORIZON",
    "FALLBACK_SHIFTED_DAY",
    "CLIENT_OFFLINE_CACHE",
]


# --- Base CamelCase Model ---
class SisaCamelModel(BaseModel):
    """Base model automatically converting snake_case attributes to camelCase JSON."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


# --- Pagination & Freshness Schemas ---
class PageInfo(SisaCamelModel):
    """Cursor pagination metadata."""

    next_cursor: str | None = None
    has_more: bool
    limit: int


class PaginatedResponse[T](SisaCamelModel):
    """Generic cursor-paginated response envelope."""

    items: list[T]
    page_info: PageInfo


class FreshnessBanner(SisaCamelModel):
    """User-facing staleness warning banner."""

    severity: Literal["warning", "info"]
    title: str
    message: str


class FreshnessMeta(SisaCamelModel):
    """Forecast freshness state matching web/src/types/domain.ts."""

    status: FreshnessStatus
    source_run_date: str
    generated_at_myt: str
    banner: FreshnessBanner | None = None
