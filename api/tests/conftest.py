"""Dual-mode pytest fixtures targeting live MongoDB 7 & Redis 7 with in-memory fallback."""

from __future__ import annotations

import contextlib
import copy
import os
import shutil
import socket
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import polars as pl
import pytest
import redis.asyncio as aioredis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.core.time import MYT_TZ, UTC_TZ, today_myt_date
from app.db.indexes import ensure_collections_and_indexes
from app.db.mongo import round_half_up_float, to_decimal128
from app.main import create_app
from app.services.forecast_helpers import PREP_WAVE_HOURS, compute_newsvendor_decimal
from app.services.ml_pipeline import _derive_drivers
from sisa_features.pipeline import build_feature_frame
from sisa_ml.backtest.engine import run_rolling_backtest
from sisa_ml.data.synthetic import generate_synthetic_dataset
from sisa_ml.mlflow_registry import SisaMLflowRegistry
from sisa_ml.models.baselines import forecast_seasonal_naive
from sisa_ml.newsvendor import compute_freshness_wave_prep_qty

# --- Environment & Reachability Detection ---
_MONGO_URI = os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017")
_RAW_REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
_TEST_REDIS_URL = (
    _RAW_REDIS_URL.rsplit("/", 1)[0] + "/15"
    if _RAW_REDIS_URL.rsplit("/", 1)[-1].isdigit()
    else _RAW_REDIS_URL.rstrip("/") + "/15"
)


def _is_tcp_open(host: str, port: int, timeout_s: float = 0.6) -> bool:
    """Probe whether a local service TCP port is accepting connections."""
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def _parse_host_port(uri: str, default_host: str, default_port: int) -> tuple[str, int]:
    """Extract host and port from mongo:// or redis:// connection string."""
    body = uri.split("://", 1)[-1].split("@")[-1].split("/", 1)[0]
    if ":" in body:
        host, port_str = body.split(":", 1)
        if port_str.isdigit():
            return (host or default_host, int(port_str))
    return (body or default_host, default_port)


LIVE_MONGO_AVAILABLE = _is_tcp_open(*_parse_host_port(_MONGO_URI, "127.0.0.1", 27017))
LIVE_REDIS_AVAILABLE = _is_tcp_open(*_parse_host_port(_RAW_REDIS_URL, "127.0.0.1", 6379))


# --- Async In-Memory MongoDB & Redis Doubles (Offline Fallback Only) ---
class _InMemoryCursor:
    """Async cursor double supporting sort and to_list."""

    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, spec: list[tuple[str, int]]) -> _InMemoryCursor:
        for field, direction in reversed(spec):
            self._docs.sort(
                key=lambda d: (
                    _InMemoryCollection._get_nested(d, field) is None,
                    str(_InMemoryCollection._get_nested(d, field) or ""),
                ),
                reverse=(direction < 0),
            )
        return self

    async def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
        if length is None:
            return [copy.deepcopy(d) for d in self._docs]
        return [copy.deepcopy(d) for d in self._docs[:length]]


@dataclass
class _WriteResult:
    matched_count: int = 0
    modified_count: int = 0


