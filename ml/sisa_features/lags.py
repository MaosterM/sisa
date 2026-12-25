"""Leakage-free hourly sales normalization, zero-filling, lag joins, and rolling statistics."""

from __future__ import annotations

from datetime import datetime, timedelta

import polars as pl

from sisa_features.calendar import MYT_TZ, UTC_TZ
from sisa_features.contracts import (
    validate_items_input,
    validate_items_normalized,
    validate_outlets_input,
    validate_outlets_normalized,
    validate_sales_hourly,
    validate_sales_input,
)


# --- Input Normalization Helpers ---
def normalize_sales_hourly(sales_df: pl.DataFrame) -> pl.DataFrame:
    """Aggregate raw sales (including negative void events) into clamped hourly UTC buckets."""
    df = validate_sales_input(sales_df)
    empty_schema = pl.Schema(
        [
            ("chain_id", pl.String()),
            ("outlet_id", pl.String()),
            ("item_id", pl.String()),
            ("ts", pl.Datetime("us", "UTC")),
            ("units_sold", pl.Float64()),
        ]
    )
    if df.is_empty():
        return validate_sales_hourly(pl.DataFrame(schema=empty_schema))

    ts_col = df["ts"]
    if isinstance(ts_col.dtype, pl.Datetime) and ts_col.dtype.time_zone is None:
        ts_expr = pl.col("ts").dt.replace_time_zone("Asia/Kuala_Lumpur").dt.convert_time_zone("UTC")
    else:
        ts_expr = pl.col("ts").cast(pl.Datetime("us", "UTC"))

    result = (
        df.select(
            pl.col("chain_id").cast(pl.String),
            pl.col("outlet_id").cast(pl.String),
            pl.col("item_id").cast(pl.String),
            ts_expr.cast(pl.Datetime("us", "UTC")).dt.truncate("1h").alias("ts"),
            pl.col("units_sold").cast(pl.Float64),
        )
        .group_by(["chain_id", "outlet_id", "item_id", "ts"])
        .agg(pl.max_horizontal(pl.lit(0.0), pl.col("units_sold").sum()).alias("units_sold"))
    )
    return validate_sales_hourly(result)


def normalize_outlets(outlets_df: pl.DataFrame) -> pl.DataFrame:
    """Flatten nested outlet operating_hours and location structs into flat Polars columns."""
    df = validate_outlets_input(outlets_df)
    if "is_active" in df.columns:
        df = df.filter(pl.col("is_active") == True)  # noqa: E712

    exprs: list[pl.Expr] = [
        pl.col("chain_id").cast(pl.String),
        pl.col("outlet_id").cast(pl.String),
        pl.col("state").cast(pl.String),
        pl.col("weekend_pattern").cast(pl.String),
        pl.col("school_group").cast(pl.String),
        pl.col("halal_status").cast(pl.String),
        (
            pl.col("business_day_cutoff_hour").cast(pl.Int8)
            if "business_day_cutoff_hour" in df.columns
            else pl.lit(0, dtype=pl.Int8).alias("business_day_cutoff_hour")
        ),
    ]

    if "operating_hours" in df.columns:
        exprs.extend(
            [
                pl.col("operating_hours")
                .struct.field("open_hour")
                .cast(pl.Int8)
                .alias("open_hour"),
                pl.col("operating_hours")
                .struct.field("close_hour")
                .cast(pl.Int8)
                .alias("close_hour"),
                pl.col("operating_hours").struct.field("is_24h").cast(pl.Boolean).alias("is_24h"),
            ]
        )
    else:
        exprs.extend(
            [
                (
                    pl.col("open_hour").cast(pl.Int8)
                    if "open_hour" in df.columns
                    else pl.lit(6, dtype=pl.Int8).alias("open_hour")
                ),
                (
                    pl.col("close_hour").cast(pl.Int8)
                    if "close_hour" in df.columns
                    else pl.lit(22, dtype=pl.Int8).alias("close_hour")
                ),
                (
                    pl.col("is_24h").cast(pl.Boolean)
                    if "is_24h" in df.columns
                    else pl.lit(False, dtype=pl.Boolean).alias("is_24h")
                ),
            ]
        )

    if "location" in df.columns:
        exprs.extend(
            [
                pl.col("location").struct.field("lat").cast(pl.Float64).alias("lat"),
                pl.col("location").struct.field("lon").cast(pl.Float64).alias("lon"),
                pl.col("location")
                .struct.field("weather_grid_id")
                .cast(pl.String)
                .alias("weather_grid_id"),
            ]
        )
    else:
        exprs.extend(
            [
                (
                    pl.col("lat").cast(pl.Float64)
                    if "lat" in df.columns
                    else pl.lit(None, dtype=pl.Float64).alias("lat")
                ),
                (
                    pl.col("lon").cast(pl.Float64)
                    if "lon" in df.columns
                    else pl.lit(None, dtype=pl.Float64).alias("lon")
                ),
                (
                    pl.col("weather_grid_id").cast(pl.String)
                    if "weather_grid_id" in df.columns
                    else pl.lit("my_kl_03", dtype=pl.String).alias("weather_grid_id")
                ),
            ]
        )

    return validate_outlets_normalized(df.select(exprs))


