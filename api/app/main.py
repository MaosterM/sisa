"""FastAPI entrypoint for Sisa API with lifespan, CORS, and error handlers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.core.errors import register_exception_handlers
from app.core.time import SISA_TIMEZONE
from app.db.indexes import ensure_collections_and_indexes
from app.db.mongo import create_mongo_client, ping_mongo
from app.db.redis import create_redis_client, ping_redis
from app.routers.health import router as health_router

# --- Operational Constants ---
__all__ = ["SISA_TIMEZONE", "app", "create_app"]


# --- Lifespan Management ---
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize MongoDB 7, Redis 7, and idempotent indexes on startup."""
    settings = get_settings()
    app.state.settings = settings

    # Respect pre-injected test doubles if already attached to app.state
    owned_mongo_client: Any = None
    owned_redis_client: Any = None

    if getattr(app.state, "db", None) is None:
        owned_mongo_client = create_mongo_client(settings.mongo_uri)
        db = owned_mongo_client[settings.mongo_db]
        app.state.mongo_client = owned_mongo_client
        app.state.db = db
        if await ping_mongo(db, timeout_s=0.6) == "ok":
            await ensure_collections_and_indexes(db)

    if getattr(app.state, "redis", None) is None:
        owned_redis_client = create_redis_client(settings.redis_url)
        if await ping_redis(owned_redis_client, timeout_s=0.6) == "ok":
            app.state.redis = owned_redis_client
        else:
            await owned_redis_client.aclose()
            owned_redis_client = None
            app.state.redis = None

    try:
        yield
    finally:
        if owned_redis_client is not None:
            await owned_redis_client.aclose()
            app.state.redis = None
        if owned_mongo_client is not None:
            await owned_mongo_client.close()
            app.state.mongo_client = None
            app.state.db = None


# --- FastAPI Application Factory ---
def create_app() -> FastAPI:
    """Create and configure the Sisa FastAPI application."""
    settings = get_settings()
    application = FastAPI(
        title="Sisa API",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_exception_handlers(application)
    application.include_router(health_router)
    return application


app = create_app()
