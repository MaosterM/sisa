"""Deterministic Hypothesis property-based tests for sisa_features invariants."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import polars as pl
from hypothesis import given, settings
from hypothesis import strategies as st

from sisa_features import build_feature_frame, build_training_frame
from sisa_features.calendar import (
    JOHO_SCHOOL_SWITCH_DATE,
    JOHO_WEEKEND_SWITCH_DATE,
    MYT_TZ,
    UTC_TZ,
    compute_business_date,
    effective_school_group,
    effective_weekend_pattern,
    normalize_cutoff_utc,
)
from sisa_features.lags import normalize_sales_hourly, utc_horizon_bounds
from sisa_features.ramadan import (
    RAMADAN_WINDOWS,
    add_ramadan_features,
    lookup_ramadan_day,
    maghrib_minute_myt,
)
from sisa_features.weather import add_weather_features

# --- Shared Hypothesis Strategies ---
_STATES_MY = (
    "WPKL",
    "Selangor",
    "Pulau Pinang",
    "Johor",
    "Kelantan",
    "Terengganu",
    "Kedah",
    "Perak",
    "Melaka",
    "Negeri Sembilan",
    "Pahang",
    "Perlis",
    "Sabah",
    "Sarawak",
    "WP Putrajaya",
    "WP Labuan",
)
_DATES_2024_2027 = st.dates(min_value=date(2024, 1, 1), max_value=date(2027, 12, 31))
_NAIVE_DATETIMES = st.datetimes(
    min_value=datetime(2024, 1, 1, 0, 0),
    max_value=datetime(2027, 12, 31, 23, 59),
)


def _minimal_entities() -> tuple[pl.DataFrame, pl.DataFrame]:
    """Create minimal single-series outlet and item frames for feature property checks."""
    outlets_df = pl.DataFrame(
        [
            {
                "chain_id": "chn_prop",
                "outlet_id": "out_prop_01",
                "state": "WPKL",
                "weekend_pattern": "SAT_SUN",
                "school_group": "B",
                "halal_status": "halal_certified",
                "business_day_cutoff_hour": 0,
                "open_hour": 6,
                "close_hour": 22,
                "is_24h": False,
                "lat": 3.1390,
                "lon": 101.6869,
                "weather_grid_id": "my_kl_03",
                "is_active": True,
            }
        ]
    )
    items_df = pl.DataFrame(
        [
            {
                "chain_id": "chn_prop",
                "item_id": "itm_prop_01",
                "category": "pastry",
                "station": "Pastry Counter",
                "is_active": True,
            }
        ]
    )
    return outlets_df, items_df


def _baseline_sales(end_utc: datetime, hours: int = 24 * 35) -> pl.DataFrame:
    """Create deterministic hourly sales covering 35 days before end_utc."""
    start_utc = end_utc - timedelta(hours=hours)
    ts_list = [start_utc + timedelta(hours=h) for h in range(hours)]
    units = [float(10 + (h % 12)) for h in range(hours)]
    return pl.DataFrame(
        {
            "chain_id": ["chn_prop"] * hours,
            "outlet_id": ["out_prop_01"] * hours,
            "item_id": ["itm_prop_01"] * hours,
            "ts": ts_list,
            "units_sold": units,
        },
        schema={
            "chain_id": pl.String,
            "outlet_id": pl.String,
            "item_id": pl.String,
            "ts": pl.Datetime("us", "UTC"),
            "units_sold": pl.Float64,
        },
    )


# --- 1. Calendar & Johor Transitions ---
@settings(max_examples=40, deadline=None)
@given(
    naive_dt=_NAIVE_DATETIMES,
    cutoff_hour=st.sampled_from([0, 4]),
    tz_choice=st.sampled_from(["naive", "MYT", "UTC"]),
)
def test_property_calendar_business_date_and_utc_cutoff(
    naive_dt: datetime,
    cutoff_hour: int,
    tz_choice: str,
) -> None:
    """Verify business-day shift and UTC normalization for arbitrary datetimes."""
    ts_myt = naive_dt.replace(tzinfo=MYT_TZ)
    expected_bdate = (ts_myt - timedelta(hours=cutoff_hour)).date()
    assert compute_business_date(ts_myt, cutoff_hour=cutoff_hour) == expected_bdate

    if tz_choice == "naive":
        raw_cutoff = naive_dt
        expected_utc = naive_dt.replace(tzinfo=MYT_TZ).astimezone(UTC_TZ)
    elif tz_choice == "MYT":
        raw_cutoff = ts_myt
        expected_utc = ts_myt.astimezone(UTC_TZ)
    else:
        raw_cutoff = naive_dt.replace(tzinfo=UTC_TZ)
        expected_utc = raw_cutoff

    normalized = normalize_cutoff_utc(raw_cutoff)
    assert normalized.tzinfo == UTC_TZ
    assert normalized == expected_utc


@settings(max_examples=40, deadline=None)
@given(
    bdate=_DATES_2024_2027,
    state=st.sampled_from(_STATES_MY),
    outlet_pattern=st.sampled_from(["FRI_SAT", "SAT_SUN"]),
    outlet_group=st.sampled_from(["A", "B"]),
)
def test_property_johor_historical_transitions(
    bdate: date,
    state: str,
    outlet_pattern: str,
    outlet_group: str,
) -> None:
    """Verify Johor pre-2025 switches override outlet pattern/group consistently."""
    eff_pat = effective_weekend_pattern(state, outlet_pattern, bdate)
    if state == "Johor" and bdate < JOHO_WEEKEND_SWITCH_DATE:
        assert eff_pat == "FRI_SAT"
    else:
        assert eff_pat == outlet_pattern

    eff_grp = effective_school_group(state, outlet_group, bdate)
    if state == "Johor" and bdate < JOHO_SCHOOL_SWITCH_DATE:
        assert eff_grp == "A"
    else:
        assert eff_grp == outlet_group


@settings(max_examples=40, deadline=None)
@given(
    cutoff_day=st.dates(min_value=date(2026, 2, 1), max_value=date(2026, 11, 26)),
    cutoff_hour=st.integers(min_value=0, max_value=23),
)
def test_property_cyclical_trigonometry_unit_circle(cutoff_day: date, cutoff_hour: int) -> None:
    """Verify hour and day-of-week cyclical encodings always lie on the unit circle."""
    outlets_df, items_df = _minimal_entities()
    cutoff_myt = datetime(
        cutoff_day.year, cutoff_day.month, cutoff_day.day, cutoff_hour, 30, tzinfo=MYT_TZ
    )
    sales_df = _baseline_sales(cutoff_myt.astimezone(UTC_TZ), hours=24 * 10)

    frame = build_feature_frame(
        sales_df=sales_df,
        outlets_df=outlets_df,
        items_df=items_df,
        cutoff_ts=cutoff_myt,
        horizon_hours=24,
    )

    hour_norm = frame.select((pl.col("hour_sin").pow(2) + pl.col("hour_cos").pow(2)).alias("n"))[
        "n"
    ]
    dow_norm = frame.select((pl.col("dow_sin").pow(2) + pl.col("dow_cos").pow(2)).alias("n"))["n"]
    assert all(math.isclose(val, 1.0, abs_tol=1e-9) for val in hour_norm.to_list())
    assert all(math.isclose(val, 1.0, abs_tol=1e-9) for val in dow_norm.to_list())


# --- 2. Ramadan & Astronomical Maghrib ---
@settings(max_examples=40, deadline=None)
@given(
    d=_DATES_2024_2027,
    lat=st.floats(min_value=1.0, max_value=7.0, allow_nan=False, allow_infinity=False),
    lon=st.floats(min_value=99.5, max_value=119.5, allow_nan=False, allow_infinity=False),
)
def test_property_ramadan_bounds_and_malaysian_maghrib(d: date, lat: float, lon: float) -> None:
    """Verify Ramadan index lies in 0..30 and Malaysian sunset stays within 17:30-20:00 MYT."""
    ram_day = lookup_ramadan_day(d)
    assert 0 <= ram_day <= 30

    maghrib_min = maghrib_minute_myt(d, lat=lat, lon=lon)
    assert 1050.0 <= maghrib_min <= 1200.0


@settings(max_examples=40, deadline=None)
@given(
    bdate=st.one_of(
        _DATES_2024_2027,
        st.sampled_from(
            [
                start + timedelta(days=offset)
                for start, _ in RAMADAN_WINDOWS
                for offset in (0, 5, 15, 25)
            ]
        ),
    ),
    hour=st.integers(min_value=0, max_value=23),
    state=st.sampled_from(_STATES_MY),
    lat=st.floats(min_value=1.0, max_value=7.0, allow_nan=False, allow_infinity=False),
    lon=st.floats(min_value=99.5, max_value=119.5, allow_nan=False, allow_infinity=False),
)
def test_property_ramadan_shift_flags_mutual_exclusion(
    bdate: date,
    hour: int,
    state: str,
    lat: float,
    lon: float,
) -> None:
    """Verify Ramadan shift flags are 0 outside Ramadan and mutually exclusive inside."""
    df = pl.DataFrame(
        {
            "business_date": [bdate],
            "hour_of_day": [hour],
            "state": [state],
            "lat": [lat],
            "lon": [lon],
        },
        schema={
            "business_date": pl.Date,
            "hour_of_day": pl.Int8,
            "state": pl.String,
            "lat": pl.Float64,
            "lon": pl.Float64,
        },
    )
    enriched = add_ramadan_features(df)
    shift_cols = [
        "is_sahur_window",
        "is_ramadan_daytime_fast",
        "is_pre_buka_tapau_surge",
        "is_buka_puasa_peak",
        "is_moreh_supper",
    ]
    shift_sum = sum(int(enriched[col][0]) for col in shift_cols)
    is_ram = int(enriched["is_ramadan"][0])

    if is_ram == 0:
        assert shift_sum == 0
    else:
        # Disjoint hour ranges imply at most one shift window is active per hour
        assert shift_sum <= 1


# --- 3. Sales Normalization & Void Clamping ---
@settings(max_examples=40, deadline=None)
@given(
    events=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=72),  # hour offset
            st.integers(min_value=0, max_value=59),  # minute offset
            st.floats(min_value=-50.0, max_value=100.0, allow_nan=False, allow_infinity=False),
        ),
        min_size=1,
        max_size=30,
    ),
    use_naive=st.booleans(),
)
def test_property_sales_normalization_uniqueness_and_clamping(
    events: list[tuple[int, int, float]],
    use_naive: bool,
) -> None:
    """Verify hourly aggregation produces unique UTC hour keys and clamped units >= 0."""
    anchor = datetime(2026, 6, 1, 0, 0, tzinfo=ZoneInfo("UTC"))
    rows: list[dict[str, object]] = []
    for hour_off, minute_off, units in events:
        ts_val = anchor + timedelta(hours=hour_off, minutes=minute_off)
        if use_naive:
            ts_val = ts_val.astimezone(MYT_TZ).replace(tzinfo=None)
        rows.append(
            {
                "chain_id": "chn_prop",
                "outlet_id": "out_prop_01",
                "item_id": "itm_prop_01",
                "ts": ts_val,
                "units_sold": units,
            }
        )

    raw_df = pl.DataFrame(rows)
    normalized = normalize_sales_hourly(raw_df)

    # Unique (chain_id, outlet_id, item_id, ts) keys on exact UTC hour boundaries
    key_count = normalized.select(["chain_id", "outlet_id", "item_id", "ts"]).n_unique()
    assert key_count == len(normalized)
    assert (normalized["units_sold"] >= 0.0).all()

    ts_dtype = normalized["ts"].dtype
    assert isinstance(ts_dtype, pl.Datetime) and ts_dtype.time_zone == "UTC"
    for ts_item in normalized["ts"].to_list():
        assert ts_item.minute == 0 and ts_item.second == 0 and ts_item.microsecond == 0


# --- 4. Zero-Leakage Causality & Serving/Training Parity ---
@settings(max_examples=40, deadline=None)
@given(
    cutoff_day=st.dates(min_value=date(2026, 4, 1), max_value=date(2026, 11, 20)),
    cutoff_hour=st.integers(min_value=0, max_value=23),
    cutoff_minute=st.sampled_from([0, 15, 30, 45]),
    horizon_hours=st.sampled_from([24, 48, 72]),
    future_spike=st.floats(
        min_value=100.0, max_value=5000.0, allow_nan=False, allow_infinity=False
    ),
)
def test_property_zero_leakage_horizon_masking_and_parity(
    cutoff_day: date,
    cutoff_hour: int,
    cutoff_minute: int,
    horizon_hours: int,
    future_spike: float,
) -> None:
    """Verify future sales >= obs_end_utc cannot leak and training matches serving."""
    outlets_df, items_df = _minimal_entities()
    cutoff_myt = datetime(
        cutoff_day.year,
        cutoff_day.month,
        cutoff_day.day,
        cutoff_hour,
        cutoff_minute,
        tzinfo=MYT_TZ,
    )
    cutoff_utc = normalize_cutoff_utc(cutoff_myt)
    _, obs_end_utc = utc_horizon_bounds(cutoff_utc)

    # Include sales both strictly before obs_end_utc and inside future horizon
    base_sales = _baseline_sales(obs_end_utc + timedelta(hours=horizon_hours), hours=24 * 35)
    mutated_sales = base_sales.with_columns(
        pl.when(pl.col("ts") >= obs_end_utc)
        .then(pl.lit(future_spike))
        .otherwise(pl.col("units_sold"))
        .alias("units_sold")
    )

    clean_frame = build_feature_frame(
        sales_df=base_sales,
        outlets_df=outlets_df,
        items_df=items_df,
        cutoff_ts=cutoff_myt,
        horizon_hours=horizon_hours,
    )
    mutated_frame = build_feature_frame(
        sales_df=mutated_sales,
        outlets_df=outlets_df,
        items_df=items_df,
        cutoff_ts=cutoff_myt,
        horizon_hours=horizon_hours,
    )
    assert clean_frame.equals(mutated_frame)

    # Horizon lag masking invariants
    h_gt_1 = clean_frame.filter(pl.col("horizon_hours") > 1)
    assert h_gt_1["lag_1h"].null_count() == len(h_gt_1)
    h_gt_24 = clean_frame.filter(pl.col("horizon_hours") > 24)
    assert h_gt_24["lag_24h"].null_count() == len(h_gt_24)

    # Serving/training exact feature parity
    train_frame = build_training_frame(
        sales_df=base_sales,
        outlets_df=outlets_df,
        items_df=items_df,
        origin_cutoffs=[cutoff_myt],
        horizon_hours=horizon_hours,
    )
    assert train_frame.drop("y").equals(clean_frame)


# --- 5. Weather Threshold Invariants ---
@settings(max_examples=40, deadline=None)
@given(
    precip_seq=st.lists(
        st.floats(min_value=0.0, max_value=40.0, allow_nan=False, allow_infinity=False),
        min_size=6,
        max_size=24,
    ),
    temp_seq=st.lists(
        st.floats(min_value=15.0, max_value=42.0, allow_nan=False, allow_infinity=False),
        min_size=6,
        max_size=24,
    ),
)
def test_property_weather_threshold_and_rolling_invariants(
    precip_seq: list[float],
    temp_seq: list[float],
) -> None:
    """Verify rain/heavy-rain thresholds and 3h rolling sum >= instantaneous precip."""
    n = min(len(precip_seq), len(temp_seq))
    start_utc = datetime(2026, 8, 1, 0, 0, tzinfo=ZoneInfo("UTC"))
    ts_list = [start_utc + timedelta(hours=i) for i in range(n)]

    frame = pl.DataFrame(
        {
            "weather_grid_id": ["my_kl_03"] * n,
            "ts": ts_list,
            "hour_of_day": [(ts.astimezone(MYT_TZ)).hour for ts in ts_list],
        },
        schema={
            "weather_grid_id": pl.String,
            "ts": pl.Datetime("us", "UTC"),
            "hour_of_day": pl.Int8,
        },
    )
    weather_df = pl.DataFrame(
        {
            "weather_grid_id": ["my_kl_03"] * n,
            "ts": ts_list,
            "temp_c": temp_seq[:n],
            "precip_mm": precip_seq[:n],
        },
        schema={
            "weather_grid_id": pl.String,
            "ts": pl.Datetime("us", "UTC"),
            "temp_c": pl.Float64,
            "precip_mm": pl.Float64,
        },
    )

    enriched = add_weather_features(frame, weather_df=weather_df)
    for row in enriched.iter_rows(named=True):
        precip = float(row["precip_mm"])
        roll_3h = float(row["precip_roll_3h_mm"])
        is_rain = int(row["is_rain"])
        is_heavy = int(row["is_heavy_rain"])

        if precip >= 5.0:
            assert is_heavy == 1 and is_rain == 1
        elif precip < 0.5:
            assert is_rain == 0 and is_heavy == 0
        else:
            assert is_rain == 1 and is_heavy == 0

        # 3h rolling sum over non-negative precipitation is always >= current hour precip
        assert roll_3h + 1e-9 >= precip
