"""Slice 1 CSV onboarding and multi-vendor POS webhook ingestion services."""

from __future__ import annotations

import calendar
import contextlib
import csv
import hashlib
import io
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from fastapi import UploadFile
from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.core.context import validate_safe_identifier
from app.core.errors import InvalidCallerContextError, SisaApiError, UnprocessableError
from app.core.logging import get_logger
from app.core.security import decrypt_webhook_secret, verify_hmac_signature
from app.core.time import MYT_TZ, UTC_TZ, compute_business_date, now_utc, today_myt_date
from app.db.mongo import round_half_up_float, to_decimal, to_decimal128
from app.schemas.common import PosProvider
from app.schemas.ingest import (
    DataQualityReport,
    InvalidReasons,
    PosWebhookBatchRequest,
    PosWebhookError,
    PosWebhookResponse,
)

# --- Module Logger ---
logger = get_logger("ingest")

# --- CSV Validation Constants (Aligned with web/src/lib/csv.ts) ---
MAX_CSV_BYTES = 25 * 1024 * 1024
MAX_WEBHOOK_EVENTS = 500
REQUIRED_CSV_FIELDS: tuple[str, ...] = ("timestamp", "outlet", "sku", "units_sold", "price")

FIELD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "timestamp": (
        "timestamp",
        "receipt_time_myt",
        "sold_at",
        "sale_date",
        "business_date",
        "date_myt",
        "datetime",
        "date",
        "time",
        "created_at",
    ),
    "outlet": (
        "outlet",
        "outlet_code",
        "outlet_id",
        "branch",
        "branch_code",
        "store",
        "store_code",
    ),
    "sku": (
        "sku",
        "item_sku",
        "sku_code",
        "item",
        "item_name",
        "product",
        "product_name",
        "menu_item",
    ),
    "units_sold": ("units_sold", "qty", "qty_sold", "quantity", "units", "count", "sold_qty"),
    "price": (
        "price",
        "price_myr",
        "unit_price_myr",
        "unit_price",
        "selling_price",
        "price_rm",
        "rm",
    ),
}

