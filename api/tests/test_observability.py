"""Unit and integration tests for API/Worker OpenTelemetry, Prometheus, and blue-green headers."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import AsyncClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import CONTENT_TYPE_LATEST

from app.config import Settings, get_settings
from app.core.observability import flush_telemetry, hydrate_ml_metrics_from_db
from app.core.time import UTC_TZ, today_myt_date
from app.main import app, create_app
from app.worker import arq_app
from tests.conftest import _InMemoryAsyncMongoDB


# --- Helper Fixture for In-Memory Span Capture ---
@pytest.fixture
def span_exporter() -> InMemorySpanExporter:
    """Attach an InMemorySpanExporter to the active SDK TracerProvider."""
    provider = trace.get_tracer_provider()
    assert isinstance(provider, TracerProvider)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


# --- /metrics & /healthz Blue-Green Header Tests ---
def test_metrics_endpoint_is_public_and_exposes_prometheus_series() -> None:
    """Verify GET /metrics requires no JWT and returns Prometheus text exposition."""
    with TestClient(app) as client:
        health_resp = client.get("/healthz")
        assert health_resp.status_code == 200
        assert health_resp.headers.get("X-Sisa-Release-Color") == "standard"
        assert set(health_resp.json().keys()) == {
            "status",
            "mongo",
            "redis",
            "mlflow",
            "timezone",
        }

        metrics_resp = client.get("/metrics")

    assert metrics_resp.status_code == 200
    assert metrics_resp.headers["content-type"].startswith(CONTENT_TYPE_LATEST.split(";")[0])
    body = metrics_resp.text
    assert "sisa_api_requests_total" in body
    assert "sisa_api_request_duration_seconds_bucket" in body
    assert "sisa_build_info" in body
    assert 'route="/healthz"' in body


def test_healthz_release_color_header_reflects_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify X-Sisa-Release-Color and sisa_build_info reflect SISA_RELEASE_COLOR."""
    monkeypatch.setenv("SISA_RELEASE_COLOR", "green")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "sisa-api-green")
    get_settings.cache_clear()
    try:
        green_app = create_app()
        with TestClient(green_app) as client:
            resp = client.get("/healthz")
            assert resp.status_code == 200
            assert resp.headers.get("X-Sisa-Release-Color") == "green"
            assert set(resp.json().keys()) == {
                "status",
                "mongo",
                "redis",
                "mlflow",
                "timezone",
            }
            metrics_body = client.get("/metrics").text
            assert (
                'sisa_build_info{color="green",service="sisa-api-green",version="0.1.0"} 1.0'
                in metrics_body
            )
    finally:
        get_settings.cache_clear()


# --- OTel Span & Repeated Lifespan Flush Survival Tests ---
def test_otel_http_spans_and_repeated_testclient_lifespans(
    span_exporter: InMemorySpanExporter,
) -> None:
    """Verify HTTP spans record matched routes without PII and survive repeated lifespans."""
    with TestClient(app) as client1:
        r1 = client1.get("/healthz?email=leak@example.com")
        assert r1.status_code == 200

    # Second TestClient lifespan must still emit spans (flush_telemetry never calls shutdown)
    with TestClient(app) as client2:
        r2_health = client2.get("/healthz")
        assert r2_health.status_code == 200
        r2 = client2.get("/nonexistent/arbitrary-path-12345")
        assert r2.status_code == 404

    assert flush_telemetry() is True
    spans = [
        s
        for s in span_exporter.get_finished_spans()
        if s.instrumentation_scope is not None and s.instrumentation_scope.name == "sisa.api.http"
    ]
    health_spans = [s for s in spans if s.name == "GET /healthz"]
    unmatched_spans = [s for s in spans if s.name == "GET __unmatched__"]

    assert len(health_spans) >= 2
    assert len(unmatched_spans) >= 1

    latest_health = health_spans[-1]
    assert latest_health.attributes is not None
    assert latest_health.attributes["http.method"] == "GET"
    assert latest_health.attributes["http.route"] == "/healthz"
    assert latest_health.attributes["http.status_code"] == 200
    assert "sisa.color" in latest_health.attributes
    attr_dump = str(dict(latest_health.attributes))
    assert "leak@example.com" not in attr_dump


