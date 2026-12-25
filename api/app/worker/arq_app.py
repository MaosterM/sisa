"""ARQ async worker tasks, retry backoff, DLQ persistence, and WorkerSettings."""

from __future__ import annotations

import contextlib
import json
import os
import random
import time
import traceback
from datetime import datetime
from typing import Any

import redis.asyncio as aioredis
from arq import Retry
from arq.connections import RedisSettings
from opentelemetry.trace import Status, StatusCode
from prometheus_client import start_http_server
from pymongo.errors import DuplicateKeyError, PyMongoError

from app.config import Settings, get_settings
from app.core.logging import configure_logging, redact_text
from app.core.observability import (
    configure_telemetry,
    flush_telemetry,
    get_tracer,
    hydrate_ml_metrics_from_db,
    shutdown_telemetry,
    sisa_job_duration_seconds,
    sisa_job_runs_total,
    sisa_nightly_forecast_failures_total,
    sisa_nightly_forecast_last_success_timestamp_seconds,
)
from app.core.time import MYT_TZ, UTC_TZ, now_utc, today_myt_str
from app.db.indexes import ensure_collections_and_indexes
from app.db.mongo import create_mongo_client, ping_mongo
from app.db.redis import create_redis_client
from app.services.ml_pipeline import (
    infer_and_persist_chain_forecasts,
    run_chain_backtest_and_persist,
)

# --- Worker Defaults & Error Classification ---
DEFAULT_REDIS_URL = "redis://redis:6379/0"
MAX_TRANSIENT_RETRIES = 5
DLQ_REDIS_KEY = "sisa:dlq:nightly"
TRANSIENT_ERRORS: tuple[type[BaseException], ...] = (
    ConnectionError,
    TimeoutError,
    PyMongoError,
    aioredis.RedisError,
    OSError,
)
_STARTED_METRICS_PORTS: set[int] = set()


# --- Retry & DLQ Helpers ---
def compute_retry_delay_seconds(attempt: int, rng: random.Random | None = None) -> float:
    """Compute bounded exponential jitter delay: min(300, 15 * 2^attempt) * U(0.5, 1.0)."""
    safe_attempt = max(0, attempt)
    cap = min(300.0, 15.0 * (2**safe_attempt))
    jitter = float(rng.uniform(0.5, 1.0)) if rng is not None else random.uniform(0.5, 1.0)
    return float(round(cap * jitter, 3))


def is_transient_error(exc: BaseException) -> bool:
    """Classify transient infra/network failures vs deterministic bugs/bad data."""
    if isinstance(exc, DuplicateKeyError):
        return False
    return isinstance(exc, TRANSIENT_ERRORS)


async def record_dlq_failure(
    db: Any,
    rds: Any,
    *,
    task_id: str,
    chain_id: str,
    business_date: str,
    stage: str,
    exc: BaseException,
    attempt_count: int,
) -> None:
    """Persist unrecoverable task failure into MongoDB job_dlq and Redis sisa:dlq:nightly."""
    failed_at = now_utc()
    # Redact full traceback BEFORE tail-slicing so secrets straddling -4000 cannot leak
    full_tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    tb_text = redact_text(full_tb)[-4000:]
    err_msg = redact_text(str(exc))[:500]
    doc = {
        "task_id": task_id,
        "chain_id": chain_id,
        "business_date": business_date,
        "stage": stage,
        "error_type": type(exc).__name__,
        "error_message": err_msg,
        "traceback": tb_text,
        "attempt_count": attempt_count,
        "failed_at": failed_at,
    }
    if db is not None:
        with contextlib.suppress(Exception):
            await db["job_dlq"].insert_one(doc)

    if rds is not None:
        with contextlib.suppress(Exception):
            dlq_item = json.dumps(
                {
                    "taskId": task_id,
                    "chainId": chain_id,
                    "businessDate": business_date,
                    "stage": stage,
                    "errorType": type(exc).__name__,
                    "errorMessage": err_msg,
                    "attemptCount": attempt_count,
                    "failedAt": failed_at.astimezone(MYT_TZ).isoformat(timespec="seconds"),
                }
            )
            await rds.lpush(DLQ_REDIS_KEY, dlq_item)
            await rds.ltrim(DLQ_REDIS_KEY, 0, 499)


