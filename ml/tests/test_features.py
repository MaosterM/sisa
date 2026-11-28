"""Unit tests for leakage-free sisa_features pipeline, void clamping, and LightGBM export."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import polars as pl

from sisa_features import (
    CATEGORICAL_COLUMNS,
    FEATURE_COLUMNS,
    FEATURE_SCHEMA_VERSION,
    build_feature_frame,
    build_training_frame,
    to_lgbm_matrix,
)
from sisa_features.calendar import MYT_TZ

UTC_TZ = ZoneInfo("UTC")


def _sample_entities() -> tuple[pl.DataFrame, pl.DataFrame]:
    """Create nested-schema outlets and items matching MongoDB/synthetic layouts."""
    outlets_df = pl.DataFrame(
        [
            {
                "chain_id": "chn_kopi_kawan",
                "outlet_id": "out_bangsar_01",
                "state": "WPKL",
                "weekend_pattern": "SAT_SUN",
                "school_group": "B",
                "halal_status": "halal_certified",
                "business_day_cutoff_hour": 0,
                "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
                "location": {"lat": 3.1304, "lon": 101.6712, "weather_grid_id": "my_kl_03"},
                "is_active": True,
            },
            {
                "chain_id": "chn_mamak_maju",
                "outlet_id": "out_mamak_kl_01",
                "state": "WPKL",
                "weekend_pattern": "SAT_SUN",
                "school_group": "B",
                "halal_status": "halal_certified",
                "business_day_cutoff_hour": 4,
                "operating_hours": {"open_hour": 0, "close_hour": 23, "is_24h": True},
                "location": {"lat": 3.1466, "lon": 101.7115, "weather_grid_id": "my_kl_03"},
                "is_active": True,
            },
        ]
    )
    items_df = pl.DataFrame(
        [
            {
                "chain_id": "chn_kopi_kawan",
                "item_id": "itm_curry_puff",
                "category": "pastry",
                "station": "Pastry Counter",
                "is_active": True,
            },
            {
                "chain_id": "chn_mamak_maju",
                "item_id": "itm_roti_canai",
                "category": "flatbread",
                "station": "Roti & Grill",
                "is_active": True,
            },
        ]
    )
    return outlets_df, items_df


def _sample_sales(days: int = 35, end_day_myt: datetime | None = None) -> pl.DataFrame:
    """Create hourly sales across 35 days including negative voids and closed hours."""
    end_dt = end_day_myt or datetime(2026, 11, 26, 23, 0, tzinfo=MYT_TZ)
    start_dt = end_dt - timedelta(days=days)
    rows: list[dict[str, object]] = []
    cur = start_dt
    while cur <= end_dt:
        if 6 <= cur.hour < 22:
            rows.append(
                {
                    "chain_id": "chn_kopi_kawan",
                    "outlet_id": "out_bangsar_01",
                    "item_id": "itm_curry_puff",
                    "ts": cur.astimezone(UTC_TZ),
                    "units_sold": float(15 + cur.hour),
                }
            )
        rows.append(
            {
                "chain_id": "chn_mamak_maju",
                "outlet_id": "out_mamak_kl_01",
                "item_id": "itm_roti_canai",
                "ts": cur.astimezone(UTC_TZ),
                "units_sold": float(20 + (cur.hour % 8)),
            }
        )
        cur += timedelta(hours=1)
    return pl.DataFrame(rows)


# --- Leakage, Masking, Zero-Fill & Void Clamping Tests ---
def test_strict_no_leakage_and_lag_horizon_masking() -> None:
    """Verify mutating sales.ts >= cutoff_ts (and 00:00 of run_date) has zero effect."""
    outlets_df, items_df = _sample_entities()
    sales_df = _sample_sales()
    cutoff_ts = datetime(2026, 11, 20, 0, 30, tzinfo=MYT_TZ)

    clean_frame = build_feature_frame(
        sales_df=sales_df,
        outlets_df=outlets_df,
        items_df=items_df,
        cutoff_ts=cutoff_ts,
        horizon_hours=168,
    )

    # Mutate sales at 00:00 MYT on run_date (before 00:30 cutoff!) AND future days
    mutated_sales = sales_df.with_columns(
        pl.when(pl.col("ts") >= datetime(2026, 11, 20, 0, 0, tzinfo=MYT_TZ).astimezone(UTC_TZ))
        .then(pl.lit(9999.0))
        .otherwise(pl.col("units_sold"))
        .alias("units_sold")
    )
    mutated_frame = build_feature_frame(
        sales_df=mutated_sales,
        outlets_df=outlets_df,
        items_df=items_df,
        cutoff_ts=cutoff_ts,
        horizon_hours=168,
    )

    assert clean_frame.equals(mutated_frame)
    assert len(FEATURE_COLUMNS) == 52
    assert FEATURE_SCHEMA_VERSION == "sisa_features_v1.3"

    # lag_1h MUST be null for all h > 1; lag_24h MUST be null for all h > 24
    assert clean_frame.filter(pl.col("horizon_hours") > 1)["lag_1h"].null_count() == len(
        clean_frame.filter(pl.col("horizon_hours") > 1)
    )
    assert clean_frame.filter(pl.col("horizon_hours") > 24)["lag_24h"].null_count() == len(
        clean_frame.filter(pl.col("horizon_hours") > 24)
    )
    # lag_168h is always observed for 35-day history
    assert clean_frame["lag_168h"].null_count() == 0


def test_void_clamping_and_closed_hour_zero_filling() -> None:
    """Verify negative voids clamp >= 0.0 and missing/closed hours zero-fill after launch."""
    outlets_df, items_df = _sample_entities()
    cutoff_ts = datetime(2026, 11, 20, 0, 30, tzinfo=MYT_TZ)
    # Only two hours recorded 8 days prior; void exceeds sale on one hour
    base_ts = datetime(2026, 11, 13, 8, 0, tzinfo=MYT_TZ).astimezone(UTC_TZ)
    sales_df = pl.DataFrame(
        [
            {
                "chain_id": "chn_kopi_kawan",
                "outlet_id": "out_bangsar_01",
                "item_id": "itm_curry_puff",
                "ts": base_ts,
                "units_sold": 5.0,
            },
            {
                "chain_id": "chn_kopi_kawan",
                "outlet_id": "out_bangsar_01",
                "item_id": "itm_curry_puff",
                "ts": base_ts + timedelta(minutes=15),
                "units_sold": -12.0,
            },
            {
                "chain_id": "chn_kopi_kawan",
                "outlet_id": "out_bangsar_01",
                "item_id": "itm_curry_puff",
                "ts": base_ts + timedelta(hours=1),
                "units_sold": 10.0,
            },
        ]
    )

    frame = build_feature_frame(
        sales_df=sales_df,
        outlets_df=outlets_df.filter(pl.col("chain_id") == "chn_kopi_kawan"),
        items_df=items_df.filter(pl.col("chain_id") == "chn_kopi_kawan"),
        cutoff_ts=cutoff_ts,
        horizon_hours=24,
    )
    # At 08:00 MYT (lag_168h -> 2026-11-13 08:00), void clamped to 0.0
    h8 = frame.filter(pl.col("hour_of_day") == 8)["lag_168h"][0]
    h9 = frame.filter(pl.col("hour_of_day") == 9)["lag_168h"][0]
    h10 = frame.filter(pl.col("hour_of_day") == 10)["lag_168h"][0]
    # Pre-launch (lag_336h -> Nov 6) remains None so new SKUs don't get false zero-history
    h8_pre = frame.filter(pl.col("hour_of_day") == 8)["lag_336h"][0]
    assert h8 == 0.0
    assert h9 == 10.0
    assert h10 == 0.0
    assert h8_pre is None


def test_training_frame_parity_weather_and_lgbm_categoricals() -> None:
    """Verify build_training_frame matches build_feature_frame and to_lgbm_matrix preserves cats."""
    outlets_df, items_df = _sample_entities()
    sales_df = _sample_sales()
    origin = datetime(2026, 11, 13, 0, 30, tzinfo=MYT_TZ)

    weather_df = pl.DataFrame(
        [
            {
                "weather_grid_id": "my_kl_03",
                "ts": datetime(2026, 11, 13, 8, 0, tzinfo=MYT_TZ).astimezone(UTC_TZ),
                "temp_c": 26.2,
                "precip_mm": 6.4,
            }
        ]
    )

    serving_df = build_feature_frame(
        sales_df=sales_df,
        outlets_df=outlets_df,
        items_df=items_df,
        cutoff_ts=origin,
        horizon_hours=168,
        weather_df=weather_df,
    )
    train_df = build_training_frame(
        sales_df=sales_df,
        outlets_df=outlets_df,
        items_df=items_df,
        origin_cutoffs=[origin],
        horizon_hours=168,
        weather_df=weather_df,
    )

    assert train_df.drop("y").equals(serving_df)
    assert train_df["y"].null_count() == 0

    rain_rows = serving_df.filter(
        pl.col("ts") == datetime(2026, 11, 13, 8, 0, tzinfo=MYT_TZ).astimezone(UTC_TZ)
    )
    assert rain_rows["is_rain"].to_list() == [1, 1]
    assert rain_rows["is_heavy_rain"].to_list() == [1, 1]

    x_df, cat_map = to_lgbm_matrix(serving_df)
    assert list(x_df.columns) == list(FEATURE_COLUMNS)
    for col in CATEGORICAL_COLUMNS:
        assert str(x_df[col].dtype) == "category"
        assert col in cat_map