# --- MongoDB Startup Metric Hydration Tests ---
async def test_lifespan_hydrates_ml_metrics_from_mongodb() -> None:
    """Verify startup hydration populates outlet bias/WAPE, feature PSI, and job timestamp."""
    db = _InMemoryAsyncMongoDB()
    finished_dt = datetime(2026, 11, 27, 4, 5, tzinfo=UTC_TZ)
    await db["model_versions"].insert_one(
        {
            "chain_id": "chn_hydrate_test",
            "model_version_id": "lgbm_hydrate_v1",
            "status": "champion",
            "trained_at": finished_dt,
            "outlet_metrics": {
                "out_hyd_01": {"wape": 0.165, "bias": -0.014},
            },
            "feature_drift_psi": {
                "lag_168h": 0.082,
                "temp_c": 0.041,
            },
            "drift_series": [{"fold": 1, "psi": 0.0}, {"fold": 2, "psi": 0.05}],
        }
    )
    await db["job_runs"].insert_one(
        {
            "chain_id": "chn_hydrate_test",
            "business_date": "2026-11-27",
            "status": "completed",
            "finished_at": finished_dt,
            "model_version_id": "lgbm_hydrate_v1",
            "summary": {},
        }
    )

    test_app = create_app()
    test_app.state.db = db
    test_app.state.redis = None

    with TestClient(test_app) as client:
        metrics_body = client.get("/metrics").text

    assert (
        'sisa_forecast_bias_by_outlet{chain_id="chn_hydrate_test",'
        'model_version_id="lgbm_hydrate_v1",outlet_id="out_hyd_01"} -0.014' in metrics_body
    )
    assert (
        'sisa_forecast_wape_by_outlet{chain_id="chn_hydrate_test",'
        'model_version_id="lgbm_hydrate_v1",outlet_id="out_hyd_01"} 0.165' in metrics_body
    )
    assert (
        'sisa_feature_drift_psi{chain_id="chn_hydrate_test",feature_name="lag_168h",'
        'model_version_id="lgbm_hydrate_v1"} 0.082' in metrics_body
    )
    assert (
        'sisa_model_drift_psi{chain_id="chn_hydrate_test",fold="2",'
        'model_version_id="lgbm_hydrate_v1"} 0.05' in metrics_body
    )
    assert (
        'sisa_nightly_forecast_last_success_timestamp_seconds{chain_id="chn_hydrate_test"}'
        in metrics_body
    )

    # Also verify direct call with None DB is safe no-op
    await hydrate_ml_metrics_from_db(None)


# --- Worker OTel & Prometheus Instrumentation Tests ---
async def test_worker_startup_shutdown_and_task_instrumentation(
    api_client: AsyncClient,
    test_env: dict[str, Any],
    span_exporter: InMemorySpanExporter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify worker startup skips port bind when port<=0 and tasks emit spans & metrics."""
    db = test_env["db"]
    rds = test_env["redis"]
    settings = Settings(
        _env_file=None,
        MONGO_URI=test_env["settings"].mongo_uri,
        MONGO_DB=test_env["settings"].mongo_db,
        REDIS_URL=test_env["settings"].redis_url,
        MLFLOW_TRACKING_URI=test_env["settings"].mlflow_tracking_uri,
        WORKER_METRICS_PORT=0,
        SISA_METRICS_ENABLED=True,
    )
    monkeypatch.setattr(arq_app, "get_settings", lambda: settings)

    shutdown_called = False

    def _spy_shutdown() -> None:
        nonlocal shutdown_called
        shutdown_called = True

    monkeypatch.setattr(arq_app, "shutdown_telemetry", _spy_shutdown)

    worker_ctx: dict[str, Any] = {"db": db, "redis": rds, "job_try": 1}
    await arq_app.startup(worker_ctx)
    assert worker_ctx["settings"].worker_metrics_port == 0

    run_date = (today_myt_date() + timedelta(days=5)).isoformat()
    res = await arq_app.infer_chain_forecasts(worker_ctx, "chn_kopi_kawan", run_date)
    assert res["status"] == "completed"

    recomp_res = await arq_app.recompute_chain_features(worker_ctx, "chn_kopi_kawan", run_date)
    assert recomp_res["status"] == "completed"

    # Deterministic failure increments sisa_nightly_forecast_failures_total
    with pytest.raises(ValueError):
        await arq_app.run_chain_backtest(worker_ctx, "chn_missing_obs_chain", 3)

    await arq_app.shutdown(worker_ctx)
    assert shutdown_called is True

    flush_telemetry()
    span_names = {s.name for s in span_exporter.get_finished_spans()}
    assert "sisa.worker.infer_chain_forecasts" in span_names
    assert "sisa.worker.recompute_chain_features" in span_names
    assert "sisa.worker.run_chain_backtest" in span_names

    metrics_resp = await api_client.get("/metrics")
    assert metrics_resp.status_code == 200
    body = metrics_resp.text
    assert 'sisa_job_runs_total{job_name="infer_chain_forecasts",status="completed"}' in body
    assert 'sisa_job_runs_total{job_name="recompute_chain_features",status="completed"}' in body
    assert 'sisa_job_runs_total{job_name="run_chain_backtest",status="failed"}' in body
    assert (
        'sisa_nightly_forecast_failures_total{chain_id="chn_missing_obs_chain",stage="run_chain_backtest"}'
        in body
    )
    assert 'sisa_nightly_forecast_last_success_timestamp_seconds{chain_id="chn_kopi_kawan"}' in body
