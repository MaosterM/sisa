"""Unit tests for SeasonalNaive, AutoETS, LightGBM quantile, backtest engine, and MLflow."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from sisa_features import build_feature_frame, build_training_frame
from sisa_features.calendar import MYT_TZ, UTC_TZ
from sisa_ml.backtest.engine import (
    ForecastMetrics,
    SliceMetrics,
    compute_forecast_metrics,
    compute_psi,
    evaluate_promotion_gates,
    run_rolling_backtest,
)
from sisa_ml.data.synthetic import generate_synthetic_dataset
from sisa_ml.mlflow_registry import SisaMLflowRegistry
from sisa_ml.models.baselines import forecast_ets, forecast_seasonal_naive
from sisa_ml.models.lgbm_quantile import predict_lgbm_quantile, train_lgbm_quantile


def _small_dataset(days: int = 45, end_date: date = date(2026, 4, 5)):
    """Create deterministic 45-day Kopi Kawan subset covering Ramadan 2026."""
    ds = generate_synthetic_dataset(days=days, seed=42, end_date=end_date)
    return (
        ds.sales_df.filter(pl.col("chain_id") == "chn_kopi_kawan"),
        ds.outlets_df.filter(pl.col("chain_id") == "chn_kopi_kawan"),
        ds.items_df.filter(pl.col("chain_id") == "chn_kopi_kawan"),
        ds.weather_df,
    )


# --- Baselines & Cold-Start Fallback Tests ---
def test_seasonal_naive_and_ets_cold_start_and_monotonicity() -> None:
    """Verify SeasonalNaive(168) + AutoETS(24) outputs, closed-hour zeros, and cold-start."""
    sales_df, outlets_df, items_df, _ = _small_dataset(days=45, end_date=date(2026, 11, 26))
    cutoff = datetime(2026, 11, 27, 0, 30, tzinfo=MYT_TZ).astimezone(UTC_TZ)

    sn_fc = forecast_seasonal_naive(sales_df, outlets_df, items_df, cutoff, horizon_hours=168)
    ets_fc = forecast_ets(
        sales_df, outlets_df, items_df, cutoff, horizon_hours=168, ets_model="ANA"
    )

    assert len(sn_fc) == 5 * 8 * 168
    assert len(ets_fc) == 5 * 8 * 168

    for df in (sn_fc, ets_fc):
        assert (df["p10"] >= 0.0).all()
        assert (df["p10"] <= df["p50"]).all()
        assert (df["p50"] <= df["p90"]).all()
        closed = df.filter(
            ~pl.col("ts").dt.convert_time_zone("Asia/Kuala_Lumpur").dt.hour().is_between(6, 21)
        )
        assert closed["p90"].sum() == 0.0

    # Cold-start < 14d (10d = 240h) and < 48h (24h) fallback
    sub_out = outlets_df.head(1)
    sub_itm = items_df.head(1)
    cold_10d = sales_df.filter(
        (pl.col("outlet_id") == sub_out["outlet_id"][0])
        & (pl.col("item_id") == sub_itm["item_id"][0])
        & (pl.col("ts") >= cutoff - timedelta(days=10))
    )
    sn_cold = forecast_seasonal_naive(cold_10d, sub_out, sub_itm, cutoff, horizon_hours=48)
    assert len(sn_cold) == 48
    assert (sn_cold["p10"] <= sn_cold["p50"]).all()

    cold_24h = cold_10d.filter(pl.col("ts") >= cutoff - timedelta(hours=24))
    ets_cold = forecast_ets(cold_24h, sub_out, sub_itm, cutoff, horizon_hours=24)
    assert len(ets_cold) == 24
    assert (ets_cold["p50"] >= 0.0).all()


# --- LightGBM Quantile & MLflow File Store Round-Trip ---
def test_lgbm_quantile_and_mlflow_file_roundtrip(tmp_path: Path) -> None:
    """Verify LightGBM quantile monotonicity and MLflow file:/// save/load parity."""
    sales_df, outlets_df, items_df, weather_df = _small_dataset(days=60, end_date=date(2026, 4, 15))
    sub_out = outlets_df.head(2)
    sub_itm = items_df.head(2)
    sub_sales = sales_df.filter(
        pl.col("outlet_id").is_in(sub_out["outlet_id"].to_list())
        & pl.col("item_id").is_in(sub_itm["item_id"].to_list())
    )

    report = run_rolling_backtest(
        sales_df=sub_sales,
        outlets_df=sub_out,
        items_df=sub_itm,
        end_date=date(2026, 4, 15),
        weather_df=weather_df,
        n_folds=4,
        ets_model="ANA",
        lgbm_max_train_days=28,
        lgbm_n_estimators=30,
    )
    assert report.final_lgbm_bundle is not None
    assert len(report.folds) == 4
    assert len(report.drift) == 4
    # Ramadan 2026 ended 2026-03-20, so March 19..Apr 15 4-fold window covers Ramadan hours
    ram_slice = next(
        s for s in report.promotion_decision.slice_metrics if s.slice_name == "ramadan"
    )
    assert ram_slice.n_rows > 0

    mlflow_uri = (tmp_path / "mlruns").resolve().as_uri()
    registry = SisaMLflowRegistry(tracking_uri=mlflow_uri, allow_local_fallback=False)
    log_res = registry.log_model_run(
        algorithm="lgbm_quantile",
        model_version_id="lgbm_test_v1",
        report=report,
        lgbm_bundle=report.final_lgbm_bundle,
    )
    reloaded = registry.load_lgbm_bundle(log_res.run_id)

    cutoff = datetime(2026, 4, 16, 0, 30, tzinfo=MYT_TZ).astimezone(UTC_TZ)
    eval_df = build_feature_frame(sub_sales, sub_out, sub_itm, cutoff, 48, weather_df=weather_df)
    pred_orig = predict_lgbm_quantile(report.final_lgbm_bundle, eval_df)
    pred_reload = predict_lgbm_quantile(reloaded, eval_df)
    assert pred_orig.equals(pred_reload)
    assert (pred_orig["p10"] <= pred_orig["p50"]).all()
    assert (pred_orig["p50"] <= pred_orig["p90"]).all()