async def _handle_task_exception(
    ctx: dict[str, Any],
    *,
    db: Any,
    rds: Any,
    task_id: str,
    chain_id: str,
    business_date: str,
    stage: str,
    exc: BaseException,
) -> None:
    """Apply transient retry policy (max_retries=5) or fail-fast into DLQ."""
    job_try = int(ctx.get("job_try", 1))
    if is_transient_error(exc) and job_try <= MAX_TRANSIENT_RETRIES:
        delay = compute_retry_delay_seconds(job_try - 1)
        raise Retry(defer=delay) from exc

    await record_dlq_failure(
        db=db,
        rds=rds,
        task_id=task_id,
        chain_id=chain_id,
        business_date=business_date,
        stage=stage,
        exc=exc,
        attempt_count=job_try,
    )
    # Track DLQ failures for alerting (NightlyForecastFailed)
    sisa_nightly_forecast_failures_total.labels(chain_id=chain_id, stage=stage).inc()
    if db is not None:
        with contextlib.suppress(Exception):
            await db["job_runs"].update_one(
                {"chain_id": chain_id, "business_date": business_date},
                {"$set": {"status": "failed", "finished_at": now_utc()}},
            )


def _record_job_metrics(job_name: str, status: str, started_perf: float) -> None:
    """Record ARQ job completion/retry/failure count and duration histogram."""
    elapsed = max(0.0, time.perf_counter() - started_perf)
    sisa_job_runs_total.labels(job_name=job_name, status=status).inc()
    sisa_job_duration_seconds.labels(job_name=job_name, status=status).observe(elapsed)


def _resolve_ctx_deps(ctx: dict[str, Any]) -> tuple[Any, Any, Settings]:
    """Read db, redis, and settings from ARQ worker ctx."""
    settings: Settings = ctx.get("settings") or get_settings()
    return (ctx.get("db"), ctx.get("redis"), settings)


# --- Worker Lifecycle Hooks ---
async def startup(ctx: dict[str, Any]) -> None:
    """Initialize logging, OTel, Prometheus metrics server, MongoDB 7, and Redis 7."""
    configure_logging()
    settings = get_settings()
    ctx["settings"] = settings

    worker_service_name = (
        "sisa-worker" if settings.otel_service_name == "sisa-api" else settings.otel_service_name
    )
    configure_telemetry(
        service_name=worker_service_name,
        otlp_endpoint=settings.otel_exporter_otlp_endpoint,
        release_color=settings.sisa_release_color,
    )
    if (
        settings.metrics_enabled
        and settings.worker_metrics_port > 0
        and settings.worker_metrics_port not in _STARTED_METRICS_PORTS
    ):
        with contextlib.suppress(OSError):
            start_http_server(settings.worker_metrics_port)
            _STARTED_METRICS_PORTS.add(settings.worker_metrics_port)

    if ctx.get("db") is None:
        mongo_client = create_mongo_client(settings.mongo_uri)
        db = mongo_client[settings.mongo_db]
        ctx["mongo_client"] = mongo_client
        ctx["db"] = db
        if await ping_mongo(db, timeout_s=1.0) == "ok":
            await ensure_collections_and_indexes(db)

    if ctx.get("db") is not None:
        await hydrate_ml_metrics_from_db(
            ctx.get("db"),
            default_chain_id=settings.sisa_default_chain_id,
        )

    if ctx.get("redis") is None:
        ctx["redis"] = create_redis_client(settings.redis_url)
        ctx["owned_redis"] = True


async def shutdown(ctx: dict[str, Any]) -> None:
    """Flush/shut down telemetry and close worker-owned Redis and MongoDB clients."""
    flush_telemetry()
    shutdown_telemetry()
    if ctx.get("owned_redis") and ctx.get("redis") is not None:
        await ctx["redis"].aclose()
    if ctx.get("mongo_client") is not None:
        await ctx["mongo_client"].close()


# --- ARQ Worker Tasks ---
async def health_ping(ctx: dict[str, Any]) -> dict[str, str]:
    """Minimal liveness task to validate ARQ worker registration."""
    _ = ctx
    return {"status": "ok", "worker": "sisa_arq"}


