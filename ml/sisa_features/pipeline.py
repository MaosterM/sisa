"""End-to-end leakage-free feature frame builder and LightGBM matrix converter."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

import pandas as pd  # type: ignore[import-untyped]
import polars as pl

from sisa_features.calendar import add_calendar_features, normalize_cutoff_utc
from sisa_features.contracts import validate_feature_frame_pandera, validate_lgbm_matrix
from sisa_features.holidays import add_holiday_and_school_features
from sisa_features.lags import (
    build_horizon_lags_and_rolling,
    compute_first_sale_day_start,
    normalize_items,
    normalize_outlets,
    normalize_sales_hourly,
    utc_horizon_bounds,
)
from sisa_features.ramadan import add_ramadan_features
from sisa_features.schema import CATEGORICAL_COLUMNS, FEATURE_COLUMNS
from sisa_features.weather import add_weather_features


# --- Core Feature Frame Assembly ---
def _build_single_origin_lags(
    series_df: pl.DataFrame,
    sales_hourly: pl.DataFrame,
    cutoff_ts: datetime,
    horizon_hours: int,
) -> pl.DataFrame:
    """Build leakage-free lag/rolling features for one cutoff origin."""
    cutoff_utc = normalize_cutoff_utc(cutoff_ts)
    horizon_start_utc, obs_end_utc = utc_horizon_bounds(cutoff_utc)

    # Enforce strict sales.ts < obs_end_utc (and <= cutoff_utc) before any lag/stat calc
    observed_sales = sales_hourly.filter(pl.col("ts") < obs_end_utc)
    lag_frame = build_horizon_lags_and_rolling(
        series_df=series_df,
        sales_hourly_before_cutoff=observed_sales,
        horizon_start_utc=horizon_start_utc,
        obs_end_utc=obs_end_utc,
        horizon_hours=horizon_hours,
    )
    return lag_frame.with_columns(
        pl.lit(cutoff_utc).cast(pl.Datetime("us", "UTC")).alias("cutoff_ts")
    )


def _enrich_static_features(
    base_frame: pl.DataFrame,
    series_df: pl.DataFrame,
    weather_df: pl.DataFrame | None,
) -> pl.DataFrame:
    """Join outlet/item metadata, calendar, holidays, school holidays, Ramadan, and weather."""
    enriched = base_frame.join(
        series_df,
        on=["chain_id", "outlet_id", "item_id"],
        how="left",
    )
    enriched = add_calendar_features(enriched)
    enriched = add_holiday_and_school_features(enriched)
    enriched = add_ramadan_features(enriched)
    enriched = add_weather_features(enriched, weather_df=weather_df)

    # Mark active operating hours vs closed zero-demand hours
    is_open_expr = (
        pl.when(pl.col("is_24h"))
        .then(pl.lit(True))
        .otherwise(
            (pl.col("hour_of_day") >= pl.col("open_hour"))
            & (pl.col("hour_of_day") < pl.col("close_hour"))
        )
        .alias("is_open_hour")
    )
    enriched = enriched.with_columns(is_open_expr)

    ordered_cols = list(FEATURE_COLUMNS) + ["ts", "business_date", "is_open_hour", "cutoff_ts"]
    if "y" in enriched.columns:
        ordered_cols.append("y")
    return enriched.select(ordered_cols).sort(
        ["chain_id", "outlet_id", "item_id", "cutoff_ts", "ts"]
    )


def build_feature_frame(
    sales_df: pl.DataFrame,
    outlets_df: pl.DataFrame,
    items_df: pl.DataFrame,
    cutoff_ts: datetime,
    horizon_hours: int = 168,
    weather_df: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Build 100% leakage-free Polars feature frame for [horizon_start, +horizon_hours)."""
    outlets_norm = normalize_outlets(outlets_df)
    items_norm = normalize_items(items_df)
    series_df = outlets_norm.join(items_norm, on="chain_id", how="inner")

    if series_df.is_empty():
        raise ValueError("No active (chain_id, outlet_id, item_id) combinations found")

    sales_hourly = normalize_sales_hourly(sales_df)
    lag_frame = _build_single_origin_lags(
        series_df=series_df,
        sales_hourly=sales_hourly,
        cutoff_ts=cutoff_ts,
        horizon_hours=horizon_hours,
    )
    result = _enrich_static_features(lag_frame, series_df=series_df, weather_df=weather_df)
    return validate_feature_frame_pandera(result, require_target=False)