_ISO_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(Z|z|[+-]\d{2}:?\d{2})?)?$"
)
_MY_TS_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$")
_QTY_RE = re.compile(r"^-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
_PRICE_PREFIX_RE = re.compile(r"^(RM|MYR)\s*", re.IGNORECASE)


# --- Internal Parsed Types ---
@dataclass(frozen=True)
class ParsedTimestamp:
    """Normalized MYT and UTC datetimes parsed from CSV/webhook strings."""

    ts_utc: datetime
    ts_myt: datetime
    date_str: str
    has_explicit_tz: bool


@dataclass(frozen=True)
class NormalizedWebhookEvent:
    """Canonical representation across StoreHub, FeedMe, Qashier, Loyverse, and canonical."""

    outlet_ref: str
    sku_ref: str
    qty: int
    unit_price_myr: Decimal
    ts: ParsedTimestamp
    pos_tx_id: str | None
    line_seq: str
    event_type: str
    ref_pos_tx_id: str | None


# --- CSV Parsing & Date/Number Helpers ---
def normalize_csv_headers(raw_headers: list[str]) -> list[str]:
    """Preserve positional blank headers ('Column N') and disambiguate duplicate names."""
    trimmed = [h.strip() for h in raw_headers]
    if not trimmed or all(h == "" for h in trimmed):
        return []

    used: set[str] = set()
    normalized: list[str] = []
    for idx, cell in enumerate(trimmed):
        base = cell if cell else f"Column {idx + 1}"
        if base not in used:
            used.add(base)
            normalized.append(base)
            continue
        suffix = 2
        candidate = f"{base} ({suffix})"
        while candidate in used:
            suffix += 1
            candidate = f"{base} ({suffix})"
        used.add(candidate)
        normalized.append(candidate)
    return normalized


def parse_csv_bytes(raw_bytes: bytes) -> tuple[list[str], list[list[str]]]:
    """Decode UTF-8 (with optional BOM) CSV bytes into normalized headers and padded rows."""
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    if not text.strip():
        return ([], [])

    reader = csv.reader(io.StringIO(text))
    records = [
        [cell.strip() for cell in row] for row in reader if any(c.strip() != "" for c in row)
    ]
    if not records:
        return ([], [])

    headers = normalize_csv_headers(records[0])
    if not headers:
        return ([], [])

    rows: list[list[str]] = []
    width = len(headers)
    for row in records[1:]:
        padded = [row[c] if c < len(row) else "" for c in range(width)]
        rows.append(padded)
    return (headers, rows)


def suggest_column_mapping(headers: list[str]) -> dict[str, str]:
    """Auto-suggest canonical Sisa fields matching web/src/lib/csv.ts synonyms."""
    mapping: dict[str, str] = {field: "" for field in REQUIRED_CSV_FIELDS}
    used: set[str] = set()
    norm_headers = [(raw, re.sub(r"[\s-]+", "_", raw.strip().lower())) for raw in headers]

    for field in REQUIRED_CSV_FIELDS:
        for syn in FIELD_SYNONYMS[field]:
            match = next(
                (raw for raw, norm in norm_headers if raw not in used and norm == syn), None
            )
            if match is not None:
                mapping[field] = match
                used.add(match)
                break

    for field in REQUIRED_CSV_FIELDS:
        if mapping[field]:
            continue
        syns = FIELD_SYNONYMS[field]
        match = next(
            (
                raw
                for raw, norm in norm_headers
                if raw not in used and any(syn in norm or norm in syn for syn in syns)
            ),
            None,
        )
        if match is not None:
            mapping[field] = match
            used.add(match)

    return mapping


def _is_valid_calendar(
    year: int, month: int, day: int, hour: int, minute: int, second: int
) -> bool:
    """Validate calendar date in [2000..2100] and clock components."""
    if not (2000 <= year <= 2100):
        return False
    if not (1 <= month <= 12 and 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return False
    _, max_day = calendar.monthrange(year, month)
    return 1 <= day <= max_day


def parse_myt_timestamp(raw_value: str) -> ParsedTimestamp | None:
    """Parse ISO-8601 or Malaysian DD/MM/YYYY timestamp, localizing naive values to MYT."""
    raw = raw_value.strip()
    if not raw:
        return None

    iso_match = _ISO_TS_RE.match(raw)
    if iso_match:
        year = int(iso_match.group(1))
        month = int(iso_match.group(2))
        day = int(iso_match.group(3))
        hour = int(iso_match.group(4)) if iso_match.group(4) else 0
        minute = int(iso_match.group(5)) if iso_match.group(5) else 0
        second = int(iso_match.group(6)) if iso_match.group(6) else 0
        if not _is_valid_calendar(year, month, day, hour, minute, second):
            return None

        tz_part = iso_match.group(8)
        has_explicit_tz = tz_part is not None
        if tz_part is None:
            dt_myt = datetime(year, month, day, hour, minute, second, tzinfo=MYT_TZ)
        else:
            norm_tz = (
                "+00:00"
                if tz_part.upper() == "Z"
                else (tz_part if ":" in tz_part else f"{tz_part[:3]}:{tz_part[3:]}")
            )
            dt_aware = datetime.fromisoformat(
                f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}{norm_tz}"
            )
            dt_myt = dt_aware.astimezone(MYT_TZ)

        return ParsedTimestamp(
            ts_utc=dt_myt.astimezone(UTC_TZ),
            ts_myt=dt_myt,
            date_str=dt_myt.date().isoformat(),
            has_explicit_tz=has_explicit_tz,
        )

    my_match = _MY_TS_RE.match(raw)
    if my_match:
        day = int(my_match.group(1))
        month = int(my_match.group(2))
        year = int(my_match.group(3))
        hour = int(my_match.group(4)) if my_match.group(4) else 0
        minute = int(my_match.group(5)) if my_match.group(5) else 0
        second = int(my_match.group(6)) if my_match.group(6) else 0
        if not _is_valid_calendar(year, month, day, hour, minute, second):
            return None
        dt_myt = datetime(year, month, day, hour, minute, second, tzinfo=MYT_TZ)
        return ParsedTimestamp(
            ts_utc=dt_myt.astimezone(UTC_TZ),
            ts_myt=dt_myt,
            date_str=dt_myt.date().isoformat(),
            has_explicit_tz=False,
        )

    return None


def _parse_qty(raw: str) -> float | None:
    """Parse non-negative finite quantity string (allowing thousands commas)."""
    trimmed = raw.strip()
    if not trimmed or not _QTY_RE.match(trimmed):
        return None
    try:
        val = float(trimmed.replace(",", ""))
    except ValueError:
        return None
    if not math.isfinite(val) or val < 0.0:
        return None
    return val


def _parse_price(raw: str) -> float | None:
    """Parse MYR price string (stripping RM/MYR prefix and commas)."""
    cleaned = _PRICE_PREFIX_RE.sub("", raw.strip()).replace(",", "")
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(val) or val < 0.0:
        return None
    return val


# --- Chain-Scoped Outlet & SKU Resolution Helpers ---
async def _load_chain_lookups(
    db: Any, chain_id: str
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], set[str]]:
    """Build case-insensitive outlet and SKU lookup maps scoped strictly to chain_id."""
    outlets_docs = await db["outlets"].find({"chain_id": chain_id}).to_list(length=500)
    items_docs = await db["items"].find({"chain_id": chain_id}).to_list(length=1000)

    outlet_map: dict[str, dict[str, Any]] = {}
    for o in outlets_docs:
        for key in (o.get("outlet_id"), o.get("code"), o.get("name")):
            if isinstance(key, str) and key.strip():
                outlet_map[key.strip().lower()] = o

    item_map: dict[str, dict[str, Any]] = {}
    known_skus: set[str] = set()
    for it in items_docs:
        for key in (it.get("item_id"), it.get("sku_code"), it.get("name")):
            if isinstance(key, str) and key.strip():
                norm = key.strip().lower()
                item_map[norm] = it
                known_skus.add(norm)
        for alias in it.get("pos_aliases") or []:
            if isinstance(alias, str) and alias.strip():
                norm = alias.strip().lower()
                item_map[norm] = it
                known_skus.add(norm)

    return (outlet_map, item_map, known_skus)


async def _best_effort_enqueue_recompute(arq_pool: Any, chain_id: str, min_date_myt: str) -> None:
    """Trigger async ARQ feature recomputation if late historical sales arrived."""
    if arq_pool is None:
        return
    with contextlib.suppress(Exception):
        min_d = datetime.fromisoformat(min_date_myt).date()
        if min_d < today_myt_date() - timedelta(days=1):
            await arq_pool.enqueue_job(
                "recompute_chain_features",
                chain_id,
                min_date_myt,
                _job_id=f"recompute:{chain_id}:{min_date_myt}:{uuid4().hex[:8]}",
            )


