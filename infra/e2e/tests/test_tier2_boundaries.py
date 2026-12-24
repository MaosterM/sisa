# Tier 2 E2E Tests: Boundary, Invalid-Input, Concurrency, and Corner Cases
# Covers 5 boundary/corner cases per feature (#1-#11, #13, #14) = 65 tests total.

from __future__ import annotations

import math
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
import redis
from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError, PyMongoError

from conftest import E2EConfig, load_e2e_config, purge_chain_state
from helpers.csv_factory import (
    build_90_day_sales_csv,
    build_blank_or_duplicate_header_csv,
    build_large_csv,
    build_naive_myt_csv,
    build_overlapping_delta_csv,
    build_zero_sales_csv,
)
from helpers.http_client import SisaApiClient
from helpers.newsvendor_oracle import interpolate_newsvendor_qty
from helpers.schemas import (
    DataQualityReportModel,
    ErrorEnvelopeModel,
    ForecastSeriesResponseModel,
    HealthzResponseModel,
    MenuItemModel,
    ModelBacktestsResponseModel,
    ModelListResponseModel,
    OutletModel,
    PosWebhookResponseModel,
    PrepTodayResponseModel,
    PublicModelCardResponseModel,
    WasteLogEntryModel,
    WasteLogPageModel,
)

MYT = ZoneInfo("Asia/Kuala_Lumpur")


def _clone_chain_catalog(
    mongo_db: Database[dict[str, Any]],
    source_chain_id: str,
    target_chain_id: str,
    *,
    outlet_id: str = "out_e2e_01",
    outlet_code: str = "BGS-01",
    cutoff_hour: int = 0,
    is_24h: bool = False,
) -> None:
    """Populate an ephemeral chain with an outlet and cloned catalog items."""
    now_utc = datetime.now(UTC)
    mongo_db["outlets"].insert_one(
        {
            "outlet_id": outlet_id,
            "chain_id": target_chain_id,
            "code": outlet_code,
            "name": f"E2E Outlet {outlet_code}",
            "state": "WPKL",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": cutoff_hour,
            "halal_status": "halal_certified",
            "operating_hours": {
                "open_hour": 0 if is_24h else 6,
                "close_hour": 24 if is_24h else 22,
                "is_24h": is_24h,
            },
            "location": {"lat": 3.1304, "lon": 101.6712, "weather_grid_id": "my_kl_03"},
            "stations": ["Pastry Counter", "Kopi Bar"],
            "pos_provider": "storehub",
            "is_active": True,
            "created_at": now_utc,
            "updated_at": now_utc,
        },
    )
    items = list(mongo_db["items"].find({"chain_id": source_chain_id}))
    clones = []
    for doc in items:
        c = {k: v for k, v in doc.items() if k != "_id"}
        c["chain_id"] = target_chain_id
        clones.append(c)
    if clones:
        mongo_db["items"].insert_many(clones)


# =============================================================================
# Feature #1 Boundaries: Infra, TTL Indexes, Payload Limits, Stampede, TZ
# =============================================================================


@pytest.mark.tier2
@pytest.mark.infra
def test_t2_f01_01_healthz_structured_status_contract(public_client: SisaApiClient) -> None:
    """T2-F01-01: /healthz returns structured JSON status fields without unhandled errors."""
    res = public_client.healthz()
    assert res.status_code in (200, 503)
    parsed = HealthzResponseModel.model_validate(res.json())
    assert parsed.timezone == "Asia/Kuala_Lumpur"
    assert parsed.status in ("ok", "degraded")


@pytest.mark.tier2
@pytest.mark.infra
def test_t2_f01_02_ttl_indexes_exist_on_ephemeral_collections(
    mongo_db: Database[dict[str, Any]],
) -> None:
    """T2-F01-02: expireAfterSeconds=0 TTL indexes exist on forecasts, prep_tasks, dedup, csv_ranges."""
    for cname in ("forecasts", "prep_tasks", "ingestion_dedup", "ingestion_csv_ranges"):
        indexes = mongo_db[cname].index_information()
        has_ttl = any(
            idx.get("expireAfterSeconds") == 0
            and "expires_at" in [k[0] for k in idx.get("key", [])]
            for idx in indexes.values()
        )
        assert has_ttl, f"Collection {cname} missing expires_at TTL index (expireAfterSeconds=0)"


@pytest.mark.tier2
@pytest.mark.infra
@pytest.mark.slow
def test_t2_f01_03_large_csv_payload_boundary(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T2-F01-03: Large (> 5 MB) valid CSV upload succeeds cleanly without 500/502 proxy errors."""
    chain_id = ephemeral_chain_factory("bigcsv")
    _clone_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    big_bytes = build_large_csv(end_date=today_myt_date, target_bytes=5_500_000)
    res = scoped.ingest_csv(big_bytes, filename="large_5mb.csv")
    assert res.status_code in (200, 201, 413), (
        f"Unexpected status {res.status_code}: {res.response.text}"
    )
    if res.status_code in (200, 201):
        DataQualityReportModel.model_validate(res.json())


@pytest.mark.tier2
@pytest.mark.infra
@pytest.mark.slow
def test_t2_f01_04_concurrent_prep_today_stampede_20_threads(
    sup_client_a: SisaApiClient,
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T2-F01-04: 20 concurrent cold-cache GET /v1/prep/today requests all succeed identically."""
    sup_token = sup_client_a.ensure_authenticated()
    ver = redis_client.get(f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}")
    if ver:
        redis_client.delete(
            f"sisa:v1:today:{e2e_config.chain_id}:out_bangsar_01:{today_myt}:v{ver}"
        )

    def _fetch() -> tuple[int, str, int]:
        with SisaApiClient(e2e_config.api_url, access_token=sup_token) as cli:
            r = cli.get_prep_today("out_bangsar_01", today_myt)
            body = r.json() if r.status_code == 200 else {}
            return r.status_code, body.get("modelVersionId", ""), len(body.get("tasks", []))

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: _fetch(), range(20)))

    assert all(code == 200 for code, _, _ in results), f"Stampede errors: {results}"
    assert len({(mv, cnt) for _, mv, cnt in results}) == 1


@pytest.mark.tier2
@pytest.mark.infra
def test_t2_f01_05_myt_timezone_invariance_despite_client_headers(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-F01-05: Client headers requesting UTC/en-US never alter +08:00 / Asia/Kuala_Lumpur output."""
    res = api_client.request(
        "GET",
        "/v1/forecasts",
        params={
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_puff",
            "startDate": today_myt,
            "days": 1,
        },
        extra_headers={"Accept-Language": "en-US", "X-Timezone": "UTC"},
    )
    assert res.status_code == 200
    series = ForecastSeriesResponseModel.model_validate(res.json())
    assert series.timezone == "Asia/Kuala_Lumpur"
    assert all(pt.tsMyt.endswith("+08:00") for pt in series.points)


# =============================================================================
# Feature #2 Boundaries: sisa_features Edge Cases
# =============================================================================


@pytest.mark.tier2
@pytest.mark.ml
def test_t2_f02_01_cold_start_sku_less_than_14_days_history(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T2-F02-01: Cold-start SKU with only 5 days history ingests cleanly without NaN quantiles."""
    chain_id = ephemeral_chain_factory("cold5d")
    _clone_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=5, outlet_code="BGS-01")
    res = scoped.ingest_csv(csv_text, filename="cold_5d.csv")
    assert res.status_code in (200, 201), res.response.text
    report = DataQualityReportModel.model_validate(res.json())
    assert report.dateSpanDays == 5
    assert report.validRows == 15


@pytest.mark.tier2
@pytest.mark.ml
def test_t2_f02_02_zero_sales_window_non_negative_forecasts(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
    today_myt_date: Any,
) -> None:
    """T2-F02-02: Zero-sales CSV window yields valid non-negative forecast quantiles."""
    chain_id = ephemeral_chain_factory("zerosales")
    _clone_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    csv_text = build_zero_sales_csv(
        end_date=today_myt_date,
        days=14,
        outlet_code="BGS-01",
    )
    ing = scoped.ingest_csv(csv_text, filename="zero_14d.csv")
    assert ing.status_code in (200, 201), ing.response.text
    report = DataQualityReportModel.model_validate(ing.json())
    assert report.validRows == 14 * 3
    assert report.invalidRows == 0
    if report.totalUnitsSold is not None:
        assert report.totalUnitsSold == 0.0

    # Verify all persisted MongoDB sales rows for the ephemeral chain carry units_sold == 0.
    assert mongo_db["sales"].count_documents({"meta.chain_id": chain_id}) == 14 * 3
    assert (
        mongo_db["sales"].count_documents({"meta.chain_id": chain_id, "units_sold": {"$ne": 0}})
        == 0
    )

    # Poll until async ARQ feature recompute populates the 24-hour forecast series.
    deadline = time.monotonic() + 20.0
    series: ForecastSeriesResponseModel | None = None
    while True:
        fc = scoped.get_forecasts("out_e2e_01", "itm_curry_puff", start_date=today_myt, days=1)
        assert fc.status_code == 200, fc.response.text
        candidate = ForecastSeriesResponseModel.model_validate(fc.json())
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
    for pt in series.points:
        assert math.isfinite(pt.p10) and math.isfinite(pt.p50) and math.isfinite(pt.p90)
        assert 0.0 <= pt.p10 <= pt.p50 <= pt.p90


