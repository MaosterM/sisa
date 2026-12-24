"""Slice 2 Today kitchen prep checklist and checkoff mutation services."""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
import re
from datetime import date, datetime, time, timedelta
from typing import Any

from pymongo.errors import DuplicateKeyError

from app.core.context import CallerContext, require_outlet_access, validate_safe_identifier
from app.core.errors import ForbiddenError, NotFoundError, UnprocessableError
from app.core.time import (
    MYT_TZ,
    UTC_TZ,
    now_utc,
    to_myt_iso,
    today_myt_str,
    validate_iso_date_str,
)
from app.db.redis import (
    acquire_singleflight_lock,
    get_fc_ver,
    jittered_ttl,
    lock_key,
    prep_state_key,
    release_singleflight_lock,
    today_key,
)
from app.schemas.prep import PrepTask, PrepTaskPatchRequest, PrepTodayResponse
from app.services.forecast_helpers import (
    PREP_WAVE_HOURS,
    build_freshness_meta,
    fetch_forecasts_with_3tier_fallback,
    resolve_item_for_outlet,
)

# --- Task ID Pattern ---
_TASK_ID_RE = re.compile(r"^tsk_(.+?)_(itm_.+?)_(\d{2})$")


# --- Prep State Overlay & Hydration Helpers ---
async def _load_and_hydrate_prep_state(
    db: Any,
    rds: Any,
    chain_id: str,
    outlet_id: str,
    business_date: str,
    existing_hash: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return task_id -> state dict, hydrating Redis prep_state from MongoDB if needed."""
    raw_hash = existing_hash
    if raw_hash is None and rds is not None:
        with contextlib.suppress(Exception):
            raw_hash = await rds.hgetall(prep_state_key(chain_id, outlet_id, business_date))

    if raw_hash and raw_hash.get("_hydrated") == "1":
        parsed: dict[str, dict[str, Any]] = {}
        for key, val in raw_hash.items():
            if key == "_hydrated":
                continue
            with contextlib.suppress(json.JSONDecodeError):
                obj = json.loads(val)
                if isinstance(obj, dict):
                    parsed[key] = obj
        return parsed

    # Hydrate from MongoDB prep_tasks for (chain_id, outlet_id, business_date)
    mongo_tasks = (
        await db["prep_tasks"]
        .find({"chain_id": chain_id, "outlet_id": outlet_id, "business_date": business_date})
        .to_list(length=1000)
    )
    state_by_task: dict[str, dict[str, Any]] = {}
    redis_mapping: dict[str, str] = {"_hydrated": "1"}
    for doc in mongo_tasks:
        tid = str(doc["task_id"])
        entry: dict[str, Any] = {
            "status": str(doc.get("status", "pending")),
            "actualPreppedQty": doc.get("actual_prepped_qty"),
            "updatedAt": to_myt_iso(doc.get("updated_at")),
            "idempotencyKey": doc.get("idempotency_key"),
        }
        state_by_task[tid] = entry
        redis_mapping[tid] = json.dumps(entry)

    if rds is not None:
        with contextlib.suppress(Exception):
            p_key = prep_state_key(chain_id, outlet_id, business_date)
            await rds.hset(p_key, mapping=redis_mapping)
            await rds.expire(p_key, 172800)

    return state_by_task


def _apply_prep_state_overlay(
    tasks: list[PrepTask], state_by_task: dict[str, dict[str, Any]]
) -> list[PrepTask]:
    """Unconditionally overlay Redis/Mongo prep_state onto base forecast tasks."""
    if not state_by_task:
        return tasks

    updated: list[PrepTask] = []
    for task in tasks:
        override = state_by_task.get(task.task_id)
        if override is None:
            updated.append(task)
            continue
        updated.append(
            task.model_copy(
                update={
                    "status": override.get("status", task.status),
                    "actual_prepped_qty": override.get("actualPreppedQty", task.actual_prepped_qty),
                    "updated_at": override.get("updatedAt", task.updated_at),
                    "idempotency_key": override.get("idempotencyKey", task.idempotency_key),
                }
            )
        )
    return updated


async def _build_base_today_response(
    db: Any,
    chain_id: str,
    outlet_id: str,
    business_date: str,
) -> PrepTodayResponse:
    """Build immutable PrepTodayResponse from MongoDB forecasts, items, and 3-tier fallback."""
    (
        fc_map,
        freshness_status,
        source_run_date,
        latest_gen,
    ) = await fetch_forecasts_with_3tier_fallback(
        db=db,
        chain_id=chain_id,
        outlet_id=outlet_id,
        target_dates=[business_date],
    )

    items_docs = await db["items"].find({"chain_id": chain_id}).to_list(length=1000)
    tasks: list[PrepTask] = []
    model_version_id = "seasonal_naive_v1.0.0"

    for item_doc in items_docs:
        resolved = resolve_item_for_outlet(item_doc, outlet_id)
        if not resolved["is_active"]:
            continue
        iid = resolved["item_id"]
        fc_doc = fc_map.get((iid, business_date))
        if fc_doc is None:
            continue

        model_version_id = str(fc_doc.get("model_version_id", model_version_id))
        cr_val = float(fc_doc.get("critical_ratio_used", resolved["critical_ratio"]))
        for h_entry in fc_doc.get("hours", []):
            hh = int(h_entry["hour"])
            if hh not in PREP_WAVE_HOURS:
                continue
            rec_qty = int(h_entry.get("recommended_prep_qty", 0))
            if rec_qty <= 0:
                continue
            tasks.append(
                PrepTask(
                    task_id=f"tsk_{outlet_id}_{iid}_{hh:02d}",
                    outlet_id=outlet_id,
                    item_id=iid,
                    item_name=resolved["name"],
                    station=resolved["station"],
                    hour=hh,
                    recommended_prep_qty=rec_qty,
                    p10=float(h_entry.get("p10", 0.0)),
                    p50=float(h_entry.get("p50", 0.0)),
                    p90=float(h_entry.get("p90", 0.0)),
                    critical_ratio=cr_val,
                    drivers=[str(d) for d in (h_entry.get("drivers") or [])],
                    status="pending",
                    actual_prepped_qty=None,
                    updated_at=None,
                    idempotency_key=None,
                )
            )

    tasks.sort(key=lambda t: (t.hour, t.station, t.item_id))
    freshness = build_freshness_meta(freshness_status, source_run_date, latest_gen)
    return PrepTodayResponse(
        outlet_id=outlet_id,
        business_date=business_date,
        timezone="Asia/Kuala_Lumpur",
        model_version_id=model_version_id,
        is_fallback=freshness_status != "READY",
        freshness=freshness,
        tasks=tasks,
    )


# --- Public Service Functions ---
async def get_prep_today(
    db: Any,
    rds: Any,
    caller: CallerContext,
    outlet_id: str | None = None,
    business_date: str | None = None,
) -> PrepTodayResponse:
    """Serve /v1/prep/today with 1-RTT Redis pipeline, singleflight, fallback, and overlay."""
    chain_id = caller.chain_id

    if outlet_id is None:
        if caller.role == "supervisor":
            if not caller.outlet_ids:
                raise ForbiddenError(
                    detail="Supervisor has no assigned outlets",
                    code="FORBIDDEN_OUTLET",
                )
            outlet_filter: dict[str, Any] = {
                "chain_id": chain_id,
                "is_active": True,
                "outlet_id": {"$in": list(caller.outlet_ids)},
            }
        else:
            outlet_filter = {"chain_id": chain_id, "is_active": True}

        first_outlet = await db["outlets"].find_one(
            outlet_filter,
            sort=[("code", 1), ("outlet_id", 1)],
        )
        if first_outlet is None:
            raise NotFoundError(
                detail=f"No active outlets found for chain {chain_id}",
                code="OUTLET_NOT_FOUND",
            )
        resolved_outlet_id = str(first_outlet["outlet_id"])
    else:
        safe_outlet_id = validate_safe_identifier(outlet_id, "outletId")
        # Verify chain_id existence (404) BEFORE supervisor outlet access (403)
        outlet_doc = await db["outlets"].find_one(
            {"chain_id": chain_id, "outlet_id": safe_outlet_id}
        )
        if outlet_doc is None:
            raise NotFoundError(
                detail=f"Outlet '{safe_outlet_id}' not found for chain",
                code="OUTLET_NOT_FOUND",
            )
        require_outlet_access(caller, safe_outlet_id)
        resolved_outlet_id = safe_outlet_id

    # Validate businessDate strictly after RBAC and tenant outlet checks
    b_date = (
        validate_iso_date_str(business_date, "businessDate")
        if business_date is not None
        else today_myt_str()
    )

    fc_ver = await get_fc_ver(rds, chain_id, b_date)
    t_key = today_key(chain_id, resolved_outlet_id, b_date, fc_ver)
    p_key = prep_state_key(chain_id, resolved_outlet_id, b_date)

    cached_today_raw: str | None = None
    prep_hash_raw: dict[str, str] | None = None

    if rds is not None:
        with contextlib.suppress(Exception):
            async with rds.pipeline(transaction=False) as pipe:
                pipe.get(t_key)
                pipe.hgetall(p_key)
                res_get, res_hget = await pipe.execute()
                cached_today_raw = res_get
                prep_hash_raw = res_hget

    base_resp: PrepTodayResponse | None = None
    if cached_today_raw:
        with contextlib.suppress(Exception):
            base_resp = PrepTodayResponse.model_validate_json(cached_today_raw)

    if base_resp is None:
        s_lock = lock_key(f"today:{chain_id}:{resolved_outlet_id}:{b_date}:{fc_ver}")
        token = await acquire_singleflight_lock(rds, s_lock, ttl_seconds=10)
        if token is None and rds is not None:
            # Contended cache miss: short jittered backoff retries before querying MongoDB
            for _ in range(3):
                await asyncio.sleep(random.uniform(0.05, 0.15))
                with contextlib.suppress(Exception):
                    retry_raw = await rds.get(t_key)
                    if retry_raw:
                        base_resp = PrepTodayResponse.model_validate_json(retry_raw)
                        break

        try:
            if base_resp is None:
                base_resp = await _build_base_today_response(
                    db=db,
                    chain_id=chain_id,
                    outlet_id=resolved_outlet_id,
                    business_date=b_date,
                )
                if rds is not None:
                    with contextlib.suppress(Exception):
                        await rds.set(
                            t_key,
                            base_resp.model_dump_json(by_alias=True),
                            ex=jittered_ttl(86400, 1800),
                        )
        finally:
            await release_singleflight_lock(rds, s_lock, token)

    state_by_task = await _load_and_hydrate_prep_state(
        db=db,
        rds=rds,
        chain_id=chain_id,
        outlet_id=resolved_outlet_id,
        business_date=b_date,
        existing_hash=prep_hash_raw,
    )
    overlaid_tasks = _apply_prep_state_overlay(base_resp.tasks, state_by_task)
    return base_resp.model_copy(update={"tasks": overlaid_tasks})


async def _resolve_task_identity(db: Any, chain_id: str, task_id: str) -> tuple[str, str, int]:
    """Resolve and verify (outlet_id, item_id, hour) strictly within caller.chain_id."""
    match = _TASK_ID_RE.match(task_id)
    if match:
        oid, iid, hh_str = match.group(1), match.group(2), match.group(3)
        hh = int(hh_str)
        outlet_doc = await db["outlets"].find_one({"chain_id": chain_id, "outlet_id": oid})
        item_doc = await db["items"].find_one({"chain_id": chain_id, "item_id": iid})
        if outlet_doc is not None and item_doc is not None and 0 <= hh <= 23:
            return (oid, iid, hh)

    # Fallback: match against chain's outlets and items even if item_id lacks 'itm_' prefix
    outlets = await db["outlets"].find({"chain_id": chain_id}).to_list(length=200)
    items = await db["items"].find({"chain_id": chain_id}).to_list(length=500)
    for o in outlets:
        oid = str(o["outlet_id"])
        prefix = f"tsk_{oid}_"
        if not task_id.startswith(prefix):
            continue
        rest = task_id[len(prefix) :]
        for it in items:
            iid = str(it["item_id"])
            if rest.startswith(f"{iid}_"):
                hh_part = rest[len(iid) + 1 :]
                if hh_part.isdigit() and 0 <= int(hh_part) <= 23:
                    return (oid, iid, int(hh_part))

    raise NotFoundError(
        detail=f"Prep task '{task_id}' not found for chain",
        code="TASK_NOT_FOUND",
    )


async def patch_prep_task(
    db: Any,
    rds: Any,
    caller: CallerContext,
    task_id: str,
    payload: PrepTaskPatchRequest,
) -> PrepTask:
    """Persist checkoff in MongoDB prep_tasks & Redis prep_state without bumping fc_ver."""
    safe_task_id = validate_safe_identifier(task_id, "taskId")
    # Resolve within caller.chain_id (404) BEFORE enforcing supervisor outlet scope (403)
    outlet_id, item_id, hour = await _resolve_task_identity(db, caller.chain_id, safe_task_id)
    require_outlet_access(caller, outlet_id)
    if payload.outlet_id and payload.outlet_id != outlet_id:
        raise UnprocessableError(
            detail="Body outletId does not match taskId outlet",
            code="OUTLET_MISMATCH",
        )

    # Validate businessDate after chain task 404, supervisor 403, and outlet mismatch checks
    b_date = (
        validate_iso_date_str(payload.business_date, "businessDate")
        if payload.business_date is not None
        else today_myt_str()
    )
    idem_key = payload.idempotency_key.strip() if payload.idempotency_key else None

    # Idempotent replay check before mutating
    if idem_key:
        existing_idem = await db["prep_tasks"].find_one(
            {
                "chain_id": caller.chain_id,
                "outlet_id": outlet_id,
                "business_date": b_date,
                "idempotency_key": idem_key,
            }
        )
        if existing_idem is not None:
            today_resp = await get_prep_today(db, rds, caller, outlet_id, b_date)
            for t in today_resp.tasks:
                if t.task_id == str(existing_idem["task_id"]):
                    return t

    today_resp = await get_prep_today(db, rds, caller, outlet_id, b_date)
    base_task = next((t for t in today_resp.tasks if t.task_id == safe_task_id), None)

    if base_task is None:
        item_doc = await db["items"].find_one({"chain_id": caller.chain_id, "item_id": item_id})
        if item_doc is None:
            raise NotFoundError(
                detail=f"Prep task '{safe_task_id}' not found", code="TASK_NOT_FOUND"
            )
        resolved = resolve_item_for_outlet(item_doc, outlet_id)
        base_task = PrepTask(
            task_id=safe_task_id,
            outlet_id=outlet_id,
            item_id=item_id,
            item_name=resolved["name"],
            station=resolved["station"],
            hour=hour,
            recommended_prep_qty=0,
            p10=0.0,
            p50=0.0,
            p90=0.0,
            critical_ratio=resolved["critical_ratio"],
            drivers=[],
            status="pending",
            actual_prepped_qty=None,
        )

    new_status = payload.status if payload.status is not None else base_task.status
    new_actual = (
        payload.actual_prepped_qty
        if payload.actual_prepped_qty is not None
        else base_task.actual_prepped_qty
    )
    now_dt = now_utc()
    b_date_obj = date.fromisoformat(b_date)
    expires_at = datetime.combine(
        b_date_obj + timedelta(days=90), time(0, 0), tzinfo=MYT_TZ
    ).astimezone(UTC_TZ)

    update_fields: dict[str, Any] = {
        "task_id": safe_task_id,
        "chain_id": caller.chain_id,
        "outlet_id": outlet_id,
        "business_date": b_date,
        "item_id": item_id,
        "station": base_task.station,
        "hour": hour,
        "status": new_status,
        "actual_prepped_qty": new_actual,
        "updated_by": caller.user_id,
        "updated_at": now_dt,
        "expires_at": expires_at,
    }
    # Omit idempotency_key when absent to respect partialFilterExpression ($type: "string")
    if idem_key:
        update_fields["idempotency_key"] = idem_key

    task_filter = {
        "chain_id": caller.chain_id,
        "outlet_id": outlet_id,
        "business_date": b_date,
        "task_id": safe_task_id,
    }
    try:
        await db["prep_tasks"].update_one(
            task_filter,
            {"$set": update_fields},
            upsert=True,
        )
    except DuplicateKeyError:
        if idem_key:
            existing_idem = await db["prep_tasks"].find_one(
                {
                    "chain_id": caller.chain_id,
                    "outlet_id": outlet_id,
                    "business_date": b_date,
                    "idempotency_key": idem_key,
                }
            )
            if existing_idem is not None:
                return base_task.model_copy(
                    update={
                        "status": existing_idem.get("status", new_status),
                        "actual_prepped_qty": existing_idem.get("actual_prepped_qty"),
                        "updated_at": to_myt_iso(existing_idem.get("updated_at")),
                        "idempotency_key": existing_idem.get("idempotency_key"),
                    }
                )
        raise

    updated_myt_iso = to_myt_iso(now_dt)
    if rds is not None:
        with contextlib.suppress(Exception):
            p_key = prep_state_key(caller.chain_id, outlet_id, b_date)
            state_json = json.dumps(
                {
                    "status": new_status,
                    "actualPreppedQty": new_actual,
                    "updatedAt": updated_myt_iso,
                    "idempotencyKey": idem_key,
                }
            )
            await rds.hset(p_key, mapping={"_hydrated": "1", safe_task_id: state_json})
            await rds.expire(p_key, 172800)

    return base_task.model_copy(
        update={
            "status": new_status,
            "actual_prepped_qty": new_actual,
            "updated_at": updated_myt_iso,
            "idempotency_key": idem_key,
        }
    )