class _InMemoryCollection:
    """Minimal async pymongo Collection double enforcing key Sisa indexes."""

    def __init__(self, name: str, timeseries: dict[str, Any] | None = None) -> None:
        self.name = name
        self.timeseries = timeseries
        self.docs: list[dict[str, Any]] = []
        self.indexes: list[Any] = []

    async def create_indexes(self, indexes: list[Any]) -> list[str]:
        self.indexes = list(indexes)
        return [idx.document.get("name", f"idx_{i}") for i, idx in enumerate(indexes)]

    @staticmethod
    def _get_nested(doc: dict[str, Any], key: str) -> Any:
        cur: Any = doc
        for part in key.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur

    @classmethod
    def _matches(cls, doc: dict[str, Any], query: dict[str, Any]) -> bool:
        for k, expected in query.items():
            actual = cls._get_nested(doc, k)
            if isinstance(expected, dict):
                if "$in" in expected and actual not in expected["$in"]:
                    return False
                if "$ne" in expected and actual == expected["$ne"]:
                    return False
                if "$lt" in expected and not (actual is not None and actual < expected["$lt"]):
                    return False
                if "$lte" in expected and not (actual is not None and actual <= expected["$lte"]):
                    return False
                if "$gt" in expected and not (actual is not None and actual > expected["$gt"]):
                    return False
                if "$gte" in expected and not (actual is not None and actual >= expected["$gte"]):
                    return False
            elif actual != expected:
                return False
        return True

    def _check_constraints(
        self, candidate: dict[str, Any], exclude: dict[str, Any] | None = None
    ) -> None:
        for other in self.docs:
            if other is exclude:
                continue
            if (
                self.name == "outlets"
                and other.get("chain_id") == candidate.get("chain_id")
                and other.get("outlet_id") == candidate.get("outlet_id")
            ):
                raise DuplicateKeyError("uq_outlets_chain_outlet")
            if (
                self.name == "items"
                and other.get("chain_id") == candidate.get("chain_id")
                and (
                    other.get("item_id") == candidate.get("item_id")
                    or other.get("sku_code") == candidate.get("sku_code")
                )
            ):
                raise DuplicateKeyError("uq_items_chain_item_or_sku")
            if (
                self.name == "ingestion_dedup"
                and other.get("chain_id") == candidate.get("chain_id")
                and other.get("outlet_id") == candidate.get("outlet_id")
                and other.get("key") == candidate.get("key")
            ):
                raise DuplicateKeyError("uq_ingestion_dedup_key")
            if (
                self.name == "waste_logs"
                and isinstance(candidate.get("idempotency_key"), str)
                and other.get("chain_id") == candidate.get("chain_id")
                and other.get("idempotency_key") == candidate.get("idempotency_key")
            ):
                raise DuplicateKeyError("uq_waste_logs_idempotency_key")
            if (
                self.name == "prep_tasks"
                and isinstance(candidate.get("idempotency_key"), str)
                and other.get("chain_id") == candidate.get("chain_id")
                and other.get("outlet_id") == candidate.get("outlet_id")
                and other.get("business_date") == candidate.get("business_date")
                and other.get("idempotency_key") == candidate.get("idempotency_key")
            ):
                raise DuplicateKeyError("uq_prep_tasks_idempotency_key")
            if (
                self.name == "model_versions"
                and candidate.get("status") == "champion"
                and other.get("chain_id") == candidate.get("chain_id")
                and other.get("status") == "champion"
                and other.get("model_version_id") != candidate.get("model_version_id")
            ):
                raise DuplicateKeyError("uq_model_versions_single_champion")
            if (
                self.name == "model_versions"
                and other.get("chain_id") == candidate.get("chain_id")
                and other.get("model_version_id") == candidate.get("model_version_id")
            ):
                raise DuplicateKeyError("uq_model_versions_chain_version")

    def find(self, query: dict[str, Any] | None = None) -> _InMemoryCursor:
        q = query or {}
        return _InMemoryCursor([d for d in self.docs if self._matches(d, q)])

    async def find_one(
        self,
        query: dict[str, Any],
        sort: list[tuple[str, int]] | None = None,
    ) -> dict[str, Any] | None:
        cursor = self.find(query)
        if sort:
            cursor.sort(sort)
        items = await cursor.to_list(length=1)
        return items[0] if items else None

    async def insert_one(self, doc: dict[str, Any]) -> None:
        stored = copy.deepcopy(doc)
        self._check_constraints(stored)
        self.docs.append(stored)

    async def insert_many(self, docs: list[dict[str, Any]], ordered: bool = True) -> None:
        _ = ordered
        for doc in docs:
            await self.insert_one(doc)

    async def update_one(
        self, flt: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> _WriteResult:
        target = next((d for d in self.docs if self._matches(d, flt)), None)
        set_payload = update.get("$set", {})
        set_on_insert = update.get("$setOnInsert", {})
        if target is not None:
            candidate = {**target, **copy.deepcopy(set_payload)}
            self._check_constraints(candidate, exclude=target)
            target.update(copy.deepcopy(set_payload))
            return _WriteResult(matched_count=1, modified_count=1)
        if upsert:
            new_doc = {
                **copy.deepcopy(flt),
                **copy.deepcopy(set_on_insert),
                **copy.deepcopy(set_payload),
            }
            self._check_constraints(new_doc)
            self.docs.append(new_doc)
            return _WriteResult(matched_count=0, modified_count=1)
        return _WriteResult(matched_count=0, modified_count=0)

    async def update_many(self, flt: dict[str, Any], update: dict[str, Any]) -> _WriteResult:
        payload = copy.deepcopy(update.get("$set", {}))
        cnt = 0
        for d in self.docs:
            if self._matches(d, flt):
                d.update(copy.deepcopy(payload))
                cnt += 1
        return _WriteResult(matched_count=cnt, modified_count=cnt)

    async def delete_many(self, flt: dict[str, Any]) -> None:
        self.docs = [d for d in self.docs if not self._matches(d, flt)]

    async def bulk_write(self, ops: list[Any], ordered: bool = False) -> None:
        _ = ordered
        for op in ops:
            await self.update_one(op._filter, op._doc, upsert=op._upsert)


class _InMemoryAsyncMongoDB:
    """Minimal async MongoDB Database double for offline test execution."""

    def __init__(self) -> None:
        self._collections: dict[str, _InMemoryCollection] = {}

    async def command(self, name: str) -> dict[str, int]:
        _ = name
        return {"ok": 1}

    async def list_collection_names(self) -> list[str]:
        return list(self._collections.keys())

    async def create_collection(
        self, name: str, timeseries: dict[str, Any] | None = None
    ) -> _InMemoryCollection:
        col = _InMemoryCollection(name, timeseries=timeseries)
        self._collections[name] = col
        return col

    def __getitem__(self, name: str) -> _InMemoryCollection:
        if name not in self._collections:
            self._collections[name] = _InMemoryCollection(name)
        return self._collections[name]


class _InMemoryPipeline:
    """Async Redis pipeline double."""

    def __init__(self, rds: _InMemoryAsyncRedis) -> None:
        self._rds = rds
        self._ops: list[tuple[str, tuple[Any, ...]]] = []

    async def __aenter__(self) -> _InMemoryPipeline:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    def get(self, key: str) -> None:
        self._ops.append(("get", (key,)))

    def hgetall(self, key: str) -> None:
        self._ops.append(("hgetall", (key,)))

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for cmd, args in self._ops:
            if cmd == "get":
                results.append(await self._rds.get(*args))
            elif cmd == "hgetall":
                results.append(await self._rds.hgetall(*args))
        return results


class _InMemoryAsyncRedis:
    """Async Redis double supporting strings, hashes, lists, Lua lock release, and scan_iter."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}

    async def ping(self) -> bool:
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        _ = ex
        if nx and key in self.kv:
            return False
        self.kv[key] = str(value)
        return True

    async def incr(self, key: str) -> int:
        val = int(self.kv.get(key, "0")) + 1
        self.kv[key] = str(val)
        return val

    async def delete(self, *keys: str) -> int:
        cnt = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                cnt += 1
            if k in self.hashes:
                del self.hashes[k]
                cnt += 1
        return cnt

    async def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hset(self, key: str, mapping: dict[str, str] | None = None) -> int:
        bucket = self.hashes.setdefault(key, {})
        if mapping:
            bucket.update({str(k): str(v) for k, v in mapping.items()})
        return len(mapping or {})

    async def expire(self, key: str, seconds: int) -> bool:
        _ = key, seconds
        return True

    async def lpush(self, key: str, *values: str) -> int:
        lst = self.lists.setdefault(key, [])
        for v in values:
            lst.insert(0, str(v))
        return len(lst)

    async def ltrim(self, key: str, start: int, end: int) -> bool:
        if key in self.lists:
            self.lists[key] = self.lists[key][start : end + 1]
        return True

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        lst = self.lists.get(key, [])
        return lst[start : (None if end == -1 else end + 1)]

    async def eval(self, script: str, numkeys: int, *keys_and_args: str) -> int:
        _ = script, numkeys
        key, token = keys_and_args[0], keys_and_args[1]
        if self.kv.get(key) == token:
            del self.kv[key]
            return 1
        return 0

    async def scan_iter(self, match: str = "*", count: int = 100) -> AsyncIterator[str]:
        _ = count
        prefix = match.rstrip("*")
        for k in list(self.kv.keys()):
            if k.startswith(prefix):
                yield k

    def pipeline(self, transaction: bool = False) -> _InMemoryPipeline:
        _ = transaction
        return _InMemoryPipeline(self)

    async def flushdb(self) -> None:
        self.kv.clear()
        self.hashes.clear()
        self.lists.clear()

    async def aclose(self) -> None:
        return None


# --- Session-Scoped Synthetic + ML Seed Bundle ---
@dataclass
class SeedBundle:
    """Real synthetic dataset + trained models + forecasts generated once per pytest session."""

    outlets: list[dict[str, Any]]
    items: list[dict[str, Any]]
    waste_logs: list[dict[str, Any]]
    sales_docs: list[dict[str, Any]]
    model_versions: list[dict[str, Any]]
    forecasts: list[dict[str, Any]]
    prep_tasks: list[dict[str, Any]]
    today_str: str
    mlflow_uri: str


@pytest.fixture(scope="session")
def seed_bundle() -> Iterator[SeedBundle]:
    """Generate a 65-day synthetic dataset and train real ML models once per test session."""
    today_d = today_myt_date()
    end_d = today_d - timedelta(days=1)
    run_date_str = today_d.isoformat()
    dataset = generate_synthetic_dataset(days=65, seed=42, end_date=end_d)

    outlets = copy.deepcopy(dataset.outlets)
    items: list[dict[str, Any]] = []
    for it in dataset.items:
        doc = dict(it)
        doc["unit_weight_kg"] = to_decimal128(doc["unit_weight_kg"], 3)
        for mf in (
            "unit_cost_myr",
            "selling_price_myr",
            "disposal_cost_myr",
            "salvage_value_myr",
            "margin_cu_myr",
            "waste_cost_co_myr",
        ):
            doc[mf] = to_decimal128(doc[mf], 2)
        items.append(doc)

    waste_logs: list[dict[str, Any]] = []
    for wl in dataset.waste_logs:
        doc = dict(wl)
        doc["unit_cost_myr_snapshot"] = to_decimal128(doc["unit_cost_myr_snapshot"], 2)
        doc["myr_loss"] = to_decimal128(doc["myr_loss"], 2)
        waste_logs.append(doc)

    cutoff_keep = datetime.combine(
        today_d - timedelta(days=40), time(0, 0), tzinfo=MYT_TZ
    ).astimezone(UTC_TZ)
    sales_docs: list[dict[str, Any]] = []
    for row in dataset.sales_df.iter_rows(named=True):
        ts_val: datetime = row["ts"]
        if ts_val < cutoff_keep:
            continue
        sales_docs.append(
            {
                "ts": ts_val,
                "meta": {
                    "chain_id": str(row["chain_id"]),
                    "outlet_id": str(row["outlet_id"]),
                    "item_id": str(row["item_id"]),
                },
                "business_date": str(row["business_date"]),
                "hour_myt": int(row["hour_myt"]),
                "units_sold": int(row["units_sold"]),
                "gross_revenue_myr": to_decimal128(row["gross_revenue_myr"], 2),
                "event_type": "sale",
                "source": "csv",
                "pos_tx_id": f"seed_{row['outlet_id']}_{row['item_id']}_{ts_val:%Y%m%d%H}",
                "ingested_at": datetime.now(UTC_TZ),
            }
        )

    mlflow_dir = Path(
        r"C:\Users\romeo\.gemini\antigravity\scratch\teamwork_tmp\18cf5fc2-e9bc-4118-a123-bec12e447a63\mlflow_test"
    )
    mlflow_dir.mkdir(parents=True, exist_ok=True)
    mlflow_uri = mlflow_dir.as_uri()

    report = run_rolling_backtest(
        sales_df=dataset.sales_df,
        outlets_df=dataset.outlets_df,
        items_df=dataset.items_df,
        end_date=end_d,
        weather_df=dataset.weather_df,
        n_folds=2,
        seed=42,
        run_ets=False,
        lgbm_n_estimators=25,
        train_final_lgbm=True,
    )
    registry = SisaMLflowRegistry(
        tracking_uri=mlflow_uri,
        experiment_name="sisa-test-suite",
        allow_local_fallback=True,
    )
    version_map = {
        "seasonal_naive": ("seasonal_naive_v1.0.0", "SeasonalNaive (168h)"),
        "ets": ("ets_mstl_v1.4.0", "AutoETS (24h)"),
        "lgbm_quantile": ("lgbm_q_v2.5.0", "LightGBM Quantile v2.5"),
    }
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
        ml_res = registry.log_model_run(
            algorithm=algo,
            model_version_id=ver_id,
            report=report,
            chain_scope="__global__",
            lgbm_bundle=report.final_lgbm_bundle if algo == "lgbm_quantile" else None,
        )
        m = report.models[algo].metrics
        is_champ = algo == "seasonal_naive"
        status_str = (
            "champion" if is_champ else ("challenger" if algo == "lgbm_quantile" else "archived")
        )
        model_docs.append(
            {
                "model_version_id": ver_id,
                "chain_id": "__global__",
                "name": display_name,
                "algorithm": algo,
                "mlflow_run_id": ml_res.run_id,
                "artifact_uri": ml_res.artifact_uri,
                "feature_schema_version": "1.0.0",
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
                "status": status_str,
                "promoted_at": trained_at if is_champ else None,
                "promoted_by": "sisa_bootstrap_initial" if is_champ else None,
                "backtest_folds": folds_payload,
                "drift_series": drift_payload,
            }
        )

    cutoff_utc = datetime.combine(today_d, time(0, 0), tzinfo=MYT_TZ).astimezone(UTC_TZ)
    feature_df = build_feature_frame(
        sales_df=dataset.sales_df,
        outlets_df=dataset.outlets_df,
        items_df=dataset.items_df,
        cutoff_ts=cutoff_utc,
        horizon_hours=168,
        weather_df=dataset.weather_df,
    )
    fc_df = forecast_seasonal_naive(
        sales_df=dataset.sales_df,
        outlets_df=dataset.outlets_df,
        items_df=dataset.items_df,
        cutoff_ts=cutoff_utc,
        horizon_hours=168,
    )
    joined_fc = (
        feature_df.join(
            fc_df.select(["chain_id", "outlet_id", "item_id", "ts", "p10", "p50", "p90"]),
            on=["chain_id", "outlet_id", "item_id", "ts"],
            how="left",
        )
        .with_columns(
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
            pl.col("ts")
            .dt.convert_time_zone("Asia/Kuala_Lumpur")
            .dt.date()
            .cast(pl.String)
            .alias("target_date"),
        )
        .sort(["chain_id", "outlet_id", "item_id", "ts"])
    )

    outlets_lookup = {(str(o["chain_id"]), str(o["outlet_id"])): o for o in dataset.outlets}
    items_lookup = {(str(it["chain_id"]), str(it["item_id"])): it for it in dataset.items}
    forecasts_docs: list[dict[str, Any]] = []
    prep_docs: list[dict[str, Any]] = []

    for (cid_raw, oid_raw, iid_raw), group_df in joined_fc.group_by(
        ["chain_id", "outlet_id", "item_id"], maintain_order=True
    ):
        cid, oid, iid = str(cid_raw), str(oid_raw), str(iid_raw)
        item = items_lookup[(cid, iid)]
        outlet = outlets_lookup[(cid, oid)]
        ov = (item.get("outlet_overrides") or {}).get(oid) or {}
        _, _, cr_used = compute_newsvendor_decimal(
            ov.get("selling_price_myr", item["selling_price_myr"]),
            ov.get("unit_cost_myr", item["unit_cost_myr"]),
            ov.get("disposal_cost_myr", item["disposal_cost_myr"]),
            ov.get("salvage_value_myr", item["salvage_value_myr"]),
        )
        batch_size = int(ov.get("batch_size", item["batch_size"]))
        shelf_life = int(item["shelf_life_hours"])
        rows_list = group_df.to_dicts()
        prep_qtys = compute_freshness_wave_prep_qty(
            hourly_points=[(float(r["p10"]), float(r["p50"]), float(r["p90"])) for r in rows_list],
            shelf_life_hours=shelf_life,
            critical_ratio=cr_used,
            batch_size=batch_size,
        )
        by_date: dict[str, list[dict[str, Any]]] = {}
        for r, rec_qty in zip(rows_list, prep_qtys, strict=True):
            tdate_str = str(r["target_date"])
            hh = int(r["hour_of_day"])
            lw_raw = r.get("lag_168h")
            by_date.setdefault(tdate_str, []).append(
                {
                    "hour": hh,
                    "ts_myt": f"{tdate_str}T{hh:02d}:00:00+08:00",
                    "p10": round_half_up_float(r["p10"], 2),
                    "p50": round_half_up_float(r["p50"], 2),
                    "p90": round_half_up_float(r["p90"], 2),
                    "actual": None,
                    "last_week_actual": (
                        round_half_up_float(lw_raw, 2) if lw_raw is not None else None
                    ),
                    "recommended_prep_qty": int(rec_qty),
                    "drivers": _derive_drivers(r),
                }
            )
            if tdate_str == run_date_str and hh in PREP_WAVE_HOURS and rec_qty > 0:
                is_done = oid == "out_bangsar_01" and hh == 6
                prep_docs.append(
                    {
                        "task_id": f"tsk_{oid}_{iid}_{hh:02d}",
                        "chain_id": cid,
                        "outlet_id": oid,
                        "business_date": run_date_str,
                        "item_id": iid,
                        "station": item["station"],
                        "hour": hh,
                        "status": "completed" if is_done else "pending",
                        "actual_prepped_qty": int(rec_qty) if is_done else None,
                        "updated_by": "usr_sup_ali" if is_done else "sisa_bootstrap",
                        "updated_at": trained_at,
                        "expires_at": trained_at + timedelta(days=90),
                    }
                )
        for tdate_str, hours_bucket in by_date.items():
            forecasts_docs.append(
                {
                    "chain_id": cid,
                    "outlet_id": oid,
                    "item_id": iid,
                    "station": item["station"],
                    "target_date": tdate_str,
                    "run_date": run_date_str,
                    "horizon_day": (datetime.fromisoformat(tdate_str).date() - today_d).days + 1,
                    "is_active": True,
                    "model_version_id": "seasonal_naive_v1.0.0",
                    "critical_ratio_used": cr_used,
                    "generated_at": trained_at,
                    "expires_at": trained_at + timedelta(days=30),
                    "hours": hours_bucket,
                    "outlet_code": outlet["code"],
                }
            )

    try:
        yield SeedBundle(
            outlets=outlets,
            items=items,
            waste_logs=waste_logs,
            sales_docs=sales_docs,
            model_versions=model_docs,
            forecasts=forecasts_docs,
            prep_tasks=prep_docs,
            today_str=run_date_str,
            mlflow_uri=mlflow_uri,
        )
    finally:
        shutil.rmtree(mlflow_dir.parent, ignore_errors=True)


# --- Per-Test Isolated Live MongoDB 7 + Redis 7 Fixture ---
@pytest.fixture()
async def test_env(seed_bundle: SeedBundle) -> AsyncIterator[dict[str, Any]]:
    """Provide an isolated MongoDB 7 DB + Redis 7 DB (or in-memory fallback) with real seed."""
    db_name = f"sisa_test_{uuid4().hex[:12]}"
    mongo_client: AsyncMongoClient[dict[str, Any]] | None = None
    rds: Any = None
    db_mode = "live"

    if LIVE_MONGO_AVAILABLE:
        mongo_client = AsyncMongoClient(_MONGO_URI, tz_aware=True, serverSelectionTimeoutMS=2000)
        db: Any = mongo_client[db_name]
        await ensure_collections_and_indexes(db)
    else:
        db = _InMemoryAsyncMongoDB()
        db_mode = "in_memory"

    if LIVE_REDIS_AVAILABLE:
        rds = aioredis.from_url(_TEST_REDIS_URL, decode_responses=True)
        await rds.flushdb()
    else:
        rds = _InMemoryAsyncRedis()
        if db_mode == "live":
            db_mode = "mixed"

    # Insert real seeded docs into isolated test DB
    if seed_bundle.outlets:
        await db["outlets"].insert_many(copy.deepcopy(seed_bundle.outlets))
    if seed_bundle.items:
        await db["items"].insert_many(copy.deepcopy(seed_bundle.items))
    if seed_bundle.waste_logs:
        await db["waste_logs"].insert_many(copy.deepcopy(seed_bundle.waste_logs))
    if seed_bundle.model_versions:
        await db["model_versions"].insert_many(copy.deepcopy(seed_bundle.model_versions))
    if seed_bundle.forecasts:
        await db["forecasts"].insert_many(copy.deepcopy(seed_bundle.forecasts))
    if seed_bundle.prep_tasks:
        await db["prep_tasks"].insert_many(copy.deepcopy(seed_bundle.prep_tasks))
    if seed_bundle.sales_docs:
        for start in range(0, len(seed_bundle.sales_docs), 2000):
            await db["sales"].insert_many(
                copy.deepcopy(seed_bundle.sales_docs[start : start + 2000])
            )

    settings = Settings(
        APP_ENV="test",
        MONGO_URI=_MONGO_URI,
        MONGO_DB=db_name,
        REDIS_URL=_TEST_REDIS_URL,
        MLFLOW_TRACKING_URI=seed_bundle.mlflow_uri,
        MLFLOW_EXPERIMENT_NAME="sisa-test-suite",
        ALLOW_LOCAL_MLFLOW_FALLBACK=True,
    )
    app: FastAPI = create_app()
    app.state.settings = settings
    app.state.db = db
    app.state.redis = rds
    app.state.arq_pool = None

    try:
        yield {
            "app": app,
            "db": db,
            "redis": rds,
            "settings": settings,
            "db_name": db_name,
            "db_mode": db_mode,
            "today_str": seed_bundle.today_str,
        }
    finally:
        if LIVE_REDIS_AVAILABLE and rds is not None:
            with contextlib.suppress(Exception):
                await rds.flushdb()
                await rds.aclose()
        if mongo_client is not None:
            with contextlib.suppress(Exception):
                await mongo_client.drop_database(db_name)
                await mongo_client.close()


@pytest.fixture()
async def api_client(test_env: dict[str, Any]) -> AsyncIterator[AsyncClient]:
    """Async HTTPX client bound to the isolated test FastAPI app."""
    transport = ASGITransport(app=test_env["app"])
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def chain_headers(
    chain_id: str = "chn_kopi_kawan",
    role: str = "hq_ops",
    user_id: str | None = None,
) -> dict[str, str]:
    """Build standard caller context headers for authenticated /v1 requests."""
    headers = {"X-Sisa-Chain-Id": chain_id, "X-Sisa-Role": role}
    if user_id:
        headers["X-Sisa-User-Id"] = user_id
    return headers
