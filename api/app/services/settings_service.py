"""Slice 4 outlets, menu items, Newsvendor recomputation, and forecast re-projection."""

from __future__ import annotations

import contextlib
import json
import re
from typing import Any
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from app.core.context import validate_safe_identifier
from app.core.errors import ConflictError, NotFoundError, UnprocessableError
from app.core.time import now_utc, to_myt_iso, today_myt_str
from app.db.mongo import round_half_up_float, to_decimal128
from app.db.redis import bump_fc_ver, items_cache_key, jittered_ttl, settings_ver_key
from app.schemas.common import PageInfo, PaginatedResponse
from app.schemas.settings import (
    MenuItem,
    MenuItemCreateRequest,
    MenuItemPatchRequest,
    OperatingHours,
    Outlet,
    OutletCreateRequest,
    OutletItemOverride,
    OutletLocation,
    OutletPatchRequest,
)
from app.services.forecast_helpers import (
    compute_newsvendor_decimal,
    decode_cursor,
    encode_cursor,
    resolve_item_for_outlet,
)
from sisa_ml.newsvendor import compute_freshness_wave_prep_qty

# --- Slug Helper ---
_SLUG_RE = re.compile(r"[^a-z0-9]+")


# --- Document Mappers ---
def _doc_to_outlet(doc: dict[str, Any]) -> Outlet:
    """Convert MongoDB outlets document into camelCase Outlet schema."""
    oh = doc.get("operating_hours") or {"open_hour": 7, "close_hour": 22, "is_24h": False}
    loc = doc.get("location")
    return Outlet(
        outlet_id=str(doc["outlet_id"]),
        chain_id=str(doc["chain_id"]),
        code=str(doc["code"]),
        name=str(doc["name"]),
        state=str(doc["state"]),
        weekend_pattern=doc["weekend_pattern"],
        school_group=doc["school_group"],
        timezone="Asia/Kuala_Lumpur",
        business_day_cutoff_hour=int(doc.get("business_day_cutoff_hour", 0)),  # type: ignore[arg-type]
        halal_status=doc.get("halal_status", "halal_certified"),
        operating_hours=OperatingHours(
            open_hour=int(oh.get("open_hour", 7)),
            close_hour=int(oh.get("close_hour", 22)),
            is_24h=bool(oh.get("is_24h", False)),
        ),
        location=(
            OutletLocation(
                lat=float(loc["lat"]),
                lon=float(loc["lon"]),
                weather_grid_id=str(loc["weather_grid_id"]),
            )
            if isinstance(loc, dict)
            else None
        ),
        stations=[str(s) for s in (doc.get("stations") or [])],
        pos_provider=doc.get("pos_provider", "storehub"),
        is_active=bool(doc.get("is_active", True)),
        created_at=to_myt_iso(doc.get("created_at")),
        updated_at=to_myt_iso(doc.get("updated_at")) or "",
    )