# --- Promotion Gates & Negative Rejection Tests ---
def test_promotion_gates_pass_and_reject_degraded_challenger() -> None:
    """Verify all 5 gates pass when superior and reject when WAPE/bias/coverage/pinball fail."""
    champ = ForecastMetrics(
        wape=0.250,
        bias=0.010,
        pinball_loss=2.20,
        pinball_p10=1.50,
        pinball_p50=3.10,
        pinball_p90=2.00,
        coverage_80=0.76,
        n_rows=1000,
        n_active_rows=700,
    )
    good_chal = ForecastMetrics(
        wape=0.190,
        bias=-0.012,
        pinball_loss=1.70,
        pinball_p10=1.10,
        pinball_p50=2.40,
        pinball_p90=1.60,
        coverage_80=0.80,
        n_rows=1000,
        n_active_rows=700,
    )
    slices_ok = (
        SliceMetrics("top_20_sku", 200, 0.24, 0.18, -0.06, True),
        SliceMetrics("weekend", 300, 0.26, 0.20, -0.06, True),
        SliceMetrics("ramadan", 0, 0.0, 0.0, 0.0, True, "No Ramadan hours in evaluation window"),
    )
    ok_decision = evaluate_promotion_gates(champ, good_chal, slices_ok)
    assert ok_decision.eligible is True
    assert all(g.passed for g in ok_decision.gates)

    # Negative case 1: Challenger WAPE >= Champion WAPE -> rejected
    worse_wape = ForecastMetrics(
        wape=0.260,
        bias=0.010,
        pinball_loss=1.70,
        pinball_p10=1.10,
        pinball_p50=2.40,
        pinball_p90=1.60,
        coverage_80=0.80,
        n_rows=1000,
        n_active_rows=700,
    )
    dec_wape = evaluate_promotion_gates(champ, worse_wape, slices_ok)
    assert dec_wape.eligible is False
    assert next(g for g in dec_wape.gates if g.gate_id == "wape").passed is False

    # Negative case 2: Bias > 3%, Coverage outside [74%, 86%], Pinball not 2% better, Slice fails
    bad_all = ForecastMetrics(
        wape=0.240,
        bias=0.045,
        pinball_loss=2.19,
        pinball_p10=1.49,
        pinball_p50=3.09,
        pinball_p90=1.99,
        coverage_80=0.91,
        n_rows=1000,
        n_active_rows=700,
    )
    bad_slice = (SliceMetrics("weekend", 300, 0.20, 0.23, 0.03, False),)
    dec_bad = evaluate_promotion_gates(champ, bad_all, bad_slice)
    assert dec_bad.eligible is False
    failed_ids = {g.gate_id for g in dec_bad.gates if not g.passed}
    assert failed_ids == {"pinball", "bias", "coverage_80", "slice_guard"}


def test_metrics_and_psi_helpers() -> None:
    """Verify exact Pinball, WAPE, Bias, active-hour coverage_80, and PSI calculations."""
    y = np.array([0.0, 10.0, 20.0])
    p10 = np.array([0.0, 8.0, 15.0])
    p50 = np.array([0.0, 12.0, 18.0])
    p90 = np.array([0.0, 15.0, 22.0])
    is_open = np.array([False, True, True])

    metrics = compute_forecast_metrics(y, p10, p50, p90, is_open)
    assert metrics.wape == round(4.0 / 30.0, 6)
    assert metrics.bias == 0.0
    assert metrics.coverage_80 == 1.0
    assert metrics.n_active_rows == 2

    ref = np.linspace(1.0, 100.0, 100)
    assert compute_psi(ref, ref) == 0.0
    shifted = ref + 40.0
    assert compute_psi(ref, shifted) > 0.25


def test_train_lgbm_quantile_direct_fit() -> None:
    """Verify direct train_lgbm_quantile on multi-origin training frame."""
    sales_df, outlets_df, items_df, weather_df = _small_dataset(
        days=40, end_date=date(2026, 11, 26)
    )
    sub_out = outlets_df.head(1)
    sub_itm = items_df.head(1)
    sub_sales = sales_df.filter(
        (pl.col("outlet_id") == sub_out["outlet_id"][0])
        & (pl.col("item_id") == sub_itm["item_id"][0])
    )
    origins = [
        datetime.combine(date(2026, 11, 12), time(0, 30), tzinfo=MYT_TZ).astimezone(UTC_TZ),
        datetime.combine(date(2026, 11, 19), time(0, 30), tzinfo=MYT_TZ).astimezone(UTC_TZ),
    ]
    tf = build_training_frame(sub_sales, sub_out, sub_itm, origins, 168, weather_df=weather_df)
    bundle = train_lgbm_quantile(tf, n_estimators=20)
    assert set(bundle.models.keys()) == {0.10, 0.50, 0.90}
