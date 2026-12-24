"""Slice 4 FastAPI router for waste logs and Newsvendor savings summary."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status

from app.core.context import CallerContext, require_roles
from app.db.mongo import get_db
from app.db.redis import get_redis
from app.schemas.common import PaginatedResponse
from app.schemas.waste import WasteLogCreateRequest, WasteLogEntry, WasteSummaryResponse
from app.services.waste_service import create_waste_log, get_waste_summary, list_waste_logs

# --- Router ---
router = APIRouter(prefix="/v1/waste-logs", tags=["waste"])


# --- Waste Log Routes ---
@router.post("", response_model=WasteLogEntry, status_code=status.HTTP_201_CREATED)
async def post_waste_log_route(
    payload: WasteLogCreateRequest,
    caller: Annotated[CallerContext, Depends(require_roles("supervisor", "hq_ops"))],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
) -> WasteLogEntry:
    """Create a waste log entry with server-computed MYR loss and idempotency."""
    return await create_waste_log(db=db, rds=rds, caller=caller, payload=payload)


@router.get("", response_model=PaginatedResponse[WasteLogEntry])
async def get_waste_logs_route(
    caller: Annotated[CallerContext, Depends(require_roles("supervisor", "hq_ops"))],
    db: Annotated[Any, Depends(get_db)],
    outlet_id: Annotated[str | None, Query(alias="outletId")] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> PaginatedResponse[WasteLogEntry]:
    """List chain- and supervisor-outlet-scoped waste logs with cursor pagination."""
    return await list_waste_logs(
        db=db,
        caller=caller,
        outlet_id=outlet_id,
        cursor=cursor,
        limit=limit,
    )


@router.get("/summary", response_model=WasteSummaryResponse)
async def get_waste_summary_route(
    caller: Annotated[CallerContext, Depends(require_roles("supervisor", "hq_ops"))],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
    outlet_id: Annotated[str | None, Query(alias="outletId")] = None,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> WasteSummaryResponse:
    """Return weekly/windowed waste totals and dynamic Newsvendor savings summary."""
    return await get_waste_summary(
        db=db,
        rds=rds,
        caller=caller,
        outlet_id=outlet_id,
        days=days,
    )
