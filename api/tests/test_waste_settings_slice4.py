"""Slice 4 waste logging, savings summary, outlets, and item Newsvendor re-projection tests."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient

from app.db.redis import fc_ver_key, settings_ver_key, waste_sum_key
from app.services.forecast_helpers import encode_cursor
from tests.conftest import jwt_headers


# --- Slice 4A: Waste Logs & Dynamic Savings Summary Tests ---
async def test_waste_logs_server_myr_idempotency_and_summary(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Verify server-computed myrLoss, idempotency, cursor pagination, and cache invalidation."""
    rds = test_env["redis"]
    today_str = test_env["today_str"]
    hdrs = jwt_headers(test_env["settings"], chain_id="chn_kopi_kawan", role="hq_ops")

    # Warm waste summary cache first
    sum_before = await api_client.get(
        "/v1/waste-logs/summary?outletId=out_bangsar_01&days=7", headers=hdrs
    )
    assert sum_before.status_code == 200
    s1 = sum_before.json()
    assert s1["entryCount"] >= 0
    assert s1["estimatedSavingsMyr"] >= 0.0
    assert len(s1["byDay"]) == 7

    cached_key = waste_sum_key("chn_kopi_kawan", "out_bangsar_01", f"d7:{today_str}")
    assert await rds.get(cached_key) is not None

    # Server computes myrLoss from item wasteCostCoMyr (ignoring any client tampering)
    create_resp = await api_client.post(
        "/v1/waste-logs",
        headers=hdrs,
        json={
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": 10,
            "reason": "over_prepped",
            "notes": "Afternoon batch surplus",
            "idempotencyKey": "idem-waste-100",
        },
    )
    assert create_resp.status_code == 201
    entry = create_resp.json()
    assert entry["qtyUnits"] == 10
    assert entry["unitCostMyrSnapshot"] == 1.1
    assert entry["myrLoss"] == 11.0
    assert entry["kg"] == 0.85

    # Cache invalidated immediately on write
    assert await rds.get(cached_key) is None

    # Idempotency retry returns original record without duplicating
    retry_resp = await api_client.post(
        "/v1/waste-logs",
        headers=hdrs,
        json={
            "outletId": "out_bangsar_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": 99,
            "reason": "other",
            "idempotencyKey": "idem-waste-100",
        },
    )
    assert retry_resp.status_code == 201
    assert retry_resp.json()["wasteLogId"] == entry["wasteLogId"]

    # Summary reflects new entry & cursor pagination works
    sum_after = await api_client.get(
        "/v1/waste-logs/summary?outletId=out_bangsar_01&days=7", headers=hdrs
    )
    assert sum_after.status_code == 200
    assert sum_after.json()["entryCount"] == s1["entryCount"] + 1
    assert sum_after.json()["totalMyrLoss"] > s1["totalMyrLoss"]

    page1 = await api_client.get("/v1/waste-logs?limit=2", headers=hdrs)
    assert page1.status_code == 200
    p1 = page1.json()
    assert len(p1["items"]) == 2
    assert p1["pageInfo"]["hasMore"] is True
    page2 = await api_client.get(
        f"/v1/waste-logs?limit=2&cursor={p1['pageInfo']['nextCursor']}", headers=hdrs
    )
    assert page2.status_code == 200
    assert {w["wasteLogId"] for w in p1["items"]}.isdisjoint(
        {w["wasteLogId"] for w in page2.json()["items"]}
    )

    # Malformed lastKey cursor payloads must return 422 INVALID_CURSOR instead of 500
    bad_cursors = [
        encode_cursor({"lastKey": None}),
        encode_cursor({"lastKey": ["2026-12-01"]}),
        encode_cursor({"lastKey": "abc"}),
        encode_cursor({"lastKey": [123, "2026-12-01T00:00:00+00:00", "wst_1"]}),
        encode_cursor({"unexpected": "shape"}),
    ]
    for bad_cursor in bad_cursors:
        bad_resp = await api_client.get(f"/v1/waste-logs?cursor={bad_cursor}", headers=hdrs)
        assert bad_resp.status_code == 422
        assert bad_resp.json()["code"] == "INVALID_CURSOR"


