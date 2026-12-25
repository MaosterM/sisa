"""Boundary contract tests enforcing Pandera validation across sisa_features and sisa_ml."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
import pandera.errors as pa_err
import polars as pl
import pytest

from sisa_features import (
    FEATURE_COLUMNS,
    build_feature_frame,
    build_training_frame,
    to_lgbm_matrix,
    validate_feature_frame_pandera,
    validate_items_input,
    validate_items_normalized,
    validate_lgbm_matrix,
    validate_outlets_input,
    validate_outlets_normalized,
    validate_sales_hourly,
    validate_sales_input,
    validate_weather_input,
)
from sisa_features.calendar import MYT_TZ, UTC_TZ
from sisa_features.lags import normalize_items, normalize_outlets, normalize_sales_hourly
from sisa_features.schema import validate_feature_frame
from sisa_features.weather import add_weather_features
from sisa_ml.backtest.engine import run_rolling_backtest
from sisa_ml.bootstrap import run_training_and_backtest
from sisa_ml.contracts import validate_backtest_eval_frame, validate_forecast_output
from sisa_ml.data.synthetic import generate_synthetic_dataset
from sisa_ml.models.baselines import forecast_ets, forecast_seasonal_naive
from sisa_ml.models.lgbm_quantile import predict_lgbm_quantile, train_lgbm_quantile


# --- Shared Fixtures ---
def _valid_entities() -> tuple[pl.DataFrame, pl.DataFrame]:
    outlets_df = pl.DataFrame(
        [
            {
                "chain_id": "chn_test",
                "outlet_id": "out_01",
                "state": "WPKL",
                "weekend_pattern": "SAT_SUN",
                "school_group": "B",
                "halal_status": "halal_certified",
                "business_day_cutoff_hour": 0,
                "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
                "location": {"lat": 3.1304, "lon": 101.6712, "weather_grid_id": "my_kl_03"},
                "is_active": True,
            }
        ]
    )
    items_df = pl.DataFrame(
        [
            {
                "chain_id": "chn_test",
                "item_id": "itm_01",
                "category": "pastry",
                "station": "Pastry Counter",
                "is_active": True,
            }
        ]
    )
    return outlets_df, items_df


def _valid_sales(days: int = 16) -> pl.DataFrame:
    end_dt = datetime(2026, 11, 20, 22, 0, tzinfo=MYT_TZ)
    start_dt = end_dt - timedelta(days=days)
    rows: list[dict[str, object]] = []
    cur = start_dt
    while cur <= end_dt:
        rows.append(
            {
                "chain_id": "chn_test",
                "outlet_id": "out_01",
                "item_id": "itm_01",
                "ts": cur.astimezone(UTC_TZ),
                "units_sold": 10,
            }
        )
        cur += timedelta(hours=1)
    return pl.DataFrame(rows).with_columns(pl.col("units_sold").cast(pl.Int32))


# --- Sales Input & Hourly Boundaries ---
def test_sales_input_and_hourly_boundaries() -> None:
    """Verify valid sales variants pass and invalid/corrupt sales raise SchemaError."""
    # Nested Mongo meta struct + negative void + Int32/Int64 coercion + MYT & naive datetimes
    nested_df = pl.DataFrame(
        {
            "meta": [{"chain_id": "chn_test", "outlet_id": "out_01", "item_id": "itm_01"}],
            "ts": [datetime(2026, 11, 20, 8, 0, tzinfo=MYT_TZ)],
            "units_sold": pl.Series([-2], dtype=pl.Int32),
        }
    )
    validated_nested = validate_sales_input(nested_df)
    assert validated_nested.schema["units_sold"] == pl.Float64
    assert validated_nested["units_sold"][0] == -2.0

    naive_df = pl.DataFrame(
        {
            "chain_id": ["chn_test"],
            "outlet_id": ["out_01"],
            "item_id": ["itm_01"],
            "ts": [datetime(2026, 11, 20, 8, 0)],
            "units_sold": pl.Series([5], dtype=pl.Int64),
        }
    )
    assert validate_sales_input(naive_df).schema["units_sold"] == pl.Float64

    # 0-row frame with valid schema passes
    empty_valid = pl.DataFrame(
        schema={
            "chain_id": pl.String,
            "outlet_id": pl.String,
            "item_id": pl.String,
            "ts": pl.Datetime("us", "UTC"),
            "units_sold": pl.Int32,
        }
    )
    assert len(validate_sales_input(empty_valid)) == 0
    assert len(normalize_sales_hourly(empty_valid)) == 0

    # Invalid cases must raise SchemaError
    bad_ts = naive_df.with_columns(pl.lit("2026-11-20").alias("ts"))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_sales_input(bad_ts)

    nan_units = naive_df.with_columns(pl.lit(float("nan")).alias("units_sold"))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_sales_input(nan_units)

    empty_chain = naive_df.with_columns(pl.lit("").alias("chain_id"))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        normalize_sales_hourly(empty_chain)

    bad_meta = pl.DataFrame(
        {
            "meta": ["not_a_struct"],
            "ts": [datetime(2026, 11, 20, 8, 0, tzinfo=UTC_TZ)],
            "units_sold": [1.0],
        }
    )
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_sales_input(bad_meta)

    # Hourly contract rejects negative units and duplicate keys
    dup_hourly = pl.DataFrame(
        {
            "chain_id": ["chn_test", "chn_test"],
            "outlet_id": ["out_01", "out_01"],
            "item_id": ["itm_01", "itm_01"],
            "ts": [
                datetime(2026, 11, 20, 0, 0, tzinfo=UTC_TZ),
                datetime(2026, 11, 20, 0, 0, tzinfo=UTC_TZ),
            ],
            "units_sold": [1.0, 2.0],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("us", "UTC")))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_sales_hourly(dup_hourly)

    neg_hourly = dup_hourly.head(1).with_columns(pl.lit(-0.5).alias("units_sold"))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_sales_hourly(neg_hourly)


# --- Outlets, Items & Weather Boundaries ---
def test_outlets_items_and_weather_boundaries() -> None:
    """Verify flat/nested outlets, optional fallback columns, items, and weather validation."""
    outlets_nested, items_df = _valid_entities()
    assert len(normalize_outlets(outlets_nested)) == 1
    assert len(normalize_items(items_df)) == 1

    # Flat minimal outlet frame omitting optional fallback columns must pass
    minimal_flat_outlets = pl.DataFrame(
        [
            {
                "chain_id": "chn_test",
                "outlet_id": "out_min",
                "state": "Selangor",
                "weekend_pattern": "SAT_SUN",
                "school_group": "B",
                "halal_status": "halal_certified",
            }
        ]
    )
    validated_min = validate_outlets_input(minimal_flat_outlets)
    assert len(validated_min) == 1
    norm_min = normalize_outlets(minimal_flat_outlets)
    assert len(validate_outlets_normalized(norm_min)) == 1

    # Invalid outlets
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_outlets_input(
            minimal_flat_outlets.with_columns(pl.lit("MON_TUE").alias("weekend_pattern"))
        )
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_outlets_input(minimal_flat_outlets.with_columns(pl.lit("C").alias("school_group")))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_outlets_input(minimal_flat_outlets.with_columns(pl.lit(25).alias("open_hour")))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_outlets_input(
            minimal_flat_outlets.with_columns(pl.lit(3).alias("business_day_cutoff_hour"))
        )
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_outlets_input(outlets_nested.with_columns(pl.lit("bad_loc").alias("location")))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_outlets_input(
            outlets_nested.with_columns(
                pl.struct(
                    pl.lit(25).alias("open_hour"),
                    pl.lit(22).alias("close_hour"),
                    pl.lit(False).alias("is_24h"),
                ).alias("operating_hours")
            )
        )

    # Items boundary
    assert len(validate_items_normalized(normalize_items(items_df))) == 1
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_items_input(items_df.with_columns(pl.lit("").alias("station")))

    # Weather boundary + wiring inside add_weather_features
    good_weather = pl.DataFrame(
        {
            "weather_grid_id": ["my_kl_03"],
            "ts": [datetime(2026, 11, 20, 8, 0, tzinfo=MYT_TZ)],
            "temp_c": [29],
            "precip_mm": [2],
        }
    )
    assert len(validate_weather_input(good_weather)) == 1

    base_stub = pl.DataFrame(
        {
            "weather_grid_id": ["my_kl_03"],
            "ts": [datetime(2026, 11, 20, 0, 0, tzinfo=UTC_TZ)],
            "hour_of_day": pl.Series([8], dtype=pl.Int8),
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("us", "UTC")))
    assert "temp_c" in add_weather_features(base_stub, good_weather).columns

    bad_weather_temp = good_weather.with_columns(pl.lit(80.0).alias("temp_c"))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        add_weather_features(base_stub, bad_weather_temp)

    bad_weather_rain = good_weather.with_columns(pl.lit(-1.0).alias("precip_mm"))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_weather_input(bad_weather_rain)


# --- Feature Frame & LightGBM Matrix Boundaries ---
def test_feature_frame_and_lgbm_matrix_boundaries() -> None:
    """Verify feature frame, training target, and LightGBM matrix contracts catch corruption."""
    outlets_df, items_df = _valid_entities()
    sales_df = _valid_sales(days=16)
    cutoff = datetime(2026, 11, 20, 0, 30, tzinfo=MYT_TZ)

    ff = build_feature_frame(sales_df, outlets_df, items_df, cutoff, horizon_hours=24)
    validate_feature_frame(ff)
    assert len(validate_feature_frame_pandera(ff, require_target=False)) == 24

    tf = build_training_frame(sales_df, outlets_df, items_df, [cutoff], horizon_hours=24)
    validate_feature_frame(tf)
    assert len(validate_feature_frame_pandera(tf, require_target=True)) == 24

    # Corrupt feature frame assertions
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_feature_frame_pandera(ff.drop("temp_c"))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_feature_frame_pandera(
            ff.with_columns(pl.lit(24, dtype=pl.Int8).alias("hour_of_day"))
        )
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_feature_frame_pandera(
            ff.with_columns(pl.lit(-0.1, dtype=pl.Float64).alias("lag_168h"))
        )
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_feature_frame_pandera(ff, require_target=True)
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_feature_frame_pandera(
            tf.with_columns(pl.lit(-1.0, dtype=pl.Float64).alias("y")),
            require_target=True,
        )

    # LightGBM Pandas matrix contract
    x_df, _ = to_lgbm_matrix(ff)
    assert list(validate_lgbm_matrix(x_df).columns) == list(FEATURE_COLUMNS)

    bad_cat = x_df.copy()
    bad_cat["chain_id"] = bad_cat["chain_id"].astype(str)
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_lgbm_matrix(bad_cat)

    bad_extra = x_df.copy()
    bad_extra["unexpected_col"] = 1
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_lgbm_matrix(bad_extra)

    bad_lag = pd.DataFrame(x_df.copy())
    bad_lag["lag_168h"] = -5.0
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_lgbm_matrix(bad_lag)


# --- Model Forecast, Backtest Eval, Synthetic & Bootstrap Boundaries ---
def test_model_forecast_backtest_synthetic_and_bootstrap_boundaries(tmp_path: Path) -> None:
    """Verify forecast outputs, backtest eval, synthetic data, and bootstrap validate contracts."""
    ds = generate_synthetic_dataset(days=20, seed=42, end_date=date(2026, 11, 26))
    sub_out = ds.outlets_df.filter(pl.col("chain_id") == "chn_kopi_kawan").head(1)
    sub_itm = ds.items_df.filter(pl.col("chain_id") == "chn_kopi_kawan").head(1)
    sub_sales = ds.sales_df.filter(
        (pl.col("outlet_id") == sub_out["outlet_id"][0])
        & (pl.col("item_id") == sub_itm["item_id"][0])
    )
    cutoff = datetime(2026, 11, 27, 0, 30, tzinfo=MYT_TZ).astimezone(UTC_TZ)

    sn_fc = forecast_seasonal_naive(sub_sales, sub_out, sub_itm, cutoff, horizon_hours=24)
    ets_fc = forecast_ets(
        sub_sales, sub_out, sub_itm, cutoff, horizon_hours=24, precomputed_sn=sn_fc
    )
    assert len(validate_forecast_output(sn_fc)) == 24
    assert len(validate_forecast_output(ets_fc)) == 24

    # Corrupt forecast outputs
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_forecast_output(
            sn_fc.with_columns(
                (pl.col("p50") + 5.0).alias("p10"),
            )
        )
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_forecast_output(sn_fc.with_columns(pl.lit(-1.0).alias("p10")))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_forecast_output(sn_fc.with_columns(pl.lit("unknown_model").alias("model_name")))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_forecast_output(sn_fc.with_columns(pl.lit(float("nan")).alias("p50")))

    # LightGBM entry validation
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        train_lgbm_quantile(
            pl.DataFrame({"y": [1.0, 2.0], "chain_id": ["a", "b"]}),
            n_estimators=5,
        )
    origins = [
        datetime(2026, 11, 20, 0, 30, tzinfo=MYT_TZ).astimezone(UTC_TZ),
        datetime(2026, 11, 24, 0, 30, tzinfo=MYT_TZ).astimezone(UTC_TZ),
    ]
    tf = build_training_frame(sub_sales, sub_out, sub_itm, origins, horizon_hours=24)
    bundle = train_lgbm_quantile(tf, n_estimators=10, min_child_samples=5)
    eval_ff = build_feature_frame(sub_sales, sub_out, sub_itm, cutoff, horizon_hours=24)
    lgbm_fc = predict_lgbm_quantile(bundle, eval_ff)
    assert len(validate_forecast_output(lgbm_fc)) == 24

    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        predict_lgbm_quantile(bundle, eval_ff.drop("temp_c"))

    # Backtest eval contract & run_rolling_backtest pass
    bt = run_rolling_backtest(
        sales_df=sub_sales,
        outlets_df=sub_out,
        items_df=sub_itm,
        end_date=date(2026, 11, 26),
        weather_df=ds.weather_df,
        n_folds=2,
        run_ets=False,
        lgbm_max_train_days=14,
        lgbm_n_estimators=10,
    )
    assert bt.n_folds == 2

    valid_eval_row = pl.DataFrame(
        {
            "chain_id": ["chn_test"],
            "outlet_id": ["out_01"],
            "item_id": ["itm_01"],
            "ts": [datetime(2026, 11, 20, 0, 0, tzinfo=UTC_TZ)],
            "is_open_hour": [True],
            "is_weekend": pl.Series([0], dtype=pl.Int8),
            "is_ramadan": pl.Series([0], dtype=pl.Int8),
            "y": [5.0],
            "seasonal_naive_p10": [3.0],
            "seasonal_naive_p50": [5.0],
            "seasonal_naive_p90": [7.0],
            "ets_p10": [3.0],
            "ets_p50": [5.0],
            "ets_p90": [7.0],
            "lgbm_quantile_p10": [3.0],
            "lgbm_quantile_p50": [5.0],
            "lgbm_quantile_p90": [7.0],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("us", "UTC")))
    assert len(validate_backtest_eval_frame(valid_eval_row, require_models=True)) == 1

    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_backtest_eval_frame(
            valid_eval_row.with_columns(pl.lit(-1.0).alias("y")),
            require_models=True,
        )
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_backtest_eval_frame(
            valid_eval_row.with_columns(pl.lit(9.0).alias("lgbm_quantile_p10")),
            require_models=True,
        )
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        validate_backtest_eval_frame(
            valid_eval_row.with_columns(pl.lit(1, dtype=pl.Int8).alias("is_open_hour")),
            require_models=False,
        )

    # Bootstrap entry validation rejects corrupt sales_df before training/backtest starts
    bad_sales = sub_sales.with_columns(pl.lit(float(np.nan)).alias("units_sold"))
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        run_training_and_backtest(
            sales_df=bad_sales,
            outlets_df=sub_out,
            items_df=sub_itm,
            cutoff_ts=cutoff,
            mlflow_uri=(tmp_path / "mlruns").resolve().as_uri(),
            n_folds=2,
        )
