"""Pydantic schemas for Slice 3 Model Lab, backtests, and Slice 5 model card."""

from __future__ import annotations

from pydantic import Field

from app.schemas.common import ModelAlgorithm, ModelStatus, SisaCamelModel


# --- Model Version & Backtest Schemas ---
class BacktestWindow(SisaCamelModel):
    """Rolling-origin backtest window metadata."""

    start_date: str
    end_date: str
    folds: int


class ModelMetricsDetail(SisaCamelModel):
    """Quantile pinball and interval coverage breakdown."""

    pinball_p10: float
    pinball_p50: float
    pinball_p90: float
    coverage_80: float


class ModelVersion(SisaCamelModel):
    """Registered forecast model version matching web/src/types/domain.ts."""

    model_version_id: str
    chain_id: str
    name: str
    algorithm: ModelAlgorithm
    mlflow_run_id: str
    artifact_uri: str
    feature_schema_version: str
    trained_at: str
    backtest_window: BacktestWindow
    wape: float
    bias: float
    pinball_loss: float
    metrics_detail: ModelMetricsDetail
    status: ModelStatus
    promoted_at: str | None = None
    promoted_by: str | None = None


class BacktestFoldResult(SisaCamelModel):
    """Per-fold rolling-origin comparison across baseline and LightGBM models."""

    fold: int
    fold_origin_date: str
    seasonal_naive_wape: float
    ets_wape: float
    lgbm_wape: float
    seasonal_naive_pinball: float
    ets_pinball: float
    lgbm_pinball: float
    bias: float
    coverage_80: float


class DriftPoint(SisaCamelModel):
    """Fold-level bias, coverage, and PSI drift monitoring point."""

    fold: int
    fold_origin_date: str
    bias: float
    coverage_80: float
    psi: float


class ModelComparisonSummary(SisaCamelModel):
    """High-level metric comparison row across candidate models."""

    model_version_id: str
    name: str
    algorithm: ModelAlgorithm
    status: ModelStatus
    wape: float
    bias: float
    pinball_loss: float
    coverage_80: float


class ModelsListResponse(SisaCamelModel):
    """Response for GET /v1/models and POST /v1/models/{id}/promote."""

    champion_model_id: str
    versions: list[ModelVersion]


class ModelBacktestsResponse(SisaCamelModel):
    """Response for GET /v1/models/{modelVersionId}/backtests."""

    model_version_id: str
    folds: list[BacktestFoldResult]
    drift: list[DriftPoint]
    comparison: list[ModelComparisonSummary]


class PromoteModelRequest(SisaCamelModel):
    """Optional audit metadata on champion promotion."""

    promoted_by: str | None = None


class PromotionGateDetail(SisaCamelModel):
    """Single promotion gate evaluation detail returned on 422 failure."""

    gate_id: str
    label: str
    passed: bool
    detail: str


class BacktestTriggerRequest(SisaCamelModel):
    """Optional parameters for triggering a chain training & backtest job."""

    n_folds: int = Field(default=4, ge=2, le=8)


class BacktestTriggerResponse(SisaCamelModel):
    """Response when triggering or executing a model backtest."""

    status: str
    job_id: str
    champion_model_id: str | None = None


class PublicModelCardResponse(SisaCamelModel):
    """Public unauthenticated model card response aligned with PROJECT.md."""

    champion: ModelVersion
    versions: list[ModelVersion]
    folds: list[BacktestFoldResult]
    drift: list[DriftPoint]
