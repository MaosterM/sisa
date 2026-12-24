"""Slice 4 waste logging, cursor pagination, and dynamic savings summary services."""

from __future__ import annotations

import contextlib
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from app.core.context import CallerContext, require_outlet_access, validate_safe_identifier
from app.core.errors import ConflictError, NotFoundError, UnprocessableError
from app.core.time import ensure_utc, now_utc, to_myt_iso, today_myt_date, validate_iso_date_str
from app.db.mongo import round_half_up_float, to_decimal, to_decimal128
from app.db.redis import (
    invalidate_waste_summary_cache,
    jittered_ttl,
    waste_sum_key,
    waste_sum_scope,
)
from app.schemas.common import PageInfo, PaginatedResponse, WasteReason
from app.schemas.waste import (
    WasteDaySummary,
    WasteLogCreateRequest,
    WasteLogEntry,
    WasteReasonSummary,
    WasteSummaryResponse,
)
from app.services.forecast_helpers import (
    decode_cursor,
    encode_cursor,
    resolve_item_for_outlet,
)

# --- Waste Reason Labels ---
WASTE_REASON_LABELS: dict[WasteReason, str] = {
    "end_of_day_unsold": "End-of-day unsold",
    "burnt_spoiled": "Burnt / spoiled",
    "over_prepped": "Over-prepped",
    "quality_reject": "Quality reject",
    "other": "Other",
}


# --- Document Mapping Helper ---
def _doc_to_waste_entry(
    doc: dict[str, Any], items_by_id: dict[str, dict[str, Any]]
) -> WasteLogEntry:
    """Convert MongoDB waste_logs document into camelCase WasteLogEntry."""
    iid = str(doc["item_id"])
    oid = str(doc["outlet_id"])
    item_doc = items_by_id.get(iid)
    resolved = resolve_item_for_outlet(item_doc, oid) if item_doc else None

    return WasteLogEntry(
        waste_log_id=str(doc["waste_log_id"]),
        outlet_id=oid,
        item_id=iid,
        item_name=doc.get("item_name") or (resolved["name"] if resolved else None),
        station=doc.get("station") or (resolved["station"] if resolved else None),
        business_date=str(doc["business_date"]),
        kg=round_half_up_float(doc.get("kg", 0.0), 3),
        qty_units=int(doc["qty_units"]),
        unit_cost_myr_snapshot=(
            round_half_up_float(doc["unit_cost_myr_snapshot"], 2)
            if doc.get("unit_cost_myr_snapshot") is not None
            else None
        ),
        myr_loss=round_half_up_float(doc.get("myr_loss", 0.0), 2),
        reason=doc["reason"],
        notes=doc.get("notes"),
        logged_at=to_myt_iso(doc.get("logged_at")) or "",
        idempotency_key=doc.get("idempotency_key"),
    )


# --- Idempotency Scoping Helper ---
def _assert_existing_waste_idempotency_access(
    caller: CallerContext,
    existing: dict[str, Any],
    safe_outlet_id: str,
) -> None:
    """Enforce supervisor outlet scope (403) before cross-outlet idempotency conflict (409)."""
    existing_outlet_id = str(existing.get("outlet_id") or "")
    # Check existing record's outlet first so unassigned supervisors always get 403, never 201/409
    require_outlet_access(caller, existing_outlet_id)
    if existing_outlet_id != safe_outlet_id:
        raise ConflictError(
            detail="Idempotency key already used for a different outlet",
            code="IDEMPOTENCY_KEY_CONFLICT",
        )


