# Tier 3 E2E Tests: Cross-Feature Pairwise Integration Combinations (T3-E2E-01..10).

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
import pytest
import redis
from pymongo.database import Database

from conftest import E2EConfig
from helpers.csv_factory import build_90_day_sales_csv
from helpers.http_client import SisaApiClient
from helpers.schemas import (
    DataQualityReportModel,
    ForecastGridResponseModel,
    ForecastSeriesResponseModel,
    ModelListResponseModel,
    PosWebhookResponseModel,
    PrepTaskModel,
    PrepTodayResponseModel,
    PublicModelCardResponseModel,
    WasteLogEntryModel,
    WasteLogPageModel,
    WasteSummaryResponseModel,
)

MYT = ZoneInfo("Asia/Kuala_Lumpur")


# --- Tenant-Scoped Challenger Staging Helper ---
def _stage_qualifying_challenger(
    ds_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
) -> tuple[str, str | None]:
    """Find an existing qualifying challenger or stage a tenant-scoped candidate."""
    models = ModelListResponseModel.model_validate(ds_client.get_models().json())
    champ = next(v for v in models.versions if v.modelVersionId == models.championModelId)
    for cand in models.versions:
        if cand.modelVersionId == champ.modelVersionId:
            continue
        if (
            cand.pinballLoss <= champ.pinballLoss * 0.98
            and cand.wape <= champ.wape
            and abs(cand.bias) <= 0.03
            and 0.74 <= cand.metricsDetail.coverage80 <= 0.86
        ):
            return cand.modelVersionId, None

    # Clone __global__ docs into ds_client.chain_id first so staged challenger never enters __global__
    if champ.chainId == "__global__" or (
        mongo_db["model_versions"].count_documents({"chain_id": ds_client.chain_id}) == 0
    ):
        global_docs = list(mongo_db["model_versions"].find({"chain_id": "__global__"}))
        if global_docs:
            clone_docs = [
                {
                    **{k: v for k, v in gdoc.items() if k != "_id"},
                    "chain_id": ds_client.chain_id,  # Scope cloned baseline models to tenant chain
                }
                for gdoc in global_docs
            ]
            mongo_db["model_versions"].insert_many(clone_docs, ordered=False)

    staged_id = f"lgbm_t3_cand_{uuid.uuid4().hex[:8]}"
    orig = mongo_db["model_versions"].find_one(
        {"chain_id": ds_client.chain_id, "model_version_id": champ.modelVersionId},
    )
    assert orig is not None
    doc = {k: v for k, v in orig.items() if k != "_id"}
    doc.update(
        {
            "chain_id": ds_client.chain_id,  # Scope staged candidate strictly to caller's chain
            "model_version_id": staged_id,
            "name": f"Tier3 Challenger {staged_id[-4:]}",
            "algorithm": "lgbm_quantile",
            "status": "challenger",
            "wape": round(max(0.01, champ.wape * 0.91), 4),
            "pinball_loss": round(max(0.01, champ.pinballLoss * 0.91), 4),
            "bias": 0.005,
            "metrics_detail": {
                "pinball_p10": round(max(0.01, champ.metricsDetail.pinballP10 * 0.91), 4),
                "pinball_p50": round(max(0.01, champ.metricsDetail.pinballP50 * 0.91), 4),
                "pinball_p90": round(max(0.01, champ.metricsDetail.pinballP90 * 0.91), 4),
                "coverage_80": 0.80,
            },
            "promoted_at": None,
            "promoted_by": None,
        },
    )
    mongo_db["model_versions"].insert_one(doc)
    return staged_id, staged_id


