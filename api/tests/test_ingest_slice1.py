"""Slice 1 CSV onboarding and multi-vendor POS webhook integration tests."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from httpx import AsyncClient

from app.core.time import today_myt_date
from tests.conftest import jwt_headers, post_signed_webhook


# --- Slice 1A: CSV Onboarding & Delta Reconciliation Tests ---
async def test_csv_ingest_valid_and_naive_myt_and_dedup(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Ingest valid CSV with naive timestamps & aliases, then verify exact & delta dedup."""
    db = test_env["db"]
    hdrs = jwt_headers(test_env["settings"], chain_id="chn_kopi_kawan", role="hq_ops")
    # Use dates older than conftest seed_bundle's 40-day sales window so baseline sales start empty.
    d0 = (today_myt_date() - timedelta(days=50)).isoformat()
    d_slash = (today_myt_date() - timedelta(days=48)).strftime("%d/%m/%Y")
    d1 = (today_myt_date() - timedelta(days=47)).isoformat()

    csv_body = "\n".join(
        [
            "timestamp,outlet,sku,units_sold,price",
            f"{d0} 08:15,BGS-01,Karipap Ayam,6,RM 3.50",
            f"{d0} 08:15,BGS-01,Karipap Ayam,6,RM 3.50",  # exact intra-file duplicate
            f"{d_slash} 09:00,BGS-01,PST-KRP-01,4,3.50",
            f"{d1} 10:00,BGS-01,UNKNOWN-SKU-99,2,5.00",
        ]
    )

    resp = await api_client.post(
        "/v1/ingest/csv",
        headers=hdrs,
        files={"file": ("sales.csv", csv_body.encode("utf-8"), "text/csv")},
        data={"posProvider": "storehub"},
    )
    assert resp.status_code == 200
    report = resp.json()
    assert report["totalRows"] == 4
    assert report["validRows"] == 4
    assert report["invalidRows"] == 0
    assert report["duplicateRows"] == 1
    assert report["timezoneAssumed"] == "naive_tz_assumed_myt"
    assert report["unmappedSkus"] == ["UNKNOWN-SKU-99"]
    assert report["isReadyToComplete"] is True

    # Verify sales docs written to MongoDB time-series (excluding duplicate & unmapped SKU)
    d0_sales = (
        await db["sales"]
        .find(
            {
                "meta.chain_id": "chn_kopi_kawan",
                "meta.outlet_id": "out_bangsar_01",
                "business_date": d0,
            }
        )
        .to_list(length=50)
    )
    assert any(s["units_sold"] == 6 and s["event_type"] == "sale" for s in d0_sales)

    # Exact re-upload is deduplicated cleanly via ingestion_dedup csv_batch
    re_resp = await api_client.post(
        "/v1/ingest/csv",
        headers=hdrs,
        files={"file": ("sales.csv", csv_body.encode("utf-8"), "text/csv")},
    )
    assert re_resp.status_code == 200
    re_report = re_resp.json()
    assert re_report["duplicateRows"] == 4
    assert any("Identical CSV batch" in w for w in re_report["warnings"])

    # Modified overlapping CSV adjusts only changed hour via csv_adjustment delta
    csv_modified = "\n".join(
        [
            "timestamp,outlet,sku,units_sold,price",
            f"{d0} 08:15,BGS-01,Karipap Ayam,10,RM 3.50",
            f"{d_slash} 09:00,BGS-01,PST-KRP-01,4,3.50",
        ]
    )
    mod_resp = await api_client.post(
        "/v1/ingest/csv",
        headers=hdrs,
        files={"file": ("sales_adj.csv", csv_modified.encode("utf-8"), "text/csv")},
    )
    assert mod_resp.status_code == 200
    assert mod_resp.json()["duplicateRows"] == 1  # unchanged d_slash 09:00 skipped

    d0_after = (
        await db["sales"]
        .find(
            {
                "meta.chain_id": "chn_kopi_kawan",
                "meta.outlet_id": "out_bangsar_01",
                "meta.item_id": "itm_curry_puff",
                "business_date": d0,
                "hour_myt": 8,
            }
        )
        .to_list(length=20)
    )
    assert sum(int(doc["units_sold"]) for doc in d0_after) == 10
    assert any(doc["event_type"] == "csv_adjustment" and doc["units_sold"] == 4 for doc in d0_after)


