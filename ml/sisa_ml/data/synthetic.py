"""Deterministic 730-day Malaysian F&B synthetic sales, weather, and waste generator."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

import numpy as np
import polars as pl

from sisa_features.calendar import MYT_TZ, UTC_TZ, is_payday_date, is_weekend_date
from sisa_features.contracts import (
    validate_items_input,
    validate_outlets_input,
    validate_sales_input,
    validate_weather_input,
)
from sisa_features.holidays import lookup_holiday_features, lookup_school_holiday_features
from sisa_features.ramadan import lookup_ramadan_day
from sisa_ml.newsvendor import compute_newsvendor_metrics


# --- Dataset Container ---
@dataclass(frozen=True)
class SyntheticDataset:
    """Complete multi-tenant Malaysian F&B dataset matching /web fixtures and MongoDB contracts."""

    outlets: list[dict[str, Any]]
    items: list[dict[str, Any]]
    outlets_df: pl.DataFrame
    items_df: pl.DataFrame
    sales_df: pl.DataFrame
    weather_df: pl.DataFrame
    waste_logs: list[dict[str, Any]]


# --- Static Chain Definitions (Kopi Kawan + Mamak Maju Isolation Tenant) ---
_KOPI_HOURLY_PROFILE: tuple[float, ...] = (
    0.0,
    0.0,
    0.0,
    0.0,
    0.0,
    0.0,
    13.0,  # 06:00 Early Commuters
    26.0,  # 07:00 Morning Rush
    40.0,  # 08:00 Peak (Karipap §4.5 worked example anchor)
    31.0,  # 09:00 Morning Rush
    20.0,  # 10:00 Mid-Morning
    17.0,  # 11:00 Pre-Lunch
    24.0,  # 12:00 Lunch Peak
    20.0,  # 13:00 Lunch Peak
    15.0,  # 14:00 Afternoon
    27.0,  # 15:00 Minum Petang
    33.0,  # 16:00 Minum Petang / School Pickup
    25.0,  # 17:00 Evening Tapau
    18.0,  # 18:00 Evening
    12.0,  # 19:00 Dinner Side
    8.0,  # 20:00 Late Evening
    4.0,  # 21:00 Closing Taper
    0.0,
    0.0,
)

_MAMAK_HOURLY_PROFILE: tuple[float, ...] = (
    14.0,  # 00:00 Supper
    10.0,  # 01:00 Late Supper
    7.0,  # 02:00 Late Night
    4.0,  # 03:00 Quiet
    5.0,  # 04:00 Early Sahur / Shift Change
    8.0,  # 05:00 Subuh Commuters
    15.0,  # 06:00 Breakfast
    24.0,  # 07:00 Morning Rush
    30.0,  # 08:00 Morning Peak
    24.0,  # 09:00 Mid-Morning
    16.0,  # 10:00 Late Morning
    18.0,  # 11:00 Pre-Lunch
    28.0,  # 12:00 Lunch Peak
    26.0,  # 13:00 Lunch
    18.0,  # 14:00 Afternoon
    17.0,  # 15:00 Tea
    20.0,  # 16:00 Tea
    24.0,  # 17:00 Evening Tapau
    26.0,  # 18:00 Dinner Start
    30.0,  # 19:00 Dinner Peak
    29.0,  # 20:00 Dinner
    25.0,  # 21:00 Football / Lepak
    21.0,  # 22:00 Supper
    18.0,  # 23:00 Supper
)

_OUTLET_MULTIPLIERS: dict[str, float] = {
    "out_bangsar_01": 1.00,
    "out_gtown_02": 0.92,
    "out_jb_03": 1.08,
    "out_kb_04": 0.84,
    "out_ss2_05": 1.12,
    "out_mamak_kl_01": 1.15,
    "out_mamak_jb_02": 0.95,
}

_ITEM_MULTIPLIERS: dict[str, float] = {
    "itm_curry_puff": 1.00,
    "itm_egg_tart": 0.85,
    "itm_kaya_toast": 1.35,
    "itm_half_boiled_eggs": 1.15,
    "itm_nasi_lemak": 1.10,
    "itm_curry_laksa": 0.65,
    "itm_kopi_o": 1.85,
    "itm_teh_tarik": 1.65,
    "itm_roti_canai": 1.80,
    "itm_maggi_goreng": 1.10,
    "itm_ayam_tandoori": 0.70,
    "itm_teh_o_ais_limau": 1.45,
}

_HOT_BEVERAGE_ITEMS = frozenset({"itm_kopi_o", "itm_teh_tarik"})


def _build_outlets(reference_ts: datetime) -> list[dict[str, Any]]:
    """Return all 5 chn_kopi_kawan outlets plus 2 chn_mamak_maju outlets."""
    created = datetime(2024, 11, 1, 2, 0, tzinfo=MYT_TZ).astimezone(UTC_TZ)
    kopi_stations = ["Kopi Bar", "Toast & Egg", "Hot Kitchen", "Pastry Counter"]
    mamak_stations = ["Roti & Grill", "Kopi & Teh", "Goreng Pan"]

    return [
        {
            "outlet_id": "out_bangsar_01",
            "chain_id": "chn_kopi_kawan",
            "code": "BGS-01",
            "name": "Bangsar Kopitiam",
            "state": "WPKL",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 0,
            "halal_status": "halal_certified",
            "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
            "location": {"lat": 3.1304, "lon": 101.6712, "weather_grid_id": "my_kl_03"},
            "stations": kopi_stations,
            "pos_provider": "storehub",
            "is_active": True,
            "created_at": created,
            "updated_at": reference_ts,
        },
        {
            "outlet_id": "out_gtown_02",
            "chain_id": "chn_kopi_kawan",
            "code": "GTN-02",
            "name": "George Town Heritage",
            "state": "Pulau Pinang",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 0,
            "halal_status": "muslim_friendly",
            "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
            "location": {"lat": 5.4141, "lon": 100.3288, "weather_grid_id": "my_pg_01"},
            "stations": kopi_stations,
            "pos_provider": "feedme",
            "is_active": True,
            "created_at": created,
            "updated_at": reference_ts,
        },
        {
            "outlet_id": "out_jb_03",
            "chain_id": "chn_kopi_kawan",
            "code": "MTA-03",
            "name": "Mount Austin Kopitiam",
            "state": "Johor",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 0,
            "halal_status": "halal_certified",
            "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
            "location": {"lat": 1.5632, "lon": 103.7779, "weather_grid_id": "my_jh_02"},
            "stations": kopi_stations,
            "pos_provider": "qashier",
            "is_active": True,
            "created_at": created,
            "updated_at": reference_ts,
        },
        {
            "outlet_id": "out_kb_04",
            "chain_id": "chn_kopi_kawan",
            "code": "KBR-04",
            "name": "Kota Bharu Central",
            "state": "Kelantan",
            "weekend_pattern": "FRI_SAT",
            "school_group": "A",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 0,
            "halal_status": "halal_certified",
            "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
            "location": {"lat": 6.1254, "lon": 102.2381, "weather_grid_id": "my_kn_01"},
            "stations": kopi_stations,
            "pos_provider": "loyverse",
            "is_active": True,
            "created_at": created,
            "updated_at": reference_ts,
        },
        {
            "outlet_id": "out_ss2_05",
            "chain_id": "chn_kopi_kawan",
            "code": "SS2-05",
            "name": "SS2 Kopitiam",
            "state": "Selangor",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 0,
            "halal_status": "halal_certified",
            "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
            "location": {"lat": 3.1182, "lon": 101.6223, "weather_grid_id": "my_sl_04"},
            "stations": kopi_stations,
            "pos_provider": "storehub",
            "is_active": True,
            "created_at": created,
            "updated_at": reference_ts,
        },
        # --- Chain B: chn_mamak_maju (24h cutoff_hour=4 multi-tenant isolation) ---
        {
            "outlet_id": "out_mamak_kl_01",
            "chain_id": "chn_mamak_maju",
            "code": "MMJ-01",
            "name": "Mamak Maju Bukit Bintang",
            "state": "WPKL",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 4,
            "halal_status": "halal_certified",
            "operating_hours": {"open_hour": 0, "close_hour": 23, "is_24h": True},
            "location": {"lat": 3.1466, "lon": 101.7115, "weather_grid_id": "my_kl_03"},
            "stations": mamak_stations,
            "pos_provider": "storehub",
            "is_active": True,
            "created_at": created,
            "updated_at": reference_ts,
        },
        {
            "outlet_id": "out_mamak_jb_02",
            "chain_id": "chn_mamak_maju",
            "code": "MMJ-02",
            "name": "Mamak Maju Skudai",
            "state": "Johor",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 4,
            "halal_status": "halal_certified",
            "operating_hours": {"open_hour": 0, "close_hour": 23, "is_24h": True},
            "location": {"lat": 1.5374, "lon": 103.6578, "weather_grid_id": "my_jh_02"},
            "stations": mamak_stations,
            "pos_provider": "qashier",
            "is_active": True,
            "created_at": created,
            "updated_at": reference_ts,
        },
    ]


def _make_item(
    item_id: str,
    chain_id: str,
    sku_code: str,
    name: str,
    category: str,
    station: str,
    unit: str,
    unit_weight_kg: float,
    batch_size: int,
    shelf_life_hours: int,
    unit_cost_myr: float,
    selling_price_myr: float,
    pos_aliases: list[str],
    updated_at: datetime,
) -> dict[str, Any]:
    """Construct item dictionary with Newsvendor Cu, Co, and Critical Ratio."""
    econ = compute_newsvendor_metrics(selling_price_myr, unit_cost_myr)
    return {
        "item_id": item_id,
        "chain_id": chain_id,
        "sku_code": sku_code,
        "name": name,
        "category": category,
        "station": station,
        "unit": unit,
        "unit_weight_kg": unit_weight_kg,
        "batch_size": batch_size,
        "shelf_life_hours": shelf_life_hours,
        "unit_cost_myr": unit_cost_myr,
        "selling_price_myr": selling_price_myr,
        "disposal_cost_myr": 0.0,
        "salvage_value_myr": 0.0,
        "margin_cu_myr": econ.cu,
        "waste_cost_co_myr": econ.co,
        "critical_ratio": econ.critical_ratio,
        "pos_aliases": pos_aliases,
        "outlet_overrides": {},
        "is_active": True,
        "updated_at": updated_at,
    }


def _build_items(reference_ts: datetime) -> list[dict[str, Any]]:
    """Return 8 chn_kopi_kawan SKUs + 4 chn_mamak_maju SKUs matching /web fixtures."""
    return [
        _make_item(
            "itm_curry_puff",
            "chn_kopi_kawan",
            "PST-KRP-01",
            "Curry Puff (Karipap)",
            "pastry",
            "Pastry Counter",
            "pcs",
            0.085,
            1,
            1,
            1.10,
            3.50,
            ["Karipap Ayam", "Curry Puff Ala Carte"],
            reference_ts,
        ),
        _make_item(
            "itm_egg_tart",
            "chn_kopi_kawan",
            "PST-EGT-02",
            "Egg Tart (Dan Tat)",
            "pastry",
            "Pastry Counter",
            "pcs",
            0.075,
            12,
            3,
            1.45,
            4.20,
            ["Portuguese Egg Tart", "Dan Tat"],
            reference_ts,
        ),
        _make_item(
            "itm_kaya_toast",
            "chn_kopi_kawan",
            "TST-KYA-01",
            "Kaya Butter Toast",
            "toast",
            "Toast & Egg",
            "portions",
            0.14,
            2,
            1,
            1.30,
            4.80,
            ["Roti Bakar Kaya", "Kaya Toast Set"],
            reference_ts,
        ),
        _make_item(
            "itm_half_boiled_eggs",
            "chn_kopi_kawan",
            "TST-EGG-02",
            "Half-Boiled Kampung Eggs",
            "eggs",
            "Toast & Egg",
            "portions",
            0.12,
            5,
            1,
            1.20,
            3.60,
            ["Telur Separuh Masak", "Kampung Eggs (2pcs)"],
            reference_ts,
        ),
        _make_item(
            "itm_nasi_lemak",
            "chn_kopi_kawan",
            "HOT-NLK-01",
            "Nasi Lemak Bungkus",
            "hot_meal",
            "Hot Kitchen",
            "portions",
            0.32,
            5,
            2,
            2.80,
            7.50,
            ["Nasi Lemak Classic", "NL Bungkus"],
            reference_ts,
        ),
        _make_item(
            "itm_curry_laksa",
            "chn_kopi_kawan",
            "HOT-LKS-02",
            "Nyonya Curry Laksa",
            "hot_meal",
            "Hot Kitchen",
            "bowls",
            0.45,
            4,
            2,
            4.50,
            12.90,
            ["Curry Mee", "Nyonya Laksa"],
            reference_ts,
        ),
        _make_item(
            "itm_kopi_o",
            "chn_kopi_kawan",
            "KPI-KPO-01",
            "Kopi O Kaw (Hot/Iced)",
            "beverage",
            "Kopi Bar",
            "cups",
            0.25,
            5,
            1,
            0.75,
            3.40,
            ["Kopi O", "Kopi O Ais"],
            reference_ts,
        ),
        _make_item(
            "itm_teh_tarik",
            "chn_kopi_kawan",
            "KPI-THT-02",
            "Teh Tarik Kaw",
            "beverage",
            "Kopi Bar",
            "cups",
            0.28,
            5,
            1,
            0.90,
            3.80,
            ["Teh Tarik", "Teh Tarik Ais"],
            reference_ts,
        ),
        # --- Chain B: chn_mamak_maju ---
        _make_item(
            "itm_roti_canai",
            "chn_mamak_maju",
            "MMK-RTC-01",
            "Roti Canai",
            "flatbread",
            "Roti & Grill",
            "pcs",
            0.11,
            5,
            1,
            0.55,
            2.20,
            ["Roti Kosong", "Roti Canai Biasa"],
            reference_ts,
        ),
        _make_item(
            "itm_maggi_goreng",
            "chn_mamak_maju",
            "MMK-MGG-02",
            "Maggi Goreng Mamak",
            "noodles",
            "Goreng Pan",
            "portions",
            0.38,
            1,
            1,
            2.60,
            7.50,
            ["Maggi Goreng", "Mee Maggi Goreng"],
            reference_ts,
        ),
        _make_item(
            "itm_ayam_tandoori",
            "chn_mamak_maju",
            "MMK-TND-03",
            "Ayam Tandoori",
            "grill",
            "Roti & Grill",
            "pcs",
            0.26,
            4,
            3,
            4.20,
            11.50,
            ["Tandoori Chicken", "Ayam Tandoori Quarter"],
            reference_ts,
        ),
        _make_item(
            "itm_teh_o_ais_limau",
            "chn_mamak_maju",
            "MMK-TOL-04",
            "Teh O Ais Limau",
            "beverage",
            "Kopi & Teh",
            "cups",
            0.30,
            5,
            1,
            0.65,
            3.20,
            ["Teh O Limau", "Teh O Ais Limau"],
            reference_ts,
        ),
    ]


# --- Deterministic Malaysian Weather Generator ---
def _generate_weather(
    outlets: list[dict[str, Any]],
    start_date: date,
    days: int,
    rng: np.random.Generator,
) -> pl.DataFrame:
    """Generate deterministic hourly MYT weather grids for all outlet locations."""
    grid_states: dict[str, str] = {}
    for outlet in outlets:
        loc = outlet["location"]
        grid_states[str(loc["weather_grid_id"])] = str(outlet["state"])

    total_hours = days * 24
    start_myt = datetime.combine(start_date, time(0, 0), tzinfo=MYT_TZ)
    ts_list = [(start_myt + timedelta(hours=h)).astimezone(UTC_TZ) for h in range(total_hours)]
    hours_myt = np.array([(start_myt + timedelta(hours=h)).hour for h in range(total_hours)])
    months = np.array([(start_myt + timedelta(hours=h)).month for h in range(total_hours)])

    diurnal_temp = 29.5 - 3.0 * np.cos(2.0 * np.pi * (hours_myt - 14.0) / 24.0)
    afternoon_mask = (hours_myt >= 14) & (hours_myt <= 18)
    monsoon_mask = np.isin(months, [11, 12, 1])

    frames: list[pl.DataFrame] = []
    for grid_id in sorted(grid_states):
        state = grid_states[grid_id]
        # East-coast Kelantan has stronger Northeast Monsoon rain Nov-Jan
        base_prob = np.where(afternoon_mask, 0.22, 0.05)
        monsoon_boost = 0.20 if state == "Kelantan" else 0.08
        rain_prob = np.where(monsoon_mask, base_prob + monsoon_boost, base_prob)

        rain_occurs = rng.random(total_hours) < rain_prob
        # Heavy convective downpours (~25% of rain hours exceed 5mm)
        rain_amount = np.where(
            rain_occurs,
            rng.gamma(shape=1.6, scale=2.5, size=total_hours),
            0.0,
        )
        rain_amount = np.round(rain_amount, 2)
        temp_c = np.round(
            diurnal_temp - np.minimum(3.0, rain_amount * 0.25) + rng.normal(0.0, 0.4, total_hours),
            2,
        )

        frames.append(
            pl.DataFrame(
                {
                    "weather_grid_id": [grid_id] * total_hours,
                    "ts": ts_list,
                    "temp_c": temp_c,
                    "precip_mm": rain_amount,
                },
                schema={
                    "weather_grid_id": pl.String,
                    "ts": pl.Datetime("us", "UTC"),
                    "temp_c": pl.Float64,
                    "precip_mm": pl.Float64,
                },
            )
        )

    return pl.concat(frames, how="vertical")


# --- Waste Log Seeding ---
def _build_initial_waste_logs(
    end_date: date,
    items_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Create initial deterministic waste_logs for both chn_kopi_kawan and chn_mamak_maju."""
    specs = [
        (
            "wst_01JDF92K",
            "chn_kopi_kawan",
            "out_bangsar_01",
            "itm_curry_puff",
            0,
            22,
            5,
            12,
            "end_of_day_unsold",
            "Afternoon thunderstorm slowed walk-ins after 16:00 MYT",
        ),
        (
            "wst_01JDF88A",
            "chn_kopi_kawan",
            "out_bangsar_01",
            "itm_egg_tart",
            1,
            22,
            2,
            8,
            "end_of_day_unsold",
            None,
        ),
        (
            "wst_01JDF77B",
            "chn_kopi_kawan",
            "out_ss2_05",
            "itm_nasi_lemak",
            1,
            21,
            58,
            6,
            "over_prepped",
            None,
        ),
        (
            "wst_01JDF65C",
            "chn_kopi_kawan",
            "out_gtown_02",
            "itm_kaya_toast",
            2,
            15,
            20,
            6,
            "burnt_spoiled",
            None,
        ),
        (
            "wst_01MMJ01A",
            "chn_mamak_maju",
            "out_mamak_kl_01",
            "itm_ayam_tandoori",
            0,
            23,
            30,
            5,
            "end_of_day_unsold",
            "Late-night rain reduced supper footfall",
        ),
        (
            "wst_01MMJ02B",
            "chn_mamak_maju",
            "out_mamak_jb_02",
            "itm_roti_canai",
            1,
            18,
            15,
            10,
            "over_prepped",
            None,
        ),
    ]

    logs: list[dict[str, Any]] = []
    for (
        waste_id,
        chain_id,
        outlet_id,
        item_id,
        day_offset,
        hh,
        mm,
        qty_units,
        reason,
        notes,
    ) in specs:
        item = items_by_id[item_id]
        bdate = end_date - timedelta(days=day_offset)
        logged_at = datetime.combine(bdate, time(hh, mm, 10), tzinfo=MYT_TZ).astimezone(UTC_TZ)
        unit_cost = float(item["unit_cost_myr"])
        unit_weight = float(item["unit_weight_kg"])
        logs.append(
            {
                "waste_log_id": waste_id,
                "chain_id": chain_id,
                "outlet_id": outlet_id,
                "item_id": item_id,
                "station": item["station"],
                "business_date": bdate.isoformat(),
                "logged_at": logged_at,
                "logged_by_user_id": "usr_sup_ali"
                if chain_id == "chn_kopi_kawan"
                else "usr_mmj_sup",
                "qty_units": qty_units,
                "kg": round(qty_units * unit_weight, 3),
                "unit_cost_myr_snapshot": round(unit_cost, 2),
                "myr_loss": round(qty_units * unit_cost, 2),
                "reason": reason,
                "notes": notes,
                "idempotency_key": f"seed_{waste_id}",
                "is_deleted": False,
            }
        )
    return logs


