"""FastAPI router for ds_admin-only, chain-scoped PDPA user management."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, status

from app.config import Settings, get_settings
from app.core.context import CallerContext, require_roles
from app.db.mongo import get_db
from app.db.redis import get_redis
from app.schemas.auth import (
    AdminUserResponse,
    UserCreateRequest,
    UserListResponse,
    UserPatchRequest,
)
from app.services.auth_service import create_user, list_users, patch_user

# --- Router & ds_admin Guard ---
router = APIRouter(prefix="/v1/users", tags=["users"])
_require_ds_admin = require_roles("ds_admin")


def _resolve_settings(request: Request) -> Settings:
    """Resolve test-overridden app.state.settings or cached global settings."""
    return getattr(request.app.state, "settings", None) or get_settings()


# --- Admin User Routes ---
@router.get("", response_model=UserListResponse)
async def get_users_route(
    caller: Annotated[CallerContext, Depends(_require_ds_admin)],
    db: Annotated[Any, Depends(get_db)],
) -> UserListResponse:
    """List all staff users scoped to caller.chain_id (ds_admin only)."""
    return await list_users(db=db, chain_id=caller.chain_id)


@router.post("", response_model=AdminUserResponse, status_code=status.HTTP_201_CREATED)
async def post_user_route(
    payload: UserCreateRequest,
    caller: Annotated[CallerContext, Depends(_require_ds_admin)],
    db: Annotated[Any, Depends(get_db)],
) -> AdminUserResponse:
    """Create a staff user within caller.chain_id (ds_admin only)."""
    return await create_user(db=db, chain_id=caller.chain_id, payload=payload)


@router.patch("/{userId}", response_model=AdminUserResponse)
async def patch_user_route(
    userId: str,
    payload: UserPatchRequest,
    request: Request,
    caller: Annotated[CallerContext, Depends(_require_ds_admin)],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
) -> AdminUserResponse:
    """Update a staff user within caller.chain_id; cross-chain userId returns 404."""
    settings = _resolve_settings(request)
    return await patch_user(
        db=db,
        rds=rds,
        settings=settings,
        chain_id=caller.chain_id,
        user_id=userId,
        payload=payload,
    )