async def test_csv_ingest_invalid_and_24h_cutoff_shift(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Reject bad mappings without DB writes, and verify 04:00 business_day cutoff on 24h outlet."""
    db = test_env["db"]
    bad_csv = "timestamp,outlet,sku,units_sold,price\nbad_date,BGS-01,PST-KRP-01,-1,RM xx\n"
    bad_resp = await api_client.post(
        "/v1/ingest/csv",
        headers=jwt_headers(test_env["settings"], chain_id="chn_kopi_kawan", role="hq_ops"),
        files={"file": ("bad.csv", bad_csv.encode("utf-8"), "text/csv")},
        data={"columnMapping": json.dumps({"timestamp": "timestamp", "outlet": "outlet"})},
    )
    assert bad_resp.status_code == 200
    assert bad_resp.json()["isReadyToComplete"] is False
    assert bad_resp.json()["errors"]

    # 24h Mamak outlet has cutoff_hour=4: 01:30 MYT belongs to previous business_date
    mamak_d = (today_myt_date() + timedelta(days=2)).isoformat()
    expected_bdate = (today_myt_date() + timedelta(days=1)).isoformat()
    mamak_csv = "\n".join(
        [
            "timestamp,outlet,sku,units_sold,price",
            f"{mamak_d}T01:30:00+08:00,out_mamak_kl_01,itm_teh_o_ais_limau,5,RM 2.80",
        ]
    )
    mamak_resp = await api_client.post(
        "/v1/ingest/csv",
        headers=jwt_headers(test_env["settings"], chain_id="chn_mamak_maju", role="hq_ops"),
        files={"file": ("mamak.csv", mamak_csv.encode("utf-8"), "text/csv")},
    )
    assert mamak_resp.status_code == 200
    assert mamak_resp.json()["timezoneAssumed"] == "Asia/Kuala_Lumpur"

    docs = (
        await db["sales"]
        .find(
            {
                "meta.chain_id": "chn_mamak_maju",
                "meta.outlet_id": "out_mamak_kl_01",
                "meta.item_id": "itm_teh_o_ais_limau",
                "business_date": expected_bdate,
                "hour_myt": 1,
            }
        )
        .to_list(length=10)
    )
    assert len(docs) == 1
    assert docs[0]["units_sold"] == 5


# --- Slice 1B: POS Webhook Vendor Adapters, Dedup, Voids & Batch Cap ---
async def test_pos_webhook_all_vendors_dedup_void_and_batch_limit(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Verify StoreHub, FeedMe, Qashier, Loyverse adapters, voids, dedup, and 500-event cap."""
    db = test_env["db"]
    t_str = f"{test_env['today_str']}T10:15:00+08:00"

    # 1. StoreHub sale + void
    sh_payload = {
        "provider": "storehub",
        "events": [
            {
                "storeId": "BGS-01",
                "sku": "PST-KRP-01",
                "quantity": 3,
                "unitPrice": 3.5,
                "transactionTime": t_str,
                "receiptNumber": "SH-1001",
                "lineId": "1",
            },
            {
                "storeId": "BGS-01",
                "sku": "PST-KRP-01",
                "quantity": 1,
                "unitPrice": 3.5,
                "transactionTime": t_str,
                "receiptNumber": "SH-1002",
                "lineId": "1",
                "status": "VOID",
                "refReceiptNumber": "SH-1001",
            },
        ],
    }
    r1 = await post_signed_webhook(api_client, sh_payload, chain_id="chn_kopi_kawan")
    assert r1.status_code == 200
    assert r1.json() == {
        "acceptedCount": 2,
        "deduplicatedCount": 0,
        "rejectedCount": 0,
        "errors": [],
    }

    # Replay exact StoreHub payload -> 100% deduplicated
    r1_dup = await post_signed_webhook(api_client, sh_payload, chain_id="chn_kopi_kawan")
    assert r1_dup.status_code == 200
    assert r1_dup.json()["deduplicatedCount"] == 2
    assert r1_dup.json()["acceptedCount"] == 0

    void_doc = await db["sales"].find_one(
        {"meta.chain_id": "chn_kopi_kawan", "pos_tx_id": "SH-1002"}
    )
    assert void_doc is not None
    assert void_doc["event_type"] == "void"
    assert void_doc["units_sold"] == -1
    assert void_doc["ref_pos_tx_id"] == "SH-1001"

    # 2. FeedMe, Qashier, Loyverse via path /v1/ingest/pos-webhook/{chainId}
    for provider, event in (
        (
            "feedme",
            {
                "branchCode": "BGS-01",
                "itemCode": "Karipap Ayam",
                "qty": 2,
                "unitPrice": 3.5,
                "orderTime": t_str,
                "orderId": "FM-2001",
                "seq": "1",
            },
        ),
        (
            "qashier",
            {
                "outletCode": "BGS-01",
                "sku": "PST-KRP-01",
                "quantity": 4,
                "unitPrice": 3.5,
                "soldAt": t_str,
                "transactionId": "QS-3001",
                "lineNo": "1",
            },
        ),
        (
            "loyverse",
            {
                "store_id": "BGS-01",
                "sku": "PST-KRP-01",
                "quantity": 2,
                "price": 3.5,
                "created_at": t_str,
                "receipt_number": "LV-4001",
                "line_item_id": "1",
            },
        ),
    ):
        resp = await post_signed_webhook(
            api_client,
            {"provider": provider, "events": [event]},
            chain_id="chn_kopi_kawan",
            path="/v1/ingest/pos-webhook/chn_kopi_kawan",
        )
        assert resp.status_code == 200
        assert resp.json()["acceptedCount"] == 1

    # 3. Batch size > 500 rejected with 422
    too_many = await post_signed_webhook(
        api_client,
        {"provider": "storehub", "events": [{}] * 501},
        chain_id="chn_kopi_kawan",
    )
    assert too_many.status_code == 422
    assert too_many.json()["code"] == "BATCH_TOO_LARGE"


async def test_csv_overlap_reconciles_intra_hour_pos_webhook_in_final_hour(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Reconcile an intra-hour POS webhook sale (HH:30:00) inside the final CSV hour."""
    db = test_env["db"]
    hdrs = jwt_headers(test_env["settings"], chain_id="chn_kopi_kawan", role="hq_ops")
    d_pos = (today_myt_date() + timedelta(days=10)).isoformat()

    # POS webhook sale at 14:30 MYT (intra-hour in final CSV hour 14:00)
    wh_resp = await post_signed_webhook(
        api_client,
        {
            "provider": "storehub",
            "events": [
                {
                    "storeId": "BGS-01",
                    "sku": "PST-KRP-01",
                    "quantity": 5,
                    "unitPrice": 3.5,
                    "transactionTime": f"{d_pos}T14:30:00+08:00",
                    "receiptNumber": "SH-INTRA-1430",
                    "lineId": "1",
                }
            ],
        },
        chain_id="chn_kopi_kawan",
    )
    assert wh_resp.status_code == 200
    assert wh_resp.json()["acceptedCount"] == 1

    # Upload CSV whose final hour truncates to 14:00 MYT (reporting 8 total units for hour 14)
    csv_body = "\n".join(
        [
            "timestamp,outlet,sku,units_sold,price",
            f"{d_pos} 13:00,BGS-01,PST-KRP-01,2,3.50",
            f"{d_pos} 14:15,BGS-01,PST-KRP-01,8,3.50",
        ]
    )
    csv_resp = await api_client.post(
        "/v1/ingest/csv",
        headers=hdrs,
        files={"file": ("reconcile_intra.csv", csv_body.encode("utf-8"), "text/csv")},
    )
    assert csv_resp.status_code == 200
    assert csv_resp.json()["isReadyToComplete"] is True

    h14_docs = (
        await db["sales"]
        .find(
            {
                "meta.chain_id": "chn_kopi_kawan",
                "meta.outlet_id": "out_bangsar_01",
                "meta.item_id": "itm_curry_puff",
                "business_date": d_pos,
                "hour_myt": 14,
            }
        )
        .to_list(length=20)
    )
    assert sum(int(doc["units_sold"]) for doc in h14_docs) == 8
    assert any(doc["event_type"] == "csv_adjustment" and doc["units_sold"] == 3 for doc in h14_docs)
