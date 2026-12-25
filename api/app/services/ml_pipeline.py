"""Shared ML inference, feature building, and backtest integration via sisa_features/sisa_ml."""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import uuid4

import polars as pl
from pymongo import UpdateOne

from app.core.time import MYT_TZ, UTC_TZ, now_utc, today_myt_date
from app.db.mongo import round_half_up_float
from app.db.redis import (
    fc_series_key,
    fc_status_key,
    fc_ver_key,
    jittered_ttl,
    prep_state_key,
    today_key,
)
from app.services.forecast_helpers import PREP_WAVE_HOURS, compute_newsvendor_decimal
from sisa_features import (
    validate_items_normalized,
    validate_outlets_normalized,
    validate_sales_input,
)
from sisa_features.pipeline import build_feature_frame
from sisa_ml.bootstrap import run_training_and_backtest
from sisa_ml.contracts import validate_forecast_output
from sisa_ml.mlflow_registry import SisaMLflowRegistry
from sisa_ml.models.baselines import forecast_ets, forecast_seasonal_naive
from sisa_ml.models.lgbm_quantile import predict_lgbm_quantile
from sisa_ml.observability import record_ml_observability_metrics, start_ml_span


# --- MongoDB -> Polars Conversion Helpers ---
def _mongo_outlets_to_polars(outlet_docs: list[dict[str, Any]]) -> pl.DataFrame:
    """Convert MongoDB outlet documents into the Polars schema expected by sisa_features."""
    rows: list[dict[str, Any]] = []
    for o in outlet_docs:
        oh = o.get("operating_hours") or {}
        loc = o.get("location") or {}
        rows.append(
            {
                "chain_id": str(o["chain_id"]),
                "outlet_id": str(o["outlet_id"]),
                "state": str(o.get("state", "Selangor")),
                "weekend_pattern": str(o.get("weekend_pattern", "SAT_SUN")),
                "school_group": str(o.get("school_group", "B")),
                "halal_status": str(o.get("halal_status", "halal_certified")),
                "business_day_cutoff_hour": int(o.get("business_day_cutoff_hour", 0)),
                "open_hour": int(oh.get("open_hour", 7)),
                "close_hour": int(oh.get("close_hour", 22)),
                "is_24h": bool(oh.get("is_24h", False)),
                "lat": float(loc.get("lat", 3.139)),
                "lon": float(loc.get("lon", 101.6869)),
                "weather_grid_id": str(loc.get("weather_grid_id", "my_kl_03")),
                "is_active": bool(o.get("is_active", True)),
            }
        )
    if not rows:
        empty_outlets = pl.DataFrame(
            schema={
                "chain_id": pl.String,
                "outlet_id": pl.String,
                "state": pl.String,
                "weekend_pattern": pl.String,
                "school_group": pl.String,
                "halal_status": pl.String,
                "business_day_cutoff_hour": pl.Int8,
                "open_hour": pl.Int8,
                "close_hour": pl.Int8,
                "is_24h": pl.Boolean,
                "lat": pl.Float64,
                "lon": pl.Float64,
                "weather_grid_id": pl.String,
                "is_active": pl.Boolean,
            }
        )
        return validate_outlets_normalized(empty_outlets)
    return validate_outlets_normalized(pl.DataFrame(rows))


def _mongo_items_to_polars(item_docs: list[dict[str, Any]]) -> pl.DataFrame:
    """Convert MongoDB item documents into the Polars schema expected by sisa_features."""
    rows: list[dict[str, Any]] = []
    for it in item_docs:
        rows.append(
            {
                "chain_id": str(it["chain_id"]),
                "item_id": str(it["item_id"]),
                "category": str(it.get("category", "Pastry")),
                "station": str(it.get("station", "Pastry")),
                "is_active": bool(it.get("is_active", True)),
            }
        )
    if not rows:
        empty_items = pl.DataFrame(
            schema={
                "chain_id": pl.String,
                "item_id": pl.String,
                "category": pl.String,
                "station": pl.String,
                "is_active": pl.Boolean,
            }
        )
        return validate_items_normalized(empty_items)
    return validate_items_normalized(pl.DataFrame(rows))


