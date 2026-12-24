"""Integration tests for idempotent bootstrap, MongoDB/Redis contracts, and promotion logic."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from pwdlib import PasswordHash
from pymongo import UpdateOne

from sisa_features.calendar import UTC_TZ
from sisa_ml.bootstrap import (
    _persist_models_with_promotion_order,
    _seed_sales_if_needed,
    run_bootstrap,
)


# --- Lightweight In-Memory MongoDB & Redis Test Doubles ---
class _InMemoryCollection:
    """Minimal pymongo Collection double supporting indexes, upserts, bulk_write, and filters."""

    def __init__(self, name: str, timeseries: dict[str, Any] | None = None) -> None:
        self.name = name
        self.timeseries = timeseries
        self.docs: list[dict[str, Any]] = []
        self.indexes: list[Any] = []

    def create_indexes(self, indexes: list[Any]) -> list[str]:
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
            elif actual != expected:
                return False
        return True

    def _enforce_single_champion_and_sparse_keys(
        self, doc: dict[str, Any], exclude: dict[str, Any] | None = None
    ) -> None:
        if self.name == "model_versions" and doc.get("status") == "champion":
            for other in self.docs:
                if (
                    other is not exclude
                    and other is not doc
                    and other.get("chain_id") == doc.get("chain_id")
                    and other.get("status") == "champion"
                    and other.get("model_version_id") != doc.get("model_version_id")
                ):
                    raise RuntimeError(
                        "E11000 duplicate key error uq_model_versions_single_champion"
                    )
        if self.name == "users":
            for other in self.docs:
                if other is exclude or other is doc:
                    continue
                if other.get("chain_id") == doc.get("chain_id") and other.get("user_id") == doc.get(
                    "user_id"
                ):
                    raise RuntimeError("E11000 duplicate key error uq_users_chain_user")
                if other.get("email") == doc.get("email"):
                    raise RuntimeError("E11000 duplicate key error uq_users_email")
        if self.name == "refresh_tokens":
            for other in self.docs:
                if (
                    other is not exclude
                    and other is not doc
                    and other.get("chain_id") == doc.get("chain_id")
                    and other.get("token_hash") == doc.get("token_hash")
                ):
                    raise RuntimeError("E11000 duplicate key error uq_refresh_tokens_chain_hash")
        if self.name == "webhook_credentials":
            for other in self.docs:
                if other is exclude or other is doc:
                    continue
                if other.get("key_id") == doc.get("key_id"):
                    raise RuntimeError("E11000 duplicate key error uq_webhook_credentials_key")
        if (
            self.name in ("prep_tasks", "waste_logs")
            and "idempotency_key" in doc
            and doc["idempotency_key"] is None
        ):
            raise AssertionError("Null idempotency_key must be omitted for partial string index")

    def count_documents(self, query: dict[str, Any], limit: int = 0) -> int:
        cnt = sum(1 for d in self.docs if self._matches(d, query))
        return min(cnt, limit) if limit > 0 else cnt

    def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        return next((d for d in self.docs if self._matches(d, query)), None)

    def find(self, query: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        q = query or {}
        return [d for d in self.docs if self._matches(d, q)]

    def insert_many(self, docs: list[dict[str, Any]], ordered: bool = True) -> None:
        for d in docs:
            self._enforce_single_champion_and_sparse_keys(d)
            self.docs.append(dict(d))

    def update_one(self, flt: dict[str, Any], update: dict[str, Any], upsert: bool = False) -> None:
        payload = update.get("$set", {})
        set_on_insert = update.get("$setOnInsert", {})
        target = self.find_one(flt)
        if target is not None:
            candidate = {**target, **payload}
            self._enforce_single_champion_and_sparse_keys(candidate, exclude=target)
            target.update(payload)
        elif upsert:
            new_doc = {**flt, **set_on_insert, **payload}
            self._enforce_single_champion_and_sparse_keys(new_doc)
            self.docs.append(new_doc)

    def update_many(self, flt: dict[str, Any], update: dict[str, Any]) -> None:
        payload = update.get("$set", {})
        for d in self.docs:
            if self._matches(d, flt):
                d.update(payload)

    def bulk_write(self, ops: list[UpdateOne], ordered: bool = False) -> None:
        for op in ops:
            self.update_one(op._filter, op._doc, upsert=op._upsert)


class _InMemoryMongoDB:
    """Minimal pymongo Database double enforcing collection creation and unique constraints."""

    def __init__(self) -> None:
        self._collections: dict[str, _InMemoryCollection] = {}

    def list_collection_names(self) -> list[str]:
        return list(self._collections.keys())

    def create_collection(
        self, name: str, timeseries: dict[str, Any] | None = None
    ) -> _InMemoryCollection:
        col = _InMemoryCollection(name, timeseries=timeseries)
        self._collections[name] = col
        return col

    def __getitem__(self, name: str) -> _InMemoryCollection:
        if name not in self._collections:
            self._collections[name] = _InMemoryCollection(name)
        return self._collections[name]


class _InMemoryRedis:
    """Minimal synchronous Redis string + hash double."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.ttls: dict[str, int] = {}

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.kv[key] = str(value)
        if ex is not None:
            self.ttls[key] = ex
        return True

    def get(self, key: str) -> str | None:
        return self.kv.get(key)

    def hset(self, key: str, mapping: dict[str, str]) -> int:
        bucket = self.hashes.setdefault(key, {})
        bucket.update({str(k): str(v) for k, v in mapping.items()})
        return len(mapping)

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def expire(self, key: str, seconds: int) -> bool:
        self.ttls[key] = seconds
        return True


