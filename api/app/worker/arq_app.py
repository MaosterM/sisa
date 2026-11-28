"""ARQ worker configuration and task registry (Milestone M1 skeleton)."""

from __future__ import annotations

import os
from typing import Any

from arq.connections import RedisSettings

# --- Environment Defaults ---
DEFAULT_REDIS_URL = "redis://redis:6379/0"


# --- Worker Tasks ---
async def health_ping(ctx: dict[str, Any]) -> dict[str, str]:
    """Minimal liveness task to validate ARQ worker registration in M1."""
    _ = ctx
    return {"status": "ok", "worker": "sisa_arq"}


# --- ARQ Worker Settings ---
class WorkerSettings:
    """ARQ WorkerSettings entrypoint (`arq app.worker.arq_app.WorkerSettings`)."""

    functions = [health_ping]
    redis_settings = RedisSettings.from_dsn(os.getenv("REDIS_URL", DEFAULT_REDIS_URL))
    job_timeout = 300
    keep_result = 3600