def _mongo_sales_to_polars(sales_docs: list[dict[str, Any]]) -> pl.DataFrame:
    """Convert MongoDB sales time-series documents into UTC-aware Polars DataFrame."""
    rows: list[dict[str, Any]] = []
    for doc in sales_docs:
        meta = doc.get("meta") or {}
        ts_raw = doc.get("ts")
        if not isinstance(ts_raw, datetime):
            continue
        ts_utc = (
            ts_raw.replace(tzinfo=UTC_TZ) if ts_raw.tzinfo is None else ts_raw.astimezone(UTC_TZ)
        )
        rows.append(
            {
                "chain_id": str(meta.get("chain_id", "")),
                "outlet_id": str(meta.get("outlet_id", "")),
                "item_id": str(meta.get("item_id", "")),
                "ts": ts_utc,
                "units_sold": float(doc.get("units_sold", 0)),
            }
        )
    if not rows:
        empty_sales = pl.DataFrame(
            schema={
                "chain_id": pl.String,
                "outlet_id": pl.String,
                "item_id": pl.String,
                "ts": pl.Datetime("us", "UTC"),
                "units_sold": pl.Float64,
            }
        )
        return validate_sales_input(empty_sales)
    return validate_sales_input(
        pl.DataFrame(rows).with_columns(pl.col("ts").cast(pl.Datetime("us", "UTC")))
    )


def _derive_drivers(row: dict[str, Any]) -> list[str]:
    """Derive human-readable demand drivers matching sisa_features schema and bootstrap.py."""
    drivers: list[str] = []
    hour_raw = row.get("hour_of_day")
    hour = int(hour_raw) if hour_raw is not None else -1
    if int(row.get("is_buka_puasa_peak") or 0) == 1:
        drivers.append("Ramadan Buka Puasa")
    elif int(row.get("is_pre_buka_tapau_surge") or 0) == 1:
        drivers.append("Ramadan Tapau Surge")
    elif int(row.get("is_ramadan_daytime_fast") or 0) == 1:
        drivers.append("Ramadan Daytime Fast")
    elif 6 <= hour <= 9:
        drivers.append("Morning Rush")
    elif 12 <= hour <= 13:
        drivers.append("Lunch Peak")
    elif 15 <= hour <= 17:
        drivers.append("Minum Petang")
    elif 19 <= hour <= 22:
        drivers.append("Evening Supper")

    if int(row.get("is_national_holiday") or 0) == 1 or int(row.get("is_state_holiday") or 0) == 1:
        drivers.append("Public Holiday")
    elif int(row.get("is_weekend") or 0) == 1:
        drivers.append("Weekend Surge")
    if int(row.get("is_heavy_rain") or 0) == 1:
        drivers.append("Heavy Rain")
    elif int(row.get("is_rain") or 0) == 1:
        drivers.append("Light Rain")
    if int(row.get("is_school_holiday") or 0) == 1:
        drivers.append("School Holiday")
    if int(row.get("is_payday_window") or 0) == 1:
        drivers.append("Payday Window")
    return drivers[:3] if drivers else ["Baseline Service"]


