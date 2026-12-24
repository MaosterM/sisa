# Strict Pydantic v2 opaque-box JSON contract validators for Sisa /v1/* and /healthz endpoints.
# Mirrors PROJECT.md § Interface Contracts and web/src/types/domain.ts (camelCase HTTP JSON).

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Regex matching snake_case and mixed-case underscore keys (e.g., chain_id, user_ID, _id).
_SNAKE_CASE_KEY_RE = re.compile(r"^[A-Za-z0-9]+(_+[A-Za-z0-9]*)+$|^_")
# Dynamic map fields whose keys are domain identifiers/dates/reasons rather than schema fields.
_DYNAMIC_MAP_PARENTS = frozenset(
    {
        "outletOverrides",
        "columnMapping",
        "byReason",
        "byDay",
    },
)


class CamelCaseModel(BaseModel):
    """Base schema rejecting undeclared fields to catch unexpected keys early."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def assert_no_snake_case_keys(payload: Any, *, _parent_key: str | None = None) -> None:
    """Recursively assert HTTP JSON payloads contain no snake_case property names."""
    if isinstance(payload, dict):
        # Skip dynamic lookup maps keyed by outletId, CSV header, waste reason, or ISO date.
        if _parent_key in _DYNAMIC_MAP_PARENTS:
            for val in payload.values():
                assert_no_snake_case_keys(val, _parent_key=None)
            return
        for key, val in payload.items():
            if isinstance(key, str) and _SNAKE_CASE_KEY_RE.match(key):
                raise AssertionError(f"Unexpected snake_case JSON key leaked over HTTP: {key!r}")
            assert_no_snake_case_keys(val, _parent_key=key if isinstance(key, str) else None)
    elif isinstance(payload, list):
        for item in payload:
            # Reset parent key so list items (e.g., byReason/byDay) still get snake_case checked.
            assert_no_snake_case_keys(item, _parent_key=None)


def assert_myt_offset(ts_value: str) -> None:
    """Assert an ISO-8601 timestamp string explicitly carries the +08:00 MYT offset."""
    if not ts_value.endswith("+08:00"):
        raise AssertionError(f"Expected +08:00 MYT offset on timestamp, got: {ts_value!r}")


# --- Health & Error Envelopes ---


class HealthzResponseModel(CamelCaseModel):
    """GET /healthz multi-service readiness response."""

    status: str
    mongo: str
    redis: str
    mlflow: str
    timezone: str


class ErrorEnvelopeModel(CamelCaseModel):
    """Standard FastAPI error envelope { detail, code, optional failedGates }."""

    detail: str
    code: str
    failedGates: list[dict[str, Any]] | None = None


# --- Ingestion Contracts (Slice 1) ---


class InvalidReasonsModel(CamelCaseModel):
    badDates: int = Field(ge=0)
    badQuantities: int = Field(ge=0)
    badPrices: int = Field(ge=0)
    missingRequiredValues: int = Field(ge=0)


class DataQualityReportModel(CamelCaseModel):
    """POST /v1/ingest/csv response."""

    totalRows: int = Field(ge=0)
    validRows: int = Field(ge=0)
    invalidRows: int = Field(ge=0)
    duplicateRows: int = Field(ge=0)
    dateSpanDays: int = Field(ge=0)
    timezoneAssumed: Literal["Asia/Kuala_Lumpur", "naive_tz_assumed_myt"]
    unmappedSkus: list[str]
    posProvider: Literal["storehub", "feedme", "qashier", "loyverse", "csv"] | None = None
    columnMapping: dict[str, str]
    invalidReasons: InvalidReasonsModel | None = None
    warnings: list[str] | None = None
    errors: list[str] | None = None
    mappedOutlets: list[str] | None = None
    minDateMyt: str | None = None
    maxDateMyt: str | None = None
    totalUnitsSold: float | None = None
    totalRevenueMyr: float | None = None
    isReadyToComplete: bool | None = None


class PosWebhookResponseModel(CamelCaseModel):
    """POST /v1/ingest/pos-webhook response."""

    acceptedCount: int = Field(ge=0)
    deduplicatedCount: int = Field(ge=0)
    rejectedCount: int = Field(ge=0)
    errors: list[Any]


# --- Today Prep & Forecasts Contracts (Slice 2) ---


class FreshnessBannerModel(CamelCaseModel):
    severity: Literal["warning", "info"]
    title: str
    message: str


class FreshnessMetaModel(CamelCaseModel):
    status: Literal[
        "READY",
        "FALLBACK_PRIOR_HORIZON",
        "FALLBACK_SHIFTED_DAY",
        "CLIENT_OFFLINE_CACHE",
    ]
    sourceRunDate: str
    generatedAtMyt: str
    banner: FreshnessBannerModel | None = None


class PrepTaskModel(CamelCaseModel):
    """Single station/hour prep task on /v1/prep/today and PATCH /v1/prep/tasks/{taskId}."""

    taskId: str
    outletId: str
    itemId: str
    itemName: str
    station: str
    hour: int = Field(ge=0, le=23)
    recommendedPrepQty: int = Field(ge=0)
    p10: float = Field(ge=0)
    p50: float = Field(ge=0)
    p90: float = Field(ge=0)
    criticalRatio: float = Field(gt=0, le=1.0)
    drivers: list[str]
    status: Literal["pending", "completed", "skipped"]
    actualPreppedQty: int | None = Field(default=None, ge=0)
    updatedAt: str | None = None
    idempotencyKey: str | None = None

    @field_validator("p50")
    @classmethod
    def _validate_p50_ge_p10(cls, v: float, info: Any) -> float:
        p10 = info.data.get("p10")
        if p10 is not None and v + 1e-6 < p10:
            raise ValueError(f"Quantile crossing: p50 ({v}) < p10 ({p10})")
        return v

    @field_validator("p90")
    @classmethod
    def _validate_p90_ge_p50(cls, v: float, info: Any) -> float:
        p50 = info.data.get("p50")
        if p50 is not None and v + 1e-6 < p50:
            raise ValueError(f"Quantile crossing: p90 ({v}) < p50 ({p50})")
        return v


class PrepTodayResponseModel(CamelCaseModel):
    """GET /v1/prep/today response."""

    outletId: str
    businessDate: str
    timezone: Literal["Asia/Kuala_Lumpur"]
    modelVersionId: str
    isFallback: bool
    freshness: FreshnessMetaModel
    tasks: list[PrepTaskModel]


class HourlyForecastPointModel(CamelCaseModel):
    """Single hourly point in GET /v1/forecasts."""

    hour: int = Field(ge=0, le=23)
    tsMyt: str
    p10: float = Field(ge=0)
    p50: float = Field(ge=0)
    p90: float = Field(ge=0)
    actual: float | None = None
    lastWeekActual: float | None = None
    recommendedPrepQty: int = Field(ge=0)
    drivers: list[str] | None = None

    @field_validator("tsMyt")
    @classmethod
    def _validate_ts_myt(cls, v: str) -> str:
        assert_myt_offset(v)
        return v


class ForecastSeriesResponseModel(CamelCaseModel):
    """GET /v1/forecasts and GET /v1/public/sample-forecast response."""

    outletId: str
    itemId: str
    timezone: Literal["Asia/Kuala_Lumpur"]
    modelVersionId: str
    criticalRatio: float = Field(gt=0, le=1.0)
    isFallback: bool
    freshness: FreshnessMetaModel
    points: list[HourlyForecastPointModel]


class PageInfoModel(CamelCaseModel):
    nextCursor: str | None = None
    hasMore: bool
    limit: int = Field(ge=1)


class ForecastGridRowModel(CamelCaseModel):
    """Row returned in GET /v1/forecasts/grid paginated items."""

    outletId: str
    outletCode: str
    itemId: str
    itemName: str | None = None
    skuCode: str | None = None
    station: str | None = None
    unit: Literal["pcs", "cups", "portions", "bowls"]
    targetDate: str
    modelVersionId: str
    hour: int = Field(ge=0, le=23)
    tsMyt: str | None = None
    businessDate: str | None = None
    p10: float = Field(ge=0)
    p50: float = Field(ge=0)
    p90: float = Field(ge=0)
    recommendedPrepQty: int = Field(ge=0)
    criticalRatio: float | None = None
    actual: float | None = None
    lastWeekActual: float | None = None
    drivers: list[str] | None = None


class ForecastGridResponseModel(CamelCaseModel):
    items: list[ForecastGridRowModel]
    pageInfo: PageInfoModel


# --- Model Lab Contracts (Slice 3) ---


class BacktestWindowModel(CamelCaseModel):
    startDate: str
    endDate: str
    folds: int = Field(ge=1)


class ModelMetricsDetailModel(CamelCaseModel):
    pinballP10: float = Field(ge=0)
    pinballP50: float = Field(ge=0)
    pinballP90: float = Field(ge=0)
    coverage80: float = Field(ge=0, le=1.0)


class ModelVersionModel(CamelCaseModel):
    modelVersionId: str
    chainId: str
    name: str
    algorithm: Literal["seasonal_naive", "ets", "lgbm_quantile"]
    mlflowRunId: str
    artifactUri: str
    featureSchemaVersion: str
    trainedAt: str
    backtestWindow: BacktestWindowModel
    wape: float = Field(ge=0)
    bias: float
    pinballLoss: float = Field(ge=0)
    metricsDetail: ModelMetricsDetailModel
    status: Literal["champion", "challenger", "archived"]
    promotedAt: str | None = None
    promotedBy: str | None = None


class ModelListResponseModel(CamelCaseModel):
    """GET /v1/models and POST /v1/models/{id}/promote response."""

    championModelId: str
    versions: list[ModelVersionModel]


class BacktestFoldResultModel(CamelCaseModel):
    fold: int = Field(ge=1)
    foldOriginDate: str
    seasonalNaiveWape: float = Field(ge=0)
    etsWape: float = Field(ge=0)
    lgbmWape: float = Field(ge=0)
    seasonalNaivePinball: float = Field(ge=0)
    etsPinball: float = Field(ge=0)
    lgbmPinball: float = Field(ge=0)
    bias: float
    coverage80: float = Field(ge=0, le=1.0)


class DriftPointModel(CamelCaseModel):
    fold: int = Field(ge=1)
    foldOriginDate: str
    bias: float
    coverage80: float = Field(ge=0, le=1.0)
    psi: float = Field(ge=0)


class ModelComparisonSummaryModel(CamelCaseModel):
    """High-level metric comparison row across candidate models."""

    algorithm: Literal["seasonal_naive", "ets", "lgbm_quantile"]
    modelVersionId: str | None = None
    name: str
    status: Literal["champion", "challenger", "archived"]
    wape: float = Field(ge=0)
    bias: float
    pinballLoss: float = Field(ge=0)
    coverage80: float | None = None


class ModelBacktestsResponseModel(CamelCaseModel):
    """GET /v1/models/{modelVersionId}/backtests response."""

    modelVersionId: str
    folds: list[BacktestFoldResultModel]
    drift: list[DriftPointModel]
    comparison: list[ModelComparisonSummaryModel]


# --- Waste & Settings Contracts (Slice 4) ---


class WasteLogEntryModel(CamelCaseModel):
    wasteLogId: str
    outletId: str
    itemId: str
    itemName: str | None = None
    station: str | None = None
    businessDate: str
    kg: float = Field(ge=0)
    qtyUnits: int = Field(ge=1)
    unitCostMyrSnapshot: float | None = None
    myrLoss: float = Field(ge=0)
    reason: Literal[
        "end_of_day_unsold",
        "burnt_spoiled",
        "over_prepped",
        "quality_reject",
        "other",
    ]
    notes: str | None = None
    loggedAt: str
    idempotencyKey: str | None = None


class WasteLogPageModel(CamelCaseModel):
    items: list[WasteLogEntryModel]
    pageInfo: PageInfoModel


class WasteReasonSummaryModel(CamelCaseModel):
    """Aggregated waste totals per waste reason."""

    reason: Literal[
        "end_of_day_unsold",
        "burnt_spoiled",
        "over_prepped",
        "quality_reject",
        "other",
    ]
    label: str
    kg: float = Field(ge=0)
    myrLoss: float = Field(ge=0)
    entryCount: int = Field(ge=0)


class WasteDaySummaryModel(CamelCaseModel):
    """Daily waste aggregation bucket."""

    businessDate: str
    kg: float = Field(ge=0)
    myrLoss: float = Field(ge=0)
    entryCount: int = Field(ge=0)


class WasteSummaryResponseModel(CamelCaseModel):
    """GET /v1/waste-logs/summary response matching api/app/schemas/waste.py."""

    outletId: str | None = None
    days: int = Field(ge=1)
    startDate: str
    endDate: str
    totalKg: float = Field(ge=0)
    totalMyrLoss: float = Field(ge=0)
    estimatedSavingsMyr: float = Field(ge=0)
    avoidedStockoutCount: int = Field(ge=0)
    entryCount: int = Field(ge=0)
    topReason: (
        Literal[
            "end_of_day_unsold",
            "burnt_spoiled",
            "over_prepped",
            "quality_reject",
            "other",
        ]
        | None
    ) = None
    byReason: list[WasteReasonSummaryModel]
    byDay: list[WasteDaySummaryModel]


class OutletLocationModel(CamelCaseModel):
    lat: float
    lon: float
    weatherGridId: str


class OperatingHoursModel(CamelCaseModel):
    openHour: int = Field(ge=0, le=23)
    closeHour: int = Field(ge=0, le=24)
    is24H: bool


class OutletModel(CamelCaseModel):
    outletId: str
    chainId: str
    code: str
    name: str
    state: str
    weekendPattern: Literal["SAT_SUN", "FRI_SAT"]
    schoolGroup: Literal["A", "B"]
    timezone: Literal["Asia/Kuala_Lumpur"]
    businessDayCutoffHour: Literal[0, 4]
    halalStatus: Literal["halal_certified", "muslim_friendly", "non_halal"]
    operatingHours: OperatingHoursModel
    location: OutletLocationModel | None = None
    stations: list[str]
    posProvider: Literal["storehub", "feedme", "qashier", "loyverse", "csv"]
    isActive: bool
    createdAt: str | None = None
    updatedAt: str


class OutletItemOverrideModel(CamelCaseModel):
    sellingPriceMyr: float | None = None
    unitCostMyr: float | None = None
    disposalCostMyr: float | None = None
    salvageValueMyr: float | None = None
    marginCuMyr: float | None = None
    wasteCostCoMyr: float | None = None
    criticalRatio: float | None = None
    batchSize: int | None = None
    isActive: bool | None = None


class MenuItemModel(CamelCaseModel):
    itemId: str
    chainId: str
    skuCode: str
    name: str
    category: str
    station: str
    unit: Literal["pcs", "cups", "portions", "bowls"]
    unitWeightKg: float = Field(gt=0)
    batchSize: int = Field(ge=1)
    shelfLifeHours: int = Field(ge=1)
    unitCostMyr: float = Field(ge=0)
    sellingPriceMyr: float = Field(ge=0)
    disposalCostMyr: float = Field(ge=0)
    salvageValueMyr: float = Field(ge=0)
    marginCuMyr: float
    wasteCostCoMyr: float = Field(ge=0.01)
    criticalRatio: float = Field(ge=0.01, le=0.99)
    posAliases: list[str]
    outletOverrides: dict[str, OutletItemOverrideModel]
    isActive: bool
    updatedAt: str


class MenuItemPageModel(CamelCaseModel):
    items: list[MenuItemModel]
    pageInfo: PageInfoModel


# --- Public Showcase Contracts (Slice 5) ---


class PublicModelCardResponseModel(CamelCaseModel):
    """GET /v1/public/model-card response per PROJECT.md § Interface Contracts."""

    champion: ModelVersionModel
    versions: list[ModelVersionModel]
    folds: list[BacktestFoldResultModel]
    drift: list[DriftPointModel]


# --- Phase 5 Security: Auth & Admin User Contracts ---

CanonicalRole = Literal["hq_ops", "supervisor", "ds_admin"]


class DemoAccountSummaryModel(CamelCaseModel):
    """Non-production showcase login entry returned inside GET /v1/auth/config."""

    email: str
    role: CanonicalRole
    chainId: str
    label: str | None = None
    userId: str | None = None
    displayInitials: str | None = None
    outletIds: list[str] | None = None


class AuthConfigModel(CamelCaseModel):
    """GET /v1/auth/config public auth & non-prod demo showcase configuration."""

    demoLoginEnabled: bool
    appEnv: str
    demoAccounts: list[DemoAccountSummaryModel]


class AuthUserSummaryModel(CamelCaseModel):
    """PDPA-safe authenticated user summary (never contains fullName, email, or passwordHash)."""

    userId: str
    chainId: str
    role: CanonicalRole
    outletIds: list[str]
    displayInitials: str


class AuthTokenResponseModel(CamelCaseModel):
    """POST /v1/auth/login and POST /v1/auth/refresh token response."""

    accessToken: str
    refreshToken: str
    tokenType: Literal["Bearer"]
    expiresIn: int = Field(gt=0)
    csrfToken: str
    user: AuthUserSummaryModel


class AssignedOutletSummaryModel(CamelCaseModel):
    """Outlet summary scoped to an authenticated user in GET /v1/auth/me."""

    outletId: str
    name: str
    state: str


class AuthMeResponseModel(CamelCaseModel):
    """GET /v1/auth/me response with assignedOutlets (PDPA-safe: no fullName or email)."""

    userId: str
    chainId: str
    role: CanonicalRole
    outletIds: list[str]
    displayInitials: str
    assignedOutlets: list[AssignedOutletSummaryModel]


class AdminUserModel(CamelCaseModel):
    """ds_admin-only user record returned by /v1/users* (never includes passwordHash)."""

    userId: str
    chainId: str
    email: str
    fullName: str
    displayInitials: str
    role: CanonicalRole
    outletIds: list[str]
    isActive: bool
    createdAt: str | None = None
    updatedAt: str | None = None


class UserListResponseModel(CamelCaseModel):
    """GET /v1/users response supporting either JSON array or { items: [...] } wrapper."""

    items: list[AdminUserModel]

    @model_validator(mode="before")
    @classmethod
    def _coerce_list_or_dict(cls, data: Any) -> Any:
        # Normalize raw list responses while keeping extra="forbid" on dict payloads.
        if isinstance(data, list):
            return {"items": data}
        return data
