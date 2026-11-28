"""MYT timezone helpers, business-day rules, Johor switches, and calendar features."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import polars as pl

# --- Timezone Constants ---
MYT_TZ = ZoneInfo("Asia/Kuala_Lumpur")
UTC_TZ = ZoneInfo("UTC")
JOHO_WEEKEND_SWITCH_DATE = date(2025, 1, 1)  # Johor switched FRI_SAT -> SAT_SUN on 2025-01-01
JOHO_SCHOOL_SWITCH_DATE = date(2025, 2, 17)  # Johor switched Group A -> B on 2025-02-17


# --- Scalar Calendar Helpers ---
def normalize_cutoff_utc(cutoff_ts: datetime) -> datetime:
    """Convert cutoff_ts to UTC, treating naive datetimes as Asia/Kuala_Lumpur (MYT)."""
    if cutoff_ts.tzinfo is None:
        return cutoff_ts.replace(tzinfo=MYT_TZ).astimezone(UTC_TZ)
    return cutoff_ts.astimezone(UTC_TZ)


def compute_business_date(ts_myt: datetime, cutoff_hour: int = 0) -> date:
    """Shift MYT timestamp by business_day_cutoff_hour (0 or 4) to obtain business_date."""
    return (ts_myt - timedelta(hours=cutoff_hour)).date()


def effective_weekend_pattern(state: str, outlet_pattern: str, business_date: date) -> str:
    """Apply historical Johor FRI_SAT -> SAT_SUN transition on 2025-01-01."""
    if state == "Johor" and business_date < JOHO_WEEKEND_SWITCH_DATE:
        return "FRI_SAT"
    return outlet_pattern


def effective_school_group(state: str, outlet_group: str, business_date: date) -> str:
    """Apply historical Johor KPM Group A -> B transition on 2025-02-17."""
    if state == "Johor" and business_date < JOHO_SCHOOL_SWITCH_DATE:
        return "A"
    return outlet_group


def is_weekend_date(business_date: date, state: str, outlet_pattern: str) -> bool:
    """Return True if business_date is a weekend under the effective state/outlet pattern."""
    pattern = effective_weekend_pattern(state, outlet_pattern, business_date)
    dow = business_date.weekday()  # 0=Mon .. 6=Sun
    if pattern == "FRI_SAT":
        return dow in (4, 5)
    return dow in (5, 6)


def is_payday_date(business_date: date) -> bool:
    """Malaysian monthly salary payday window: 25th..end of month and 1st..5th."""
    return business_date.day >= 25 or business_date.day <= 5


# --- Vectorized Polars Calendar Transform ---
def add_calendar_features(frame: pl.DataFrame) -> pl.DataFrame:
    """Append MYT calendar, cyclical encodings, Johor-aware weekend, and payday features."""
    ts_myt_expr = pl.col("ts").dt.convert_time_zone("Asia/Kuala_Lumpur")
    cutoff_expr = pl.col("business_day_cutoff_hour").cast(pl.Int64)
    # Subtract cutoff hours in MYT so 00:00-03:59 mamak shifts map to prior business_date
    biz_dt_expr = ts_myt_expr - pl.duration(hours=cutoff_expr)

    enriched = frame.with_columns(
        ts_myt_expr.dt.hour().cast(pl.Int8).alias("hour_of_day"),
        biz_dt_expr.dt.date().alias("business_date"),
        # Polars dt.weekday() returns ISO 1..7 (Mon..Sun); subtract 1 for 0..6
        (biz_dt_expr.dt.weekday() - 1).cast(pl.Int8).alias("day_of_week"),
    )

    eff_pattern_expr = (
        pl.when((pl.col("state") == "Johor") & (pl.col("business_date") < JOHO_WEEKEND_SWITCH_DATE))
        .then(pl.lit("FRI_SAT"))
        .otherwise(pl.col("weekend_pattern"))
    )

    is_weekend_expr = (
        pl.when(eff_pattern_expr == "FRI_SAT")
        .then(pl.col("day_of_week").is_in([4, 5]))
        .otherwise(pl.col("day_of_week").is_in([5, 6]))
        .cast(pl.Int8)
        .alias("is_weekend")
    )

    is_payday_expr = (
        ((pl.col("business_date").dt.day() >= 25) | (pl.col("business_date").dt.day() <= 5))
        .cast(pl.Int8)
        .alias("is_payday_window")
    )

    two_pi = 2.0 * math.pi
    return enriched.with_columns(
        (pl.col("hour_of_day").cast(pl.Float64) * (two_pi / 24.0)).sin().alias("hour_sin"),
        (pl.col("hour_of_day").cast(pl.Float64) * (two_pi / 24.0)).cos().alias("hour_cos"),
        (pl.col("day_of_week").cast(pl.Float64) * (two_pi / 7.0)).sin().alias("dow_sin"),
        (pl.col("day_of_week").cast(pl.Float64) * (two_pi / 7.0)).cos().alias("dow_cos"),
        is_weekend_expr,
        is_payday_expr,
    )
