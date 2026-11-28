"""Feature schema constants and column groups for Sisa Polars feature pipeline."""

from __future__ import annotations

import polars as pl

# --- Feature Schema Version ---
FEATURE_SCHEMA_VERSION = "sisa_features_v1.3"

# --- Feature Column Groups (52 Total Model Features) ---
ENTITY_CATEGORICAL_COLS: tuple[str, ...] = (
    "chain_id",
    "outlet_id",
    "item_id",
    "category",
    "station",
    "state",
    "halal_status",
)

CALENDAR_COLS: tuple[str, ...] = (
    "hour_of_day",
    "hour_sin",
    "hour_cos",
    "day_of_week",
    "dow_sin",
    "dow_cos",
    "is_weekend",
    "is_payday_window",
    "horizon_hours",
    "horizon_day",
)

LAG_ROLLING_COLS: tuple[str, ...] = (
    "lag_1h",
    "lag_24h",
    "lag_168h",
    "lag_336h",
    "lag_504h",
    "same_hour_roll_mean_4w",
    "same_hour_roll_std_4w",
    "roll_mean_7d",
    "roll_std_7d",
    "roll_mean_28d",
    "zero_sales_rate_28d",
)

HOLIDAY_COLS: tuple[str, ...] = (
    "is_national_holiday",
    "is_state_holiday",
    "is_holiday_eve",
    "is_post_holiday",
    "is_long_weekend",
    "holiday_type",
)

SCHOOL_COLS: tuple[str, ...] = (
    "is_school_holiday",
    "school_holiday_day_num",
    "is_school_holiday_weekend",
)

RAMADAN_COLS: tuple[str, ...] = (
    "is_ramadan",
    "ramadan_day_index",
    "is_first_week_ramadan",
    "is_last_10_nights",
    "minutes_to_maghrib_myt",
    "is_sahur_window",
    "is_ramadan_daytime_fast",
    "is_pre_buka_tapau_surge",
    "is_buka_puasa_peak",
    "is_moreh_supper",
)

WEATHER_COLS: tuple[str, ...] = (
    "temp_c",
    "precip_mm",
    "is_rain",
    "is_heavy_rain",
    "precip_roll_3h_mm",
)

FEATURE_COLUMNS: tuple[str, ...] = (
    ENTITY_CATEGORICAL_COLS
    + CALENDAR_COLS
    + LAG_ROLLING_COLS
    + HOLIDAY_COLS
    + SCHOOL_COLS
    + RAMADAN_COLS
    + WEATHER_COLS
)

CATEGORICAL_COLUMNS: tuple[str, ...] = ENTITY_CATEGORICAL_COLS + ("holiday_type",)

META_COLUMNS: tuple[str, ...] = (
    "ts",
    "business_date",
    "is_open_hour",
    "cutoff_ts",
)


# --- Schema Validation Helper ---
def validate_feature_frame(frame: pl.DataFrame) -> None:
    """Verify all required schema columns exist in the generated feature frame."""
    required = set(FEATURE_COLUMNS) | {"ts", "business_date", "is_open_hour"}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"Feature frame missing required columns: {missing}")
