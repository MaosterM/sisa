# Pytest configuration and lazy opaque-box fixtures for Sisa Phase 4 E2E suite.
# Strictly zero import-time network/DB I/O so `pytest --collect-only` works offline in < 1s.

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
import pytest
import redis
from pymongo import MongoClient
from pymongo.database import Database

from helpers.http_client import SisaApiClient

MYT = ZoneInfo("Asia/Kuala_Lumpur")


@dataclass(frozen=True)
class E2EConfig:
    """Resolved environment configuration with local Docker Compose defaults."""

    api_url: str
    web_url: str
    mongo_uri: str
    redis_url: str
    mlflow_uri: str
    chain_id: str
    chain_b_id: str


def load_e2e_config(env: dict[str, str] | None = None) -> E2EConfig:
    """Load E2E configuration from environment variables with safe defaults."""
    source = env if env is not None else os.environ
    return E2EConfig(
        api_url=source.get("SISA_API_URL", "http://127.0.0.1:8000").rstrip("/"),
        web_url=source.get("SISA_WEB_URL", "http://127.0.0.1:4173").rstrip("/"),
        mongo_uri=source.get("SISA_MONGO_URI", "mongodb://127.0.0.1:27017/sisa"),
        redis_url=source.get("SISA_REDIS_URL", "redis://127.0.0.1:6379/0"),
        mlflow_uri=source.get("SISA_MLFLOW_URI", "http://127.0.0.1:5000").rstrip("/"),
        chain_id=source.get("SISA_CHAIN_ID", "chn_kopi_kawan"),
        chain_b_id=source.get("SISA_CHAIN_B_ID", "chn_mamak_maju"),
    )


def _extract_mongo_db_name(mongo_uri: str) -> str:
    """Parse database name from MongoDB URI, defaulting to 'sisa'."""
    parsed = urlparse(mongo_uri)
    db_name = parsed.path.lstrip("/").split("?")[0]
    return db_name or "sisa"


@pytest.fixture(scope="session")
def e2e_config() -> E2EConfig:
    """Session-scoped configuration object (lazy, no I/O)."""
    return load_e2e_config()


@pytest.fixture(scope="session")
def today_myt_date() -> date:
    """Current business date in Asia/Kuala_Lumpur (UTC+8)."""
    return datetime.now(MYT).date()


@pytest.fixture(scope="session")
def today_myt(today_myt_date: date) -> str:
    """ISO date string for today in Asia/Kuala_Lumpur."""
    return today_myt_date.isoformat()


@pytest.fixture(scope="session")
def api_client(e2e_config: E2EConfig) -> Generator[SisaApiClient, None, None]:
    """Primary tenant (chn_kopi_kawan) opaque-box HTTP client."""
    with SisaApiClient(
        e2e_config.api_url,
        chain_id=e2e_config.chain_id,
        role="hq_ops",
        user_id="usr_e2e_hq",
    ) as client:
        yield client


@pytest.fixture(scope="session")
def api_client_b(e2e_config: E2EConfig) -> Generator[SisaApiClient, None, None]:
    """Secondary tenant (chn_mamak_maju) opaque-box HTTP client for isolation tests."""
    with SisaApiClient(
        e2e_config.api_url,
        chain_id=e2e_config.chain_b_id,
        role="hq_ops",
        user_id="usr_e2e_chain_b",
    ) as client:
        yield client


@pytest.fixture(scope="session")
def public_client(e2e_config: E2EConfig) -> Generator[SisaApiClient, None, None]:
    """Unauthenticated HTTP client for /healthz and /v1/public/* routes."""
    with SisaApiClient(
        e2e_config.api_url,
        chain_id=None,
        role=None,
        user_id=None,
    ) as client:
        yield client


@pytest.fixture(scope="session")
def web_client(e2e_config: E2EConfig) -> Generator[httpx.Client, None, None]:
    """HTTP client targeting the built /web SPA & proxy."""
    with httpx.Client(base_url=e2e_config.web_url, timeout=15.0, trust_env=False) as client:
        yield client


@pytest.fixture(scope="session")
def mlflow_client(e2e_config: E2EConfig) -> Generator[httpx.Client, None, None]:
    """HTTP client targeting the MLflow tracking/registry server."""
    with httpx.Client(base_url=e2e_config.mlflow_uri, timeout=15.0, trust_env=False) as client:
        yield client


