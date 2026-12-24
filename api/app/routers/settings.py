"""Slice 4 FastAPI router for chain outlets and menu item economics settings."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status

from app.core.context import CallerContext, require_roles
from app.db.mongo import get_db
from app.db.redis import get_redis
from app.schemas.common import PaginatedResponse
from app.schemas.settings import (
    MenuItem,
    MenuItemCreateRequest,
    MenuItemPatchRequest,
    Outlet,
    OutletCreateRequest,
    OutletPatchRequest,
)
from app.services.settings_service import (
    create_item,
    create_outlet,
    list_items,
    list_outlets,
    patch_item,
    patch_outlet,
)

# --- Router ---
router = APIRouter(prefix="/v1", tags=["settings"])


# --- Outlet Routes ---
@router.get("/outlets", response_model=list[Outlet])
async def get_outlets_route(
    caller: Annotated[CallerContext, Depends(require_roles("hq_ops", "ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
) -> list[Outlet]:
    """List all outlets scoped to caller.chain_id."""
    return await list_outlets(db=db, chain_id=caller.chain_id)


@router.post("/outlets", response_model=Outlet, status_code=status.HTTP_201_CREATED)
async def post_outlet_route(
    payload: OutletCreateRequest,
    caller: Annotated[CallerContext, Depends(require_roles("hq_ops", "ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
) -> Outlet:
    """Create a new outlet scoped to caller.chain_id."""
    return await create_outlet(db=db, chain_id=caller.chain_id, payload=payload)


@router.patch("/outlets/{outletId}", response_model=Outlet)
async def patch_outlet_route(
    outletId: str,
    payload: OutletPatchRequest,
    caller: Annotated[CallerContext, Depends(require_roles("hq_ops", "ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
) -> Outlet:
    """Update an existing outlet belonging to caller.chain_id."""
    return await patch_outlet(
        db=db,
        chain_id=caller.chain_id,
        outlet_id=outletId,
        payload=payload,
    )


# --- Menu Item Routes ---
@router.get("/items", response_model=PaginatedResponse[MenuItem])
async def get_items_route(
    caller: Annotated[CallerContext, Depends(require_roles("hq_ops", "ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> PaginatedResponse[MenuItem]:
    """List cursor-paginated menu items scoped to caller.chain_id."""
    return await list_items(db=db, chain_id=caller.chain_id, cursor=cursor, limit=limit)


@router.post("/items", response_model=MenuItem, status_code=status.HTTP_201_CREATED)
async def post_item_route(
    payload: MenuItemCreateRequest,
    caller: Annotated[CallerContext, Depends(require_roles("hq_ops", "ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
) -> MenuItem:
    """Create a new menu item with ROUND_HALF_UP Newsvendor economics."""
    return await create_item(db=db, rds=rds, chain_id=caller.chain_id, payload=payload)


@router.patch("/items/{itemId}", response_model=MenuItem)
async def patch_item_route(
    itemId: str,
    payload: MenuItemPatchRequest,
    caller: Annotated[CallerContext, Depends(require_roles("hq_ops", "ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
) -> MenuItem:
    """Update item economics, recompute Cu/Co/CR, re-project active forecasts, and bump fc_ver."""
    return await patch_item(
        db=db,
        rds=rds,
        chain_id=caller.chain_id,
        item_id=itemId,
        payload=payload,
    )
