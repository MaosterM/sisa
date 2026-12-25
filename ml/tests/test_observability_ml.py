"""Unit and integration tests for ML observability, feature PSI drift, and OTel spans."""

from __future__ import annotations

import math
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import generate_latest

from sisa_ml.backtest.engine import ForecastMetrics, run_rolling_backtest
from sisa_ml.bootstrap import run_bootstrap
from sisa_ml.data.synthetic import generate_synthetic_dataset
from sisa_ml.observability import (
    DRIFT_FEATURE_COLUMNS,
    _get_or_create_gauge,
    compute_feature_drift_psi,
    init_ml_tracer,
    record_ml_observability_metrics,
    start_ml_span,
)


# --- Feature Drift PSI Tests ---
def test_compute_feature_drift_psi_identical_shifted_and_nullable() -> None:
    """Verify PSI is ~0 for identical frames, >0.25 for shifted frames, and null-safe."""
    n = 120
    ref_df = pl.DataFrame(
        {
            "lag_168h": [float(i % 20) if i % 7 != 0 else None for i in range(n)],
            "roll_mean_7d": [10.0 + (i % 15) * 0.5 for i in range(n)],
            "roll_mean_28d": [12.0 + (i % 10) * 0.4 for i in range(n)],
            "temp_c": [27.0 + (i % 8) * 0.6 for i in range(n)],
            "precip_mm": [0.0 if i % 3 else 4.5 for i in range(n)],
        }
    )

    same_psi = compute_feature_drift_psi(ref_df, ref_df)
    assert set(same_psi.keys()) == set(DRIFT_FEATURE_COLUMNS)
    for val in same_psi.values():
        assert val == 0.0

    # Shift lag_168h and temp_c substantially so PSI > 0.25
    cur_df = ref_df.with_columns(
        (pl.col("lag_168h") + 50.0).alias("lag_168h"),
        (pl.col("temp_c") + 10.0).alias("temp_c"),
    )
    shifted_psi = compute_feature_drift_psi(ref_df, cur_df)
    assert shifted_psi["lag_168h"] > 0.25
    assert shifted_psi["temp_c"] > 0.25
    assert shifted_psi["roll_mean_7d"] == 0.0

    # Empty or missing columns must degrade gracefully to 0.0
    empty_df = ref_df.clear()
    empty_psi = compute_feature_drift_psi(empty_df, ref_df)
    assert all(v == 0.0 for v in empty_psi.values())


# --- BacktestReport Per-Outlet & Feature Drift Integration Tests ---
def test_backtest_report_populates_outlet_metrics_and_feature_drift_psi() -> None:
    """Verify run_rolling_backtest computes per-outlet WAPE/Bias and feature_drift_psi."""
    ds = generate_synthetic_dataset(days=45, seed=42, end_date=date(2026, 4, 5))
    sub_out = ds.outlets_df.filter(pl.col("chain_id") == "chn_kopi_kawan").head(2)
    sub_itm = ds.items_df.filter(pl.col("chain_id") == "chn_kopi_kawan").head(2)
    sub_sales = ds.sales_df.filter(
        (pl.col("chain_id") == "chn_kopi_kawan")
        & pl.col("outlet_id").is_in(sub_out["outlet_id"].to_list())
        & pl.col("item_id").is_in(sub_itm["item_id"].to_list())
    )

    report = run_rolling_backtest(
        sales_df=sub_sales,
        outlets_df=sub_out,
        items_df=sub_itm,
        end_date=date(2026, 4, 5),
        weather_df=ds.weather_df,
        n_folds=3,
        ets_model="ANA",
        lgbm_max_train_days=28,
        lgbm_n_estimators=20,
        run_ets=False,
    )

    expected_outlets = set(sub_out["outlet_id"].to_list())
    assert set(report.outlet_metrics.keys()) == expected_outlets
    for m in report.outlet_metrics.values():
        assert isinstance(m, ForecastMetrics)
        assert m.wape >= 0.0
        assert math.isfinite(m.bias)

    assert set(report.feature_drift_psi.keys()) == set(DRIFT_FEATURE_COLUMNS)
    for psi_val in report.feature_drift_psi.values():
        assert psi_val >= 0.0
        assert math.isfinite(psi_val)