def _run_sync_inference(
    sales_df: pl.DataFrame,
    outlets_df: pl.DataFrame,
    items_df: pl.DataFrame,
    cutoff_utc: datetime,
    model_doc: dict[str, Any] | None,
    mlflow_uri: str,
    experiment_name: str,
    allow_local_fallback: bool,
) -> tuple[pl.DataFrame, str]:
    """Run synchronous Polars feature engineering + champion model inference in worker thread."""
    feature_df = build_feature_frame(
        sales_df=sales_df,
        outlets_df=outlets_df,
        items_df=items_df,
        cutoff_ts=cutoff_utc,
        horizon_hours=168,
    )

    algo = str((model_doc or {}).get("algorithm", "seasonal_naive"))
    mvid = str((model_doc or {}).get("model_version_id", "seasonal_naive_v1.0.0"))

    if algo == "lgbm_quantile":
        run_id = str((model_doc or {}).get("mlflow_run_id", ""))
        bundle = None
        if run_id:
            with contextlib.suppress(Exception):
                reg = SisaMLflowRegistry(
                    tracking_uri=mlflow_uri,
                    experiment_name=experiment_name,
                    allow_local_fallback=allow_local_fallback,
                )
                bundle = reg.load_lgbm_bundle(run_id)
        if bundle is not None:
            fc_df = predict_lgbm_quantile(bundle, feature_df, model_name="lgbm_quantile")
        else:
            fc_df = forecast_seasonal_naive(sales_df, outlets_df, items_df, cutoff_utc, 168)
    elif algo == "ets":
        fc_df = forecast_ets(sales_df, outlets_df, items_df, cutoff_utc, 168)
    else:
        fc_df = forecast_seasonal_naive(sales_df, outlets_df, items_df, cutoff_utc, 168)

    joined = feature_df.join(
        fc_df.select(["chain_id", "outlet_id", "item_id", "ts", "p10", "p50", "p90"]),
        on=["chain_id", "outlet_id", "item_id", "ts"],
        how="left",
    ).with_columns(
        pl.when(pl.col("is_open_hour"))
        .then(pl.col("p10").fill_null(0.0))
        .otherwise(pl.lit(0.0))
        .alias("p10"),
        pl.when(pl.col("is_open_hour"))
        .then(pl.col("p50").fill_null(0.0))
        .otherwise(pl.lit(0.0))
        .alias("p50"),
        pl.when(pl.col("is_open_hour"))
        .then(pl.col("p90").fill_null(0.0))
        .otherwise(pl.lit(0.0))
        .alias("p90"),
    )
    validated_algo = (
        algo if algo in ("seasonal_naive", "ets", "lgbm_quantile") else "seasonal_naive"
    )
    validate_forecast_output(
        joined.select(
            "chain_id",
            "outlet_id",
            "item_id",
            "ts",
            "p10",
            "p50",
            "p90",
            pl.lit(validated_algo, dtype=pl.String).alias("model_name"),
        )
    )
    return (joined, mvid)