# --- Public Synthetic Dataset Generator ---
def generate_synthetic_dataset(
    days: int = 730,
    seed: int = 42,
    end_date: date = date(2026, 11, 26),
) -> SyntheticDataset:
    """Generate deterministic Malaysian F&B multi-tenant sales, weather, and waste data."""
    if days <= 0:
        raise ValueError("days must be positive")

    rng = np.random.default_rng(seed)
    start_date = end_date - timedelta(days=days - 1)
    ref_ts = datetime.combine(end_date, time(1, 0), tzinfo=MYT_TZ).astimezone(UTC_TZ)

    outlets = _build_outlets(ref_ts)
    items = _build_items(ref_ts)
    items_by_id = {str(it["item_id"]): it for it in items}
    outlets_df = pl.DataFrame(outlets)
    items_df = pl.DataFrame(items)

    weather_df = _generate_weather(outlets, start_date=start_date, days=days, rng=rng)
    weather_lookup: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for grid_id in weather_df["weather_grid_id"].unique().to_list():
        sub = weather_df.filter(pl.col("weather_grid_id") == grid_id).sort("ts")
        weather_lookup[str(grid_id)] = (
            sub["precip_mm"].to_numpy(),
            sub["temp_c"].to_numpy(),
        )

    total_hours = days * 24
    start_myt = datetime.combine(start_date, time(0, 0), tzinfo=MYT_TZ)
    ts_utc_list = [(start_myt + timedelta(hours=h)).astimezone(UTC_TZ) for h in range(total_hours)]
    hours_arr = np.array([(start_myt + timedelta(hours=h)).hour for h in range(total_hours)])
    growth_arr = 0.99 + 0.02 * (np.arange(total_hours) / max(1, total_hours - 1))

    all_dates = [start_date + timedelta(days=d) for d in range(days)]
    # Precompute business_date strings for cutoff_hour=0 and cutoff_hour=4
    biz_dates_c0 = [(start_myt + timedelta(hours=h)).date().isoformat() for h in range(total_hours)]
    biz_dates_c4 = [
        ((start_myt + timedelta(hours=h)) - timedelta(hours=4)).date().isoformat()
        for h in range(total_hours)
    ]

    sales_frames: list[pl.DataFrame] = []
    # Dispersion shape ~70 keeps Poisson-Gamma near-symmetric so median P50 bias stays < 2%
    gamma_shape = 70.0

    for outlet in outlets:
        chain_id = str(outlet["chain_id"])
        outlet_id = str(outlet["outlet_id"])
        state = str(outlet["state"])
        wk_pat = str(outlet["weekend_pattern"])
        sch_grp = str(outlet["school_group"])
        halal = str(outlet["halal_status"])
        cutoff_h = int(outlet["business_day_cutoff_hour"])
        is_24h = bool(outlet["operating_hours"]["is_24h"])
        grid_id = str(outlet["location"]["weather_grid_id"])
        out_mult = _OUTLET_MULTIPLIERS[outlet_id]

        precip_arr, _ = weather_lookup[grid_id]
        is_rain = precip_arr >= 0.5
        is_heavy_rain = precip_arr >= 5.0

        # Precompute daily calendar multiplier per outlet across all days
        daily_mult = np.ones(days, dtype=np.float64)
        ramadan_day_arr = np.zeros(days, dtype=np.int16)
        cny_kb_mask = np.zeros(days, dtype=bool)
        for d_idx, d_val in enumerate(all_dates):
            hol = lookup_holiday_features(d_val, state, wk_pat)
            sch = lookup_school_holiday_features(d_val, state, sch_grp, wk_pat)
            is_wknd = is_weekend_date(d_val, state, wk_pat)
            is_pay = is_payday_date(d_val)
            ram_day = lookup_ramadan_day(d_val)
            ramadan_day_arr[d_idx] = ram_day

            mult = 1.0
            if hol["is_long_weekend"] == 1:
                mult *= 1.28
            elif is_wknd:
                mult *= 1.18
            if is_pay:
                mult *= 1.08
            if hol["is_national_holiday"] == 1 or hol["is_state_holiday"] == 1:
                if outlet_id == "out_kb_04" and hol["holiday_type"] == "cny":
                    mult *= 0.85
                    cny_kb_mask[d_idx] = True
                elif outlet_id == "out_gtown_02":
                    mult *= 1.30
                else:
                    mult *= 1.22
            if sch["is_school_holiday"] == 1:
                mult *= 1.16 if is_wknd else 1.10
            daily_mult[d_idx] = mult

        daily_mult_h = np.repeat(daily_mult, 24)
        ramadan_active_h = np.repeat(ramadan_day_arr > 0, 24)

        # Ramadan hourly demand curve modulated by outlet halal_status and 24h mode
        ram_mult_h = np.ones(total_hours, dtype=np.float64)
        if is_24h:
            ram_mult_h = np.where(
                ramadan_active_h & (hours_arr >= 7) & (hours_arr <= 16), 0.40, ram_mult_h
            )
            ram_mult_h = np.where(
                ramadan_active_h & (hours_arr >= 17) & (hours_arr <= 18), 1.45, ram_mult_h
            )
            ram_mult_h = np.where(
                ramadan_active_h & (hours_arr >= 19) & (hours_arr <= 20), 1.50, ram_mult_h
            )
            ram_mult_h = np.where(
                ramadan_active_h & (hours_arr >= 21) & (hours_arr <= 23), 1.45, ram_mult_h
            )
            ram_mult_h = np.where(
                ramadan_active_h & (hours_arr >= 4) & (hours_arr <= 5), 1.65, ram_mult_h
            )
        elif halal == "halal_certified":
            ram_mult_h = np.where(
                ramadan_active_h & (hours_arr >= 7) & (hours_arr <= 16), 0.55, ram_mult_h
            )
            ram_mult_h = np.where(
                ramadan_active_h & (hours_arr >= 17) & (hours_arr <= 18), 1.70, ram_mult_h
            )
            ram_mult_h = np.where(
                ramadan_active_h & (hours_arr >= 19) & (hours_arr <= 20), 1.55, ram_mult_h
            )
        else:  # muslim_friendly
            ram_mult_h = np.where(
                ramadan_active_h & (hours_arr >= 7) & (hours_arr <= 16), 0.85, ram_mult_h
            )
            ram_mult_h = np.where(
                ramadan_active_h & (hours_arr >= 17) & (hours_arr <= 20), 1.25, ram_mult_h
            )

        base_profile = np.array(
            _MAMAK_HOURLY_PROFILE if is_24h else _KOPI_HOURLY_PROFILE,
            dtype=np.float64,
        )
        base_hourly = np.tile(base_profile, days)
        open_mask = (
            np.ones(total_hours, dtype=bool) if is_24h else ((hours_arr >= 6) & (hours_arr < 22))
        )
        open_indices = np.flatnonzero(open_mask)
        biz_dates_outlet = biz_dates_c4 if cutoff_h == 4 else biz_dates_c0

        chain_items = [it for it in items if it["chain_id"] == chain_id]
        ts_open = [ts_utc_list[i] for i in open_indices]
        bdate_open = [biz_dates_outlet[i] for i in open_indices]
        hour_open = hours_arr[open_indices].astype(np.int8)

        for item in chain_items:
            item_id = str(item["item_id"])
            item_mult = _ITEM_MULTIPLIERS[item_id]
            selling_price = float(item["selling_price_myr"])

            if item_id in _HOT_BEVERAGE_ITEMS:
                rain_mult = np.where(is_heavy_rain, 0.95, np.where(is_rain, 1.08, 1.0))
            else:
                rain_mult = np.where(is_heavy_rain, 0.74, np.where(is_rain, 0.89, 1.0))

            lam_full = (
                base_hourly
                * out_mult
                * item_mult
                * daily_mult_h
                * ram_mult_h
                * rain_mult
                * growth_arr
            )
            lam_open = np.maximum(0.0, lam_full[open_indices])

            # Gamma-Poisson mixture matches realistic retail count over-dispersion
            gamma_rates = rng.gamma(shape=gamma_shape, scale=lam_open / gamma_shape)
            units_open = rng.poisson(gamma_rates).astype(np.int32)
            rev_open = np.round(units_open * selling_price, 2)
            n_open = len(open_indices)

            sales_frames.append(
                pl.DataFrame(
                    {
                        "chain_id": [chain_id] * n_open,
                        "outlet_id": [outlet_id] * n_open,
                        "item_id": [item_id] * n_open,
                        "ts": ts_open,
                        "business_date": bdate_open,
                        "hour_myt": hour_open,
                        "units_sold": units_open,
                        "gross_revenue_myr": rev_open,
                        "event_type": ["sale"] * n_open,
                        "source": ["csv"] * n_open,
                    },
                    schema=[
                        ("chain_id", pl.String()),
                        ("outlet_id", pl.String()),
                        ("item_id", pl.String()),
                        ("ts", pl.Datetime("us", "UTC")),
                        ("business_date", pl.String()),
                        ("hour_myt", pl.Int8()),
                        ("units_sold", pl.Int32()),
                        ("gross_revenue_myr", pl.Float64()),
                        ("event_type", pl.String()),
                        ("source", pl.String()),
                    ],
                )
            )

    sales_df = pl.concat(sales_frames, how="vertical")
    waste_logs = _build_initial_waste_logs(end_date=end_date, items_by_id=items_by_id)

    # Enforce Pandera input contracts at synthetic generator exit
    validate_outlets_input(outlets_df)
    validate_items_input(items_df)
    validate_sales_input(sales_df)
    validate_weather_input(weather_df)

    return SyntheticDataset(
        outlets=outlets,
        items=items,
        outlets_df=outlets_df,
        items_df=items_df,
        sales_df=sales_df,
        weather_df=weather_df,
        waste_logs=waste_logs,
    )
