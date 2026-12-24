"""Dual-mode pytest fixtures targeting live MongoDB 7 & Redis 7 with in-memory fallback."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import fnmatch
import hashlib
import hmac
import json
import math
import os
import shutil
import socket
import time as pytime
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any
from uuid import uuid4

import polars as pl
import pytest
import redis.asyncio as aioredis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pymongo import AsyncMongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.core.security import create_access_token, encrypt_webhook_secret, hash_password
from app.core.time import MYT_TZ, UTC_TZ, now_utc, today_myt_date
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
        # Yield once to match async MongoDB network I/O interleaving in concurrency tests
        await asyncio.sleep(0)
        if length is None:
            return [copy.deepcopy(d) for d in self._docs]
        return [copy.deepcopy(d) for d in self._docs[:length]]


@dataclass
class _WriteResult:
    matched_count: int = 0
    modified_count: int = 0


# --- Constrained In-Memory Collections ---
_CONSTRAINED_COLLECTIONS: frozenset[str] = frozenset(
    {
        "outlets",
        "items",
        "ingestion_dedup",
        "waste_logs",
        "prep_tasks",
        "model_versions",
        "users",
        "refresh_tokens",
        "webhook_credentials",
    }
)


class _InMemoryCollection:
    """Minimal async pymongo Collection double enforcing key Sisa indexes."""

    def __init__(self, name: str, timeseries: dict[str, Any] | None = None) -> None:
        self.name = name
        self.timeseries = timeseries
        self.docs: list[dict[str, Any]] = []
        self.indexes: list[Any] = []
        # Map (constraint_name, key_tuple) -> id(doc) for O(1) duplicate-key checks
        self._unique_index: dict[tuple[str, tuple[Any, ...]], int] = {}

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

    @staticmethod
    def _freeze_key_part(value: Any) -> Any:
        if isinstance(value, str | int | float | bool | bytes | type(None)):
            return value
        return repr(value)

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

    # --- O(1) Unique Constraint Tracking ---
    def _constraint_entries(self, doc: dict[str, Any]) -> list[tuple[str, tuple[Any, ...]]]:
        """Extract unique index keys enforced by this collection in O(1)."""
        p = self._freeze_key_part
        if self.name == "outlets":
            return [("uq_outlets_chain_outlet", (p(doc.get("chain_id")), p(doc.get("outlet_id"))))]
        if self.name == "items":
            return [
                ("uq_items_chain_item", (p(doc.get("chain_id")), p(doc.get("item_id")))),
                ("uq_items_chain_sku", (p(doc.get("chain_id")), p(doc.get("sku_code")))),
            ]
        if self.name == "ingestion_dedup":
            return [
                (
                    "uq_ingestion_dedup_key",
                    (p(doc.get("chain_id")), p(doc.get("outlet_id")), p(doc.get("key"))),
                )
            ]
        if self.name == "waste_logs":
            idem = doc.get("idempotency_key")
            if isinstance(idem, str):
                return [("uq_waste_logs_idempotency_key", (p(doc.get("chain_id")), idem))]
            return []
        if self.name == "prep_tasks":
            idem = doc.get("idempotency_key")
            if isinstance(idem, str):
                return [
                    (
                        "uq_prep_tasks_idempotency_key",
                        (
                            p(doc.get("chain_id")),
                            p(doc.get("outlet_id")),
                            p(doc.get("business_date")),
                            idem,
                        ),
                    )
                ]
            return []
        if self.name == "model_versions":
            entries: list[tuple[str, tuple[Any, ...]]] = [
                (
                    "uq_model_versions_chain_version",
                    (p(doc.get("chain_id")), p(doc.get("model_version_id"))),
                )
            ]
            if doc.get("status") == "champion":
                entries.append(
                    ("uq_model_versions_single_champion", (p(doc.get("chain_id")), "champion"))
                )
            return entries
        if self.name == "users":
            return [
                ("uq_users_chain_user", (p(doc.get("chain_id")), p(doc.get("user_id")))),
                ("uq_users_email", (p(doc.get("email")),)),
            ]
        if self.name == "refresh_tokens":
            return [
                (
                    "uq_refresh_tokens_chain_hash",
                    (p(doc.get("chain_id")), p(doc.get("token_hash"))),
                )
            ]
        if self.name == "webhook_credentials":
            return [
                (
                    "uq_webhook_credentials_chain_key",
                    (p(doc.get("chain_id")), p(doc.get("key_id"))),
                ),
                ("uq_webhook_credentials_key", (p(doc.get("key_id")),)),
            ]
        return []

    def _index_doc(self, doc: dict[str, Any]) -> None:
        if self.name not in _CONSTRAINED_COLLECTIONS:
            return
        doc_id = id(doc)
        for entry in self._constraint_entries(doc):
            self._unique_index[entry] = doc_id

    def _unindex_doc(self, doc: dict[str, Any]) -> None:
        if self.name not in _CONSTRAINED_COLLECTIONS:
            return
        doc_id = id(doc)
        for entry in self._constraint_entries(doc):
            if self._unique_index.get(entry) == doc_id:
                self._unique_index.pop(entry, None)

    def _rebuild_unique_index(self) -> None:
        if self.name not in _CONSTRAINED_COLLECTIONS:
            return
        self._unique_index.clear()
        for doc in self.docs:
            self._index_doc(doc)

    def _check_constraints(
        self, candidate: dict[str, Any], exclude: dict[str, Any] | None = None
    ) -> None:
        # Fast O(1) skip for unconstrained collections (e.g. 33k-row sales)
        if self.name not in _CONSTRAINED_COLLECTIONS:
            return
        exclude_id = id(exclude) if exclude is not None else None
        for entry in self._constraint_entries(candidate):
            holder = self._unique_index.get(entry)
            if holder is not None and holder != exclude_id:
                raise DuplicateKeyError(entry[0])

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

    async def count_documents(self, query: dict[str, Any], limit: int = 0) -> int:
        cnt = sum(1 for d in self.docs if self._matches(d, query))
        return min(cnt, limit) if limit > 0 else cnt

    async def find_one_and_update(
        self,
        flt: dict[str, Any],
        update: dict[str, Any],
        return_document: Any = ReturnDocument.BEFORE,
    ) -> dict[str, Any] | None:
        target = next((d for d in self.docs if self._matches(d, flt)), None)
        if target is None:
            return None
        before = copy.deepcopy(target)
        set_payload = update.get("$set", {})
        if set_payload:
            candidate = {**target, **copy.deepcopy(set_payload)}
            self._check_constraints(candidate, exclude=target)
            self._unindex_doc(target)
            target.update(copy.deepcopy(set_payload))
            self._index_doc(target)
        if return_document == ReturnDocument.AFTER:
            return copy.deepcopy(target)
        return before

    async def insert_one(self, doc: dict[str, Any]) -> None:
        stored = copy.deepcopy(doc)
        self._check_constraints(stored)
        self.docs.append(stored)
        self._index_doc(stored)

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
            self._unindex_doc(target)
            target.update(copy.deepcopy(set_payload))
            self._index_doc(target)
            return _WriteResult(matched_count=1, modified_count=1)
        if upsert:
            new_doc = {
                **copy.deepcopy(flt),
                **copy.deepcopy(set_on_insert),
                **copy.deepcopy(set_payload),
            }
            self._check_constraints(new_doc)
            self.docs.append(new_doc)
            self._index_doc(new_doc)
            return _WriteResult(matched_count=0, modified_count=1)
        return _WriteResult(matched_count=0, modified_count=0)

    async def update_many(self, flt: dict[str, Any], update: dict[str, Any]) -> _WriteResult:
        payload = copy.deepcopy(update.get("$set", {}))
        matched = [d for d in self.docs if self._matches(d, flt)]
        if not matched:
            return _WriteResult(matched_count=0, modified_count=0)

        # --- Multi-Document Unique Constraint Pre-Validation ---
        # Validate candidate docs (including intra-batch collisions) before mutating self.docs
        if self.name in _CONSTRAINED_COLLECTIONS and payload:
            matched_ids = {id(d) for d in matched}
            batch_keys: dict[tuple[str, tuple[Any, ...]], int] = {}
            for doc in matched:
                cand = {**doc, **copy.deepcopy(payload)}
                doc_id = id(doc)
                for entry in self._constraint_entries(cand):
                    # Conflict with an existing unmodified document outside the matched batch
                    holder = self._unique_index.get(entry)
                    if holder is not None and holder not in matched_ids:
                        raise DuplicateKeyError(entry[0])
                    # Intra-batch conflict between two matched documents claiming the same key
                    prev_holder = batch_keys.get(entry)
                    if prev_holder is not None and prev_holder != doc_id:
                        raise DuplicateKeyError(entry[0])
                    batch_keys[entry] = doc_id

        # Commit validated updates in-place and rebuild unique index once
        for doc in matched:
            doc.update(copy.deepcopy(payload))
        if self.name in _CONSTRAINED_COLLECTIONS and payload:
            self._rebuild_unique_index()
        return _WriteResult(matched_count=len(matched), modified_count=len(matched))

    async def delete_many(self, flt: dict[str, Any]) -> None:
        self.docs = [d for d in self.docs if not self._matches(d, flt)]
        self._rebuild_unique_index()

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

    def incr(self, key: str) -> None:
        self._ops.append(("incr", (key,)))

    def expire(self, key: str, seconds: int) -> None:
        self._ops.append(("expire", (key, seconds)))

    def ttl(self, key: str) -> None:
        self._ops.append(("ttl", (key,)))

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for cmd, args in self._ops:
            if cmd == "get":
                results.append(await self._rds.get(*args))
            elif cmd == "hgetall":
                results.append(await self._rds.hgetall(*args))
            elif cmd == "incr":
                results.append(await self._rds.incr(*args))
            elif cmd == "expire":
                results.append(await self._rds.expire(*args))
            elif cmd == "ttl":
                results.append(await self._rds.ttl(*args))
        return results


class _InMemoryAsyncRedis:
    """Async Redis double supporting strings, hashes, lists, TTLs, and scan_iter."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}
        self._expiries: dict[str, float] = {}

    def _purge_if_expired(self, key: str) -> None:
        exp = self._expiries.get(key)
        if exp is not None and pytime.monotonic() >= exp:
            self._expiries.pop(key, None)
            self.kv.pop(key, None)
            self.hashes.pop(key, None)
            self.lists.pop(key, None)

    async def ping(self) -> bool:
        return True

    async def get(self, key: str) -> str | None:
        await asyncio.sleep(0)
        self._purge_if_expired(key)
        return self.kv.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        await asyncio.sleep(0)
        self._purge_if_expired(key)
        if nx and key in self.kv:
            return False
        self.kv[key] = str(value)
        if ex is not None:
            self._expiries[key] = pytime.monotonic() + float(ex)
        else:
            self._expiries.pop(key, None)
        return True

    async def setex(self, key: str, time: int, value: str) -> bool:
        self.kv[key] = str(value)
        self._expiries[key] = pytime.monotonic() + float(time)
        return True

    async def exists(self, *keys: str) -> int:
        await asyncio.sleep(0)
        cnt = 0
        for key in keys:
            self._purge_if_expired(key)
            if key in self.kv or key in self.hashes or key in self.lists:
                cnt += 1
        return cnt

    async def ttl(self, key: str) -> int:
        self._purge_if_expired(key)
        if key not in self.kv and key not in self.hashes and key not in self.lists:
            return -2
        exp = self._expiries.get(key)
        if exp is None:
            return -1
        return max(1, math.ceil(exp - pytime.monotonic()))

    async def incr(self, key: str) -> int:
        self._purge_if_expired(key)
        val = int(self.kv.get(key, "0")) + 1
        self.kv[key] = str(val)
        return val

    async def delete(self, *keys: str) -> int:
        cnt = 0
        for k in keys:
            self._expiries.pop(k, None)
            if k in self.kv:
                del self.kv[k]
                cnt += 1
            if k in self.hashes:
                del self.hashes[k]
                cnt += 1
        return cnt

    async def hget(self, key: str, field: str) -> str | None:
        self._purge_if_expired(key)
        return self.hashes.get(key, {}).get(field)

    async def hgetall(self, key: str) -> dict[str, str]:
        self._purge_if_expired(key)
        return dict(self.hashes.get(key, {}))

    async def hset(self, key: str, mapping: dict[str, str] | None = None) -> int:
        self._purge_if_expired(key)
        bucket = self.hashes.setdefault(key, {})
        if mapping:
            bucket.update({str(k): str(v) for k, v in mapping.items()})
        return len(mapping or {})

    async def expire(self, key: str, seconds: int) -> bool:
        self._purge_if_expired(key)
        if key in self.kv or key in self.hashes or key in self.lists:
            self._expiries[key] = pytime.monotonic() + float(seconds)
            return True
        return False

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

    async def eval(self, script: str, numkeys: int, *keys_and_args: str) -> Any:
        # Dispatch atomic fixed-window rate limiter script vs compare-and-delete lock release
        if "INCR" in script.upper():
            key = str(keys_and_args[0])
            window_seconds = int(keys_and_args[int(numkeys)])
            current = await self.incr(key)
            if current == 1:
                await self.expire(key, window_seconds)
            ttl_val = await self.ttl(key)
            if ttl_val < 0:
                await self.expire(key, window_seconds)
                ttl_val = window_seconds
            return [current, ttl_val]

        key, token = str(keys_and_args[0]), str(keys_and_args[1])
        if self.kv.get(key) == token:
            del self.kv[key]
            self._expiries.pop(key, None)
            return 1
        return 0

    async def scan_iter(self, match: str = "*", count: int = 100) -> AsyncIterator[str]:
        _ = count
        for k in list(self.kv.keys()):
            self._purge_if_expired(k)
            if k in self.kv and fnmatch.fnmatchcase(k, match):
                yield k

    def pipeline(self, transaction: bool = False) -> _InMemoryPipeline:
        _ = transaction
        return _InMemoryPipeline(self)

    async def flushdb(self) -> None:
        self.kv.clear()
        self.hashes.clear()
        self.lists.clear()
        self._expiries.clear()

    async def aclose(self) -> None:
        return None


