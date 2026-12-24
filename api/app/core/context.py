"""Phase 5 strict JWT caller context extraction, identifier validation, and RBAC guards."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import Depends, Header, Request, status

from app.config import get_settings
from app.core.errors import (
    ForbiddenError,
    InvalidCallerContextError,
    MissingCallerContextError,
    SisaApiError,
)
from app.core.security import decode_access_token

# --- Caller Context Constants ---
UserRole = Literal["supervisor", "hq_ops", "ds_admin"]

PROTOTYPE_POLLUTION_KEYS: frozenset[str] = frozenset({"__proto__", "constructor", "prototype"})
VALID_ROLES: frozenset[str] = frozenset({"supervisor", "hq_ops", "ds_admin"})
SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


# --- Caller Context Model ---
@dataclass(frozen=True)
class CallerContext:
    """Verified tenant/role/user/outlet identity extracted from an HS256 Bearer JWT."""

    chain_id: str
    role: UserRole
    user_id: str
    outlet_ids: tuple[str, ...] = ()
    jti: str | None = None
    family_id: str | None = None


# --- Identifier Validation Helper ---
def validate_safe_identifier(raw_value: str, field_name: str) -> str:
    """Reject empty, prototype-pollution, or path/operator-injection identifiers."""
    cleaned = raw_value.strip()
    if not cleaned:
        raise InvalidCallerContextError(
            detail=f"Empty {field_name}",
            code="INVALID_IDENTIFIER",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    if cleaned.lower() in PROTOTYPE_POLLUTION_KEYS:
        raise InvalidCallerContextError(
            detail=f"Forbidden identifier for {field_name}",
            code="INVALID_IDENTIFIER",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    if not SAFE_ID_PATTERN.match(cleaned):
        raise InvalidCallerContextError(
            detail=f"Malformed {field_name}",
            code="INVALID_IDENTIFIER",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    return cleaned


def _validate_jwt_identifier(raw_value: Any, field_name: str) -> str:
    """Validate an identifier embedded in JWT claims, returning 401 on tampering."""
    if not isinstance(raw_value, str):
        raise InvalidCallerContextError(detail=f"Invalid {field_name} claim")
    try:
        return validate_safe_identifier(raw_value, field_name)
    except InvalidCallerContextError as exc:
        raise InvalidCallerContextError(detail=exc.detail) from exc


# --- FastAPI Authentication & RBAC Dependencies ---
async def get_caller_context(
    request: Request,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> CallerContext:
    """Authenticate Bearer JWT, check Redis revocation keys, and return CallerContext."""
    if not authorization or not authorization.strip():
        raise MissingCallerContextError(detail="Missing Authorization Bearer token")

    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise InvalidCallerContextError(detail="Invalid Authorization header")

    token = parts[1].strip()
    settings = getattr(request.app.state, "settings", None) or get_settings()
    claims = decode_access_token(token, settings)

    chain_id = _validate_jwt_identifier(claims.get("chain_id"), "chainId")
    user_id = _validate_jwt_identifier(claims.get("sub"), "userId")
    jti = _validate_jwt_identifier(claims.get("jti"), "jti")

    raw_role = claims.get("role")
    if not isinstance(raw_role, str) or raw_role not in VALID_ROLES:
        raise InvalidCallerContextError(detail="Unsupported caller role claim")
    role: UserRole = raw_role  # type: ignore[assignment]

    raw_outlets = claims.get("outlet_ids", [])
    outlet_ids = tuple(_validate_jwt_identifier(oid, "outletId") for oid in raw_outlets)

    raw_family = claims.get("family_id")
    family_id = _validate_jwt_identifier(raw_family, "familyId") if raw_family is not None else None

    raw_ver = claims.get("ver", 0)
    if isinstance(raw_ver, bool) or not isinstance(raw_ver, int) or raw_ver < 0:
        raise InvalidCallerContextError(detail="Invalid access version claim")
    token_ver = raw_ver

    # --- Redis Revocation & Access-Version Enforcement (Fail-Closed 503 on Redis Error) ---
    rds = getattr(request.app.state, "redis", None)
    if rds is not None:
        try:
            revoked_jti_key = f"sisa:v1:auth:revoked_jti:{chain_id}:{jti}"
            if await rds.exists(revoked_jti_key):
                raise InvalidCallerContextError(
                    detail="Access token has been revoked",
                    code="TOKEN_REVOKED",
                )
            if family_id is not None:
                revoked_family_key = f"sisa:v1:auth:revoked_family:{chain_id}:{family_id}"
                if await rds.exists(revoked_family_key):
                    raise InvalidCallerContextError(
                        detail="Session family has been revoked",
                        code="TOKEN_REVOKED",
                    )
            min_ver_key = f"sisa:v1:auth:user_min_access_ver:{chain_id}:{user_id}"
            min_ver_raw = await rds.get(min_ver_key)
        except SisaApiError:
            raise
        except Exception as exc:
            # Fail closed when session revocation Redis store raises connection/command errors
            raise SisaApiError(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code="SERVICE_UNAVAILABLE",
                detail="Session revocation store unavailable",
            ) from exc

        if min_ver_raw is not None:
            try:
                min_ver = int(min_ver_raw)
            except ValueError as exc:
                raise SisaApiError(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    code="SERVICE_UNAVAILABLE",
                    detail="Session revocation store unavailable",
                ) from exc
            if token_ver < min_ver:  # Immediately reject stale access JWTs after outlet removal
                raise InvalidCallerContextError(
                    detail="Access token has been revoked",
                    code="TOKEN_REVOKED",
                )

    return CallerContext(
        chain_id=chain_id,
        role=role,
        user_id=user_id,
        outlet_ids=outlet_ids,
        jti=jti,
        family_id=family_id,
    )


def require_roles(*roles: UserRole) -> Callable[[CallerContext], Awaitable[CallerContext]]:
    """Build a FastAPI dependency enforcing canonical role membership (403 on mismatch)."""
    allowed = frozenset(roles)

    async def _require_role_dep(
        caller: Annotated[CallerContext, Depends(get_caller_context)],
    ) -> CallerContext:
        if caller.role not in allowed:
            raise ForbiddenError(
                detail=f"Role '{caller.role}' is not permitted for this operation",
                code="FORBIDDEN_ROLE",
            )
        return caller

    return _require_role_dep


def require_outlet_access(caller: CallerContext, outlet_id: str) -> None:
    """Enforce that supervisor callers may only access or mutate assigned outlets."""
    if caller.role == "supervisor" and outlet_id not in caller.outlet_ids:
        raise ForbiddenError(
            detail="Supervisor is not assigned to this outlet",
            code="FORBIDDEN_OUTLET",
        )
