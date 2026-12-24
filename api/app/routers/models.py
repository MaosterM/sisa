"""Slice 3 FastAPI router for Model Lab versions, backtests, and promotion."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from app.config import get_settings
from app.core.context import CallerContext, require_roles
from app.db.mongo import get_db
from app.db.redis import get_redis
from app.schemas.models import (
    BacktestTriggerRequest,
    BacktestTriggerResponse,
    ModelBacktestsResponse,
    ModelsListResponse,
    PromoteModelRequest,
)
from app.services.model_service import (
    get_model_backtests,
    list_models,
    promote_model,
    trigger_chain_backtest,
)

# --- Router ---
router = APIRouter(prefix="/v1/models", tags=["models"])


# --- Model Lab Routes ---
@router.get("", response_model=ModelsListResponse)
async def get_models_route(
    caller: Annotated[CallerContext, Depends(require_roles("ds_admin", "hq_ops"))],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
) -> ModelsListResponse:
    """List registered models for caller's chain (or __global__ fallback)."""
    return await list_models(db=db, chain_id=caller.chain_id, rds=rds)


@router.get("/{modelVersionId}/backtests", response_model=ModelBacktestsResponse)
async def get_model_backtests_route(
    modelVersionId: str,
    caller: Annotated[CallerContext, Depends(require_roles("ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
) -> ModelBacktestsResponse:
    """Return rolling-origin backtest folds, drift points, and model comparison."""
    return await get_model_backtests(
        db=db,
        chain_id=caller.chain_id,
        model_version_id=modelVersionId,
        rds=rds,
    )


@router.post("/{modelVersionId}/promote", response_model=ModelsListResponse)
async def promote_model_route(
    request: Request,
    modelVersionId: str,
    caller: Annotated[CallerContext, Depends(require_roles("ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
    payload: PromoteModelRequest | None = None,
) -> ModelsListResponse:
    """Enforce 5 promotion gates, swap champion atomically, and re-score forecasts."""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    arq_pool = getattr(request.app.state, "arq_pool", None)
    # Keep optional payload schema for compatibility; server always binds actor to caller.user_id
    _ = payload
    return await promote_model(
        db=db,
        rds=rds,
        caller=caller,
        model_version_id=modelVersionId,
        promoted_by=None,
        settings=settings,
        arq_pool=arq_pool,
    )


@router.post("/backtest", response_model=BacktestTriggerResponse)
async def trigger_backtest_route(
    request: Request,
    caller: Annotated[CallerContext, Depends(require_roles("ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
    payload: BacktestTriggerRequest | None = None,
) -> BacktestTriggerResponse:
    """Trigger rolling-origin backtest & training for caller's chain."""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    arq_pool = getattr(request.app.state, "arq_pool", None)
    req = payload or BacktestTriggerRequest()
    return await trigger_chain_backtest(
        db=db,
        caller=caller,
        payload=req,
        settings=settings,
        arq_pool=arq_pool,
    )
