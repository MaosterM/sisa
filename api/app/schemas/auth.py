"""Pydantic v2 camelCase schemas for Phase 5 authentication and PDPA user management."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, field_validator

from app.core.context import UserRole
from app.schemas.common import SisaCamelModel

# --- Validation Patterns ---
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# --- Auth Request Schemas ---
class LoginRequest(SisaCamelModel):
    """POST /v1/auth/login credential payload."""

    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=512)


class RefreshRequest(SisaCamelModel):
    """Optional JSON body for non-browser POST /v1/auth/refresh."""

    refresh_token: str | None = Field(default=None, min_length=16, max_length=512)


class LogoutRequest(SisaCamelModel):
    """Optional JSON body for POST /v1/auth/logout."""

    refresh_token: str | None = Field(default=None, min_length=16, max_length=512)


# --- Auth Response Schemas ---
class DemoAccountSummary(SisaCamelModel):
    """Non-production showcase login entry exposed by GET /v1/auth/config."""

    email: str
    role: UserRole
    chain_id: str
    label: str | None = None
    user_id: str | None = None
    display_initials: str | None = None
    outlet_ids: list[str] | None = None


class AuthConfigResponse(SisaCamelModel):
    """Public authentication configuration (demoAccounts empty in production)."""

    demo_login_enabled: bool
    app_env: str
    demo_accounts: list[DemoAccountSummary]


class AuthUserSummary(SisaCamelModel):
    """PDPA-safe authenticated user summary (never exposes fullName or email)."""

    user_id: str
    chain_id: str
    role: UserRole
    outlet_ids: list[str]
    display_initials: str


class AuthTokenResponse(SisaCamelModel):
    """Response payload for POST /v1/auth/login and POST /v1/auth/refresh."""

    access_token: str
    refresh_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int = Field(gt=0)
    csrf_token: str
    user: AuthUserSummary


class AssignedOutletSummary(SisaCamelModel):
    """Minimal outlet summary included in GET /v1/auth/me."""

    outlet_id: str
    name: str
    state: str


class AuthMeResponse(SisaCamelModel):
    """GET /v1/auth/me response with assigned outlets and PDPA-masked initials."""

    user_id: str
    chain_id: str
    role: UserRole
    outlet_ids: list[str]
    display_initials: str
    assigned_outlets: list[AssignedOutletSummary]


class LogoutResponse(SisaCamelModel):
    """Idempotent logout confirmation payload."""

    status: Literal["ok"] = "ok"


# --- Admin User Management Schemas (ds_admin Only) ---
class UserCreateRequest(SisaCamelModel):
    """POST /v1/users payload for creating a chain-scoped staff user."""

    email: str
    full_name: str
    password: str
    role: UserRole
    outlet_ids: list[str] = Field(default_factory=list)
    is_active: bool = True

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned or len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
            raise ValueError("Invalid email address")
        return cleaned

    @field_validator("full_name")
    @classmethod
    def _validate_full_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 120:
            raise ValueError("Full name must not be blank")
        return cleaned

    @field_validator("password")
    @classmethod
    def _validate_password(cls, value: str) -> str:
        if not value or not value.strip() or len(value) > 512:
            raise ValueError("Password must not be empty")
        return value


class UserPatchRequest(SisaCamelModel):
    """PATCH /v1/users/{userId} payload for updating staff user attributes."""

    full_name: str | None = None
    password: str | None = None
    role: UserRole | None = None
    outlet_ids: list[str] | None = None
    is_active: bool | None = None

    @field_validator("full_name")
    @classmethod
    def _validate_full_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 120:
            raise ValueError("Full name must not be blank")
        return cleaned

    @field_validator("password")
    @classmethod
    def _validate_password(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value or not value.strip() or len(value) > 512:
            raise ValueError("Password must not be empty")
        return value


class AdminUserResponse(SisaCamelModel):
    """ds_admin-only user view including PDPA-protected fullName and email."""

    user_id: str
    chain_id: str
    email: str
    full_name: str
    display_initials: str
    role: UserRole
    outlet_ids: list[str]
    is_active: bool
    created_at: str | None = None
    updated_at: str | None = None


class UserListResponse(SisaCamelModel):
    """GET /v1/users response envelope."""

    items: list[AdminUserResponse]