# --- Slice 1A: CSV Onboarding & Delta Reconciliation ---
async def ingest_csv_upload(
    db: Any,
    chain_id: str,
    upload: UploadFile,
    raw_mapping: str | None = None,
    pos_provider: PosProvider = "csv",
    arq_pool: Any = None,
) -> DataQualityReport:
    """Validate CSV matching web/src/lib/csv.ts, deduplicate, and persist sales time-series."""
    raw_bytes = await upload.read(MAX_CSV_BYTES + 1)
    if len(raw_bytes) > MAX_CSV_BYTES:
        raise UnprocessableError(
            detail="CSV file exceeds 25 MB limit",
            code="PAYLOAD_TOO_LARGE",
        )

    headers, rows = parse_csv_bytes(raw_bytes)
    parsed_mapping: dict[str, str] = {}
    if raw_mapping and raw_mapping.strip():
        try:
            loaded = json.loads(raw_mapping)
            if isinstance(loaded, dict):
                parsed_mapping = {str(k): str(v) for k, v in loaded.items() if v is not None}
        except json.JSONDecodeError as exc:
            raise UnprocessableError(
                detail="columnMapping must be valid JSON object",
                code="INVALID_COLUMN_MAPPING",
            ) from exc

    if not parsed_mapping:
        parsed_mapping = suggest_column_mapping(headers)

    errors: list[str] = []
    warnings: list[str] = []

    if not headers or not rows:
        errors.append("CSV file is empty or contains no data rows.")
        return DataQualityReport(
            total_rows=0,
            valid_rows=0,
            invalid_rows=0,
            duplicate_rows=0,
            date_span_days=0,
            timezone_assumed="naive_tz_assumed_myt",
            unmapped_skus=[],
            pos_provider=pos_provider,
            column_mapping=parsed_mapping,
            invalid_reasons=InvalidReasons(),
            warnings=warnings,
            errors=errors,
            mapped_outlets=[],
            min_date_myt=None,
            max_date_myt=None,
            total_units_sold=0.0,
            total_revenue_myr=0.0,
            is_ready_to_complete=False,
        )

    header_index: dict[str, int] = {}
    for idx, h in enumerate(headers):
        header_index.setdefault(h, idx)

    missing_fields: list[str] = []
    assigned_cols: list[str] = []
    for field in REQUIRED_CSV_FIELDS:
        col = parsed_mapping.get(field, "").strip()
        if not col or col not in header_index:
            missing_fields.append(field)
        else:
            assigned_cols.append(col)

    if missing_fields:
        errors.append(
            f"Missing required column mapping: {', '.join(missing_fields)}. "
            "Map all 5 Sisa fields to continue."
        )

    seen_cols: set[str] = set()
    dup_cols: list[str] = []
    for col in assigned_cols:
        if col in seen_cols and col not in dup_cols:
            dup_cols.append(col)
        seen_cols.add(col)
    if dup_cols:
        errors.append(
            f"Duplicate column mapping detected ({', '.join(dup_cols)}). "
            "Each Sisa field must map to a distinct CSV column."
        )

    if errors:
        return DataQualityReport(
            total_rows=len(rows),
            valid_rows=0,
            invalid_rows=len(rows),
            duplicate_rows=0,
            date_span_days=0,
            timezone_assumed="naive_tz_assumed_myt",
            unmapped_skus=[],
            pos_provider=pos_provider,
            column_mapping=parsed_mapping,
            invalid_reasons=InvalidReasons(missing_required_values=len(rows)),
            warnings=warnings,
            errors=errors,
            mapped_outlets=[],
            min_date_myt=None,
            max_date_myt=None,
            total_units_sold=0.0,
            total_revenue_myr=0.0,
            is_ready_to_complete=False,
        )

    ts_idx = header_index[parsed_mapping["timestamp"].strip()]
    outlet_idx = header_index[parsed_mapping["outlet"].strip()]
    sku_idx = header_index[parsed_mapping["sku"].strip()]
    qty_idx = header_index[parsed_mapping["units_sold"].strip()]
    price_idx = header_index[parsed_mapping["price"].strip()]

    outlet_map, item_map, known_skus = await _load_chain_lookups(db, chain_id)

    valid_rows = 0
    invalid_rows = 0
    duplicate_rows = 0
    bad_dates = 0
    bad_quantities = 0
    bad_prices = 0
    missing_values = 0
    explicit_tz_count = 0
    total_units = 0.0
    total_revenue = 0.0

    dedup_keys: set[tuple[str, str, str]] = set()
    unmapped_skus: list[str] = []
    unmapped_seen: set[str] = set()
    mapped_outlets: list[str] = []
    mapped_outlets_seen: set[str] = set()
    min_date_str: str | None = None
    max_date_str: str | None = None

    # Hourly buckets keyed by (outlet_id, item_id, hour_ts_utc) -> [units, rev, outlet_doc]
    hourly_buckets: dict[tuple[str, str, datetime], list[Any]] = {}
    affected_outlets: set[str] = set()

    for row in rows:
        raw_ts = row[ts_idx].strip()
        raw_outlet = row[outlet_idx].strip()
        raw_sku = row[sku_idx].strip()
        raw_qty = row[qty_idx].strip()
        raw_price = row[price_idx].strip()

        if not raw_ts or not raw_outlet or not raw_sku or not raw_qty or not raw_price:
            missing_values += 1
            invalid_rows += 1
            continue

        parsed_ts = parse_myt_timestamp(raw_ts)
        if parsed_ts is None:
            bad_dates += 1
            invalid_rows += 1
            continue

        qty = _parse_qty(raw_qty)
        if qty is None:
            bad_quantities += 1
            invalid_rows += 1
            continue

        price = _parse_price(raw_price)
        if price is None:
            bad_prices += 1
            invalid_rows += 1
            continue

        in_file_key = (raw_ts.lower(), raw_outlet.lower(), raw_sku.lower())
        is_in_file_dup = in_file_key in dedup_keys
        if is_in_file_dup:
            duplicate_rows += 1
        else:
            dedup_keys.add(in_file_key)

        valid_rows += 1
        if parsed_ts.has_explicit_tz:
            explicit_tz_count += 1

        if raw_outlet not in mapped_outlets_seen:
            mapped_outlets_seen.add(raw_outlet)
            mapped_outlets.append(raw_outlet)

        total_units += qty
        total_revenue += qty * price

        if raw_sku.lower() not in known_skus and raw_sku not in unmapped_seen:
            unmapped_seen.add(raw_sku)
            unmapped_skus.append(raw_sku)

        if min_date_str is None or parsed_ts.date_str < min_date_str:
            min_date_str = parsed_ts.date_str
        if max_date_str is None or parsed_ts.date_str > max_date_str:
            max_date_str = parsed_ts.date_str

        if not is_in_file_dup:
            outlet_doc = outlet_map.get(raw_outlet.lower())
            item_doc = item_map.get(raw_sku.lower())
            if outlet_doc is not None and item_doc is not None:
                oid = str(outlet_doc["outlet_id"])
                iid = str(item_doc["item_id"])
                hour_myt = parsed_ts.ts_myt.replace(minute=0, second=0, microsecond=0)
                hour_utc = hour_myt.astimezone(UTC_TZ)
                b_key = (oid, iid, hour_utc)
                affected_outlets.add(oid)
                if b_key not in hourly_buckets:
                    hourly_buckets[b_key] = [0, Decimal("0"), outlet_doc, hour_myt]
                hourly_buckets[b_key][0] += round(qty)
                hourly_buckets[b_key][1] += to_decimal(qty) * to_decimal(price)

    date_span_days = 0
    if min_date_str and max_date_str:
        d0 = datetime.fromisoformat(min_date_str).date()
        d1 = datetime.fromisoformat(max_date_str).date()
        date_span_days = (d1 - d0).days + 1

    timezone_assumed: Any = (
        "Asia/Kuala_Lumpur"
        if valid_rows > 0 and explicit_tz_count == valid_rows
        else "naive_tz_assumed_myt"
    )

    if valid_rows == 0:
        errors.append(
            "No valid POS rows passed validation. Check timestamp, quantity, and MYR price formats."
        )

    if 0 < date_span_days < 90:
        warnings.append(
            f"Uploaded span is {date_span_days} days (< 90-day recommended history). "
            "Cold-start items will lean on SeasonalNaive / global LightGBM priors."
        )
    if timezone_assumed == "naive_tz_assumed_myt" and valid_rows > 0:
        warnings.append(
            "Naive timestamps detected without explicit +08:00 offset — "
            "interpreted as Asia/Kuala_Lumpur (MYT)."
        )
    if invalid_rows > 0:
        warnings.append(
            f"{invalid_rows} row(s) rejected ({bad_dates} bad date, "
            f"{bad_quantities} invalid qty, {bad_prices} invalid MYR price, "
            f"{missing_values} blank cell)."
        )
    if unmapped_skus:
        preview = ", ".join(unmapped_skus[:3])
        warnings.append(
            f"{len(unmapped_skus)} SKU(s) are not yet linked in Menu Settings ({preview})."
        )

    is_ready = len(errors) == 0 and valid_rows > 0

    # Persist into MongoDB 7 sales time-series only when valid and non-empty
    if is_ready and hourly_buckets and min_date_str and max_date_str:
        file_sha = hashlib.sha256(raw_bytes).hexdigest()
        batch_key = f"csv_batch:{chain_id}:{file_sha}"
        now_dt = now_utc()
        batch_expires = now_dt + timedelta(days=180)
        batch_filter = {"chain_id": chain_id, "outlet_id": "__csv__", "key": batch_key}

        batch_claimed = False
        try:
            await db["ingestion_dedup"].insert_one(
                {
                    **batch_filter,
                    "status": "pending",
                    "lease_until": now_dt + timedelta(seconds=60),
                    "expires_at": batch_expires,
                }
            )
            batch_claimed = True
        except DuplicateKeyError:
            existing_batch = await db["ingestion_dedup"].find_one(batch_filter)
            if existing_batch and (
                existing_batch.get("status") == "committed"
                or (
                    existing_batch.get("lease_until") is not None
                    and existing_batch["lease_until"] > now_dt
                )
            ):
                duplicate_rows = max(duplicate_rows, valid_rows)
                warnings.append("Identical CSV batch already ingested — 0 duplicate sales written.")
            else:
                await db["ingestion_dedup"].update_one(
                    batch_filter,
                    {"$set": {"status": "pending", "lease_until": now_dt + timedelta(seconds=60)}},
                )
                batch_claimed = True

        if batch_claimed:
            min_hour_utc = min(k[2] for k in hourly_buckets)
            max_hour_utc = max(k[2] for k in hourly_buckets)
            existing_cursor = db["sales"].find(
                {
                    "meta.chain_id": chain_id,
                    "meta.outlet_id": {"$in": list(affected_outlets)},
                    # Include intra-hour POS webhook events up to end of final CSV hour
                    "ts": {"$gte": min_hour_utc, "$lt": max_hour_utc + timedelta(hours=1)},
                }
            )
            existing_docs = await existing_cursor.to_list(length=500_000)
            existing_totals: dict[tuple[str, str, datetime], list[Any]] = {}
            for doc in existing_docs:
                meta = doc.get("meta", {})
                ts_val = doc.get("ts")
                if not isinstance(ts_val, datetime):
                    continue
                ts_utc_key = (
                    ts_val.replace(tzinfo=UTC_TZ)
                    if ts_val.tzinfo is None
                    else ts_val.astimezone(UTC_TZ)
                ).replace(minute=0, second=0, microsecond=0)
                ek = (str(meta.get("outlet_id", "")), str(meta.get("item_id", "")), ts_utc_key)
                if ek not in existing_totals:
                    existing_totals[ek] = [0, Decimal("0")]
                existing_totals[ek][0] += int(doc.get("units_sold", 0))
                existing_totals[ek][1] += to_decimal(doc.get("gross_revenue_myr", 0))

            sales_to_insert: list[dict[str, Any]] = []
            for (oid, iid, hour_utc), (
                new_units,
                new_rev,
                outlet_doc,
                hour_myt,
            ) in hourly_buckets.items():
                cutoff_h = int(outlet_doc.get("business_day_cutoff_hour", 0))
                b_date = compute_business_date(hour_myt, cutoff_h).isoformat()
                prev = existing_totals.get((oid, iid, hour_utc))

                if prev is not None:
                    prev_units, prev_rev = prev
                    if new_units == prev_units:
                        duplicate_rows += 1
                        continue
                    delta_units = new_units - prev_units
                    delta_rev = new_rev - prev_rev
                    event_type = "csv_adjustment"
                    write_units = delta_units
                    write_rev = delta_rev
                else:
                    event_type = "sale"
                    write_units = new_units
                    write_rev = new_rev

                sales_to_insert.append(
                    {
                        "ts": hour_utc,
                        "meta": {"chain_id": chain_id, "outlet_id": oid, "item_id": iid},
                        "business_date": b_date,
                        "hour_myt": hour_myt.hour,
                        "units_sold": int(write_units),
                        "gross_revenue_myr": to_decimal128(write_rev, 2),
                        "event_type": event_type,
                        "source": "csv",
                        "pos_tx_id": f"csv_{file_sha[:12]}_{oid}_{iid}_{hour_utc:%Y%m%d%H}",
                        "ingested_at": now_dt,
                    }
                )

            if sales_to_insert:
                for start in range(0, len(sales_to_insert), 1000):
                    await db["sales"].insert_many(sales_to_insert[start : start + 1000])

            range_docs = [
                {
                    "chain_id": chain_id,
                    "outlet_id": oid,
                    "covered_start_date": min_date_str,
                    "covered_end_date": max_date_str,
                    "file_sha256": file_sha,
                    "expires_at": batch_expires,
                }
                for oid in sorted(affected_outlets)
            ]
            if range_docs:
                await db["ingestion_csv_ranges"].insert_many(range_docs)

            await db["ingestion_dedup"].update_one(
                batch_filter,
                {"$set": {"status": "committed"}},
            )
            await _best_effort_enqueue_recompute(arq_pool, chain_id, min_date_str)

    if duplicate_rows > 0 and not any("Identical CSV batch" in w for w in warnings):
        warnings.append(
            f"{duplicate_rows} duplicate (timestamp, outlet, SKU) row(s) detected and "
            "flagged for idempotent deduplication."
        )

    return DataQualityReport(
        total_rows=len(rows),
        valid_rows=valid_rows,
        invalid_rows=invalid_rows,
        duplicate_rows=duplicate_rows,
        date_span_days=date_span_days,
        timezone_assumed=timezone_assumed,
        unmapped_skus=unmapped_skus,
        pos_provider=pos_provider,
        column_mapping=parsed_mapping,
        invalid_reasons=InvalidReasons(
            bad_dates=bad_dates,
            bad_quantities=bad_quantities,
            bad_prices=bad_prices,
            missing_required_values=missing_values,
        ),
        warnings=warnings,
        errors=errors,
        mapped_outlets=mapped_outlets,
        min_date_myt=min_date_str,
        max_date_myt=max_date_str,
        total_units_sold=round_half_up_float(total_units, 2),
        total_revenue_myr=round_half_up_float(total_revenue, 2),
        is_ready_to_complete=is_ready,
    )


