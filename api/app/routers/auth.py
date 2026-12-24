"""FastAPI router for Phase 5 authentication, refresh rotation, logout, and caller profile."""

from __future__ import annotations

import contextlib
import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header, Request, Response

from app.config import Settings, get_settings
from app.core.context import CallerContext, get_caller_context
from app.core.errors import InvalidCallerContextError, MissingCallerContextError
from app.core.security import hash_token
from app.db.mongo import get_db
from app.db.redis import get_redis
from app.schemas.auth import (
    AuthConfigResponse,
    AuthMeResponse,
    AuthTokenResponse,
    LoginRequest,
    LogoutRequest,
    LogoutResponse,
    RefreshRequest,
)
from app.services.auth_service import (
    get_auth_config,
    get_auth_me,
    login_user,
    logout_session,
    refresh_session,
)

# --- Router & Cookie Constants ---
router = APIRouter(prefix="/v1/auth", tags=["auth"])

REFRESH_COOKIE_NAME = "sisa_refresh_token"
CSRF_COOKIE_NAME = "sisa_csrf_token"
CSRF_HEADER_NAME = "X-Sisa-CSRF"


# --- Request Validation & Cookie Helpers ---
def _resolve_settings(request: Request) -> Settings:
    """Resolve test-overridden app.state.settings or cached global settings."""
    return getattr(request.app.state, "settings", None) or get_settings()


def _set_auth_cookies(
    response: Response,
    *,
    refresh_token: str,
    csrf_token: str,
    settings: Settings,
) -> None:
    """Attach HttpOnly refresh cookie, readable CSRF cookie, and no-store cache headers."""
    max_age = settings.refresh_token_ttl_days * 86400
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        samesite="lax",
        path="/v1/auth",
        secure=settings.auth_cookie_secure,
        max_age=max_age,
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        path="/",
        secure=settings.auth_cookie_secure,
        max_age=max_age,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def _clear_auth_cookies(response: Response, settings: Settings) -> None:
    """Expire refresh and CSRF cookies with matching attributes and no-store headers."""
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path="/v1/auth",
        secure=settings.auth_cookie_secure,  # Match secure flag set during login/refresh
        samesite="lax",
        httponly=True,
    )
    response.delete_cookie(
        key=CSRF_COOKIE_NAME,
        path="/",
        secure=settings.auth_cookie_secure,
        samesite="lax",
        httponly=False,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def _validate_cookie_csrf_and_origin(request: Request, settings: Settings) -> None:
    """Enforce double-submit CSRF header and Origin allowlist when authenticating via cookie."""
    origin = request.headers.get("Origin")
    if origin:
        allowed_origins = {item.rstrip("/") for item in settings.cors_origin_list}
        if origin.rstrip("/") not in allowed_origins:
            raise InvalidCallerContextError(
                detail="Untrusted request origin",
                code="INVALID_ORIGIN",
            )

    csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME)
    csrf_header = request.headers.get(CSRF_HEADER_NAME)
    if not csrf_cookie or not csrf_header or not hmac.compare_digest(csrf_cookie, csrf_header):
        raise InvalidCallerContextError(
            detail="Missing or invalid CSRF token",
            code="INVALID_CSRF_TOKEN",
        )


# --- Public & Protected Auth Routes ---
@router.get("/config", response_model=AuthConfigResponse)
async def get_auth_config_route(
    request: Request,
    db: Annotated[Any, Depends(get_db)],
) -> AuthConfigResponse:
    """Return non-prod demo showcase configuration (demoAccounts empty in production)."""
    settings = _resolve_settings(request)
    return await get_auth_config(db=db, settings=settings)


@router.post("/login", response_model=AuthTokenResponse)
async def post_login_route(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Annotated[Any, Depends(get_db)],
) -> AuthTokenResponse:
    """Authenticate email/password and set HttpOnly refresh + CSRF cookies."""
    settings = _resolve_settings(request)
    result, refresh_token, csrf_token = await login_user(
        db=db,
        settings=settings,
        email=payload.email,
        password=payload.password,
    )
    _set_auth_cookies(
        response,
        refresh_token=refresh_token,
        csrf_token=csrf_token,
        settings=settings,
    )
    return result


