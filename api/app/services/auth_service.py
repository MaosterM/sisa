"""Business logic for JWT login, refresh rotation, logout revocation, and PDPA user admin."""

from __future__ import annotations

import contextlib
import time
from datetime import timedelta
from typing import Any
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.core.context import CallerContext, UserRole, validate_safe_identifier
from app.core.errors import (
    ConflictError,
    ForbiddenError,
    InvalidCallerContextError,
    NotFoundError,
    UnprocessableError,
)
from app.core.logging import get_logger
from app.core.security import (
    compute_display_initials,
    create_access_token,
    decode_access_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.core.time import ensure_utc, now_utc, to_myt_iso
from app.schemas.auth import (
    AdminUserResponse,
    AssignedOutletSummary,
    AuthConfigResponse,
    AuthMeResponse,
    AuthTokenResponse,
    AuthUserSummary,
    DemoAccountSummary,
    UserCreateRequest,
    UserListResponse,
    UserPatchRequest,
)

logger = get_logger("auth")

# --- Non-Prod Demo Showcase Metadata (No Passwords or Secrets) ---
_DEMO_LABELS: dict[str, str] = {
    "usr_hq_mei": "Kopi Kawan — HQ Ops",
    "usr_sup_ali": "Kopi Kawan — Outlet Supervisor",
    "usr_ds_admin": "Kopi Kawan — DS Admin",
    "usr_mmj_hq": "Mamak Maju — HQ Ops",
    "usr_mmj_sup": "Mamak Maju — Outlet Supervisor",
    "usr_mmj_ds": "Mamak Maju — DS Admin",
}


# --- Password Policy Constants & Helpers ---
MIN_USER_PASSWORD_LENGTH = 8


def _validate_password_policy(password: str) -> None:
    """Enforce minimum 8-character password policy after RBAC authorization checks."""
    if len(password) < MIN_USER_PASSWORD_LENGTH or len(password.strip()) < MIN_USER_PASSWORD_LENGTH:
        raise UnprocessableError(
            detail=f"Password must be at least {MIN_USER_PASSWORD_LENGTH} characters",
            code="WEAK_PASSWORD",
        )


# --- Internal Helpers ---
async def _revoke_family(
    db: Any,
    rds: Any,
    chain_id: str,
    family_id: str,
    ttl_seconds: int,
) -> None:
    """Revoke all refresh tokens in family_id in MongoDB and blacklist family in Redis."""
    now = now_utc()
    await db["refresh_tokens"].update_many(
        {"chain_id": chain_id, "family_id": family_id, "revoked_at": None},
        {"$set": {"revoked_at": now}},
    )
    if rds is not None:
        key = f"sisa:v1:auth:revoked_family:{chain_id}:{family_id}"
        await rds.setex(key, max(1, int(ttl_seconds)), "1")


def _to_admin_user(doc: dict[str, Any]) -> AdminUserResponse:
    """Serialize a MongoDB users document into AdminUserResponse (never password_hash)."""
    return AdminUserResponse(
        user_id=str(doc["user_id"]),
        chain_id=str(doc["chain_id"]),
        email=str(doc["email"]),
        full_name=str(doc["full_name"]),
        display_initials=str(doc["display_initials"]),
        role=doc["role"],
        outlet_ids=[str(oid) for oid in doc.get("outlet_ids", [])],
        is_active=bool(doc.get("is_active", True)),
        created_at=to_myt_iso(doc.get("created_at")),
        updated_at=to_myt_iso(doc.get("updated_at")),
    )


def _to_user_summary(doc: dict[str, Any]) -> AuthUserSummary:
    """Serialize a MongoDB users document into PDPA-safe AuthUserSummary."""
    return AuthUserSummary(
        user_id=str(doc["user_id"]),
        chain_id=str(doc["chain_id"]),
        role=doc["role"],
        outlet_ids=[str(oid) for oid in doc.get("outlet_ids", [])],
        display_initials=str(doc.get("display_initials") or "SU"),
    )


# --- Public Auth Configuration ---
async def get_auth_config(db: Any, settings: Settings) -> AuthConfigResponse:
    """Return auth configuration; demoAccounts is strictly empty in production."""
    demo_enabled = bool(settings.enable_demo_login and not settings.is_production)
    if not demo_enabled or db is None:
        return AuthConfigResponse(
            demo_login_enabled=demo_enabled,
            app_env=settings.app_env,
            demo_accounts=[],
        )

    docs = (
        await db["users"]
        .find({"user_id": {"$in": list(_DEMO_LABELS.keys())}, "is_active": True})
        .sort([("chain_id", 1), ("user_id", 1)])
        .to_list(length=20)
    )
    accounts = [
        DemoAccountSummary(
            email=str(doc["email"]),
            role=doc["role"],
            chain_id=str(doc["chain_id"]),
            label=_DEMO_LABELS.get(str(doc["user_id"])),
            user_id=str(doc["user_id"]),
            display_initials=str(doc.get("display_initials") or "SU"),
            outlet_ids=[str(oid) for oid in doc.get("outlet_ids", [])],
        )
        for doc in docs
    ]
    return AuthConfigResponse(
        demo_login_enabled=True,
        app_env=settings.app_env,
        demo_accounts=accounts,
    )


# --- Login, Refresh Rotation & Logout ---
async def login_user(
    db: Any,
    settings: Settings,
    email: str,
    password: str,
) -> tuple[AuthTokenResponse, str, str]:
    """Authenticate user credentials and issue access JWT + opaque refresh token."""
    normalized_email = email.strip().lower()
    user = await db["users"].find_one({"email": normalized_email})
    if user is None or not verify_password(password, str(user.get("password_hash", ""))):
        logger.warning("Login failed for user_id=%s", user.get("user_id") if user else "unknown")
        raise InvalidCallerContextError(
            detail="Invalid email or password",
            code="INVALID_CREDENTIALS",
        )

    if not bool(user.get("is_active", False)):
        logger.warning("Disabled login attempt for user_id=%s", user.get("user_id"))
        raise ForbiddenError(
            detail="User account is disabled",
            code="USER_DISABLED",
        )

    chain_id = str(user["chain_id"])
    user_id = str(user["user_id"])
    role: UserRole = user["role"]
    outlet_ids = [str(oid) for oid in user.get("outlet_ids", [])]

    family_id = f"fam_{uuid4().hex[:16]}"
    refresh_token = generate_opaque_token()
    refresh_hash = hash_token(refresh_token)
    csrf_token = generate_opaque_token()

    now = now_utc()
    expires_at = now + timedelta(days=settings.refresh_token_ttl_days)
    await db["refresh_tokens"].insert_one(
        {
            "chain_id": chain_id,
            "user_id": user_id,
            "family_id": family_id,
            "token_hash": refresh_hash,
            "expires_at": expires_at,
            "created_at": now,
            "revoked_at": None,
            "replaced_by_hash": None,
        }
    )

    access_token, _jti, expires_in = create_access_token(
        user_id=user_id,
        chain_id=chain_id,
        role=role,
        outlet_ids=outlet_ids,
        settings=settings,
        family_id=family_id,
        access_version=int(user.get("access_version", 0)),
    )
    logger.info("User logged in user_id=%s chain_id=%s role=%s", user_id, chain_id, role)
    payload = AuthTokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
        csrf_token=csrf_token,
        user=_to_user_summary(user),
    )
    return payload, refresh_token, csrf_token