async def infer_chain_forecasts(
    ctx: dict[str, Any],
    chain_id: str,
    business_date: str | None = None,
    model_version_id: str | None = None,
) -> dict[str, Any]:
    """Claim job_runs idempotently, run ML inference, persist forecasts, and warm Redis."""
    db, rds, settings = _resolve_ctx_deps(ctx)
    b_date = business_date or today_myt_str()
    task_id = str(ctx.get("job_id") or f"infer:{chain_id}:{b_date}")
    started_at = now_utc()
    started_perf = time.perf_counter()
    tracer = get_tracer("sisa.worker")

    with tracer.start_as_current_span("sisa.worker.infer_chain_forecasts") as span:
        span.set_attribute("sisa.chain_id", chain_id)
        span.set_attribute("sisa.business_date", b_date)
        span.set_attribute("sisa.job_id", task_id)
        try:
            if db is None:
                raise ConnectionError("MongoDB handle missing from worker context")

            # Idempotent job_runs claim (skip only if already completed for same model_version_id)
            existing_run = await db["job_runs"].find_one(
                {"chain_id": chain_id, "business_date": b_date}
            )
            if (
                existing_run is not None
                and existing_run.get("status") == "completed"
                and (
                    model_version_id is None
                    or existing_run.get("model_version_id") == model_version_id
                )
            ):
                _record_job_metrics("infer_chain_forecasts", "skipped", started_perf)
                span.set_attribute("sisa.job_status", "skipped_already_completed")
                return {
                    "status": "skipped_already_completed",
                    "chain_id": chain_id,
                    "business_date": b_date,
                    "model_version_id": existing_run.get("model_version_id"),
                }

            await db["job_runs"].update_one(
                {"chain_id": chain_id, "business_date": b_date},
                {
                    "$set": {
                        "chain_id": chain_id,
                        "business_date": b_date,
                        "status": "running",
                        "started_at": started_at,
                    }
                },
                upsert=True,
            )

            model_doc = None
            if model_version_id is not None:
                model_doc = await db["model_versions"].find_one(
                    {"chain_id": chain_id, "model_version_id": model_version_id}
                )
                if model_doc is None:
                    model_doc = await db["model_versions"].find_one(
                        {"chain_id": "__global__", "model_version_id": model_version_id}
                    )

            summary = await infer_and_persist_chain_forecasts(
                db=db,
                rds=rds,
                chain_id=chain_id,
                business_date=b_date,
                model_version_doc=model_doc,
                mlflow_uri=settings.mlflow_tracking_uri,
                experiment_name=settings.mlflow_experiment_name,
                allow_local_mlflow_fallback=settings.mlflow_local_fallback_enabled,
            )

            cutoff_dt = datetime.fromisoformat(f"{b_date}T00:00:00+08:00").astimezone(UTC_TZ)
            await db["job_runs"].update_one(
                {"chain_id": chain_id, "business_date": b_date},
                {
                    "$set": {
                        "status": "completed",
                        "cutoff_ts": cutoff_dt,
                        "finished_at": now_utc(),
                        "model_version_id": summary.get("model_version_id"),
                        "summary": summary,
                    }
                },
            )
            _record_job_metrics("infer_chain_forecasts", "completed", started_perf)
            sisa_nightly_forecast_last_success_timestamp_seconds.labels(chain_id=chain_id).set(
                time.time()
            )
            span.set_attribute("sisa.job_status", "completed")
            return {
                "status": "completed",
                "chain_id": chain_id,
                "business_date": b_date,
                **summary,
            }
        except Retry as exc:
            _record_job_metrics("infer_chain_forecasts", "retry", started_perf)
            span.record_exception(exc)
            raise
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR))
            try:
                await _handle_task_exception(
                    ctx,
                    db=db,
                    rds=rds,
                    task_id=task_id,
                    chain_id=chain_id,
                    business_date=b_date,
                    stage="infer_chain_forecasts",
                    exc=exc,
                )
            except Retry:
                _record_job_metrics("infer_chain_forecasts", "retry", started_perf)
                raise
            _record_job_metrics("infer_chain_forecasts", "failed", started_perf)
            raise