def normalize_items(items_df: pl.DataFrame) -> pl.DataFrame:
    """Select active item metadata required for feature generation."""
    df = validate_items_input(items_df)
    if "is_active" in df.columns:
        df = df.filter(pl.col("is_active") == True)  # noqa: E712
    result = df.select(
        pl.col("chain_id").cast(pl.String),
        pl.col("item_id").cast(pl.String),
        pl.col("category").cast(pl.String),
        pl.col("station").cast(pl.String),
    )
    return validate_items_normalized(result)


# --- Leakage-Free Lag & Origin Rolling Computations ---
def compute_first_sale_day_start(sales_hourly: pl.DataFrame) -> pl.DataFrame:
    """Compute first observed MYT day start (in UTC) per (chain_id, outlet_id, item_id)."""
    if sales_hourly.is_empty():
        return pl.DataFrame(
            schema={
                "chain_id": pl.String,
                "outlet_id": pl.String,
                "item_id": pl.String,
                "first_sale_day_start_utc": pl.Datetime("us", "UTC"),
            }
        )
    return (
        sales_hourly.group_by(["chain_id", "outlet_id", "item_id"])
        .agg(pl.col("ts").min().alias("_min_ts"))
        .with_columns(
            pl.col("_min_ts")
            .dt.convert_time_zone("Asia/Kuala_Lumpur")
            .dt.truncate("1d")
            .dt.convert_time_zone("UTC")
            .alias("first_sale_day_start_utc")
        )
        .drop("_min_ts")
    )