# --- Slice 1B: POS Webhook Vendor Adapters & 2-Phase Dedup ---
def _normalize_webhook_event(
    provider: str, raw: dict[str, Any]
) -> tuple[NormalizedWebhookEvent | None, str | None]:
    """Map StoreHub, FeedMe, Qashier, Loyverse, or canonical payload into normalized event."""
    outlet_ref: Any = None
    sku_ref: Any = None
    qty_raw: Any = None
    price_raw: Any = None
    ts_raw: Any = None
    pos_tx_id: Any = None
    line_seq: Any = None
    is_void = False
    ref_pos_tx_id: Any = None

    if provider == "storehub":
        outlet_ref = raw.get("storeId") or raw.get("outletCode") or raw.get("outletId")
        sku_ref = raw.get("sku") or raw.get("itemName") or raw.get("skuCode") or raw.get("itemId")
        qty_raw = raw.get("quantity") if raw.get("quantity") is not None else raw.get("qty")
        price_raw = (
            raw.get("unitPrice")
            if raw.get("unitPrice") is not None
            else raw.get("total", raw.get("price"))
        )
        ts_raw = raw.get("transactionTime") or raw.get("createdAt") or raw.get("ts")
        pos_tx_id = raw.get("receiptNumber") or raw.get("txId") or raw.get("posTxId")
        line_seq = raw.get("lineId") or raw.get("lineSeq") or "1"
        status_str = str(raw.get("status", "")).upper()
        is_void = (
            status_str in {"VOID", "REFUND"} or str(raw.get("eventType", "")).lower() == "void"
        )
        ref_pos_tx_id = raw.get("refReceiptNumber") or raw.get("refPosTxId")
    elif provider == "feedme":
        outlet_ref = raw.get("branchCode") or raw.get("outletId") or raw.get("outletCode")
        sku_ref = (
            raw.get("itemCode") or raw.get("modifierName") or raw.get("sku") or raw.get("itemId")
        )
        qty_raw = raw.get("qty") if raw.get("qty") is not None else raw.get("quantity")
        price_raw = (
            raw.get("unitPrice")
            if raw.get("unitPrice") is not None
            else raw.get("amount", raw.get("price"))
        )
        ts_raw = raw.get("orderTime") or raw.get("createdAt") or raw.get("ts")
        pos_tx_id = raw.get("orderId") or raw.get("posTxId")
        line_seq = raw.get("seq") or raw.get("lineSeq") or "1"
        is_void = bool(raw.get("isVoid", False)) or str(raw.get("eventType", "")).lower() == "void"
        ref_pos_tx_id = raw.get("refOrderId") or raw.get("refPosTxId")
    elif provider == "qashier":
        outlet_ref = raw.get("outletCode") or raw.get("outletId")
        sku_ref = raw.get("sku") or raw.get("productName") or raw.get("itemId")
        qty_raw = raw.get("quantity") if raw.get("quantity") is not None else raw.get("qty")
        price_raw = raw.get("unitPrice") if raw.get("unitPrice") is not None else raw.get("price")
        ts_raw = raw.get("soldAt") or raw.get("ts")
        pos_tx_id = raw.get("transactionId") or raw.get("posTxId")
        line_seq = raw.get("lineNo") or raw.get("lineSeq") or "1"
        is_void = (
            bool(raw.get("refunded", False)) or str(raw.get("eventType", "")).lower() == "void"
        )
        ref_pos_tx_id = raw.get("refTransactionId") or raw.get("refPosTxId")
    elif provider == "loyverse":
        outlet_ref = raw.get("store_id") or raw.get("outletCode") or raw.get("outletId")
        sku_ref = raw.get("sku") or raw.get("item_name") or raw.get("itemId")
        qty_raw = raw.get("quantity") if raw.get("quantity") is not None else raw.get("qty")
        price_raw = raw.get("price") if raw.get("price") is not None else raw.get("gross_sales")
        ts_raw = raw.get("created_at") or raw.get("receipt_date") or raw.get("ts")
        pos_tx_id = raw.get("receipt_number") or raw.get("posTxId")
        line_seq = raw.get("line_item_id") or raw.get("lineSeq") or "1"
        is_void = (
            str(raw.get("receipt_type", "")).upper() == "REFUND"
            or str(raw.get("eventType", "")).lower() == "void"
        )
        ref_pos_tx_id = raw.get("refund_for") or raw.get("refPosTxId")

    # Canonical fallback keys if adapter fields were absent
    outlet_ref = outlet_ref or raw.get("outletId") or raw.get("outletCode")
    sku_ref = sku_ref or raw.get("itemId") or raw.get("skuCode") or raw.get("sku")
    if qty_raw is None:
        qty_raw = raw.get("unitsSold") if raw.get("unitsSold") is not None else raw.get("qty")
    if price_raw is None:
        price_raw = raw.get("unitPriceMyr") or raw.get("grossRevenueMyr") or raw.get("price") or 0
    ts_raw = ts_raw or raw.get("ts") or raw.get("timestamp") or raw.get("txTime")
    pos_tx_id = pos_tx_id or raw.get("posTxId")
    line_seq = line_seq or raw.get("lineSeq") or "1"
    if str(raw.get("eventType", "")).lower() == "void":
        is_void = True
    ref_pos_tx_id = ref_pos_tx_id or raw.get("refPosTxId")

    if not outlet_ref or not sku_ref or qty_raw is None or not ts_raw:
        return (None, "Missing required outlet, sku, quantity, or timestamp")

    parsed_ts = parse_myt_timestamp(str(ts_raw))
    if parsed_ts is None:
        return (None, f"Invalid timestamp: {ts_raw}")

    try:
        qty_num = float(qty_raw)
    except (TypeError, ValueError):
        return (None, f"Invalid quantity: {qty_raw}")
    if not math.isfinite(qty_num) or qty_num == 0 or (qty_num < 0 and not is_void):
        return (None, f"Invalid quantity: {qty_raw}")

    price_dec = to_decimal(price_raw, default="-1")
    if price_dec < Decimal("0"):
        return (None, f"Invalid MYR price: {price_raw}")

    return (
        NormalizedWebhookEvent(
            outlet_ref=str(outlet_ref).strip(),
            sku_ref=str(sku_ref).strip(),
            qty=abs(round(qty_num)),
            unit_price_myr=price_dec,
            ts=parsed_ts,
            pos_tx_id=str(pos_tx_id).strip() if pos_tx_id is not None else None,
            line_seq=str(line_seq).strip(),
            event_type="void" if is_void else "sale",
            ref_pos_tx_id=str(ref_pos_tx_id).strip() if ref_pos_tx_id else None,
        ),
        None,
    )


