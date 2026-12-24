# Tier 4 E2E Tests: Real-World Malaysian F&B Multi-Step Operational Scenarios (T4-E2E-01..06).

from __future__ import annotations

import hashlib
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
import redis
from pymongo.database import Database

from conftest import E2EConfig
from helpers.csv_factory import (
    build_naive_myt_csv,
    build_overlapping_delta_csv,
)
from helpers.http_client import SisaApiClient
from helpers.schemas import (
    DataQualityReportModel,
    ForecastGridResponseModel,
    ForecastSeriesResponseModel,
    MenuItemModel,
    ModelBacktestsResponseModel,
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


@pytest.mark.tier4
@pytest.mark.serving
def test_t4_e2e_01_morning_kopitiam_supervisor_shift_bangsar_and_kota_bharu(
    sup_client_a: SisaApiClient,
    ds_client_a: SisaApiClient,
    client_factory: Any,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T4-E2E-01: Supervisor completes Bangsar morning prep, replays offline idempotency, switches to KB."""
    sup = sup_client_a
    # Provision a dedicated Kota Bharu supervisor via ds_admin so usr_sup_ali remains scoped to Bangsar/SS2.
    kb_email = f"kb_sup_{uuid.uuid4().hex[:8]}@kopikawan.my"
    kb_pw = e2e_config.demo_password
    kb_user_res = ds_client_a.create_user(
        {
            "email": kb_email,
            "fullName": "KB Shift Supervisor",
            "password": kb_pw,
            "role": "supervisor",
            "outletIds": ["out_kb_04"],
        },
    )
    assert kb_user_res.status_code in (200, 201), kb_user_res.response.text
    kb_user_id = kb_user_res.json()["userId"]
    kb_sup = client_factory(
        e2e_config.chain_id,
        role="supervisor",
        email=kb_email,
        password=kb_pw,
    )

    try:
        # 1. Warm & measure Bangsar /today load (< 300ms SLA).
        sup.get_prep_today("out_bangsar_01", today_myt)
        bg_call = sup.get_prep_today("out_bangsar_01", today_myt)
        assert bg_call.status_code == 200
        assert bg_call.elapsed_ms < 300.0
        bg_prep = PrepTodayResponseModel.model_validate(bg_call.json())

        pastry_task = next(t for t in bg_prep.tasks if t.station == "Pastry Counter")
        kopi_task = next(t for t in bg_prep.tasks if t.station == "Kopi Bar")
        nl_task = next(
            (t for t in bg_prep.tasks if t.itemId == "itm_nasi_lemak"), bg_prep.tasks[-1]
        )

        kb_prep = PrepTodayResponseModel.model_validate(
            kb_sup.get_prep_today("out_kb_04", today_myt).json()
        )
        kb_task = kb_prep.tasks[0]

        idem_nl = f"shift_nl_{uuid.uuid4().hex[:8]}"
        try:
            # 2. Complete morning Pastry & Kopi tasks + override Nasi Lemak qty.
            for tsk, qty in (
                (pastry_task, pastry_task.recommendedPrepQty),
                (kopi_task, kopi_task.recommendedPrepQty),
            ):
                r = sup.patch_prep_task(
                    tsk.taskId,
                    {
                        "status": "completed",
                        "actualPreppedQty": qty,
                        "idempotencyKey": f"shift_{tsk.taskId}_{uuid.uuid4().hex[:6]}",
                    },
                    outlet_id="out_bangsar_01",
                    business_date=today_myt,
                )
                assert r.status_code == 200

            r_nl1 = sup.patch_prep_task(
                nl_task.taskId,
                {"status": "completed", "actualPreppedQty": 35, "idempotencyKey": idem_nl},
                outlet_id="out_bangsar_01",
                business_date=today_myt,
            )
            # Simulate offline tablet queue replay with identical idempotencyKey.
            r_nl2 = sup.patch_prep_task(
                nl_task.taskId,
                {"status": "completed", "actualPreppedQty": 35, "idempotencyKey": idem_nl},
                outlet_id="out_bangsar_01",
                business_date=today_myt,
            )
            assert r_nl1.status_code == 200 and r_nl2.status_code == 200
            assert PrepTaskModel.model_validate(r_nl2.json()).actualPreppedQty == 35

            # 3. Switch to Kota Bharu Kelantan (FRI_SAT) and confirm independent prep_state.
            r_kb = kb_sup.patch_prep_task(
                kb_task.taskId,
                {
                    "status": "completed",
                    "actualPreppedQty": 20,
                    "idempotencyKey": f"shift_kb_{uuid.uuid4().hex[:6]}",
                },
                outlet_id="out_kb_04",
                business_date=today_myt,
            )
            assert r_kb.status_code == 200

            bg_after = PrepTodayResponseModel.model_validate(
                sup.get_prep_today("out_bangsar_01", today_myt).json()
            )
            kb_after = PrepTodayResponseModel.model_validate(
                kb_sup.get_prep_today("out_kb_04", today_myt).json()
            )
            assert (
                next(t for t in bg_after.tasks if t.taskId == nl_task.taskId).actualPreppedQty == 35
            )
            assert (
                next(t for t in kb_after.tasks if t.taskId == kb_task.taskId).actualPreppedQty == 20
            )
        finally:
            for oid, tsk, actor in (
                ("out_bangsar_01", pastry_task, sup),
                ("out_bangsar_01", kopi_task, sup),
                ("out_bangsar_01", nl_task, sup),
                ("out_kb_04", kb_task, kb_sup),
            ):
                # Remove ephemeral prep_tasks/prep_state directly when baseline had no actualPreppedQty.
                if tsk.status == "pending" and tsk.actualPreppedQty is None:
                    mongo_db["prep_tasks"].delete_many(
                        {
                            "chain_id": e2e_config.chain_id,
                            "outlet_id": oid,
                            "business_date": today_myt,
                            "task_id": tsk.taskId,
                        },
                    )
                    redis_client.hdel(
                        f"sisa:v1:prep_state:{e2e_config.chain_id}:{oid}:{today_myt}",
                        tsk.taskId,
                    )
                else:
                    actor.patch_prep_task(
                        tsk.taskId,
                        {
                            "status": tsk.status,
                            "actualPreppedQty": tsk.actualPreppedQty,
                            "idempotencyKey": f"rst_{uuid.uuid4().hex[:8]}",
                        },
                        outlet_id=oid,
                        business_date=today_myt,
                    )
    finally:
        kb_sup.close()
        mongo_db["refresh_tokens"].delete_many(
            {"chain_id": e2e_config.chain_id, "user_id": kb_user_id}
        )
        mongo_db["users"].delete_many({"chain_id": e2e_config.chain_id, "user_id": kb_user_id})


@pytest.mark.tier4
@pytest.mark.ml
@pytest.mark.waste
def test_t4_e2e_02_ramadan_buka_puasa_surge_and_economics_recalibration(
    api_client: SisaApiClient,
    sup_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    restore_item_state: Any,
    today_myt: str,
) -> None:
    """T4-E2E-02: Verify Ramadan shift in sales, recalibrate Nasi Lemak & Egg Tart economics, verify live re-projection."""
    restore_item_state("itm_nasi_lemak")
    restore_item_state("itm_egg_tart")

    # 1. Verify Ramadan daytime vs pre-buka surge in seeded 730-day sales.
    ramadan_agg = list(
        mongo_db["sales"].aggregate(
            [
                {
                    "$match": {
                        "meta.chain_id": e2e_config.chain_id,
                        "meta.outlet_id": "out_bangsar_01",
                        "business_date": {"$gte": "2026-02-20", "$lte": "2026-03-18"},
                    },
                },
                {"$group": {"_id": "$hour_myt", "avg_units": {"$avg": "$units_sold"}}},
            ],
        ),
    )
    hr_map = {d["_id"]: d["avg_units"] for d in ramadan_agg}
    assert (
        sum(hr_map.get(h, 0.0) for h in (17, 18, 19)) / 3.0
        > sum(hr_map.get(h, 0.0) for h in range(9, 16)) / 7.0
    )

    # 2. Checkoff morning Nasi Lemak task before HQ Ops edits item economics.
    sup = sup_client_a
    hq = api_client
    prep0 = PrepTodayResponseModel.model_validate(
        sup.get_prep_today("out_bangsar_01", today_myt).json()
    )
    nl_task = next(t for t in prep0.tasks if t.itemId == "itm_nasi_lemak")

    try:
        sup.patch_prep_task(
            nl_task.taskId,
            {
                "status": "completed",
                "actualPreppedQty": 25,
                "idempotencyKey": f"t4_ram_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )

        ver_before = redis_client.get(f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}")
        p_nl = MenuItemModel.model_validate(
            hq.patch_item("itm_nasi_lemak", {"sellingPriceMyr": 8.50}).json()
        )
        p_et = MenuItemModel.model_validate(hq.patch_item("itm_egg_tart", {"batchSize": 6}).json())
        assert p_nl.criticalRatio > 0.65
        assert p_et.batchSize == 6

        ver_after = redis_client.get(f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}")
        assert ver_after != ver_before

        prep1 = PrepTodayResponseModel.model_validate(
            hq.get_prep_today("out_bangsar_01", today_myt).json()
        )
        assert next(t for t in prep1.tasks if t.taskId == nl_task.taskId).status == "completed"

        fc_et = ForecastSeriesResponseModel.model_validate(
            hq.get_forecasts("out_bangsar_01", "itm_egg_tart", start_date=today_myt, days=1).json(),
        )
        assert all(pt.recommendedPrepQty % 6 == 0 for pt in fc_et.points)

        grid = ForecastGridResponseModel.model_validate(
            hq.get_forecasts_grid("out_bangsar_01", business_date=today_myt, limit=200).json(),
        )
        assert len(grid.items) > 0
    finally:
        sup.patch_prep_task(
            nl_task.taskId,
            {
                "status": nl_task.status,
                "actualPreppedQty": nl_task.actualPreppedQty,
                "idempotencyKey": f"t4_ram_rst_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )


@pytest.mark.tier4
@pytest.mark.ingestion
@pytest.mark.waste
def test_t4_e2e_03_hq_ops_onboard_24h_mamak_csv_overlap_and_webhook_void(
    api_client: SisaApiClient,
    cleanup_created_outlets: Any,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T4-E2E-03: Create 24h mamak outlet (cutoff=4), upload naive/overlap CSVs, and push 01:30 MYT webhook+void."""
    oid = f"out_mamak_kl_{uuid.uuid4().hex[:4]}"
    code = f"MMK-{oid[-4:].upper()}"
    cleanup_created_outlets(oid)
    csv_batch_keys: list[str] = []

    try:
        out_res = api_client.create_outlet(
            {
                "outletId": oid,
                "code": code,
                "name": "Mamak KL 24H",
                "state": "WPKL",
                "weekendPattern": "SAT_SUN",
                "schoolGroup": "B",
                "businessDayCutoffHour": 4,
                "halalStatus": "halal_certified",
                # OperatingHours close_hour schema enforces 0..23 even when is24h=True.
                "operatingHours": {"openHour": 0, "closeHour": 23, "is24h": True},
                "stations": ["Hot Kitchen", "Kopi Bar"],
                "posProvider": "storehub",
            },
        )
        assert out_res.status_code in (200, 201), out_res.response.text

        # 1. Naive MYT timestamp CSV upload.
        naive_csv = build_naive_myt_csv(
            target_date=today_myt_date - timedelta(days=10),
            outlet_code=code,
            sku_code="Karipap Ayam",
            hours=(8, 12),
            units_sold=20,
        )
        csv_batch_keys.append(
            f"csv_batch:{e2e_config.chain_id}:{hashlib.sha256(naive_csv.encode('utf-8')).hexdigest()}",
        )
        r_naive = api_client.ingest_csv(naive_csv, filename="mamak_naive.csv")
        assert r_naive.status_code in (200, 201), r_naive.response.text
        assert (
            DataQualityReportModel.model_validate(r_naive.json()).timezoneAssumed
            == "naive_tz_assumed_myt"
        )

        # 2. Overlapping CSVs: upload base, re-upload identical (SHA-256 skip), then modified delta (+5).
        base_csv = build_overlapping_delta_csv(
            end_date=today_myt_date - timedelta(days=2),
            days=4,
            outlet_code=code,
            sku_code="PST-KRP-01",
            base_units=30,
            modified_units=30,
        )
        csv_batch_keys.append(
            f"csv_batch:{e2e_config.chain_id}:{hashlib.sha256(base_csv.encode('utf-8')).hexdigest()}",
        )
        r_base = DataQualityReportModel.model_validate(
            api_client.ingest_csv(base_csv, filename="mmk_base.csv").json()
        )
        r_dup = DataQualityReportModel.model_validate(
            api_client.ingest_csv(base_csv, filename="mmk_base.csv").json()
        )
        assert r_dup.duplicateRows == r_base.validRows

        mod_csv = build_overlapping_delta_csv(
            end_date=today_myt_date - timedelta(days=2),
            days=4,
            outlet_code=code,
            sku_code="PST-KRP-01",
            modified_day_offset=0,
            modified_hour=8,
            base_units=30,
            modified_units=35,
        )
        csv_batch_keys.append(
            f"csv_batch:{e2e_config.chain_id}:{hashlib.sha256(mod_csv.encode('utf-8')).hexdigest()}",
        )
        r_mod = api_client.ingest_csv(mod_csv, filename="mmk_mod.csv")
        assert r_mod.status_code in (200, 201)
        assert (
            mongo_db["sales"].count_documents(
                {
                    "meta.chain_id": e2e_config.chain_id,
                    "meta.outlet_id": oid,
                    "event_type": "csv_adjustment",
                },
            )
            == 1
        )

        # 3. 01:30 MYT StoreHub webhook order + void mapping to previous evening businessDate.
        tx_id = f"mmk_sh_{uuid.uuid4().hex[:8]}"
        ts_0130 = datetime(
            today_myt_date.year, today_myt_date.month, today_myt_date.day, 1, 30, tzinfo=MYT
        ).isoformat()
        wh = PosWebhookResponseModel.model_validate(
            api_client.ingest_pos_webhook(
                {
                    "provider": "storehub",
                    "outletId": oid,
                    "events": [
                        {
                            "posTxId": tx_id,
                            "lineSeq": 1,
                            "outletId": oid,
                            "sku": "Teh Tarik Ais",
                            "timestamp": ts_0130,
                            "unitsSold": 12,
                            "unitPriceMyr": 3.80,
                            "eventType": "sale",
                        },
                        {
                            "posTxId": f"{tx_id}_v",
                            "lineSeq": 1,
                            "outletId": oid,
                            "sku": "Teh Tarik Ais",
                            "timestamp": ts_0130,
                            "unitsSold": -2,
                            "unitPriceMyr": 3.80,
                            "eventType": "void",
                            "refPosTxId": tx_id,
                        },
                    ],
                },
            ).json(),
        )
        assert wh.acceptedCount == 2

        expected_prev_day = (today_myt_date - timedelta(days=1)).isoformat()
        wh_docs = list(
            mongo_db["sales"].find(
                {
                    "meta.chain_id": e2e_config.chain_id,
                    "meta.outlet_id": oid,
                    "source": "pos_webhook",
                },
            ),
        )
        assert sum(d["units_sold"] for d in wh_docs) == 10
        assert all(d["business_date"] == expected_prev_day for d in wh_docs)
    finally:
        # Wait for ARQ recompute_chain_features jobs enqueued by historical CSV uploads before cleanup.
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            recomputing = any(
                redis_client.scan_iter(f"arq:job:recompute:{e2e_config.chain_id}:*")
            ) or any(redis_client.scan_iter(f"arq:in-progress:recompute:{e2e_config.chain_id}:*"))
            if not recomputing:
                break
            time.sleep(0.2)
        mongo_db["ingestion_csv_ranges"].delete_many(
            {"chain_id": e2e_config.chain_id, "outlet_id": oid}
        )
        mongo_db["ingestion_dedup"].delete_many({"chain_id": e2e_config.chain_id, "outlet_id": oid})
        if csv_batch_keys:
            mongo_db["ingestion_dedup"].delete_many(
                {"chain_id": e2e_config.chain_id, "key": {"$in": csv_batch_keys}},
            )
        for pattern in (
            f"sisa:v1:today:{e2e_config.chain_id}:{oid}:*",
            f"sisa:v1:fc:{e2e_config.chain_id}:{oid}:*",
        ):
            keys = list(redis_client.scan_iter(pattern))
            if keys:
                redis_client.delete(*keys)


@pytest.mark.tier4
@pytest.mark.models
@pytest.mark.public
def test_t4_e2e_04_ds_admin_backtest_audit_gate_guard_and_mlflow_promotion(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    public_client: SisaApiClient,
    mlflow_client: httpx.Client,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
    restore_champion_state: None,
) -> None:
    """T4-E2E-04: DS Admin audits 3-stage backtests & MLflow, confirms gate guard (422), and promotes."""
    ds = ds_client_a
    models = ModelListResponseModel.model_validate(ds.get_models().json())
    assert {"seasonal_naive", "ets", "lgbm_quantile"}.issubset(
        {v.algorithm for v in models.versions}
    )

    champ = next(v for v in models.versions if v.modelVersionId == models.championModelId)
    bt = ModelBacktestsResponseModel.model_validate(
        ds.get_model_backtests(champ.modelVersionId).json()
    )
    assert 4 <= len(bt.folds) <= 8

    # Verify MLflow run linkage.
    for mv in models.versions:
        mlf_resp = mlflow_client.get("/api/2.0/mlflow/runs/get", params={"run_id": mv.mlflowRunId})
        assert mlf_resp.status_code == 200
        assert mlf_resp.json()["run"]["info"]["status"] == "FINISHED"

    # Verify promotion gate rejects an inferior candidate with 422.
    bad_id = f"bad_t4_{uuid.uuid4().hex[:6]}"
    cand_id = f"good_t4_{uuid.uuid4().hex[:6]}"
    orig = mongo_db["model_versions"].find_one(
        {"chain_id": champ.chainId, "model_version_id": champ.modelVersionId},
    )
    assert orig is not None
    bad_doc = {k: v for k, v in orig.items() if k != "_id"}
    bad_doc.update(
        {
            "model_version_id": bad_id,
            "status": "challenger",
            "wape": round(champ.wape + 0.10, 4),
            "pinball_loss": round(champ.pinballLoss + 0.50, 4),
            "bias": 0.08,
        },
    )
    good_doc = {k: v for k, v in orig.items() if k != "_id"}
    good_doc.update(
        {
            "model_version_id": cand_id,
            "name": "LightGBM T4 Audit Candidate",
            "algorithm": "lgbm_quantile",
            "status": "challenger",
            "wape": round(max(0.01, champ.wape * 0.90), 4),
            "pinball_loss": round(max(0.01, champ.pinballLoss * 0.90), 4),
            "bias": 0.005,
            "metrics_detail": {
                "pinball_p10": round(max(0.01, champ.metricsDetail.pinballP10 * 0.90), 4),
                "pinball_p50": round(max(0.01, champ.metricsDetail.pinballP50 * 0.90), 4),
                "pinball_p90": round(max(0.01, champ.metricsDetail.pinballP90 * 0.90), 4),
                "coverage_80": 0.81,
            },
        },
    )
    mongo_db["model_versions"].insert_many([bad_doc, good_doc])
    try:
        assert ds.promote_model(bad_id, promoted_by="usr_ds_admin").status_code == 422

        promo_res = ds.promote_model(cand_id, promoted_by="usr_ds_admin")
        assert promo_res.status_code == 200
        assert ModelListResponseModel.model_validate(promo_res.json()).championModelId == cand_id
        # GET /v1/prep/today requires hq_ops or supervisor role
        assert (
            PrepTodayResponseModel.model_validate(
                api_client.get_prep_today("out_bangsar_01", today_myt).json()
            ).modelVersionId
            == cand_id
        )
        assert (
            ForecastSeriesResponseModel.model_validate(
                ds.get_forecasts(
                    "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
                ).json(),
            ).modelVersionId
            == cand_id
        )
        assert (
            PublicModelCardResponseModel.model_validate(
                public_client.get_public_model_card().json()
            ).champion.modelVersionId
            == cand_id
        )
        assert (
            mongo_db["model_versions"].count_documents(
                {"chain_id": e2e_config.chain_id, "status": "champion"}
            )
            == 1
        )
    finally:
        # Wait for ARQ infer_chain_forecasts job to finish before deleting synthetic candidates.
        arq_job_id = f"infer:{e2e_config.chain_id}:{today_myt}:{cand_id}"
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            in_flight = bool(
                redis_client.exists(f"arq:job:{arq_job_id}")
                or redis_client.exists(f"arq:in-progress:{arq_job_id}")
            )
            job_run = mongo_db["job_runs"].find_one(
                {"chain_id": e2e_config.chain_id, "business_date": today_myt},
            )
            running = bool(job_run and job_run.get("status") == "running")
            if not in_flight and not running:
                break
            time.sleep(0.2)
        mongo_db["model_versions"].delete_many({"model_version_id": {"$in": [bad_id, cand_id]}})


@pytest.mark.tier4
@pytest.mark.waste
@pytest.mark.tenancy
def test_t4_e2e_05_closing_waste_audit_summary_rollup_and_isolation(
    sup_client_a: SisaApiClient,
    api_client_b: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
) -> None:
    """T4-E2E-05: Log 3 closing waste events + replay dedup, verify summary deltas, prove zero Chain B leak."""
    sup = sup_client_a
    sum0 = WasteSummaryResponseModel.model_validate(
        sup.get_waste_summary(outlet_id="out_bangsar_01", days=7).json(),
    )
    created_ids: list[str] = []
    idem_replay = f"t4_rep_{uuid.uuid4().hex[:8]}"
    try:
        events = [
            {
                "itemId": "itm_curry_puff",
                "qtyUnits": 6,
                "reason": "end_of_day_unsold",
                "idempotencyKey": idem_replay,
            },
            {
                "itemId": "itm_egg_tart",
                "qtyUnits": 4,
                "reason": "burnt_spoiled",
                "idempotencyKey": f"t4_w2_{uuid.uuid4().hex[:8]}",
            },
            {
                "itemId": "itm_nasi_lemak",
                "qtyUnits": 2,
                "reason": "over_prepped",
                "idempotencyKey": f"t4_w3_{uuid.uuid4().hex[:8]}",
            },
        ]
        for ev in events:
            r = sup.create_waste_log({"outletId": "out_bangsar_01", **ev})
            assert r.status_code == 201
            created_ids.append(WasteLogEntryModel.model_validate(r.json()).wasteLogId)

        # Replay first idempotencyKey -> zero duplicate insert.
        dup_r = sup.create_waste_log(
            {
                "outletId": "out_bangsar_01",
                "itemId": "itm_curry_puff",
                "qtyUnits": 6,
                "reason": "end_of_day_unsold",
                "idempotencyKey": idem_replay,
            },
        )
        assert dup_r.status_code in (200, 201, 409)

        # Expected delta: 6*0.085 + 4*0.075 + 2*0.32 = 0.51 + 0.30 + 0.64 = 1.45 kg
        # Expected MYR:   6*1.10  + 4*1.45  + 2*2.80 = 6.60 + 5.80 + 5.60 = 18.00 MYR
        sum1 = WasteSummaryResponseModel.model_validate(
            sup.get_waste_summary(outlet_id="out_bangsar_01", days=7).json(),
        )
        assert sum1.entryCount == sum0.entryCount + 3
        assert sum1.totalKg == pytest.approx(sum0.totalKg + 1.45, abs=0.02)
        assert sum1.totalMyrLoss == pytest.approx(sum0.totalMyrLoss + 18.00, abs=0.02)

        # Verify Chain B cannot see any of Chain A's created waste logs.
        b_logs = WasteLogPageModel.model_validate(api_client_b.get_waste_logs(limit=200).json())
        b_ids = {e.wasteLogId for e in b_logs.items}
        assert b_ids.isdisjoint(set(created_ids))
    finally:
        if created_ids:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": {"$in": created_ids}},
            )
        # Clear Redis waste_sum cache keys so back-to-back re-runs recompute fresh totals.
        waste_keys = list(redis_client.scan_iter(f"sisa:v1:waste_sum:{e2e_config.chain_id}:*"))
        if waste_keys:
            redis_client.delete(*waste_keys)


@pytest.mark.tier4
@pytest.mark.serving
def test_t4_e2e_06_missed_0400_myt_batch_graceful_degradation(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
    today_myt_date: Any,
) -> None:
    """T4-E2E-06: Exercise FALLBACK_PRIOR_HORIZON & FALLBACK_SHIFTED_DAY with live checkoffs + waste logs."""
    # Part 1: Tier 1 Fallback (FALLBACK_PRIOR_HORIZON) on horizon T+3d.
    future_date = (today_myt_date + timedelta(days=3)).isoformat()
    prep_fb1 = PrepTodayResponseModel.model_validate(
        api_client.get_prep_today("out_bangsar_01", future_date).json(),
    )
    assert prep_fb1.isFallback is True
    assert prep_fb1.freshness.status == "FALLBACK_PRIOR_HORIZON"
    assert prep_fb1.freshness.banner is not None and prep_fb1.freshness.banner.severity == "warning"

    fc_fb1 = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_bangsar_01", "itm_curry_puff", start_date=future_date, days=1
        ).json(),
    )
    assert fc_fb1.isFallback is True

    # Part 2: Tier 2 Fallback (FALLBACK_SHIFTED_DAY) on ephemeral chain with only T-1 forecasts.
    chain_id = ephemeral_chain_factory("t4_fb2")
    now_utc = datetime.now(UTC)
    mongo_db["outlets"].insert_one(
        {
            "outlet_id": "out_fb_01",
            "chain_id": chain_id,
            "code": "FB-01",
            "name": "Fallback Test Outlet",
            "state": "WPKL",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 0,
            "halal_status": "halal_certified",
            "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
            "stations": ["Pastry Counter"],
            "pos_provider": "storehub",
            "is_active": True,
            "created_at": now_utc,
            "updated_at": now_utc,
        },
    )
    item_doc = mongo_db["items"].find_one(
        {"chain_id": e2e_config.chain_id, "item_id": "itm_curry_puff"}
    )
    assert item_doc is not None
    cloned_item = {k: v for k, v in item_doc.items() if k != "_id"}
    cloned_item["chain_id"] = chain_id
    mongo_db["items"].insert_one(cloned_item)

    yesterday = (today_myt_date - timedelta(days=1)).isoformat()
    sample_fc = mongo_db["forecasts"].find_one(
        {
            "chain_id": e2e_config.chain_id,
            "outlet_id": "out_bangsar_01",
            "item_id": "itm_curry_puff",
            "target_date": today_myt,
        },
    )
    assert sample_fc is not None
    shifted_doc = {k: v for k, v in sample_fc.items() if k != "_id"}
    shifted_doc.update(
        {
            "chain_id": chain_id,
            "outlet_id": "out_fb_01",
            "target_date": yesterday,
            "run_date": yesterday,
            "horizon_day": 1,
            "expires_at": now_utc + timedelta(days=7),
        },
    )
    mongo_db["forecasts"].insert_one(shifted_doc)

    scoped_sup = api_client.with_context(chain_id=chain_id, role="supervisor")
    prep_fb2 = PrepTodayResponseModel.model_validate(
        scoped_sup.get_prep_today("out_fb_01", today_myt).json(),
    )
    assert prep_fb2.isFallback is True
    assert prep_fb2.freshness.status == "FALLBACK_SHIFTED_DAY"
    assert prep_fb2.freshness.banner is not None and prep_fb2.freshness.banner.severity == "warning"

    # Verify supervisor can still check off tasks & log waste during Tier 2 fallback.
    tsk = prep_fb2.tasks[0]
    p_res = scoped_sup.patch_prep_task(
        tsk.taskId,
        {
            "status": "completed",
            "actualPreppedQty": 18,
            "idempotencyKey": f"fb2_{uuid.uuid4().hex[:8]}",
        },
        outlet_id="out_fb_01",
        business_date=today_myt,
    )
    assert p_res.status_code == 200
    w_res = scoped_sup.create_waste_log(
        {
            "outletId": "out_fb_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": 2,
            "reason": "end_of_day_unsold",
            "idempotencyKey": f"fb2_w_{uuid.uuid4().hex[:8]}",
        },
    )
    assert w_res.status_code == 201