async def refresh_session(
    db: Any,
    rds: Any,
    settings: Settings,
    raw_refresh_token: str,
) -> tuple[AuthTokenResponse, str, str]:
    """Atomically rotate refresh token; revoke entire family_id on replay/reuse."""
    token_hash = hash_token(raw_refresh_token)
    existing = await db["refresh_tokens"].find_one({"token_hash": token_hash})
    if existing is None:
        raise InvalidCallerContextError(
            detail="Invalid refresh token",
            code="INVALID_REFRESH_TOKEN",
        )

    chain_id = str(existing["chain_id"])
    family_id = str(existing["family_id"])
    user_id = str(existing["user_id"])
    ttl_seconds = settings.refresh_token_ttl_days * 86400

    if rds is not None and await rds.exists(f"sisa:v1:auth:revoked_family:{chain_id}:{family_id}"):
        raise InvalidCallerContextError(
            detail="Session family has been revoked",
            code="TOKEN_REVOKED",
        )

    # --- Reuse Detection Before Expiry Check ---
    # Check reuse/revocation before expiry so replaying an expired rotated token revokes the family
    if existing.get("revoked_at") is not None or existing.get("replaced_by_hash") is not None:
        await _revoke_family(db, rds, chain_id, family_id, ttl_seconds)
        logger.warning(
            "Refresh token reuse detected chain_id=%s family_id=%s",
            chain_id,
            family_id,
        )
        raise InvalidCallerContextError(
            detail="Refresh token reuse detected; session revoked",
            code="REFRESH_TOKEN_REUSED",
        )

    if ensure_utc(existing["expires_at"]) <= now_utc():
        raise InvalidCallerContextError(
            detail="Refresh token has expired",
            code="REFRESH_TOKEN_EXPIRED",
        )

    new_refresh = generate_opaque_token()
    new_hash = hash_token(new_refresh)
    now = now_utc()

    # Atomic single-use rotation: only unrevoked, unrotated token succeeds
    rotated = await db["refresh_tokens"].find_one_and_update(
        {
            "chain_id": chain_id,
            "token_hash": token_hash,
            "revoked_at": None,
            "replaced_by_hash": None,
        },
        {"$set": {"revoked_at": now, "replaced_by_hash": new_hash}},
    )
    if rotated is None:
        # Replay or concurrent race detected -> revoke the entire token family immediately
        await _revoke_family(db, rds, chain_id, family_id, ttl_seconds)
        logger.warning("Refresh token reuse detected chain_id=%s family_id=%s", chain_id, family_id)
        raise InvalidCallerContextError(
            detail="Refresh token reuse detected; session revoked",
            code="REFRESH_TOKEN_REUSED",
        )

    # Re-read user from MongoDB so deactivation or outlet/role updates apply immediately
    user = await db["users"].find_one({"chain_id": chain_id, "user_id": user_id})
    if user is None or not bool(user.get("is_active", False)):
        await _revoke_family(db, rds, chain_id, family_id, ttl_seconds)
        raise ForbiddenError(
            detail="User account is disabled",
            code="USER_DISABLED",
        )

    expires_at = now + timedelta(days=settings.refresh_token_ttl_days)
    await db["refresh_tokens"].insert_one(
        {
            "chain_id": chain_id,
            "user_id": user_id,
            "family_id": family_id,
            "token_hash": new_hash,
            "expires_at": expires_at,
            "created_at": now,
            "revoked_at": None,
            "replaced_by_hash": None,
        }
    )

    role: UserRole = user["role"]
    outlet_ids = [str(oid) for oid in user.get("outlet_ids", [])]
    csrf_token = generate_opaque_token()
    access_token, _jti, expires_in = create_access_token(
        user_id=user_id,
        chain_id=chain_id,
        role=role,
        outlet_ids=outlet_ids,
        settings=settings,
        family_id=family_id,
        access_version=int(user.get("access_version", 0)),
    )
    payload = AuthTokenResponse(
        access_token=access_token,
        refresh_token=new_refresh,
        expires_in=expires_in,
        csrf_token=csrf_token,
        user=_to_user_summary(user),
    )
    return payload, new_refresh, csrf_token