def build_horizon_lags_and_rolling(
    series_df: pl.DataFrame,
    sales_hourly_before_cutoff: pl.DataFrame,
    horizon_start_utc: datetime,
    obs_end_utc: datetime,
    horizon_hours: int,
) -> pl.DataFrame:
    """Build target horizon spine with zero-filled history lags and origin rolling stats."""
    series_keys = series_df.select(["chain_id", "outlet_id", "item_id"]).unique()

    # Build target horizon timestamps [horizon_start_utc, horizon_start_utc + horizon_hours)
    target_end_utc = horizon_start_utc + timedelta(hours=horizon_hours)
    target_ts_series = pl.datetime_range(
        start=horizon_start_utc,
        end=target_end_utc,
        interval="1h",
        closed="left",
        time_unit="us",
        time_zone="UTC",
        eager=True,
    )
    horizon_grid = (
        pl.DataFrame({"ts": target_ts_series})
        .with_row_index("horizon_idx")
        .with_columns(
            (pl.col("horizon_idx") + 1).cast(pl.Int16).alias("horizon_hours"),
            ((pl.col("horizon_idx") // 24) + 1).cast(pl.Int8).alias("horizon_day"),
        )
        .drop("horizon_idx")
    )

    target_frame = series_keys.join(horizon_grid, how="cross")

    # History window spans 4 weeks + horizon_hours before obs_end_utc for lag_672h and 28d rolling
    history_start_utc = min(
        horizon_start_utc - timedelta(hours=672), obs_end_utc - timedelta(hours=672)
    )
    if history_start_utc >= obs_end_utc:
        history_start_utc = obs_end_utc - timedelta(hours=672)

    hist_ts_series = pl.datetime_range(
        start=history_start_utc,
        end=obs_end_utc,
        interval="1h",
        closed="left",
        time_unit="us",
        time_zone="UTC",
        eager=True,
    )
    history_grid = pl.DataFrame({"ts": hist_ts_series})
    first_sale_df = compute_first_sale_day_start(sales_hourly_before_cutoff)

    history_spine = (
        series_keys.join(history_grid, how="cross")
        .join(
            sales_hourly_before_cutoff.filter(
                (pl.col("ts") >= history_start_utc) & (pl.col("ts") < obs_end_utc)
            ),
            on=["chain_id", "outlet_id", "item_id", "ts"],
            how="left",
        )
        .join(first_sale_df, on=["chain_id", "outlet_id", "item_id"], how="left")
        .with_columns(
            pl.when(
                pl.col("first_sale_day_start_utc").is_not_null()
                & (pl.col("ts") >= pl.col("first_sale_day_start_utc"))
            )
            .then(pl.col("units_sold").fill_null(0.0))
            .otherwise(pl.lit(None, dtype=pl.Float64))
            .alias("units_sold")
        )
        .drop("first_sale_day_start_utc")
    )

    # Compute origin-anchored 7d & 28d rolling stats strictly over < obs_end_utc
    win_7d_start = obs_end_utc - timedelta(hours=168)
    win_28d_start = obs_end_utc - timedelta(hours=672)

    stats_7d = (
        history_spine.filter(pl.col("ts") >= win_7d_start)
        .group_by(["chain_id", "outlet_id", "item_id"])
        .agg(
            pl.col("units_sold").mean().alias("roll_mean_7d"),
            pl.when(pl.col("units_sold").count() == 0)
            .then(pl.lit(None, dtype=pl.Float64))
            .when(pl.col("units_sold").count() == 1)
            .then(pl.lit(0.0, dtype=pl.Float64))
            .otherwise(pl.col("units_sold").std(ddof=1))
            .alias("roll_std_7d"),
        )
    )

    stats_28d = (
        history_spine.filter(pl.col("ts") >= win_28d_start)
        .group_by(["chain_id", "outlet_id", "item_id"])
        .agg(
            pl.col("units_sold").mean().alias("roll_mean_28d"),
            pl.when(pl.col("units_sold").count() == 0)
            .then(pl.lit(None, dtype=pl.Float64))
            .otherwise((pl.col("units_sold") == 0.0).cast(pl.Float64).mean())
            .alias("zero_sales_rate_28d"),
        )
    )

    # Join lags by shifting target ts backwards; any lookup >= obs_end_utc naturally stays None
    lag_hours_list = (1, 24, 168, 336, 504, 672)
    with_lags = target_frame
    for lag_h in lag_hours_list:
        with_lags = (
            with_lags.with_columns((pl.col("ts") - pl.duration(hours=lag_h)).alias("_lookup_ts"))
            .join(
                history_spine.rename({"ts": "_lookup_ts", "units_sold": f"lag_{lag_h}h"}),
                on=["chain_id", "outlet_id", "item_id", "_lookup_ts"],
                how="left",
            )
            .drop("_lookup_ts")
        )

    # Horizontal 4-week same-hour mean and sample std across [lag_168h..lag_672h]
    same_hour_cols = ["lag_168h", "lag_336h", "lag_504h", "lag_672h"]
    count_expr = pl.sum_horizontal([pl.col(c).is_not_null().cast(pl.Int8) for c in same_hour_cols])
    mean_expr = pl.mean_horizontal(same_hour_cols)
    sq_sum_expr = pl.sum_horizontal(
        [(pl.col(c) - mean_expr).pow(2).fill_null(0.0) for c in same_hour_cols]
    )
    std_expr = (
        pl.when(count_expr == 0)
        .then(pl.lit(None, dtype=pl.Float64))
        .when(count_expr == 1)
        .then(pl.lit(0.0, dtype=pl.Float64))
        .otherwise((sq_sum_expr / (count_expr - 1).cast(pl.Float64)).sqrt())
    )

    return (
        with_lags.with_columns(
            mean_expr.cast(pl.Float64).alias("same_hour_roll_mean_4w"),
            std_expr.cast(pl.Float64).alias("same_hour_roll_std_4w"),
        )
        .drop("lag_672h")
        .join(stats_7d, on=["chain_id", "outlet_id", "item_id"], how="left")
        .join(stats_28d, on=["chain_id", "outlet_id", "item_id"], how="left")
    )


def utc_horizon_bounds(cutoff_utc: datetime) -> tuple[datetime, datetime]:
    """Compute MYT-hour-aligned horizon_start_utc and leakage-free obs_end_utc."""
    cutoff_myt = cutoff_utc.astimezone(MYT_TZ)
    horizon_start_myt = cutoff_myt.replace(minute=0, second=0, microsecond=0)
    horizon_start_utc = horizon_start_myt.astimezone(UTC_TZ)
    obs_end_utc = min(cutoff_utc, horizon_start_utc)
    return horizon_start_utc, obs_end_utc