def build_training_frame(
    sales_df: pl.DataFrame,
    outlets_df: pl.DataFrame,
    items_df: pl.DataFrame,
    origin_cutoffs: Sequence[datetime],
    horizon_hours: int = 168,
    weather_df: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Build multi-origin training frame with target column y and exact serving parity."""
    if not origin_cutoffs:
        raise ValueError("origin_cutoffs must contain at least one timestamp")

    outlets_norm = normalize_outlets(outlets_df)
    items_norm = normalize_items(items_df)
    series_df = outlets_norm.join(items_norm, on="chain_id", how="inner")
    if series_df.is_empty():
        raise ValueError("No active (chain_id, outlet_id, item_id) combinations found")

    sales_hourly = normalize_sales_hourly(sales_df)
    first_sale_df = compute_first_sale_day_start(sales_hourly)
    max_sales_ts = sales_hourly["ts"].max() if not sales_hourly.is_empty() else None

    lag_frames = [
        _build_single_origin_lags(
            series_df=series_df,
            sales_hourly=sales_hourly,
            cutoff_ts=origin_ts,
            horizon_hours=horizon_hours,
        )
        for origin_ts in origin_cutoffs
    ]
    combined_lags = pl.concat(lag_frames, how="vertical")

    # Join observed targets y and zero-fill missing/closed hours inside observed span
    with_targets = combined_lags.join(
        sales_hourly.rename({"units_sold": "y"}),
        on=["chain_id", "outlet_id", "item_id", "ts"],
        how="left",
    ).join(first_sale_df, on=["chain_id", "outlet_id", "item_id"], how="left")

    if max_sales_ts is not None:
        with_targets = with_targets.with_columns(
            pl.when(
                pl.col("first_sale_day_start_utc").is_not_null()
                & (pl.col("ts") >= pl.col("first_sale_day_start_utc"))
                & (pl.col("ts") <= pl.lit(max_sales_ts))
            )
            .then(pl.col("y").fill_null(0.0))
            .otherwise(pl.lit(None, dtype=pl.Float64))
            .alias("y")
        ).drop("first_sale_day_start_utc")
    else:
        with_targets = with_targets.with_columns(pl.lit(None, dtype=pl.Float64).alias("y")).drop(
            "first_sale_day_start_utc"
        )

    result = _enrich_static_features(with_targets, series_df=series_df, weather_df=weather_df)
    return validate_feature_frame_pandera(result, require_target=True)


# --- LightGBM Pandas Matrix Adapter ---
def to_lgbm_matrix(
    feature_df: pl.DataFrame,
    categories_map: Mapping[str, list[str]] | None = None,
) -> tuple[pd.DataFrame, dict[str, list[str]]]:
    """Convert Polars feature frame to LightGBM-ready Pandas DataFrame with native categoricals."""
    x_df = feature_df.select(list(FEATURE_COLUMNS)).to_pandas()
    resolved_categories: dict[str, list[str]] = {}

    for col in CATEGORICAL_COLUMNS:
        series_str = x_df[col].fillna("none").astype(str)
        if categories_map is not None and col in categories_map:
            levels = list(categories_map[col])
        else:
            levels = sorted(series_str.unique().tolist())
        resolved_categories[col] = levels
        x_df[col] = pd.Categorical(series_str, categories=levels)

    return validate_lgbm_matrix(x_df), resolved_categories