async def logout_session(
    db: Any,
    rds: Any,
    settings: Settings,
    *,
    raw_refresh_token: str | None,
    bearer_token: str | None,
) -> None:
    """Idempotently revoke access JTI and refresh token family in MongoDB + Redis."""
    ttl_seconds = settings.refresh_token_ttl_days * 86400

    if bearer_token:
        with contextlib.suppress(InvalidCallerContextError):
            claims = decode_access_token(bearer_token, settings)
            chain_id = str(claims["chain_id"])
            jti = str(claims["jti"])
            if rds is not None:
                rem_ttl = max(1, int(claims["exp"]) - int(time.time()))
                await rds.setex(f"sisa:v1:auth:revoked_jti:{chain_id}:{jti}", rem_ttl, "1")
            if family_id := claims.get("family_id"):
                await _revoke_family(db, rds, chain_id, str(family_id), ttl_seconds)

    if raw_refresh_token:
        token_hash = hash_token(raw_refresh_token)
        rt_doc = await db["refresh_tokens"].find_one({"token_hash": token_hash})
        if rt_doc is not None:
            await _revoke_family(
                db,
                rds,
                str(rt_doc["chain_id"]),
                str(rt_doc["family_id"]),
                ttl_seconds,
            )


# --- Authenticated Caller Profile ---
async def get_auth_me(db: Any, caller: CallerContext) -> AuthMeResponse:
    """Return PDPA-safe caller profile and chain-scoped assigned outlets."""
    user = await db["users"].find_one({"chain_id": caller.chain_id, "user_id": caller.user_id})
    display_initials = str(user.get("display_initials") or "SU") if user is not None else "SU"
    outlet_ids = (
        [str(oid) for oid in user.get("outlet_ids", [])]
        if user is not None
        else list(caller.outlet_ids)
    )

    outlet_query: dict[str, Any] = {"chain_id": caller.chain_id}
    if caller.role == "supervisor":
        outlet_query["outlet_id"] = {"$in": outlet_ids}

    outlet_docs = (
        await db["outlets"].find(outlet_query).sort([("outlet_id", 1)]).to_list(length=200)
    )
    assigned_outlets = [
        AssignedOutletSummary(
            outlet_id=str(doc["outlet_id"]),
            name=str(doc["name"]),
            state=str(doc["state"]),
        )
        for doc in outlet_docs
    ]
    return AuthMeResponse(
        user_id=caller.user_id,
        chain_id=caller.chain_id,
        role=caller.role,
        outlet_ids=outlet_ids,
        display_initials=display_initials,
        assigned_outlets=assigned_outlets,
    )


