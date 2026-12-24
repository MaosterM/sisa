"""Idempotent MongoDB 7 collection and index initializer for Sisa."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pymongo import ASCENDING, DESCENDING, IndexModel
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import CollectionInvalid


# --- Index Specification Model ---
@dataclass(frozen=True)
class CollectionSpec:
    """Declarative specification of a MongoDB collection and its indexes."""

    name: str
    indexes: tuple[IndexModel, ...]
    timeseries: dict[str, Any] | None = None


# --- MongoDB 7 Collection & Index Definitions ---
SALES_TIMESERIES_CONFIG: dict[str, Any] = {
    "timeField": "ts",
    "metaField": "meta",
    "granularity": "hours",
}

COLLECTION_SPECS: tuple[CollectionSpec, ...] = (
    # 1. sales (native MongoDB 7 time-series collection)
    CollectionSpec(
        name="sales",
        timeseries=SALES_TIMESERIES_CONFIG,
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
    # 2. outlets
    CollectionSpec(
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
    # 3. items
    CollectionSpec(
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
    # 4. forecasts
    CollectionSpec(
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
    # 5. prep_tasks (partialFilterExpression avoids compound sparse E11000 bug)
    CollectionSpec(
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
    # 6. waste_logs (partialFilterExpression avoids compound sparse E11000 bug)
    CollectionSpec(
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
    # 7. model_versions
    CollectionSpec(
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
    # 8. ingestion_dedup
    CollectionSpec(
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
    # 9. ingestion_csv_ranges
    CollectionSpec(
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
    # 10. job_runs
    CollectionSpec(
        name="job_runs",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("business_date", ASCENDING)],
                unique=True,
                name="uq_job_runs_chain_date",
            ),
        ),
    ),
    # 11. job_dlq
    CollectionSpec(
        name="job_dlq",
        indexes=(
            IndexModel(
                [("chain_id", ASCENDING), ("business_date", DESCENDING), ("failed_at", DESCENDING)],
                name="idx_job_dlq_chain_date_failed",
            ),
        ),
    ),
    # 12. users (sole PDPA-restricted store for staff full_name, email, password_hash)
    CollectionSpec(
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
    # 13. refresh_tokens (rotated SHA-256 refresh hashes & family reuse tracking)
    CollectionSpec(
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
    # 14. webhook_credentials (encrypted per-chain POS HMAC secrets)
    CollectionSpec(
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


# --- Idempotent Collection & Index Bootstrap ---
async def ensure_collections_and_indexes(db: AsyncDatabase[Any]) -> None:
    """Create all 14 Sisa MongoDB 7 collections (including sales time-series) and 35 indexes."""
    existing = set(await db.list_collection_names())

    for spec in COLLECTION_SPECS:
        if spec.name not in existing:
            try:
                if spec.timeseries is not None:
                    await db.create_collection(spec.name, timeseries=spec.timeseries)
                else:
                    await db.create_collection(spec.name)
            except CollectionInvalid:
                # Concurrent worker startup may have created the collection already
                pass

        if spec.indexes:
            await db[spec.name].create_indexes(list(spec.indexes))