# --- Async Orchestrated Chain Inference & Forecast Persistence ---
async def infer_and_persist_chain_forecasts(
    db: Any,
    rds: Any,
    chain_id: str,
    business_date: str | None = None,
    model_version_doc: dict[str, Any] | None = None,
    *,
    mlflow_uri: str = "http://127.0.0.1:5000",
    experiment_name: str = "sisa-forecasting",
    allow_local_mlflow_fallback: bool = True,
) -> dict[str, Any]:
    """Run live ML forecast inference for chain_id and write forecasts/prep_tasks/Redis."""
    from sisa_ml.newsvendor import compute_freshness_wave_prep_qty

    ref_date = date.fromisoformat(business_date) if business_date else today_myt_date()
    run_date_str = ref_date.isoformat()
    cutoff_utc = datetime.combine(ref_date, time(0, 0), tzinfo=MYT_TZ).astimezone(UTC_TZ)
    lookback_start = cutoff_utc - timedelta(days=45)

    with start_ml_span(
        "sisa.ml.infer_chain_forecasts",
        {"sisa.chain_id": chain_id, "sisa.business_date": run_date_str},
    ) as span:
        outlet_docs = (
            await db["outlets"].find({"chain_id": chain_id, "is_active": True}).to_list(length=500)
        )
        item_docs = (
            await db["items"].find({"chain_id": chain_id, "is_active": True}).to_list(length=1000)
        )
        if not outlet_docs or not item_docs:
            return {"forecasts_upserted": 0, "prep_tasks_upserted": 0, "model_version_id": None}

        sales_docs = (
            await db["sales"]
            .find(
                {
                    "meta.chain_id": chain_id,
                    "ts": {"$gte": lookback_start, "$lt": cutoff_utc},
                }
            )
            .to_list(length=200_000)
        )

        if model_version_doc is None:
            model_version_doc = await db["model_versions"].find_one(
                {"chain_id": chain_id, "status": "champion"}
            )
            if model_version_doc is None:
                model_version_doc = await db["model_versions"].find_one(
                    {"chain_id": "__global__", "status": "champion"}
                )

        outlets_df = _mongo_outlets_to_polars(outlet_docs)
        items_df = _mongo_items_to_polars(item_docs)
        sales_df = _mongo_sales_to_polars(sales_docs)

        joined_fc, mvid = await asyncio.to_thread(
            _run_sync_inference,
            sales_df,
            outlets_df,
            items_df,
            cutoff_utc,
            model_version_doc,
            mlflow_uri,
            experiment_name,
            allow_local_mlflow_fallback,
        )
        span.set_attribute("sisa.model_version_id", mvid)

    outlets_by_id = {str(o["outlet_id"]): o for o in outlet_docs}
    items_by_id = {str(it["item_id"]): it for it in item_docs}
    generated_at = now_utc()
    generated_myt_iso = generated_at.astimezone(MYT_TZ).isoformat(timespec="seconds")

    target_dates = [(ref_date + timedelta(days=d)).isoformat() for d in range(7)]
    await db["forecasts"].update_many(
        {
            "chain_id": chain_id,
            "target_date": {"$in": target_dates},
            "run_date": {"$ne": run_date_str},
        },
        {"$set": {"is_active": False}},
    )

    joined_fc = joined_fc.with_columns(
        pl.col("ts")
        .dt.convert_time_zone("Asia/Kuala_Lumpur")
        .dt.date()
        .cast(pl.String)
        .alias("target_date")
    ).sort(["chain_id", "outlet_id", "item_id", "ts"])

    forecast_ops: list[UpdateOne] = []
    prep_task_ops: list[UpdateOne] = []
    redis_fc_series: dict[tuple[str, str], list[dict[str, Any]]] = {}
    redis_cr_used: dict[tuple[str, str], float] = {}
    redis_today_tasks: dict[str, list[dict[str, Any]]] = {}

    for (_cid_raw, oid_raw, iid_raw), group_df in joined_fc.group_by(
        ["chain_id", "outlet_id", "item_id"], maintain_order=True
    ):
        oid, iid = str(oid_raw), str(iid_raw)
        item = items_by_id.get(iid)
        outlet = outlets_by_id.get(oid)
        if item is None or outlet is None:
            continue

        overrides = (item.get("outlet_overrides") or {}).get(oid) or {}
        _, _, cr_used = compute_newsvendor_decimal(
            selling_price_myr=overrides.get("selling_price_myr", item.get("selling_price_myr", 0)),
            unit_cost_myr=overrides.get("unit_cost_myr", item.get("unit_cost_myr", 0)),
            disposal_cost_myr=overrides.get("disposal_cost_myr", item.get("disposal_cost_myr", 0)),
            salvage_value_myr=overrides.get("salvage_value_myr", item.get("salvage_value_myr", 0)),
        )
        batch_size = int(overrides.get("batch_size", item.get("batch_size", 1)))
        shelf_life = int(item.get("shelf_life_hours", 4))

        rows_list = group_df.to_dicts()
        q_points = [(float(r["p10"]), float(r["p50"]), float(r["p90"])) for r in rows_list]
        prep_qtys = compute_freshness_wave_prep_qty(
            hourly_points=q_points,
            shelf_life_hours=shelf_life,
            critical_ratio=cr_used,
            batch_size=batch_size,
        )

        series_camel: list[dict[str, Any]] = []
        by_date: dict[str, list[dict[str, Any]]] = {}

        for r, rec_qty in zip(rows_list, prep_qtys, strict=True):
            tdate_str = str(r["target_date"])
            hh = int(r["hour_of_day"])
            ts_myt_iso = f"{tdate_str}T{hh:02d}:00:00+08:00"
            p10_v = round_half_up_float(r["p10"], 2)
            p50_v = round_half_up_float(r["p50"], 2)
            p90_v = round_half_up_float(r["p90"], 2)
            lw_raw = r.get("lag_168h")
            lw_val = round_half_up_float(lw_raw, 2) if lw_raw is not None else None
            drivers = _derive_drivers(r)

            by_date.setdefault(tdate_str, []).append(
                {
                    "hour": hh,
                    "ts_myt": ts_myt_iso,
                    "p10": p10_v,
                    "p50": p50_v,
                    "p90": p90_v,
                    "actual": None,
                    "last_week_actual": lw_val,
                    "recommended_prep_qty": int(rec_qty),
                    "drivers": drivers,
                }
            )
            series_camel.append(
                {
                    "hour": hh,
                    "tsMyt": ts_myt_iso,
                    "p10": p10_v,
                    "p50": p50_v,
                    "p90": p90_v,
                    "actual": None,
                    "lastWeekActual": lw_val,
                    "recommendedPrepQty": int(rec_qty),
                    "drivers": drivers,
                }
            )

            if tdate_str == run_date_str and hh in PREP_WAVE_HOURS and rec_qty > 0:
                task_id = f"tsk_{oid}_{iid}_{hh:02d}"
                expires_task = datetime.combine(
                    ref_date + timedelta(days=90), time(0, 0), tzinfo=MYT_TZ
                ).astimezone(UTC_TZ)
                # Omit idempotency_key when absent to keep partial string index valid
                prep_task_ops.append(
                    UpdateOne(
                        {
                            "chain_id": chain_id,
                            "outlet_id": oid,
                            "business_date": run_date_str,
                            "task_id": task_id,
                        },
                        {
                            "$setOnInsert": {
                                "task_id": task_id,
                                "chain_id": chain_id,
                                "outlet_id": oid,
                                "business_date": run_date_str,
                                "item_id": iid,
                                "station": str(item.get("station", "Pastry")),
                                "hour": hh,
                                "status": "pending",
                                "actual_prepped_qty": None,
                                "updated_by": "sisa_worker",
                                "updated_at": generated_at,
                                "expires_at": expires_task,
                            }
                        },
                        upsert=True,
                    )
                )
                redis_today_tasks.setdefault(oid, []).append(
                    {
                        "taskId": task_id,
                        "outletId": oid,
                        "itemId": iid,
                        "itemName": str(item["name"]),
                        "station": str(item.get("station", "Pastry")),
                        "hour": hh,
                        "recommendedPrepQty": int(rec_qty),
                        "p10": p10_v,
                        "p50": p50_v,
                        "p90": p90_v,
                        "criticalRatio": cr_used,
                        "drivers": drivers,
                        "status": "pending",
                        "actualPreppedQty": None,
                        "updatedAt": None,
                    }
                )

        redis_fc_series[(oid, iid)] = series_camel
        redis_cr_used[(oid, iid)] = cr_used
        for tdate_str, hours_bucket in by_date.items():
            tdate_obj = date.fromisoformat(tdate_str)
            h_day = (tdate_obj - ref_date).days + 1
            ttl_days = 365 if h_day == 1 else 30
            expires_fc = datetime.combine(
                tdate_obj + timedelta(days=ttl_days), time(0, 0), tzinfo=MYT_TZ
            ).astimezone(UTC_TZ)
            forecast_ops.append(
                UpdateOne(
                    {
                        "chain_id": chain_id,
                        "outlet_id": oid,
                        "target_date": tdate_str,
                        "item_id": iid,
                        "run_date": run_date_str,
                    },
                    {
                        "$set": {
                            "chain_id": chain_id,
                            "outlet_id": oid,
                            "item_id": iid,
                            "station": str(item.get("station", "Pastry")),
                            "target_date": tdate_str,
                            "run_date": run_date_str,
                            "horizon_day": h_day,
                            "is_active": True,
                            "model_version_id": mvid,
                            "critical_ratio_used": cr_used,
                            "generated_at": generated_at,
                            "expires_at": expires_fc,
                            "hours": hours_bucket,
                            "outlet_code": str(outlet.get("code", oid)),
                        }
                    },
                    upsert=True,
                )
            )

    if forecast_ops:
        for idx in range(0, len(forecast_ops), 500):
            await db["forecasts"].bulk_write(forecast_ops[idx : idx + 500], ordered=False)
    if prep_task_ops:
        for idx in range(0, len(prep_task_ops), 500):
            await db["prep_tasks"].bulk_write(prep_task_ops[idx : idx + 500], ordered=False)

    # Pre-warm Redis payloads under candidate version before atomically setting fc_ver/fc_status
    if rds is not None:
        with contextlib.suppress(Exception):
            freshness_payload = {
                "status": "READY",
                "sourceRunDate": run_date_str,
                "generatedAtMyt": generated_myt_iso,
                "banner": None,
            }
            freshness_json = json.dumps(freshness_payload)
            base_ver = now_utc().strftime("%Y%m%dT%H%M%SZ")
            ver_by_date: dict[str, str] = {}
            for tdate_str in target_dates:
                prev_ver = await rds.get(fc_ver_key(chain_id, tdate_str))
                if prev_ver is not None and (
                    prev_ver == base_ver or prev_ver.startswith(f"{base_ver}_")
                ):
                    ver_by_date[tdate_str] = f"{base_ver}_{uuid4().hex[:6]}"
                else:
                    ver_by_date[tdate_str] = base_ver

            run_ver = ver_by_date[run_date_str]
            for outlet in outlet_docs:
                oid = str(outlet["outlet_id"])
                tasks_sorted = sorted(
                    redis_today_tasks.get(oid, []),
                    key=lambda t: (int(t["hour"]), str(t["station"]), str(t["itemId"])),
                )
                today_payload = {
                    "outletId": oid,
                    "businessDate": run_date_str,
                    "timezone": "Asia/Kuala_Lumpur",
                    "modelVersionId": mvid,
                    "isFallback": False,
                    "freshness": freshness_payload,
                    "tasks": tasks_sorted,
                }
                await rds.set(
                    today_key(chain_id, oid, run_date_str, run_ver),
                    json.dumps(today_payload),
                    ex=jittered_ttl(86400, 1800),
                )
                p_key = prep_state_key(chain_id, oid, run_date_str)
                if await rds.hget(p_key, "_hydrated") != "1":
                    await rds.hset(p_key, mapping={"_hydrated": "1"})
                    await rds.expire(p_key, 172800)

                for it in item_docs:
                    iid = str(it["item_id"])
                    cr_val = redis_cr_used.get((oid, iid))
                    if cr_val is None:
                        ov = (it.get("outlet_overrides") or {}).get(oid) or {}
                        _, _, cr_val = compute_newsvendor_decimal(
                            selling_price_myr=ov.get(
                                "selling_price_myr", it.get("selling_price_myr", 0)
                            ),
                            unit_cost_myr=ov.get("unit_cost_myr", it.get("unit_cost_myr", 0)),
                            disposal_cost_myr=ov.get(
                                "disposal_cost_myr", it.get("disposal_cost_myr", 0)
                            ),
                            salvage_value_myr=ov.get(
                                "salvage_value_myr", it.get("salvage_value_myr", 0)
                            ),
                        )
                    fc_payload = {
                        "outletId": oid,
                        "itemId": iid,
                        "timezone": "Asia/Kuala_Lumpur",
                        "modelVersionId": mvid,
                        "criticalRatio": cr_val,
                        "isFallback": False,
                        "freshness": freshness_payload,
                        "points": redis_fc_series.get((oid, iid), []),
                    }
                    await rds.set(
                        fc_series_key(chain_id, oid, iid, run_date_str, 7, run_ver),
                        json.dumps(fc_payload),
                        ex=jittered_ttl(43200, 900),
                    )

            # Only after pre-warming completes, flip fc_status and fc_ver across all 7 dates
            for tdate_str in target_dates:
                await rds.set(
                    fc_status_key(chain_id, tdate_str),
                    freshness_json,
                    ex=172800,
                )
                await rds.set(
                    fc_ver_key(chain_id, tdate_str),
                    ver_by_date[tdate_str],
                    ex=172800,
                )

    # Emit ML drift/accuracy gauges from the active model version metadata
    outlet_metrics_doc = (model_version_doc or {}).get("outlet_metrics") or {}
    feature_drift_doc = (model_version_doc or {}).get("feature_drift_psi") or {}
    drift_series_doc = (model_version_doc or {}).get("drift_series") or []
    record_ml_observability_metrics(
        chain_id=chain_id,
        model_version_id=mvid,
        outlet_metrics=outlet_metrics_doc,
        feature_drift_psi=feature_drift_doc,
        drift_points=drift_series_doc,
    )

    return {
        "forecasts_upserted": len(forecast_ops),
        "prep_tasks_upserted": len(prep_task_ops),
        "model_version_id": mvid,
        "outlet_metrics": outlet_metrics_doc,
        "feature_drift_psi": feature_drift_doc,
    }


