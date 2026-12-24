# Tier 1 E2E Tests: Multi-Tenant Caller Context (#6) and CSV/POS Ingestion (#7).

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import redis
from pymongo.database import Database

from conftest import E2EConfig
from helpers.csv_factory import (
    build_90_day_sales_csv,
    build_malformed_csv,
    build_reordered_alias_csv,
)
from helpers.http_client import SisaApiClient
from helpers.schemas import (
    DataQualityReportModel,
    ErrorEnvelopeModel,
    MenuItemPageModel,
    OutletModel,
    PosWebhookResponseModel,
    WasteLogEntryModel,
    WasteLogPageModel,
    assert_no_snake_case_keys,
)

MYT = ZoneInfo("Asia/Kuala_Lumpur")


def _seed_ephemeral_chain_catalog(
    mongo_db: Database[dict[str, Any]],
    source_chain_id: str,
    target_chain_id: str,
) -> None:
    """Seed an isolated ephemeral chain with Bangsar-like outlet & items for ingestion tests."""
    now_utc = datetime.now(UTC)
    mongo_db["outlets"].insert_one(
        {
            "outlet_id": "out_e2e_01",
            "chain_id": target_chain_id,
            "code": "BGS-01",
            "name": "E2E Ephemeral Outlet",
            "state": "WPKL",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 0,
            "halal_status": "halal_certified",
            "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
            "location": {"lat": 3.1304, "lon": 101.6712, "weather_grid_id": "my_kl_03"},
            "stations": ["Pastry Counter", "Kopi Bar"],
            "pos_provider": "storehub",
            "is_active": True,
            "created_at": now_utc,
            "updated_at": now_utc,
        },
    )
    source_items = list(mongo_db["items"].find({"chain_id": source_chain_id}))
    cloned_items = []
    for doc in source_items:
        copy_doc = {k: v for k, v in doc.items() if k != "_id"}
        copy_doc["chain_id"] = target_chain_id
        cloned_items.append(copy_doc)
    if cloned_items:
        mongo_db["items"].insert_many(cloned_items)