# --- Slice 4B: Outlets & Menu Item Newsvendor Re-Projection Tests ---
async def test_outlets_and_item_patch_newsvendor_reprojection(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Verify outlet CRUD, Newsvendor ROUND_HALF_UP edge cases, and forecast re-projection."""
    rds = test_env["redis"]
    today_str = test_env["today_str"]
    hdrs = jwt_headers(test_env["settings"], chain_id="chn_kopi_kawan", role="hq_ops")

    # Create Kelantan FRI_SAT / Group A outlet
    new_outlet = await api_client.post(
        "/v1/outlets",
        headers=hdrs,
        json={
            "code": "KBR-09",
            "name": "Kota Bharu Sentral",
            "state": "Kelantan",
            "weekendPattern": "FRI_SAT",
            "schoolGroup": "A",
            "businessDayCutoffHour": 0,
        },
    )
    assert new_outlet.status_code == 201
    oid = new_outlet.json()["outletId"]
    patched_outlet = await api_client.patch(
        f"/v1/outlets/{oid}", headers=hdrs, json={"name": "KB Sentral Updated"}
    )
    assert patched_outlet.status_code == 200
    assert patched_outlet.json()["name"] == "KB Sentral Updated"

    # Baseline forecast for out_bangsar_01 x itm_curry_puff
    fc_before = (
        await api_client.get(
            f"/v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff&startDate={today_str}&days=1",
            headers=hdrs,
        )
    ).json()
    prep_before = sum(pt["recommendedPrepQty"] for pt in fc_before["points"])

    fc_ver_before = await rds.get(fc_ver_key("chn_kopi_kawan", today_str))
    s_ver_before = int(await rds.get(settings_ver_key("chn_kopi_kawan")) or "0")

    # Raise selling price and set batch_size=12 -> higher CR and larger batch-rounded prep
    item_patch = await api_client.patch(
        "/v1/items/itm_curry_puff",
        headers=hdrs,
        json={"sellingPriceMyr": 8.0, "batchSize": 12},
    )
    assert item_patch.status_code == 200
    patched_item = item_patch.json()
    assert patched_item["marginCuMyr"] == 6.9
    assert patched_item["wasteCostCoMyr"] == 1.1
    assert patched_item["criticalRatio"] == 0.8625

    s_ver_after = int(await rds.get(settings_ver_key("chn_kopi_kawan")) or "0")
    fc_ver_after = await rds.get(fc_ver_key("chn_kopi_kawan", today_str))
    assert s_ver_after == s_ver_before + 1
    assert fc_ver_after != fc_ver_before

    fc_after = (
        await api_client.get(
            f"/v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff&startDate={today_str}&days=1",
            headers=hdrs,
        )
    ).json()
    assert fc_after["criticalRatio"] == 0.8625
    prep_after = sum(pt["recommendedPrepQty"] for pt in fc_after["points"])
    assert prep_after != prep_before

    # Negative-margin guard (Cu <= 0 -> CR = 0.5) & Co floor (>= 0.01)
    neg_patch = await api_client.patch(
        "/v1/items/itm_curry_puff",
        headers=hdrs,
        json={"sellingPriceMyr": 0.5, "unitCostMyr": 1.0, "salvageValueMyr": 2.0},
    )
    assert neg_patch.status_code == 200
    assert neg_patch.json()["wasteCostCoMyr"] == 0.01
    assert neg_patch.json()["criticalRatio"] == 0.5

    # Malformed lastKey cursor payloads on /v1/items must return 422 INVALID_CURSOR
    bad_cursors = [
        encode_cursor({"lastKey": None}),
        encode_cursor({"lastKey": ["PST-KRP-01"]}),
        encode_cursor({"lastKey": "abc"}),
        encode_cursor({"lastKey": [123, "itm_curry_puff"]}),
        encode_cursor({"unexpected": "shape"}),
    ]
    for bad_cursor in bad_cursors:
        bad_resp = await api_client.get(f"/v1/items?cursor={bad_cursor}", headers=hdrs)
        assert bad_resp.status_code == 422
        assert bad_resp.json()["code"] == "INVALID_CURSOR"