async def run_chain_backtest_and_persist(
    db: Any,
    chain_id: str,
    n_folds: int = 4,
    *,
    mlflow_uri: str = "http://127.0.0.1:5000",
    experiment_name: str = "sisa-forecasting",
    allow_local_mlflow_fallback: bool = True,
) -> dict[str, Any]:
    """Train & evaluate SeasonalNaive, ETS, and LightGBM on chain sales via sisa_ml."""
    with start_ml_span(
        "sisa.ml.run_chain_backtest",
        {"sisa.chain_id": chain_id, "sisa.n_folds": n_folds},
    ) as span:
        outlet_docs = (
            await db["outlets"].find({"chain_id": chain_id, "is_active": True}).to_list(length=500)
        )
        item_docs = (
            await db["items"].find({"chain_id": chain_id, "is_active": True}).to_list(length=1000)
        )
        sales_docs = await db["sales"].find({"meta.chain_id": chain_id}).to_list(length=500_000)
        if not outlet_docs or not item_docs or not sales_docs:
            raise ValueError(f"Insufficient chain data for backtest ({chain_id})")

        outlets_df = _mongo_outlets_to_polars(outlet_docs)
        items_df = _mongo_items_to_polars(item_docs)
        sales_df = _mongo_sales_to_polars(sales_docs)

        max_ts = sales_df["ts"].max()
        if isinstance(max_ts, datetime):
            max_myt = (
                max_ts.replace(tzinfo=UTC_TZ)
                if max_ts.tzinfo is None
                else max_ts.astimezone(UTC_TZ)
            ).astimezone(MYT_TZ)
            cutoff_utc = (
                max_myt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            ).astimezone(UTC_TZ)
        else:
            cutoff_utc = datetime.combine(today_myt_date(), time(0, 0), tzinfo=MYT_TZ).astimezone(
                UTC_TZ
            )

        train_res = await asyncio.to_thread(
            run_training_and_backtest,
            sales_df,
            outlets_df,
            items_df,
            cutoff_utc,
            mlflow_uri,
            None,
            n_folds,
            42,
            chain_id,
            chain_id,
            experiment_name,
            allow_local_mlflow_fallback,
        )

        existing_champ = await db["model_versions"].find_one(
            {"chain_id": chain_id, "status": "champion"}
        )
        for doc in train_res.model_version_docs:
            doc_copy = dict(doc)
            if existing_champ is not None and doc_copy.get("status") == "champion":
                doc_copy["status"] = "challenger"
                doc_copy["promoted_at"] = None
                doc_copy["promoted_by"] = None
            await db["model_versions"].update_one(
                {"chain_id": chain_id, "model_version_id": doc_copy["model_version_id"]},
                {"$set": doc_copy},
                upsert=True,
            )

        champion_id = (
            str(existing_champ["model_version_id"])
            if existing_champ is not None
            else train_res.champion_model_id
        )
        span.set_attribute("sisa.champion_model_id", champion_id)
        record_ml_observability_metrics(
            chain_id=chain_id,
            model_version_id=champion_id,
            outlet_metrics=train_res.report.outlet_metrics,
            feature_drift_psi=train_res.report.feature_drift_psi,
            drift_points=train_res.report.drift,
        )

        outlet_metrics_summary = {
            oid: {"wape": round(m.wape, 4), "bias": round(m.bias, 4)}
            for oid, m in train_res.report.outlet_metrics.items()
        }
        return {
            "champion_model_id": champion_id,
            "models_count": len(train_res.model_version_docs),
            "outlet_metrics": outlet_metrics_summary,
            "feature_drift_psi": dict(train_res.report.feature_drift_psi),
        }