def _doc_to_menu_item(doc: dict[str, Any]) -> MenuItem:
    """Convert MongoDB items document (including Decimal128 fields) into MenuItem schema."""
    raw_overrides = doc.get("outlet_overrides") or {}
    parsed_overrides: dict[str, OutletItemOverride] = {}
    for oid, ov in raw_overrides.items():
        if not isinstance(ov, dict):
            continue
        parsed_overrides[str(oid)] = OutletItemOverride(
            selling_price_myr=(
                round_half_up_float(ov["selling_price_myr"], 2)
                if ov.get("selling_price_myr") is not None
                else None
            ),
            unit_cost_myr=(
                round_half_up_float(ov["unit_cost_myr"], 2)
                if ov.get("unit_cost_myr") is not None
                else None
            ),
            disposal_cost_myr=(
                round_half_up_float(ov["disposal_cost_myr"], 2)
                if ov.get("disposal_cost_myr") is not None
                else None
            ),
            salvage_value_myr=(
                round_half_up_float(ov["salvage_value_myr"], 2)
                if ov.get("salvage_value_myr") is not None
                else None
            ),
            margin_cu_myr=(
                round_half_up_float(ov["margin_cu_myr"], 2)
                if ov.get("margin_cu_myr") is not None
                else None
            ),
            waste_cost_co_myr=(
                round_half_up_float(ov["waste_cost_co_myr"], 2)
                if ov.get("waste_cost_co_myr") is not None
                else None
            ),
            critical_ratio=(
                round_half_up_float(ov["critical_ratio"], 4)
                if ov.get("critical_ratio") is not None
                else None
            ),
            batch_size=int(ov["batch_size"]) if ov.get("batch_size") is not None else None,
            is_active=bool(ov["is_active"]) if ov.get("is_active") is not None else None,
        )

    return MenuItem(
        item_id=str(doc["item_id"]),
        chain_id=str(doc["chain_id"]),
        sku_code=str(doc["sku_code"]),
        name=str(doc["name"]),
        category=str(doc["category"]),
        station=str(doc["station"]),
        unit=doc["unit"],
        unit_weight_kg=round_half_up_float(doc.get("unit_weight_kg", 0.1), 3),
        batch_size=int(doc["batch_size"]),
        shelf_life_hours=int(doc["shelf_life_hours"]),
        unit_cost_myr=round_half_up_float(doc["unit_cost_myr"], 2),
        selling_price_myr=round_half_up_float(doc["selling_price_myr"], 2),
        disposal_cost_myr=round_half_up_float(doc.get("disposal_cost_myr", 0), 2),
        salvage_value_myr=round_half_up_float(doc.get("salvage_value_myr", 0), 2),
        margin_cu_myr=round_half_up_float(doc["margin_cu_myr"], 2),
        waste_cost_co_myr=round_half_up_float(doc["waste_cost_co_myr"], 2),
        critical_ratio=round_half_up_float(doc["critical_ratio"], 4),
        pos_aliases=[str(a) for a in (doc.get("pos_aliases") or [])],
        outlet_overrides=parsed_overrides,
        is_active=bool(doc.get("is_active", True)),
        updated_at=to_myt_iso(doc.get("updated_at")) or "",
    )


async def _refresh_items_cache(db: Any, rds: Any, chain_id: str) -> None:
    """Increment settings_ver and publish fresh chain items JSON into Redis."""
    if rds is None:
        return
    with contextlib.suppress(Exception):
        new_ver = await rds.incr(settings_ver_key(chain_id))
        docs = (
            await db["items"]
            .find({"chain_id": chain_id})
            .sort([("sku_code", 1), ("item_id", 1)])
            .to_list(length=1000)
        )
        items_json = json.dumps(
            [_doc_to_menu_item(d).model_dump(mode="json", by_alias=True) for d in docs]
        )
        await rds.set(
            items_cache_key(chain_id, str(new_ver)),
            items_json,
            ex=jittered_ttl(21600, 600),
        )


# --- Outlets Services ---
async def list_outlets(db: Any, chain_id: str) -> list[Outlet]:
    """Return all outlets belonging to caller.chain_id."""
    docs = (
        await db["outlets"]
        .find({"chain_id": chain_id})
        .sort([("code", 1), ("outlet_id", 1)])
        .to_list(length=100)
    )
    return [_doc_to_outlet(d) for d in docs]


async def create_outlet(db: Any, chain_id: str, payload: OutletCreateRequest) -> Outlet:
    """Create a new outlet strictly scoped to caller.chain_id."""
    if payload.outlet_id:
        outlet_id = validate_safe_identifier(payload.outlet_id, "outletId")
    else:
        slug = _SLUG_RE.sub("_", payload.code.lower()).strip("_") or "store"
        outlet_id = f"out_{slug}_{uuid4().hex[:6]}"

    now_dt = now_utc()
    doc: dict[str, Any] = {
        "outlet_id": outlet_id,
        "chain_id": chain_id,
        "code": payload.code.strip(),
        "name": payload.name.strip(),
        "state": payload.state.strip(),
        "weekend_pattern": payload.weekend_pattern,
        "school_group": payload.school_group,
        "timezone": "Asia/Kuala_Lumpur",
        "business_day_cutoff_hour": int(payload.business_day_cutoff_hour),
        "halal_status": payload.halal_status,
        "operating_hours": payload.operating_hours.model_dump(),
        "location": (
            payload.location.model_dump()
            if payload.location is not None
            else {"lat": 3.139, "lon": 101.6869, "weather_grid_id": "my_kl_03"}
        ),
        "stations": payload.stations,
        "pos_provider": payload.pos_provider,
        "is_active": payload.is_active,
        "created_at": now_dt,
        "updated_at": now_dt,
    }
    try:
        await db["outlets"].insert_one(doc)
    except DuplicateKeyError as exc:
        raise ConflictError(
            detail=f"Outlet '{outlet_id}' already exists for chain",
            code="OUTLET_EXISTS",
        ) from exc

    return _doc_to_outlet(doc)