# =============================================================================
# Feature #6: Multi-Tenant Caller Context (chain_id Scoping)
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.tenancy
def test_t1_f06_01_missing_caller_context_rejected_401(
    public_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F06-01: Protected /v1/* route without caller JWT context returns 401 error envelope."""
    res = public_client.get_prep_today("out_bangsar_01", today_myt)
    assert res.status_code == 401
    err = ErrorEnvelopeModel.model_validate(res.json())
    assert err.code in (
        "MISSING_CALLER_CONTEXT",
        "UNAUTHORIZED",
        "MISSING_AUTH",
        "MISSING_BEARER_TOKEN",
    )


@pytest.mark.tier1
@pytest.mark.tenancy
def test_t1_f06_02_header_vs_bearer_demo_token_parity(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T1-F06-02: Authenticated JWT roles see identical 5 outlets while legacy bypasses return 401."""
    hq_res = api_client.get_outlets()
    ds_res = ds_client_a.get_outlets()
    assert hq_res.status_code == 200 and ds_res.status_code == 200

    hq_ids = sorted(o["outletId"] for o in hq_res.json())
    ds_ids = sorted(o["outletId"] for o in ds_res.json())
    assert hq_ids == ds_ids and len(hq_ids) == 5

    # Verify legacy Phase 4 X-Sisa-* headers and Bearer sisa-demo:* are both rejected (401).
    legacy_hdr_res = public_client.request(
        "GET",
        "/v1/outlets",
        chain_id=e2e_config.chain_id,
        role="hq_ops",
        user_id="usr_hq_mei",
        legacy_headers=True,
        use_bearer=False,
    )
    assert legacy_hdr_res.status_code == 401
    ErrorEnvelopeModel.model_validate(legacy_hdr_res.json())

    legacy_demo_res = public_client.request(
        "GET",
        "/v1/outlets",
        chain_id=e2e_config.chain_id,
        role="hq_ops",
        user_id="usr_hq_mei",
        legacy_headers=True,
        use_bearer=True,
    )
    assert legacy_demo_res.status_code == 401
    ErrorEnvelopeModel.model_validate(legacy_demo_res.json())


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.tenancy
def test_t1_f06_03_cross_chain_isolation_forecasts_and_prep(
    api_client_b: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F06-03: Chain B cannot read Chain A's out_bangsar_01 prep or forecast data."""
    prep_res = api_client_b.get_prep_today("out_bangsar_01", today_myt)
    assert prep_res.status_code in (403, 404) or len(prep_res.json().get("tasks", [])) == 0

    fc_res = api_client_b.get_forecasts(
        "out_bangsar_01",
        "itm_curry_puff",
        start_date=today_myt,
        days=1,
    )
    assert fc_res.status_code in (403, 404) or len(fc_res.json().get("points", [])) == 0


@pytest.mark.tier1
@pytest.mark.tenancy
def test_t1_f06_04_cross_chain_isolation_waste_logs(
    api_client: SisaApiClient,
    api_client_b: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-F06-04: Waste log written under Chain B never appears in Chain A ledger or summary."""
    b_outlets = [OutletModel.model_validate(o) for o in api_client_b.get_outlets().json()]
    b_items = MenuItemPageModel.model_validate(api_client_b.get_items(limit=20).json()).items
    assert len(b_outlets) >= 1 and len(b_items) >= 1

    idem_key = f"iso_wst_{uuid.uuid4().hex[:10]}"
    w_res = api_client_b.create_waste_log(
        {
            "outletId": b_outlets[0].outletId,
            "itemId": b_items[0].itemId,
            "qtyUnits": 3,
            "reason": "other",
            "idempotencyKey": idem_key,
        },
    )
    assert w_res.status_code == 201, w_res.response.text
    created = WasteLogEntryModel.model_validate(w_res.json())

    try:
        a_logs = WasteLogPageModel.model_validate(api_client.get_waste_logs(limit=200).json())
        assert all(entry.wasteLogId != created.wasteLogId for entry in a_logs.items)
    finally:
        mongo_db["waste_logs"].delete_many(
            {"chain_id": e2e_config.chain_b_id, "waste_log_id": created.wasteLogId},
        )


@pytest.mark.tier1
@pytest.mark.tenancy
def test_t1_f06_05_cross_chain_isolation_sales_and_redis_keys(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
    today_myt_date: Any,
) -> None:
    """T1-F06-05: Ingestion and caching under ephemeral chain leave Chain A sales/Redis isolated."""
    ephem_chain = ephemeral_chain_factory("iso_sales")
    _seed_ephemeral_chain_catalog(mongo_db, e2e_config.chain_id, ephem_chain)
    before_a_count = mongo_db["sales"].count_documents({"meta.chain_id": e2e_config.chain_id})

    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=3, outlet_code="BGS-01")
    ephem_client = api_client.with_context(chain_id=ephem_chain, role="hq_ops")
    ing_res = ephem_client.ingest_csv(csv_text, filename="ephem_iso.csv")
    assert ing_res.status_code in (200, 201), ing_res.response.text

    # Trigger prep read on ephemeral chain (or check Redis key prefixing).
    ephem_client.get_prep_today("out_e2e_01", today_myt)
    after_a_count = mongo_db["sales"].count_documents({"meta.chain_id": e2e_config.chain_id})
    assert after_a_count == before_a_count

    ephem_sales_count = mongo_db["sales"].count_documents({"meta.chain_id": ephem_chain})
    assert ephem_sales_count > 0

    # Ensure no Redis key under ephem_chain collides with chn_kopi_kawan.
    a_keys = list(redis_client.scan_iter(match=f"sisa:v1:*:{e2e_config.chain_id}:*"))
    assert all(ephem_chain not in k for k in a_keys)


# =============================================================================
# Feature #7: CSV Onboarding & POS Webhook Ingestion (Slice 1)
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.ingestion
def test_t1_f07_01_valid_90_day_csv_upload_and_quality_report(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T1-F07-01: Valid 90-day CSV returns complete DataQualityReport with isReadyToComplete=True."""
    chain_id = ephemeral_chain_factory("csv90")
    _seed_ephemeral_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=90, outlet_code="BGS-01")
    res = scoped.ingest_csv(csv_text, filename="kopi_90d.csv")
    assert res.status_code in (200, 201), res.response.text
    payload = res.json()
    assert_no_snake_case_keys(payload)
    report = DataQualityReportModel.model_validate(payload)

    assert report.totalRows == 90 * 3
    assert report.validRows == report.totalRows
    assert report.invalidRows == 0
    assert report.duplicateRows == 0
    assert report.dateSpanDays == 90
    assert report.timezoneAssumed == "Asia/Kuala_Lumpur"
    assert report.isReadyToComplete is True


@pytest.mark.tier1
@pytest.mark.ingestion
def test_t1_f07_02_custom_column_mapping_and_pos_alias_resolution(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T1-F07-02: Custom columnMapping + POS alias ('Karipap Ayam') maps cleanly to itm_curry_puff."""
    chain_id = ephemeral_chain_factory("alias")
    _seed_ephemeral_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    csv_text, col_map = build_reordered_alias_csv(
        end_date=today_myt_date,
        days=3,
        outlet_code="BGS-01",
        alias_sku="Karipap Ayam",
    )
    res = scoped.ingest_csv(csv_text, filename="reordered_alias.csv", column_mapping=col_map)
    assert res.status_code in (200, 201), res.response.text
    report = DataQualityReportModel.model_validate(res.json())
    assert report.unmappedSkus == []
    assert report.validRows == 9

    doc = mongo_db["sales"].find_one({"meta.chain_id": chain_id})
    assert doc is not None
    assert doc["meta"]["item_id"] == "itm_curry_puff"


@pytest.mark.tier1
@pytest.mark.ingestion
def test_t1_f07_03_mixed_invalid_rows_diagnostics(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T1-F07-03: Malformed CSV reports exact counts per badDates/badQuantities/badPrices/missingRequiredValues."""
    chain_id = ephemeral_chain_factory("badrows")
    _seed_ephemeral_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    csv_text = build_malformed_csv(valid_date=today_myt_date)
    res = scoped.ingest_csv(csv_text, filename="malformed.csv")
    assert res.status_code in (200, 201), res.response.text
    report = DataQualityReportModel.model_validate(res.json())

    assert report.totalRows == 5
    assert report.validRows == 1
    assert report.invalidRows == 4
    assert report.invalidReasons is not None
    assert report.invalidReasons.badDates == 1
    assert report.invalidReasons.badQuantities == 1
    assert report.invalidReasons.badPrices == 1
    assert report.invalidReasons.missingRequiredValues == 1


@pytest.mark.tier1
@pytest.mark.ingestion
def test_t1_f07_04_pos_webhook_vendors_ingestion(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T1-F07-04: POS webhook endpoints ingest multi-line sales batches into sales collection."""
    chain_id = ephemeral_chain_factory("webhook")
    _seed_ephemeral_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    ts_iso = datetime(
        today_myt_date.year,
        today_myt_date.month,
        today_myt_date.day,
        9,
        15,
        tzinfo=MYT,
    ).isoformat()

    payload = {
        "provider": "storehub",
        "outletId": "out_e2e_01",
        "events": [
            {
                "posTxId": f"sh_tx_{uuid.uuid4().hex[:8]}",
                "lineSeq": 1,
                "outletId": "out_e2e_01",
                "sku": "PST-KRP-01",
                "timestamp": ts_iso,
                "unitsSold": 6,
                "unitPriceMyr": 3.50,
                "eventType": "sale",
            },
            {
                "posTxId": f"sh_tx_{uuid.uuid4().hex[:8]}",
                "lineSeq": 1,
                "outletId": "out_e2e_01",
                "sku": "Karipap Ayam",
                "timestamp": ts_iso,
                "unitsSold": 4,
                "unitPriceMyr": 3.50,
                "eventType": "sale",
            },
            {
                "posTxId": f"sh_tx_{uuid.uuid4().hex[:8]}",
                "lineSeq": 1,
                "outletId": "out_e2e_01",
                "sku": "KPI-KPO-01",
                "timestamp": ts_iso,
                "unitsSold": 8,
                "unitPriceMyr": 3.40,
                "eventType": "sale",
            },
        ],
    }

    res = scoped.ingest_pos_webhook(payload, chain_path_id=chain_id)
    assert res.status_code in (200, 201, 202), res.response.text
    wh = PosWebhookResponseModel.model_validate(res.json())
    assert wh.acceptedCount == 3
    assert wh.deduplicatedCount == 0
    assert wh.rejectedCount == 0

    assert mongo_db["sales"].count_documents({"meta.chain_id": chain_id}) == 3


@pytest.mark.tier1
@pytest.mark.ingestion
def test_t1_f07_05_ingestion_dedup_and_csv_ranges_persistence(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T1-F07-05: CSV and POS ingestion persist committed keys in ingestion_dedup & ingestion_csv_ranges."""
    chain_id = ephemeral_chain_factory("dedup_meta")
    _seed_ephemeral_chain_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")

    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=5, outlet_code="BGS-01")
    csv_sha = hashlib.sha256(csv_text.encode("utf-8")).hexdigest()
    csv_res = scoped.ingest_csv(csv_text, filename="dedup_5d.csv")
    assert csv_res.status_code in (200, 201), csv_res.response.text

    dedup_doc = mongo_db["ingestion_dedup"].find_one(
        {"chain_id": chain_id, "key": {"$regex": csv_sha}},
    )
    assert dedup_doc is not None
    assert dedup_doc.get("status") == "committed"

    range_doc = mongo_db["ingestion_csv_ranges"].find_one({"chain_id": chain_id})
    assert range_doc is not None

    tx_id = f"fm_tx_{uuid.uuid4().hex[:8]}"
    wh_res = scoped.ingest_pos_webhook(
        {
            "provider": "feedme",
            "outletId": "out_e2e_01",
            "events": [
                {
                    "posTxId": tx_id,
                    "lineSeq": 1,
                    "outletId": "out_e2e_01",
                    "sku": "PST-KRP-01",
                    "timestamp": datetime(
                        today_myt_date.year,
                        today_myt_date.month,
                        today_myt_date.day,
                        10,
                        0,
                        tzinfo=MYT,
                    ).isoformat(),
                    "unitsSold": 5,
                    "unitPriceMyr": 3.50,
                    "eventType": "sale",
                },
            ],
        },
    )
    assert wh_res.status_code in (200, 201, 202), wh_res.response.text
    wh_dedup = mongo_db["ingestion_dedup"].find_one(
        {"chain_id": chain_id, "key": {"$regex": tx_id}},
    )
    assert wh_dedup is not None
    assert wh_dedup.get("status") == "committed"
