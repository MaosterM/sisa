"""Slice 1 FastAPI router for CSV onboarding and POS webhook ingestion."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Header, Request, UploadFile

from app.config import get_settings
from app.core.context import CallerContext, get_caller_context
from app.core.errors import InvalidCallerContextError
from app.db.mongo import get_db
from app.schemas.common import PosProvider
from app.schemas.ingest import DataQualityReport, PosWebhookBatchRequest, PosWebhookResponse
from app.services.ingest_service import (
    ingest_csv_upload,
    ingest_pos_webhook,
    verify_webhook_signature,
)

# --- Router ---
router = APIRouter(prefix="/v1/ingest", tags=["ingest"])


# --- Ingestion Routes ---
@router.post("/csv", response_model=DataQualityReport)
async def post_ingest_csv(
    request: Request,
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    db: Annotated[Any, Depends(get_db)],
    file: Annotated[UploadFile, File(...)],
    column_mapping: Annotated[str | None, Form(alias="columnMapping")] = None,
    pos_provider: Annotated[PosProvider, Form(alias="posProvider")] = "csv",
) -> DataQualityReport:
    """Validate and ingest a POS sales CSV into MongoDB 7 sales time-series."""
    arq_pool = getattr(request.app.state, "arq_pool", None)
    return await ingest_csv_upload(
        db=db,
        chain_id=caller.chain_id,
        upload=file,
        raw_mapping=column_mapping,
        pos_provider=pos_provider,
        arq_pool=arq_pool,
    )


@router.post("/pos-webhook", response_model=PosWebhookResponse)
async def post_pos_webhook_with_context(
    request: Request,
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    db: Annotated[Any, Depends(get_db)],
    payload: PosWebhookBatchRequest,
    x_sisa_signature: Annotated[str | None, Header(alias="X-Sisa-Signature")] = None,
) -> PosWebhookResponse:
    """Ingest a POS webhook batch using caller header/token chain context."""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    raw_body = await request.body()
    verify_webhook_signature(settings.pos_webhook_secret, raw_body, x_sisa_signature)
    arq_pool = getattr(request.app.state, "arq_pool", None)
    return await ingest_pos_webhook(
        db=db,
        chain_id=caller.chain_id,
        payload=payload,
        arq_pool=arq_pool,
    )


@router.post("/pos-webhook/{chainId}", response_model=PosWebhookResponse)
async def post_pos_webhook_by_path(
    request: Request,
    chainId: str,
    db: Annotated[Any, Depends(get_db)],
    payload: PosWebhookBatchRequest,
    x_sisa_chain_id: Annotated[str | None, Header(alias="X-Sisa-Chain-Id")] = None,
    x_sisa_signature: Annotated[str | None, Header(alias="X-Sisa-Signature")] = None,
) -> PosWebhookResponse:
    """Ingest a POS webhook batch scoped to the path chainId (and checked against header)."""
    if x_sisa_chain_id and x_sisa_chain_id.strip() != chainId.strip():
        raise InvalidCallerContextError(detail="Path chainId does not match X-Sisa-Chain-Id header")
    settings = getattr(request.app.state, "settings", None) or get_settings()
    raw_body = await request.body()
    verify_webhook_signature(settings.pos_webhook_secret, raw_body, x_sisa_signature)
    arq_pool = getattr(request.app.state, "arq_pool", None)
    return await ingest_pos_webhook(
        db=db,
        chain_id=chainId,
        payload=payload,
        arq_pool=arq_pool,
    )