async def patch_outlet(
    db: Any, chain_id: str, outlet_id: str, payload: OutletPatchRequest
) -> Outlet:
    """Partially update an outlet belonging to caller.chain_id."""
    safe_outlet_id = validate_safe_identifier(outlet_id, "outletId")
    existing = await db["outlets"].find_one({"chain_id": chain_id, "outlet_id": safe_outlet_id})
    if existing is None:
        raise NotFoundError(
            detail=f"Outlet '{safe_outlet_id}' not found for chain",
            code="OUTLET_NOT_FOUND",
        )

    updates: dict[str, Any] = {"updated_at": now_utc()}
    raw_patch = payload.model_dump(exclude_none=True)
    for key, val in raw_patch.items():
        updates[key] = val

    await db["outlets"].update_one(
        {"chain_id": chain_id, "outlet_id": safe_outlet_id},
        {"$set": updates},
    )
    updated = await db["outlets"].find_one({"chain_id": chain_id, "outlet_id": safe_outlet_id})
    if updated is None:
        raise NotFoundError(detail=f"Outlet '{safe_outlet_id}' not found", code="OUTLET_NOT_FOUND")
    return _doc_to_outlet(updated)


# --- Menu Items & Re-Projection Services ---
async def list_items(
    db: Any,
    chain_id: str,
    cursor: str | None = None,
    limit: int = 100,
) -> PaginatedResponse[MenuItem]:
    """Return cursor-paginated menu items for caller.chain_id."""
    docs = (
        await db["items"]
        .find({"chain_id": chain_id})
        .sort([("sku_code", 1), ("item_id", 1)])
        .to_list(length=1000)
    )
    items = [_doc_to_menu_item(d) for d in docs]

    decoded = decode_cursor(cursor)
    if decoded is not None:
        # Guard lastKey shape and element types to prevent 500 ValueError/TypeError on unpack
        last_key = decoded.get("lastKey")
        if (
            not isinstance(last_key, (list, tuple))
            or len(last_key) != 2
            or not all(isinstance(part, str) for part in last_key)
        ):
            raise UnprocessableError(detail="Invalid pagination cursor", code="INVALID_CURSOR")
        last_sku, last_id = last_key
        items = [it for it in items if (it.sku_code, it.item_id) > (last_sku, last_id)]

    page_items = items[:limit]
    has_more = len(items) > limit
    next_cursor: str | None = None
    if has_more and page_items:
        tail = page_items[-1]
        next_cursor = encode_cursor({"lastKey": [tail.sku_code, tail.item_id]})

    return PaginatedResponse(
        items=page_items,
        page_info=PageInfo(next_cursor=next_cursor, has_more=has_more, limit=limit),
    )