@pytest.mark.tier3
@pytest.mark.ingestion
@pytest.mark.serving
def test_t3_e2e_01_csv_ingest_to_sales_ts_and_forecasts_prep(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
    today_myt_date: Any,
) -> None:
    """T3-E2E-01: Onboard new SKU itm_e2e_kuih + 90d CSV -> verify sales TS buckets & forecast serving."""
    chain_id = ephemeral_chain_factory("t3_01")
    now_utc = datetime.now(UTC)
    mongo_db["outlets"].insert_one(
        {
            "outlet_id": "out_kuih_01",
            "chain_id": chain_id,
            "code": "KUIH-01",
            "name": "Kuih Test Outlet",
            "state": "WPKL",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 0,
            "halal_status": "halal_certified",
            "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
            "location": {"lat": 3.1304, "lon": 101.6712, "weather_grid_id": "my_kl_03"},
            "stations": ["Pastry Counter"],
            "pos_provider": "csv",
            "is_active": True,
            "created_at": now_utc,
            "updated_at": now_utc,
        },
    )
    mongo_db["items"].insert_one(
        {
            "item_id": "itm_e2e_kuih",
            "chain_id": chain_id,
            "sku_code": "PST-KUIH-99",
            "name": "Kuih Seri Muka",
            "category": "pastry",
            "station": "Pastry Counter",
            "unit": "pcs",
            "unit_weight_kg": 0.09,
            "batch_size": 1,
            "shelf_life_hours": 1,
            "unit_cost_myr": 1.00,
            "selling_price_myr": 3.00,
            "disposal_cost_myr": 0.0,
            "salvage_value_myr": 0.0,
            "margin_cu_myr": 2.00,
            "waste_cost_co_myr": 1.00,
            "critical_ratio": 0.6667,
            "pos_aliases": ["Seri Muka"],
            "outlet_overrides": {},
            "is_active": True,
            "updated_at": now_utc,
        },
    )

    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")
    csv_text = build_90_day_sales_csv(
        end_date=today_myt_date,
        days=90,
        outlet_code="KUIH-01",
        sku_code="PST-KUIH-99",
        unit_price=3.00,
    )
    ing_res = scoped.ingest_csv(csv_text, filename="kuih_90d.csv")
    assert ing_res.status_code in (200, 201), ing_res.response.text
    report = DataQualityReportModel.model_validate(ing_res.json())
    assert report.dateSpanDays == 90
    assert report.validRows == 270

    assert (
        mongo_db["sales"].count_documents(
            {"meta.chain_id": chain_id, "meta.item_id": "itm_e2e_kuih"}
        )
        == 270
    )

    # Poll until async ARQ recompute_chain_features finishes populating the 24-hour forecast series
    deadline = time.monotonic() + 20.0
    series: ForecastSeriesResponseModel | None = None
    while True:
        fc_res = scoped.get_forecasts("out_kuih_01", "itm_e2e_kuih", start_date=today_myt, days=1)
        assert fc_res.status_code == 200, fc_res.response.text
        candidate = ForecastSeriesResponseModel.model_validate(fc_res.json())
        if len(candidate.points) == 24:
            series = candidate
            break
        if time.monotonic() >= deadline:
            pytest.fail(
                f"Timed out waiting 20s for 24 forecast points on {chain_id}; "
                f"got {len(candidate.points)}",
            )
        time.sleep(0.25)

    assert series is not None
    assert len(series.points) == 24
    prep_res = scoped.get_prep_today("out_kuih_01", today_myt)
    assert prep_res.status_code == 200
    PrepTodayResponseModel.model_validate(prep_res.json())


