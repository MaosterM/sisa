"""Unit tests for Malaysian holidays, KPM school holidays, Johor switches, and Ramadan."""

from __future__ import annotations

from datetime import date, datetime

import polars as pl

from sisa_features import build_feature_frame
from sisa_features.calendar import (
    MYT_TZ,
    compute_business_date,
    effective_school_group,
    effective_weekend_pattern,
)
from sisa_features.holidays import lookup_holiday_features, lookup_school_holiday_features
from sisa_features.ramadan import lookup_ramadan_day, maghrib_minute_myt


# --- Johor Historical Switches & Business Date Tests ---
def test_johor_historical_weekend_and_school_group_switches() -> None:
    """Verify Johor transitioned FRI_SAT -> SAT_SUN (2025-01-01) and A -> B (2025-02-17)."""
    assert effective_weekend_pattern("Johor", "SAT_SUN", date(2024, 12, 31)) == "FRI_SAT"
    assert effective_weekend_pattern("Johor", "SAT_SUN", date(2025, 1, 1)) == "SAT_SUN"
    assert effective_weekend_pattern("Kelantan", "FRI_SAT", date(2026, 5, 1)) == "FRI_SAT"

    assert effective_school_group("Johor", "B", date(2025, 2, 16)) == "A"
    assert effective_school_group("Johor", "B", date(2025, 2, 17)) == "B"


def test_mamak_cutoff_hour_4_maps_late_night_to_previous_business_date() -> None:
    """Verify cutoff_hour=4 maps 01:30 MYT to the prior evening's service date."""
    ts_myt = datetime(2026, 11, 26, 1, 30, tzinfo=MYT_TZ)
    assert compute_business_date(ts_myt, cutoff_hour=4) == date(2026, 11, 25)
    assert compute_business_date(ts_myt, cutoff_hour=0) == date(2026, 11, 26)


# --- Malaysian Federal, State & KPM School Holidays Tests ---
def test_national_state_and_kpm_school_holidays_2024_to_2027() -> None:
    """Verify key national/state holidays, long weekends, and KPM Group A vs B."""
    merdeka = lookup_holiday_features(date(2026, 8, 31), "WPKL", "SAT_SUN")
    assert merdeka["is_national_holiday"] == 1
    assert merdeka["holiday_type"] == "merdeka"
    assert merdeka["is_long_weekend"] == 1  # Sat Aug 29 + Sun Aug 30 + Mon Aug 31

    # Selangor Sultan Birthday is state-only (Selangor=1, WPKL=0)
    sel_sultan = lookup_holiday_features(date(2025, 12, 11), "Selangor", "SAT_SUN")
    kl_same_day = lookup_holiday_features(date(2025, 12, 11), "WPKL", "SAT_SUN")
    assert sel_sultan["is_state_holiday"] == 1
    assert kl_same_day["is_state_holiday"] == 0

    # New Year 2025 observed in WPKL, excluded in Kelantan
    assert lookup_holiday_features(date(2025, 1, 1), "WPKL", "SAT_SUN")["is_national_holiday"] == 1
    assert (
        lookup_holiday_features(date(2025, 1, 1), "Kelantan", "FRI_SAT")["is_national_holiday"] == 0
    )

    # KPM Group A vs B offset on 2026-03-20 (Group A starts Mar 20, Group B starts Mar 21)
    assert (
        lookup_school_holiday_features(date(2026, 3, 20), "Kelantan", "A", "FRI_SAT")[
            "is_school_holiday"
        ]
        == 1
    )
    assert (
        lookup_school_holiday_features(date(2026, 3, 20), "WPKL", "B", "SAT_SUN")[
            "is_school_holiday"
        ]
        == 0
    )


# --- Ramadan & Astronomical Maghrib Tests ---
def test_ramadan_day_index_and_astronomical_maghrib_myt() -> None:
    """Verify Ramadan 2024-2027 takwim bounds and solar Maghrib timing in MYT."""
    assert lookup_ramadan_day(date(2025, 3, 1)) == 0
    assert lookup_ramadan_day(date(2025, 3, 2)) == 1
    assert lookup_ramadan_day(date(2025, 3, 30)) == 29
    assert lookup_ramadan_day(date(2026, 2, 19)) == 1
    assert lookup_ramadan_day(date(2026, 3, 20)) == 30

    # KL sunset in March is ~19:20-19:30 MYT (1160-1170 mins)
    kl_maghrib = maghrib_minute_myt(date(2026, 3, 10), lat=3.1304, lon=101.6712)
    assert 1155.0 <= kl_maghrib <= 1175.0


def test_ramadan_window_flags_inside_feature_frame() -> None:
    """Verify Ramadan shift windows activate inside Ramadan and stay 0 outside."""
    outlets_df = pl.DataFrame(
        [
            {
                "chain_id": "chn_test",
                "outlet_id": "out_kl",
                "state": "WPKL",
                "weekend_pattern": "SAT_SUN",
                "school_group": "B",
                "halal_status": "halal_certified",
                "business_day_cutoff_hour": 0,
                "open_hour": 6,
                "close_hour": 22,
                "is_24h": False,
                "lat": 3.1304,
                "lon": 101.6712,
                "weather_grid_id": "my_kl_03",
                "is_active": True,
            }
        ]
    )
    items_df = pl.DataFrame(
        [
            {
                "chain_id": "chn_test",
                "item_id": "itm_1",
                "category": "pastry",
                "station": "Pastry Counter",
                "is_active": True,
            }
        ]
    )
    sales_df = pl.DataFrame(
        {
            "chain_id": ["chn_test"],
            "outlet_id": ["out_kl"],
            "item_id": ["itm_1"],
            "ts": [datetime(2026, 3, 5, 8, 0, tzinfo=MYT_TZ)],
            "units_sold": [10.0],
        }
    )

    ramadan_df = build_feature_frame(
        sales_df=sales_df,
        outlets_df=outlets_df,
        items_df=items_df,
        cutoff_ts=datetime(2026, 3, 10, 0, 30, tzinfo=MYT_TZ),
        horizon_hours=24,
    )
    day_fast = ramadan_df.filter(pl.col("hour_of_day") == 12)["is_ramadan_daytime_fast"][0]
    tapau = ramadan_df.filter(pl.col("hour_of_day") == 17)["is_pre_buka_tapau_surge"][0]
    buka = ramadan_df.filter(pl.col("hour_of_day") == 19)["is_buka_puasa_peak"][0]
    assert day_fast == 1
    assert tapau == 1
    assert buka == 1

    non_ramadan_df = build_feature_frame(
        sales_df=sales_df,
        outlets_df=outlets_df,
        items_df=items_df,
        cutoff_ts=datetime(2026, 5, 10, 0, 30, tzinfo=MYT_TZ),
        horizon_hours=24,
    )
    assert non_ramadan_df["is_ramadan"].sum() == 0
    assert non_ramadan_df["is_ramadan_daytime_fast"].sum() == 0