@pytest.fixture(scope="session")
def mongo_client(e2e_config: E2EConfig) -> Generator[MongoClient[dict[str, Any]], None, None]:
    """Lazy MongoDB 7 client for black-box index/TTL/time-series verification."""
    client: MongoClient[dict[str, Any]] = MongoClient(
        e2e_config.mongo_uri,
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
    )
    yield client
    client.close()


@pytest.fixture(scope="session")
def mongo_db(
    mongo_client: MongoClient[dict[str, Any]],
    e2e_config: E2EConfig,
) -> Database[dict[str, Any]]:
    """Sisa MongoDB 7 database handle."""
    return mongo_client[_extract_mongo_db_name(e2e_config.mongo_uri)]


@pytest.fixture(scope="session")
def redis_client(e2e_config: E2EConfig) -> Generator[redis.Redis, None, None]:
    """Lazy Redis 7 client for cache-key, TTL, and prep_state verification."""
    client = redis.Redis.from_url(
        e2e_config.redis_url,
        decode_responses=True,
        socket_timeout=5.0,
        socket_connect_timeout=5.0,
    )
    yield client
    client.close()


def purge_chain_state(
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    chain_id: str,
) -> None:
    """Delete all MongoDB docs and Redis cache keys scoped to an ephemeral test chain."""
    # Wait for any in-flight ARQ jobs (recompute/infer/backtest) for this chain before deleting docs.
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        in_flight = any(redis_client.scan_iter(f"arq:job:*:{chain_id}:*")) or any(
            redis_client.scan_iter(f"arq:in-progress:*:{chain_id}:*")
        )
        if not in_flight:
            break
        time.sleep(0.2)

    # Time-series collection stores chain_id under meta.chain_id.
    mongo_db["sales"].delete_many({"meta.chain_id": chain_id})
    for coll_name in (
        "outlets",
        "items",
        "forecasts",
        "prep_tasks",
        "waste_logs",
        "model_versions",
        "ingestion_dedup",
        "ingestion_csv_ranges",
        "job_runs",
        "job_dlq",
    ):
        mongo_db[coll_name].delete_many({"chain_id": chain_id})

    # Clean Redis keys scoped to this ephemeral chain using SCAN (never KEYS).
    for pattern in (
        f"sisa:v1:*:{chain_id}*",
        f"sisa:v1:*:*:{chain_id}*",
        f"arq:result:*:{chain_id}*",
    ):
        cursor = 0
        while True:
            cursor, keys = redis_client.scan(cursor=cursor, match=pattern, count=200)
            if keys:
                redis_client.delete(*keys)
            if cursor == 0:
                break


@pytest.fixture
def ephemeral_chain_factory(
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
) -> Generator[Callable[[str], str], None, None]:
    """Create ephemeral `chn_e2e_*` chains and guarantee full Mongo/Redis teardown."""
    created_chains: list[str] = []

    def _make_chain(prefix: str = "test") -> str:
        chain_id = f"chn_e2e_{prefix}_{uuid.uuid4().hex[:8]}"
        created_chains.append(chain_id)
        return chain_id

    try:
        yield _make_chain
    finally:
        for cid in created_chains:
            purge_chain_state(mongo_db, redis_client, cid)


@pytest.fixture
def restore_item_state(
    api_client: SisaApiClient,
) -> Generator[Callable[[str], None], None, None]:
    """Snapshot item economics/overrides before test mutation and restore in finally."""
    snapshots: dict[str, dict[str, Any]] = {}

    def _snapshot(item_id: str) -> None:
        if item_id in snapshots:
            return
        res = api_client.get_items(limit=100)
        assert res.status_code == 200, f"Failed to snapshot items: {res.response.text}"
        for item in res.json().get("items", []):
            if item.get("itemId") == item_id:
                snapshots[item_id] = item
                return
        raise AssertionError(f"Item {item_id!r} not found for snapshot")

    try:
        yield _snapshot
    finally:
        for item_id, orig in snapshots.items():
            restore_payload = {
                "sellingPriceMyr": orig["sellingPriceMyr"],
                "unitCostMyr": orig["unitCostMyr"],
                "disposalCostMyr": orig["disposalCostMyr"],
                "salvageValueMyr": orig["salvageValueMyr"],
                "batchSize": orig["batchSize"],
                "outletOverrides": orig.get("outletOverrides", {}),
                "isActive": orig.get("isActive", True),
            }
            api_client.patch_item(item_id, restore_payload)


