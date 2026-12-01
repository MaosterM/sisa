"""Multi-tenant caller context and strict chain_id isolation integration tests."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from tests.conftest import chain_headers


# --- Caller Context Authentication & Validation Tests ---
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/prep/today?outletId=out_bangsar_01"),
        ("PATCH", "/v1/prep/tasks/tsk_out_bangsar_01_itm_curry_puff_06"),
        ("GET", "/v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff"),
        ("GET", "/v1/forecasts/grid"),
        ("POST", "/v1/ingest/pos-webhook"),
        ("GET", "/v1/models"),
        ("POST", "/v1/waste-logs"),
        ("GET", "/v1/waste-logs"),
        ("GET", "/v1/waste-logs/summary"),
        ("GET", "/v1/outlets"),
        ("GET", "/v1/items"),
    ],
)
async def test_protected_routes_require_caller_chain_context(
    api_client: AsyncClient, method: str, path: str
) -> None:
    """Protected /v1 routes must return 401 MISSING_CALLER_CONTEXT when headers are omitted."""
    resp = await api_client.request(method, path)
    assert resp.status_code == 401
    body = resp.json()
    assert body["code"] == "MISSING_CALLER_CONTEXT"
    assert "chain context" in body["detail"].lower()


async def test_bearer_token_and_prototype_pollution_guard(api_client: AsyncClient) -> None:
    """Support sisa-demo bearer tokens and reject prototype-pollution or conflicting IDs."""
    ok_resp = await api_client.get(
        "/v1/outlets",
        headers={"Authorization": "Bearer sisa-demo:chn_mamak_maju:supervisor:usr_sup_01"},
    )
    assert ok_resp.status_code == 200
    assert all(o["chainId"] == "chn_mamak_maju" for o in ok_resp.json())

    for bad_id in ("__proto__", "constructor", "prototype"):
        bad_resp = await api_client.get("/v1/outlets", headers={"X-Sisa-Chain-Id": bad_id})
        assert bad_resp.status_code == 400
        assert bad_resp.json()["code"] == "INVALID_IDENTIFIER"

    conflict_resp = await api_client.get(
        "/v1/outlets",
        headers={
            "X-Sisa-Chain-Id": "chn_kopi_kawan",
            "Authorization": "Bearer sisa-demo:chn_mamak_maju:hq_ops",
        },
    )
    assert conflict_resp.status_code == 401
    assert conflict_resp.json()["code"] == "INVALID_CALLER_CONTEXT"


# --- Cross-Chain Read/Write Isolation Tests ---
async def test_cross_chain_read_and_write_isolation(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Chain A (chn_kopi_kawan) cannot read or mutate Chain B (chn_mamak_maju) data."""
    kopi_hdrs = chain_headers("chn_kopi_kawan")
    mamak_hdrs = chain_headers("chn_mamak_maju")

    # 1. Outlets & Items isolation
    kopi_outlets = (await api_client.get("/v1/outlets", headers=kopi_hdrs)).json()
    mamak_outlets = (await api_client.get("/v1/outlets", headers=mamak_hdrs)).json()
    assert kopi_outlets and mamak_outlets
    assert {o["chainId"] for o in kopi_outlets} == {"chn_kopi_kawan"}
    assert {o["chainId"] for o in mamak_outlets} == {"chn_mamak_maju"}

    mamak_oid = mamak_outlets[0]["outletId"]
    kopi_items = (await api_client.get("/v1/items", headers=kopi_hdrs)).json()["items"]
    mamak_items = (await api_client.get("/v1/items", headers=mamak_hdrs)).json()["items"]
    mamak_iid = mamak_items[0]["itemId"]
    assert all(it["chainId"] == "chn_kopi_kawan" for it in kopi_items)

    # Cross-tenant PATCH on outlet & item returns 404
    assert (
        await api_client.patch(f"/v1/outlets/{mamak_oid}", headers=kopi_hdrs, json={"name": "Hack"})
    ).status_code == 404
    assert (
        await api_client.patch(f"/v1/items/{mamak_iid}", headers=kopi_hdrs, json={"name": "Hack"})
    ).status_code == 404

    # 2. Prep & Forecasts isolation
    assert (
        await api_client.get(f"/v1/prep/today?outletId={mamak_oid}", headers=kopi_hdrs)
    ).status_code == 404
    assert (
        await api_client.patch(
            f"/v1/prep/tasks/tsk_{mamak_oid}_{mamak_iid}_06",
            headers=kopi_hdrs,
            json={"status": "completed", "actualPreppedQty": 5},
        )
    ).status_code == 404
    assert (
        await api_client.get(
            f"/v1/forecasts?outletId={mamak_oid}&itemId={mamak_iid}",
            headers=kopi_hdrs,
        )
    ).status_code == 404

    grid_rows = (await api_client.get("/v1/forecasts/grid?limit=200", headers=kopi_hdrs)).json()[
        "items"
    ]
    assert grid_rows
    assert all(not row["outletId"].startswith("out_mamak") for row in grid_rows)

    # 3. Waste Logs isolation
    create_mamak_waste = await api_client.post(
        "/v1/waste-logs",
        headers=mamak_hdrs,
        json={
            "outletId": mamak_oid,
            "itemId": mamak_iid,
            "qtyUnits": 7,
            "reason": "over_prepped",
            "notes": "Mamak secret waste",
        },
    )
    assert create_mamak_waste.status_code == 201

    assert (
        await api_client.post(
            "/v1/waste-logs",
            headers=kopi_hdrs,
            json={"outletId": mamak_oid, "itemId": mamak_iid, "qtyUnits": 3, "reason": "other"},
        )
    ).status_code == 404

    kopi_waste = (await api_client.get("/v1/waste-logs", headers=kopi_hdrs)).json()["items"]
    assert all(
        w["outletId"] != mamak_oid and w.get("notes") != "Mamak secret waste" for w in kopi_waste
    )
    assert (
        await api_client.get(f"/v1/waste-logs/summary?outletId={mamak_oid}", headers=kopi_hdrs)
    ).status_code == 404

    # 4. Ingestion dedup isolation (identical webhook receipt accepted independently per chain)
    # Create shared outlet/SKU codes in both chains to verify ingestion_dedup key isolation
    await api_client.post(
        "/v1/outlets",
        headers=kopi_hdrs,
        json={
            "outletId": "out_shared_code",
            "code": "SHR-01",
            "name": "Kopi Shared",
            "state": "Selangor",
        },
    )
    await api_client.post(
        "/v1/outlets",
        headers=mamak_hdrs,
        json={
            "outletId": "out_shared_code",
            "code": "SHR-01",
            "name": "Mamak Shared",
            "state": "Selangor",
        },
    )
    await api_client.post(
        "/v1/items",
        headers=kopi_hdrs,
        json={
            "itemId": "itm_shared",
            "skuCode": "SHR-SKU",
            "name": "Shared Item",
            "unitCostMyr": 1.0,
            "sellingPriceMyr": 3.0,
        },
    )
    await api_client.post(
        "/v1/items",
        headers=mamak_hdrs,
        json={
            "itemId": "itm_shared",
            "skuCode": "SHR-SKU",
            "name": "Shared Item",
            "unitCostMyr": 1.0,
            "sellingPriceMyr": 3.0,
        },
    )

    webhook_body = {
        "provider": "storehub",
        "events": [
            {
                "storeId": "SHR-01",
                "sku": "SHR-SKU",
                "quantity": 4,
                "unitPrice": 3.0,
                "transactionTime": f"{test_env['today_str']}T09:15:00+08:00",
                "receiptNumber": "RCP-SHARED-100",
                "lineId": "1",
            }
        ],
    }
    res_kopi = await api_client.post("/v1/ingest/pos-webhook", headers=kopi_hdrs, json=webhook_body)
    res_mamak = await api_client.post(
        "/v1/ingest/pos-webhook", headers=mamak_hdrs, json=webhook_body
    )
    assert res_kopi.status_code == 200 and res_kopi.json()["acceptedCount"] == 1
    assert res_mamak.status_code == 200 and res_mamak.json()["acceptedCount"] == 1

    # 5. Model promotion isolation: promoting a passing challenger in Chain A clones to Chain A only
    db = test_env["db"]
    await db["model_versions"].update_one(
        {"chain_id": "__global__", "model_version_id": "lgbm_q_v2.5.0"},
        {
            "$set": {
                "wape": 0.12,
                "bias": 0.005,
                "pinball_loss": 0.25,
                "metrics_detail": {
                    "pinball_p10": 0.15,
                    "pinball_p50": 0.30,
                    "pinball_p90": 0.18,
                    "coverage_80": 0.80,
                },
                "status": "challenger",
            }
        },
    )
    await db["model_versions"].update_many(
        {"chain_id": "__global__", "model_version_id": {"$ne": "lgbm_q_v2.5.0"}},
        {"$set": {"status": "archived"}},
    )
    await db["model_versions"].update_one(
        {"chain_id": "__global__", "model_version_id": "seasonal_naive_v1.0.0"},
        {"$set": {"status": "champion", "wape": 0.24, "pinball_loss": 0.50}},
    )

    promo_kopi = await api_client.post(
        "/v1/models/lgbm_q_v2.5.0/promote",
        headers=chain_headers("chn_kopi_kawan", role="ds_admin"),
    )
    assert promo_kopi.status_code == 200
    assert promo_kopi.json()["championModelId"] == "lgbm_q_v2.5.0"

    mamak_models = await api_client.get("/v1/models", headers=mamak_hdrs)
    assert mamak_models.status_code == 200
    assert mamak_models.json()["championModelId"] == "seasonal_naive_v1.0.0"