# --- Prometheus Gauge & Duplicate Registration Tests ---
def test_record_ml_observability_metrics_and_duplicate_safety() -> None:
    """Verify ML Prometheus gauges update cleanly and resist duplicate registration."""
    dup_gauge = _get_or_create_gauge(
        "sisa_forecast_bias_by_outlet",
        "duplicate test",
        ("chain_id", "outlet_id", "model_version_id"),
    )
    assert dup_gauge is not None

    record_ml_observability_metrics(
        chain_id="chn_obs_ml",
        model_version_id="lgbm_obs_v1",
        outlet_metrics={
            "out_obs_01": ForecastMetrics(
                wape=0.18,
                bias=-0.015,
                pinball_loss=1.2,
                pinball_p10=0.9,
                pinball_p50=1.5,
                pinball_p90=1.2,
                coverage_80=0.81,
                n_rows=100,
                n_active_rows=80,
            ),
            "out_obs_02": {"wape": 0.21, "bias": 0.012},
        },
        feature_drift_psi={"lag_168h": 0.07, "temp_c": 0.03},
        drift_points=[{"fold": 1, "psi": 0.0}, {"fold": 2, "psi": 0.04}],
    )

    body = generate_latest().decode("utf-8")
    assert (
        'sisa_forecast_bias_by_outlet{chain_id="chn_obs_ml",model_version_id="lgbm_obs_v1",'
        'outlet_id="out_obs_01"} -0.015'
    ) in body
    assert (
        'sisa_forecast_wape_by_outlet{chain_id="chn_obs_ml",model_version_id="lgbm_obs_v1",'
        'outlet_id="out_obs_02"} 0.21'
    ) in body
    assert (
        'sisa_feature_drift_psi{chain_id="chn_obs_ml",feature_name="lag_168h",'
        'model_version_id="lgbm_obs_v1"} 0.07'
    ) in body
    assert (
        'sisa_model_drift_psi{chain_id="chn_obs_ml",fold="2",model_version_id="lgbm_obs_v1"} 0.04'
    ) in body


# --- OpenTelemetry ML Span Tests ---
def test_ml_tracer_emits_spans() -> None:
    """Verify init_ml_tracer and start_ml_span emit spans to the active TracerProvider."""
    init_ml_tracer("sisa-ml-test")
    provider = trace.get_tracer_provider()
    assert isinstance(provider, TracerProvider)

    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    with start_ml_span("sisa.ml.unit_test_span", {"sisa.chain_id": "chn_obs_ml", "sisa.folds": 4}):
        pass

    provider.force_flush()
    spans = [s for s in exporter.get_finished_spans() if s.name == "sisa.ml.unit_test_span"]
    assert len(spans) == 1
    assert spans[0].attributes is not None
    assert spans[0].attributes["sisa.chain_id"] == "chn_obs_ml"
    assert spans[0].attributes["sisa.folds"] == 4


# --- Bootstrap Persistence of Outlet Metrics & Feature PSI ---
def test_bootstrap_persists_outlet_metrics_and_feature_psi(tmp_path: Path) -> None:
    """Verify run_bootstrap stores outlet_metrics & feature_drift_psi in MongoDB."""
    from tests.test_bootstrap import _InMemoryMongoDB, _InMemoryRedis

    db = _InMemoryMongoDB()
    rds = _InMemoryRedis()
    mlflow_uri = (tmp_path / "mlruns_obs").resolve().as_uri()
    ref_date = date(2026, 11, 27)

    run_bootstrap(
        mlflow_uri=mlflow_uri,
        days=120,
        seed=42,
        reference_date=ref_date,
        folds=4,
        mongo_db=db,
        redis_client=rds,
    )

    champ: dict[str, Any] | None = db["model_versions"].find_one({"status": "champion"})
    assert champ is not None
    assert "outlet_metrics" in champ and len(champ["outlet_metrics"]) == 5
    assert "feature_drift_psi" in champ
    assert set(champ["feature_drift_psi"].keys()) == set(DRIFT_FEATURE_COLUMNS)

    job_run = db["job_runs"].find_one(
        {"chain_id": "chn_kopi_kawan", "business_date": ref_date.isoformat()}
    )
    assert job_run is not None
    assert "outlet_metrics" in job_run["summary"]
    assert "feature_drift_psi" in job_run["summary"]
    assert isinstance(job_run["finished_at"], datetime)
