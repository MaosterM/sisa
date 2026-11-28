"""Ramadan 2024-2027 windows, astronomical Maghrib sunset time in MYT, and shift flags."""

from __future__ import annotations

import math
from datetime import date

import polars as pl

# --- Ramadan 2024-2027 Takwim Ranges (Inclusive) ---
RAMADAN_WINDOWS: tuple[tuple[date, date], ...] = (
    (date(2024, 3, 12), date(2024, 4, 9)),
    (date(2025, 3, 2), date(2025, 3, 30)),
    (date(2026, 2, 19), date(2026, 3, 20)),
    (date(2027, 2, 8), date(2027, 3, 9)),
)

# --- Malaysian State Centroid Coordinates Fallback ---
STATE_CENTROIDS: dict[str, tuple[float, float]] = {
    "WPKL": (3.1390, 101.6869),
    "Selangor": (3.0738, 101.5183),
    "Pulau Pinang": (5.4141, 100.3288),
    "Johor": (1.4927, 103.7414),
    "Kelantan": (6.1254, 102.2381),
    "Terengganu": (5.3117, 103.1324),
    "Kedah": (6.1184, 100.3685),
    "Perak": (4.5975, 101.0901),
    "Melaka": (2.1896, 102.2501),
    "Negeri Sembilan": (2.7258, 101.9424),
    "Pahang": (3.8126, 103.3256),
    "Perlis": (6.4449, 100.2048),
    "Sabah": (5.9804, 116.0735),
    "Sarawak": (1.5533, 110.3592),
    "WP Putrajaya": (2.9264, 101.6964),
    "WP Labuan": (5.2831, 115.2308),
}


# --- Astronomical Maghrib & Ramadan Helpers ---
def lookup_ramadan_day(d: date) -> int:
    """Return 1..30 day index inside Ramadan, or 0 outside Ramadan."""
    for start_d, end_d in RAMADAN_WINDOWS:
        if start_d <= d <= end_d:
            return (d - start_d).days + 1
    return 0


def maghrib_minute_myt(d: date, lat: float, lon: float) -> float:
    """Compute approximate solar sunset (Maghrib) in minutes since midnight MYT (UTC+8)."""
    day_of_year = d.timetuple().tm_yday
    # NOAA fractional year in radians at solar noon
    gamma = (2.0 * math.pi / 365.0) * (day_of_year - 1)
    eot = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2.0 * gamma)
        - 0.040849 * math.sin(2.0 * gamma)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2.0 * gamma)
        + 0.000907 * math.sin(2.0 * gamma)
        - 0.002697 * math.cos(3.0 * gamma)
        + 0.001480 * math.sin(3.0 * gamma)
    )

    lat_rad = math.radians(lat)
    zenith_rad = math.radians(90.833)
    cos_ha = (math.cos(zenith_rad) / (math.cos(lat_rad) * math.cos(decl))) - (
        math.tan(lat_rad) * math.tan(decl)
    )
    cos_ha = max(-1.0, min(1.0, cos_ha))
    ha_deg = math.degrees(math.acos(cos_ha))

    # UTC+8 reference meridian is 120.0 deg E
    solar_noon_min = 720.0 + (120.0 - lon) * 4.0 - eot
    return solar_noon_min + ha_deg * 4.0


# --- Vectorized Polars Ramadan Join ---
def add_ramadan_features(frame: pl.DataFrame) -> pl.DataFrame:
    """Append Ramadan flags, astronomical minutes_to_maghrib_myt, and 5 Ramadan windows."""
    date_geo_combos = frame.select(["business_date", "state", "lat", "lon"]).unique()
    rows: list[dict[str, object]] = []
    for row in date_geo_combos.iter_rows(named=True):
        bdate: date = row["business_date"]
        state: str = row["state"]
        default_lat, default_lon = STATE_CENTROIDS.get(state, (3.1390, 101.6869))
        lat = float(row["lat"]) if row["lat"] is not None else default_lat
        lon = float(row["lon"]) if row["lon"] is not None else default_lon

        ram_day = lookup_ramadan_day(bdate)
        maghrib_min = maghrib_minute_myt(bdate, lat, lon)
        rows.append(
            {
                "business_date": bdate,
                "state": state,
                "lat": row["lat"],
                "lon": row["lon"],
                "is_ramadan": 1 if ram_day > 0 else 0,
                "ramadan_day_index": ram_day,
                "is_first_week_ramadan": 1 if 1 <= ram_day <= 7 else 0,
                "is_last_10_nights": 1 if ram_day >= 21 else 0,
                "_maghrib_min_myt": maghrib_min,
            }
        )

    if not rows:
        return frame.with_columns(
            pl.lit(0, dtype=pl.Int8).alias("is_ramadan"),
            pl.lit(0, dtype=pl.Int8).alias("ramadan_day_index"),
            pl.lit(0, dtype=pl.Int8).alias("is_first_week_ramadan"),
            pl.lit(0, dtype=pl.Int8).alias("is_last_10_nights"),
            pl.lit(0.0, dtype=pl.Float64).alias("minutes_to_maghrib_myt"),
            pl.lit(0, dtype=pl.Int8).alias("is_sahur_window"),
            pl.lit(0, dtype=pl.Int8).alias("is_ramadan_daytime_fast"),
            pl.lit(0, dtype=pl.Int8).alias("is_pre_buka_tapau_surge"),
            pl.lit(0, dtype=pl.Int8).alias("is_buka_puasa_peak"),
            pl.lit(0, dtype=pl.Int8).alias("is_moreh_supper"),
        )

    lookup_df = pl.DataFrame(
        rows,
        schema={
            "business_date": pl.Date,
            "state": pl.String,
            "lat": pl.Float64,
            "lon": pl.Float64,
            "is_ramadan": pl.Int8,
            "ramadan_day_index": pl.Int8,
            "is_first_week_ramadan": pl.Int8,
            "is_last_10_nights": pl.Int8,
            "_maghrib_min_myt": pl.Float64,
        },
    )

    joined = frame.join(lookup_df, on=["business_date", "state", "lat", "lon"], how="left")
    ram_active = pl.col("is_ramadan") == 1
    hod = pl.col("hour_of_day")

    return joined.with_columns(
        (pl.col("_maghrib_min_myt") - hod.cast(pl.Float64) * 60.0).alias("minutes_to_maghrib_myt"),
        (ram_active & hod.is_between(4, 5)).cast(pl.Int8).alias("is_sahur_window"),
        (ram_active & hod.is_between(7, 16)).cast(pl.Int8).alias("is_ramadan_daytime_fast"),
        (ram_active & hod.is_between(17, 18)).cast(pl.Int8).alias("is_pre_buka_tapau_surge"),
        (ram_active & hod.is_between(19, 20)).cast(pl.Int8).alias("is_buka_puasa_peak"),
        (ram_active & hod.is_between(21, 23)).cast(pl.Int8).alias("is_moreh_supper"),
    ).drop("_maghrib_min_myt")