# --- Per-Chain POS Webhook Authentication ---
async def authenticate_pos_webhook(
    db: Any,
    settings: Settings,
    raw_body: bytes,
    key_id: str | None,
    webhook_key_id_alias: str | None,
    signature_header: str | None,
    expected_chain_id: str | None = None,
) -> str:
    """Authenticate per-chain POS webhook via X-Sisa-Key-Id + HMAC-SHA256; return chain_id."""
    primary_key = key_id.strip() if key_id is not None else ""
    alias_key = webhook_key_id_alias.strip() if webhook_key_id_alias is not None else ""

    # Reject conflicting primary and transitional alias key headers
    if primary_key and alias_key and primary_key != alias_key:
        logger.warning(
            "POS webhook auth rejected",
            extra={"reason": "conflicting_key_id_headers"},
        )
        raise SisaApiError(
            status_code=401,
            code="INVALID_WEBHOOK_SIGNATURE",
            detail="Conflicting webhook key ID headers",
        )

    effective_key = primary_key or alias_key
    if not effective_key:
        logger.warning(
            "POS webhook auth rejected",
            extra={"reason": "missing_key_id"},
        )
        raise SisaApiError(
            status_code=401,
            code="INVALID_WEBHOOK_SIGNATURE",
            detail="Missing X-Sisa-Key-Id header",
        )

    try:
        safe_key_id = validate_safe_identifier(effective_key, "keyId")
    except InvalidCallerContextError as exc:
        logger.warning(
            "POS webhook auth rejected",
            extra={"reason": "invalid_key_id_format"},
        )
        raise SisaApiError(
            status_code=401,
            code="INVALID_WEBHOOK_SIGNATURE",
            detail="Invalid webhook key ID",
        ) from exc

    if not signature_header or not signature_header.strip():
        logger.warning(
            "POS webhook auth rejected",
            extra={"reason": "missing_signature"},
        )
        raise SisaApiError(
            status_code=401,
            code="INVALID_WEBHOOK_SIGNATURE",
            detail="Missing X-Sisa-Signature header",
        )

    # Query without projection argument for _InMemoryCollection parity
    cred_doc = await db["webhook_credentials"].find_one({"key_id": safe_key_id, "is_active": True})
    if cred_doc is None:
        logger.warning(
            "POS webhook auth rejected",
            extra={"reason": "unknown_or_inactive_key"},
        )
        raise SisaApiError(
            status_code=401,
            code="INVALID_WEBHOOK_SIGNATURE",
            detail="Invalid webhook credentials",
        )

    verified_chain_id = str(cred_doc["chain_id"])
    try:
        secret = decrypt_webhook_secret(
            str(cred_doc.get("secret_ciphertext") or ""),
            settings.webhook_master_key,
        )
    except ValueError as exc:
        logger.warning(
            "POS webhook auth rejected",
            extra={"chain_id": verified_chain_id, "reason": "secret_decrypt_failed"},
        )
        raise SisaApiError(
            status_code=401,
            code="INVALID_WEBHOOK_SIGNATURE",
            detail="Invalid webhook credentials",
        ) from exc

    if not verify_hmac_signature(secret, raw_body, signature_header):
        logger.warning(
            "POS webhook auth rejected",
            extra={"chain_id": verified_chain_id, "reason": "hmac_mismatch"},
        )
        # Unify 401 detail across credential/HMAC/chain failures to prevent key_id oracle
        raise SisaApiError(
            status_code=401,
            code="INVALID_WEBHOOK_SIGNATURE",
            detail="Invalid webhook credentials",
        )

    # On /{chainId}, path chainId must match server-verified credential chain_id
    if expected_chain_id is not None and expected_chain_id.strip() != verified_chain_id:
        logger.warning(
            "POS webhook auth rejected",
            extra={"chain_id": verified_chain_id, "reason": "path_chain_mismatch"},
        )
        raise SisaApiError(
            status_code=401,
            code="INVALID_WEBHOOK_SIGNATURE",
            detail="Invalid webhook credentials",
        )

    return verified_chain_id


