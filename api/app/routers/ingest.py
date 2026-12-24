"""Slice 1 FastAPI router for CSV onboarding and POS webhook ingestion."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Header, Request, UploadFile
from pydantic import ValidationError

from app.config import get_settings
from app.core.context import CallerContext, require_roles
from app.core.errors import RateLimitError, SisaApiError
from app.core.logging import get_logger
from app.db.mongo import get_db
from app.db.redis import (
    csv_rl_key,
    enforce_rate_limit,
    get_redis,
    webhook_rl_key,
    webhook_unauth_rl_key,
)
from app.schemas.common import PosProvider
from app.schemas.ingest import DataQualityReport, PosWebhookBatchRequest, PosWebhookResponse
from app.services.ingest_service import (
    authenticate_pos_webhook,
    ingest_csv_upload,
    ingest_pos_webhook,
)

# --- Router & Logger ---
router = APIRouter(prefix="/v1/ingest", tags=["ingest"])
logger = get_logger("ingest.router")


# --- Client IP Helper ---
def _extract_client_ip(request: Request) -> str:
    """Read direct peer IP without trusting spoofable X-Forwarded-For headers."""
    if request.client and request.client.host:
        return str(request.client.host)
    return "unknown"


# --- Ingestion Routes ---
@router.post("/csv", response_model=DataQualityReport)
async def post_ingest_csv(
    request: Request,
    caller: Annotated[CallerContext, Depends(require_roles("hq_ops", "ds_admin"))],
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
    file: Annotated[UploadFile, File(...)],
    column_mapping: Annotated[str | None, Form(alias="columnMapping")] = None,
    pos_provider: Annotated[PosProvider, Form(alias="posProvider")] = "csv",
) -> DataQualityReport:
    """Validate and ingest a POS sales CSV into MongoDB 7 sales time-series."""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    try:
        # Enforce per-(chain_id, user_id) CSV rate limit only after RBAC succeeds
        await enforce_rate_limit(
            rds,
            csv_rl_key(caller.chain_id, caller.user_id),
            limit=settings.rate_limit_csv_per_min,
            detail="CSV ingestion rate limit exceeded",
        )
    except RateLimitError:
        logger.warning(
            "CSV ingestion rate limit exceeded",
            extra={
                "chain_id": caller.chain_id,
                "user_id": caller.user_id,
                "endpoint": "/v1/ingest/csv",
            },
        )
        raise

    arq_pool = getattr(request.app.state, "arq_pool", None)
    return await ingest_csv_upload(
        db=db,
        chain_id=caller.chain_id,
        upload=file,
        raw_mapping=column_mapping,
        pos_provider=pos_provider,
        arq_pool=arq_pool,
    )


async def _handle_pos_webhook(
    *,
    request: Request,
    db: Any,
    rds: Any,
    x_sisa_key_id: str | None,
    x_sisa_webhook_key_id: str | None,
    x_sisa_signature: str | None,
    expected_chain_id: str | None = None,
) -> PosWebhookResponse:
    """Authenticate raw webhook bytes via HMAC, apply Redis rate limits, then parse JSON."""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    # Read raw bytes before any Pydantic parsing so unauthenticated bad JSON still returns 401
    raw_body = await request.body()
    client_ip = _extract_client_ip(request)

    try:
        verified_chain_id = await authenticate_pos_webhook(
            db=db,
            settings=settings,
            raw_body=raw_body,
            key_id=x_sisa_key_id,
            webhook_key_id_alias=x_sisa_webhook_key_id,
            signature_header=x_sisa_signature,
            expected_chain_id=expected_chain_id,
        )
    except SisaApiError as exc:
        if exc.status_code == 401:
            try:
                # Track failed probes in a separate IP bucket without touching valid chain quota
                await enforce_rate_limit(
                    rds,
                    webhook_unauth_rl_key(client_ip),
                    limit=settings.rate_limit_webhook_unauth_per_min,
                    detail="Unauthenticated webhook rate limit exceeded",
                )
            except RateLimitError:
                logger.warning(
                    "Unauthenticated POS webhook probe rate limit exceeded",
                    extra={"endpoint": request.url.path},
                )
                raise
        raise

    try:
        await enforce_rate_limit(
            rds,
            webhook_rl_key(verified_chain_id, client_ip),
            limit=settings.rate_limit_webhook_per_min,
            detail="POS webhook rate limit exceeded",
        )
    except RateLimitError:
        logger.warning(
            "POS webhook rate limit exceeded",
            extra={"chain_id": verified_chain_id, "endpoint": request.url.path},
        )
        raise

    try:
        payload = PosWebhookBatchRequest.model_validate_json(raw_body)
    except (ValidationError, ValueError) as exc:
        first_msg = "Validation error"
        if isinstance(exc, ValidationError):
            errs = exc.errors()
            if errs:
                first_msg = str(errs[0].get("msg", "Validation error"))
        else:
            first_msg = str(exc) or "Invalid JSON payload"
        raise SisaApiError(
            status_code=422,
            code="VALIDATION_ERROR",
            detail=first_msg,
        ) from exc

    arq_pool = getattr(request.app.state, "arq_pool", None)
    return await ingest_pos_webhook(
        db=db,
        chain_id=verified_chain_id,
        payload=payload,
        arq_pool=arq_pool,
    )


@router.post("/pos-webhook", response_model=PosWebhookResponse)
async def post_pos_webhook(
    request: Request,
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
    x_sisa_key_id: Annotated[str | None, Header(alias="X-Sisa-Key-Id")] = None,
    x_sisa_webhook_key_id: Annotated[str | None, Header(alias="X-Sisa-Webhook-Key-Id")] = None,
    x_sisa_signature: Annotated[str | None, Header(alias="X-Sisa-Signature")] = None,
) -> PosWebhookResponse:
    """Ingest a POS webhook batch using per-chain HMAC credential chain derivation."""
    return await _handle_pos_webhook(
        request=request,
        db=db,
        rds=rds,
        x_sisa_key_id=x_sisa_key_id,
        x_sisa_webhook_key_id=x_sisa_webhook_key_id,
        x_sisa_signature=x_sisa_signature,
        expected_chain_id=None,
    )


@router.post("/pos-webhook/{chainId}", response_model=PosWebhookResponse)
async def post_pos_webhook_by_path(
    request: Request,
    chainId: str,
    db: Annotated[Any, Depends(get_db)],
    rds: Annotated[Any, Depends(get_redis)],
    x_sisa_key_id: Annotated[str | None, Header(alias="X-Sisa-Key-Id")] = None,
    x_sisa_webhook_key_id: Annotated[str | None, Header(alias="X-Sisa-Webhook-Key-Id")] = None,
    x_sisa_signature: Annotated[str | None, Header(alias="X-Sisa-Signature")] = None,
) -> PosWebhookResponse:
    """Ingest a POS webhook batch verified against path chainId and per-chain HMAC."""
    return await _handle_pos_webhook(
        request=request,
        db=db,
        rds=rds,
        x_sisa_key_id=x_sisa_key_id,
        x_sisa_webhook_key_id=x_sisa_webhook_key_id,
        x_sisa_signature=x_sisa_signature,
        expected_chain_id=chainId,
    )