async def recompute_chain_features(
    ctx: dict[str, Any],
    chain_id: str,
    from_business_date: str,
) -> dict[str, Any]:
    """Re-run active forecast inference after late-arriving historical POS/CSV sales."""
    db, rds, settings = _resolve_ctx_deps(ctx)
    b_date = today_myt_str()
    task_id = str(ctx.get("job_id") or f"recompute:{chain_id}:{from_business_date}")
    started_perf = time.perf_counter()
    tracer = get_tracer("sisa.worker")

    with tracer.start_as_current_span("sisa.worker.recompute_chain_features") as span:
        span.set_attribute("sisa.chain_id", chain_id)
        span.set_attribute("sisa.business_date", b_date)
        span.set_attribute("sisa.job_id", task_id)
        try:
            if db is None:
                raise ConnectionError("MongoDB handle missing from worker context")
            summary = await infer_and_persist_chain_forecasts(
                db=db,
                rds=rds,
                chain_id=chain_id,
                business_date=b_date,
                mlflow_uri=settings.mlflow_tracking_uri,
                experiment_name=settings.mlflow_experiment_name,
                allow_local_mlflow_fallback=settings.mlflow_local_fallback_enabled,
            )
            _record_job_metrics("recompute_chain_features", "completed", started_perf)
            span.set_attribute("sisa.job_status", "completed")
            return {
                "status": "completed",
                "chain_id": chain_id,
                "from_business_date": from_business_date,
                "business_date": b_date,
                **summary,
            }
        except Retry as exc:
            _record_job_metrics("recompute_chain_features", "retry", started_perf)
            span.record_exception(exc)
            raise
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR))
            try:
                await _handle_task_exception(
                    ctx,
                    db=db,
                    rds=rds,
                    task_id=task_id,
                    chain_id=chain_id,
                    business_date=b_date,
                    stage="recompute_chain_features",
                    exc=exc,
                )
            except Retry:
                _record_job_metrics("recompute_chain_features", "retry", started_perf)
                raise
            _record_job_metrics("recompute_chain_features", "failed", started_perf)
            raise


async def run_chain_backtest(
    ctx: dict[str, Any],
    chain_id: str,
    n_folds: int = 4,
) -> dict[str, Any]:
    """Execute rolling-origin training and backtest for chain_id via sisa_ml."""
    db, rds, settings = _resolve_ctx_deps(ctx)
    b_date = today_myt_str()
    task_id = str(ctx.get("job_id") or f"backtest:{chain_id}:{b_date}")
    started_perf = time.perf_counter()
    tracer = get_tracer("sisa.worker")

    with tracer.start_as_current_span("sisa.worker.run_chain_backtest") as span:
        span.set_attribute("sisa.chain_id", chain_id)
        span.set_attribute("sisa.business_date", b_date)
        span.set_attribute("sisa.job_id", task_id)
        try:
            if db is None:
                raise ConnectionError("MongoDB handle missing from worker context")
            summary = await run_chain_backtest_and_persist(
                db=db,
                chain_id=chain_id,
                n_folds=n_folds,
                mlflow_uri=settings.mlflow_tracking_uri,
                experiment_name=settings.mlflow_experiment_name,
                allow_local_mlflow_fallback=settings.mlflow_local_fallback_enabled,
            )
            _record_job_metrics("run_chain_backtest", "completed", started_perf)
            span.set_attribute("sisa.job_status", "completed")
            return {"status": "completed", "chain_id": chain_id, **summary}
        except Retry as exc:
            _record_job_metrics("run_chain_backtest", "retry", started_perf)
            span.record_exception(exc)
            raise
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR))
            try:
                await _handle_task_exception(
                    ctx,
                    db=db,
                    rds=rds,
                    task_id=task_id,
                    chain_id=chain_id,
                    business_date=b_date,
                    stage="run_chain_backtest",
                    exc=exc,
                )
            except Retry:
                _record_job_metrics("run_chain_backtest", "retry", started_perf)
                raise
            _record_job_metrics("run_chain_backtest", "failed", started_perf)
            raise


# --- ARQ Worker Settings ---
class WorkerSettings:
    """ARQ WorkerSettings entrypoint (`arq app.worker.arq_app.WorkerSettings`)."""

    functions = [
        health_ping,
        infer_chain_forecasts,
        recompute_chain_features,
        run_chain_backtest,
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(os.getenv("REDIS_URL", DEFAULT_REDIS_URL))
    max_tries = MAX_TRANSIENT_RETRIES + 1
    job_timeout = 300
    keep_result = 3600