# --- Admin User Management (ds_admin Only, Chain-Scoped) ---
async def list_users(db: Any, chain_id: str) -> UserListResponse:
    """List all staff users within caller.chain_id."""
    docs = await db["users"].find({"chain_id": chain_id}).sort([("user_id", 1)]).to_list(length=500)
    return UserListResponse(items=[_to_admin_user(doc) for doc in docs])


async def create_user(db: Any, chain_id: str, payload: UserCreateRequest) -> AdminUserResponse:
    """Create a new staff user within caller.chain_id."""
    _validate_password_policy(payload.password)  # Enforced post-RBAC so non-ds_admin gets 403
    validated_outlets = [validate_safe_identifier(oid, "outletId") for oid in payload.outlet_ids]
    user_id = f"usr_{uuid4().hex[:12]}"
    now = now_utc()
    doc: dict[str, Any] = {
        "user_id": user_id,
        "chain_id": chain_id,
        "email": payload.email,
        "full_name": payload.full_name,
        "display_initials": compute_display_initials(payload.full_name),
        "role": payload.role,
        "outlet_ids": validated_outlets,
        "password_hash": hash_password(payload.password),
        "access_version": 0,  # Monotonic version bumped on outlet removal or revocation
        "is_active": payload.is_active,
        "created_at": now,
        "updated_at": now,
    }
    try:
        await db["users"].insert_one(doc)
    except DuplicateKeyError as exc:
        raise ConflictError(
            detail="A user with this email already exists",
            code="USER_EMAIL_CONFLICT",
        ) from exc
    logger.info("Created user_id=%s chain_id=%s role=%s", user_id, chain_id, payload.role)
    return _to_admin_user(doc)