async def ingest_pos_webhook(
    db: Any,
    chain_id: str,
    payload: PosWebhookBatchRequest,
    arq_pool: Any = None,
) -> PosWebhookResponse:
    """Normalize POS events, apply 2-phase 30-day dedup leases, and insert sales time-series."""
    safe_chain_id = validate_safe_identifier(chain_id, "chainId")
    raw_events = payload.events or payload.lines or payload.receipts or []
    if len(raw_events) > MAX_WEBHOOK_EVENTS:
        raise UnprocessableError(
            detail=f"Webhook batch exceeds maximum of {MAX_WEBHOOK_EVENTS} events",
            code="BATCH_TOO_LARGE",
        )

    outlet_map, item_map, _ = await _load_chain_lookups(db, safe_chain_id)
    now_dt = now_utc()
    dedup_expires = now_dt + timedelta(days=30)

    accepted = 0
    deduplicated = 0
    rejected = 0
    errors: list[PosWebhookError] = []
    min_written_bdate: str | None = None

    for idx, raw_ev in enumerate(raw_events):
        norm, err_msg = _normalize_webhook_event(payload.provider, raw_ev)
        if norm is None:
            rejected += 1
            errors.append(PosWebhookError(index=idx, reason=err_msg or "Invalid event"))
            continue

        outlet_doc = outlet_map.get(norm.outlet_ref.lower())
        item_doc = item_map.get(norm.sku_ref.lower())
        if outlet_doc is None:
            rejected += 1
            errors.append(
                PosWebhookError(
                    index=idx,
                    reason=f"Unknown outlet '{norm.outlet_ref}' for chain {safe_chain_id}",
                    pos_tx_id=norm.pos_tx_id,
                )
            )
            continue
        if item_doc is None:
            rejected += 1
            errors.append(
                PosWebhookError(
                    index=idx,
                    reason=f"Unknown SKU '{norm.sku_ref}' for chain {safe_chain_id}",
                    pos_tx_id=norm.pos_tx_id,
                )
            )
            continue

        oid = str(outlet_doc["outlet_id"])
        iid = str(item_doc["item_id"])
        if norm.pos_tx_id:
            dedup_key = f"{safe_chain_id}:{oid}:{norm.pos_tx_id}:{norm.line_seq}"
        else:
            raw_sig = (
                f"{safe_chain_id}|{oid}|{norm.ts.ts_utc.isoformat()}|{iid}|"
                f"{norm.qty}|{norm.event_type}"
            )
            dedup_key = hashlib.sha256(raw_sig.encode("utf-8")).hexdigest()

        dedup_filter = {"chain_id": safe_chain_id, "outlet_id": oid, "key": dedup_key}
        claimed = False
        already_in_sales = False
        try:
            await db["ingestion_dedup"].insert_one(
                {
                    **dedup_filter,
                    "status": "pending",
                    "lease_until": now_dt + timedelta(seconds=60),
                    "expires_at": dedup_expires,
                }
            )
            claimed = True
        except DuplicateKeyError:
            existing = await db["ingestion_dedup"].find_one(dedup_filter)
            lease_until = existing.get("lease_until") if existing else None
            if existing and (
                existing.get("status") == "committed"
                or (isinstance(lease_until, datetime) and lease_until > now_dt)
            ):
                deduplicated += 1
                continue
            # Expired pending lease: verify sales before re-inserting
            if norm.pos_tx_id:
                hit = await db["sales"].find_one(
                    {
                        "meta.chain_id": safe_chain_id,
                        "meta.outlet_id": oid,
                        "meta.item_id": iid,
                        "pos_tx_id": norm.pos_tx_id,
                    }
                )
                already_in_sales = hit is not None
            await db["ingestion_dedup"].update_one(
                dedup_filter,
                {"$set": {"status": "pending", "lease_until": now_dt + timedelta(seconds=60)}},
            )
            claimed = True

        if not claimed:
            continue

        if already_in_sales:
            await db["ingestion_dedup"].update_one(dedup_filter, {"$set": {"status": "committed"}})
            deduplicated += 1
            continue

        cutoff_h = int(outlet_doc.get("business_day_cutoff_hour", 0))
        b_date = compute_business_date(norm.ts.ts_myt, cutoff_h).isoformat()
        sign = -1 if norm.event_type == "void" else 1
        signed_units = sign * norm.qty
        signed_rev = Decimal(sign) * Decimal(norm.qty) * norm.unit_price_myr

        sale_doc: dict[str, Any] = {
            "ts": norm.ts.ts_utc,
            "meta": {"chain_id": safe_chain_id, "outlet_id": oid, "item_id": iid},
            "business_date": b_date,
            "hour_myt": norm.ts.ts_myt.hour,
            "units_sold": int(signed_units),
            "gross_revenue_myr": to_decimal128(signed_rev, 2),
            "event_type": norm.event_type,
            "source": "pos_webhook",
            "pos_tx_id": norm.pos_tx_id or dedup_key[:24],
            "ingested_at": now_dt,
        }
        if norm.ref_pos_tx_id:
            sale_doc["ref_pos_tx_id"] = norm.ref_pos_tx_id

        await db["sales"].insert_one(sale_doc)
        await db["ingestion_dedup"].update_one(dedup_filter, {"$set": {"status": "committed"}})
        accepted += 1
        if min_written_bdate is None or b_date < min_written_bdate:
            min_written_bdate = b_date

    if accepted > 0 and min_written_bdate:
        await _best_effort_enqueue_recompute(arq_pool, safe_chain_id, min_written_bdate)

    return PosWebhookResponse(
        accepted_count=accepted,
        deduplicated_count=deduplicated,
        rejected_count=rejected,
        errors=errors,
    )