# --- Bootstrap End-to-End & Idempotency Tests ---
def test_bootstrap_end_to_end_and_idempotency(tmp_path: Path) -> None:
    """Verify full bootstrap writes 11 collections, both chains, Redis keys, and is idempotent."""
    db = _InMemoryMongoDB()
    rds = _InMemoryRedis()
    mlflow_uri = (tmp_path / "mlruns").resolve().as_uri()
    ref_date = date(2026, 11, 27)

    # Use 120 days + 4 folds in unit CI test so LightGBM has 9+ training weeks (<10s runtime)
    summary1 = run_bootstrap(
        mlflow_uri=mlflow_uri,
        days=120,
        seed=42,
        reference_date=ref_date,
        folds=4,
        mongo_db=db,
        redis_client=rds,
    )
    assert summary1.status == "ok"
    assert summary1.sales_inserted > 0
    assert summary1.forecasts_upserted == (5 * 8 + 2 * 4) * 7
    assert summary1.prep_tasks_upserted > 0
    assert summary1.lgbm_wape < summary1.seasonal_naive_wape
    assert summary1.champion_model_id == "lgbm_q_v2.5.0"

    # All 14 collections + 35 indexes initialized
    assert len(db.list_collection_names()) == 14
    assert db["sales"].timeseries == {
        "timeField": "ts",
        "metaField": "meta",
        "granularity": "hours",
    }
    total_indexes = sum(len(db[c].indexes) for c in db.list_collection_names())
    assert total_indexes == 35

    # Both chains seeded for multi-tenant isolation tests
    assert len(db["outlets"].find({"chain_id": "chn_kopi_kawan"})) == 5
    assert len(db["outlets"].find({"chain_id": "chn_mamak_maju"})) == 2
    assert len(db["items"].find({"chain_id": "chn_kopi_kawan"})) == 8
    assert len(db["items"].find({"chain_id": "chn_mamak_maju"})) == 4
    assert len(db["waste_logs"].find({"chain_id": "chn_kopi_kawan"})) == 4
    assert len(db["waste_logs"].find({"chain_id": "chn_mamak_maju"})) == 2

    # Phase 5: 6 demo users & 2 encrypted webhook_credentials seeded across both chains
    users = db["users"].find()
    assert len(users) == 6
    ph = PasswordHash.recommended()
    sup_ali = db["users"].find_one({"chain_id": "chn_kopi_kawan", "user_id": "usr_sup_ali"})
    assert sup_ali is not None
    assert sup_ali["outlet_ids"] == ["out_bangsar_01", "out_ss2_05"]
    assert sup_ali["display_initials"] == "AR"
    assert ph.verify("dev-only-sisa-demo-password", sup_ali["password_hash"])
    mmj_sup = db["users"].find_one({"chain_id": "chn_mamak_maju", "user_id": "usr_mmj_sup"})
    assert mmj_sup is not None
    assert mmj_sup["outlet_ids"] == ["out_mamak_kl_01"]
    assert mmj_sup["display_initials"] == "MS"
    for u in users:
        assert u["display_initials"].isalpha() and u["display_initials"].isupper()
        assert "created_at" in u and "updated_at" in u

    wh_creds = db["webhook_credentials"].find()
    assert len(wh_creds) == 2
    for cred in wh_creds:
        assert str(cred["secret_ciphertext"]).startswith("v1:")
        assert "secret" not in cred
        assert cred["is_active"] is True

    # All 3 models stored; single champion invariant honored
    models = db["model_versions"].find()
    assert len(models) == 3
    champions = [m for m in models if m["status"] == "champion"]
    assert len(champions) == 1
    assert champions[0]["algorithm"] == "lgbm_quantile"
    assert len(champions[0]["backtest_folds"]) == 4
    assert len(champions[0]["drift_series"]) == 4

    # Check TTLs on forecasts (365d for day 1 vs 30d for day 2+)
    fc_day1 = db["forecasts"].find_one(
        {"outlet_id": "out_bangsar_01", "item_id": "itm_curry_puff", "horizon_day": 1}
    )
    fc_day2 = db["forecasts"].find_one(
        {"outlet_id": "out_bangsar_01", "item_id": "itm_curry_puff", "horizon_day": 2}
    )
    assert fc_day1 is not None and fc_day2 is not None
    assert (fc_day1["expires_at"] - fc_day2["expires_at"]).days > 300
    assert len(fc_day1["hours"]) == 24

    # Check Redis warmup camelCase keys for both chains
    fc_ver = rds.get("sisa:v1:fc_ver:chn_kopi_kawan:2026-11-27")
    assert fc_ver is not None
    today_raw = rds.get(f"sisa:v1:today:chn_kopi_kawan:out_bangsar_01:2026-11-27:v{fc_ver}")
    assert today_raw is not None
    today_json = json.loads(today_raw)
    assert today_json["outletId"] == "out_bangsar_01"
    assert today_json["timezone"] == "Asia/Kuala_Lumpur"
    assert today_json["freshness"]["status"] == "READY"
    assert len(today_json["tasks"]) > 0
    assert "recommendedPrepQty" in today_json["tasks"][0]

    prep_hash = rds.hgetall("sisa:v1:prep_state:chn_kopi_kawan:out_bangsar_01:2026-11-27")
    assert prep_hash.get("_hydrated") == "1"

    mamak_ver = rds.get("sisa:v1:fc_ver:chn_mamak_maju:2026-11-27")
    assert mamak_ver is not None
    assert rds.get(f"sisa:v1:today:chn_mamak_maju:out_mamak_kl_01:2026-11-27:v{mamak_ver}")

    # Idempotency check: re-run must insert 0 sales and keep counts identical
    sales_count_before = len(db["sales"].docs)
    fc_count_before = len(db["forecasts"].docs)
    task_count_before = len(db["prep_tasks"].docs)

    summary2 = run_bootstrap(
        mlflow_uri=mlflow_uri,
        days=120,
        seed=42,
        reference_date=ref_date,
        folds=4,
        mongo_db=db,
        redis_client=rds,
    )
    assert summary2.sales_inserted == 0
    assert len(db["sales"].docs) == sales_count_before
    assert len(db["forecasts"].docs) == fc_count_before
    assert len(db["prep_tasks"].docs) == task_count_before
    assert len(db["model_versions"].docs) == 3
    assert len(db["users"].docs) == 6
    assert len(db["webhook_credentials"].docs) == 2


