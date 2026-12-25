"""OpenTelemetry tracing and Prometheus metrics instrumentation for Sisa API & Worker."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request, Response
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode
from prometheus_client import REGISTRY, Counter, Gauge, Histogram

from app.core.time import UTC_TZ
from sisa_ml.observability import (
    record_ml_observability_metrics,
    sisa_feature_drift_psi,
    sisa_forecast_bias_by_outlet,
    sisa_forecast_wape_by_outlet,
    sisa_model_drift_psi,
)

# --- Re-exported ML Metrics ---
__all__ = [
    "configure_telemetry",
    "flush_telemetry",
    "get_tracer",
    "hydrate_ml_metrics_from_db",
    "install_http_observability_middleware",
    "shutdown_telemetry",
    "sisa_api_request_duration_seconds",
    "sisa_api_requests_total",
    "sisa_build_info",
    "sisa_feature_drift_psi",
    "sisa_forecast_bias_by_outlet",
    "sisa_forecast_wape_by_outlet",
    "sisa_job_duration_seconds",
    "sisa_job_runs_total",
    "sisa_model_drift_psi",
    "sisa_nightly_forecast_failures_total",
    "sisa_nightly_forecast_last_success_timestamp_seconds",
]

_ATTACHED_OTLP_ENDPOINTS: set[str] = set()
_API_LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.3, 0.5, 1.0, 2.5, 5.0)
_JOB_DURATION_BUCKETS = (0.5, 1.0, 5.0, 15.0, 30.0, 60.0, 120.0, 300.0, 600.0)


# --- Safe Prometheus Metric Registration ---
def _get_or_create_metric(
    metric_cls: type[Any],
    name: str,
    documentation: str,
    labelnames: tuple[str, ...],
    **kwargs: Any,
) -> Any:
    """Register a Prometheus metric idempotently on the default CollectorRegistry."""
    existing = getattr(REGISTRY, "_names_to_collectors", {}).get(name)
    if existing is not None:
        return existing
    try:
        return metric_cls(name, documentation, labelnames, **kwargs)
    except ValueError:
        recovered = getattr(REGISTRY, "_names_to_collectors", {}).get(name)
        if recovered is not None:
            return recovered
        raise


sisa_api_requests_total: Counter = _get_or_create_metric(
    Counter,
    "sisa_api_requests_total",
    "Total HTTP requests served by Sisa API",
    ("method", "route", "status_code"),
)
sisa_api_request_duration_seconds: Histogram = _get_or_create_metric(
    Histogram,
    "sisa_api_request_duration_seconds",
    "HTTP request latency distribution in seconds by method, route template, and status",
    ("method", "route", "status_code"),
    buckets=_API_LATENCY_BUCKETS,
)
sisa_job_duration_seconds: Histogram = _get_or_create_metric(
    Histogram,
    "sisa_job_duration_seconds",
    "ARQ background job execution duration in seconds",
    ("job_name", "status"),
    buckets=_JOB_DURATION_BUCKETS,
)
sisa_job_runs_total: Counter = _get_or_create_metric(
    Counter,
    "sisa_job_runs_total",
    "Total ARQ background job executions by job name and outcome status",
    ("job_name", "status"),
)
sisa_nightly_forecast_failures_total: Counter = _get_or_create_metric(
    Counter,
    "sisa_nightly_forecast_failures_total",
    "Total unrecoverable nightly forecast job failures recorded to DLQ",
    ("chain_id", "stage"),
)
sisa_nightly_forecast_last_success_timestamp_seconds: Gauge = _get_or_create_metric(
    Gauge,
    "sisa_nightly_forecast_last_success_timestamp_seconds",
    "Unix timestamp of the latest successful nightly forecast inference per chain",
    ("chain_id",),
)
sisa_build_info: Gauge = _get_or_create_metric(
    Gauge,
    "sisa_build_info",
    "Active Sisa service build and blue-green release color metadata",
    ("service", "color", "version"),
)


# --- OpenTelemetry Configuration & Lifecycle ---
def configure_telemetry(
    service_name: str = "sisa-api",
    otlp_endpoint: str | None = None,
    release_color: str = "standard",
    version: str = "0.1.0",
) -> TracerProvider:
    """Idempotently configure global TracerProvider and optional OTLP HTTP exporter."""
    current = trace.get_tracer_provider()
    if isinstance(current, TracerProvider):
        provider = current
    else:
        resource = Resource.create(
            {
                "service.name": service_name,
                "sisa.color": release_color,
            }
        )
        provider = TracerProvider(resource=resource)
        trace.set_tracer_provider(provider)

    if otlp_endpoint:
        cleaned = otlp_endpoint.strip().rstrip("/")
        if cleaned.startswith(("http://", "https://")) and cleaned not in _ATTACHED_OTLP_ENDPOINTS:
            exporter = OTLPSpanExporter(endpoint=f"{cleaned}/v1/traces")
            provider.add_span_processor(BatchSpanProcessor(exporter))
            _ATTACHED_OTLP_ENDPOINTS.add(cleaned)

    sisa_build_info.labels(service=service_name, color=release_color, version=version).set(1)
    return provider


def get_tracer(name: str = "sisa.api") -> trace.Tracer:
    """Return an OpenTelemetry Tracer instance."""
    return trace.get_tracer(name)


def flush_telemetry(timeout_millis: int = 2000) -> bool:
    """Flush buffered spans without shutting down the global TracerProvider."""
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        return bool(provider.force_flush(timeout_millis=timeout_millis))
    return True


def shutdown_telemetry() -> None:
    """Shut down the active TracerProvider cleanly at worker/process exit."""
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        with contextlib.suppress(Exception):
            provider.shutdown()


# --- FastAPI HTTP Tracing & Latency Middleware ---
def install_http_observability_middleware(
    application: FastAPI,
    *,
    release_color: str = "standard",
    metrics_enabled: bool = True,
) -> None:
    """Attach HTTP span tracing and Prometheus latency/counter middleware to FastAPI."""

    @application.middleware("http")
    async def _observability_http_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        tracer = get_tracer("sisa.api.http")
        method = request.method
        start_time = time.perf_counter()
        status_code = 500
        route_template = "__unmatched__"

        # Record only low-cardinality route templates and status codes (zero PII)
        with tracer.start_as_current_span(
            f"{method} {request.url.path}",
            kind=SpanKind.SERVER,
        ) as span:
            span.set_attribute("http.method", method)
            span.set_attribute("sisa.color", release_color)
            try:
                response = await call_next(request)
                status_code = response.status_code
                matched_route = request.scope.get("route")
                matched_path = getattr(matched_route, "path", None)
                if isinstance(matched_path, str) and matched_path:
                    route_template = matched_path
                span.update_name(f"{method} {route_template}")
                span.set_attribute("http.route", route_template)
                span.set_attribute("http.status_code", status_code)
                if status_code >= 500:
                    span.set_status(Status(StatusCode.ERROR))
                return response
            except Exception as exc:
                matched_route = request.scope.get("route")
                matched_path = getattr(matched_route, "path", None)
                if isinstance(matched_path, str) and matched_path:
                    route_template = matched_path
                span.update_name(f"{method} {route_template}")
                span.set_attribute("http.route", route_template)
                span.set_attribute("http.status_code", status_code)
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR))
                raise
            finally:
                if metrics_enabled:
                    elapsed = max(0.0, time.perf_counter() - start_time)
                    status_str = str(status_code)
                    sisa_api_requests_total.labels(
                        method=method,
                        route=route_template,
                        status_code=status_str,
                    ).inc()
                    sisa_api_request_duration_seconds.labels(
                        method=method,
                        route=route_template,
                        status_code=status_str,
                    ).observe(elapsed)


# --- Startup MongoDB Metric Hydration ---
async def hydrate_ml_metrics_from_db(
    db: Any,
    default_chain_id: str = "chn_kopi_kawan",
) -> None:
    """Best-effort hydrate ML drift/accuracy & nightly timestamp gauges from MongoDB."""
    if db is None:
        return

    with contextlib.suppress(Exception):
        champion_docs = (
            await db["model_versions"]
            .find({"status": "champion"})
            .sort([("trained_at", -1)])
            .to_list(length=50)
        )
        for doc in champion_docs:
            raw_chain = str(doc.get("chain_id") or "")
            target_chain = default_chain_id if raw_chain in ("", "__global__") else raw_chain
            mvid = str(doc.get("model_version_id") or "")
            if not mvid:
                continue
            record_ml_observability_metrics(
                chain_id=target_chain,
                model_version_id=mvid,
                outlet_metrics=doc.get("outlet_metrics"),
                feature_drift_psi=doc.get("feature_drift_psi"),
                drift_points=doc.get("drift_series"),
            )

    with contextlib.suppress(Exception):
        completed_jobs = (
            await db["job_runs"]
            .find({"status": "completed"})
            .sort([("finished_at", -1)])
            .to_list(length=100)
        )
        latest_ts_by_chain: dict[str, float] = {}
        latest_summary_by_chain: dict[str, tuple[str, dict[str, Any]]] = {}
        for job in completed_jobs:
            cid = str(job.get("chain_id") or "")
            if not cid:
                continue
            finished_at = job.get("finished_at")
            if isinstance(finished_at, datetime):
                ts_utc = (
                    finished_at.replace(tzinfo=UTC_TZ)
                    if finished_at.tzinfo is None
                    else finished_at.astimezone(UTC_TZ)
                )
                epoch_s = ts_utc.timestamp()
                if cid not in latest_ts_by_chain or epoch_s > latest_ts_by_chain[cid]:
                    latest_ts_by_chain[cid] = epoch_s
            summary = job.get("summary")
            mvid = str(job.get("model_version_id") or "")
            if isinstance(summary, dict) and mvid and cid not in latest_summary_by_chain:
                latest_summary_by_chain[cid] = (mvid, summary)

        for cid, epoch_s in latest_ts_by_chain.items():
            sisa_nightly_forecast_last_success_timestamp_seconds.labels(chain_id=cid).set(epoch_s)

        for cid, (mvid, summary) in latest_summary_by_chain.items():
            if summary.get("outlet_metrics") or summary.get("feature_drift_psi"):
                record_ml_observability_metrics(
                    chain_id=cid,
                    model_version_id=mvid,
                    outlet_metrics=summary.get("outlet_metrics"),
                    feature_drift_psi=summary.get("feature_drift_psi"),
                )