# --- Public Slice 4 Waste Services ---
async def create_waste_log(
    db: Any,
    rds: Any,
    caller: CallerContext,
    payload: WasteLogCreateRequest,
) -> WasteLogEntry:
    """Create a waste log entry with server-side MYR loss, idempotency, and cache busting."""
    safe_outlet_id = validate_safe_identifier(payload.outlet_id, "outletId")
    safe_item_id = validate_safe_identifier(payload.item_id, "itemId")

    # Verify outlet belongs to caller.chain_id (404) BEFORE checking supervisor outlet scope (403)
    outlet_doc = await db["outlets"].find_one(
        {"chain_id": caller.chain_id, "outlet_id": safe_outlet_id}
    )
    if outlet_doc is None:
        raise NotFoundError(
            detail=f"Outlet '{safe_outlet_id}' not found for chain",
            code="OUTLET_NOT_FOUND",
        )
    require_outlet_access(caller, safe_outlet_id)

    item_doc = await db["items"].find_one({"chain_id": caller.chain_id, "item_id": safe_item_id})
    if item_doc is None:
        raise NotFoundError(
            detail=f"Item '{safe_item_id}' not found for chain",
            code="ITEM_NOT_FOUND",
        )

    # Validate businessDate strictly after chain 404 and supervisor outlet 403 checks
    b_date = (
        validate_iso_date_str(payload.business_date, "businessDate")
        if payload.business_date is not None
        else today_myt_date().isoformat()
    )

    idem_key = payload.idempotency_key.strip() if payload.idempotency_key else None
    if idem_key:
        existing = await db["waste_logs"].find_one(
            {"chain_id": caller.chain_id, "idempotency_key": idem_key}
        )
        if existing is not None:
            _assert_existing_waste_idempotency_access(caller, existing, safe_outlet_id)
            return _doc_to_waste_entry(existing, {safe_item_id: item_doc})

    resolved = resolve_item_for_outlet(item_doc, safe_outlet_id)
    unit_cost_dec = to_decimal(resolved["waste_cost_co_myr"]).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    myr_loss_dec = (Decimal(payload.qty_units) * unit_cost_dec).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    computed_kg = (
        round_half_up_float(payload.kg, 3)
        if payload.kg is not None
        else round_half_up_float(payload.qty_units * resolved["unit_weight_kg"], 3)
    )

    now_dt = now_utc()
    waste_log_id = f"wst_{uuid4().hex[:10].upper()}"

    doc: dict[str, Any] = {
        "waste_log_id": waste_log_id,
        "chain_id": caller.chain_id,
        "outlet_id": safe_outlet_id,
        "item_id": safe_item_id,
        "station": resolved["station"],
        "business_date": b_date,
        "logged_at": now_dt,
        "logged_by_user_id": caller.user_id,
        "qty_units": int(payload.qty_units),
        "kg": computed_kg,
        "unit_cost_myr_snapshot": to_decimal128(unit_cost_dec, 2),
        "myr_loss": to_decimal128(myr_loss_dec, 2),
        "reason": payload.reason,
        "notes": payload.notes,
        "is_deleted": False,
    }
    # Omit idempotency_key when absent to respect partialFilterExpression ($type: "string")
    if idem_key:
        doc["idempotency_key"] = idem_key

    try:
        await db["waste_logs"].insert_one(doc)
    except DuplicateKeyError:
        if idem_key:
            existing = await db["waste_logs"].find_one(
                {"chain_id": caller.chain_id, "idempotency_key": idem_key}
            )
            if existing is not None:
                _assert_existing_waste_idempotency_access(caller, existing, safe_outlet_id)
                return _doc_to_waste_entry(existing, {safe_item_id: item_doc})
        raise

    await invalidate_waste_summary_cache(rds, caller.chain_id)
    return _doc_to_waste_entry(doc, {safe_item_id: item_doc})


async def list_waste_logs(
    db: Any,
    caller: CallerContext,
    outlet_id: str | None = None,
    cursor: str | None = None,
    limit: int = 100,
) -> PaginatedResponse[WasteLogEntry]:
    """List chain- and supervisor-scoped waste logs sorted newest-first with cursor pagination."""
    chain_id = caller.chain_id
    query: dict[str, Any] = {"chain_id": chain_id, "is_deleted": {"$ne": True}}
    if outlet_id is not None and outlet_id != "ALL":
        safe_outlet_id = validate_safe_identifier(outlet_id, "outletId")
        # Verify outlet belongs to caller.chain_id (404) BEFORE supervisor outlet check (403)
        outlet_doc = await db["outlets"].find_one(
            {"chain_id": chain_id, "outlet_id": safe_outlet_id}
        )
        if outlet_doc is None:
            raise NotFoundError(
                detail=f"Outlet '{safe_outlet_id}' not found for chain",
                code="OUTLET_NOT_FOUND",
            )
        require_outlet_access(caller, safe_outlet_id)
        query["outlet_id"] = safe_outlet_id
    elif caller.role == "supervisor":
        if not caller.outlet_ids:
            return PaginatedResponse(
                items=[],
                page_info=PageInfo(next_cursor=None, has_more=False, limit=limit),
            )
        query["outlet_id"] = {"$in": list(caller.outlet_ids)}

    docs = (
        await db["waste_logs"]
        .find(query)
        .sort([("business_date", -1), ("logged_at", -1), ("waste_log_id", -1)])
        .to_list(length=5000)
    )

    def _cursor_key(doc: dict[str, Any]) -> tuple[str, str, str]:
        logged_raw = doc.get("logged_at")
        if isinstance(logged_raw, datetime):
            logged_iso = ensure_utc(logged_raw).isoformat(timespec="microseconds")
        elif isinstance(logged_raw, str) and logged_raw.strip():
            logged_iso = ensure_utc(
                datetime.fromisoformat(logged_raw.strip().replace("Z", "+00:00"))
            ).isoformat(timespec="microseconds")
        else:
            logged_iso = ""
        return (str(doc.get("business_date", "")), logged_iso, str(doc.get("waste_log_id", "")))

    decoded = decode_cursor(cursor)
    if decoded is not None:
        # Guard lastKey shape and element types to prevent 500 ValueError/TypeError on unpack
        last_key = decoded.get("lastKey")
        if (
            not isinstance(last_key, (list, tuple))
            or len(last_key) != 3
            or not all(isinstance(part, str) for part in last_key)
        ):
            raise UnprocessableError(detail="Invalid pagination cursor", code="INVALID_CURSOR")
        last_bdate, last_logged, last_id = last_key
        docs = [d for d in docs if _cursor_key(d) < (last_bdate, last_logged, last_id)]

    page_docs = docs[:limit]
    has_more = len(docs) > limit
    next_cursor: str | None = None
    if has_more and page_docs:
        next_cursor = encode_cursor({"lastKey": list(_cursor_key(page_docs[-1]))})

    items_docs = await db["items"].find({"chain_id": chain_id}).to_list(length=1000)
    items_by_id = {str(it["item_id"]): it for it in items_docs}
    page_items = [_doc_to_waste_entry(d, items_by_id) for d in page_docs]

    return PaginatedResponse(
        items=page_items,
        page_info=PageInfo(next_cursor=next_cursor, has_more=has_more, limit=limit),
    )