async def patch_user(
    db: Any,
    rds: Any,
    settings: Settings,
    chain_id: str,
    user_id: str,
    payload: UserPatchRequest,
) -> AdminUserResponse:
    """Update a staff user within caller.chain_id (404 on missing or cross-chain userId)."""
    safe_user_id = validate_safe_identifier(user_id, "userId")
    existing = await db["users"].find_one({"chain_id": chain_id, "user_id": safe_user_id})
    if existing is None:
        raise NotFoundError(detail=f"User '{safe_user_id}' not found", code="USER_NOT_FOUND")

    updates: dict[str, Any] = {"updated_at": now_utc()}
    if payload.full_name is not None:
        updates["full_name"] = payload.full_name
        updates["display_initials"] = compute_display_initials(payload.full_name)
    if payload.password is not None:
        _validate_password_policy(payload.password)  # Enforced after RBAC and chain 404 check
        updates["password_hash"] = hash_password(payload.password)
    if payload.role is not None:
        updates["role"] = payload.role
    if payload.outlet_ids is not None:
        updates["outlet_ids"] = [
            validate_safe_identifier(oid, "outletId") for oid in payload.outlet_ids
        ]
    if payload.is_active is not None:
        updates["is_active"] = payload.is_active

    # --- Access Version Invalidation & Privilege Downgrade Family Revocation ---
    old_outlets = {str(oid) for oid in existing.get("outlet_ids", [])}
    new_outlets = (
        {str(oid) for oid in updates["outlet_ids"]} if "outlet_ids" in updates else old_outlets
    )
    role_changed = payload.role is not None and payload.role != existing.get("role")
    outlets_removed = "outlet_ids" in updates and bool(old_outlets - new_outlets)
    outlets_downgraded = "outlet_ids" in updates and new_outlets < old_outlets
    should_revoke_sessions = (
        payload.is_active is False
        or role_changed
        or outlets_downgraded
        or payload.password is not None  # Invalidate prior sessions immediately on password reset
    )
    should_bump_access_version = outlets_removed or should_revoke_sessions
    next_access_version = int(existing.get("access_version", 0))
    if should_bump_access_version:
        # Increment monotonic access_version so removed-outlet access JWTs fail immediately
        next_access_version += 1
        updates["access_version"] = next_access_version

    await db["users"].update_one(
        {"chain_id": chain_id, "user_id": safe_user_id},
        {"$set": updates},
    )

    if should_bump_access_version and rds is not None:
        access_ttl = max(60, settings.access_token_ttl_minutes * 60)
        await rds.setex(
            f"sisa:v1:auth:user_min_access_ver:{chain_id}:{safe_user_id}",
            access_ttl,
            str(next_access_version),
        )

    if should_revoke_sessions:
        ttl_seconds = settings.refresh_token_ttl_days * 86400
        active_tokens = (
            await db["refresh_tokens"]
            .find({"chain_id": chain_id, "user_id": safe_user_id, "revoked_at": None})
            .to_list(length=200)
        )
        for fam_id in {str(t["family_id"]) for t in active_tokens if t.get("family_id")}:
            await _revoke_family(db, rds, chain_id, fam_id, ttl_seconds)

    updated_doc = await db["users"].find_one({"chain_id": chain_id, "user_id": safe_user_id})
    if updated_doc is None:
        raise NotFoundError(detail=f"User '{safe_user_id}' not found", code="USER_NOT_FOUND")
    logger.info("Updated user_id=%s chain_id=%s", safe_user_id, chain_id)
    return _to_admin_user(updated_doc)