# --- Canonical Phase 5 Demo Users & Webhook Credentials ---
TEST_DEMO_USERS: tuple[dict[str, Any], ...] = (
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

TEST_WEBHOOK_CREDENTIALS: dict[str, tuple[str, str]] = {
    "chn_kopi_kawan": ("whk_chn_kopi_kawan_dev", "dev-only-webhook-secret-chn-kopi-kawan"),
    "chn_mamak_maju": ("whk_chn_mamak_maju_dev", "dev-only-webhook-secret-chn-mamak-maju"),
}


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
    users: list[dict[str, Any]]
    webhook_credentials: list[dict[str, Any]]
    today_str: str
    mlflow_uri: str


@pytest.fixture(scope="session")
def seed_bundle(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SeedBundle]:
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

    mlflow_dir = tmp_path_factory.mktemp("mlflow_test")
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

    # Hash demo password once per session to avoid repeated Argon2id cost in test_env
    base_settings = Settings(_env_file=None, APP_ENV="test")
    demo_pw_hash = hash_password(base_settings.demo_user_password)
    seeded_ts = now_utc()
    users_docs = [
        {
            **u,
            "outlet_ids": list(u["outlet_ids"]),
            "password_hash": demo_pw_hash,
            "is_active": True,
            "created_at": seeded_ts,
            "updated_at": seeded_ts,
        }
        for u in TEST_DEMO_USERS
    ]
    webhook_creds_docs = [
        {
            "chain_id": cid,
            "key_id": key_id,
            "secret_ciphertext": encrypt_webhook_secret(secret, base_settings.webhook_master_key),
            "is_active": True,
            "created_at": seeded_ts,
        }
        for cid, (key_id, secret) in TEST_WEBHOOK_CREDENTIALS.items()
    ]

    try:
        yield SeedBundle(
            outlets=outlets,
            items=items,
            waste_logs=waste_logs,
            sales_docs=sales_docs,
            model_versions=model_docs,
            forecasts=forecasts_docs,
            prep_tasks=prep_docs,
            users=users_docs,
            webhook_credentials=webhook_creds_docs,
            today_str=run_date_str,
            mlflow_uri=mlflow_uri,
        )
    finally:
        shutil.rmtree(mlflow_dir, ignore_errors=True)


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
    if seed_bundle.users:
        await db["users"].insert_many(copy.deepcopy(seed_bundle.users))
    if seed_bundle.webhook_credentials:
        await db["webhook_credentials"].insert_many(copy.deepcopy(seed_bundle.webhook_credentials))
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


# --- JWT & Webhook Auth Test Helpers ---
def _resolve_default_user(chain_id: str, role: str) -> tuple[str, list[str]]:
    """Look up canonical seeded user_id and outlet_ids for (chain_id, role)."""
    for user in TEST_DEMO_USERS:
        if user["chain_id"] == chain_id and user["role"] == role:
            return str(user["user_id"]), list(user["outlet_ids"])
    return f"usr_{chain_id}_{role}", []


def jwt_headers(
    settings: Settings | None = None,
    *,
    chain_id: str = "chn_kopi_kawan",
    role: str = "hq_ops",
    user_id: str | None = None,
    outlet_ids: list[str] | tuple[str, ...] | None = None,
    family_id: str | None = None,
) -> dict[str, str]:
    """Mint a valid HS256 Bearer JWT Authorization header for test requests."""
    resolved_settings = settings or Settings(_env_file=None, APP_ENV="test")
    default_uid, default_outlets = _resolve_default_user(chain_id, role)
    token, _, _ = create_access_token(
        user_id=user_id or default_uid,
        chain_id=chain_id,
        role=role,
        outlet_ids=list(outlet_ids) if outlet_ids is not None else default_outlets,
        settings=resolved_settings,
        family_id=family_id,
    )
    return {"Authorization": f"Bearer {token}"}


async def login_headers(
    api_client: AsyncClient,
    *,
    email: str,
    password: str = "dev-only-sisa-demo-password",
) -> dict[str, str]:
    """Authenticate via POST /v1/auth/login and return a Bearer JWT header."""
    resp = await api_client.post(
        "/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert resp.status_code == 200, f"Login failed for {email}: {resp.text}"
    return {"Authorization": f"Bearer {resp.json()['accessToken']}"}


def webhook_headers(
    raw_body: bytes,
    *,
    chain_id: str = "chn_kopi_kawan",
    key_id: str | None = None,
    secret: str | None = None,
    use_alias_header: bool = False,
) -> dict[str, str]:
    """Sign exact raw_body bytes with HMAC-SHA256 for POS webhook requests."""
    default_key_id, default_secret = TEST_WEBHOOK_CREDENTIALS[chain_id]
    effective_key_id = key_id if key_id is not None else default_key_id
    effective_secret = secret if secret is not None else default_secret
    sig_hex = hmac.new(
        effective_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    key_header = "X-Sisa-Webhook-Key-Id" if use_alias_header else "X-Sisa-Key-Id"
    return {
        key_header: effective_key_id,
        "X-Sisa-Signature": f"sha256={sig_hex}",
        "Content-Type": "application/json",
    }


async def post_signed_webhook(
    api_client: AsyncClient,
    payload: dict[str, Any] | bytes,
    *,
    chain_id: str = "chn_kopi_kawan",
    path: str = "/v1/ingest/pos-webhook",
    key_id: str | None = None,
    secret: str | None = None,
    use_alias_header: bool = False,
    extra_headers: dict[str, str] | None = None,
) -> Response:
    """Serialize payload to exact bytes, sign with HMAC-SHA256, and POST to webhook."""
    raw_body = (
        bytes(payload)
        if isinstance(payload, (bytes, bytearray))
        else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    )
    headers = webhook_headers(
        raw_body,
        chain_id=chain_id,
        key_id=key_id,
        secret=secret,
        use_alias_header=use_alias_header,
    )
    if extra_headers:
        headers.update(extra_headers)
    return await api_client.post(path, content=raw_body, headers=headers)