@pytest.mark.tier2
@pytest.mark.ml
def test_t2_f02_03_johor_sat_sun_vs_kelantan_fri_sat_boundary(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-F02-03: Johor out_jb_03 (SAT_SUN) differs from Kelantan out_kb_04 (FRI_SAT) on Fri/Sun."""
    outlets = {
        o["outletId"]: OutletModel.model_validate(o) for o in api_client.get_outlets().json()
    }
    assert outlets["out_jb_03"].weekendPattern == "SAT_SUN"
    assert outlets["out_kb_04"].weekendPattern == "FRI_SAT"

    jb_s = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_jb_03", "itm_curry_puff", start_date=today_myt, days=7
        ).json(),
    )
    kb_s = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_kb_04", "itm_curry_puff", start_date=today_myt, days=7
        ).json(),
    )
    jb_fri = sum(pt.p50 for pt in jb_s.points if datetime.fromisoformat(pt.tsMyt).weekday() == 4)
    jb_sun = sum(pt.p50 for pt in jb_s.points if datetime.fromisoformat(pt.tsMyt).weekday() == 6)
    kb_fri = sum(pt.p50 for pt in kb_s.points if datetime.fromisoformat(pt.tsMyt).weekday() == 4)
    kb_sun = sum(pt.p50 for pt in kb_s.points if datetime.fromisoformat(pt.tsMyt).weekday() == 6)
    assert (kb_fri / max(1e-6, kb_sun)) > (jb_fri / max(1e-6, jb_sun))


@pytest.mark.tier2
@pytest.mark.ml
def test_t2_f02_04_horizon_gt_24h_mask_consistency(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-F02-04: Days 2-7 (h > 24) retain realistic hourly shape without flatline collapse."""
    series = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=7
        ).json(),
    )
    day_3_active = [pt.p50 for pt in series.points[48:72] if 6 <= pt.hour < 22]
    assert len({round(x, 2) for x in day_3_active}) > 3, "Day 3 forecast collapsed to flatline"
    assert max(day_3_active) > min(day_3_active) >= 0.0


@pytest.mark.tier2
@pytest.mark.ml
def test_t2_f02_05_non_halal_vs_halal_outlet_profile_validity(
    api_client: SisaApiClient,
    cleanup_created_outlets: Any,
) -> None:
    """T2-F02-05: Patching outlet halalStatus between halal_certified and non_halal stays valid."""
    oid = f"out_e2e_hl_{uuid.uuid4().hex[:6]}"
    cleanup_created_outlets(oid)
    res = api_client.create_outlet(
        {
            "outletId": oid,
            "code": f"HL-{oid[-3:].upper()}",
            "name": "Halal Boundary Outlet",
            "state": "WPKL",
            "weekendPattern": "SAT_SUN",
            "schoolGroup": "B",
            "businessDayCutoffHour": 0,
            "halalStatus": "non_halal",
            "operatingHours": {"openHour": 6, "closeHour": 22, "is24h": False},
            "stations": ["Kopi Bar"],
            "posProvider": "storehub",
        },
    )
    assert res.status_code in (200, 201)
    assert OutletModel.model_validate(res.json()).halalStatus == "non_halal"
    p_res = api_client.patch_outlet(oid, {"halalStatus": "halal_certified"})
    assert p_res.status_code == 200
    assert OutletModel.model_validate(p_res.json()).halalStatus == "halal_certified"


# =============================================================================
# Feature #3 Boundaries: Seeded Data & Index Invariants
# =============================================================================


