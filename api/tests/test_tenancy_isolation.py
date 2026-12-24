"""Multi-tenant caller context and strict chain_id isolation integration tests."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from app.config import Settings
from app.core.security import create_access_token
from tests.conftest import jwt_headers, post_signed_webhook


# --- Caller Context Authentication & Validation Tests ---
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/prep/today?outletId=out_bangsar_01"),
        ("PATCH", "/v1/prep/tasks/tsk_out_bangsar_01_itm_curry_puff_06"),
        ("GET", "/v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff"),
        ("GET", "/v1/forecasts/grid"),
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
    """Protected /v1 user routes must return 401 MISSING_CALLER_CONTEXT without Bearer JWT."""
    resp = await api_client.request(method, path)
    assert resp.status_code == 401
    body = resp.json()
    assert body["code"] == "MISSING_CALLER_CONTEXT"
    assert "bearer" in body["detail"].lower()


async def test_pos_webhook_requires_hmac_signature(api_client: AsyncClient) -> None:
    """Machine-authenticated POS webhook routes must reject missing HMAC with 401."""
    for path in ("/v1/ingest/pos-webhook", "/v1/ingest/pos-webhook/chn_kopi_kawan"):
        resp = await api_client.post(path, json={"provider": "storehub", "events": []})
        assert resp.status_code == 401
        assert resp.json()["code"] == "INVALID_WEBHOOK_SIGNATURE"


async def test_bearer_token_and_prototype_pollution_guard(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Enforce strict JWT auth, reject legacy headers/tokens, and block prototype pollution."""
    settings: Settings = test_env["settings"]
    mamak_hdrs = jwt_headers(settings, chain_id="chn_mamak_maju", role="hq_ops")

    # Valid Chain B JWT scopes /v1/outlets to chn_mamak_maju and ignores spoofed X-Sisa-Chain-Id
    ok_resp = await api_client.get(
        "/v1/outlets",
        headers={**mamak_hdrs, "X-Sisa-Chain-Id": "chn_kopi_kawan"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()
    assert all(o["chainId"] == "chn_mamak_maju" for o in ok_resp.json())

    # Legacy sisa-demo:* bearer tokens and untrusted X-Sisa-* headers must be rejected with 401
    legacy_bearer = await api_client.get(
        "/v1/outlets",
        headers={"Authorization": "Bearer sisa-demo:chn_mamak_maju:supervisor:usr_sup_01"},
    )
    assert legacy_bearer.status_code == 401
    assert legacy_bearer.json()["code"] == "INVALID_CALLER_CONTEXT"

    legacy_header_only = await api_client.get(
        "/v1/outlets",
        headers={"X-Sisa-Chain-Id": "chn_kopi_kawan", "X-Sisa-Role": "hq_ops"},
    )
    assert legacy_header_only.status_code == 401
    assert legacy_header_only.json()["code"] == "MISSING_CALLER_CONTEXT"

    legacy_conflict = await api_client.get(
        "/v1/outlets",
        headers={
            "X-Sisa-Chain-Id": "chn_kopi_kawan",
            "Authorization": "Bearer sisa-demo:chn_mamak_maju:hq_ops",
        },
    )
    assert legacy_conflict.status_code == 401
    assert legacy_conflict.json()["code"] == "INVALID_CALLER_CONTEXT"

    # Authenticated prototype-pollution identifiers must return 400 INVALID_IDENTIFIER
    for bad_id in ("__proto__", "constructor", "prototype"):
        bad_prep = await api_client.get(f"/v1/prep/today?outletId={bad_id}", headers=mamak_hdrs)
        assert bad_prep.status_code == 400
        assert bad_prep.json()["code"] == "INVALID_IDENTIFIER"

        bad_patch = await api_client.patch(
            f"/v1/outlets/{bad_id}", headers=mamak_hdrs, json={"name": "Hack"}
        )
        assert bad_patch.status_code == 400
        assert bad_patch.json()["code"] == "INVALID_IDENTIFIER"

        bad_jwt, _, _ = create_access_token(
            user_id="usr_mmj_hq",
            chain_id=bad_id,
            role="hq_ops",
            outlet_ids=[],
            settings=settings,
        )
        bad_token_resp = await api_client.get(
            "/v1/outlets",
            headers={"Authorization": f"Bearer {bad_jwt}"},
        )
        assert bad_token_resp.status_code == 401
        assert bad_token_resp.json()["code"] == "INVALID_CALLER_CONTEXT"


# --- Cross-Chain Read/Write Isolation Tests ---
async def test_cross_chain_read_and_write_isolation(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Chain A (chn_kopi_kawan) cannot read or mutate Chain B (chn_mamak_maju) data."""
    settings: Settings = test_env["settings"]
    kopi_hdrs = jwt_headers(settings, chain_id="chn_kopi_kawan", role="hq_ops")
    kopi_sup_hdrs = jwt_headers(settings, chain_id="chn_kopi_kawan", role="supervisor")
    mamak_hdrs = jwt_headers(settings, chain_id="chn_mamak_maju", role="hq_ops")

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
            headers=kopi_sup_hdrs,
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
    res_kopi = await post_signed_webhook(api_client, webhook_body, chain_id="chn_kopi_kawan")
    res_mamak = await post_signed_webhook(api_client, webhook_body, chain_id="chn_mamak_maju")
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
        headers=jwt_headers(settings, chain_id="chn_kopi_kawan", role="ds_admin"),
    )
    assert promo_kopi.status_code == 200
    assert promo_kopi.json()["championModelId"] == "lgbm_q_v2.5.0"

    mamak_models = await api_client.get("/v1/models", headers=mamak_hdrs)
    assert mamak_models.status_code == 200
    assert mamak_models.json()["championModelId"] == "seasonal_naive_v1.0.0"
