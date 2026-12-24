"""Slice 2 Forecast Explorer series and paginated grid services."""

from __future__ import annotations

import contextlib
from datetime import date, datetime
from typing import Any

from app.core.context import validate_safe_identifier
from app.core.errors import NotFoundError, UnprocessableError
from app.core.time import MYT_TZ, UTC_TZ, today_myt_str, validate_iso_date_str
from app.db.redis import fc_series_key, get_fc_ver, jittered_ttl
from app.schemas.common import PageInfo, PaginatedResponse
from app.schemas.forecasts import (
    ForecastGridRow,
    ForecastSeriesResponse,
    HourlyForecastPoint,
)
from app.services.forecast_helpers import (
    build_freshness_meta,
    date_range_strs,
    decode_cursor,
    encode_cursor,
    fetch_forecasts_with_3tier_fallback,
    resolve_item_for_outlet,
)


# --- Hourly Sales Actuals Enrichment ---
async def _load_hourly_sales_actuals(
    db: Any,
    chain_id: str,
    outlet_id: str,
    item_id: str,
    target_dates: list[str],
) -> dict[str, float]:
    """Sum realized units_sold per MYT hour string from sales time-series."""
    if not target_dates:
        return {}
    start_d = date.fromisoformat(target_dates[0])
    end_d = date.fromisoformat(target_dates[-1])
    start_utc = datetime(start_d.year, start_d.month, start_d.day, 0, 0, tzinfo=MYT_TZ).astimezone(
        UTC_TZ
    )
    end_utc = datetime(end_d.year, end_d.month, end_d.day, 23, 59, 59, tzinfo=MYT_TZ).astimezone(
        UTC_TZ
    )

    docs = (
        await db["sales"]
        .find(
            {
                "meta.chain_id": chain_id,
                "meta.outlet_id": outlet_id,
                "meta.item_id": item_id,
                "ts": {"$gte": start_utc, "$lte": end_utc},
            }
        )
        .to_list(length=5000)
    )
    totals: dict[str, float] = {}
    for doc in docs:
        ts_val = doc.get("ts")
        if not isinstance(ts_val, datetime):
            continue
        ts_myt = (
            ts_val.replace(tzinfo=UTC_TZ) if ts_val.tzinfo is None else ts_val.astimezone(UTC_TZ)
        ).astimezone(MYT_TZ)
        ts_key = ts_myt.replace(minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
        totals[ts_key] = totals.get(ts_key, 0.0) + float(doc.get("units_sold", 0))
    return totals


# --- Public Forecast Series & Grid Services ---
async def get_forecast_series(
    db: Any,
    rds: Any,
    chain_id: str,
    outlet_id: str,
    item_id: str,
    start_date: str | None = None,
    days: int = 7,
) -> ForecastSeriesResponse:
    """Return 1-to-7 day hourly P10/P50/P90 + Newsvendor prep curve for one outlet x item."""
    safe_outlet_id = validate_safe_identifier(outlet_id, "outletId")
    safe_item_id = validate_safe_identifier(item_id, "itemId")

    outlet_doc = await db["outlets"].find_one({"chain_id": chain_id, "outlet_id": safe_outlet_id})
    if outlet_doc is None:
        raise NotFoundError(
            detail=f"Outlet '{safe_outlet_id}' not found for chain",
            code="OUTLET_NOT_FOUND",
        )
    item_doc = await db["items"].find_one({"chain_id": chain_id, "item_id": safe_item_id})
    if item_doc is None:
        raise NotFoundError(
            detail=f"Item '{safe_item_id}' not found for chain",
            code="ITEM_NOT_FOUND",
        )

    # Validate startDate strictly after tenant outlet/item 404 checks
    s_date = (
        validate_iso_date_str(start_date, "startDate")
        if start_date is not None
        else today_myt_str()
    )
    fc_ver = await get_fc_ver(rds, chain_id, s_date)
    c_key = fc_series_key(chain_id, safe_outlet_id, safe_item_id, s_date, days, fc_ver)

    if rds is not None:
        with contextlib.suppress(Exception):
            cached = await rds.get(c_key)
            if cached:
                return ForecastSeriesResponse.model_validate_json(cached)

    target_dates = date_range_strs(s_date, days)
    (
        fc_map,
        freshness_status,
        source_run_date,
        latest_gen,
    ) = await fetch_forecasts_with_3tier_fallback(
        db=db,
        chain_id=chain_id,
        outlet_id=safe_outlet_id,
        target_dates=target_dates,
        item_id=safe_item_id,
    )

    resolved_item = resolve_item_for_outlet(item_doc, safe_outlet_id)
    actuals_map = await _load_hourly_sales_actuals(
        db=db,
        chain_id=chain_id,
        outlet_id=safe_outlet_id,
        item_id=safe_item_id,
        target_dates=target_dates,
    )

    points: list[HourlyForecastPoint] = []
    model_version_id = "seasonal_naive_v1.0.0"
    critical_ratio = resolved_item["critical_ratio"]

    for tdate in target_dates:
        fc_doc = fc_map.get((safe_item_id, tdate))
        if fc_doc is None:
            continue
        model_version_id = str(fc_doc.get("model_version_id", model_version_id))
        critical_ratio = float(fc_doc.get("critical_ratio_used", critical_ratio))
        for h_entry in sorted(fc_doc.get("hours", []), key=lambda x: int(x["hour"])):
            ts_myt = str(h_entry["ts_myt"])
            actual_val = h_entry.get("actual")
            if actual_val is None and ts_myt in actuals_map:
                actual_val = round(actuals_map[ts_myt], 2)
            points.append(
                HourlyForecastPoint(
                    hour=int(h_entry["hour"]),
                    ts_myt=ts_myt,
                    p10=float(h_entry.get("p10", 0.0)),
                    p50=float(h_entry.get("p50", 0.0)),
                    p90=float(h_entry.get("p90", 0.0)),
                    actual=float(actual_val) if actual_val is not None else None,
                    last_week_actual=(
                        float(h_entry["last_week_actual"])
                        if h_entry.get("last_week_actual") is not None
                        else None
                    ),
                    recommended_prep_qty=int(h_entry.get("recommended_prep_qty", 0)),
                    drivers=[str(d) for d in (h_entry.get("drivers") or [])],
                )
            )

    freshness = build_freshness_meta(freshness_status, source_run_date, latest_gen)
    response = ForecastSeriesResponse(
        outlet_id=safe_outlet_id,
        item_id=safe_item_id,
        timezone="Asia/Kuala_Lumpur",
        model_version_id=model_version_id,
        critical_ratio=critical_ratio,
        is_fallback=freshness_status != "READY",
        freshness=freshness,
        points=points,
    )

    if rds is not None and points:
        with contextlib.suppress(Exception):
            await rds.set(
                c_key,
                response.model_dump_json(by_alias=True),
                ex=jittered_ttl(43200, 900),
            )

    return response


async def get_forecasts_grid(
    db: Any,
    chain_id: str,
    outlet_id: str | None = None,
    business_date: str | None = None,
    cursor: str | None = None,
    limit: int = 100,
) -> PaginatedResponse[ForecastGridRow]:
    """Return cursor-paginated hourly forecast grid across items and outlets."""
    # Validate optional outletId (404) before validating businessDate (422)
    outlets_filter: dict[str, Any] = {"chain_id": chain_id}
    safe_outlet_id: str | None = None
    if outlet_id is not None:
        safe_outlet_id = validate_safe_identifier(outlet_id, "outletId")
        outlets_filter["outlet_id"] = safe_outlet_id

    outlets_docs = await db["outlets"].find(outlets_filter).to_list(length=500)
    if safe_outlet_id is not None and not outlets_docs:
        raise NotFoundError(
            detail=f"Outlet '{safe_outlet_id}' not found for chain",
            code="OUTLET_NOT_FOUND",
        )

    b_date = (
        validate_iso_date_str(business_date, "businessDate")
        if business_date is not None
        else today_myt_str()
    )

    outlets_by_id = {str(o["outlet_id"]): o for o in outlets_docs}
    items_docs = await db["items"].find({"chain_id": chain_id}).to_list(length=1000)
    items_by_id = {str(it["item_id"]): it for it in items_docs}

    all_rows: list[ForecastGridRow] = []
    for oid, outlet_doc in outlets_by_id.items():
        fc_map, _, _, _ = await fetch_forecasts_with_3tier_fallback(
            db=db,
            chain_id=chain_id,
            outlet_id=oid,
            target_dates=[b_date],
        )
        for (iid, tdate), fc_doc in fc_map.items():
            item_doc = items_by_id.get(iid)
            if item_doc is None:
                continue
            resolved = resolve_item_for_outlet(item_doc, oid)
            cr_val = float(fc_doc.get("critical_ratio_used", resolved["critical_ratio"]))
            mvid = str(fc_doc.get("model_version_id", "seasonal_naive_v1.0.0"))
            ocode = str(fc_doc.get("outlet_code") or outlet_doc.get("code", oid))

            for h_entry in fc_doc.get("hours", []):
                all_rows.append(
                    ForecastGridRow(
                        outlet_id=oid,
                        outlet_code=ocode,
                        item_id=iid,
                        item_name=resolved["name"],
                        sku_code=resolved["sku_code"],
                        station=resolved["station"],
                        unit=resolved["unit"],
                        target_date=tdate,
                        model_version_id=mvid,
                        critical_ratio=cr_val,
                        hour=int(h_entry["hour"]),
                        ts_myt=str(h_entry["ts_myt"]),
                        p10=float(h_entry.get("p10", 0.0)),
                        p50=float(h_entry.get("p50", 0.0)),
                        p90=float(h_entry.get("p90", 0.0)),
                        actual=(
                            float(h_entry["actual"]) if h_entry.get("actual") is not None else None
                        ),
                        last_week_actual=(
                            float(h_entry["last_week_actual"])
                            if h_entry.get("last_week_actual") is not None
                            else None
                        ),
                        recommended_prep_qty=int(h_entry.get("recommended_prep_qty", 0)),
                        drivers=[str(d) for d in (h_entry.get("drivers") or [])],
                    )
                )

    all_rows.sort(key=lambda r: (r.outlet_id, r.item_id, r.target_date, r.hour))

    decoded = decode_cursor(cursor)
    if decoded is not None:
        # Guard lastKey shape and element types (str, str, str, int) to prevent 500 on unpack
        last_key = decoded.get("lastKey")
        if (
            not isinstance(last_key, (list, tuple))
            or len(last_key) != 4
            or not isinstance(last_key[0], str)
            or not isinstance(last_key[1], str)
            or not isinstance(last_key[2], str)
            or isinstance(last_key[3], bool)
            or not isinstance(last_key[3], int)
        ):
            raise UnprocessableError(detail="Invalid pagination cursor", code="INVALID_CURSOR")
        last_outlet, last_item, last_date, last_hour = last_key
        all_rows = [
            r
            for r in all_rows
            if (r.outlet_id, r.item_id, r.target_date, r.hour)
            > (last_outlet, last_item, last_date, last_hour)
        ]

    page_items = all_rows[:limit]
    has_more = len(all_rows) > limit
    next_cursor: str | None = None
    if has_more and page_items:
        tail = page_items[-1]
        next_cursor = encode_cursor(
            {"lastKey": [tail.outlet_id, tail.item_id, tail.target_date, tail.hour]}
        )

    return PaginatedResponse(
        items=page_items,
        page_info=PageInfo(next_cursor=next_cursor, has_more=has_more, limit=limit),
    )
