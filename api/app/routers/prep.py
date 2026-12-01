"""Slice 2 FastAPI router for Today Prep checklist and task checkoffs."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.core.context import CallerContext, get_caller_context
from app.db.mongo import get_db
from app.db.redis import get_redis
from app.schemas.prep import PrepTask, PrepTaskPatchRequest, PrepTodayResponse
from app.services.prep_service import get_prep_today, patch_prep_task

# --- Router ---
router = APIRouter(prefix="/v1/prep", tags=["prep"])


# --- Prep Routes ---
@router.get("/today", response_model=PrepTodayResponse)
async def get_prep_today_route(
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
    outlet_id: Annotated[str | None, Query(alias="outletId")] = None,
    business_date: Annotated[str | None, Query(alias="businessDate")] = None,
) -> PrepTodayResponse:
    """Return Today prep tasks with 1-RTT Redis cache, fallback, and live checkoff overlay."""
    return await get_prep_today(
        db=db,
        rds=rds,
        chain_id=caller.chain_id,
        outlet_id=outlet_id,
        business_date=business_date,
    )


@router.patch("/tasks/{taskId}", response_model=PrepTask)
async def patch_prep_task_route(
    taskId: str,
    payload: PrepTaskPatchRequest,
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
) -> PrepTask:
    """Persist supervisor checkoff in MongoDB prep_tasks and Redis prep_state."""
    return await patch_prep_task(
        db=db,
        rds=rds,
        caller=caller,
        task_id=taskId,
        payload=payload,
    )
