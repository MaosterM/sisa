"""Idempotent MongoDB 7 / Redis 7 / MLflow seed, backtest, and train bootstrap for Sisa."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import logging
import os
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

import polars as pl
from bson.decimal128 import Decimal128
from pwdlib import PasswordHash
from pymongo import ASCENDING, DESCENDING, IndexModel, MongoClient, UpdateOne
from pymongo.errors import CollectionInvalid
from redis import Redis

from sisa_features import (
    FEATURE_SCHEMA_VERSION,
    build_feature_frame,
    build_training_frame,
    validate_items_input,
    validate_outlets_input,
    validate_sales_input,
    validate_weather_input,
)
from sisa_features.calendar import MYT_TZ, UTC_TZ
from sisa_features.lags import normalize_sales_hourly
from sisa_ml.backtest.engine import BacktestReport, run_rolling_backtest
from sisa_ml.data.synthetic import generate_synthetic_dataset
from sisa_ml.mlflow_registry import MLflowLogResult, SisaMLflowRegistry
from sisa_ml.models.baselines import forecast_seasonal_naive
from sisa_ml.models.lgbm_quantile import (
    LGBMQuantileBundle,
    predict_lgbm_quantile,
    train_lgbm_quantile,
)
from sisa_ml.newsvendor import compute_freshness_wave_prep_qty, compute_newsvendor_metrics
from sisa_ml.observability import record_ml_observability_metrics, start_ml_span

logger = logging.getLogger("sisa_ml.bootstrap")


# --- Result Dataclasses ---
@dataclass(frozen=True)
class TrainingAndBacktestResult:
    """Structured output from run_training_and_backtest for bootstrap and /api."""

    report: BacktestReport
    mlflow_results: dict[str, MLflowLogResult]
    model_version_docs: list[dict[str, Any]]
    champion_model_id: str
    champion_algorithm: str
    promoted_lgbm: bool
    lgbm_bundle: LGBMQuantileBundle | None


@dataclass(frozen=True)
class BootstrapSummary:
    """Summary returned by run_bootstrap for verification and CLI reporting."""

    status: str
    days: int
    seed: int
    reference_date: str
    mongo_uri: str
    redis_url: str
    mlflow_uri: str
    sales_inserted: int
    forecasts_upserted: int
    prep_tasks_upserted: int
    champion_model_id: str
    lgbm_wape: float
    seasonal_naive_wape: float


# --- MongoDB 7 Collection & Index Definitions (Mirrors api/app/db/indexes.py) ---
@dataclass(frozen=True)
class _CollectionSpec:
    name: str
    indexes: tuple[IndexModel, ...]
    timeseries: dict[str, Any] | None = None


_COLLECTION_SPECS: tuple[_CollectionSpec, ...] = (
    _CollectionSpec(
        name="sales",
        timeseries={"timeField": "ts", "metaField": "meta", "granularity": "hours"},
        indexes=(
            IndexModel(
                [
                    ("meta.chain_id", ASCENDING),
                    ("meta.outlet_id", ASCENDING),
                    ("meta.item_id", ASCENDING),
                    ("ts", DESCENDING),
                ],
                name="idx_sales_chain_outlet_item_ts",
            ),
            IndexModel(
                [("meta.chain_id", ASCENDING), ("business_date", ASCENDING)],
                name="idx_sales_chain_business_date",
            ),
        ),
    ),
    _CollectionSpec(
        name="outlets",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("outlet_id", ASCENDING)],
                unique=True,
                name="uq_outlets_chain_outlet",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("is_active", ASCENDING), ("state", ASCENDING)],
                name="idx_outlets_chain_active_state",
            ),
        ),
    ),
    _CollectionSpec(
        name="items",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("item_id", ASCENDING)],
                unique=True,
                name="uq_items_chain_item",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("sku_code", ASCENDING)],
                unique=True,
                name="uq_items_chain_sku",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("is_active", ASCENDING), ("station", ASCENDING)],
                name="idx_items_chain_active_station",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("pos_aliases", ASCENDING)],
                name="idx_items_chain_pos_aliases",
            ),
        ),
    ),
    _CollectionSpec(
        name="forecasts",
        indexes=(
            IndexModel(
                [
                    ("chain_id", ASCENDING),
                    ("outlet_id", ASCENDING),
                    ("target_date", ASCENDING),
                    ("item_id", ASCENDING),
                    ("run_date", ASCENDING),
                ],
                unique=True,
                name="uq_forecasts_chain_outlet_target_item_run",
            ),
            IndexModel(
                [
                    ("chain_id", ASCENDING),
                    ("outlet_id", ASCENDING),
                    ("target_date", ASCENDING),
                    ("is_active", ASCENDING),
                    ("station", ASCENDING),
                    ("run_date", DESCENDING),
                ],
                name="idx_forecasts_today_lookup",
            ),
            IndexModel(
                [("expires_at", ASCENDING)],
                expireAfterSeconds=0,
                name="ttl_forecasts_expires_at",
            ),
        ),
    ),
    _CollectionSpec(
        name="prep_tasks",
        indexes=(
            IndexModel(
                [
                    ("chain_id", ASCENDING),
                    ("outlet_id", ASCENDING),
                    ("business_date", ASCENDING),
                    ("task_id", ASCENDING),
                ],
                unique=True,
                name="uq_prep_tasks_chain_outlet_date_task",
            ),
            IndexModel(
                [
                    ("chain_id", ASCENDING),
                    ("outlet_id", ASCENDING),
                    ("business_date", ASCENDING),
                    ("idempotency_key", ASCENDING),
                ],
                unique=True,
                partialFilterExpression={"idempotency_key": {"$type": "string"}},
                name="uq_prep_tasks_idempotency_key",
            ),
            IndexModel(
                [("expires_at", ASCENDING)],
                expireAfterSeconds=0,
                name="ttl_prep_tasks_expires_at",
            ),
        ),
    ),
    _CollectionSpec(
        name="waste_logs",
        indexes=(
            IndexModel(
                [
                    ("chain_id", ASCENDING),
                    ("outlet_id", ASCENDING),
                    ("business_date", DESCENDING),
                    ("logged_at", DESCENDING),
                ],
                name="idx_waste_logs_outlet_feed",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("business_date", DESCENDING), ("item_id", ASCENDING)],
                name="idx_waste_logs_chain_item_date",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("idempotency_key", ASCENDING)],
                unique=True,
                partialFilterExpression={"idempotency_key": {"$type": "string"}},
                name="uq_waste_logs_idempotency_key",
            ),
        ),
    ),
    _CollectionSpec(
        name="model_versions",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("model_version_id", ASCENDING)],
                unique=True,
                name="uq_model_versions_chain_version",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("status", ASCENDING), ("trained_at", DESCENDING)],
                name="idx_model_versions_chain_status_trained",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("status", ASCENDING)],
                unique=True,
                partialFilterExpression={"status": "champion"},
                name="uq_model_versions_single_champion",
            ),
        ),
    ),
    _CollectionSpec(
        name="ingestion_dedup",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("outlet_id", ASCENDING), ("key", ASCENDING)],
                unique=True,
                name="uq_ingestion_dedup_key",
            ),
            IndexModel(
                [("expires_at", ASCENDING)],
                expireAfterSeconds=0,
                name="ttl_ingestion_dedup_expires_at",
            ),
        ),
    ),
    _CollectionSpec(
        name="ingestion_csv_ranges",
        indexes=(
            IndexModel(
                [
                    ("chain_id", ASCENDING),
                    ("outlet_id", ASCENDING),
                    ("covered_start_date", ASCENDING),
                    ("covered_end_date", ASCENDING),
                ],
                name="idx_ingestion_csv_ranges_window",
            ),
            IndexModel(
                [("expires_at", ASCENDING)],
                expireAfterSeconds=0,
                name="ttl_ingestion_csv_ranges_expires_at",
            ),
        ),
    ),
    _CollectionSpec(
        name="job_runs",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("business_date", ASCENDING)],
                unique=True,
                name="uq_job_runs_chain_date",
            ),
        ),
    ),
    _CollectionSpec(
        name="job_dlq",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("business_date", DESCENDING), ("failed_at", DESCENDING)],
                name="idx_job_dlq_chain_date_failed",
            ),
        ),
    ),
    _CollectionSpec(
        name="users",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("user_id", ASCENDING)],
                unique=True,
                name="uq_users_chain_user",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("email", ASCENDING)],
                unique=True,
                name="uq_users_chain_email",
            ),
            IndexModel(
                [("email", ASCENDING)],
                unique=True,
                name="uq_users_email",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("role", ASCENDING), ("is_active", ASCENDING)],
                name="idx_users_chain_role_active",
            ),
        ),
    ),
    _CollectionSpec(
        name="refresh_tokens",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("token_hash", ASCENDING)],
                unique=True,
                name="uq_refresh_tokens_chain_hash",
            ),
            IndexModel(
                [("chain_id", ASCENDING), ("family_id", ASCENDING), ("revoked_at", ASCENDING)],
                name="idx_refresh_tokens_chain_family_revoked",
            ),
            IndexModel(
                [("expires_at", ASCENDING)],
                expireAfterSeconds=0,
                name="ttl_refresh_tokens_expires_at",
            ),
        ),
    ),
    _CollectionSpec(
        name="webhook_credentials",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("key_id", ASCENDING)],
                unique=True,
                name="uq_webhook_credentials_chain_key",
            ),
            IndexModel(
                [("key_id", ASCENDING)],
                unique=True,
                name="uq_webhook_credentials_key",
            ),
        ),
    ),
)


def _dec(value: float, places: int = 2) -> Decimal128:
    """Format float to fixed-decimal BSON Decimal128."""
    return Decimal128(f"{value:.{places}f}")


def ensure_collections_and_indexes_sync(db: Any) -> None:
    """Idempotently initialize all 14 MongoDB 7 collections and 35 indexes."""
    existing = set(db.list_collection_names())
    for spec in _COLLECTION_SPECS:
        if spec.name not in existing:
            try:
                if spec.timeseries is not None:
                    db.create_collection(spec.name, timeseries=spec.timeseries)
                else:
                    db.create_collection(spec.name)
            except CollectionInvalid:
                pass
        if spec.indexes:
            db[spec.name].create_indexes(list(spec.indexes))


# --- Public Training & Backtest API (Callable from /api and bootstrap) ---
def run_training_and_backtest(
    sales_df: pl.DataFrame,
    outlets_df: pl.DataFrame,
    items_df: pl.DataFrame,
    cutoff_ts: datetime,
    mlflow_uri: str,
    weather_df: pl.DataFrame | None = None,
    n_folds: int = 8,
    seed: int = 42,
    chain_scope: str = "__global__",
    benchmark_chain_id: str | None = None,
    experiment_name: str = "sisa-forecasting",
    allow_local_mlflow_fallback: bool = True,
    lgbm_version_id: str = "lgbm_q_v2.5.0",
) -> TrainingAndBacktestResult:
    """Run rolling-origin backtest, log to MLflow, and evaluate champion promotion."""
    sales_df = validate_sales_input(sales_df)
    outlets_df = validate_outlets_input(outlets_df)
    items_df = validate_items_input(items_df)
    if weather_df is not None and not weather_df.is_empty():
        weather_df = validate_weather_input(weather_df)

    with start_ml_span(
        "sisa.ml.train_and_backtest",
        {"sisa.chain_id": chain_scope, "sisa.n_folds": n_folds},
    ) as span:
        cutoff_utc = (
            cutoff_ts.astimezone(UTC_TZ)
            if cutoff_ts.tzinfo
            else cutoff_ts.replace(tzinfo=MYT_TZ).astimezone(UTC_TZ)
        )
        cutoff_myt = cutoff_utc.astimezone(MYT_TZ)
        eval_end_date = (cutoff_myt - timedelta(days=1)).date()

        # Scope backtest benchmark to primary chain when multi-tenant data is passed
        if benchmark_chain_id is not None:
            bt_sales = sales_df.filter(pl.col("chain_id") == benchmark_chain_id)
            bt_outlets = outlets_df.filter(pl.col("chain_id") == benchmark_chain_id)
            bt_items = items_df.filter(pl.col("chain_id") == benchmark_chain_id)
        else:
            bt_sales, bt_outlets, bt_items = sales_df, outlets_df, items_df

        report = run_rolling_backtest(
            sales_df=bt_sales,
            outlets_df=bt_outlets,
            items_df=bt_items,
            end_date=eval_end_date,
            weather_df=weather_df,
            n_folds=n_folds,
            seed=seed,
            train_final_lgbm=(benchmark_chain_id is None),
        )

        # Fit final LightGBM bundle across all active chains using only trailing 180d history
        final_bundle = report.final_lgbm_bundle
        if final_bundle is None:
            lookback_start = cutoff_utc - timedelta(days=180)
            sales_hourly = normalize_sales_hourly(
                sales_df.filter((pl.col("ts") >= lookback_start) & (pl.col("ts") < cutoff_utc))
            )
            first_origin = eval_end_date - timedelta(days=126)
            origins: list[datetime] = []
            cur = first_origin
            while cur <= eval_end_date:
                origins.append(datetime.combine(cur, time(0, 30), tzinfo=MYT_TZ).astimezone(UTC_TZ))
                cur += timedelta(days=7)
            train_pool = build_training_frame(
                sales_df=sales_hourly,
                outlets_df=outlets_df,
                items_df=items_df,
                origin_cutoffs=origins,
                horizon_hours=168,
                weather_df=weather_df,
            ).filter(pl.col("ts") < cutoff_utc)
            if not train_pool.is_empty():
                final_bundle = train_lgbm_quantile(train_df=train_pool, seed=seed, n_estimators=75)

        registry = SisaMLflowRegistry(
            tracking_uri=mlflow_uri,
            experiment_name=experiment_name,
            allow_local_fallback=allow_local_mlflow_fallback,
        )

        version_map = {
            "seasonal_naive": ("seasonal_naive_v1.0.0", "SeasonalNaive (168h)"),
            "ets": ("ets_mstl_v1.4.0", "AutoETS (24h)"),
            "lgbm_quantile": (lgbm_version_id, "LightGBM Quantile v2.5"),
        }

        mlflow_results: dict[str, MLflowLogResult] = {}
        for algo, (ver_id, _) in version_map.items():
            mlflow_results[algo] = registry.log_model_run(
                algorithm=algo,
                model_version_id=ver_id,
                report=report,
                chain_scope=chain_scope,
                lgbm_bundle=final_bundle if algo == "lgbm_quantile" else None,
            )

        sn_metrics = report.models["seasonal_naive"].metrics
        lgbm_metrics = report.models["lgbm_quantile"].metrics
        # SeasonalNaive starts as initial champion; LightGBM promotes only if WAPE & gates pass
        promoted_lgbm = bool(
            (lgbm_metrics.wape < sn_metrics.wape) and report.promotion_decision.eligible
        )
        champion_algo = "lgbm_quantile" if promoted_lgbm else "seasonal_naive"
        champion_model_id = version_map[champion_algo][0]

        span.set_attribute("sisa.champion_model_id", champion_model_id)
        span.set_attribute("sisa.lgbm_wape", round(lgbm_metrics.wape, 4))

        outlet_metrics_payload = {
            oid: {"wape": round(m.wape, 4), "bias": round(m.bias, 4)}
            for oid, m in report.outlet_metrics.items()
        }
        feature_drift_psi_payload = {
            feat: round(float(psi_val), 6) for feat, psi_val in report.feature_drift_psi.items()
        }

        # Emit Prometheus gauges for outlet accuracy/bias and feature/model drift PSI
        record_ml_observability_metrics(
            chain_id=benchmark_chain_id or chain_scope,
            model_version_id=champion_model_id,
            outlet_metrics=report.outlet_metrics,
            feature_drift_psi=report.feature_drift_psi,
            drift_points=report.drift,
        )

        trained_at = datetime.now(UTC_TZ)
        folds_payload = [
            {
                "fold": f.fold,
                "fold_origin_date": f.fold_origin_date,
                "seasonal_naive_wape": f.seasonal_naive_wape,
                "ets_wape": f.ets_wape,
                "lgbm_wape": f.lgbm_wape,
                "seasonal_naive_pinball": f.seasonal_naive_pinball,
                "ets_pinball": f.ets_pinball,
                "lgbm_pinball": f.lgbm_pinball,
                "bias": f.bias,
                "coverage_80": f.coverage_80,
            }
            for f in report.folds
        ]
        drift_payload = [
            {
                "fold": d.fold,
                "fold_origin_date": d.fold_origin_date,
                "bias": d.bias,
                "coverage_80": d.coverage_80,
                "psi": d.psi,
            }
            for d in report.drift
        ]

        model_docs: list[dict[str, Any]] = []
        for algo in ("seasonal_naive", "ets", "lgbm_quantile"):
            ver_id, display_name = version_map[algo]
            m = report.models[algo].metrics
            ml_res = mlflow_results[algo]
            if algo == champion_algo:
                status = "champion"
                promoted_at: datetime | None = trained_at
                promoted_by: str | None = "sisa_bootstrap"
            elif algo == "lgbm_quantile":
                status = "challenger"
                promoted_at = None
                promoted_by = None
            else:
                status = "archived"
                promoted_at = None
                promoted_by = None

            model_docs.append(
                {
                    "model_version_id": ver_id,
                    "chain_id": chain_scope,
                    "name": display_name,
                    "algorithm": algo,
                    "mlflow_run_id": ml_res.run_id,
                    "artifact_uri": ml_res.artifact_uri,
                    "feature_schema_version": FEATURE_SCHEMA_VERSION,
                    "trained_at": trained_at,
                    "backtest_window": {
                        "start_date": report.start_date,
                        "end_date": report.end_date,
                        "folds": report.n_folds,
                    },
                    "wape": round(m.wape, 4),
                    "bias": round(m.bias, 4),
                    "pinball_loss": round(m.pinball_loss, 4),
                    "metrics_detail": {
                        "pinball_p10": round(m.pinball_p10, 4),
                        "pinball_p50": round(m.pinball_p50, 4),
                        "pinball_p90": round(m.pinball_p90, 4),
                        "coverage_80": round(m.coverage_80, 4),
                    },
                    "status": status,
                    "promoted_at": promoted_at,
                    "promoted_by": promoted_by,
                    "backtest_folds": folds_payload,
                    "drift_series": drift_payload,
                    "outlet_metrics": outlet_metrics_payload,
                    "feature_drift_psi": feature_drift_psi_payload,
                }
            )

        return TrainingAndBacktestResult(
            report=report,
            mlflow_results=mlflow_results,
            model_version_docs=model_docs,
            champion_model_id=champion_model_id,
            champion_algorithm=champion_algo,
            promoted_lgbm=promoted_lgbm,
            lgbm_bundle=final_bundle,
        )


# --- MongoDB Seed & Model Persistence Helpers ---
def _persist_models_with_promotion_order(
    db: Any,
    model_docs: list[dict[str, Any]],
    chain_scope: str,
    promoted_lgbm: bool,
) -> None:
    """Persist seasonal_naive as initial champion, then promote lgbm_quantile if eligible."""
    docs_by_algo = {doc["algorithm"]: dict(doc) for doc in model_docs}
    sn_doc = docs_by_algo["seasonal_naive"]
    ets_doc = docs_by_algo["ets"]
    lgbm_doc = docs_by_algo["lgbm_quantile"]

    # Step 1: Archive any existing champion before setting seasonal_naive as initial champion
    db["model_versions"].update_many(
        {"chain_id": chain_scope, "status": "champion"},
        {"$set": {"status": "archived"}},
    )

    sn_initial = dict(sn_doc)
    sn_initial["status"] = "champion"
    sn_initial["promoted_at"] = sn_doc["trained_at"]
    sn_initial["promoted_by"] = "sisa_bootstrap_initial"

    ets_initial = dict(ets_doc)
    ets_initial["status"] = "archived"

    lgbm_initial = dict(lgbm_doc)
    lgbm_initial["status"] = "challenger"
    lgbm_initial["promoted_at"] = None
    lgbm_initial["promoted_by"] = None

    for doc in (sn_initial, ets_initial, lgbm_initial):
        db["model_versions"].update_one(
            {"chain_id": chain_scope, "model_version_id": doc["model_version_id"]},
            {"$set": doc},
            upsert=True,
        )

    # Step 2: Conditionally promote LightGBM only if WAPE & all 5 gates pass
    if promoted_lgbm:
        db["model_versions"].update_many(
            {"chain_id": chain_scope, "status": "champion"},
            {"$set": {"status": "archived"}},
        )
        db["model_versions"].update_one(
            {"chain_id": chain_scope, "model_version_id": lgbm_doc["model_version_id"]},
            {
                "$set": {
                    "status": "champion",
                    "promoted_at": lgbm_doc["promoted_at"] or datetime.now(UTC_TZ),
                    "promoted_by": "sisa_bootstrap",
                }
            },
        )


def _derive_drivers(row: dict[str, Any]) -> list[str]:
    """Derive human-readable demand drivers from engineered feature flags."""
    drivers: list[str] = []
    hour = int(row["hour_of_day"])
    if int(row.get("is_buka_puasa_peak", 0)) == 1:
        drivers.append("Ramadan Buka Puasa")
    elif int(row.get("is_pre_buka_tapau_surge", 0)) == 1:
        drivers.append("Ramadan Tapau Surge")
    elif int(row.get("is_ramadan_daytime_fast", 0)) == 1:
        drivers.append("Ramadan Daytime Fast")
    elif 6 <= hour <= 9:
        drivers.append("Morning Rush")
    elif 12 <= hour <= 13:
        drivers.append("Lunch Peak")
    elif 15 <= hour <= 17:
        drivers.append("Minum Petang")
    elif 19 <= hour <= 22:
        drivers.append("Evening Supper")

    if int(row.get("is_national_holiday", 0)) == 1 or int(row.get("is_state_holiday", 0)) == 1:
        drivers.append("Public Holiday")
    elif int(row.get("is_weekend", 0)) == 1:
        drivers.append("Weekend Surge")
    if int(row.get("is_heavy_rain", 0)) == 1:
        drivers.append("Heavy Rain")
    elif int(row.get("is_rain", 0)) == 1:
        drivers.append("Light Rain")
    if int(row.get("is_school_holiday", 0)) == 1:
        drivers.append("School Holiday")
    if int(row.get("is_payday_window", 0)) == 1:
        drivers.append("Payday Window")
    return drivers[:3] if drivers else ["Baseline Service"]


def _item_to_camel(item: dict[str, Any]) -> dict[str, Any]:
    """Serialize internal item dictionary to camelCase MenuItem JSON for Redis."""
    updated = item["updated_at"]
    updated_iso = (
        updated.astimezone(MYT_TZ).isoformat() if isinstance(updated, datetime) else str(updated)
    )
    return {
        "itemId": item["item_id"],
        "chainId": item["chain_id"],
        "skuCode": item["sku_code"],
        "name": item["name"],
        "category": item["category"],
        "station": item["station"],
        "unit": item["unit"],
        "unitWeightKg": float(item["unit_weight_kg"]),
        "batchSize": int(item["batch_size"]),
        "shelfLifeHours": int(item["shelf_life_hours"]),
        "unitCostMyr": float(item["unit_cost_myr"]),
        "sellingPriceMyr": float(item["selling_price_myr"]),
        "disposalCostMyr": float(item["disposal_cost_myr"]),
        "salvageValueMyr": float(item["salvage_value_myr"]),
        "marginCuMyr": float(item["margin_cu_myr"]),
        "wasteCostCoMyr": float(item["waste_cost_co_myr"]),
        "criticalRatio": float(item["critical_ratio"]),
        "posAliases": list(item["pos_aliases"]),
        "outletOverrides": dict(item.get("outlet_overrides", {})),
        "isActive": bool(item.get("is_active", True)),
        "updatedAt": updated_iso,
    }


def _to_utc_dt(val: datetime) -> datetime:
    """Normalize naive or tz-aware datetime to UTC."""
    return val.replace(tzinfo=UTC_TZ) if val.tzinfo is None else val.astimezone(UTC_TZ)


def _seed_sales_if_needed(
    db: Any, sales_df: pl.DataFrame, chain_ids: list[str]
) -> tuple[int, bool]:
    """Insert 730-day synthetic sales and top up stale date gaps idempotently."""
    total_inserted = 0
    had_existing_sales = False
    ingested_at = datetime.now(UTC_TZ)
    sales_col = db["sales"]

    for chain_id in chain_ids:
        existing_sales = sales_col.count_documents({"meta.chain_id": chain_id}, limit=1)
        marker = db["job_runs"].find_one({"chain_id": chain_id, "business_date": "bootstrap_seed"})
        sub = sales_df.filter(pl.col("chain_id") == chain_id).with_columns(
            pl.col("ts").dt.strftime("%Y%m%dT%H").alias("_ts_tag")
        )
        existing_keys: set[tuple[str, str, datetime]] = set()

        if existing_sales > 0:
            had_existing_sales = True
            if marker is None:
                db["job_runs"].update_one(
                    {"chain_id": chain_id, "business_date": "bootstrap_seed"},
                    {
                        "$set": {
                            "chain_id": chain_id,
                            "business_date": "bootstrap_seed",
                            "status": "completed",
                            "finished_at": ingested_at,
                        }
                    },
                    upsert=True,
                )
            if not hasattr(sales_col, "aggregate"):
                continue

            # Detect stale seeded history when container volume spans a later wall-clock date
            max_seed_rows = list(
                sales_col.aggregate(
                    [
                        {"$match": {"meta.chain_id": chain_id, "pos_tx_id": {"$regex": "^seed_"}}},
                        {"$group": {"_id": None, "max_ts": {"$max": "$ts"}}},
                    ]
                )
            )
            max_seed_raw = max_seed_rows[0].get("max_ts") if max_seed_rows else None
            if max_seed_raw is None:
                continue
            max_seed_ts = _to_utc_dt(max_seed_raw)
            sub = sub.filter(pl.col("ts") > max_seed_ts)
            if sub.is_empty():
                continue

            # Skip (outlet, item, ts) buckets already populated by live CSV/webhook uploads
            for doc in sales_col.find(
                {"meta.chain_id": chain_id, "ts": {"$gt": max_seed_ts}},
                {"meta": 1, "ts": 1},
            ):
                meta = doc.get("meta") or {}
                ts_raw = doc.get("ts")
                if isinstance(ts_raw, datetime):
                    existing_keys.add(
                        (
                            str(meta.get("outlet_id", "")),
                            str(meta.get("item_id", "")),
                            _to_utc_dt(ts_raw),
                        )
                    )

        outlets_col = sub["outlet_id"].to_list()
        items_col = sub["item_id"].to_list()
        ts_col = sub["ts"].to_list()
        ts_tag_col = sub["_ts_tag"].to_list()
        bdate_col = sub["business_date"].to_list()
        hour_col = sub["hour_myt"].to_list()
        units_col = sub["units_sold"].to_list()
        rev_col = sub["gross_revenue_myr"].to_list()

        batch: list[dict[str, Any]] = []
        for out_id, itm_id, ts_val, ts_tag, bdate_str, h_myt, units, rev in zip(
            outlets_col,
            items_col,
            ts_col,
            ts_tag_col,
            bdate_col,
            hour_col,
            units_col,
            rev_col,
            strict=True,
        ):
            if existing_keys and (out_id, itm_id, _to_utc_dt(ts_val)) in existing_keys:
                continue
            batch.append(
                {
                    "ts": ts_val,
                    "meta": {
                        "chain_id": chain_id,
                        "outlet_id": out_id,
                        "item_id": itm_id,
                    },
                    "business_date": bdate_str,
                    "hour_myt": int(h_myt),
                    "units_sold": int(units),
                    "gross_revenue_myr": Decimal128(f"{rev:.2f}"),
                    "event_type": "sale",
                    "source": "csv",
                    "pos_tx_id": f"seed_{out_id}_{itm_id}_{ts_tag}",
                    "ingested_at": ingested_at,
                }
            )
            if len(batch) >= 10_000:
                sales_col.insert_many(batch, ordered=False)
                total_inserted += len(batch)
                batch.clear()

        if batch:
            sales_col.insert_many(batch, ordered=False)
            total_inserted += len(batch)

        db["job_runs"].update_one(
            {"chain_id": chain_id, "business_date": "bootstrap_seed"},
            {
                "$set": {
                    "chain_id": chain_id,
                    "business_date": "bootstrap_seed",
                    "status": "completed",
                    "finished_at": ingested_at,
                }
            },
            upsert=True,
        )

    return (total_inserted, had_existing_sales)


def _load_recent_sales_40d(
    db: Any,
    chain_ids: list[str],
    cutoff_ts: datetime,
) -> pl.DataFrame | None:
    """Aggregate net hourly MongoDB sales over the last 40 days when available."""
    sales_col = db["sales"]
    if not hasattr(sales_col, "aggregate"):
        return None
    lookback_start = cutoff_ts - timedelta(days=40)
    docs = list(
        sales_col.aggregate(
            [
                {
                    "$match": {
                        "meta.chain_id": {"$in": chain_ids},
                        "ts": {"$gte": lookback_start, "$lt": cutoff_ts},
                    }
                },
                {
                    "$group": {
                        "_id": {
                            "chain_id": "$meta.chain_id",
                            "outlet_id": "$meta.outlet_id",
                            "item_id": "$meta.item_id",
                            "ts": "$ts",
                        },
                        "units_sold": {"$sum": "$units_sold"},
                    }
                },
            ]
        )
    )
    if not docs:
        return None
    rows = [
        {
            "chain_id": str(d["_id"]["chain_id"]),
            "outlet_id": str(d["_id"]["outlet_id"]),
            "item_id": str(d["_id"]["item_id"]),
            "ts": (
                d["_id"]["ts"].replace(tzinfo=UTC_TZ)
                if d["_id"]["ts"].tzinfo is None
                else d["_id"]["ts"].astimezone(UTC_TZ)
            ),
            "units_sold": float(d["units_sold"]),
        }
        for d in docs
    ]
    return pl.DataFrame(rows).with_columns(pl.col("ts").cast(pl.Datetime("us", "UTC")))


# --- Phase 5 Dev-Gated Multi-Chain Auth & Webhook Seeding (Decoupled from app.*) ---
_WEBHOOK_ENC_DOMAIN = b"sisa:v1:webhook:enc"
_WEBHOOK_MAC_DOMAIN = b"sisa:v1:webhook:mac"


def _encrypt_webhook_secret_v1(plaintext_secret: str, master_key: str) -> str:
    """Encrypt a webhook secret into v1:... CTR-XOR + HMAC-SHA256 format (no chain_id AAD)."""
    master_bytes = master_key.encode("utf-8")
    enc_key = hmac.new(master_bytes, _WEBHOOK_ENC_DOMAIN, hashlib.sha256).digest()
    mac_key = hmac.new(master_bytes, _WEBHOOK_MAC_DOMAIN, hashlib.sha256).digest()
    nonce = os.urandom(16)
    pt_bytes = plaintext_secret.encode("utf-8")

    ciphertext = bytearray(len(pt_bytes))
    counter = 0
    offset = 0
    while offset < len(pt_bytes):
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunk_len = min(len(block), len(pt_bytes) - offset)
        for i in range(chunk_len):
            ciphertext[offset + i] = pt_bytes[offset + i] ^ block[i]
        offset += chunk_len
        counter += 1

    ct_bytes = bytes(ciphertext)
    tag = hmac.new(mac_key, b"v1" + nonce + ct_bytes, hashlib.sha256).digest()
    blob = base64.urlsafe_b64encode(nonce + ct_bytes + tag).decode("ascii")
    return f"v1:{blob}"


def _seed_security_dev_fixtures(db: Any) -> None:
    """Seed non-prod demo users and encrypted webhook_credentials for both chains."""
    app_env = os.environ.get("APP_ENV", "development").strip().lower()
    enable_demo_raw = os.environ.get("ENABLE_DEMO_LOGIN", "true").strip().lower()
    if app_env == "production" or enable_demo_raw in ("false", "0", "no"):
        logger.info("Skipping demo user and dev webhook credential seeding (APP_ENV=%s)", app_env)
        return

    demo_password = os.environ.get("DEMO_USER_PASSWORD") or "dev-only-sisa-demo-password"
    master_key = os.environ.get("WEBHOOK_MASTER_KEY") or "dev-only-change-me-webhook-master-key-32b"
    now_utc = datetime.now(UTC_TZ)
    password_hasher = PasswordHash.recommended()

    seeded_users: tuple[dict[str, Any], ...] = (
        # Chain A: Kopi Kawan
        {
            "user_id": "usr_hq_mei",
            "chain_id": "chn_kopi_kawan",
            "email": "meiling@kopikawan.my",
            "full_name": "Mei Ling Tan",
            "display_initials": "ML",
            "role": "hq_ops",
            "outlet_ids": [],
        },
        {
            "user_id": "usr_sup_ali",
            "chain_id": "chn_kopi_kawan",
            "email": "ali@kopikawan.my",
            "full_name": "Ali Rahman",
            "display_initials": "AR",
            "role": "supervisor",
            "outlet_ids": ["out_bangsar_01", "out_ss2_05"],
        },
        {
            "user_id": "usr_ds_admin",
            "chain_id": "chn_kopi_kawan",
            "email": "farid@kopikawan.my",
            "full_name": "Farid Hakim",
            "display_initials": "FH",
            "role": "ds_admin",
            "outlet_ids": [],
        },
        # Chain B: Mamak Maju
        {
            "user_id": "usr_mmj_hq",
            "chain_id": "chn_mamak_maju",
            "email": "hq@mamakmaju.my",
            "full_name": "Mamak HQ Ops",
            "display_initials": "MH",
            "role": "hq_ops",
            "outlet_ids": [],
        },
        {
            "user_id": "usr_mmj_sup",
            "chain_id": "chn_mamak_maju",
            "email": "sup@mamakmaju.my",
            "full_name": "Mamak Supervisor",
            "display_initials": "MS",
            "role": "supervisor",
            "outlet_ids": ["out_mamak_kl_01"],
        },
        {
            "user_id": "usr_mmj_ds",
            "chain_id": "chn_mamak_maju",
            "email": "ds@mamakmaju.my",
            "full_name": "Mamak DS Admin",
            "display_initials": "MD",
            "role": "ds_admin",
            "outlet_ids": [],
        },
    )

    user_ops = [
        UpdateOne(
            {"chain_id": u["chain_id"], "user_id": u["user_id"]},
            {
                "$set": {
                    **u,
                    "password_hash": password_hasher.hash(demo_password),
                    "is_active": True,
                    "updated_at": now_utc,
                },
                "$setOnInsert": {"created_at": now_utc},
            },
            upsert=True,
        )
        for u in seeded_users
    ]
    if user_ops:
        db["users"].bulk_write(user_ops, ordered=False)

    wh_key_a = os.environ.get("SISA_WEBHOOK_KEY_ID_A") or "whk_chn_kopi_kawan_dev"
    wh_sec_a = os.environ.get("SISA_WEBHOOK_SECRET_A") or "dev-only-webhook-secret-chn-kopi-kawan"
    wh_key_b = os.environ.get("SISA_WEBHOOK_KEY_ID_B") or "whk_chn_mamak_maju_dev"
    wh_sec_b = os.environ.get("SISA_WEBHOOK_SECRET_B") or "dev-only-webhook-secret-chn-mamak-maju"

    webhook_ops = [
        UpdateOne(
            {"chain_id": cid, "key_id": key_id},
            {
                "$set": {
                    "chain_id": cid,
                    "key_id": key_id,
                    "secret_ciphertext": _encrypt_webhook_secret_v1(secret, master_key),
                    "is_active": True,
                },
                "$setOnInsert": {"created_at": now_utc},
            },
            upsert=True,
        )
        for cid, key_id, secret in (
            ("chn_kopi_kawan", wh_key_a, wh_sec_a),
            ("chn_mamak_maju", wh_key_b, wh_sec_b),
        )
    ]
    db["webhook_credentials"].bulk_write(webhook_ops, ordered=False)


# --- Main Bootstrap Pipeline ---
def run_bootstrap(
    mongo_uri: str | None = None,
    redis_url: str | None = None,
    mlflow_uri: str | None = None,
    days: int = 730,
    seed: int = 42,
    reference_date: date | None = None,
    folds: int | None = None,
    mongo_db: Any | None = None,
    redis_client: Any | None = None,
) -> BootstrapSummary:
    """Idempotently seed 730d synthetic data, backtest, train, forecast, and warm Redis."""
    resolved_mongo = mongo_uri or os.environ.get("MONGO_URI") or "mongodb://mongo:27017"
    resolved_db_name = os.environ.get("MONGO_DB") or "sisa"
    resolved_redis = redis_url or os.environ.get("REDIS_URL") or "redis://redis:6379/0"
    resolved_mlflow = mlflow_uri or os.environ.get("MLFLOW_TRACKING_URI") or "http://mlflow:5000"
    resolved_exp = os.environ.get("MLFLOW_EXPERIMENT_NAME") or "sisa-forecasting"
    resolved_folds = folds or int(os.environ.get("SISA_BOOTSTRAP_FOLDS", "8"))

    if reference_date is not None:
        ref_date = reference_date
    elif env_date := os.environ.get("SISA_BOOTSTRAP_DATE"):
        ref_date = date.fromisoformat(env_date)
    else:
        ref_date = datetime.now(MYT_TZ).date()

    hist_end_date = ref_date - timedelta(days=1)
    cutoff_ts = datetime.combine(ref_date, time(0, 30), tzinfo=MYT_TZ).astimezone(UTC_TZ)
    run_date_str = ref_date.isoformat()

    owned_mongo_client: MongoClient[dict[str, Any]] | None = None
    owned_redis_client: Redis | None = None

    try:
        if mongo_db is None:
            owned_mongo_client = MongoClient(resolved_mongo, serverSelectionTimeoutMS=10_000)
            db: Any = owned_mongo_client[resolved_db_name]
        else:
            db = mongo_db

        if redis_client is None:
            owned_redis_client = Redis.from_url(resolved_redis, decode_responses=True)
            rds: Any = owned_redis_client
        else:
            rds = redis_client

        # Step 1: Idempotent MongoDB 7 collection & index creation
        ensure_collections_and_indexes_sync(db)

        # Step 2: Deterministic 730d synthetic multi-tenant dataset
        dataset = generate_synthetic_dataset(days=days, seed=seed, end_date=hist_end_date)

        # Step 3: Upsert outlets, items, waste_logs, and 730d sales
        outlet_ops = [
            UpdateOne(
                {"chain_id": doc["chain_id"], "outlet_id": doc["outlet_id"]},
                {"$set": doc},
                upsert=True,
            )
            for doc in dataset.outlets
        ]
        if outlet_ops:
            db["outlets"].bulk_write(outlet_ops, ordered=False)

        item_ops = []
        for raw_item in dataset.items:
            doc = dict(raw_item)
            doc["unit_weight_kg"] = _dec(float(doc["unit_weight_kg"]), 3)
            for money_field in (
                "unit_cost_myr",
                "selling_price_myr",
                "disposal_cost_myr",
                "salvage_value_myr",
                "margin_cu_myr",
                "waste_cost_co_myr",
            ):
                doc[money_field] = _dec(float(doc[money_field]), 2)
            item_ops.append(
                UpdateOne(
                    {"chain_id": doc["chain_id"], "item_id": doc["item_id"]},
                    {"$set": doc},
                    upsert=True,
                )
            )
        if item_ops:
            db["items"].bulk_write(item_ops, ordered=False)

        waste_ops = []
        for raw_waste in dataset.waste_logs:
            w_doc = dict(raw_waste)
            w_doc["unit_cost_myr_snapshot"] = _dec(float(w_doc["unit_cost_myr_snapshot"]), 2)
            w_doc["myr_loss"] = _dec(float(w_doc["myr_loss"]), 2)
            waste_ops.append(
                UpdateOne(
                    {"chain_id": w_doc["chain_id"], "waste_log_id": w_doc["waste_log_id"]},
                    {"$set": w_doc},
                    upsert=True,
                )
            )
        if waste_ops:
            db["waste_logs"].bulk_write(waste_ops, ordered=False)

        chain_ids = sorted({str(o["chain_id"]) for o in dataset.outlets})
        sales_inserted, had_existing_sales = _seed_sales_if_needed(db, dataset.sales_df, chain_ids)
        _seed_security_dev_fixtures(db)

        # Step 4: Backtest, MLflow logging & conditional champion promotion
        train_res = run_training_and_backtest(
            sales_df=dataset.sales_df,
            outlets_df=dataset.outlets_df,
            items_df=dataset.items_df,
            cutoff_ts=cutoff_ts,
            mlflow_uri=resolved_mlflow,
            weather_df=dataset.weather_df,
            n_folds=resolved_folds,
            seed=seed,
            chain_scope="__global__",
            benchmark_chain_id="chn_kopi_kawan",
            experiment_name=resolved_exp,
            allow_local_mlflow_fallback=True,
        )
        _persist_models_with_promotion_order(
            db=db,
            model_docs=train_res.model_version_docs,
            chain_scope="__global__",
            promoted_lgbm=train_res.promoted_lgbm,
        )

        # Step 5: Generate 7-day (168h) forecasts & Day-1 prep_tasks for both chains
        recent_sales_40d = (
            _load_recent_sales_40d(db, chain_ids, cutoff_ts) if had_existing_sales else None
        )
        if recent_sales_40d is None:
            recent_sales_40d = dataset.sales_df.filter(
                pl.col("ts") >= (cutoff_ts - timedelta(days=40))
            )
        horizon_features = build_feature_frame(
            sales_df=recent_sales_40d,
            outlets_df=dataset.outlets_df,
            items_df=dataset.items_df,
            cutoff_ts=cutoff_ts,
            horizon_hours=168,
            weather_df=dataset.weather_df,
        )
        if train_res.champion_algorithm == "lgbm_quantile" and train_res.lgbm_bundle is not None:
            pred_df = predict_lgbm_quantile(
                train_res.lgbm_bundle,
                horizon_features,
                model_name=train_res.champion_algorithm,
            )
        else:
            pred_df = forecast_seasonal_naive(
                sales_df=recent_sales_40d,
                outlets_df=dataset.outlets_df,
                items_df=dataset.items_df,
                cutoff_ts=cutoff_ts,
                horizon_hours=168,
            )

        # Build last_week_actual from lag_168h already in horizon_features (zero leakage!)
        joined_fc = horizon_features.select(
            [
                "chain_id",
                "outlet_id",
                "item_id",
                "ts",
                "hour_of_day",
                "lag_168h",
                "is_national_holiday",
                "is_state_holiday",
                "is_weekend",
                "is_rain",
                "is_heavy_rain",
                "is_school_holiday",
                "is_payday_window",
                "is_ramadan_daytime_fast",
                "is_pre_buka_tapau_surge",
                "is_buka_puasa_peak",
            ]
        ).join(
            pred_df.select(["chain_id", "outlet_id", "item_id", "ts", "p10", "p50", "p90"]),
            on=["chain_id", "outlet_id", "item_id", "ts"],
            how="inner",
        )

        items_lookup = {(str(i["chain_id"]), str(i["item_id"])): i for i in dataset.items}
        outlets_lookup = {(str(o["chain_id"]), str(o["outlet_id"])): o for o in dataset.outlets}
        generated_at = datetime.now(UTC_TZ)
        generated_myt_iso = generated_at.astimezone(MYT_TZ).isoformat()

        target_dates = [(ref_date + timedelta(days=d)).isoformat() for d in range(7)]
        for cid in chain_ids:
            db["forecasts"].update_many(
                {
                    "chain_id": cid,
                    "target_date": {"$in": target_dates},
                    "run_date": {"$ne": run_date_str},
                },
                {"$set": {"is_active": False}},
            )

        forecast_ops: list[UpdateOne] = []
        prep_task_ops: list[UpdateOne] = []
        # Store camelCase forecast series & today prep tasks for Redis warmup
        redis_fc_series: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        redis_today_tasks: dict[tuple[str, str], list[dict[str, Any]]] = {}
        redis_prep_state: dict[tuple[str, str], dict[str, str]] = {}

        # Group by (chain_id, outlet_id, item_id) using MYT calendar date for 24h day buckets
        joined_fc = joined_fc.with_columns(
            pl.col("ts")
            .dt.convert_time_zone("Asia/Kuala_Lumpur")
            .dt.date()
            .cast(pl.String)
            .alias("target_date")
        ).sort(["chain_id", "outlet_id", "item_id", "ts"])

        for (cid_raw, oid_raw, iid_raw), group_df in joined_fc.group_by(
            ["chain_id", "outlet_id", "item_id"], maintain_order=True
        ):
            cid, oid, iid = str(cid_raw), str(oid_raw), str(iid_raw)
            item = items_lookup[(cid, iid)]
            outlet = outlets_lookup[(cid, oid)]
            overrides = item.get("outlet_overrides", {}).get(oid, {})
            selling_price = float(overrides.get("selling_price_myr", item["selling_price_myr"]))
            unit_cost = float(overrides.get("unit_cost_myr", item["unit_cost_myr"]))
            disposal_cost = float(overrides.get("disposal_cost_myr", item["disposal_cost_myr"]))
            salvage_val = float(overrides.get("salvage_value_myr", item["salvage_value_myr"]))
            batch_size = int(overrides.get("batch_size", item["batch_size"]))
            shelf_life = int(item["shelf_life_hours"])

            econ = compute_newsvendor_metrics(selling_price, unit_cost, disposal_cost, salvage_val)
            cr_used = econ.critical_ratio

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
                p10_v = round(float(r["p10"]), 2)
                p50_v = round(float(r["p50"]), 2)
                p90_v = round(float(r["p90"]), 2)
                lw_raw = r["lag_168h"]
                lw_val = round(float(lw_raw), 2) if lw_raw is not None else None
                drivers = _derive_drivers(r)

                hour_mongo = {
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
                by_date.setdefault(tdate_str, []).append(hour_mongo)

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

                # Seed Day-1 prep_tasks for key prep wave hours (6, 8, 12, 15)
                if tdate_str == run_date_str and hh in (6, 8, 12, 15) and rec_qty > 0:
                    task_id = f"tsk_{oid}_{iid}_{hh:02d}"
                    is_done = oid == "out_bangsar_01" and hh == 6
                    status = "completed" if is_done else "pending"
                    actual_prepped = int(rec_qty) if is_done else None
                    updated_at_dt = (
                        datetime.combine(ref_date, time(5, 12), tzinfo=MYT_TZ).astimezone(UTC_TZ)
                        if is_done
                        else generated_at
                    )
                    expires_task = datetime.combine(
                        ref_date + timedelta(days=90), time(0, 0), tzinfo=MYT_TZ
                    ).astimezone(UTC_TZ)

                    # Omit idempotency_key so sparse/partial string unique index never collides
                    prep_task_ops.append(
                        UpdateOne(
                            {
                                "chain_id": cid,
                                "outlet_id": oid,
                                "business_date": run_date_str,
                                "task_id": task_id,
                            },
                            {
                                "$set": {
                                    "task_id": task_id,
                                    "chain_id": cid,
                                    "outlet_id": oid,
                                    "business_date": run_date_str,
                                    "item_id": iid,
                                    "station": item["station"],
                                    "hour": hh,
                                    "status": status,
                                    "actual_prepped_qty": actual_prepped,
                                    "updated_by": "usr_sup_ali" if is_done else "sisa_bootstrap",
                                    "updated_at": updated_at_dt,
                                    "expires_at": expires_task,
                                }
                            },
                            upsert=True,
                        )
                    )

                    task_camel = {
                        "taskId": task_id,
                        "outletId": oid,
                        "itemId": iid,
                        "itemName": item["name"],
                        "station": item["station"],
                        "hour": hh,
                        "recommendedPrepQty": int(rec_qty),
                        "p10": p10_v,
                        "p50": p50_v,
                        "p90": p90_v,
                        "criticalRatio": cr_used,
                        "drivers": drivers,
                        "status": status,
                        "actualPreppedQty": actual_prepped,
                        "updatedAt": updated_at_dt.astimezone(MYT_TZ).isoformat()
                        if is_done
                        else None,
                    }
                    redis_today_tasks.setdefault((cid, oid), []).append(task_camel)
                    if is_done:
                        redis_prep_state.setdefault((cid, oid), {})[task_id] = json.dumps(
                            {
                                "status": status,
                                "actualPreppedQty": actual_prepped,
                                "updatedAt": updated_at_dt.astimezone(MYT_TZ).isoformat(),
                            }
                        )

            redis_fc_series[(cid, oid, iid)] = series_camel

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
                            "chain_id": cid,
                            "outlet_id": oid,
                            "target_date": tdate_str,
                            "item_id": iid,
                            "run_date": run_date_str,
                        },
                        {
                            "$set": {
                                "chain_id": cid,
                                "outlet_id": oid,
                                "item_id": iid,
                                "station": item["station"],
                                "target_date": tdate_str,
                                "run_date": run_date_str,
                                "horizon_day": h_day,
                                "is_active": True,
                                "model_version_id": train_res.champion_model_id,
                                "critical_ratio_used": cr_used,
                                "generated_at": generated_at,
                                "expires_at": expires_fc,
                                "hours": hours_bucket,
                                "outlet_code": outlet["code"],
                            }
                        },
                        upsert=True,
                    )
                )

        if forecast_ops:
            for idx in range(0, len(forecast_ops), 500):
                db["forecasts"].bulk_write(forecast_ops[idx : idx + 500], ordered=False)

        if prep_task_ops:
            for idx in range(0, len(prep_task_ops), 500):
                db["prep_tasks"].bulk_write(prep_task_ops[idx : idx + 500], ordered=False)

        # Step 6: Warm Redis 7 caches matching web/src/types/domain.ts camelCase payloads
        jitter_rng = random.Random(seed)
        fc_ver = generated_at.strftime("%Y%m%dT%H%MZ")
        freshness_payload = {
            "status": "READY",
            "sourceRunDate": run_date_str,
            "generatedAtMyt": generated_myt_iso,
            "banner": None,
        }
        freshness_json = json.dumps(freshness_payload)

        for cid in chain_ids:
            rds.set(f"sisa:v1:fc_ver:{cid}:{run_date_str}", fc_ver, ex=172800)
            rds.set(f"sisa:v1:fc_status:{cid}:{run_date_str}", freshness_json, ex=172800)

            settings_ver_key = f"sisa:v1:settings_ver:{cid}"
            if rds.get(settings_ver_key) is None:
                rds.set(settings_ver_key, "1")
            s_ver = str(rds.get(settings_ver_key) or "1")
            chain_items_camel = [
                _item_to_camel(it) for it in dataset.items if str(it["chain_id"]) == cid
            ]
            rds.set(
                f"sisa:v1:items:{cid}:v{s_ver}",
                json.dumps(chain_items_camel),
                ex=21600 + jitter_rng.randint(0, 600),
            )

            chain_outlets = [o for o in dataset.outlets if str(o["chain_id"]) == cid]
            for outlet in chain_outlets:
                oid = str(outlet["outlet_id"])
                tasks_list = sorted(
                    redis_today_tasks.get((cid, oid), []),
                    key=lambda t: (int(t["hour"]), str(t["station"]), str(t["itemId"])),
                )
                today_payload = {
                    "outletId": oid,
                    "businessDate": run_date_str,
                    "timezone": "Asia/Kuala_Lumpur",
                    "modelVersionId": train_res.champion_model_id,
                    "isFallback": False,
                    "freshness": freshness_payload,
                    "tasks": tasks_list,
                }
                rds.set(
                    f"sisa:v1:today:{cid}:{oid}:{run_date_str}:v{fc_ver}",
                    json.dumps(today_payload),
                    ex=86400 + jitter_rng.randint(0, 1800),
                )

                prep_hash_key = f"sisa:v1:prep_state:{cid}:{oid}:{run_date_str}"
                state_mapping: dict[str, str] = {"_hydrated": "1"}
                state_mapping.update(redis_prep_state.get((cid, oid), {}))
                rds.hset(prep_hash_key, mapping=state_mapping)
                rds.expire(prep_hash_key, 172800)

                for it in dataset.items:
                    if str(it["chain_id"]) != cid:
                        continue
                    iid = str(it["item_id"])
                    fc_payload = {
                        "outletId": oid,
                        "itemId": iid,
                        "timezone": "Asia/Kuala_Lumpur",
                        "modelVersionId": train_res.champion_model_id,
                        "criticalRatio": float(it["critical_ratio"]),
                        "isFallback": False,
                        "freshness": freshness_payload,
                        "points": redis_fc_series.get((cid, oid, iid), []),
                    }
                    rds.set(
                        f"sisa:v1:fc:{cid}:{oid}:{iid}:{run_date_str}:d7:v{fc_ver}",
                        json.dumps(fc_payload),
                        ex=43200 + jitter_rng.randint(0, 900),
                    )

            # Step 7: Record nightly bootstrap job_run per chain
            outlet_metrics_summary = {
                oid: {"wape": round(m.wape, 4), "bias": round(m.bias, 4)}
                for oid, m in train_res.report.outlet_metrics.items()
            }
            feature_drift_summary = {
                feat: round(float(psi_val), 6)
                for feat, psi_val in train_res.report.feature_drift_psi.items()
            }
            db["job_runs"].update_one(
                {"chain_id": cid, "business_date": run_date_str},
                {
                    "$set": {
                        "chain_id": cid,
                        "business_date": run_date_str,
                        "status": "completed",
                        "cutoff_ts": cutoff_ts,
                        "started_at": generated_at,
                        "finished_at": datetime.now(UTC_TZ),
                        "model_version_id": train_res.champion_model_id,
                        "summary": {
                            "sales_inserted": sales_inserted,
                            "forecasts_upserted": len(forecast_ops),
                            "prep_tasks_upserted": len(prep_task_ops),
                            "promoted_lgbm": train_res.promoted_lgbm,
                            "outlet_metrics": outlet_metrics_summary,
                            "feature_drift_psi": feature_drift_summary,
                        },
                    }
                },
                upsert=True,
            )

        sn_wape = train_res.report.models["seasonal_naive"].metrics.wape
        lgbm_wape = train_res.report.models["lgbm_quantile"].metrics.wape

        return BootstrapSummary(
            status="ok",
            days=days,
            seed=seed,
            reference_date=run_date_str,
            mongo_uri=resolved_mongo,
            redis_url=resolved_redis,
            mlflow_uri=resolved_mlflow,
            sales_inserted=sales_inserted,
            forecasts_upserted=len(forecast_ops),
            prep_tasks_upserted=len(prep_task_ops),
            champion_model_id=train_res.champion_model_id,
            lgbm_wape=round(lgbm_wape, 4),
            seasonal_naive_wape=round(sn_wape, 4),
        )
    finally:
        if owned_mongo_client is not None:
            owned_mongo_client.close()
        if owned_redis_client is not None:
            owned_redis_client.close()


# --- CLI Argument Parsing & Entrypoint ---
def main(argv: list[str] | None = None) -> int:
    """Parse CLI options and invoke run_bootstrap."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(description="Sisa ML seed and training bootstrap")
    parser.add_argument(
        "--days",
        type=int,
        default=int(os.getenv("SISA_BOOTSTRAP_DAYS", "730")),
        help="Number of historical synthetic sales days to seed",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=int(os.getenv("SISA_BOOTSTRAP_SEED", "42")),
        help="Deterministic random seed for synthetic generator",
    )
    parser.add_argument(
        "--folds",
        type=int,
        default=int(os.getenv("SISA_BOOTSTRAP_FOLDS", "8")),
        help="Number of weekly rolling-origin backtest folds",
    )
    parser.add_argument(
        "--reference-date",
        type=str,
        default=os.getenv("SISA_BOOTSTRAP_DATE"),
        help="Optional MYT business date YYYY-MM-DD (defaults to today MYT)",
    )
    args = parser.parse_args(argv)
    ref_date = date.fromisoformat(args.reference_date) if args.reference_date else None

    summary = run_bootstrap(
        days=args.days,
        seed=args.seed,
        reference_date=ref_date,
        folds=args.folds,
    )
    logger.info(
        "Bootstrap finished status=%s champion=%s lgbm_wape=%.4f sn_wape=%.4f forecasts=%d",
        summary.status,
        summary.champion_model_id,
        summary.lgbm_wape,
        summary.seasonal_naive_wape,
        summary.forecasts_upserted,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