@pytest.mark.tier3
@pytest.mark.waste
@pytest.mark.serving
def test_t3_e2e_02_item_economics_newsvendor_reprojection_preserves_checkoffs(
    api_client: SisaApiClient,
    sup_client_a: SisaApiClient,
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    restore_item_state: Any,
    today_myt: str,
) -> None:
    """T3-E2E-02: PATCH /v1/items updates CR, bumps settings_ver & fc_ver, and keeps checkoffs intact."""
    restore_item_state("itm_curry_puff")
    sup = sup_client_a

    prep_before = PrepTodayResponseModel.model_validate(
        api_client.get_prep_today("out_bangsar_01", today_myt).json(),
    )
    karipap_task = next(
        t for t in prep_before.tasks if t.itemId == "itm_curry_puff" and t.hour == 8
    )

    try:
        sup.patch_prep_task(
            karipap_task.taskId,
            {
                "status": "completed",
                "actualPreppedQty": 50,
                "idempotencyKey": f"t3_chk_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )

        s_ver_before = int(
            cast(str | None, redis_client.get(f"sisa:v1:settings_ver:{e2e_config.chain_id}")) or 0
        )
        fc_ver_before = redis_client.get(f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}")

        patch_res = api_client.patch_item(
            "itm_curry_puff",
            {"sellingPriceMyr": 6.00, "batchSize": 6},
        )
        assert patch_res.status_code == 200, patch_res.response.text

        s_ver_after = int(
            cast(str | None, redis_client.get(f"sisa:v1:settings_ver:{e2e_config.chain_id}")) or 0
        )
        fc_ver_after = redis_client.get(f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}")
        assert s_ver_after > s_ver_before
        assert fc_ver_after != fc_ver_before

        prep_after = PrepTodayResponseModel.model_validate(
            api_client.get_prep_today("out_bangsar_01", today_myt).json(),
        )
        fc_after = ForecastSeriesResponseModel.model_validate(
            api_client.get_forecasts(
                "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
            ).json(),
        )
        updated_task = next(t for t in prep_after.tasks if t.taskId == karipap_task.taskId)
        assert updated_task.status == "completed"
        assert updated_task.actualPreppedQty == 50
        assert updated_task.recommendedPrepQty % 6 == 0
        assert (
            fc_after.criticalRatio > prep_before.tasks[0].criticalRatio
            or updated_task.criticalRatio > karipap_task.criticalRatio
        )
        assert all(pt.recommendedPrepQty % 6 == 0 for pt in fc_after.points)
    finally:
        sup.patch_prep_task(
            karipap_task.taskId,
            {
                "status": karipap_task.status,
                "actualPreppedQty": karipap_task.actualPreppedQty,
                "idempotencyKey": f"t3_rst_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )


@pytest.mark.tier3
@pytest.mark.models
@pytest.mark.public
def test_t3_e2e_03_model_promotion_propagates_to_today_forecasts_and_public_card(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    public_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
    restore_champion_state: None,
) -> None:
    """T3-E2E-03: Model promotion updates fc_ver, /prep/today, /forecasts, and /public/* consistently."""
    ds = ds_client_a
    # Stage candidate strictly under ds_client_a's tenant chain
    cand_id, staged_id = _stage_qualifying_challenger(ds, mongo_db)
    ver_before = redis_client.get(f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}")
    try:
        promo = ds.promote_model(cand_id, promoted_by="usr_ds_admin")
        assert promo.status_code == 200, promo.response.text
        ver_after = redis_client.get(f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}")
        assert ver_after != ver_before

        today = PrepTodayResponseModel.model_validate(
            api_client.get_prep_today("out_bangsar_01", today_myt).json(),
        )
        fc = ForecastSeriesResponseModel.model_validate(
            api_client.get_forecasts(
                "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
            ).json(),
        )
        pub_sf = ForecastSeriesResponseModel.model_validate(
            public_client.get_public_sample_forecast().json(),
        )
        pub_mc = PublicModelCardResponseModel.model_validate(
            public_client.get_public_model_card().json(),
        )
        assert today.modelVersionId == cand_id
        assert fc.modelVersionId == cand_id
        assert pub_sf.modelVersionId == cand_id
        assert pub_mc.champion.modelVersionId == cand_id
    finally:
        # Wait for background ARQ infer_chain_forecasts to finish before staged cleanup & restore_champion_state
        arq_job_id = f"infer:{e2e_config.chain_id}:{today_myt}:{cand_id}"
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            in_flight = bool(
                redis_client.exists(f"arq:job:{arq_job_id}")
                or redis_client.exists(f"arq:in-progress:{arq_job_id}")
            )
            job_run = mongo_db["job_runs"].find_one(
                {"chain_id": e2e_config.chain_id, "business_date": today_myt}
            )
            running = bool(job_run and job_run.get("status") == "running")
            if not in_flight and not running:
                break
            time.sleep(0.2)
        if staged_id:
            mongo_db["model_versions"].delete_many(
                {"chain_id": ds.chain_id, "model_version_id": staged_id}
            )


@pytest.mark.tier3
@pytest.mark.serving
@pytest.mark.waste
def test_t3_e2e_04_prep_checkoff_and_waste_log_summary_invalidation(
    sup_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T3-E2E-04: Prep checkoff + waste log invalidates summary cache and updates kg/MYR totals."""
    sup = sup_client_a
    prep = PrepTodayResponseModel.model_validate(
        sup.get_prep_today("out_bangsar_01", today_myt).json(),
    )
    target = next(t for t in prep.tasks if t.itemId == "itm_curry_puff" and t.hour == 8)

    sum_before = WasteSummaryResponseModel.model_validate(
        sup.get_waste_summary(outlet_id="out_bangsar_01", days=7).json(),
    )
    created_id: str | None = None
    try:
        sup.patch_prep_task(
            target.taskId,
            {
                "status": "completed",
                "actualPreppedQty": 55,
                "idempotencyKey": f"t3_w_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )
        w_res = sup.create_waste_log(
            {
                "outletId": "out_bangsar_01",
                "itemId": "itm_curry_puff",
                "qtyUnits": 7,
                "reason": "over_prepped",
                "idempotencyKey": f"t3_wst_{uuid.uuid4().hex[:8]}",
            },
        )
        assert w_res.status_code == 201
        created_id = w_res.json()["wasteLogId"]

        sum_after = WasteSummaryResponseModel.model_validate(
            sup.get_waste_summary(outlet_id="out_bangsar_01", days=7).json(),
        )
        assert sum_after.entryCount == sum_before.entryCount + 1
        assert sum_after.totalKg == pytest.approx(sum_before.totalKg + 0.595, abs=0.02)
        assert sum_after.totalMyrLoss == pytest.approx(sum_before.totalMyrLoss + 7.70, abs=0.02)
    finally:
        if created_id:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": created_id},
            )
        # Clear cached waste_sum keys so immediate re-runs recompute fresh counts from MongoDB
        waste_keys = list(redis_client.scan_iter(f"sisa:v1:waste_sum:{e2e_config.chain_id}:*"))
        if waste_keys:
            redis_client.delete(*waste_keys)
        sup.patch_prep_task(
            target.taskId,
            {
                "status": target.status,
                "actualPreppedQty": target.actualPreppedQty,
                "idempotencyKey": f"t3_w_rst_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )


@pytest.mark.tier3
@pytest.mark.tenancy
def test_t3_e2e_05_multi_tenancy_isolation_across_all_slices(
    api_client: SisaApiClient,
    api_client_b: SisaApiClient,
    cleanup_created_outlets: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
    today_myt_date: Any,
) -> None:
    """T3-E2E-05: Full write activity under chn_mamak_maju leaves chn_kopi_kawan completely isolated."""
    a_outlets_before = len(api_client.get_outlets().json())
    a_items_before = len(api_client.get_items(limit=50).json()["items"])
    a_sum_before = WasteSummaryResponseModel.model_validate(
        api_client.get_waste_summary(days=7).json(),
    )

    b_outlet_id = f"out_b_iso_{uuid.uuid4().hex[:6]}"
    cleanup_created_outlets(b_outlet_id, e2e_config.chain_b_id)
    b_outlets = api_client_b.get_outlets().json()
    b_items = api_client_b.get_items(limit=20).json()["items"]
    assert len(b_outlets) >= 1 and len(b_items) >= 1

    created_waste_id: str | None = None
    try:
        b_create = api_client_b.create_outlet(
            {
                "outletId": b_outlet_id,
                "code": f"MM-{b_outlet_id[-3:].upper()}",
                "name": "Mamak Isolation Branch",
                "state": "WPKL",
                "weekendPattern": "SAT_SUN",
                "schoolGroup": "B",
                "businessDayCutoffHour": 4,
                "halalStatus": "muslim_friendly",
                "operatingHours": {"openHour": 0, "closeHour": 23, "is24h": True},
                "stations": ["Hot Kitchen"],
                "posProvider": "storehub",
            },
        )
        assert b_create.status_code in (200, 201), b_create.response.text
        csv_text = build_90_day_sales_csv(
            end_date=today_myt_date,
            days=2,
            outlet_code=b_outlets[0]["code"],
            sku_code=b_items[0]["skuCode"],
        )
        api_client_b.ingest_csv(csv_text, filename="b_iso.csv")
        w_res = api_client_b.create_waste_log(
            {
                "outletId": b_outlets[0]["outletId"],
                "itemId": b_items[0]["itemId"],
                "qtyUnits": 5,
                "reason": "other",
                "idempotencyKey": f"t3_b_wst_{uuid.uuid4().hex[:8]}",
            },
        )
        if w_res.status_code == 201:
            created_waste_id = w_res.json()["wasteLogId"]

        assert len(api_client.get_outlets().json()) == a_outlets_before
        assert len(api_client.get_items(limit=50).json()["items"]) == a_items_before
        a_sum_after = WasteSummaryResponseModel.model_validate(
            api_client.get_waste_summary(days=7).json(),
        )
        assert a_sum_after.entryCount == a_sum_before.entryCount
        assert a_sum_after.totalMyrLoss == pytest.approx(a_sum_before.totalMyrLoss, abs=1e-2)
    finally:
        if created_waste_id:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_b_id, "waste_log_id": created_waste_id},
            )


@pytest.mark.tier3
@pytest.mark.waste
def test_t3_e2e_06_unit_cost_edit_preserves_historical_waste_snapshots(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    restore_item_state: Any,
) -> None:
    """T3-E2E-06: Historical waste log keeps unitCostMyrSnapshot=1.10 after item unitCostMyr changes to 2.00."""
    restore_item_state("itm_curry_puff")
    created_ids: list[str] = []
    try:
        r1 = api_client.create_waste_log(
            {
                "outletId": "out_bangsar_01",
                "itemId": "itm_curry_puff",
                "qtyUnits": 10,
                "reason": "end_of_day_unsold",
                "idempotencyKey": f"t3_snap1_{uuid.uuid4().hex[:8]}",
            },
        )
        assert r1.status_code == 201
        w1 = WasteLogEntryModel.model_validate(r1.json())
        created_ids.append(w1.wasteLogId)
        assert w1.myrLoss == pytest.approx(11.00, abs=0.01)

        api_client.patch_item("itm_curry_puff", {"unitCostMyr": 2.00})
        r2 = api_client.create_waste_log(
            {
                "outletId": "out_bangsar_01",
                "itemId": "itm_curry_puff",
                "qtyUnits": 10,
                "reason": "end_of_day_unsold",
                "idempotencyKey": f"t3_snap2_{uuid.uuid4().hex[:8]}",
            },
        )
        assert r2.status_code == 201
        w2 = WasteLogEntryModel.model_validate(r2.json())
        created_ids.append(w2.wasteLogId)
        assert w2.myrLoss == pytest.approx(20.00, abs=0.01)

        page = WasteLogPageModel.model_validate(
            api_client.get_waste_logs(outlet_id="out_bangsar_01", limit=20).json(),
        )
        w1_refetch = next(e for e in page.items if e.wasteLogId == w1.wasteLogId)
        assert w1_refetch.myrLoss == pytest.approx(11.00, abs=0.01)
    finally:
        if created_ids:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": {"$in": created_ids}},
            )


@pytest.mark.tier3
@pytest.mark.ingestion
@pytest.mark.waste
def test_t3_e2e_07_pos_webhook_voids_on_cutoff_4_outlet_and_sales_ts(
    api_client: SisaApiClient,
    cleanup_created_outlets: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T3-E2E-07: 24h cutoff_hour=4 outlet maps 01:20 sale (+10) & 01:45 void (-3) to prior businessDate."""
    oid = f"out_e2e_c4_{uuid.uuid4().hex[:6]}"
    cleanup_created_outlets(oid)
    c_res = api_client.create_outlet(
        {
            "outletId": oid,
            "code": f"C4-{oid[-3:].upper()}",
            "name": "24h Mamak Cutoff 4",
            "state": "WPKL",
            "weekendPattern": "SAT_SUN",
            "schoolGroup": "B",
            "businessDayCutoffHour": 4,
            "halalStatus": "halal_certified",
            "operatingHours": {"openHour": 0, "closeHour": 23, "is24h": True},
            "stations": ["Hot Kitchen"],
            "posProvider": "storehub",
        },
    )
    assert c_res.status_code in (200, 201), c_res.response.text

    tx_id = f"c4_tx_{uuid.uuid4().hex[:8]}"
    ts_sale = datetime(
        today_myt_date.year, today_myt_date.month, today_myt_date.day, 1, 20, tzinfo=MYT
    ).isoformat()
    ts_void = datetime(
        today_myt_date.year, today_myt_date.month, today_myt_date.day, 1, 45, tzinfo=MYT
    ).isoformat()

    wh = api_client.ingest_pos_webhook(
        {
            "provider": "storehub",
            "outletId": oid,
            "events": [
                {
                    "posTxId": tx_id,
                    "lineSeq": 1,
                    "outletId": oid,
                    "sku": "PST-KRP-01",
                    "timestamp": ts_sale,
                    "unitsSold": 10,
                    "unitPriceMyr": 3.50,
                    "eventType": "sale",
                },
                {
                    "posTxId": f"{tx_id}_v",
                    "lineSeq": 1,
                    "outletId": oid,
                    "sku": "PST-KRP-01",
                    "timestamp": ts_void,
                    "unitsSold": -3,
                    "unitPriceMyr": 3.50,
                    "eventType": "void",
                    "refPosTxId": tx_id,
                },
            ],
        },
    )
    assert wh.status_code in (200, 201, 202), wh.response.text
    assert PosWebhookResponseModel.model_validate(wh.json()).acceptedCount == 2

    # Replay same batch -> deduplicatedCount == 2.
    wh_dup = api_client.ingest_pos_webhook(
        {
            "provider": "storehub",
            "outletId": oid,
            "events": [
                {
                    "posTxId": tx_id,
                    "lineSeq": 1,
                    "outletId": oid,
                    "sku": "PST-KRP-01",
                    "timestamp": ts_sale,
                    "unitsSold": 10,
                    "unitPriceMyr": 3.50,
                    "eventType": "sale",
                },
            ],
        },
    )
    assert PosWebhookResponseModel.model_validate(wh_dup.json()).deduplicatedCount == 1

    prev_bdate = (today_myt_date - timedelta(days=1)).isoformat()
    docs = list(
        mongo_db["sales"].find({"meta.chain_id": e2e_config.chain_id, "meta.outlet_id": oid})
    )
    assert sum(d["units_sold"] for d in docs) == 7
    assert all(d["business_date"] == prev_bdate for d in docs)


@pytest.mark.tier3
@pytest.mark.serving
@pytest.mark.waste
def test_t3_e2e_08_fallback_tier1_with_prep_checkoffs_and_waste_logs(
    sup_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T3-E2E-08: Under FALLBACK_PRIOR_HORIZON (T+2d), supervisor checkoffs & waste logs succeed."""
    target_date = (today_myt_date + timedelta(days=2)).isoformat()
    sup = sup_client_a

    prep = PrepTodayResponseModel.model_validate(
        sup.get_prep_today("out_bangsar_01", target_date).json(),
    )
    assert prep.isFallback is True
    assert prep.freshness.status == "FALLBACK_PRIOR_HORIZON"
    task = prep.tasks[0]
    waste_id: str | None = None
    try:
        p_res = sup.patch_prep_task(
            task.taskId,
            {
                "status": "completed",
                "actualPreppedQty": 30,
                "idempotencyKey": f"t3_fb_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=target_date,
        )
        assert p_res.status_code == 200
        assert PrepTaskModel.model_validate(p_res.json()).status == "completed"

        w_res = sup.create_waste_log(
            {
                "outletId": "out_bangsar_01",
                "itemId": "itm_curry_puff",
                "qtyUnits": 3,
                "businessDate": target_date,
                "reason": "other",
                "idempotencyKey": f"t3_fb_w_{uuid.uuid4().hex[:8]}",
            },
        )
        assert w_res.status_code == 201
        waste_id = w_res.json()["wasteLogId"]
    finally:
        mongo_db["prep_tasks"].delete_many(
            {"chain_id": e2e_config.chain_id, "business_date": target_date, "task_id": task.taskId},
        )
        # Remove Redis prep_state and waste_sum caches for the T+2d test artifacts
        redis_client.delete(
            f"sisa:v1:prep_state:{e2e_config.chain_id}:out_bangsar_01:{target_date}",
        )
        if waste_id:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": waste_id},
            )
            waste_keys = list(redis_client.scan_iter(f"sisa:v1:waste_sum:{e2e_config.chain_id}:*"))
            if waste_keys:
                redis_client.delete(*waste_keys)


@pytest.mark.tier3
@pytest.mark.waste
@pytest.mark.serving
def test_t3_e2e_09_outlet_override_affects_grid_and_waste_log_only_for_target_outlet(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    restore_item_state: Any,
    today_myt: str,
) -> None:
    """T3-E2E-09: outletOverrides.out_ss2_05 sets cost=1.80 & batch=4 without affecting Bangsar."""
    restore_item_state("itm_curry_puff")
    patch = api_client.patch_item(
        "itm_curry_puff",
        {
            "outletOverrides": {
                "out_ss2_05": {
                    "unitCostMyr": 1.80,
                    "sellingPriceMyr": 4.50,
                    "batchSize": 4,
                },
            },
        },
    )
    assert patch.status_code == 200

    grid = ForecastGridResponseModel.model_validate(
        api_client.get_forecasts_grid("out_ss2_05", business_date=today_myt, limit=200).json(),
    )
    ss2_rows = [r for r in grid.items if r.itemId == "itm_curry_puff"]
    assert len(ss2_rows) > 0
    assert all(r.recommendedPrepQty % 4 == 0 for r in ss2_rows)

    created_ids: list[str] = []
    try:
        w_ss2 = WasteLogEntryModel.model_validate(
            api_client.create_waste_log(
                {
                    "outletId": "out_ss2_05",
                    "itemId": "itm_curry_puff",
                    "qtyUnits": 5,
                    "reason": "end_of_day_unsold",
                    "idempotencyKey": f"t3_ovr1_{uuid.uuid4().hex[:8]}",
                },
            ).json(),
        )
        created_ids.append(w_ss2.wasteLogId)
        assert w_ss2.myrLoss == pytest.approx(9.00, abs=0.01)  # 5 * 1.80

        w_bg = WasteLogEntryModel.model_validate(
            api_client.create_waste_log(
                {
                    "outletId": "out_bangsar_01",
                    "itemId": "itm_curry_puff",
                    "qtyUnits": 5,
                    "reason": "end_of_day_unsold",
                    "idempotencyKey": f"t3_ovr2_{uuid.uuid4().hex[:8]}",
                },
            ).json(),
        )
        created_ids.append(w_bg.wasteLogId)
        assert w_bg.myrLoss == pytest.approx(5.50, abs=0.01)  # 5 * 1.10
    finally:
        if created_ids:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": {"$in": created_ids}},
            )


@pytest.mark.tier3
@pytest.mark.public
@pytest.mark.infra
def test_t3_e2e_10_web_proxy_public_endpoints_reflect_live_mutations(
    api_client: SisaApiClient,
    web_client: httpx.Client,
    restore_item_state: Any,
) -> None:
    """T3-E2E-10: {SISA_WEB_URL}/v1/public/* serves fresh un-cached live API JSON after item edit."""
    restore_item_state("itm_curry_puff")
    api_client.patch_item("itm_curry_puff", {"sellingPriceMyr": 4.90})

    direct = ForecastSeriesResponseModel.model_validate(
        api_client.get_public_sample_forecast().json(),
    )
    proxied = ForecastSeriesResponseModel.model_validate(
        web_client.get("/v1/public/sample-forecast").json(),
    )
    assert proxied.criticalRatio == pytest.approx(direct.criticalRatio, abs=1e-4)
    assert proxied.points[8].recommendedPrepQty == direct.points[8].recommendedPrepQty

    card_proxied = PublicModelCardResponseModel.model_validate(
        web_client.get("/v1/public/model-card").json(),
    )
    assert card_proxied.champion.modelVersionId != ""
