"""FastAPI entrypoint for Sisa API wiring lifespan, CORS, errors, and all /v1 routers."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings, validate_production_security
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.observability import (
    configure_telemetry,
    flush_telemetry,
    hydrate_ml_metrics_from_db,
    install_http_observability_middleware,
)
from app.core.time import SISA_TIMEZONE
from app.db.indexes import ensure_collections_and_indexes
from app.db.mongo import create_mongo_client, ping_mongo
from app.db.redis import create_redis_client, ping_redis
from app.routers.auth import router as auth_router
from app.routers.forecasts import router as forecasts_router
from app.routers.health import router as health_router
from app.routers.ingest import router as ingest_router
from app.routers.metrics import router as metrics_router
from app.routers.models import router as models_router
from app.routers.prep import router as prep_router
from app.routers.public import router as public_router
from app.routers.settings import router as settings_router
from app.routers.users import router as users_router
from app.routers.waste import router as waste_router

# --- Operational Constants ---
__all__ = ["SISA_TIMEZONE", "app", "create_app"]


# --- Lifespan Management ---
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize MongoDB 7, Redis 7, ARQ pool, and idempotent indexes on startup."""
    settings = getattr(app.state, "settings", None) or get_settings()
    validate_production_security(settings)  # Fail fast before opening DB/Redis handles
    app.state.settings = settings

    owned_mongo_client: Any = None
    owned_redis_client: Any = None
    owned_arq_pool: Any = None

    if getattr(app.state, "db", None) is None:
        owned_mongo_client = create_mongo_client(settings.mongo_uri)
        db = owned_mongo_client[settings.mongo_db]
        app.state.mongo_client = owned_mongo_client
        app.state.db = db
        if await ping_mongo(db, timeout_s=0.6) == "ok":
            await ensure_collections_and_indexes(db)

    if getattr(app.state, "db", None) is not None:
        await hydrate_ml_metrics_from_db(
            app.state.db,
            default_chain_id=settings.sisa_default_chain_id,
        )

    if getattr(app.state, "redis", None) is None:
        owned_redis_client = create_redis_client(settings.redis_url)
        if await ping_redis(owned_redis_client, timeout_s=0.6) == "ok":
            app.state.redis = owned_redis_client
            with contextlib.suppress(Exception):
                owned_arq_pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
                app.state.arq_pool = owned_arq_pool
        else:
            await owned_redis_client.aclose()
            owned_redis_client = None
            app.state.redis = None
            app.state.arq_pool = None

    try:
        yield
    finally:
        # Flush spans without shutting down the global TracerProvider across TestClient cycles
        flush_telemetry()
        if owned_arq_pool is not None:
            await owned_arq_pool.aclose()
            app.state.arq_pool = None
        if owned_redis_client is not None:
            await owned_redis_client.aclose()
            app.state.redis = None
        if owned_mongo_client is not None:
            await owned_mongo_client.close()
            app.state.mongo_client = None
            app.state.db = None


# --- FastAPI Application Factory ---
def create_app() -> FastAPI:
    """Create and configure the Sisa FastAPI application with all Slice 1-5 routers."""
    configure_logging()
    settings = get_settings()
    configure_telemetry(
        service_name=settings.otel_service_name,
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
        release_color=settings.sisa_release_color,
    )
    application = FastAPI(
        title="Sisa API",
        version="0.1.0",
        lifespan=lifespan,
    )
    install_http_observability_middleware(
        application,
        release_color=settings.sisa_release_color,
        metrics_enabled=settings.metrics_enabled,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_exception_handlers(application)

    # Register public health, metrics & showcase routes plus auth, admin, and /v1 routes
    application.include_router(health_router)
    application.include_router(metrics_router)
    application.include_router(public_router)
    application.include_router(auth_router)
    application.include_router(users_router)
    application.include_router(ingest_router)
    application.include_router(prep_router)
    application.include_router(forecasts_router)
    application.include_router(models_router)
    application.include_router(waste_router)
    application.include_router(settings_router)
    return application


app = create_app()