@pytest.mark.tier2
@pytest.mark.ml
def test_t2_f03_01_no_negative_units_sold_in_seeded_sales(
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F03-01: Seeded/non-adjustment sales and net hourly buckets contain zero negative units_sold."""
    # Check raw non-adjustment sales rows so CSV delta adjustments do not masquerade as negative sales.
    neg_count = mongo_db["sales"].count_documents(
        {
            "meta.chain_id": e2e_config.chain_id,
            "event_type": {"$ne": "csv_adjustment"},
            "units_sold": {"$lt": 0},
        },
    )
    assert neg_count == 0

    # Verify net hourly sales buckets (sale + csv_adjustment) never go negative.
    neg_buckets = list(
        mongo_db["sales"].aggregate(
            [
                {"$match": {"meta.chain_id": e2e_config.chain_id}},
                {
                    "$group": {
                        "_id": {
                            "outlet_id": "$meta.outlet_id",
                            "item_id": "$meta.item_id",
                            "ts": "$ts",
                        },
                        "net_units": {"$sum": "$units_sold"},
                    },
                },
                {"$match": {"net_units": {"$lt": 0}}},
                {"$limit": 5},
            ],
        ),
    )
    assert neg_buckets == [], f"Found negative net hourly sales buckets: {neg_buckets}"


@pytest.mark.tier2
@pytest.mark.ml
def test_t2_f03_02_closed_hours_low_impact_on_daytime_means(
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F03-02: Seeded closed hours (00-05) are 0 while daytime 08:00 MYT mean is strong."""
    agg = list(
        mongo_db["sales"].aggregate(
            [
                {
                    "$match": {
                        "meta.chain_id": e2e_config.chain_id,
                        "meta.outlet_id": "out_bangsar_01",
                        "meta.item_id": "itm_curry_puff",
                        "event_type": {"$ne": "csv_adjustment"},
                    },
                },
                {"$group": {"_id": "$hour_myt", "avg_u": {"$avg": "$units_sold"}}},
            ],
        ),
    )
    by_hr = {d["_id"]: d["avg_u"] for d in agg}
    assert by_hr.get(8, 0.0) > 10.0
    for closed_hr in (1, 2, 3, 4):
        assert by_hr.get(closed_hr, 0.0) == 0.0


@pytest.mark.tier2
@pytest.mark.ml
def test_t2_f03_03_year_boundary_continuity_in_730d_span(
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F03-03: 730-day seeded dataset covers >= 720 distinct calendar dates continuously."""
    dates = mongo_db["sales"].distinct(
        "business_date",
        {"meta.chain_id": e2e_config.chain_id, "meta.outlet_id": "out_bangsar_01"},
    )
    assert len(dates) >= 720, f"Expected continuous ~730 days, found {len(dates)} distinct dates"


@pytest.mark.tier2
@pytest.mark.infra
def test_t2_f03_04_single_champion_partial_unique_index_enforced(
    mongo_db: Database[dict[str, Any]],
) -> None:
    """T2-F03-04: Direct insert of a 2nd champion doc in model_versions raises DuplicateKeyError."""
    champ = mongo_db["model_versions"].find_one({"status": "champion"})
    assert champ is not None
    dup_doc = {k: v for k, v in champ.items() if k != "_id"}
    dup_doc["model_version_id"] = f"dup_champ_{uuid.uuid4().hex[:6]}"
    with pytest.raises(DuplicateKeyError):
        mongo_db["model_versions"].insert_one(dup_doc)


@pytest.mark.tier2
@pytest.mark.infra
def test_t2_f03_05_seeded_catalog_counts_and_sku_uniqueness(
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F03-05: Seeded DB maintains exact 5 outlets & 8 items and enforces unique sku_code."""
    assert mongo_db["outlets"].count_documents({"chain_id": e2e_config.chain_id}) == 5
    assert mongo_db["items"].count_documents({"chain_id": e2e_config.chain_id}) == 8

    item = mongo_db["items"].find_one(
        {"chain_id": e2e_config.chain_id, "item_id": "itm_curry_puff"}
    )
    assert item is not None
    dup_item = {k: v for k, v in item.items() if k != "_id"}
    dup_item["item_id"] = f"itm_dup_{uuid.uuid4().hex[:6]}"
    with pytest.raises(DuplicateKeyError):
        mongo_db["items"].insert_one(dup_item)


# =============================================================================
# Feature #4 Boundaries: ML Promotion Gates & Quantile Extremes
# =============================================================================


@pytest.mark.tier2
@pytest.mark.models
def test_t2_f04_01_promotion_gate_fail_wape_regression(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F04-01: Promoting challenger with WAPE > champion WAPE returns 422 PROMOTION_GATE_FAILED."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    champ = next(v for v in models.versions if v.modelVersionId == models.championModelId)
    bad_id = f"bad_wape_{uuid.uuid4().hex[:8]}"
    orig = mongo_db["model_versions"].find_one(
        {"chain_id": champ.chainId, "model_version_id": champ.modelVersionId},
    )
    assert orig is not None
    bad_doc = {k: v for k, v in orig.items() if k != "_id"}
    bad_doc.update(
        {
            "model_version_id": bad_id,
            "algorithm": "lgbm_quantile",
            "status": "challenger",
            "wape": round(champ.wape + 0.08, 4),
            "pinball_loss": round(champ.pinballLoss * 0.90, 4),
            "bias": 0.005,
            "metrics_detail": {
                "pinball_p10": round(champ.metricsDetail.pinballP10 * 0.90, 4),
                "pinball_p50": round(champ.metricsDetail.pinballP50 * 0.90, 4),
                "pinball_p90": round(champ.metricsDetail.pinballP90 * 0.90, 4),
                "coverage_80": 0.80,
            },
        },
    )
    mongo_db["model_versions"].insert_one(bad_doc)
    ds = ds_client_a
    try:
        res = ds.promote_model(bad_id, promoted_by="usr_ds_admin")
        assert res.status_code == 422, res.response.text
        ErrorEnvelopeModel.model_validate(res.json())
    finally:
        mongo_db["model_versions"].delete_many({"model_version_id": bad_id})


@pytest.mark.tier2
@pytest.mark.models
def test_t2_f04_02_promotion_gate_fail_insufficient_pinball_gain(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F04-02: Challenger with pinballLoss > 0.98 * champion.pinballLoss is rejected with 422."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    champ = next(v for v in models.versions if v.modelVersionId == models.championModelId)
    bad_id = f"bad_pb_{uuid.uuid4().hex[:8]}"
    orig = mongo_db["model_versions"].find_one(
        {"chain_id": champ.chainId, "model_version_id": champ.modelVersionId},
    )
    assert orig is not None
    bad_doc = {k: v for k, v in orig.items() if k != "_id"}
    bad_doc.update(
        {
            "model_version_id": bad_id,
            "algorithm": "lgbm_quantile",  # Isolate pinball gate from slice_guard
            "status": "challenger",
            "wape": round(champ.wape * 0.99, 4),
            "pinball_loss": round(champ.pinballLoss * 0.995, 4),  # < 2% pinball gain
            "bias": 0.005,
            "metrics_detail": {
                "pinball_p10": round(champ.metricsDetail.pinballP10 * 0.995, 4),
                "pinball_p50": round(champ.metricsDetail.pinballP50 * 0.995, 4),
                "pinball_p90": round(champ.metricsDetail.pinballP90 * 0.995, 4),
                "coverage_80": 0.80,
            },
        },
    )
    mongo_db["model_versions"].insert_one(bad_doc)
    ds = ds_client_a
    try:
        res = ds.promote_model(bad_id, promoted_by="usr_ds_admin")
        assert res.status_code == 422, res.response.text
        failed_ids = {g["gateId"] for g in res.json().get("failedGates", []) if not g["passed"]}
        assert failed_ids == {"pinball"}
    finally:
        mongo_db["model_versions"].delete_many({"model_version_id": bad_id})


@pytest.mark.tier2
@pytest.mark.models
def test_t2_f04_03_promotion_gate_fail_bias_and_coverage_bounds(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F04-03: Challenger with |bias| > 0.03 and coverage80 < 0.74 is rejected with 422."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    champ = next(v for v in models.versions if v.modelVersionId == models.championModelId)
    bad_id = f"bad_cov_{uuid.uuid4().hex[:8]}"
    orig = mongo_db["model_versions"].find_one(
        {"chain_id": champ.chainId, "model_version_id": champ.modelVersionId},
    )
    assert orig is not None
    bad_doc = {k: v for k, v in orig.items() if k != "_id"}
    bad_doc.update(
        {
            "model_version_id": bad_id,
            "algorithm": "lgbm_quantile",  # Isolate bias and coverage_80 gates from slice_guard
            "status": "challenger",
            "wape": round(champ.wape * 0.90, 4),
            "pinball_loss": round(champ.pinballLoss * 0.90, 4),
            "bias": 0.09,
            "metrics_detail": {
                "pinball_p10": round(champ.metricsDetail.pinballP10 * 0.90, 4),
                "pinball_p50": round(champ.metricsDetail.pinballP50 * 0.90, 4),
                "pinball_p90": round(champ.metricsDetail.pinballP90 * 0.90, 4),
                "coverage_80": 0.62,
            },
        },
    )
    mongo_db["model_versions"].insert_one(bad_doc)
    ds = ds_client_a
    try:
        res = ds.promote_model(bad_id, promoted_by="usr_ds_admin")
        assert res.status_code == 422, res.response.text
        failed_ids = {g["gateId"] for g in res.json().get("failedGates", []) if not g["passed"]}
        assert failed_ids == {"bias", "coverage_80"}
    finally:
        mongo_db["model_versions"].delete_many({"model_version_id": bad_id})


@pytest.mark.tier2
@pytest.mark.models
def test_t2_f04_04_unknown_model_version_id_returns_404(
    ds_client_a: SisaApiClient,
) -> None:
    """T2-F04-04: Unknown modelVersionId returns 404 with structured error envelope."""
    ds = ds_client_a
    bt = ds.get_model_backtests("nonexistent_model_999")
    assert bt.status_code == 404
    ErrorEnvelopeModel.model_validate(bt.json())

    pr = ds.promote_model("nonexistent_model_999", promoted_by="usr_ds_admin")
    assert pr.status_code == 404
    ErrorEnvelopeModel.model_validate(pr.json())


@pytest.mark.tier2
@pytest.mark.ml
def test_t2_f04_05_quantile_monotonicity_across_all_outlets_peak_hours(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-F04-05: 0 <= P10 <= P50 <= P90 strictly holds across all 5 outlets including peak surges."""
    for oid in ("out_bangsar_01", "out_gtown_02", "out_jb_03", "out_kb_04", "out_ss2_05"):
        res = api_client.get_forecasts(oid, "itm_kopi_o", start_date=today_myt, days=7)
        assert res.status_code == 200
        series = ForecastSeriesResponseModel.model_validate(res.json())
        for pt in series.points:
            assert 0.0 <= pt.p10 <= pt.p50 <= pt.p90


# =============================================================================
# Feature #5 Boundaries: Newsvendor Clamping & Batch Thresholds
# =============================================================================


@pytest.mark.tier2
def test_t2_f05_01_negative_margin_cu_le_0_clamps_cr_050(
    api_client: SisaApiClient,
    restore_item_state: Any,
) -> None:
    """T2-F05-01: Cu <= 0 (sellingPrice <= unitCost) emits negative Cu and falls back to CR=0.50."""
    restore_item_state("itm_curry_puff")
    res = api_client.patch_item(
        "itm_curry_puff",
        {"sellingPriceMyr": 1.00, "unitCostMyr": 1.50},
    )
    assert res.status_code == 200, res.response.text
    item = MenuItemModel.model_validate(res.json())
    assert item.marginCuMyr == pytest.approx(-0.50, abs=1e-2)
    assert item.criticalRatio == pytest.approx(0.50, abs=1e-4)


@pytest.mark.tier2
def test_t2_f05_02_zero_or_negative_co_floors_at_001_and_clamps_cr_099(
    api_client: SisaApiClient,
    restore_item_state: Any,
) -> None:
    """T2-F05-02: salvageValue >= unitCost + disposalCost floors Co=0.01 and clamps CR=0.99."""
    restore_item_state("itm_curry_puff")
    res = api_client.patch_item(
        "itm_curry_puff",
        {"sellingPriceMyr": 3.50, "unitCostMyr": 1.10, "salvageValueMyr": 2.00},
    )
    assert res.status_code == 200, res.response.text
    item = MenuItemModel.model_validate(res.json())
    assert item.wasteCostCoMyr == pytest.approx(0.01, abs=1e-4)
    assert item.criticalRatio == pytest.approx(0.99, abs=1e-4)


@pytest.mark.tier2
def test_t2_f05_03_lower_critical_ratio_clamp_001(
    api_client: SisaApiClient,
    restore_item_state: Any,
) -> None:
    """T2-F05-03: Tiny Cu (0.01) + huge disposalCost (50.00) clamps CR strictly >= 0.01."""
    restore_item_state("itm_curry_puff")
    res = api_client.patch_item(
        "itm_curry_puff",
        {
            "sellingPriceMyr": 1.01,
            "unitCostMyr": 1.00,
            "disposalCostMyr": 50.00,
            "salvageValueMyr": 0.00,
        },
    )
    assert res.status_code == 200, res.response.text
    item = MenuItemModel.model_validate(res.json())
    assert item.criticalRatio == pytest.approx(0.01, abs=1e-4)


@pytest.mark.tier2
def test_t2_f05_04_batch_rounding_threshold_05_vs_positive(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-F05-04: itm_egg_tart (batch=12) returns 0 when closed and >= 12 on positive hours."""
    series = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_bangsar_01", "itm_egg_tart", start_date=today_myt, days=1
        ).json(),
    )
    closed_qtys = [pt.recommendedPrepQty for pt in series.points if pt.p90 == 0]
    active_qtys = [pt.recommendedPrepQty for pt in series.points if pt.p50 >= 2.0]
    if closed_qtys:
        assert all(q == 0 for q in closed_qtys)
    # Respect itm_egg_tart's 3h FIFO carry-over zeros at 20:00-21:00 while enforcing batch=12 multiples.
    assert all(
        pt.recommendedPrepQty == 0
        or (pt.recommendedPrepQty >= 12 and pt.recommendedPrepQty % 12 == 0)
        for pt in series.points
    )
    positive_qtys = [pt.recommendedPrepQty for pt in series.points if pt.recommendedPrepQty > 0]
    assert len(positive_qtys) > 0 and all(q >= 12 and q % 12 == 0 for q in positive_qtys)
    assert any(q >= 12 for q in active_qtys)


@pytest.mark.tier2
def test_t2_f05_05_piecewise_knots_exact_equality_cr_050(
    api_client: SisaApiClient,
    restore_item_state: Any,
    today_myt: str,
) -> None:
    """T2-F05-05: Setting Cu == Co (CR == 0.50) yields recommendedPrepQty == round(P50) for batch=1."""
    restore_item_state("itm_curry_puff")
    patch = api_client.patch_item(
        "itm_curry_puff",
        {
            "sellingPriceMyr": 4.00,
            "unitCostMyr": 2.00,
            "disposalCostMyr": 0.0,
            "salvageValueMyr": 0.0,
        },
    )
    assert patch.status_code == 200
    assert patch.json()["criticalRatio"] == pytest.approx(0.50, abs=1e-4)

    series = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
        ).json(),
    )
    for pt in series.points:
        assert pt.recommendedPrepQty == interpolate_newsvendor_qty(
            pt.p10,
            pt.p50,
            pt.p90,
            0.50,
            batch_size=1,
        )


# =============================================================================
# Feature #6 Boundaries: Multi-Tenancy Edge Cases
# =============================================================================


@pytest.mark.tier2
@pytest.mark.tenancy
def test_t2_f06_01_malformed_bearer_token_rejected_401(public_client: SisaApiClient) -> None:
    """T2-F06-01: Malformed Authorization Bearer token returns 401."""
    res = public_client.request(
        "GET",
        "/v1/outlets",
        include_auth=False,
        extra_headers={"Authorization": "Bearer badformat"},
    )
    assert res.status_code == 401
    ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier2
@pytest.mark.tenancy
def test_t2_f06_02_conflicting_header_and_bearer_no_cross_chain_leak(
    api_client: SisaApiClient,
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T2-F06-02: Conflicting X-Sisa-Chain-Id and Bearer token never leaks another chain's outlets."""
    legacy_res = public_client.request(
        "GET",
        "/v1/outlets",
        include_auth=False,
        extra_headers={
            "X-Sisa-Chain-Id": e2e_config.chain_b_id,
            "Authorization": f"Bearer sisa-demo:{e2e_config.chain_id}:hq_ops:usr_test",
        },
    )
    assert legacy_res.status_code == 401

    # Also verify a real Chain A JWT ignores spoofed X-Sisa-Chain-Id: chn_mamak_maju.
    jwt_res = api_client.request(
        "GET",
        "/v1/outlets",
        extra_headers={"X-Sisa-Chain-Id": e2e_config.chain_b_id},
    )
    assert jwt_res.status_code == 200
    chain_ids = {o["chainId"] for o in jwt_res.json()}
    assert chain_ids == {e2e_config.chain_id}


@pytest.mark.tier2
@pytest.mark.tenancy
def test_t2_f06_03_unknown_chain_id_returns_empty_not_default_seed(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
) -> None:
    """T2-F06-03: Unknown chain_id returns empty [] / items: [] and never falls back to chn_kopi_kawan."""
    unknown_chain = "chn_nonexistent_999"
    try:
        ghost = api_client.with_context(chain_id=unknown_chain, role="hq_ops")
        assert ghost.get_outlets().json() == []
        assert ghost.get_items(limit=50).json()["items"] == []
        assert ghost.get_waste_logs(limit=50).json()["items"] == []
    finally:
        purge_chain_state(mongo_db, redis_client, unknown_chain)


@pytest.mark.tier2
@pytest.mark.tenancy
def test_t2_f06_04_cross_chain_patch_write_protection(
    api_client: SisaApiClient,
    api_client_b: SisaApiClient,
    sup_client_b: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-F06-04: Chain B PATCH on Chain A's item or prep task returns 404 without mutating Chain A."""
    before = next(
        it
        for it in api_client.get_items(limit=50).json()["items"]
        if it["itemId"] == "itm_curry_puff"
    )
    b_item_res = api_client_b.patch_item("itm_curry_puff", {"sellingPriceMyr": 99.99})
    assert b_item_res.status_code == 404

    # Use Chain B supervisor (PATCH /v1/prep/tasks/{id} requires supervisor) to verify 404-before-403
    b_task_res = sup_client_b.patch_prep_task(
        "tsk_out_bangsar_01_itm_curry_puff_08",
        {"status": "completed", "actualPreppedQty": 99},
        outlet_id="out_bangsar_01",
        business_date=today_myt,
    )
    assert b_task_res.status_code == 404

    after = next(
        it
        for it in api_client.get_items(limit=50).json()["items"]
        if it["itemId"] == "itm_curry_puff"
    )
    assert after["sellingPriceMyr"] == before["sellingPriceMyr"]


@pytest.mark.tier2
@pytest.mark.tenancy
def test_t2_f06_05_prototype_pollution_and_nosql_injection_keys(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-F06-05: __proto__, constructor, and $ne query strings fail safely with 400/404/422."""
    for bad_id in ("__proto__", "constructor", '{"$ne":""}'):
        r1 = api_client.get_prep_today(bad_id, today_myt)
        assert r1.status_code in (400, 404, 422), f"Unexpected {r1.status_code} for {bad_id}"
        r2 = api_client.patch_item(bad_id, {"sellingPriceMyr": 4.00})
        assert r2.status_code in (400, 404, 422), f"Unexpected {r2.status_code} for {bad_id}"


# =============================================================================
# Feature #7 Boundaries: CSV Dedup, Overlap Delta, Naive TZ, Webhook Limits
# =============================================================================


@pytest.mark.tier2
@pytest.mark.ingestion
def test_t2_f07_01_identical_csv_sha256_reupload_skips_duplicates(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T2-F07-01: Re-uploading identical CSV skips via SHA-256 without increasing sales count."""
    chain_id = ephemeral_chain_factory("sha256")
    _clone_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=10, outlet_code="BGS-01")
    first = DataQualityReportModel.model_validate(
        scoped.ingest_csv(csv_text, filename="a.csv").json()
    )
    assert first.validRows == 30
    sales_after_first = mongo_db["sales"].count_documents({"meta.chain_id": chain_id})

    second = DataQualityReportModel.model_validate(
        scoped.ingest_csv(csv_text, filename="a.csv").json()
    )
    assert second.duplicateRows == first.validRows
    assert mongo_db["sales"].count_documents({"meta.chain_id": chain_id}) == sales_after_first


@pytest.mark.tier2
@pytest.mark.ingestion
def test_t2_f07_02_overlapping_modified_csv_emits_delta_adjustment(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T2-F07-02: Overlapping CSV with modified 30 -> 35 qty writes +5 csv_adjustment delta."""
    chain_id = ephemeral_chain_factory("overlap")
    _clone_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    base_csv = build_overlapping_delta_csv(
        end_date=today_myt_date,
        days=5,
        base_units=30,
        modified_units=30,
    )
    scoped.ingest_csv(base_csv, filename="base.csv")

    mod_csv = build_overlapping_delta_csv(
        end_date=today_myt_date,
        days=5,
        modified_day_offset=0,
        modified_hour=8,
        base_units=30,
        modified_units=35,
    )
    res2 = scoped.ingest_csv(mod_csv, filename="overlap_mod.csv")
    assert res2.status_code in (200, 201), res2.response.text

    adj_docs = list(
        mongo_db["sales"].find({"meta.chain_id": chain_id, "event_type": "csv_adjustment"}),
    )
    assert len(adj_docs) == 1
    assert adj_docs[0]["units_sold"] == 5


@pytest.mark.tier2
@pytest.mark.ingestion
def test_t2_f07_03_naive_dd_mm_yyyy_timestamps_localized_to_myt(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T2-F07-03: Naive DD/MM/YYYY HH:MM timestamps flag naive_tz_assumed_myt and store UTC-8h."""
    chain_id = ephemeral_chain_factory("naivetz")
    _clone_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    csv_text = build_naive_myt_csv(target_date=today_myt_date, hours=(8, 12), units_sold=24)
    res = scoped.ingest_csv(csv_text, filename="naive_myt.csv")
    assert res.status_code in (200, 201), res.response.text
    report = DataQualityReportModel.model_validate(res.json())
    assert report.timezoneAssumed == "naive_tz_assumed_myt"
    assert report.warnings and len(report.warnings) >= 1

    doc = mongo_db["sales"].find_one({"meta.chain_id": chain_id, "hour_myt": 8})
    assert doc is not None
    ts_utc = doc["ts"]
    if ts_utc.tzinfo is None:
        ts_utc = ts_utc.replace(tzinfo=UTC)
    assert ts_utc.hour == 0  # 08:00 MYT == 00:00 UTC


@pytest.mark.tier2
@pytest.mark.ingestion
def test_t2_f07_04_pos_webhook_over_500_lines_rejected(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T2-F07-04: POS webhook batch > 500 lines is rejected (400/422) without partial write."""
    chain_id = ephemeral_chain_factory("wh501")
    _clone_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    ts_iso = datetime(
        today_myt_date.year, today_myt_date.month, today_myt_date.day, 10, 0, tzinfo=MYT
    ).isoformat()
    events = [
        {
            "posTxId": f"bulk_{i}",
            "lineSeq": 1,
            "outletId": "out_e2e_01",
            "sku": "PST-KRP-01",
            "timestamp": ts_iso,
            "unitsSold": 1,
            "unitPriceMyr": 3.50,
            "eventType": "sale",
        }
        for i in range(501)
    ]
    res = scoped.ingest_pos_webhook(
        {"provider": "storehub", "outletId": "out_e2e_01", "events": events}
    )
    assert res.status_code in (400, 422), res.response.text
    assert mongo_db["sales"].count_documents({"meta.chain_id": chain_id}) == 0


@pytest.mark.tier2
@pytest.mark.ingestion
def test_t2_f07_05_pos_webhook_retry_dedup_void_and_cutoff_4(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T2-F07-05: Retry dedup + negative void + 01:30 MYT on cutoff_hour=4 maps to previous day."""
    chain_id = ephemeral_chain_factory("whvoid")
    _clone_chain_catalog(
        mongo_db,
        e2e_config.chain_id,
        chain_id,
        outlet_id="out_e2e_24h",
        outlet_code="MMK-24",
        cutoff_hour=4,
        is_24h=True,
    )
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    tx_id = f"sh_{uuid.uuid4().hex[:8]}"
    ts_0130 = datetime(
        today_myt_date.year,
        today_myt_date.month,
        today_myt_date.day,
        1,
        30,
        tzinfo=MYT,
    ).isoformat()
    sale_event = {
        "posTxId": tx_id,
        "lineSeq": 1,
        "outletId": "out_e2e_24h",
        "sku": "PST-KRP-01",
        "timestamp": ts_0130,
        "unitsSold": 10,
        "unitPriceMyr": 3.50,
        "eventType": "sale",
    }
    r1 = PosWebhookResponseModel.model_validate(
        scoped.ingest_pos_webhook(
            {"provider": "storehub", "outletId": "out_e2e_24h", "events": [sale_event]}
        ).json(),
    )
    assert r1.acceptedCount == 1

    # Replay identical posTxId -> deduplicatedCount == 1.
    r2 = PosWebhookResponseModel.model_validate(
        scoped.ingest_pos_webhook(
            {"provider": "storehub", "outletId": "out_e2e_24h", "events": [sale_event]}
        ).json(),
    )
    assert r2.deduplicatedCount == 1 and r2.acceptedCount == 0

    # Void 4 units at 01:30 MYT -> negative units_sold and business_date == yesterday.
    void_event = {
        "posTxId": f"{tx_id}_void",
        "lineSeq": 1,
        "outletId": "out_e2e_24h",
        "sku": "PST-KRP-01",
        "timestamp": ts_0130,
        "unitsSold": -4,
        "unitPriceMyr": 3.50,
        "eventType": "void",
        "refPosTxId": tx_id,
    }
    r3 = PosWebhookResponseModel.model_validate(
        scoped.ingest_pos_webhook(
            {"provider": "storehub", "outletId": "out_e2e_24h", "events": [void_event]}
        ).json(),
    )
    assert r3.acceptedCount == 1

    expected_bdate = (today_myt_date - timedelta(days=1)).isoformat()
    docs = list(mongo_db["sales"].find({"meta.chain_id": chain_id}))
    assert sum(d["units_sold"] for d in docs) == 6
    assert all(d["business_date"] == expected_bdate for d in docs)


# =============================================================================
# Feature #8 Boundaries: Grid Bounds, Days Bounds, Fallback Tiers, Idempotency
# =============================================================================


@pytest.mark.tier2
@pytest.mark.serving
def test_t2_f08_01_forecasts_grid_limit_and_bad_cursor_bounds(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-F08-01: grid limit=201 returns 422; malformed cursor returns 400/422."""
    r_lim = api_client.get_forecasts_grid("out_bangsar_01", business_date=today_myt, limit=201)
    assert r_lim.status_code == 422

    r_cur = api_client.get_forecasts_grid(
        "out_bangsar_01",
        business_date=today_myt,
        cursor="!!!not-base64-cursor!!!",
        limit=10,
    )
    assert r_cur.status_code in (400, 422)


@pytest.mark.tier2
@pytest.mark.serving
def test_t2_f08_02_forecasts_days_out_of_1_to_7_bounds(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-F08-02: GET /v1/forecasts with days=0 or days=8 returns 422."""
    assert (
        api_client.get_forecasts(
            "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=0
        ).status_code
        == 422
    )
    assert (
        api_client.get_forecasts(
            "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=8
        ).status_code
        == 422
    )


@pytest.mark.tier2
@pytest.mark.serving
def test_t2_f08_03_fallback_tier1_prior_horizon(
    api_client: SisaApiClient,
    today_myt: str,
    today_myt_date: Any,
) -> None:
    """T2-F08-03: Horizon date without run_date==target_date activates FALLBACK_PRIOR_HORIZON."""
    future_date = (today_myt_date + timedelta(days=2)).isoformat()
    res = api_client.get_prep_today("out_bangsar_01", future_date)
    assert res.status_code == 200, res.response.text
    prep = PrepTodayResponseModel.model_validate(res.json())
    assert prep.isFallback is True
    assert prep.freshness.status == "FALLBACK_PRIOR_HORIZON"
    assert prep.freshness.sourceRunDate == today_myt
    assert prep.freshness.banner is not None
    assert prep.freshness.banner.severity == "warning"


@pytest.mark.tier2
@pytest.mark.serving
def test_t2_f08_04_fallback_tier2_shifted_day_on_ephemeral_chain(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
    today_myt_date: Any,
) -> None:
    """T2-F08-04: Ephemeral chain with only T-1 run_date/target_date triggers FALLBACK_SHIFTED_DAY."""
    chain_id = ephemeral_chain_factory("fb_shifted")
    _clone_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    yesterday = (today_myt_date - timedelta(days=1)).isoformat()

    # Copy one forecast bucket from chn_kopi_kawan and shift it to T-1 only.
    sample_fc = mongo_db["forecasts"].find_one(
        {
            "chain_id": e2e_config.chain_id,
            "outlet_id": "out_bangsar_01",
            "item_id": "itm_curry_puff",
            "target_date": today_myt,
        },
    )
    assert sample_fc is not None
    t_minus_1_doc = {k: v for k, v in sample_fc.items() if k != "_id"}
    t_minus_1_doc.update(
        {
            "chain_id": chain_id,
            "outlet_id": "out_e2e_01",
            "target_date": yesterday,
            "run_date": yesterday,
            "horizon_day": 1,
            "expires_at": datetime.now(UTC) + timedelta(days=7),
        },
    )
    mongo_db["forecasts"].insert_one(t_minus_1_doc)

    scoped = api_client.with_context(chain_id=chain_id, role="supervisor")
    res = scoped.get_prep_today("out_e2e_01", today_myt)
    assert res.status_code == 200, res.response.text
    prep = PrepTodayResponseModel.model_validate(res.json())
    assert prep.isFallback is True
    assert prep.freshness.status == "FALLBACK_SHIFTED_DAY"
    assert len(prep.tasks) > 0


@pytest.mark.tier2
@pytest.mark.serving
def test_t2_f08_05_patch_prep_task_negative_qty_and_idempotency(
    api_client: SisaApiClient,
    sup_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T2-F08-05: actualPreppedQty=-5 returns 422; replaying idempotencyKey inserts 0 duplicates."""
    prep = PrepTodayResponseModel.model_validate(
        api_client.get_prep_today("out_bangsar_01", today_myt).json(),
    )
    target = prep.tasks[0]
    sup = sup_client_a

    bad = sup.patch_prep_task(
        target.taskId,
        {"actualPreppedQty": -5},
        outlet_id="out_bangsar_01",
        business_date=today_myt,
    )
    assert bad.status_code == 422

    idem = f"idem_t2_{uuid.uuid4().hex[:8]}"
    try:
        r1 = sup.patch_prep_task(
            target.taskId,
            {"status": "completed", "actualPreppedQty": 33, "idempotencyKey": idem},
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )
        r2 = sup.patch_prep_task(
            target.taskId,
            {"status": "completed", "actualPreppedQty": 33, "idempotencyKey": idem},
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )
        assert r1.status_code == 200 and r2.status_code == 200
        cnt = mongo_db["prep_tasks"].count_documents(
            {
                "chain_id": e2e_config.chain_id,
                "outlet_id": "out_bangsar_01",
                "business_date": today_myt,
                "task_id": target.taskId,
            },
        )
        assert cnt == 1
    finally:
        sup.patch_prep_task(
            target.taskId,
            {
                "status": target.status,
                "actualPreppedQty": target.actualPreppedQty,
                "idempotencyKey": f"rst_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )


# =============================================================================
# Feature #9 Boundaries: Promotion Race, Archiving, Fold Ordering, fc_ver Bump
# =============================================================================


@pytest.mark.tier2
@pytest.mark.models
def test_t2_f09_01_concurrent_promotion_race_single_champion(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    restore_champion_state: None,
) -> None:
    """T2-F09-01: Two simultaneous promote calls produce zero 500s and preserve 1 champion."""
    ds_token = ds_client_a.ensure_authenticated()
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    champ = next(v for v in models.versions if v.modelVersionId == models.championModelId)
    tmpl = next((v for v in models.versions if v.algorithm == "lgbm_quantile"), champ)
    cand_id = f"race_cand_{uuid.uuid4().hex[:8]}"
    orig = mongo_db["model_versions"].find_one(
        {"chain_id": tmpl.chainId, "model_version_id": tmpl.modelVersionId},
    )
    assert orig is not None
    doc = {k: v for k, v in orig.items() if k != "_id"}
    doc.update(
        {
            "model_version_id": cand_id,
            "algorithm": "lgbm_quantile",
            "status": "challenger",
            "wape": round(max(0.01, champ.wape * 0.90), 4),
            "pinball_loss": round(max(0.01, champ.pinballLoss * 0.90), 4),
            "bias": 0.004,
            "metrics_detail": {
                "pinball_p10": round(max(0.01, champ.metricsDetail.pinballP10 * 0.90), 4),
                "pinball_p50": round(max(0.01, champ.metricsDetail.pinballP50 * 0.90), 4),
                "pinball_p90": round(max(0.01, champ.metricsDetail.pinballP90 * 0.90), 4),
                "coverage_80": 0.80,
            },
        },
    )
    mongo_db["model_versions"].insert_one(doc)

    def _promote() -> int:
        with SisaApiClient(e2e_config.api_url, access_token=ds_token) as cli:
            return cli.promote_model(cand_id, promoted_by="usr_ds_race").status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(lambda _: _promote(), range(2)))
        assert all(c < 500 for c in codes), f"Concurrent promote returned 5xx: {codes}"
        assert (
            mongo_db["model_versions"].count_documents(
                {"chain_id": e2e_config.chain_id, "status": "champion"},
            )
            == 1
        )
    finally:
        mongo_db["model_versions"].delete_many({"model_version_id": cand_id})


@pytest.mark.tier2
@pytest.mark.models
def test_t2_f09_02_prior_champion_transitions_to_archived(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    restore_champion_state: None,
) -> None:
    """T2-F09-02: Promoting a challenger moves prior champion status to 'archived' (not deleted)."""
    before = ModelListResponseModel.model_validate(api_client.get_models().json())
    old_champ_id = before.championModelId
    champ = next(v for v in before.versions if v.modelVersionId == old_champ_id)
    tmpl = next((v for v in before.versions if v.algorithm == "lgbm_quantile"), champ)

    cand_id = f"arch_cand_{uuid.uuid4().hex[:8]}"
    orig = mongo_db["model_versions"].find_one(
        {"chain_id": tmpl.chainId, "model_version_id": tmpl.modelVersionId},
    )
    assert orig is not None
    doc = {k: v for k, v in orig.items() if k != "_id"}
    doc.update(
        {
            "model_version_id": cand_id,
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
        },
    )
    mongo_db["model_versions"].insert_one(doc)
    ds = ds_client_a
    try:
        res = ds.promote_model(cand_id, promoted_by="usr_ds_admin")
        assert res.status_code == 200
        after = ModelListResponseModel.model_validate(res.json())
        old_ver = next(v for v in after.versions if v.modelVersionId == old_champ_id)
        assert old_ver.status == "archived"
    finally:
        mongo_db["model_versions"].delete_many({"model_version_id": cand_id})


@pytest.mark.tier2
@pytest.mark.models
def test_t2_f09_03_promote_empty_body_handled_cleanly(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    restore_champion_state: None,
) -> None:
    """T2-F09-03: Empty JSON body {} on promote defaults or returns 4xx cleanly without 500."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    ds = ds_client_a
    res = ds.promote_model(models.championModelId, body={})
    assert res.status_code in (200, 409, 422)


@pytest.mark.tier2
@pytest.mark.models
def test_t2_f09_04_backtest_folds_sorted_ascending(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
) -> None:
    """T2-F09-04: Backtest folds are strictly sorted ascending by fold index and foldOriginDate."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    # Backtests endpoint requires ds_admin role
    bt = ModelBacktestsResponseModel.model_validate(
        ds_client_a.get_model_backtests(models.championModelId).json(),
    )
    fold_nums = [f.fold for f in bt.folds]
    fold_dates = [f.foldOriginDate for f in bt.folds]
    assert fold_nums == sorted(fold_nums)
    assert fold_dates == sorted(fold_dates)


@pytest.mark.tier2
@pytest.mark.models
def test_t2_f09_05_promotion_bumps_redis_fc_ver(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
    restore_champion_state: None,
) -> None:
    """T2-F09-05: Successful promotion strictly changes Redis sisa:v1:fc_ver:{chain}:{today_myt}."""
    ver_key = f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}"
    api_client.get_prep_today("out_bangsar_01", today_myt)
    ver_before = redis_client.get(ver_key)

    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    champ = next(v for v in models.versions if v.modelVersionId == models.championModelId)
    tmpl = next((v for v in models.versions if v.algorithm == "lgbm_quantile"), champ)
    cand_id = f"ver_cand_{uuid.uuid4().hex[:8]}"
    orig = mongo_db["model_versions"].find_one(
        {"chain_id": tmpl.chainId, "model_version_id": tmpl.modelVersionId},
    )
    assert orig is not None
    doc = {k: v for k, v in orig.items() if k != "_id"}
    doc.update(
        {
            "model_version_id": cand_id,
            "algorithm": "lgbm_quantile",
            "status": "challenger",
            "wape": round(max(0.01, champ.wape * 0.90), 4),
            "pinball_loss": round(max(0.01, champ.pinballLoss * 0.90), 4),
            "bias": 0.005,
            "metrics_detail": {
                "pinball_p10": round(max(0.01, champ.metricsDetail.pinballP10 * 0.90), 4),
                "pinball_p50": round(max(0.01, champ.metricsDetail.pinballP50 * 0.90), 4),
                "pinball_p90": round(max(0.01, champ.metricsDetail.pinballP90 * 0.90), 4),
                "coverage_80": 0.80,
            },
        },
    )
    mongo_db["model_versions"].insert_one(doc)
    ds = ds_client_a
    try:
        res = ds.promote_model(cand_id, promoted_by="usr_ds_admin")
        assert res.status_code == 200
        ver_after = redis_client.get(ver_key)
        assert ver_after is not None and ver_after != ver_before
    finally:
        mongo_db["model_versions"].delete_many({"model_version_id": cand_id})


# =============================================================================
# Feature #10 Boundaries: Waste Validation, Idempotency, Tampering, Outlets
# =============================================================================


@pytest.mark.tier2
@pytest.mark.waste
def test_t2_f10_01_waste_log_invalid_qty_or_reason_422(api_client: SisaApiClient) -> None:
    """T2-F10-01: qtyUnits <= 0 or invalid reason returns 422."""
    for bad_payload in (
        {
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": 0,
            "reason": "other",
        },
        {
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": -3,
            "reason": "other",
        },
        {
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": 5,
            "reason": "bad_reason",
        },
    ):
        assert api_client.create_waste_log(bad_payload).status_code == 422


@pytest.mark.tier2
@pytest.mark.waste
def test_t2_f10_02_waste_log_duplicate_idempotency_key_no_dup_doc(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F10-02: Replaying POST /v1/waste-logs with same idempotencyKey inserts zero duplicates."""
    idem = f"wst_dup_{uuid.uuid4().hex[:10]}"
    payload = {
        "outletId": "out_bangsar_01",
        "itemId": "itm_curry_puff",
        "qtyUnits": 4,
        "reason": "over_prepped",
        "idempotencyKey": idem,
    }
    try:
        r1 = api_client.create_waste_log(payload)
        assert r1.status_code == 201
        r2 = api_client.create_waste_log(payload)
        assert r2.status_code in (200, 201, 409)
        count = mongo_db["waste_logs"].count_documents(
            {"chain_id": e2e_config.chain_id, "idempotency_key": idem},
        )
        assert count == 1
    finally:
        mongo_db["waste_logs"].delete_many(
            {"chain_id": e2e_config.chain_id, "idempotency_key": idem},
        )


@pytest.mark.tier2
@pytest.mark.waste
def test_t2_f10_03_waste_log_ignores_tampered_client_myr_loss(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F10-03: Server ignores client-supplied myrLoss=0.01 and computes authoritative RM 11.00."""
    idem = f"wst_tamper_{uuid.uuid4().hex[:8]}"
    res = api_client.create_waste_log(
        {
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": 10,
            "myrLoss": 0.01,
            "reason": "end_of_day_unsold",
            "idempotencyKey": idem,
        },
    )
    assert res.status_code == 201, res.response.text
    entry = WasteLogEntryModel.model_validate(res.json())
    try:
        assert entry.myrLoss == pytest.approx(11.00, abs=0.01)
    finally:
        mongo_db["waste_logs"].delete_many(
            {"chain_id": e2e_config.chain_id, "waste_log_id": entry.wasteLogId},
        )


@pytest.mark.tier2
@pytest.mark.waste
def test_t2_f10_04_waste_logs_limit_over_200_and_empty_outlet(
    api_client: SisaApiClient,
    cleanup_created_outlets: Any,
) -> None:
    """T2-F10-04: limit=500 returns 422; nonexistent outlet returns 404; empty outlet returns []."""
    assert api_client.get_waste_logs(limit=500).status_code == 422

    # Nonexistent outletId must fail closed with 404 OUTLET_NOT_FOUND
    missing_res = api_client.get_waste_logs(outlet_id="out_does_not_exist_999", limit=20)
    assert missing_res.status_code == 404
    ErrorEnvelopeModel.model_validate(missing_res.json())

    # Valid newly-created empty outlet returns 200 with items == []
    empty_oid = f"out_e2e_empty_{uuid.uuid4().hex[:6]}"
    cleanup_created_outlets(empty_oid)
    create_res = api_client.create_outlet(
        {
            "outletId": empty_oid,
            "code": f"EM-{empty_oid[-3:].upper()}",
            "name": "Empty Waste Outlet",
            "state": "WPKL",
            "weekendPattern": "SAT_SUN",
            "schoolGroup": "B",
            "businessDayCutoffHour": 0,
            "halalStatus": "halal_certified",
            "operatingHours": {"openHour": 6, "closeHour": 22, "is24h": False},
            "stations": ["Kopi Bar"],
            "posProvider": "storehub",
        },
    )
    assert create_res.status_code in (200, 201), create_res.response.text
    empty_res = api_client.get_waste_logs(outlet_id=empty_oid, limit=20)
    assert empty_res.status_code == 200
    assert WasteLogPageModel.model_validate(empty_res.json()).items == []


@pytest.mark.tier2
@pytest.mark.waste
def test_t2_f10_05_outlet_duplicate_409_and_invalid_cutoff_422(
    api_client: SisaApiClient,
) -> None:
    """T2-F10-05: Duplicate outletId returns 409 (not 500); businessDayCutoffHour=2 returns 422."""
    dup_res = api_client.create_outlet(
        {
            "outletId": "out_bangsar_01",
            "code": "BGS-DUP",
            "name": "Duplicate Bangsar",
            "state": "WPKL",
            "weekendPattern": "SAT_SUN",
            "schoolGroup": "B",
            "businessDayCutoffHour": 0,
            "halalStatus": "halal_certified",
            "operatingHours": {"openHour": 6, "closeHour": 22, "is24h": False},
            "stations": ["Kopi Bar"],
            "posProvider": "storehub",
        },
    )
    assert dup_res.status_code == 409

    bad_cut = api_client.create_outlet(
        {
            "outletId": f"out_bad_cut_{uuid.uuid4().hex[:6]}",
            "code": "BAD-02",
            "name": "Bad Cutoff",
            "state": "WPKL",
            "weekendPattern": "SAT_SUN",
            "schoolGroup": "B",
            "businessDayCutoffHour": 2,
            "halalStatus": "halal_certified",
            "operatingHours": {"openHour": 6, "closeHour": 22, "is24h": False},
            "stations": ["Kopi Bar"],
            "posProvider": "storehub",
        },
    )
    assert bad_cut.status_code == 422


# =============================================================================
# Feature #11 Boundaries: Public & Healthz Guardrails
# =============================================================================


@pytest.mark.tier2
@pytest.mark.public
def test_t2_f11_01_public_routes_ignore_spoofed_chain_header(
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T2-F11-01: Spoofed X-Sisa-Chain-Id: chn_mamak_maju still returns chn_kopi_kawan public sample."""
    sf = public_client.get_public_sample_forecast(
        extra_headers={"X-Sisa-Chain-Id": e2e_config.chain_b_id},
    )
    assert sf.status_code == 200
    assert ForecastSeriesResponseModel.model_validate(sf.json()).outletId == "out_bangsar_01"


@pytest.mark.tier2
@pytest.mark.public
def test_t2_f11_02_public_routes_readonly_405(public_client: SisaApiClient) -> None:
    """T2-F11-02: POST/PATCH/DELETE on /v1/public/* return 405 Method Not Allowed."""
    for path in ("/v1/public/sample-forecast", "/v1/public/model-card"):
        for method in ("POST", "PATCH", "DELETE"):
            r = public_client.request(method, path, include_auth=False, json={})
            assert r.status_code == 405, f"{method} {path} returned {r.status_code}"


@pytest.mark.tier2
@pytest.mark.public
def test_t2_f11_03_public_model_card_complete_metrics(public_client: SisaApiClient) -> None:
    """T2-F11-03: Public model card excludes untrained records (valid mlflowRunId & metricsDetail)."""
    card = PublicModelCardResponseModel.model_validate(public_client.get_public_model_card().json())
    assert len(card.versions) >= 1
    for mv in card.versions:
        assert mv.mlflowRunId.strip() != ""
        assert 0.0 <= mv.metricsDetail.coverage80 <= 1.0


@pytest.mark.tier2
@pytest.mark.public
def test_t2_f11_04_public_sample_24h_ordered_hours(public_client: SisaApiClient) -> None:
    """T2-F11-04: Public sample forecast covers hours 0..23 in exact ascending order."""
    sf = ForecastSeriesResponseModel.model_validate(
        public_client.get_public_sample_forecast().json()
    )
    assert [pt.hour for pt in sf.points] == list(range(24))


@pytest.mark.tier2
@pytest.mark.public
def test_t2_f11_05_healthz_post_returns_405(public_client: SisaApiClient) -> None:
    """T2-F11-05: POST /healthz returns 405 Method Not Allowed."""
    res = public_client.request("POST", "/healthz", include_auth=False)
    assert res.status_code == 405


# =============================================================================
# Feature #13 Boundaries: E2E Config, Cleanup, Header Edge Cases, Timeouts
# =============================================================================


@pytest.mark.tier2
def test_t2_f13_01_missing_env_vars_graceful_defaults() -> None:
    """T2-F13-01: load_e2e_config({}) resolves all 7 defaults without KeyError."""
    cfg = load_e2e_config({})
    assert cfg.api_url == "http://127.0.0.1:8000"
    assert cfg.chain_id == "chn_kopi_kawan"
    assert cfg.chain_b_id == "chn_mamak_maju"


@pytest.mark.tier2
def test_t2_f13_02_ephemeral_chain_cleanup_on_mid_test_failure(
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
) -> None:
    """T2-F13-02: purge_chain_state cleans up Mongo & Redis even if a test raises midway."""
    cid = f"chn_e2e_fail_{uuid.uuid4().hex[:8]}"
    try:
        mongo_db["outlets"].insert_one({"chain_id": cid, "outlet_id": "out_fail_01"})
        redis_client.set(f"sisa:v1:fc_ver:{cid}:2026-11-28", "v_fail", ex=60)
        raise RuntimeError("Simulated mid-test assertion failure")
    except RuntimeError:
        purge_chain_state(mongo_db, redis_client, cid)

    assert mongo_db["outlets"].count_documents({"chain_id": cid}) == 0
    assert redis_client.get(f"sisa:v1:fc_ver:{cid}:2026-11-28") is None


@pytest.mark.tier2
@pytest.mark.ingestion
def test_t2_f13_03_blank_and_duplicate_csv_header_edge_cases(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F13-03: Blank or duplicate CSV headers fail gracefully (422 or isReadyToComplete=False), never 500."""
    chain_id = ephemeral_chain_factory("badhdr")
    _clone_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    blank_csv = build_blank_or_duplicate_header_csv(mode="blank")
    blank_res = scoped.ingest_csv(blank_csv, filename="blank_hdr.csv")
    assert blank_res.status_code in (200, 201, 400, 422), (
        f"Unexpected {blank_res.status_code}: {blank_res.response.text}"
    )
    if blank_res.status_code in (200, 201):
        blank_rep = DataQualityReportModel.model_validate(blank_res.json())
        assert blank_rep.isReadyToComplete is False or blank_rep.invalidRows > 0

    # Auto-mapping disambiguates duplicate raw header ('price' -> 'price (2)') cleanly.
    dup_csv = build_blank_or_duplicate_header_csv(mode="duplicate")
    dup_res = scoped.ingest_csv(dup_csv, filename="duplicate_hdr.csv")
    assert dup_res.status_code in (200, 201), (
        f"Unexpected {dup_res.status_code}: {dup_res.response.text}"
    )
    dup_rep = DataQualityReportModel.model_validate(dup_res.json())
    assert dup_rep.totalRows == 1
    assert dup_rep.validRows == 1
    assert dup_rep.isReadyToComplete is True

    # Explicit duplicate column_mapping (two Sisa fields mapped to 'price') must block completion.
    dup_map_res = scoped.ingest_csv(
        dup_csv,
        filename="duplicate_map.csv",
        column_mapping={
            "timestamp": "timestamp",
            "outlet": "outlet",
            "sku": "sku",
            "units_sold": "price",
            "price": "price",
        },
    )
    assert dup_map_res.status_code in (200, 201, 400, 422), (
        f"Unexpected {dup_map_res.status_code}: {dup_map_res.response.text}"
    )
    if dup_map_res.status_code in (200, 201):
        dup_map_rep = DataQualityReportModel.model_validate(dup_map_res.json())
        assert dup_map_rep.isReadyToComplete is False


@pytest.mark.tier2
def test_t2_f13_04_api_and_mongo_timeout_fail_fast() -> None:
    """T2-F13-04: Unreachable API or MongoDB fails fast within short timeout rather than hanging."""
    with (
        httpx.Client(base_url="http://127.0.0.1:59999", timeout=0.5, trust_env=False) as bad_http,
        pytest.raises(httpx.HTTPError),
    ):
        bad_http.get("/healthz")

    bad_mongo: MongoClient[dict[str, Any]] = MongoClient(
        "mongodb://127.0.0.1:59998/sisa",
        serverSelectionTimeoutMS=300,
        connectTimeoutMS=300,
    )
    try:
        with pytest.raises(PyMongoError):
            bad_mongo.admin.command("ping")
    finally:
        bad_mongo.close()


@pytest.mark.tier2
def test_t2_f13_05_live_config_isolation() -> None:
    """T2-F13-05: load_e2e_config accepts custom dict overrides without mutating global defaults."""
    custom = load_e2e_config({"SISA_API_URL": "http://api:8000/", "SISA_CHAIN_ID": "chn_custom"})
    assert custom.api_url == "http://api:8000"
    assert custom.chain_id == "chn_custom"


# =============================================================================
# Feature #14 Boundaries: Redis Flush, Decimal128, UTF-8, Inactive Item, Concurrency
# =============================================================================


@pytest.mark.tier2
@pytest.mark.infra
def test_t2_f14_01_cold_redis_flush_recovery(
    api_client: SisaApiClient,
    public_client: SisaApiClient,
    redis_client: redis.Redis,
    today_myt: str,
) -> None:
    """T2-F14-01: Flushing Redis DB rebuilds caches cleanly across /today, /forecasts, /summary, /public."""
    redis_client.flushdb()

    r_today = api_client.get_prep_today("out_bangsar_01", today_myt)
    r_fc = api_client.get_forecasts(
        "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
    )
    r_sum = api_client.get_waste_summary(outlet_id="out_bangsar_01", days=7)
    r_pub = public_client.get_public_sample_forecast()

    assert r_today.status_code == 200
    assert r_fc.status_code == 200
    assert r_sum.status_code == 200
    assert r_pub.status_code == 200
    PrepTodayResponseModel.model_validate(r_today.json())
    ForecastSeriesResponseModel.model_validate(r_fc.json())


@pytest.mark.tier2
@pytest.mark.waste
def test_t2_f14_02_decimal128_two_decimal_myr_precision(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    restore_item_state: Any,
) -> None:
    """T2-F14-02: MYR amounts (1.15 * 12 = 13.80) avoid IEEE-754 float drift."""
    restore_item_state("itm_curry_puff")
    p_res = api_client.patch_item(
        "itm_curry_puff",
        {"sellingPriceMyr": 3.35, "unitCostMyr": 1.15},
    )
    assert p_res.status_code == 200
    item = MenuItemModel.model_validate(p_res.json())
    assert item.marginCuMyr == 2.20
    assert item.wasteCostCoMyr == 1.15

    idem = f"wst_dec_{uuid.uuid4().hex[:8]}"
    w_res = api_client.create_waste_log(
        {
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": 12,
            "reason": "end_of_day_unsold",
            "idempotencyKey": idem,
        },
    )
    assert w_res.status_code == 201
    entry = WasteLogEntryModel.model_validate(w_res.json())
    try:
        assert entry.myrLoss == 13.80
    finally:
        mongo_db["waste_logs"].delete_many(
            {"chain_id": e2e_config.chain_id, "waste_log_id": entry.wasteLogId},
        )


@pytest.mark.tier2
@pytest.mark.waste
def test_t2_f14_03_unicode_and_malay_utf8_round_trip(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-F14-03: Bahasa Melayu & emoji UTF-8 notes persist and round-trip identically."""
    note_text = "Karipap Ayam — Hujan Lebat 🌧️"
    idem = f"wst_utf8_{uuid.uuid4().hex[:8]}"
    w_res = api_client.create_waste_log(
        {
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": 2,
            "reason": "other",
            "notes": note_text,
            "idempotencyKey": idem,
        },
    )
    assert w_res.status_code == 201
    created = WasteLogEntryModel.model_validate(w_res.json())
    try:
        assert created.notes == note_text
        fetched = WasteLogPageModel.model_validate(
            api_client.get_waste_logs(outlet_id="out_bangsar_01", limit=20).json(),
        )
        matched = next(e for e in fetched.items if e.wasteLogId == created.wasteLogId)
        assert matched.notes == note_text
    finally:
        mongo_db["waste_logs"].delete_many(
            {"chain_id": e2e_config.chain_id, "waste_log_id": created.wasteLogId},
        )


@pytest.mark.tier2
@pytest.mark.waste
def test_t2_f14_04_inactive_item_excluded_from_today_preserving_waste_history(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    restore_item_state: Any,
    today_myt: str,
) -> None:
    """T2-F14-04: Setting isActive=false excludes item from /v1/prep/today while retaining waste_logs."""
    restore_item_state("itm_curry_laksa")
    idem = f"wst_inact_{uuid.uuid4().hex[:8]}"
    w_res = api_client.create_waste_log(
        {
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_laksa",
            "qtyUnits": 2,
            "reason": "end_of_day_unsold",
            "idempotencyKey": idem,
        },
    )
    assert w_res.status_code == 201
    created_id = w_res.json()["wasteLogId"]
    try:
        p_res = api_client.patch_item("itm_curry_laksa", {"isActive": False})
        assert p_res.status_code == 200

        today = PrepTodayResponseModel.model_validate(
            api_client.get_prep_today("out_bangsar_01", today_myt).json(),
        )
        assert all(t.itemId != "itm_curry_laksa" for t in today.tasks)

        logs = WasteLogPageModel.model_validate(
            api_client.get_waste_logs(outlet_id="out_bangsar_01", limit=20).json(),
        )
        assert any(e.wasteLogId == created_id for e in logs.items)
    finally:
        mongo_db["waste_logs"].delete_many(
            {"chain_id": e2e_config.chain_id, "waste_log_id": created_id},
        )


@pytest.mark.tier2
@pytest.mark.slow
def test_t2_f14_05_high_concurrency_mixed_workload_zero_5xx(
    api_client: SisaApiClient,
    sup_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T2-F14-05: Concurrent /today reads + PATCH /prep/tasks + POST /waste-logs produce 0 HTTP 5xx."""
    sup_token = sup_client_a.ensure_authenticated()
    prep = PrepTodayResponseModel.model_validate(
        api_client.get_prep_today("out_bangsar_01", today_myt).json(),
    )
    target = prep.tasks[0]
    created_waste_ids: list[str] = []

    def _worker(idx: int) -> int:
        with SisaApiClient(e2e_config.api_url, access_token=sup_token) as cli:
            mod = idx % 3
            if mod == 0:
                return cli.get_prep_today("out_bangsar_01", today_myt).status_code
            if mod == 1:
                return cli.patch_prep_task(
                    target.taskId,
                    {
                        "status": "completed",
                        "actualPreppedQty": 40 + idx,
                        "idempotencyKey": f"conc_tsk_{idx}_{uuid.uuid4().hex[:6]}",
                    },
                    outlet_id="out_bangsar_01",
                    business_date=today_myt,
                ).status_code
            r = cli.create_waste_log(
                {
                    "outletId": "out_bangsar_01",
                    "itemId": "itm_curry_puff",
                    "qtyUnits": 1,
                    "reason": "other",
                    "idempotencyKey": f"conc_wst_{idx}_{uuid.uuid4().hex[:6]}",
                },
            )
            if r.status_code == 201:
                created_waste_ids.append(r.json()["wasteLogId"])
            return r.status_code

    try:
        with ThreadPoolExecutor(max_workers=12) as pool:
            statuses = list(pool.map(_worker, range(18)))
        assert all(code < 500 for code in statuses), f"Mixed workload 5xx errors: {statuses}"
    finally:
        if created_waste_ids:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": {"$in": created_waste_ids}},
            )
        sup_client_a.patch_prep_task(
            target.taskId,
            {
                "status": target.status,
                "actualPreppedQty": target.actualPreppedQty,
                "idempotencyKey": f"conc_rst_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )
