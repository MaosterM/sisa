"""Lightweight Phase 4 caller context extraction and identifier safety checks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import Header, status

from app.core.errors import InvalidCallerContextError, MissingCallerContextError

# --- Caller Context Constants ---
UserRole = Literal["supervisor", "hq_ops", "ds_admin"]

PROTOTYPE_POLLUTION_KEYS: frozenset[str] = frozenset({"__proto__", "constructor", "prototype"})
VALID_ROLES: frozenset[str] = frozenset({"supervisor", "hq_ops", "ds_admin"})
SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
DEFAULT_USER_BY_ROLE: dict[str, str] = {
    "supervisor": "usr_sup_ali",
    "hq_ops": "usr_hq_mei",
    "ds_admin": "usr_ds_admin",
}


# --- Caller Context Model ---
@dataclass(frozen=True)
class CallerContext:
    """Verified tenant/role/user identity extracted from request headers."""

    chain_id: str
    role: UserRole
    user_id: str


# --- Validation & Header Parsing Helpers ---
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


def _parse_demo_bearer(authorization: str | None) -> tuple[str | None, str | None, str | None]:
    """Parse `Bearer sisa-demo:<chainId>:<role>:<userId>` if supplied."""
    if not authorization:
        return (None, None, None)
    stripped = authorization.strip()
    if not stripped:
        return (None, None, None)

    parts = stripped.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise InvalidCallerContextError(detail="Invalid Authorization scheme")

    token = parts[1].strip()
    if not token.startswith("sisa-demo:"):
        raise InvalidCallerContextError(detail="Invalid bearer token prefix")

    segments = token.split(":")
    # Expected format: sisa-demo:<chainId>[:<role>[:<userId>]]
    if len(segments) < 2 or len(segments) > 4:
        raise InvalidCallerContextError(detail="Malformed sisa-demo bearer token")

    chain_part = segments[1].strip() or None
    role_part = segments[2].strip() if len(segments) >= 3 and segments[2].strip() else None
    user_part = segments[3].strip() if len(segments) >= 4 and segments[3].strip() else None
    return (chain_part, role_part, user_part)


# --- FastAPI Dependency ---
async def get_caller_context(
    x_sisa_chain_id: Annotated[str | None, Header(alias="X-Sisa-Chain-Id")] = None,
    x_sisa_role: Annotated[str | None, Header(alias="X-Sisa-Role")] = None,
    x_sisa_user_id: Annotated[str | None, Header(alias="X-Sisa-User-Id")] = None,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> CallerContext:
    """Resolve chain_id, role, and user_id; return 401 MISSING_CALLER_CONTEXT if absent."""
    token_chain, token_role, token_user = _parse_demo_bearer(authorization)

    header_chain = x_sisa_chain_id.strip() if x_sisa_chain_id is not None else None
    if header_chain == "":
        header_chain = None

    if header_chain and token_chain and header_chain != token_chain:
        raise InvalidCallerContextError(
            detail="X-Sisa-Chain-Id conflicts with Authorization token chain"
        )

    raw_chain = header_chain or token_chain
    if not raw_chain:
        raise MissingCallerContextError()

    chain_id = validate_safe_identifier(raw_chain, "chainId")

    raw_role = (x_sisa_role.strip() if x_sisa_role else None) or token_role or "hq_ops"
    if raw_role not in VALID_ROLES:
        raise InvalidCallerContextError(
            detail=f"Unsupported caller role: {raw_role}",
            code="FORBIDDEN_ROLE",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    role: UserRole = raw_role  # type: ignore[assignment]

    raw_user = (x_sisa_user_id.strip() if x_sisa_user_id else None) or token_user
    user_id = (
        validate_safe_identifier(raw_user, "userId") if raw_user else DEFAULT_USER_BY_ROLE[role]
    )

    return CallerContext(chain_id=chain_id, role=role, user_id=user_id)
