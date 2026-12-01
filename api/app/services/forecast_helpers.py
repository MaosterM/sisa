"""Shared Newsvendor economics, 3-tier forecast fallback, and cursor helpers."""

from __future__ import annotations

import base64
import json
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.core.errors import UnprocessableError
from app.core.time import MYT_TZ, to_myt_iso
from app.db.mongo import round_half_up_float, to_decimal
from app.schemas.common import FreshnessBanner, FreshnessMeta, FreshnessStatus

# --- Operational Constants ---
PREP_WAVE_HOURS: tuple[int, ...] = (6, 8, 12, 15)


# --- Newsvendor Decimal ROUND_HALF_UP Economics ---
def compute_newsvendor_decimal(
    selling_price_myr: Any,
    unit_cost_myr: Any,
    disposal_cost_myr: Any = 0,
    salvage_value_myr: Any = 0,
) -> tuple[Decimal, Decimal, float]:
    """Compute Cu, Co (min RM 0.01), and CR clamped to [0.01, 0.99] using ROUND_HALF_UP."""
    sp = to_decimal(selling_price_myr)
    uc = to_decimal(unit_cost_myr)
    disp = to_decimal(disposal_cost_myr)
    salv = to_decimal(salvage_value_myr)

    cu = (sp - uc).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    co_raw = (uc + disp - salv).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    co = max(Decimal("0.01"), co_raw)

    if cu <= Decimal("0"):
        return (cu, co, 0.5)

    cr_raw = cu / (cu + co)
    cr_clamped = min(Decimal("0.99"), max(Decimal("0.01"), cr_raw))
    cr_rounded = float(cr_clamped.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
    return (cu, co, cr_rounded)


def resolve_item_for_outlet(item_doc: dict[str, Any], outlet_id: str) -> dict[str, Any]:
    """Apply outlet_overrides onto an item document and compute resolved economics."""
    overrides_map = item_doc.get("outlet_overrides") or {}
    override = overrides_map.get(outlet_id) or {}

    selling_price = override.get("selling_price_myr", item_doc.get("selling_price_myr", 0))
    unit_cost = override.get("unit_cost_myr", item_doc.get("unit_cost_myr", 0))
    disposal_cost = override.get("disposal_cost_myr", item_doc.get("disposal_cost_myr", 0))
    salvage_value = override.get("salvage_value_myr", item_doc.get("salvage_value_myr", 0))

    cu, co, cr = compute_newsvendor_decimal(
        selling_price_myr=selling_price,
        unit_cost_myr=unit_cost,
        disposal_cost_myr=disposal_cost,
        salvage_value_myr=salvage_value,
    )

    return {
        "item_id": str(item_doc["item_id"]),
        "sku_code": str(item_doc["sku_code"]),
        "name": str(item_doc["name"]),
        "station": str(item_doc["station"]),
        "unit": str(item_doc["unit"]),
        "unit_weight_kg": round_half_up_float(item_doc.get("unit_weight_kg", 0.1), 3),
        "batch_size": int(override.get("batch_size", item_doc.get("batch_size", 1))),
        "shelf_life_hours": int(item_doc.get("shelf_life_hours", 4)),
        "selling_price_myr": round_half_up_float(selling_price, 2),
        "unit_cost_myr": round_half_up_float(unit_cost, 2),
        "disposal_cost_myr": round_half_up_float(disposal_cost, 2),
        "salvage_value_myr": round_half_up_float(salvage_value, 2),
        "margin_cu_myr": float(cu),
        "waste_cost_co_myr": float(co),
        "critical_ratio": cr,
        "is_active": bool(override.get("is_active", item_doc.get("is_active", True))),
    }


# --- Freshness Metadata Builder ---
def build_freshness_meta(
    status: FreshnessStatus,
    source_run_date: str,
    generated_at: datetime | str | None,
) -> FreshnessMeta:
    """Construct FreshnessMeta and warning banners for fallback forecast tiers."""
    generated_myt = to_myt_iso(generated_at) or datetime.now(MYT_TZ).isoformat(timespec="seconds")
    banner: FreshnessBanner | None = None
    if status == "FALLBACK_PRIOR_HORIZON":
        banner = FreshnessBanner(
            severity="warning",
            title="Using prior-day forecast horizon",
            message=(
                "Today's forecast run is not yet available; serving predictions "
                f"from run {source_run_date}."
            ),
        )
    elif status == "FALLBACK_SHIFTED_DAY":
        banner = FreshnessBanner(
            severity="warning",
            title="Using shifted prior-day forecast",
            message=(
                "No direct forecast exists for the requested date; displaying "
                f"shifted curve from {source_run_date}."
            ),
        )

    return FreshnessMeta(
        status=status,
        source_run_date=source_run_date,
        generated_at_myt=generated_myt,
        banner=banner,
    )


# --- 3-Tier Forecast Lookup ---
async def fetch_forecasts_with_3tier_fallback(
    db: Any,
    chain_id: str,
    outlet_id: str,
    target_dates: list[str],
    *,
    item_id: str | None = None,
) -> tuple[dict[tuple[str, str], dict[str, Any]], FreshnessStatus, str, datetime | None]:
    """Resolve forecast docs via Tier 0 (READY) -> Tier 1 (PRIOR_HORIZON) -> Tier 2 (SHIFTED)."""
    start_date = target_dates[0]
    base_filter: dict[str, Any] = {
        "chain_id": chain_id,
        "outlet_id": outlet_id,
        "target_date": {"$in": target_dates},
    }
    if item_id is not None:
        base_filter["item_id"] = item_id

    # Tier 0: Exact run_date == start_date and is_active == True
    tier0_docs = (
        await db["forecasts"]
        .find({**base_filter, "run_date": start_date, "is_active": True})
        .to_list(length=5000)
    )
    if tier0_docs:
        by_key = {(str(d["item_id"]), str(d["target_date"])): d for d in tier0_docs}
        latest_gen = max(
            (d.get("generated_at") for d in tier0_docs if d.get("generated_at")), default=None
        )
        return (by_key, "READY", start_date, latest_gen)

    # Tier 1: Prior horizon (run_date < start_date covering requested target_dates)
    tier1_docs = (
        await db["forecasts"]
        .find({**base_filter, "run_date": {"$lt": start_date}})
        .sort([("run_date", -1)])
        .to_list(length=5000)
    )
    if tier1_docs:
        by_key_t1: dict[tuple[str, str], dict[str, Any]] = {}
        latest_run = ""
        latest_gen_t1: datetime | None = None
        for doc in tier1_docs:
            key = (str(doc["item_id"]), str(doc["target_date"]))
            if key not in by_key_t1:
                by_key_t1[key] = doc
                run_d = str(doc.get("run_date", ""))
                if run_d > latest_run:
                    latest_run = run_d
                gen = doc.get("generated_at")
                if isinstance(gen, datetime) and (latest_gen_t1 is None or gen > latest_gen_t1):
                    latest_gen_t1 = gen
        return (by_key_t1, "FALLBACK_PRIOR_HORIZON", latest_run or start_date, latest_gen_t1)

    # Tier 2: Most recent target_date < start_date shifted forward day-by-day
    tier2_filter: dict[str, Any] = {
        "chain_id": chain_id,
        "outlet_id": outlet_id,
        "target_date": {"$lt": start_date},
    }
    if item_id is not None:
        tier2_filter["item_id"] = item_id

    latest_doc = await db["forecasts"].find_one(
        tier2_filter,
        sort=[("target_date", -1), ("run_date", -1)],
    )
    if latest_doc is None:
        return ({}, "READY", start_date, None)

    anchor_target = str(latest_doc["target_date"])
    anchor_docs = (
        await db["forecasts"]
        .find({**tier2_filter, "target_date": anchor_target})
        .sort([("run_date", -1)])
        .to_list(length=500)
    )
    dedup_anchor: dict[str, dict[str, Any]] = {}
    for doc in anchor_docs:
        iid = str(doc["item_id"])
        if iid not in dedup_anchor:
            dedup_anchor[iid] = doc

    by_key_t2: dict[tuple[str, str], dict[str, Any]] = {}
    latest_gen_t2: datetime | None = None
    source_run = str(latest_doc.get("run_date", anchor_target))
    for iid, src_doc in dedup_anchor.items():
        gen = src_doc.get("generated_at")
        if isinstance(gen, datetime) and (latest_gen_t2 is None or gen > latest_gen_t2):
            latest_gen_t2 = gen
        for tdate in target_dates:
            shifted_hours = [
                {**h, "ts_myt": f"{tdate}T{int(h['hour']):02d}:00:00+08:00", "actual": None}
                for h in src_doc.get("hours", [])
            ]
            by_key_t2[(iid, tdate)] = {
                **src_doc,
                "target_date": tdate,
                "hours": shifted_hours,
            }
    return (by_key_t2, "FALLBACK_SHIFTED_DAY", source_run, latest_gen_t2)


def date_range_strs(start_date_str: str, days: int) -> list[str]:
    """Generate consecutive YYYY-MM-DD strings starting from start_date_str."""
    start_d = date.fromisoformat(start_date_str)
    return [(start_d + timedelta(days=offset)).isoformat() for offset in range(days)]


# --- Opaque Cursor Pagination Helpers ---
def encode_cursor(payload: dict[str, Any]) -> str:
    """Encode pagination state dict into a URL-safe base64 token."""
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> dict[str, Any] | None:
    """Decode URL-safe base64 cursor token, raising 422 on malformed values."""
    if not cursor:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        obj = json.loads(decoded)
        if not isinstance(obj, dict):
            raise ValueError("Cursor must decode to JSON object")
        return obj
    except Exception as exc:
        raise UnprocessableError(detail="Invalid pagination cursor", code="INVALID_CURSOR") from exc
