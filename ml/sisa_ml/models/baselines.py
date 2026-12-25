"""Baseline forecasting models: SeasonalNaive(168h) and AutoETS(24h) via statsforecast."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import numpy as np
import polars as pl
from statsforecast import StatsForecast
from statsforecast.models import AutoETS, SeasonalNaive

from sisa_features.calendar import normalize_cutoff_utc
from sisa_features.lags import (
    compute_first_sale_day_start,
    normalize_items,
    normalize_outlets,
    normalize_sales_hourly,
    utc_horizon_bounds,
)
from sisa_ml.contracts import validate_forecast_output


# --- Output Schema Helper ---
def _empty_forecast_df() -> pl.DataFrame:
    """Return typed empty forecast output DataFrame."""
    return pl.DataFrame(
        schema=pl.Schema(
            [
                ("chain_id", pl.String()),
                ("outlet_id", pl.String()),
                ("item_id", pl.String()),
                ("ts", pl.Datetime("us", "UTC")),
                ("p10", pl.Float64()),
                ("p50", pl.Float64()),
                ("p90", pl.Float64()),
                ("model_name", pl.String()),
            ]
        )
    )


def _enforce_open_hour_and_monotonic(
    df: pl.DataFrame,
    series_meta: pl.DataFrame,
    model_name: str,
) -> pl.DataFrame:
    """Zero closed outlet hours and enforce non-negative sorted P10 <= P50 <= P90."""
    joined = df.join(
        series_meta.select(
            ["chain_id", "outlet_id", "item_id", "open_hour", "close_hour", "is_24h"]
        ),
        on=["chain_id", "outlet_id", "item_id"],
        how="left",
    ).with_columns(
        pl.col("ts").dt.convert_time_zone("Asia/Kuala_Lumpur").dt.hour().alias("_hour_myt")
    )

    is_open_expr = (
        pl.when(pl.col("is_24h"))
        .then(pl.lit(True))
        .otherwise(
            (pl.col("_hour_myt") >= pl.col("open_hour"))
            & (pl.col("_hour_myt") < pl.col("close_hour"))
        )
    )

    p10 = np.where(
        joined.select(is_open_expr).to_series().to_numpy(), joined["p10"].to_numpy(), 0.0
    )
    p50 = np.where(
        joined.select(is_open_expr).to_series().to_numpy(), joined["p50"].to_numpy(), 0.0
    )
    p90 = np.where(
        joined.select(is_open_expr).to_series().to_numpy(), joined["p90"].to_numpy(), 0.0
    )

    stacked = np.column_stack([p10, p50, p90])
    stacked = np.nan_to_num(stacked, nan=0.0, posinf=0.0, neginf=0.0)
    sorted_q = np.sort(np.maximum(0.0, stacked), axis=1)

    result = joined.with_columns(
        pl.Series("p10", sorted_q[:, 0], dtype=pl.Float64),
        pl.Series("p50", sorted_q[:, 1], dtype=pl.Float64),
        pl.Series("p90", sorted_q[:, 2], dtype=pl.Float64),
        pl.lit(model_name, dtype=pl.String).alias("model_name"),
    ).select(["chain_id", "outlet_id", "item_id", "ts", "p10", "p50", "p90", "model_name"])
    return validate_forecast_output(result)


# --- Contiguous Zero-Filled History Builder ---
def _prepare_series_history(
    sales_df: pl.DataFrame,
    outlets_df: pl.DataFrame,
    items_df: pl.DataFrame,
    cutoff_ts: datetime,
    horizon_hours: int,
    trailing_hours: int,
) -> tuple[pl.DataFrame, pl.DataFrame, datetime, datetime, int]:
    """Build leakage-free zero-filled hourly history per active (chain, outlet, item) series."""
    cutoff_utc = normalize_cutoff_utc(cutoff_ts)
    horizon_start_utc, obs_end_utc = utc_horizon_bounds(cutoff_utc)
    gap_hours = max(0, int((horizon_start_utc - obs_end_utc).total_seconds() // 3600))
    total_fc_hours = horizon_hours + gap_hours

    outlets_norm = normalize_outlets(outlets_df)
    items_norm = normalize_items(items_df)
    series_meta = outlets_norm.join(items_norm, on="chain_id", how="inner")

    sales_hourly = normalize_sales_hourly(sales_df).filter(pl.col("ts") < obs_end_utc)
    first_sale_df = compute_first_sale_day_start(sales_hourly)
    series_meta = series_meta.join(
        first_sale_df, on=["chain_id", "outlet_id", "item_id"], how="left"
    )

    window_start_utc = obs_end_utc - timedelta(hours=trailing_hours)
    ts_grid = pl.datetime_range(
        start=window_start_utc,
        end=obs_end_utc,
        interval="1h",
        closed="left",
        time_unit="us",
        time_zone="UTC",
        eager=True,
    )
    grid_df = pl.DataFrame({"ts": ts_grid})

    history_df = (
        series_meta.select(["chain_id", "outlet_id", "item_id", "first_sale_day_start_utc"])
        .join(grid_df, how="cross")
        .filter(
            pl.col("first_sale_day_start_utc").is_not_null()
            & (pl.col("ts") >= pl.col("first_sale_day_start_utc"))
        )
        .join(
            sales_hourly.filter(pl.col("ts") >= window_start_utc),
            on=["chain_id", "outlet_id", "item_id", "ts"],
            how="left",
        )
        .with_columns(
            pl.col("units_sold").fill_null(0.0).alias("y"),
            pl.concat_str(
                [pl.col("chain_id"), pl.col("outlet_id"), pl.col("item_id")],
                separator="::",
            ).alias("unique_id"),
        )
        .select(["unique_id", "chain_id", "outlet_id", "item_id", "ts", "y"])
        .sort(["unique_id", "ts"])
    )

    return history_df, series_meta, horizon_start_utc, obs_end_utc, total_fc_hours


# --- SeasonalNaive(168h) Forecast ---
def _cold_start_forecast(
    uid: str,
    chain_id: str,
    outlet_id: str,
    item_id: str,
    sub_hist: pl.DataFrame,
    target_ts_list: list[datetime],
) -> list[dict[str, Any]]:
    """Compute fallback quantiles for series with < 336h (14 days) of history."""
    n_obs = len(sub_hist)
    rows: list[dict[str, Any]] = []
    if n_obs == 0:
        for ts_val in target_ts_list:
            rows.append(
                {
                    "chain_id": chain_id,
                    "outlet_id": outlet_id,
                    "item_id": item_id,
                    "ts": ts_val,
                    "p10": 0.0,
                    "p50": 0.0,
                    "p90": 0.0,
                }
            )
        return rows

    y_vals = sub_hist["y"].to_numpy()
    ts_vals = sub_hist["ts"].to_list()
    if n_obs >= 168:
        # Use 1-week seasonal lag + series-level empirical residual quantiles
        res = y_vals[168:] - y_vals[:-168]
        if len(res) >= 2:
            q10 = float(np.quantile(res, 0.10))
            q90 = float(np.quantile(res, 0.90))
        else:
            q10 = None
            q90 = None

        ts_map = dict(zip(ts_vals, y_vals, strict=True))
        for ts_val in target_ts_list:
            lookup = ts_val - timedelta(hours=168)
            while lookup not in ts_map and lookup < ts_vals[-1]:
                lookup += timedelta(hours=168)
            p50 = float(ts_map.get(lookup, float(np.mean(y_vals))))
            p10 = p50 + q10 if q10 is not None else 0.75 * p50
            p90 = p50 + q90 if q90 is not None else 1.25 * p50
            rows.append(
                {
                    "chain_id": chain_id,
                    "outlet_id": outlet_id,
                    "item_id": item_id,
                    "ts": ts_val,
                    "p10": p10,
                    "p50": p50,
                    "p90": p90,
                }
            )
        return rows

    # < 168h: hourly mean profile across observed hours in MYT
    hour_means: dict[int, float] = {}
    hour_series = (
        sub_hist.with_columns(
            pl.col("ts").dt.convert_time_zone("Asia/Kuala_Lumpur").dt.hour().alias("h")
        )
        .group_by("h")
        .agg(pl.col("y").mean().alias("m"))
    )
    for r in hour_series.iter_rows(named=True):
        hour_means[int(r["h"])] = float(r["m"])
    overall_mean = float(np.mean(y_vals))

    for ts_val in target_ts_list:
        h_myt = (ts_val + timedelta(hours=8)).hour
        p50 = hour_means.get(h_myt, overall_mean)
        rows.append(
            {
                "chain_id": chain_id,
                "outlet_id": outlet_id,
                "item_id": item_id,
                "ts": ts_val,
                "p10": 0.70 * p50,
                "p50": p50,
                "p90": 1.35 * p50,
            }
        )
    return rows


def forecast_seasonal_naive(
    sales_df: pl.DataFrame,
    outlets_df: pl.DataFrame,
    items_df: pl.DataFrame,
    cutoff_ts: datetime,
    horizon_hours: int = 168,
) -> pl.DataFrame:
    """Forecast P10/P50/P90 using StatsForecast SeasonalNaive(168) + 4w empirical residuals."""
    history_df, series_meta, horizon_start_utc, obs_end_utc, total_fc_hours = (
        _prepare_series_history(
            sales_df=sales_df,
            outlets_df=outlets_df,
            items_df=items_df,
            cutoff_ts=cutoff_ts,
            horizon_hours=horizon_hours,
            trailing_hours=35 * 24,  # 28d residuals require 28d + 7d = 35d history
        )
    )
    if series_meta.is_empty():
        return validate_forecast_output(_empty_forecast_df())

    target_end_utc = horizon_start_utc + timedelta(hours=horizon_hours)
    target_ts_list = pl.datetime_range(
        start=horizon_start_utc,
        end=target_end_utc,
        interval="1h",
        closed="left",
        time_unit="us",
        time_zone="UTC",
        eager=True,
    ).to_list()

    counts = history_df.group_by("unique_id").len()
    count_map = {str(r["unique_id"]): int(r["len"]) for r in counts.iter_rows(named=True)}

    warm_uids: list[str] = []
    cold_rows: list[dict[str, Any]] = []
    for meta_row in series_meta.iter_rows(named=True):
        chain_id = str(meta_row["chain_id"])
        outlet_id = str(meta_row["outlet_id"])
        item_id = str(meta_row["item_id"])
        uid = f"{chain_id}::{outlet_id}::{item_id}"
        n_obs = count_map.get(uid, 0)
        if n_obs >= 336:
            warm_uids.append(uid)
        else:
            sub_hist = history_df.filter(pl.col("unique_id") == uid)
            cold_rows.extend(
                _cold_start_forecast(uid, chain_id, outlet_id, item_id, sub_hist, target_ts_list)
            )

    parts: list[pl.DataFrame] = []
    if warm_uids:
        warm_hist = history_df.filter(pl.col("unique_id").is_in(warm_uids))
        sf_input = warm_hist.select(
            pl.col("unique_id"),
            pl.col("ts").dt.replace_time_zone(None).alias("ds"),
            pl.col("y"),
        )
        # n_jobs=1 avoids Windows ProcessPoolExecutor spawn failures
        sf = StatsForecast(
            models=[SeasonalNaive(season_length=168, alias="SeasonalNaive")],
            freq="1h",
            n_jobs=1,
        )
        fc_raw = sf.forecast(df=sf_input, h=total_fc_hours)

        # Compute trailing 4-week same-hour empirical residuals e_t = y_t - y_{t-168}
        lag_window_start = obs_end_utc - timedelta(hours=672)
        res_df = (
            warm_hist.with_columns(pl.col("y").shift(168).over("unique_id").alias("y_lag168"))
            .filter((pl.col("ts") >= lag_window_start) & pl.col("y_lag168").is_not_null())
            .with_columns(
                (pl.col("y") - pl.col("y_lag168")).alias("res"),
                pl.col("ts").dt.convert_time_zone("Asia/Kuala_Lumpur").dt.hour().alias("hour_myt"),
            )
        )
        hour_quantiles = res_df.group_by(["unique_id", "hour_myt"]).agg(
            pl.len().alias("_cnt"),
            pl.col("res").quantile(0.10).alias("q10_h"),
            pl.col("res").quantile(0.90).alias("q90_h"),
        )
        series_quantiles = res_df.group_by("unique_id").agg(
            pl.col("res").quantile(0.10).alias("q10_s"),
            pl.col("res").quantile(0.90).alias("q90_s"),
        )

        warm_fc = (
            fc_raw.with_columns(
                pl.col("ds").cast(pl.Datetime("us")).dt.replace_time_zone("UTC").alias("ts"),
            )
            .filter(pl.col("ts") >= horizon_start_utc)
            .with_columns(
                pl.col("ts").dt.convert_time_zone("Asia/Kuala_Lumpur").dt.hour().alias("hour_myt"),
                pl.col("unique_id").str.split_exact("::", 2).alias("_parts"),
            )
            .with_columns(
                pl.col("_parts").struct.field("field_0").alias("chain_id"),
                pl.col("_parts").struct.field("field_1").alias("outlet_id"),
                pl.col("_parts").struct.field("field_2").alias("item_id"),
            )
            .join(hour_quantiles, on=["unique_id", "hour_myt"], how="left")
            .join(series_quantiles, on="unique_id", how="left")
            .with_columns(
                pl.when(pl.col("_cnt") >= 2)
                .then(pl.col("q10_h"))
                .otherwise(pl.col("q10_s"))
                .fill_null(0.0)
                .alias("_q10"),
                pl.when(pl.col("_cnt") >= 2)
                .then(pl.col("q90_h"))
                .otherwise(pl.col("q90_s"))
                .fill_null(0.0)
                .alias("_q90"),
            )
            .select(
                pl.col("chain_id"),
                pl.col("outlet_id"),
                pl.col("item_id"),
                pl.col("ts"),
                (pl.col("SeasonalNaive") + pl.col("_q10")).alias("p10"),
                pl.col("SeasonalNaive").cast(pl.Float64).alias("p50"),
                (pl.col("SeasonalNaive") + pl.col("_q90")).alias("p90"),
            )
        )
        parts.append(warm_fc)

    if cold_rows:
        parts.append(
            pl.DataFrame(
                cold_rows,
                schema=pl.Schema(
                    [
                        ("chain_id", pl.String()),
                        ("outlet_id", pl.String()),
                        ("item_id", pl.String()),
                        ("ts", pl.Datetime("us", "UTC")),
                        ("p10", pl.Float64()),
                        ("p50", pl.Float64()),
                        ("p90", pl.Float64()),
                    ]
                ),
            )
        )

    combined = pl.concat(parts, how="vertical")
    return _enforce_open_hour_and_monotonic(combined, series_meta, model_name="seasonal_naive")


# --- AutoETS(24h) Forecast ---
def forecast_ets(
    sales_df: pl.DataFrame,
    outlets_df: pl.DataFrame,
    items_df: pl.DataFrame,
    cutoff_ts: datetime,
    horizon_hours: int = 168,
    ets_model: str = "ZZZ",
    trailing_days: int = 21,
    precomputed_sn: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Forecast P10/P50/P90 using StatsForecast AutoETS(24) with SeasonalNaive fallback."""
    history_df, series_meta, horizon_start_utc, obs_end_utc, total_fc_hours = (
        _prepare_series_history(
            sales_df=sales_df,
            outlets_df=outlets_df,
            items_df=items_df,
            cutoff_ts=cutoff_ts,
            horizon_hours=horizon_hours,
            trailing_hours=max(2, trailing_days) * 24,
        )
    )
    if series_meta.is_empty():
        return validate_forecast_output(_empty_forecast_df())

    counts = history_df.group_by("unique_id").len()
    count_map = {str(r["unique_id"]): int(r["len"]) for r in counts.iter_rows(named=True)}

    # Reuse caller's SeasonalNaive forecast when provided to avoid duplicate baseline runs
    sn_fallback = (
        precomputed_sn
        if precomputed_sn is not None
        else forecast_seasonal_naive(
            sales_df=sales_df,
            outlets_df=outlets_df,
            items_df=items_df,
            cutoff_ts=cutoff_ts,
            horizon_hours=horizon_hours,
        )
    )

    ets_uids = [uid for uid, cnt in count_map.items() if cnt >= 48]
    if not ets_uids:
        return validate_forecast_output(
            sn_fallback.with_columns(pl.lit("ets", dtype=pl.String).alias("model_name"))
        )

    ets_hist = history_df.filter(pl.col("unique_id").is_in(ets_uids))
    sf_input = ets_hist.select(
        pl.col("unique_id"),
        pl.col("ts").dt.replace_time_zone(None).alias("ds"),
        pl.col("y"),
    )
    sf = StatsForecast(
        models=[AutoETS(season_length=24, model=ets_model, alias="AutoETS")],
        freq="1h",
        n_jobs=1,
        fallback_model=SeasonalNaive(season_length=168),
    )
    fc_raw = sf.forecast(df=sf_input, h=total_fc_hours, level=[80])

    ets_fc = (
        fc_raw.with_columns(
            pl.col("ds").cast(pl.Datetime("us")).dt.replace_time_zone("UTC").alias("ts"),
            pl.col("unique_id").str.split_exact("::", 2).alias("_parts"),
        )
        .filter(pl.col("ts") >= horizon_start_utc)
        .with_columns(
            pl.col("_parts").struct.field("field_0").alias("chain_id"),
            pl.col("_parts").struct.field("field_1").alias("outlet_id"),
            pl.col("_parts").struct.field("field_2").alias("item_id"),
        )
        .select(
            pl.col("chain_id"),
            pl.col("outlet_id"),
            pl.col("item_id"),
            pl.col("ts"),
            pl.col("AutoETS-lo-80").cast(pl.Float64).alias("ets_p10"),
            pl.col("AutoETS").cast(pl.Float64).alias("ets_p50"),
            pl.col("AutoETS-hi-80").cast(pl.Float64).alias("ets_p90"),
        )
    )

    merged = (
        sn_fallback.join(
            ets_fc,
            on=["chain_id", "outlet_id", "item_id", "ts"],
            how="left",
        )
        .with_columns(
            pl.when(pl.col("ets_p10").is_finite())
            .then(pl.col("ets_p10"))
            .otherwise(pl.col("p10"))
            .alias("p10"),
            pl.when(pl.col("ets_p50").is_finite())
            .then(pl.col("ets_p50"))
            .otherwise(pl.col("p50"))
            .alias("p50"),
            pl.when(pl.col("ets_p90").is_finite())
            .then(pl.col("ets_p90"))
            .otherwise(pl.col("p90"))
            .alias("p90"),
        )
        .select(["chain_id", "outlet_id", "item_id", "ts", "p10", "p50", "p90"])
    )
    return _enforce_open_hour_and_monotonic(merged, series_meta, model_name="ets")
