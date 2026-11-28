"""Malaysian federal/state public holidays and KPM Group A/B school holidays (2024-2027)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import polars as pl

from sisa_features.calendar import effective_school_group, is_weekend_date


# --- Holiday & School Calendar Lookup Tables ---
@dataclass(frozen=True)
class HolidayEntry:
    """Single Malaysian public holiday occurrence for one or all states."""

    holiday_date: date
    holiday_type: str
    scope: str  # "national" | "state"
    states: frozenset[str] | None = None  # None means observed across all target states


_NO_NEW_YEAR_STATES = frozenset({"Johor", "Kelantan"})
_ALL_STATES = frozenset(
    {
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
    }
)
_NON_FRI_SAT_STATES = _ALL_STATES - _NO_NEW_YEAR_STATES
_THAIPUSAM_STATES = frozenset(
    {"WPKL", "Selangor", "Pulau Pinang", "Johor", "Perak", "Negeri Sembilan", "WP Putrajaya"}
)
_NUZUL_STATES = frozenset(
    {"WPKL", "Selangor", "Pulau Pinang", "Kelantan", "Terengganu", "Pahang", "Perak", "Perlis"}
)
_FT_STATES = frozenset({"WPKL", "WP Putrajaya", "WP Labuan"})

HOLIDAY_ENTRIES: tuple[HolidayEntry, ...] = (
    # --- 2024 ---
    HolidayEntry(date(2024, 1, 1), "new_year", "national", _NON_FRI_SAT_STATES),
    HolidayEntry(date(2024, 1, 25), "thaipusam", "state", _THAIPUSAM_STATES),
    HolidayEntry(date(2024, 2, 1), "ft_day", "state", _FT_STATES),
    HolidayEntry(date(2024, 2, 10), "cny", "national"),
    HolidayEntry(date(2024, 2, 11), "cny", "national"),
    HolidayEntry(date(2024, 2, 12), "cny_replacement", "national", _NON_FRI_SAT_STATES),
    HolidayEntry(date(2024, 3, 12), "awal_ramadan", "state", frozenset({"Johor", "Kedah"})),
    HolidayEntry(date(2024, 3, 23), "sultan_birthday", "state", frozenset({"Johor"})),
    HolidayEntry(date(2024, 3, 28), "nuzul_quran", "state", _NUZUL_STATES),
    HolidayEntry(date(2024, 4, 10), "aidilfitri", "national"),
    HolidayEntry(date(2024, 4, 11), "aidilfitri", "national"),
    HolidayEntry(date(2024, 5, 1), "labour", "national"),
    HolidayEntry(date(2024, 5, 22), "wesak", "national"),
    HolidayEntry(date(2024, 6, 3), "agong_birthday", "national"),
    HolidayEntry(date(2024, 6, 16), "arafah", "state", frozenset({"Kelantan", "Terengganu"})),
    HolidayEntry(date(2024, 6, 17), "aidiladha", "national"),
    HolidayEntry(date(2024, 6, 18), "aidiladha", "state", frozenset({"Kelantan", "Terengganu"})),
    HolidayEntry(date(2024, 7, 7), "awal_muharram", "national"),
    HolidayEntry(date(2024, 7, 7), "heritage_day", "state", frozenset({"Pulau Pinang"})),
    HolidayEntry(date(2024, 7, 8), "awal_muharram_repl", "national", _NON_FRI_SAT_STATES),
    HolidayEntry(date(2024, 7, 13), "governor_birthday", "state", frozenset({"Pulau Pinang"})),
    HolidayEntry(date(2024, 8, 31), "merdeka", "national"),
    HolidayEntry(date(2024, 9, 16), "malaysia_day", "national"),
    HolidayEntry(date(2024, 9, 29), "sultan_birthday", "state", frozenset({"Kelantan"})),
    HolidayEntry(date(2024, 9, 30), "sultan_birthday", "state", frozenset({"Kelantan"})),
    HolidayEntry(date(2024, 10, 31), "deepavali", "national"),
    HolidayEntry(date(2024, 12, 11), "sultan_birthday", "state", frozenset({"Selangor"})),
    HolidayEntry(date(2024, 12, 25), "christmas", "national"),
    # --- 2025 ---
    HolidayEntry(date(2025, 1, 1), "new_year", "national", _NON_FRI_SAT_STATES),
    HolidayEntry(date(2025, 1, 29), "cny", "national"),
    HolidayEntry(date(2025, 1, 30), "cny", "national"),
    HolidayEntry(date(2025, 2, 1), "ft_day", "state", _FT_STATES),
    HolidayEntry(date(2025, 2, 11), "thaipusam", "state", _THAIPUSAM_STATES),
    HolidayEntry(date(2025, 3, 2), "awal_ramadan", "state", frozenset({"Johor", "Kedah"})),
    HolidayEntry(date(2025, 3, 3), "awal_ramadan_repl", "state", frozenset({"Johor"})),
    HolidayEntry(date(2025, 3, 18), "nuzul_quran", "state", _NUZUL_STATES),
    HolidayEntry(date(2025, 3, 23), "sultan_birthday", "state", frozenset({"Johor"})),
    HolidayEntry(date(2025, 3, 24), "sultan_birthday_repl", "state", frozenset({"Johor"})),
    HolidayEntry(date(2025, 3, 31), "aidilfitri", "national"),
    HolidayEntry(date(2025, 4, 1), "aidilfitri", "national"),
    HolidayEntry(date(2025, 4, 2), "aidilfitri_day3", "state", frozenset({"Kelantan"})),
    HolidayEntry(date(2025, 5, 1), "labour", "national"),
    HolidayEntry(date(2025, 5, 12), "wesak", "national"),
    HolidayEntry(date(2025, 6, 2), "agong_birthday", "national"),
    HolidayEntry(date(2025, 6, 6), "arafah", "state", frozenset({"Kelantan", "Terengganu"})),
    HolidayEntry(date(2025, 6, 7), "aidiladha", "national"),
    HolidayEntry(date(2025, 6, 8), "aidiladha", "state", frozenset({"Kelantan", "Terengganu"})),
    HolidayEntry(date(2025, 6, 27), "awal_muharram", "national"),
    HolidayEntry(date(2025, 7, 7), "heritage_day", "state", frozenset({"Pulau Pinang"})),
    HolidayEntry(date(2025, 7, 12), "governor_birthday", "state", frozenset({"Pulau Pinang"})),
    HolidayEntry(date(2025, 8, 31), "merdeka", "national"),
    HolidayEntry(date(2025, 9, 1), "merdeka_repl", "national"),
    HolidayEntry(date(2025, 9, 5), "maulidur_rasul", "national"),
    HolidayEntry(date(2025, 9, 16), "malaysia_day", "national"),
    HolidayEntry(date(2025, 9, 29), "sultan_birthday", "state", frozenset({"Kelantan"})),
    HolidayEntry(date(2025, 9, 30), "sultan_birthday", "state", frozenset({"Kelantan"})),
    HolidayEntry(date(2025, 10, 20), "deepavali", "national"),
    HolidayEntry(date(2025, 12, 11), "sultan_birthday", "state", frozenset({"Selangor"})),
    HolidayEntry(date(2025, 12, 25), "christmas", "national"),
    # --- 2026 ---
    HolidayEntry(date(2026, 1, 1), "new_year", "national", _NON_FRI_SAT_STATES),
    HolidayEntry(date(2026, 2, 1), "ft_day", "state", _FT_STATES),
    HolidayEntry(date(2026, 2, 1), "thaipusam", "state", _THAIPUSAM_STATES),
    HolidayEntry(date(2026, 2, 2), "ft_thaipusam_repl", "state", _THAIPUSAM_STATES | _FT_STATES),
    HolidayEntry(date(2026, 2, 17), "cny", "national"),
    HolidayEntry(date(2026, 2, 18), "cny", "national"),
    HolidayEntry(date(2026, 2, 19), "awal_ramadan", "state", frozenset({"Johor", "Kedah"})),
    HolidayEntry(date(2026, 3, 7), "nuzul_quran", "state", _NUZUL_STATES),
    HolidayEntry(date(2026, 3, 8), "nuzul_quran_repl", "state", frozenset({"Kelantan"})),
    HolidayEntry(date(2026, 3, 21), "aidilfitri", "national"),
    HolidayEntry(date(2026, 3, 22), "aidilfitri", "national"),
    HolidayEntry(date(2026, 3, 23), "aidilfitri_repl", "national"),
    HolidayEntry(date(2026, 3, 23), "sultan_birthday", "state", frozenset({"Johor"})),
    HolidayEntry(date(2026, 5, 1), "labour", "national"),
    HolidayEntry(date(2026, 5, 26), "arafah", "state", frozenset({"Kelantan", "Terengganu"})),
    HolidayEntry(date(2026, 5, 27), "aidiladha", "national"),
    HolidayEntry(date(2026, 5, 28), "aidiladha", "state", frozenset({"Kelantan", "Terengganu"})),
    HolidayEntry(date(2026, 5, 31), "wesak", "national"),
    HolidayEntry(date(2026, 6, 1), "agong_birthday", "national"),
    HolidayEntry(date(2026, 6, 2), "wesak_repl", "national"),
    HolidayEntry(date(2026, 6, 17), "awal_muharram", "national"),
    HolidayEntry(date(2026, 7, 7), "heritage_day", "state", frozenset({"Pulau Pinang"})),
    HolidayEntry(date(2026, 7, 11), "governor_birthday", "state", frozenset({"Pulau Pinang"})),
    HolidayEntry(date(2026, 8, 25), "maulidur_rasul", "national"),
    HolidayEntry(date(2026, 8, 31), "merdeka", "national"),
    HolidayEntry(date(2026, 9, 16), "malaysia_day", "national"),
    HolidayEntry(date(2026, 9, 29), "sultan_birthday", "state", frozenset({"Kelantan"})),
    HolidayEntry(date(2026, 9, 30), "sultan_birthday", "state", frozenset({"Kelantan"})),
    HolidayEntry(date(2026, 11, 8), "deepavali", "national"),
    HolidayEntry(date(2026, 11, 9), "deepavali_repl", "national"),
    HolidayEntry(date(2026, 12, 11), "sultan_birthday", "state", frozenset({"Selangor"})),
    HolidayEntry(date(2026, 12, 25), "christmas", "national"),
    # --- 2027 ---
    HolidayEntry(date(2027, 1, 1), "new_year", "national", _NON_FRI_SAT_STATES),
    HolidayEntry(date(2027, 1, 22), "thaipusam", "state", _THAIPUSAM_STATES),
    HolidayEntry(date(2027, 2, 1), "ft_day", "state", _FT_STATES),
    HolidayEntry(date(2027, 2, 6), "cny", "national"),
    HolidayEntry(date(2027, 2, 7), "cny", "national"),
    HolidayEntry(date(2027, 2, 8), "cny_repl", "national"),
    HolidayEntry(date(2027, 2, 8), "awal_ramadan", "state", frozenset({"Johor", "Kedah"})),
    HolidayEntry(date(2027, 2, 24), "nuzul_quran", "state", _NUZUL_STATES),
    HolidayEntry(date(2027, 3, 10), "aidilfitri", "national"),
    HolidayEntry(date(2027, 3, 11), "aidilfitri", "national"),
    HolidayEntry(date(2027, 3, 23), "sultan_birthday", "state", frozenset({"Johor"})),
    HolidayEntry(date(2027, 5, 1), "labour", "national"),
    HolidayEntry(date(2027, 5, 16), "arafah", "state", frozenset({"Kelantan", "Terengganu"})),
    HolidayEntry(date(2027, 5, 17), "aidiladha", "national"),
    HolidayEntry(date(2027, 5, 18), "aidiladha", "state", frozenset({"Kelantan", "Terengganu"})),
    HolidayEntry(date(2027, 5, 20), "wesak", "national"),
    HolidayEntry(date(2027, 6, 6), "awal_muharram", "national"),
    HolidayEntry(date(2027, 6, 7), "agong_birthday", "national"),
    HolidayEntry(date(2027, 7, 7), "heritage_day", "state", frozenset({"Pulau Pinang"})),
    HolidayEntry(date(2027, 7, 10), "governor_birthday", "state", frozenset({"Pulau Pinang"})),
    HolidayEntry(date(2027, 8, 15), "maulidur_rasul", "national"),
    HolidayEntry(date(2027, 8, 16), "maulidur_rasul_repl", "national"),
    HolidayEntry(date(2027, 8, 31), "merdeka", "national"),
    HolidayEntry(date(2027, 9, 16), "malaysia_day", "national"),
    HolidayEntry(date(2027, 9, 29), "sultan_birthday", "state", frozenset({"Kelantan"})),
    HolidayEntry(date(2027, 9, 30), "sultan_birthday", "state", frozenset({"Kelantan"})),
    HolidayEntry(date(2027, 10, 28), "deepavali", "national"),
    HolidayEntry(date(2027, 12, 11), "sultan_birthday", "state", frozenset({"Selangor"})),
    HolidayEntry(date(2027, 12, 25), "christmas", "national"),
)

_HOLIDAYS_BY_DATE: dict[date, list[HolidayEntry]] = {}
for _entry in HOLIDAY_ENTRIES:
    _HOLIDAYS_BY_DATE.setdefault(_entry.holiday_date, []).append(_entry)

KPM_SCHOOL_HOLIDAYS_GROUP_A: tuple[tuple[date, date], ...] = (
    (date(2024, 5, 24), date(2024, 6, 2)),
    (date(2024, 9, 13), date(2024, 9, 21)),
    (date(2024, 12, 20), date(2024, 12, 28)),
    (date(2025, 1, 17), date(2025, 2, 15)),
    (date(2025, 5, 29), date(2025, 6, 9)),
    (date(2025, 9, 12), date(2025, 9, 20)),
    (date(2025, 12, 19), date(2026, 1, 10)),
    (date(2026, 3, 20), date(2026, 3, 28)),
    (date(2026, 5, 22), date(2026, 6, 6)),
    (date(2026, 8, 28), date(2026, 9, 5)),
    (date(2026, 12, 4), date(2027, 1, 3)),
    (date(2027, 3, 5), date(2027, 3, 13)),
    (date(2027, 5, 21), date(2027, 6, 5)),
    (date(2027, 8, 27), date(2027, 9, 4)),
    (date(2027, 12, 3), date(2027, 12, 31)),
)

KPM_SCHOOL_HOLIDAYS_GROUP_B: tuple[tuple[date, date], ...] = (
    (date(2024, 5, 25), date(2024, 6, 2)),
    (date(2024, 9, 14), date(2024, 9, 22)),
    (date(2024, 12, 21), date(2024, 12, 29)),
    (date(2025, 1, 18), date(2025, 2, 16)),
    (date(2025, 5, 29), date(2025, 6, 9)),
    (date(2025, 9, 13), date(2025, 9, 21)),
    (date(2025, 12, 20), date(2026, 1, 11)),
    (date(2026, 3, 21), date(2026, 3, 29)),
    (date(2026, 5, 23), date(2026, 6, 7)),
    (date(2026, 8, 29), date(2026, 9, 6)),
    (date(2026, 12, 5), date(2027, 1, 3)),
    (date(2027, 3, 6), date(2027, 3, 14)),
    (date(2027, 5, 22), date(2027, 6, 6)),
    (date(2027, 8, 28), date(2027, 9, 5)),
    (date(2027, 12, 4), date(2027, 12, 31)),
)


# --- Scalar Holiday & School Queries ---
def _holidays_for_state(d: date, state: str) -> list[HolidayEntry]:
    """Return active national/state holiday entries for (date, state)."""
    entries = _HOLIDAYS_BY_DATE.get(d, [])
    return [e for e in entries if e.states is None or state in e.states]


def _is_off_day(d: date, state: str, outlet_pattern: str) -> bool:
    """Return True if date is either a weekend or public holiday in the state."""
    return is_weekend_date(d, state, outlet_pattern) or bool(_holidays_for_state(d, state))


def _is_long_weekend(d: date, state: str, outlet_pattern: str) -> bool:
    """Detect contiguous >=3-day weekend/holiday streaks containing date d."""
    if not _is_off_day(d, state, outlet_pattern):
        return False
    left = 0
    while left < 4 and _is_off_day(d - timedelta(days=left + 1), state, outlet_pattern):
        left += 1
    right = 0
    while right < 4 and _is_off_day(d + timedelta(days=right + 1), state, outlet_pattern):
        right += 1
    return (1 + left + right) >= 3


def lookup_holiday_features(d: date, state: str, outlet_pattern: str) -> dict[str, int | str]:
    """Compute public holiday flags and primary holiday_type for (date, state)."""
    active = _holidays_for_state(d, state)
    is_national = 1 if any(e.scope == "national" for e in active) else 0
    is_state = 1 if any(e.scope == "state" for e in active) else 0
    if active:
        # Prefer national holiday_type if both national and state occur simultaneously
        national_match = next((e for e in active if e.scope == "national"), active[0])
        holiday_type = national_match.holiday_type
    else:
        holiday_type = "none"

    is_eve = 1 if _holidays_for_state(d + timedelta(days=1), state) else 0
    is_post = 1 if _holidays_for_state(d - timedelta(days=1), state) else 0
    is_long_wknd = 1 if _is_long_weekend(d, state, outlet_pattern) else 0

    return {
        "is_national_holiday": is_national,
        "is_state_holiday": is_state,
        "is_holiday_eve": is_eve,
        "is_post_holiday": is_post,
        "is_long_weekend": is_long_wknd,
        "holiday_type": holiday_type,
    }


def lookup_school_holiday_features(
    d: date,
    state: str,
    outlet_group: str,
    outlet_pattern: str,
) -> dict[str, int]:
    """Compute KPM Group A/B school holiday flags and day number."""
    group = effective_school_group(state, outlet_group, d)
    ranges = KPM_SCHOOL_HOLIDAYS_GROUP_A if group == "A" else KPM_SCHOOL_HOLIDAYS_GROUP_B

    day_num = 0
    for start_d, end_d in ranges:
        if start_d <= d <= end_d:
            day_num = (d - start_d).days + 1
            break

    is_school = 1 if day_num > 0 else 0
    is_school_wknd = 1 if (is_school == 1 and is_weekend_date(d, state, outlet_pattern)) else 0
    return {
        "is_school_holiday": is_school,
        "school_holiday_day_num": day_num,
        "is_school_holiday_weekend": is_school_wknd,
    }


# --- Vectorized Polars Join ---
def add_holiday_and_school_features(frame: pl.DataFrame) -> pl.DataFrame:
    """Join Malaysian public holidays and KPM school holidays onto (business_date, state, ...)."""
    combos = frame.select(["business_date", "state", "weekend_pattern", "school_group"]).unique()
    rows: list[dict[str, object]] = []
    for row in combos.iter_rows(named=True):
        bdate: date = row["business_date"]
        state: str = row["state"]
        wk_pat: str = row["weekend_pattern"]
        sch_grp: str = row["school_group"]
        hol = lookup_holiday_features(bdate, state, wk_pat)
        sch = lookup_school_holiday_features(bdate, state, sch_grp, wk_pat)
        rows.append(
            {
                "business_date": bdate,
                "state": state,
                "weekend_pattern": wk_pat,
                "school_group": sch_grp,
                "is_national_holiday": hol["is_national_holiday"],
                "is_state_holiday": hol["is_state_holiday"],
                "is_holiday_eve": hol["is_holiday_eve"],
                "is_post_holiday": hol["is_post_holiday"],
                "is_long_weekend": hol["is_long_weekend"],
                "holiday_type": hol["holiday_type"],
                "is_school_holiday": sch["is_school_holiday"],
                "school_holiday_day_num": sch["school_holiday_day_num"],
                "is_school_holiday_weekend": sch["is_school_holiday_weekend"],
            }
        )

    if not rows:
        return frame.with_columns(
            pl.lit(0, dtype=pl.Int8).alias("is_national_holiday"),
            pl.lit(0, dtype=pl.Int8).alias("is_state_holiday"),
            pl.lit(0, dtype=pl.Int8).alias("is_holiday_eve"),
            pl.lit(0, dtype=pl.Int8).alias("is_post_holiday"),
            pl.lit(0, dtype=pl.Int8).alias("is_long_weekend"),
            pl.lit("none", dtype=pl.String).alias("holiday_type"),
            pl.lit(0, dtype=pl.Int8).alias("is_school_holiday"),
            pl.lit(0, dtype=pl.Int16).alias("school_holiday_day_num"),
            pl.lit(0, dtype=pl.Int8).alias("is_school_holiday_weekend"),
        )

    lookup_df = pl.DataFrame(
        rows,
        schema={
            "business_date": pl.Date,
            "state": pl.String,
            "weekend_pattern": pl.String,
            "school_group": pl.String,
            "is_national_holiday": pl.Int8,
            "is_state_holiday": pl.Int8,
            "is_holiday_eve": pl.Int8,
            "is_post_holiday": pl.Int8,
            "is_long_weekend": pl.Int8,
            "holiday_type": pl.String,
            "is_school_holiday": pl.Int8,
            "school_holiday_day_num": pl.Int16,
            "is_school_holiday_weekend": pl.Int8,
        },
    )
    return frame.join(
        lookup_df,
        on=["business_date", "state", "weekend_pattern", "school_group"],
        how="left",
    )