@pytest.fixture
def restore_champion_state(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> Generator[None, None, None]:
    """Snapshot active championModelId and restore it after model promotion tests."""
    res = api_client.get_models()
    orig_data = res.json() if res.status_code == 200 else None
    orig_champion_id = orig_data.get("championModelId") if orig_data else None
    orig_versions_list = orig_data.get("versions", []) if orig_data else []
    orig_scope = orig_versions_list[0].get("chainId") if orig_versions_list else None
    try:
        yield
    finally:
        if orig_champion_id:
            # Wait for any in-flight ARQ infer_chain_forecasts job before restoring DB/Redis state.
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                in_flight = any(
                    redis_client.scan_iter(f"arq:job:infer:{e2e_config.chain_id}:{today_myt}:*")
                ) or any(
                    redis_client.scan_iter(
                        f"arq:in-progress:infer:{e2e_config.chain_id}:{today_myt}:*"
                    )
                )
                job_run = mongo_db["job_runs"].find_one(
                    {"chain_id": e2e_config.chain_id, "business_date": today_myt}
                )
                running = bool(job_run and job_run.get("status") == "running")
                if not in_flight and not running:
                    break
                time.sleep(0.2)

            if orig_scope == "__global__":
                # If promote_model cloned __global__ into tenant scope, remove cloned tenant docs
                # and restore forecast tags so the DB returns cleanly to its pre-test state.
                mongo_db["model_versions"].delete_many({"chain_id": e2e_config.chain_id})
                mongo_db["forecasts"].update_many(
                    {"chain_id": e2e_config.chain_id, "is_active": True},
                    {"$set": {"model_version_id": orig_champion_id}},
                )
                redis_client.set(
                    f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}",
                    f"restore_{uuid.uuid4().hex[:8]}",
                    ex=48 * 3600,
                )
            else:
                cur_res = api_client.get_models()
                if (
                    cur_res.status_code == 200
                    and cur_res.json().get("championModelId") != orig_champion_id
                ):
                    promo_res = api_client.promote_model(
                        orig_champion_id, promoted_by="e2e_restore"
                    )
                    if promo_res.status_code not in (200, 201):
                        # If promotion gates reject rolling back to an initial baseline, restore MongoDB state directly.
                        orig_versions = {v["modelVersionId"]: v for v in orig_versions_list}
                        for mv_id, mv_doc in orig_versions.items():
                            mongo_db["model_versions"].update_one(
                                {
                                    "chain_id": mv_doc.get("chainId", e2e_config.chain_id),
                                    "model_version_id": mv_id,
                                },
                                {
                                    "$set": {
                                        "status": mv_doc["status"],
                                        "promoted_at": mv_doc.get("promotedAt"),
                                        "promoted_by": mv_doc.get("promotedBy"),
                                    },
                                },
                            )
                        redis_client.set(
                            f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}",
                            f"restore_{uuid.uuid4().hex[:8]}",
                            ex=48 * 3600,
                        )


@pytest.fixture
def cleanup_created_outlets(
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> Generator[Callable[[str, str | None], None], None, None]:
    """Track test-created outlets and clean them up from MongoDB & Redis in finally."""
    targets: list[tuple[str, str]] = []

    def _register(outlet_id: str, chain_id: str | None = None) -> None:
        targets.append((chain_id or e2e_config.chain_id, outlet_id))

    try:
        yield _register
    finally:
        for cid, oid in targets:
            mongo_db["outlets"].delete_many({"chain_id": cid, "outlet_id": oid})
            mongo_db["sales"].delete_many({"meta.chain_id": cid, "meta.outlet_id": oid})
            mongo_db["forecasts"].delete_many({"chain_id": cid, "outlet_id": oid})
            mongo_db["prep_tasks"].delete_many({"chain_id": cid, "outlet_id": oid})
            mongo_db["waste_logs"].delete_many({"chain_id": cid, "outlet_id": oid})
            mongo_db["ingestion_csv_ranges"].delete_many({"chain_id": cid, "outlet_id": oid})
            mongo_db["ingestion_dedup"].delete_many({"chain_id": cid, "outlet_id": oid})
            redis_client.delete(f"sisa:v1:prep_state:{cid}:{oid}:{today_myt}")
            # Remove outlet-scoped today/forecast Redis cache keys via SCAN.
            for pattern in (f"sisa:v1:today:{cid}:{oid}:*", f"sisa:v1:fc:{cid}:{oid}:*"):
                keys = list(redis_client.scan_iter(pattern))
                if keys:
                    redis_client.delete(*keys)
