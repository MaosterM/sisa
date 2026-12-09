# Tier 1 E2E Tests: Today Prep & Forecasts (#8), Model Lab & Promotion (#9),
# Waste Logs & Settings (#10), and Public Sample/Health (#11).

from __future__ import annotations

import math
import uuid
from typing import Any

import httpx
import pytest
import redis
from pymongo.database import Database

from conftest import E2EConfig
from helpers.http_client import SisaApiClient
from helpers.schemas import (
    ForecastGridResponseModel,
    ForecastSeriesResponseModel,
    MenuItemModel,
    ModelBacktestsResponseModel,
    ModelListResponseModel,
    OutletModel,
    PrepTaskModel,
    PrepTodayResponseModel,
    PublicModelCardResponseModel,
    WasteLogEntryModel,
    WasteLogPageModel,
    WasteSummaryResponseModel,
    assert_no_snake_case_keys,
)


def _find_or_stage_qualifying_challenger(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
) -> tuple[str, str | None]:
    """Return a qualifying challenger modelVersionId, staging an isolated test one if needed."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    champ = next(v for v in models.versions if v.modelVersionId == models.championModelId)

    for cand in models.versions:
        if cand.modelVersionId == champ.modelVersionId:
            continue
        gates_ok = (
            cand.pinballLoss <= champ.pinballLoss * 0.98
            and cand.wape <= champ.wape
            and abs(cand.bias) <= 0.03
            and 0.74 <= cand.metricsDetail.coverage80 <= 0.86
        )
        if gates_ok:
            return cand.modelVersionId, None

    # If no challenger passes all 5 gates, clone the active scope's LGBM (or champion) doc as a qualifying candidate.
    staged_id = f"lgbm_e2e_cand_{uuid.uuid4().hex[:8]}"
    lgbm_template = next((v for v in models.versions if v.algorithm == "lgbm_quantile"), champ)
    orig_doc = mongo_db["model_versions"].find_one(
        {"chain_id": lgbm_template.chainId, "model_version_id": lgbm_template.modelVersionId}
    )
    assert orig_doc is not None
    staged_doc = {k: v for k, v in orig_doc.items() if k != "_id"}
    staged_doc.update(
        {
            "model_version_id": staged_id,
            "name": f"E2E Qualifying Challenger {staged_id[-4:]}",
            "algorithm": "lgbm_quantile",
            "status": "challenger",
            "wape": round(max(0.01, champ.wape * 0.92), 4),
            "bias": 0.005,
            "pinball_loss": round(max(0.01, champ.pinballLoss * 0.92), 4),
            "metrics_detail": {
                "pinball_p10": round(max(0.01, champ.metricsDetail.pinballP10 * 0.92), 4),
                "pinball_p50": round(max(0.01, champ.metricsDetail.pinballP50 * 0.92), 4),
                "pinball_p90": round(max(0.01, champ.metricsDetail.pinballP90 * 0.92), 4),
                "coverage_80": 0.80,
            },
            "promoted_at": None,
            "promoted_by": None,
        },
    )
    mongo_db["model_versions"].insert_one(staged_doc)
    return staged_id, staged_id


# =============================================================================
# Feature #8: Today Prep & Forecast Explorer API (Slice 2)
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.serving
def test_t1_f08_01_prep_today_schema_and_p95_latency(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F08-01: Warm GET /v1/prep/today returns valid schema with p95 < 300 ms."""
    warm = api_client.get_prep_today("out_bangsar_01", today_myt)
    assert warm.status_code == 200, warm.response.text
    assert_no_snake_case_keys(warm.json())
    parsed = PrepTodayResponseModel.model_validate(warm.json())
    assert parsed.timezone == "Asia/Kuala_Lumpur"
    assert len(parsed.tasks) > 0

    latencies: list[float] = []
    for _ in range(20):
        call = api_client.get_prep_today("out_bangsar_01", today_myt)
        assert call.status_code == 200
        latencies.append(call.elapsed_ms)

    latencies.sort()
    p95 = latencies[math.ceil(0.95 * len(latencies)) - 1]
    assert p95 < 300.0, f"Expected warm /v1/prep/today p95 < 300ms, got {p95:.1f}ms"


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.serving
def test_t1_f08_02_patch_prep_task_checkoff_and_override(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T1-F08-02: PATCH /v1/prep/tasks/{taskId} persists to Mongo & Redis prep_state without fc_ver bump."""
    today_data = PrepTodayResponseModel.model_validate(
        api_client.get_prep_today("out_bangsar_01", today_myt).json(),
    )
    target = today_data.tasks[0]
    ver_before = redis_client.get(f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}")
    idem_key = f"e2e_chk_{uuid.uuid4().hex[:8]}"

    sup_client = api_client.with_context(chain_id=e2e_config.chain_id, role="supervisor")
    try:
        patch_res = sup_client.patch_prep_task(
            target.taskId,
            {
                "status": "completed",
                "actualPreppedQty": 52,
                "idempotencyKey": idem_key,
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )
        assert patch_res.status_code == 200, patch_res.response.text
        updated = PrepTaskModel.model_validate(patch_res.json())
        assert updated.status == "completed"
        assert updated.actualPreppedQty == 52

        refetch = PrepTodayResponseModel.model_validate(
            api_client.get_prep_today("out_bangsar_01", today_myt).json(),
        )
        matched = next(t for t in refetch.tasks if t.taskId == target.taskId)
        assert matched.status == "completed"
        assert matched.actualPreppedQty == 52

        db_doc = mongo_db["prep_tasks"].find_one(
            {
                "chain_id": e2e_config.chain_id,
                "outlet_id": "out_bangsar_01",
                "business_date": today_myt,
                "task_id": target.taskId,
            },
        )
        assert db_doc is not None and db_doc.get("status") == "completed"

        ver_after = redis_client.get(f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}")
        assert ver_after == ver_before
    finally:
        sup_client.patch_prep_task(
            target.taskId,
            {
                "status": target.status,
                "actualPreppedQty": target.actualPreppedQty,
                "idempotencyKey": f"e2e_rst_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )


@pytest.mark.tier1
@pytest.mark.serving
def test_t1_f08_03_forecasts_horizons_1d_3d_7d(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F08-03: GET /v1/forecasts supports days=1, 3, 7 and populates lastWeekActual."""
    for days in (1, 3, 7):
        res = api_client.get_forecasts(
            "out_bangsar_01",
            "itm_curry_puff",
            start_date=today_myt,
            days=days,
        )
        assert res.status_code == 200, res.response.text
        series = ForecastSeriesResponseModel.model_validate(res.json())
        assert len(series.points) == 24 * days
        if days == 1:
            active_lw = [pt.lastWeekActual for pt in series.points if 8 <= pt.hour <= 16]
            assert any(v is not None and v > 0 for v in active_lw)


@pytest.mark.tier1
@pytest.mark.serving
def test_t1_f08_04_forecasts_grid_cursor_pagination(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F08-04: GET /v1/forecasts/grid paginates cleanly with disjoint cursor pages."""
    p1_res = api_client.get_forecasts_grid("out_bangsar_01", business_date=today_myt, limit=5)
    assert p1_res.status_code == 200, p1_res.response.text
    p1 = ForecastGridResponseModel.model_validate(p1_res.json())
    assert len(p1.items) == 5
    assert p1.pageInfo.hasMore is True
    assert p1.pageInfo.nextCursor is not None

    p2_res = api_client.get_forecasts_grid(
        "out_bangsar_01",
        business_date=today_myt,
        cursor=p1.pageInfo.nextCursor,
        limit=5,
    )
    assert p2_res.status_code == 200, p2_res.response.text
    p2 = ForecastGridResponseModel.model_validate(p2_res.json())
    assert len(p2.items) > 0

    keys1 = {(r.outletId, r.itemId, r.hour, r.tsMyt) for r in p1.items}
    keys2 = {(r.outletId, r.itemId, r.hour, r.tsMyt) for r in p2.items}
    assert keys1.isdisjoint(keys2)


@pytest.mark.tier1
@pytest.mark.serving
def test_t1_f08_05_redis_prep_state_hydration_after_cache_delete(
    api_client: SisaApiClient,
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T1-F08-05: Deleting Redis prep_state transparently re-hydrates checkoffs from MongoDB."""
    today_data = PrepTodayResponseModel.model_validate(
        api_client.get_prep_today("out_bangsar_01", today_myt).json(),
    )
    target = today_data.tasks[0]
    sup_client = api_client.with_context(chain_id=e2e_config.chain_id, role="supervisor")
    try:
        sup_client.patch_prep_task(
            target.taskId,
            {
                "status": "completed",
                "actualPreppedQty": 44,
                "idempotencyKey": f"e2e_hyd_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )
        prep_state_key = f"sisa:v1:prep_state:{e2e_config.chain_id}:out_bangsar_01:{today_myt}"
        redis_client.delete(prep_state_key)

        refetched = PrepTodayResponseModel.model_validate(
            api_client.get_prep_today("out_bangsar_01", today_myt).json(),
        )
        matched = next(t for t in refetched.tasks if t.taskId == target.taskId)
        assert matched.status == "completed"
        assert matched.actualPreppedQty == 44
        assert redis_client.hget(prep_state_key, "_hydrated") == "1"
    finally:
        sup_client.patch_prep_task(
            target.taskId,
            {
                "status": target.status,
                "actualPreppedQty": target.actualPreppedQty,
                "idempotencyKey": f"e2e_hyd_rst_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )


# =============================================================================
# Feature #9: Model Lab & Promotion API (Slice 3)
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.models
def test_t1_f09_01_models_list_bounded_and_finite_metrics(api_client: SisaApiClient) -> None:
    """T1-F09-01: GET /v1/models returns <= 50 versions with championModelId and finite metrics."""
    res = api_client.get_models()
    assert res.status_code == 200, res.response.text
    models = ModelListResponseModel.model_validate(res.json())
    assert 1 <= len(models.versions) <= 50
    assert any(v.modelVersionId == models.championModelId for v in models.versions)
    for mv in models.versions:
        assert math.isfinite(mv.wape) and mv.wape > 0
        assert math.isfinite(mv.pinballLoss) and mv.pinballLoss > 0


@pytest.mark.tier1
@pytest.mark.models
def test_t1_f09_02_model_backtests_payload_structure(api_client: SisaApiClient) -> None:
    """T1-F09-02: GET /v1/models/{id}/backtests returns 3-model folds, drift, and summary."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    lgbm = next(v for v in models.versions if v.algorithm == "lgbm_quantile")

    res = api_client.get_model_backtests(lgbm.modelVersionId)
    assert res.status_code == 200, res.response.text
    bt = ModelBacktestsResponseModel.model_validate(res.json())
    assert bt.modelVersionId == lgbm.modelVersionId
    assert len(bt.folds) >= 4
    assert len(bt.drift) == len(bt.folds)
    assert len(bt.comparison) >= 3


@pytest.mark.tier1
@pytest.mark.models
def test_t1_f09_03_promote_challenger_atomic_swap(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    restore_champion_state: None,
) -> None:
    """T1-F09-03: Promoting a qualifying challenger atomically archives prior champion."""
    ds_client = api_client.with_context(chain_id=e2e_config.chain_id, role="ds_admin")
    cand_id, staged_id = _find_or_stage_qualifying_challenger(api_client, mongo_db)
    try:
        promo_res = ds_client.promote_model(cand_id, promoted_by="usr_ds_admin")
        assert promo_res.status_code == 200, promo_res.response.text
        updated = ModelListResponseModel.model_validate(promo_res.json())
        assert updated.championModelId == cand_id
        champions = [v for v in updated.versions if v.status == "champion"]
        assert len(champions) == 1 and champions[0].modelVersionId == cand_id
        assert champions[0].promotedAt is not None
        assert (
            mongo_db["model_versions"].count_documents(
                {"chain_id": e2e_config.chain_id, "status": "champion"}
            )
            == 1
        )
    finally:
        if staged_id:
            mongo_db["model_versions"].delete_many({"model_version_id": staged_id})


@pytest.mark.tier1
@pytest.mark.models
def test_t1_f09_04_promotion_updates_downstream_fc_ver_and_today(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
    restore_champion_state: None,
) -> None:
    """T1-F09-04: Promoting a model updates modelVersionId on /v1/prep/today & /v1/forecasts."""
    ds_client = api_client.with_context(chain_id=e2e_config.chain_id, role="ds_admin")
    cand_id, staged_id = _find_or_stage_qualifying_challenger(api_client, mongo_db)
    try:
        promo_res = ds_client.promote_model(cand_id, promoted_by="usr_ds_admin")
        assert promo_res.status_code == 200, promo_res.response.text

        today = PrepTodayResponseModel.model_validate(
            api_client.get_prep_today("out_bangsar_01", today_myt).json(),
        )
        fc = ForecastSeriesResponseModel.model_validate(
            api_client.get_forecasts(
                "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
            ).json(),
        )
        assert today.modelVersionId == cand_id
        assert fc.modelVersionId == cand_id
    finally:
        if staged_id:
            mongo_db["model_versions"].delete_many({"model_version_id": staged_id})


@pytest.mark.tier1
@pytest.mark.models
def test_t1_f09_05_repromote_active_champion_idempotency(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    restore_champion_state: None,
) -> None:
    """T1-F09-05: Re-promoting the active champion handles cleanly without duplicate champion index error."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    ds_client = api_client.with_context(chain_id=e2e_config.chain_id, role="ds_admin")
    res = ds_client.promote_model(models.championModelId, promoted_by="usr_ds_admin")
    assert res.status_code in (200, 409, 422)
    active_scope = models.versions[0].chainId
    assert (
        mongo_db["model_versions"].count_documents({"chain_id": active_scope, "status": "champion"})
        == 1
    )


# =============================================================================
# Feature #10: Waste Logs, Savings & Settings Re-Projection API (Slice 4)
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.waste
def test_t1_f10_01_waste_log_server_computed_myr_loss_and_kg(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-F10-01: POST /v1/waste-logs computes kg=1.02 and myrLoss=13.20 for 12 Karipap."""
    idem = f"e2e_wst_{uuid.uuid4().hex[:8]}"
    res = api_client.create_waste_log(
        {
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": 12,
            "reason": "end_of_day_unsold",
            "idempotencyKey": idem,
        },
    )
    assert res.status_code == 201, res.response.text
    payload = res.json()
    assert_no_snake_case_keys(payload)
    entry = WasteLogEntryModel.model_validate(payload)
    try:
        assert entry.kg == pytest.approx(1.02, abs=0.01)
        assert entry.myrLoss == pytest.approx(13.20, abs=0.01)
        if entry.unitCostMyrSnapshot is not None:
            assert entry.unitCostMyrSnapshot == pytest.approx(1.10, abs=0.01)
    finally:
        mongo_db["waste_logs"].delete_many(
            {"chain_id": e2e_config.chain_id, "waste_log_id": entry.wasteLogId},
        )


@pytest.mark.tier1
@pytest.mark.waste
def test_t1_f10_02_waste_logs_cursor_pagination(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-F10-02: GET /v1/waste-logs returns descending loggedAt pages with disjoint cursors."""
    created_ids: list[str] = []
    try:
        for i in range(4):
            res = api_client.create_waste_log(
                {
                    "outletId": "out_bangsar_01",
                    "itemId": "itm_curry_puff",
                    "qtyUnits": 1 + i,
                    "reason": "over_prepped",
                    "idempotencyKey": f"e2e_pg_{uuid.uuid4().hex[:8]}",
                },
            )
            assert res.status_code == 201
            created_ids.append(res.json()["wasteLogId"])

        p1 = WasteLogPageModel.model_validate(
            api_client.get_waste_logs(outlet_id="out_bangsar_01", limit=2).json(),
        )
        assert len(p1.items) == 2
        assert p1.pageInfo.hasMore is True and p1.pageInfo.nextCursor is not None

        p2 = WasteLogPageModel.model_validate(
            api_client.get_waste_logs(
                outlet_id="out_bangsar_01",
                cursor=p1.pageInfo.nextCursor,
                limit=2,
            ).json(),
        )
        ids1 = {e.wasteLogId for e in p1.items}
        ids2 = {e.wasteLogId for e in p2.items}
        assert ids1.isdisjoint(ids2)
        assert p1.items[0].loggedAt >= p1.items[1].loggedAt
    finally:
        if created_ids:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": {"$in": created_ids}},
            )


@pytest.mark.tier1
@pytest.mark.waste
def test_t1_f10_03_waste_logs_summary_aggregates(api_client: SisaApiClient) -> None:
    """T1-F10-03: GET /v1/waste-logs/summary returns valid kg, MYR loss, savings, and breakdowns."""
    res = api_client.get_waste_summary(outlet_id="out_bangsar_01", days=7)
    assert res.status_code == 200, res.response.text
    payload = res.json()
    assert_no_snake_case_keys(payload)
    summary = WasteSummaryResponseModel.model_validate(payload)
    assert summary.totalKg >= 0
    assert summary.totalMyrLoss >= 0
    assert summary.estimatedSavingsMyr >= 0
    assert summary.entryCount >= 0


@pytest.mark.tier1
@pytest.mark.waste
def test_t1_f10_04_outlets_crud_create_patch_get(
    api_client: SisaApiClient,
    cleanup_created_outlets: Any,
) -> None:
    """T1-F10-04: POST, PATCH, and GET /v1/outlets persists new Terengganu FRI_SAT outlet."""
    outlet_id = f"out_e2e_trg_{uuid.uuid4().hex[:6]}"
    cleanup_created_outlets(outlet_id)

    create_res = api_client.create_outlet(
        {
            "outletId": outlet_id,
            "code": f"TRG-{outlet_id[-3:].upper()}",
            "name": "Kuala Terengganu Test",
            "state": "Terengganu",
            "weekendPattern": "FRI_SAT",
            "schoolGroup": "A",
            "businessDayCutoffHour": 0,
            "halalStatus": "halal_certified",
            "operatingHours": {"openHour": 6, "closeHour": 22, "is24H": False},
            "stations": ["Kopi Bar", "Pastry Counter"],
            "posProvider": "storehub",
        },
    )
    assert create_res.status_code in (200, 201), create_res.response.text
    created = OutletModel.model_validate(create_res.json())
    assert created.timezone == "Asia/Kuala_Lumpur"
    assert created.weekendPattern == "FRI_SAT"

    patch_res = api_client.patch_outlet(outlet_id, {"name": "Kuala Terengganu Updated"})
    assert patch_res.status_code == 200
    assert OutletModel.model_validate(patch_res.json()).name == "Kuala Terengganu Updated"

    all_outlets = [OutletModel.model_validate(o) for o in api_client.get_outlets().json()]
    assert any(
        o.outletId == outlet_id and o.name == "Kuala Terengganu Updated" for o in all_outlets
    )


@pytest.mark.tier1
@pytest.mark.waste
def test_t1_f10_05_item_economics_patch_reprojects_newsvendor(
    api_client: SisaApiClient,
    restore_item_state: Any,
    today_myt: str,
) -> None:
    """T1-F10-05: PATCH /v1/items updates Cu/Co/CR and immediately increases recommendedPrepQty."""
    restore_item_state("itm_curry_puff")
    before_fc = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
        ).json(),
    )
    before_total_prep = sum(pt.recommendedPrepQty for pt in before_fc.points)

    patch_res = api_client.patch_item(
        "itm_curry_puff",
        {"sellingPriceMyr": 5.00, "unitCostMyr": 1.00},
    )
    assert patch_res.status_code == 200, patch_res.response.text
    item = MenuItemModel.model_validate(patch_res.json())
    assert item.marginCuMyr == pytest.approx(4.00, abs=1e-2)
    assert item.wasteCostCoMyr == pytest.approx(1.00, abs=1e-2)
    assert item.criticalRatio == pytest.approx(0.80, abs=1e-3)

    after_fc = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
        ).json(),
    )
    after_total_prep = sum(pt.recommendedPrepQty for pt in after_fc.points)
    assert after_fc.criticalRatio == pytest.approx(0.80, abs=1e-3)
    assert after_total_prep >= before_total_prep


# =============================================================================
# Feature #11: Public Sample & Health API (Slice 5)
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.public
def test_t1_f11_01_public_endpoints_require_zero_auth(public_client: SisaApiClient) -> None:
    """T1-F11-01: /v1/public/sample-forecast and /model-card return 200 with zero auth headers."""
    sf = public_client.get_public_sample_forecast()
    mc = public_client.get_public_model_card()
    assert sf.status_code == 200, sf.response.text
    assert mc.status_code == 200, mc.response.text
    ForecastSeriesResponseModel.model_validate(sf.json())
    PublicModelCardResponseModel.model_validate(mc.json())


@pytest.mark.tier1
@pytest.mark.public
def test_t1_f11_02_public_sample_matches_live_kopi_kawan_forecast(
    public_client: SisaApiClient,
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F11-02: /v1/public/sample-forecast matches live Bangsar Karipap 1d forecast."""
    pub = ForecastSeriesResponseModel.model_validate(
        public_client.get_public_sample_forecast().json()
    )
    live = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
        ).json(),
    )
    assert pub.modelVersionId == live.modelVersionId
    assert pub.criticalRatio == pytest.approx(live.criticalRatio, abs=1e-4)
    assert [(p.hour, p.p10, p.p50, p.p90, p.recommendedPrepQty) for p in pub.points] == [
        (p.hour, p.p10, p.p50, p.p90, p.recommendedPrepQty) for p in live.points
    ]


@pytest.mark.tier1
@pytest.mark.public
def test_t1_f11_03_public_model_card_matches_live_champion(
    public_client: SisaApiClient,
    api_client: SisaApiClient,
) -> None:
    """T1-F11-03: /v1/public/model-card champion & backtests match /v1/models."""
    pub_card = PublicModelCardResponseModel.model_validate(
        public_client.get_public_model_card().json()
    )
    live_models = ModelListResponseModel.model_validate(api_client.get_models().json())
    assert pub_card.champion.modelVersionId == live_models.championModelId
    assert len(pub_card.folds) >= 4
    assert len(pub_card.drift) == len(pub_card.folds)


@pytest.mark.tier1
@pytest.mark.public
@pytest.mark.tenancy
def test_t1_f11_04_public_endpoints_never_leak_tenant_b(
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T1-F11-04: Public sample & model card never expose chn_mamak_maju identifiers."""
    sf_text = public_client.get_public_sample_forecast().response.text
    mc_text = public_client.get_public_model_card().response.text
    assert e2e_config.chain_b_id not in sf_text
    assert e2e_config.chain_b_id not in mc_text
    assert public_client.get_public_sample_forecast().json()["outletId"] == "out_bangsar_01"


@pytest.mark.tier1
@pytest.mark.public
def test_t1_f11_05_public_web_routes_and_proxy_freshness(web_client: httpx.Client) -> None:
    """T1-F11-05: Public /web routes (/, /how-it-works, /pricing) & proxied /v1/public/* return 200."""
    for path in ("/", "/how-it-works", "/pricing"):
        resp = web_client.get(path)
        assert resp.status_code == 200, f"Public web route {path} failed: {resp.status_code}"
    proxy_sf = web_client.get("/v1/public/sample-forecast")
    assert proxy_sf.status_code == 200
    ForecastSeriesResponseModel.model_validate(proxy_sf.json())