def _compute_overrides_with_economics(
    base_doc: dict[str, Any], raw_overrides: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Recompute Cu, Co, and CR for every outlet override entry using ROUND_HALF_UP."""
    out: dict[str, dict[str, Any]] = {}
    for oid, ov in raw_overrides.items():
        if not isinstance(ov, dict):
            continue
        safe_oid = validate_safe_identifier(str(oid), "outletId")
        clean = dict(ov)
        sp = clean.get("selling_price_myr", base_doc["selling_price_myr"])
        uc = clean.get("unit_cost_myr", base_doc["unit_cost_myr"])
        disp = clean.get("disposal_cost_myr", base_doc.get("disposal_cost_myr", 0))
        salv = clean.get("salvage_value_myr", base_doc.get("salvage_value_myr", 0))
        cu, co, cr = compute_newsvendor_decimal(sp, uc, disp, salv)
        clean["margin_cu_myr"] = float(cu)
        clean["waste_cost_co_myr"] = float(co)
        clean["critical_ratio"] = cr
        out[safe_oid] = clean
    return out


async def create_item(db: Any, rds: Any, chain_id: str, payload: MenuItemCreateRequest) -> MenuItem:
    """Create a new menu item with ROUND_HALF_UP Newsvendor economics."""
    if payload.item_id:
        item_id = validate_safe_identifier(payload.item_id, "itemId")
    else:
        slug = _SLUG_RE.sub("_", payload.sku_code.lower()).strip("_") or "item"
        item_id = f"itm_{slug}_{uuid4().hex[:6]}"

    cu, co, cr = compute_newsvendor_decimal(
        payload.selling_price_myr,
        payload.unit_cost_myr,
        payload.disposal_cost_myr,
        payload.salvage_value_myr,
    )
    now_dt = now_utc()
    base_for_ov = {
        "selling_price_myr": payload.selling_price_myr,
        "unit_cost_myr": payload.unit_cost_myr,
        "disposal_cost_myr": payload.disposal_cost_myr,
        "salvage_value_myr": payload.salvage_value_myr,
    }
    raw_ov = {k: v.model_dump(exclude_none=True) for k, v in payload.outlet_overrides.items()}
    doc: dict[str, Any] = {
        "item_id": item_id,
        "chain_id": chain_id,
        "sku_code": payload.sku_code.strip(),
        "name": payload.name.strip(),
        "category": payload.category.strip(),
        "station": payload.station.strip(),
        "unit": payload.unit,
        "unit_weight_kg": to_decimal128(payload.unit_weight_kg, 3),
        "batch_size": int(payload.batch_size),
        "shelf_life_hours": int(payload.shelf_life_hours),
        "unit_cost_myr": to_decimal128(payload.unit_cost_myr, 2),
        "selling_price_myr": to_decimal128(payload.selling_price_myr, 2),
        "disposal_cost_myr": to_decimal128(payload.disposal_cost_myr, 2),
        "salvage_value_myr": to_decimal128(payload.salvage_value_myr, 2),
        "margin_cu_myr": to_decimal128(cu, 2),
        "waste_cost_co_myr": to_decimal128(co, 2),
        "critical_ratio": cr,
        "pos_aliases": payload.pos_aliases,
        "outlet_overrides": _compute_overrides_with_economics(base_for_ov, raw_ov),
        "is_active": payload.is_active,
        "updated_at": now_dt,
    }
    try:
        await db["items"].insert_one(doc)
    except DuplicateKeyError as exc:
        raise ConflictError(
            detail=f"Item '{item_id}' or SKU '{payload.sku_code}' already exists",
            code="ITEM_EXISTS",
        ) from exc

    await _refresh_items_cache(db, rds, chain_id)
    return _doc_to_menu_item(doc)


async def patch_item(
    db: Any,
    rds: Any,
    chain_id: str,
    item_id: str,
    payload: MenuItemPatchRequest,
) -> MenuItem:
    """Update item economics, bump settings_ver, re-project active forecasts, then bump fc_ver."""
    safe_item_id = validate_safe_identifier(item_id, "itemId")
    existing = await db["items"].find_one({"chain_id": chain_id, "item_id": safe_item_id})
    if existing is None:
        raise NotFoundError(
            detail=f"Item '{safe_item_id}' not found for chain",
            code="ITEM_NOT_FOUND",
        )

    merged = dict(existing)
    patch_dict = payload.model_dump(exclude_none=True)
    for field in (
        "name",
        "category",
        "station",
        "unit",
        "batch_size",
        "shelf_life_hours",
        "pos_aliases",
        "is_active",
    ):
        if field in patch_dict:
            merged[field] = patch_dict[field]

    if "unit_weight_kg" in patch_dict:
        merged["unit_weight_kg"] = to_decimal128(patch_dict["unit_weight_kg"], 3)
    for money_field in (
        "unit_cost_myr",
        "selling_price_myr",
        "disposal_cost_myr",
        "salvage_value_myr",
    ):
        if money_field in patch_dict:
            merged[money_field] = to_decimal128(patch_dict[money_field], 2)

    cu, co, cr = compute_newsvendor_decimal(
        selling_price_myr=merged["selling_price_myr"],
        unit_cost_myr=merged["unit_cost_myr"],
        disposal_cost_myr=merged.get("disposal_cost_myr", 0),
        salvage_value_myr=merged.get("salvage_value_myr", 0),
    )
    merged["margin_cu_myr"] = to_decimal128(cu, 2)
    merged["waste_cost_co_myr"] = to_decimal128(co, 2)
    merged["critical_ratio"] = cr

    raw_overrides = (
        patch_dict["outlet_overrides"]
        if "outlet_overrides" in patch_dict
        else (existing.get("outlet_overrides") or {})
    )
    merged["outlet_overrides"] = _compute_overrides_with_economics(merged, raw_overrides)
    merged["updated_at"] = now_utc()

    # Step 1: Persist updated item document in MongoDB
    await db["items"].update_one(
        {"chain_id": chain_id, "item_id": safe_item_id},
        {"$set": {k: v for k, v in merged.items() if k != "_id"}},
    )

    # Step 2: Increment settings_ver and refresh items cache
    await _refresh_items_cache(db, rds, chain_id)

    # Step 3: Re-project active forecasts for target_date >= today_myt before bumping fc_ver
    today_str = today_myt_str()
    active_fc = (
        await db["forecasts"]
        .find(
            {
                "chain_id": chain_id,
                "item_id": safe_item_id,
                "target_date": {"$gte": today_str},
                "is_active": True,
            }
        )
        .sort([("outlet_id", 1), ("run_date", 1), ("target_date", 1)])
        .to_list(length=2000)
    )

    # Group by (outlet_id, run_date) so multi-day shelf-life FIFO waves re-project accurately
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    affected_dates: set[str] = {today_str}
    for fc_doc in active_fc:
        oid = str(fc_doc["outlet_id"])
        rdate = str(fc_doc["run_date"])
        affected_dates.add(str(fc_doc["target_date"]))
        grouped.setdefault((oid, rdate), []).append(fc_doc)

    shelf_life = int(merged["shelf_life_hours"])
    for (oid, _rdate), docs_seq in grouped.items():
        resolved = resolve_item_for_outlet(merged, oid)
        resolved_cr = float(resolved["critical_ratio"])
        resolved_batch = int(resolved["batch_size"])

        docs_seq.sort(key=lambda d: str(d["target_date"]))
        flat_points: list[tuple[float, float, float]] = []
        hour_refs: list[tuple[dict[str, Any], int]] = []
        for fc_doc in docs_seq:
            hours_list = fc_doc.get("hours") or []
            for h_idx, h_entry in enumerate(hours_list):
                flat_points.append(
                    (
                        float(h_entry.get("p10", 0.0)),
                        float(h_entry.get("p50", 0.0)),
                        float(h_entry.get("p90", 0.0)),
                    )
                )
                hour_refs.append((fc_doc, h_idx))

        if flat_points:
            new_qtys = compute_freshness_wave_prep_qty(
                hourly_points=flat_points,
                shelf_life_hours=shelf_life,
                critical_ratio=resolved_cr,
                batch_size=resolved_batch,
            )
            for (fc_doc, h_idx), new_qty in zip(hour_refs, new_qtys, strict=True):
                fc_doc["hours"][h_idx]["recommended_prep_qty"] = int(new_qty)

            for fc_doc in docs_seq:
                await db["forecasts"].update_one(
                    {
                        "chain_id": chain_id,
                        "outlet_id": oid,
                        "target_date": fc_doc["target_date"],
                        "item_id": safe_item_id,
                        "run_date": fc_doc["run_date"],
                    },
                    {
                        "$set": {
                            "critical_ratio_used": resolved_cr,
                            "hours": fc_doc["hours"],
                        }
                    },
                )

    # Step 4: Only after MongoDB forecasts are updated, bump fc_ver for affected dates
    for tdate in sorted(affected_dates):
        await bump_fc_ver(rds, chain_id, tdate)

    return _doc_to_menu_item(merged)