def test_bootstrap_skips_demo_seed_in_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify APP_ENV=production initializes 14 collections/35 indexes but skips demo seeding."""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ENABLE_DEMO_LOGIN", "true")
    db = _InMemoryMongoDB()
    rds = _InMemoryRedis()
    mlflow_uri = (tmp_path / "mlruns_prod").resolve().as_uri()

    run_bootstrap(
        mlflow_uri=mlflow_uri,
        days=120,
        seed=42,
        reference_date=date(2026, 11, 27),
        folds=4,
        mongo_db=db,
        redis_client=rds,
    )
    assert len(db.list_collection_names()) == 14
    assert sum(len(db[c].indexes) for c in db.list_collection_names()) == 35
    assert db["users"].docs == []
    assert db["webhook_credentials"].docs == []


def test_negative_promotion_keeps_seasonal_naive_champion() -> None:
    """Prove LightGBM is NOT promoted when its WAPE >= champion or gates fail."""
    db = _InMemoryMongoDB()
    now = datetime.now(UTC_TZ)
    base_doc = {
        "chain_id": "__global__",
        "mlflow_run_id": "run_1",
        "artifact_uri": "file:///tmp",
        "feature_schema_version": "sisa_features_v1.3",
        "trained_at": now,
        "backtest_window": {"start_date": "2026-10-01", "end_date": "2026-11-26", "folds": 4},
        "wape": 0.25,
        "bias": 0.01,
        "pinball_loss": 2.0,
        "metrics_detail": {
            "pinball_p10": 1.4,
            "pinball_p50": 2.8,
            "pinball_p90": 1.8,
            "coverage_80": 0.79,
        },
        "promoted_at": None,
        "promoted_by": None,
    }
    docs = [
        {
            **base_doc,
            "model_version_id": "seasonal_naive_v1.0.0",
            "name": "SN",
            "algorithm": "seasonal_naive",
            "status": "champion",
        },
        {
            **base_doc,
            "model_version_id": "ets_mstl_v1.4.0",
            "name": "ETS",
            "algorithm": "ets",
            "status": "archived",
        },
        {
            **base_doc,
            "model_version_id": "lgbm_q_v2.5.0",
            "name": "LGBM",
            "algorithm": "lgbm_quantile",
            "status": "challenger",
            "wape": 0.28,
        },
    ]

    _persist_models_with_promotion_order(
        db=db,
        model_docs=docs,
        chain_scope="__global__",
        promoted_lgbm=False,
    )

    sn = db["model_versions"].find_one({"model_version_id": "seasonal_naive_v1.0.0"})
    lgbm = db["model_versions"].find_one({"model_version_id": "lgbm_q_v2.5.0"})
    assert sn is not None and sn["status"] == "champion"
    assert lgbm is not None and lgbm["status"] == "challenger"
    assert lgbm["promoted_at"] is None


def test_seed_sales_tops_up_stale_days_without_duplicating_live_uploads() -> None:
    """Verify _seed_sales_if_needed fills date gaps after max seed ts and skips existing keys."""

    class _GapSalesCollection(_InMemoryCollection):
        def find(
            self, query: dict[str, Any] | None = None, projection: dict[str, int] | None = None
        ) -> list[dict[str, Any]]:
            _ = projection
            q = query or {}
            res = []
            for d in self.docs:
                ok = True
                for k, expected in q.items():
                    actual = self._get_nested(d, k)
                    if isinstance(expected, dict) and "$gt" in expected:
                        if not (isinstance(actual, datetime) and actual > expected["$gt"]):
                            ok = False
                            break
                    elif actual != expected:
                        ok = False
                        break
                if ok:
                    res.append(d)
            return res

        def aggregate(self, pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
            _ = pipeline
            seed_ts = [
                d["ts"]
                for d in self.docs
                if str(d.get("pos_tx_id", "")).startswith("seed_")
                and self._get_nested(d, "meta.chain_id") == "chn_test"
            ]
            return [{"_id": None, "max_ts": max(seed_ts)}] if seed_ts else []

    db = _InMemoryMongoDB()
    db._collections["sales"] = _GapSalesCollection("sales")

    t0 = datetime(2026, 11, 30, 10, 0, tzinfo=UTC_TZ)
    t1 = t0 + timedelta(days=1)
    t2 = t0 + timedelta(days=2)
    db["sales"].docs.extend(
        [
            {
                "ts": t0,
                "meta": {"chain_id": "chn_test", "outlet_id": "out_1", "item_id": "itm_1"},
                "pos_tx_id": "seed_out_1_itm_1_20261130T10",
                "units_sold": 5,
            },
            {
                "ts": t1,
                "meta": {"chain_id": "chn_test", "outlet_id": "out_1", "item_id": "itm_1"},
                "pos_tx_id": "csv_live_upload_1",
                "units_sold": 12,
            },
        ]
    )

    sales_df = pl.DataFrame(
        {
            "chain_id": ["chn_test", "chn_test", "chn_test"],
            "outlet_id": ["out_1", "out_1", "out_1"],
            "item_id": ["itm_1", "itm_1", "itm_1"],
            "ts": [t0, t1, t2],
            "business_date": ["2026-11-30", "2026-12-01", "2026-12-02"],
            "hour_myt": [18, 18, 18],
            "units_sold": [5, 7, 9],
            "gross_revenue_myr": [25.0, 35.0, 45.0],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("us", "UTC")))

    inserted, had_existing = _seed_sales_if_needed(db, sales_df, ["chn_test"])
    assert had_existing is True
    assert inserted == 1  # Only t2 inserted; t0 already seeded and t1 already uploaded via CSV
    t1_docs = [d for d in db["sales"].docs if d["ts"] == t1]
    assert len(t1_docs) == 1 and t1_docs[0]["pos_tx_id"] == "csv_live_upload_1"
    t2_docs = [d for d in db["sales"].docs if d["ts"] == t2]
    assert len(t2_docs) == 1 and t2_docs[0]["units_sold"] == 9
