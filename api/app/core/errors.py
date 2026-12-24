"""Typed API exceptions and FastAPI error envelope handlers."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


# --- Domain Exception Hierarchy ---
class SisaApiError(Exception):
    """Base structured exception serialized as { detail, code, ... }."""

    def __init__(
        self,
        status_code: int,
        code: str,
        detail: str,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.extra = extra or {}
        self.headers = headers


class MissingCallerContextError(SisaApiError):
    """Raised when a protected /v1 route lacks caller chain context."""

    def __init__(self, detail: str = "Missing caller chain context") -> None:
        super().__init__(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="MISSING_CALLER_CONTEXT",
            detail=detail,
        )


class InvalidCallerContextError(SisaApiError):
    """Raised when caller headers/tokens are malformed or conflict."""

    def __init__(
        self,
        detail: str = "Invalid caller chain context",
        code: str = "INVALID_CALLER_CONTEXT",
        status_code: int = status.HTTP_401_UNAUTHORIZED,
    ) -> None:
        super().__init__(status_code=status_code, code=code, detail=detail)


class ForbiddenError(SisaApiError):
    """Raised when an authenticated caller lacks role or outlet permission."""

    def __init__(
        self,
        detail: str = "Forbidden",
        code: str = "FORBIDDEN",
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            code=code,
            detail=detail,
            extra=extra,
        )


class RateLimitError(SisaApiError):
    """Raised when Redis ingestion rate limits are exceeded (HTTP 429)."""

    def __init__(
        self,
        detail: str = "Rate limit exceeded",
        code: str = "RATE_LIMIT_EXCEEDED",
        retry_after: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        headers = (
            {"Retry-After": str(max(1, int(retry_after)))} if retry_after is not None else None
        )
        super().__init__(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            code=code,
            detail=detail,
            extra=extra,
            headers=headers,
        )


class NotFoundError(SisaApiError):
    """Raised when a chain-scoped entity cannot be found."""

    def __init__(self, detail: str, code: str = "NOT_FOUND") -> None:
        super().__init__(status_code=status.HTTP_404_NOT_FOUND, code=code, detail=detail)


class ConflictError(SisaApiError):
    """Raised on duplicate key or concurrent state conflict."""

    def __init__(self, detail: str, code: str = "CONFLICT") -> None:
        super().__init__(status_code=status.HTTP_409_CONFLICT, code=code, detail=detail)


class UnprocessableError(SisaApiError):
    """Raised for domain validation or promotion gate failures."""

    def __init__(
        self,
        detail: str,
        code: str = "UNPROCESSABLE_ENTITY",
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code=code,
            detail=detail,
            extra=extra,
        )


# --- FastAPI Exception Handler Registration ---
def register_exception_handlers(app: FastAPI) -> None:
    """Attach consistent { detail, code } JSON handlers to the FastAPI app."""

    @app.exception_handler(SisaApiError)
    async def handle_sisa_error(_request: Request, exc: SisaApiError) -> JSONResponse:
        body: dict[str, Any] = {"detail": exc.detail, "code": exc.code}
        if exc.extra:
            body.update(exc.extra)
        return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)

    @app.exception_handler(HTTPException)
    async def handle_http_exception(_request: Request, exc: HTTPException) -> JSONResponse:
        detail = str(exc.detail) if exc.detail is not None else "HTTP error"
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": detail, "code": f"HTTP_{exc.status_code}"},
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        first_msg = errors[0].get("msg", "Validation error") if errors else "Validation error"
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "detail": str(first_msg),
                "code": "VALIDATION_ERROR",
            },
        )
