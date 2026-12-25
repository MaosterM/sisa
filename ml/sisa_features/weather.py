"""Weather feature joins and neutral Malaysian diurnal climate fallback."""

from __future__ import annotations

import math

import polars as pl

from sisa_features.contracts import validate_weather_input


# --- Weather Join & Neutral Fallback ---
def add_weather_features(
    frame: pl.DataFrame,
    weather_df: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Attach temp_c, precip_mm, rain flags, and 3h rolling precip onto target horizon rows."""
    two_pi = 2.0 * math.pi
    neutral_temp_expr = (
        29.5 - 3.0 * ((pl.col("hour_of_day").cast(pl.Float64) - 14.0) * (two_pi / 24.0)).cos()
    )

    if weather_df is None or weather_df.is_empty():
        return frame.with_columns(
            neutral_temp_expr.cast(pl.Float64).alias("temp_c"),
            pl.lit(0.0, dtype=pl.Float64).alias("precip_mm"),
            pl.lit(0, dtype=pl.Int8).alias("is_rain"),
            pl.lit(0, dtype=pl.Int8).alias("is_heavy_rain"),
            pl.lit(0.0, dtype=pl.Float64).alias("precip_roll_3h_mm"),
        )

    validated_weather = validate_weather_input(weather_df)

    clean_weather = (
        validated_weather.select(
            pl.col("weather_grid_id").cast(pl.String),
            pl.col("ts").cast(pl.Datetime("us", "UTC")).dt.truncate("1h"),
            pl.col("temp_c").cast(pl.Float64),
            pl.col("precip_mm").cast(pl.Float64),
        )
        .group_by(["weather_grid_id", "ts"])
        .agg(
            pl.col("temp_c").mean().alias("temp_c"),
            pl.col("precip_mm").mean().alias("precip_mm"),
        )
        .sort(["weather_grid_id", "ts"])
        .with_columns(
            pl.max_horizontal(
                pl.lit(0.0),
                pl.col("precip_mm")
                .rolling_sum(window_size=3, min_samples=1)
                .over("weather_grid_id"),
            ).alias("precip_roll_3h_mm")
        )
    )

    joined = frame.join(clean_weather, on=["weather_grid_id", "ts"], how="left")
    return joined.with_columns(
        pl.coalesce([pl.col("temp_c"), neutral_temp_expr]).cast(pl.Float64).alias("temp_c"),
        pl.col("precip_mm").fill_null(0.0).cast(pl.Float64).alias("precip_mm"),
        pl.col("precip_roll_3h_mm").fill_null(0.0).cast(pl.Float64).alias("precip_roll_3h_mm"),
    ).with_columns(
        (pl.col("precip_mm") >= 0.5).cast(pl.Int8).alias("is_rain"),
        (pl.col("precip_mm") >= 5.0).cast(pl.Int8).alias("is_heavy_rain"),
    )