async def get_waste_summary(
    db: Any,
    rds: Any,
    caller: CallerContext,
    outlet_id: str | None = None,
    days: int = 7,
) -> WasteSummaryResponse:
    """Compute windowed waste totals and Newsvendor savings metrics dynamically from MongoDB."""
    chain_id = caller.chain_id
    normalized_outlet = (
        None
        if (outlet_id is None or outlet_id == "ALL")
        else validate_safe_identifier(outlet_id, "outletId")
    )
    if normalized_outlet is not None:
        # Check chain_id existence (404) BEFORE supervisor outlet scope (403)
        outlet_doc = await db["outlets"].find_one(
            {"chain_id": chain_id, "outlet_id": normalized_outlet}
        )
        if outlet_doc is None:
            raise NotFoundError(
                detail=f"Outlet '{normalized_outlet}' not found for chain",
                code="OUTLET_NOT_FOUND",
            )
        require_outlet_access(caller, normalized_outlet)

    end_d = today_myt_date()
    start_d = end_d - timedelta(days=days - 1)
    start_str = start_d.isoformat()
    end_str = end_d.isoformat()

    cache_scope = waste_sum_scope(normalized_outlet, caller.role, caller.outlet_ids)
    c_key = waste_sum_key(
        chain_id,
        cache_scope,
        f"d{days}:{end_str}",
    )
    if rds is not None:
        with contextlib.suppress(Exception):
            cached = await rds.get(c_key)
            if cached:
                return WasteSummaryResponse.model_validate_json(cached)

    waste_filter: dict[str, Any] = {
        "chain_id": chain_id,
        "is_deleted": {"$ne": True},
        "business_date": {"$gte": start_str, "$lte": end_str},
    }
    if normalized_outlet is not None:
        waste_filter["outlet_id"] = normalized_outlet
    elif caller.role == "supervisor":
        waste_filter["outlet_id"] = {"$in": list(caller.outlet_ids)}

    waste_docs = await db["waste_logs"].find(waste_filter).to_list(length=5000)

    total_kg = Decimal("0")
    total_myr = Decimal("0")
    by_reason_map: dict[WasteReason, list[Any]] = {}
    by_day_map: dict[str, list[Any]] = {}

    for doc in waste_docs:
        kg_dec = to_decimal(doc.get("kg", 0))
        loss_dec = to_decimal(doc.get("myr_loss", 0))
        reason: WasteReason = doc.get("reason", "other")
        b_date = str(doc["business_date"])

        total_kg += kg_dec
        total_myr += loss_dec

        if reason not in by_reason_map:
            by_reason_map[reason] = [Decimal("0"), Decimal("0"), 0]
        by_reason_map[reason][0] += kg_dec
        by_reason_map[reason][1] += loss_dec
        by_reason_map[reason][2] += 1

        if b_date not in by_day_map:
            by_day_map[b_date] = [Decimal("0"), Decimal("0"), 0]
        by_day_map[b_date][0] += kg_dec
        by_day_map[b_date][1] += loss_dec
        by_day_map[b_date][2] += 1

    by_reason = [
        WasteReasonSummary(
            reason=r,
            label=WASTE_REASON_LABELS.get(r, str(r)),
            kg=round_half_up_float(vals[0], 3),
            myr_loss=round_half_up_float(vals[1], 2),
            entry_count=int(vals[2]),
        )
        for r, vals in sorted(by_reason_map.items(), key=lambda kv: float(kv[1][1]), reverse=True)
    ]
    top_reason = by_reason[0].reason if by_reason else None

    by_day: list[WasteDaySummary] = []
    for offset in range(days):
        day_str = (start_d + timedelta(days=offset)).isoformat()
        vals = by_day_map.get(day_str)
        if vals is not None:
            by_day.append(
                WasteDaySummary(
                    business_date=day_str,
                    kg=round_half_up_float(vals[0], 3),
                    myr_loss=round_half_up_float(vals[1], 2),
                    entry_count=int(vals[2]),
                )
            )
        else:
            by_day.append(
                WasteDaySummary(
                    business_date=day_str,
                    kg=0.0,
                    myr_loss=0.0,
                    entry_count=0,
                )
            )

    # Compute avoided stockouts & margin savings dynamically from forecasts + prep_tasks + items
    items_docs = await db["items"].find({"chain_id": chain_id}).to_list(length=1000)
    items_by_id = {str(it["item_id"]): it for it in items_docs}

    fc_filter: dict[str, Any] = {
        "chain_id": chain_id,
        "target_date": {"$gte": start_str, "$lte": end_str},
        "is_active": True,
    }
    task_filter: dict[str, Any] = {
        "chain_id": chain_id,
        "business_date": {"$gte": start_str, "$lte": end_str},
        "status": "completed",
    }
    if normalized_outlet is not None:
        fc_filter["outlet_id"] = normalized_outlet
        task_filter["outlet_id"] = normalized_outlet
    elif caller.role == "supervisor":
        outlet_in = {"$in": list(caller.outlet_ids)}
        fc_filter["outlet_id"] = outlet_in
        task_filter["outlet_id"] = outlet_in

    fc_docs = await db["forecasts"].find(fc_filter).to_list(length=5000)
    completed_tasks = await db["prep_tasks"].find(task_filter).to_list(length=5000)
    completed_by_key = {
        (str(t["outlet_id"]), str(t["item_id"]), str(t["business_date"]), int(t["hour"])): t
        for t in completed_tasks
    }

    avoided_stockouts = 0
    estimated_savings = Decimal("0")
    for fc_doc in fc_docs:
        oid = str(fc_doc["outlet_id"])
        iid = str(fc_doc["item_id"])
        tdate = str(fc_doc["target_date"])
        item_doc = items_by_id.get(iid)
        if item_doc is None:
            continue
        resolved = resolve_item_for_outlet(item_doc, oid)
        cu_dec = to_decimal(resolved["margin_cu_myr"])
        if cu_dec <= Decimal("0"):
            continue

        for h_entry in fc_doc.get("hours", []):
            hh = int(h_entry["hour"])
            p50 = float(h_entry.get("p50", 0.0))
            rec_qty = int(h_entry.get("recommended_prep_qty", 0))
            uplift = max(0, rec_qty - round(p50))
            if uplift <= 0:
                continue
            task_match = completed_by_key.get((oid, iid, tdate, hh))
            if task_match is not None and int(task_match.get("actual_prepped_qty") or 0) >= rec_qty:
                avoided_stockouts += 1
                estimated_savings += Decimal(uplift) * cu_dec
            elif date.fromisoformat(tdate) < end_d:
                # Historical days with active Newsvendor buffer contribute expected margin uplift
                avoided_stockouts += 1
                estimated_savings += (Decimal(uplift) * cu_dec * Decimal("0.35")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

    summary = WasteSummaryResponse(
        outlet_id=normalized_outlet,
        days=days,
        start_date=start_str,
        end_date=end_str,
        total_kg=round_half_up_float(total_kg, 3),
        total_myr_loss=round_half_up_float(total_myr, 2),
        estimated_savings_myr=round_half_up_float(estimated_savings, 2),
        avoided_stockout_count=avoided_stockouts,
        entry_count=len(waste_docs),
        top_reason=top_reason,
        by_reason=by_reason,
        by_day=by_day,
    )

    if rds is not None:
        with contextlib.suppress(Exception):
            await rds.set(
                c_key,
                summary.model_dump_json(by_alias=True),
                ex=jittered_ttl(300, 30),
            )

    return summary