@router.post("/refresh", response_model=AuthTokenResponse)
async def post_refresh_route(
    request: Request,
    response: Response,
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
    payload: Annotated[RefreshRequest | None, Body()] = None,
) -> AuthTokenResponse:
    """Rotate refresh token via cookie (+ X-Sisa-CSRF) or JSON body { refreshToken }."""
    settings = _resolve_settings(request)
    body_token = payload.refresh_token if payload is not None else None
    cookie_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if body_token:
        # Reject untrusted cross-site Origin even if JSON refreshToken is supplied alongside cookies
        if cookie_token:
            origin = request.headers.get("Origin")
            if origin:
                allowed_origins = {item.rstrip("/") for item in settings.cors_origin_list}
                if origin.rstrip("/") not in allowed_origins:
                    raise InvalidCallerContextError(
                        detail="Untrusted request origin",
                        code="INVALID_ORIGIN",
                    )
        raw_refresh = body_token
    else:
        if not cookie_token:
            raise InvalidCallerContextError(
                detail="Missing refresh token",
                code="MISSING_REFRESH_TOKEN",
            )
        _validate_cookie_csrf_and_origin(request, settings)
        raw_refresh = cookie_token

    result, new_refresh, new_csrf = await refresh_session(
        db=db,
        rds=rds,
        settings=settings,
        raw_refresh_token=raw_refresh,
    )
    _set_auth_cookies(
        response,
        refresh_token=new_refresh,
        csrf_token=new_csrf,
        settings=settings,
    )
    return result


@router.post("/logout", response_model=LogoutResponse)
async def post_logout_route(
    request: Request,
    response: Response,
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
    payload: Annotated[LogoutRequest | None, Body()] = None,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> LogoutResponse:
    """Idempotently revoke access JTI & refresh family and clear browser cookies."""
    settings = _resolve_settings(request)
    body_token = payload.refresh_token if payload is not None else None
    cookie_token = request.cookies.get(REFRESH_COOKIE_NAME)

    bearer_token: str | None = None
    if authorization and authorization.strip():
        parts = authorization.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            bearer_token = parts[1].strip() or None

    # --- Cookie Logout CSRF & Origin Enforcement ---
    # Enforce CSRF/Origin whenever refresh cookie exists so dummy body tokens cannot wipe cookies
    if cookie_token:
        try:
            _validate_cookie_csrf_and_origin(request, settings)
        except InvalidCallerContextError as csrf_exc:
            if csrf_exc.code == "INVALID_ORIGIN":
                raise
            # Permit non-browser API callers with stale cookies only on valid Bearer/refreshToken
            has_valid_proof = False
            cookie_doc: dict[str, Any] | None = None
            if bearer_token or body_token:
                cookie_doc = await db["refresh_tokens"].find_one(
                    {"token_hash": hash_token(cookie_token)}
                )
            if bearer_token:
                with contextlib.suppress(InvalidCallerContextError, MissingCallerContextError):
                    # Verify JWT signature, claims, and Redis revocation status (503 fails closed)
                    caller_ctx = await get_caller_context(
                        request=request,
                        authorization=authorization,
                    )
                    # When cookie_doc exists, bind Bearer proof to the same session family & user
                    if cookie_doc is None or (
                        caller_ctx.family_id == cookie_doc.get("family_id")
                        and caller_ctx.user_id == cookie_doc.get("user_id")
                    ):
                        has_valid_proof = True
            if not has_valid_proof and body_token:
                body_doc = await db["refresh_tokens"].find_one(
                    {"token_hash": hash_token(body_token)}
                )
                if body_doc is not None and (
                    cookie_doc is None or body_doc.get("family_id") == cookie_doc.get("family_id")
                ):
                    has_valid_proof = True
            if not has_valid_proof:
                raise

    raw_refresh: str | None = body_token or cookie_token

    await logout_session(
        db=db,
        rds=rds,
        settings=settings,
        raw_refresh_token=raw_refresh,
        bearer_token=bearer_token,
    )
    _clear_auth_cookies(response, settings)
    return LogoutResponse(status="ok")


@router.get("/me", response_model=AuthMeResponse)
async def get_auth_me_route(
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    db: Annotated[Any, Depends(get_db)],
) -> AuthMeResponse:
    """Return PDPA-safe authenticated user summary and assigned outlets."""
    return await get_auth_me(db=db, caller=caller)
