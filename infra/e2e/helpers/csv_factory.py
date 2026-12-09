# Deterministic CSV builders for Slice 1 onboarding, deduplication, overlap, and adversarial E2E tests.

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

MYT = ZoneInfo("Asia/Kuala_Lumpur")


def _to_csv_string(headers: list[str], rows: list[list[str | int | float]]) -> str:
    """Serialize headers and rows cleanly using Python's RFC-4180 CSV writer."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    writer.writerows(rows)
    return buf.getvalue()


def build_90_day_sales_csv(
    *,
    end_date: date,
    days: int = 90,
    outlet_code: str = "BGS-01",
    sku_code: str = "PST-KRP-01",
    unit_price: float = 3.50,
    hours: tuple[int, ...] = (8, 12, 16),
    base_units: int = 20,
    exact_units: int | None = None,
) -> str:
    """Build a deterministic multi-day sales CSV with explicit +08:00 MYT ISO timestamps."""
    start_date = end_date - timedelta(days=days - 1)
    headers = ["timestamp", "outlet", "sku", "units_sold", "price"]
    rows: list[list[str | int | float]] = []

    for day_offset in range(days):
        cur_day = start_date + timedelta(days=day_offset)
        for hour in hours:
            dt = datetime(cur_day.year, cur_day.month, cur_day.day, hour, 0, tzinfo=MYT)
            # Use exact_units when provided (e.g., 0 for zero-sales boundary); else deterministic rush curve.
            qty = (
                exact_units
                if exact_units is not None
                else base_units + (hour % 5) * 3 + (day_offset % 7)
            )
            rows.append([dt.isoformat(), outlet_code, sku_code, qty, f"{unit_price:.2f}"])

    return _to_csv_string(headers, rows)


def build_zero_sales_csv(
    *,
    end_date: date,
    days: int = 14,
    outlet_code: str = "BGS-01",
    sku_code: str = "PST-KRP-01",
    unit_price: float = 3.50,
    hours: tuple[int, ...] = (8, 12, 16),
) -> str:
    """Build a multi-day sales CSV where every single row has units_sold = 0."""
    return build_90_day_sales_csv(
        end_date=end_date,
        days=days,
        outlet_code=outlet_code,
        sku_code=sku_code,
        unit_price=unit_price,
        hours=hours,
        exact_units=0,
    )


def build_naive_myt_csv(
    *,
    target_date: date,
    outlet_code: str = "BGS-01",
    sku_code: str = "PST-KRP-01",
    unit_price: float = 3.50,
    hours: tuple[int, ...] = (8, 12),
    units_sold: int = 24,
) -> str:
    """Build CSV using naive DD/MM/YYYY HH:MM timestamps without timezone offsets."""
    headers = ["timestamp", "outlet", "sku", "units_sold", "price"]
    rows: list[list[str | int | float]] = []
    for hour in hours:
        ts_str = f"{target_date.strftime('%d/%m/%Y')} {hour:02d}:00"
        rows.append([ts_str, outlet_code, sku_code, units_sold, f"{unit_price:.2f}"])
    return _to_csv_string(headers, rows)


def build_reordered_alias_csv(
    *,
    end_date: date,
    days: int = 3,
    outlet_code: str = "BGS-01",
    alias_sku: str = "Karipap Ayam",
    unit_price: float = 3.50,
) -> tuple[str, dict[str, str]]:
    """Build CSV with non-standard reordered headers and POS alias SKU name."""
    headers = ["rm", "qty", "item_name", "branch", "sold_at"]
    column_mapping = {
        "timestamp": "sold_at",
        "outlet": "branch",
        "sku": "item_name",
        "units_sold": "qty",
        "price": "rm",
    }
    start_date = end_date - timedelta(days=days - 1)
    rows: list[list[str | int | float]] = []
    for day_offset in range(days):
        cur_day = start_date + timedelta(days=day_offset)
        for hour in (8, 12, 16):
            dt = datetime(cur_day.year, cur_day.month, cur_day.day, hour, 0, tzinfo=MYT)
            rows.append(
                [f"{unit_price:.2f}", 18 + (hour % 4), alias_sku, outlet_code, dt.isoformat()]
            )
    return _to_csv_string(headers, rows), column_mapping


def build_overlapping_delta_csv(
    *,
    end_date: date,
    days: int = 5,
    outlet_code: str = "BGS-01",
    sku_code: str = "PST-KRP-01",
    unit_price: float = 3.50,
    modified_day_offset: int = 0,
    modified_hour: int = 8,
    base_units: int = 30,
    modified_units: int = 35,
) -> str:
    """Build an overlapping CSV window where one specific hour has modified units_sold."""
    start_date = end_date - timedelta(days=days - 1)
    headers = ["timestamp", "outlet", "sku", "units_sold", "price"]
    rows: list[list[str | int | float]] = []
    for day_offset in range(days):
        cur_day = start_date + timedelta(days=day_offset)
        for hour in (8, 12):
            dt = datetime(cur_day.year, cur_day.month, cur_day.day, hour, 0, tzinfo=MYT)
            qty = (
                modified_units
                if (day_offset == modified_day_offset and hour == modified_hour)
                else base_units
            )
            rows.append([dt.isoformat(), outlet_code, sku_code, qty, f"{unit_price:.2f}"])
    return _to_csv_string(headers, rows)


def build_malformed_csv(
    *, valid_date: date, outlet_code: str = "BGS-01", sku_code: str = "PST-KRP-01"
) -> str:
    """Build CSV with 1 valid row plus 1 bad date, 1 negative qty, 1 bad price, and 1 blank cell."""
    valid_dt = datetime(
        valid_date.year, valid_date.month, valid_date.day, 8, 0, tzinfo=MYT
    ).isoformat()
    dt_9 = datetime(valid_date.year, valid_date.month, valid_date.day, 9, 0, tzinfo=MYT).isoformat()
    dt_10 = datetime(
        valid_date.year, valid_date.month, valid_date.day, 10, 0, tzinfo=MYT
    ).isoformat()
    dt_11 = datetime(
        valid_date.year, valid_date.month, valid_date.day, 11, 0, tzinfo=MYT
    ).isoformat()

    headers = ["timestamp", "outlet", "sku", "units_sold", "price"]
    rows: list[list[str | int | float]] = [
        [valid_dt, outlet_code, sku_code, 15, "3.50"],
        ["not-a-valid-date", outlet_code, sku_code, 12, "3.50"],  # badDates
        [dt_9, outlet_code, sku_code, -5, "3.50"],  # badQuantities
        [dt_10, outlet_code, sku_code, 10, "free"],  # badPrices
        [dt_11, outlet_code, "", 10, "3.50"],  # missingRequiredValues
    ]
    return _to_csv_string(headers, rows)


def build_blank_or_duplicate_header_csv(*, mode: str = "blank") -> str:
    """Build CSV with either a blank header or duplicate header names."""
    if mode == "duplicate":
        return "timestamp,outlet,sku,units_sold,price,price\n2026-11-20T08:00:00+08:00,BGS-01,PST-KRP-01,10,3.50,3.50\n"
    return "timestamp,,sku,units_sold,price\n2026-11-20T08:00:00+08:00,BGS-01,PST-KRP-01,10,3.50\n"


def build_large_csv(*, end_date: date, target_bytes: int = 5_500_000) -> bytes:
    """Generate a large (> 5 MB) valid CSV payload for upload boundary tests."""
    headers = "timestamp,outlet,sku,units_sold,price\n"
    line_template = "{ts},BGS-01,PST-KRP-01,25,3.50\n"
    chunks: list[str] = [headers]
    total_len = len(headers)
    hour_cursor = datetime(end_date.year, end_date.month, end_date.day, 21, 0, tzinfo=MYT)
    while total_len < target_bytes:
        line = line_template.format(ts=hour_cursor.isoformat())
        chunks.append(line)
        total_len += len(line)
        hour_cursor -= timedelta(hours=1)
    return "".join(chunks).encode("utf-8")
