"""Smoke and contract tests for Sisa API skeleton, live /healthz, DB specs, and ARQ."""

from typing import Any

from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from app.db.indexes import COLLECTION_SPECS, SALES_TIMESERIES_CONFIG
from app.main import SISA_TIMEZONE, app
from app.worker.arq_app import WorkerSettings, health_ping
from tests.conftest import LIVE_MONGO_AVAILABLE, LIVE_REDIS_AVAILABLE


# --- /healthz Endpoint Tests ---
def test_healthz_sync_client() -> None:
    """Verify GET /healthz returns the health contract via TestClient."""
    with TestClient(app) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    payload = response.json()
    assert set(payload.keys()) == {"status", "mongo", "redis", "mlflow", "timezone"}
    assert payload["status"] == "ok"
    assert payload["timezone"] == SISA_TIMEZONE


async def test_healthz_async_client() -> None:
    """Verify GET /healthz via httpx.AsyncClient with ASGITransport."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json()["timezone"] == "Asia/Kuala_Lumpur"


async def test_healthz_reports_live_mongo_and_redis(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Verify GET /healthz reports ok for active MongoDB and Redis handles."""
    response = await api_client.get("/healthz")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["mongo"] == "ok"
    assert payload["redis"] == "ok"
    assert payload["timezone"] == "Asia/Kuala_Lumpur"
    if LIVE_MONGO_AVAILABLE and LIVE_REDIS_AVAILABLE:
        assert test_env["db_mode"] == "live"


# --- Cross-Package ML Import Test ---
def test_ml_package_imports_from_api() -> None:
    """Verify api environment resolves sisa_features and sisa_ml cleanly."""
    import sisa_features
    import sisa_ml

    assert sisa_features.__version__ == "0.1.0"
    assert sisa_ml.__version__ == "0.1.0"


# --- MongoDB Index Definition Tests ---
def test_mongodb_collection_and_index_specs() -> None:
    """Verify all 14 collections, 35 indexes, sales time-series config, and security indexes."""
    spec_by_name = {spec.name: spec for spec in COLLECTION_SPECS}
    expected_collections = {
        "sales",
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
        "users",
        "refresh_tokens",
        "webhook_credentials",
    }
    assert set(spec_by_name.keys()) == expected_collections
    assert sum(len(spec.indexes) for spec in COLLECTION_SPECS) == 35

    assert spec_by_name["sales"].timeseries == SALES_TIMESERIES_CONFIG
    assert SALES_TIMESERIES_CONFIG == {
        "timeField": "ts",
        "metaField": "meta",
        "granularity": "hours",
    }

    for coll_name in ("prep_tasks", "waste_logs"):
        idem_indexes = [
            idx.document
            for idx in spec_by_name[coll_name].indexes
            if "idempotency_key" in idx.document["key"]
        ]
        assert len(idem_indexes) == 1
        assert idem_indexes[0].get("unique") is True
        assert idem_indexes[0].get("sparse") is None
        assert idem_indexes[0].get("partialFilterExpression") == {
            "idempotency_key": {"$type": "string"}
        }

    champion_indexes = [
        idx.document
        for idx in spec_by_name["model_versions"].indexes
        if idx.document.get("name") == "uq_model_versions_single_champion"
    ]
    assert len(champion_indexes) == 1
    assert champion_indexes[0].get("unique") is True
    assert champion_indexes[0].get("partialFilterExpression") == {"status": "champion"}

    users_idx = {idx.document["name"]: idx.document for idx in spec_by_name["users"].indexes}
    assert set(users_idx.keys()) == {
        "uq_users_chain_user",
        "uq_users_chain_email",
        "uq_users_email",
        "idx_users_chain_role_active",
    }
    assert users_idx["uq_users_chain_user"].get("unique") is True
    assert users_idx["uq_users_chain_email"].get("unique") is True
    assert users_idx["uq_users_email"].get("unique") is True

    rt_idx = {idx.document["name"]: idx.document for idx in spec_by_name["refresh_tokens"].indexes}
    assert set(rt_idx.keys()) == {
        "uq_refresh_tokens_chain_hash",
        "idx_refresh_tokens_chain_family_revoked",
        "ttl_refresh_tokens_expires_at",
    }
    assert rt_idx["uq_refresh_tokens_chain_hash"].get("unique") is True
    assert rt_idx["ttl_refresh_tokens_expires_at"].get("expireAfterSeconds") == 0

    wh_idx = {
        idx.document["name"]: idx.document for idx in spec_by_name["webhook_credentials"].indexes
    }
    assert set(wh_idx.keys()) == {
        "uq_webhook_credentials_chain_key",
        "uq_webhook_credentials_key",
    }
    assert wh_idx["uq_webhook_credentials_chain_key"].get("unique") is True
    assert wh_idx["uq_webhook_credentials_key"].get("unique") is True


# --- ARQ Worker Entrypoint Test ---
async def test_arq_worker_settings_and_health_ping() -> None:
    """Verify ARQ WorkerSettings exposes Redis settings and executable health_ping task."""
    assert health_ping in WorkerSettings.functions
    assert WorkerSettings.redis_settings is not None
    result = await health_ping({})
    assert result == {"status": "ok", "worker": "sisa_arq"}
