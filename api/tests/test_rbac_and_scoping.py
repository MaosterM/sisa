"""Milestone 3 RBAC, supervisor outlet scoping, tenant 404-before-403, and PDPA tests."""

from __future__ import annotations

import json
from typing import Any

import pytest
from httpx import AsyncClient

from app.config import Settings
from app.core.security import create_access_token
from app.db.redis import waste_sum_key, waste_sum_scope


# --- JWT Auth Header Helpers ---
def _jwt_headers(
    settings: Settings,
    *,
    chain_id: str,
    role: str,
    user_id: str,
    outlet_ids: tuple[str, ...] | list[str] = (),
) -> dict[str, str]:
    """Mint a real HS256 Bearer JWT header without modifying shared conftest fixtures."""
    token, _, _ = create_access_token(
        user_id=user_id,
        chain_id=chain_id,
        role=role,
        outlet_ids=list(outlet_ids),
        settings=settings,
    )
    return {"Authorization": f"Bearer {token}"}


async def _get_chain_outlets_and_items(db: Any, chain_id: str) -> tuple[list[str], list[str]]:
    """Return sorted active outlet_ids and item_ids seeded for chain_id."""
    outlets = (
        await db["outlets"]
        .find({"chain_id": chain_id, "is_active": True})
        .sort([("code", 1), ("outlet_id", 1)])
        .to_list(length=50)
    )
    items = (
        await db["items"]
        .find({"chain_id": chain_id, "is_active": True})
        .sort([("sku_code", 1), ("item_id", 1)])
        .to_list(length=50)
    )
    return [str(o["outlet_id"]) for o in outlets], [str(i["item_id"]) for i in items]


# --- 1. Canonical RBAC Role Matrix Tests ---
async def test_rbac_role_matrix_enforced_across_m3_routers(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Every M3 route enforces canonical role membership (403 FORBIDDEN_ROLE on mismatch)."""
    db = test_env["db"]
    settings: Settings = test_env["settings"]
    today_str: str = test_env["today_str"]
    kopi_outlets, kopi_items = await _get_chain_outlets_and_items(db, "chn_kopi_kawan")
    oid = kopi_outlets[0]
    iid = kopi_items[0]

    sup_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_ali",
        outlet_ids=[oid],
    )
    hq_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="hq_ops",
        user_id="usr_hq_mei",
    )
    ds_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="ds_admin",
        user_id="usr_ds_admin",
    )

    # Prep routes: GET /v1/prep/today -> supervisor, hq_ops; PATCH /v1/prep/tasks/{id} -> supervisor
    assert (
        await api_client.get(
            f"/v1/prep/today?outletId={oid}&businessDate={today_str}", headers=sup_hdrs
        )
    ).status_code == 200
    assert (
        await api_client.get(
            f"/v1/prep/today?outletId={oid}&businessDate={today_str}", headers=hq_hdrs
        )
    ).status_code == 200
    prep_ds = await api_client.get(
        f"/v1/prep/today?outletId={oid}&businessDate={today_str}", headers=ds_hdrs
    )
    assert prep_ds.status_code == 403
    assert prep_ds.json()["code"] == "FORBIDDEN_ROLE"

    task_id = f"tsk_{oid}_{iid}_06"
    patch_body = {
        "outletId": oid,
        "businessDate": today_str,
        "status": "completed",
        "actualPreppedQty": 5,
    }
    assert (
        await api_client.patch(f"/v1/prep/tasks/{task_id}", headers=sup_hdrs, json=patch_body)
    ).status_code == 200
    for denied_hdrs in (hq_hdrs, ds_hdrs):
        denied = await api_client.patch(
            f"/v1/prep/tasks/{task_id}", headers=denied_hdrs, json=patch_body
        )
        assert denied.status_code == 403
        assert denied.json()["code"] == "FORBIDDEN_ROLE"

    # Forecast routes: GET /v1/forecasts -> hq_ops, ds_admin; GET /v1/forecasts/grid -> hq_ops only
    for ok_hdrs in (hq_hdrs, ds_hdrs):
        assert (
            await api_client.get(
                f"/v1/forecasts?outletId={oid}&itemId={iid}&startDate={today_str}&days=1",
                headers=ok_hdrs,
            )
        ).status_code == 200
    fc_sup = await api_client.get(
        f"/v1/forecasts?outletId={oid}&itemId={iid}&startDate={today_str}&days=1",
        headers=sup_hdrs,
    )
    assert fc_sup.status_code == 403
    assert fc_sup.json()["code"] == "FORBIDDEN_ROLE"

    assert (
        await api_client.get(
            f"/v1/forecasts/grid?outletId={oid}&businessDate={today_str}", headers=hq_hdrs
        )
    ).status_code == 200
    for denied_hdrs in (sup_hdrs, ds_hdrs):
        grid_denied = await api_client.get(
            f"/v1/forecasts/grid?outletId={oid}&businessDate={today_str}", headers=denied_hdrs
        )
        assert grid_denied.status_code == 403
        assert grid_denied.json()["code"] == "FORBIDDEN_ROLE"

    # Model routes: GET /v1/models -> ds_admin, hq_ops; backtests/promote/backtest -> ds_admin only
    for ok_hdrs in (ds_hdrs, hq_hdrs):
        assert (await api_client.get("/v1/models", headers=ok_hdrs)).status_code == 200
    mdl_sup = await api_client.get("/v1/models", headers=sup_hdrs)
    assert mdl_sup.status_code == 403
    assert mdl_sup.json()["code"] == "FORBIDDEN_ROLE"

    assert (
        await api_client.get("/v1/models/lgbm_q_v2.5.0/backtests", headers=ds_hdrs)
    ).status_code == 200
    for denied_hdrs in (sup_hdrs, hq_hdrs):
        bt_denied = await api_client.get("/v1/models/lgbm_q_v2.5.0/backtests", headers=denied_hdrs)
        assert bt_denied.status_code == 403
        assert bt_denied.json()["code"] == "FORBIDDEN_ROLE"

        prom_denied = await api_client.post(
            "/v1/models/lgbm_q_v2.5.0/promote", headers=denied_hdrs, json={}
        )
        assert prom_denied.status_code == 403
        assert prom_denied.json()["code"] == "FORBIDDEN_ROLE"

        trig_denied = await api_client.post("/v1/models/backtest", headers=denied_hdrs, json={})
        assert trig_denied.status_code == 403
        assert trig_denied.json()["code"] == "FORBIDDEN_ROLE"

    # Waste routes: POST/GET /v1/waste-logs and GET /v1/waste-logs/summary -> supervisor, hq_ops
    waste_payload = {
        "outletId": oid,
        "itemId": iid,
        "qtyUnits": 2,
        "reason": "over_prepped",
        "businessDate": today_str,
    }
    assert (
        await api_client.post("/v1/waste-logs", headers=sup_hdrs, json=waste_payload)
    ).status_code == 201
    assert (
        await api_client.post("/v1/waste-logs", headers=hq_hdrs, json=waste_payload)
    ).status_code == 201
    waste_post_ds = await api_client.post("/v1/waste-logs", headers=ds_hdrs, json=waste_payload)
    assert waste_post_ds.status_code == 403
    assert waste_post_ds.json()["code"] == "FORBIDDEN_ROLE"

    for ok_hdrs in (sup_hdrs, hq_hdrs):
        assert (await api_client.get("/v1/waste-logs", headers=ok_hdrs)).status_code == 200
        assert (await api_client.get("/v1/waste-logs/summary", headers=ok_hdrs)).status_code == 200
    for path in ("/v1/waste-logs", "/v1/waste-logs/summary"):
        denied = await api_client.get(path, headers=ds_hdrs)
        assert denied.status_code == 403
        assert denied.json()["code"] == "FORBIDDEN_ROLE"

    # Settings routes: /v1/outlets* & /v1/items* -> hq_ops, ds_admin
    for ok_hdrs in (hq_hdrs, ds_hdrs):
        assert (await api_client.get("/v1/outlets", headers=ok_hdrs)).status_code == 200
        assert (await api_client.get("/v1/items", headers=ok_hdrs)).status_code == 200
        assert (
            await api_client.patch(
                f"/v1/outlets/{oid}", headers=ok_hdrs, json={"name": "Updated Outlet"}
            )
        ).status_code == 200
        assert (
            await api_client.patch(f"/v1/items/{iid}", headers=ok_hdrs, json={"batchSize": 6})
        ).status_code == 200

    for method, path, body in [
        ("GET", "/v1/outlets", None),
        ("POST", "/v1/outlets", {"code": "DEN-1", "name": "Denied", "state": "Selangor"}),
        ("PATCH", f"/v1/outlets/{oid}", {"name": "Denied"}),
        ("GET", "/v1/items", None),
        (
            "POST",
            "/v1/items",
            {"skuCode": "DEN-SKU", "name": "Denied", "unitCostMyr": 1.0, "sellingPriceMyr": 3.0},
        ),
        ("PATCH", f"/v1/items/{iid}", {"name": "Denied"}),
    ]:
        sup_denied = await api_client.request(method, path, headers=sup_hdrs, json=body)
        assert sup_denied.status_code == 403
        assert sup_denied.json()["code"] == "FORBIDDEN_ROLE"


# --- 2. Supervisor Outlet Scoping & 404-Before-403 Ordering ---
async def test_supervisor_outlet_scoping_and_404_before_403_order(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Supervisors only access assigned outlets (403 intra-chain, 404 cross-chain)."""
    db = test_env["db"]
    settings: Settings = test_env["settings"]
    today_str: str = test_env["today_str"]

    kopi_outlets, kopi_items = await _get_chain_outlets_and_items(db, "chn_kopi_kawan")
    mamak_outlets, mamak_items = await _get_chain_outlets_and_items(db, "chn_mamak_maju")
    assert len(kopi_outlets) >= 2
    assert len(mamak_outlets) >= 1

    # Assign only the SECOND outlet so default omitted-outlet resolution is also exercised
    assigned_oid = kopi_outlets[1]
    unassigned_oid = kopi_outlets[0]
    chain_b_oid = mamak_outlets[0]
    kopi_iid = kopi_items[0]
    chain_b_iid = mamak_items[0]

    sup_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_subset",
        outlet_ids=[assigned_oid],
    )
    hq_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="hq_ops",
        user_id="usr_hq_mei",
    )

    # Seed waste entries in both Kopi Kawan outlets to verify list & summary filtering
    for target_oid, qty in [(assigned_oid, 3), (unassigned_oid, 11)]:
        resp = await api_client.post(
            "/v1/waste-logs",
            headers=hq_hdrs,
            json={
                "outletId": target_oid,
                "itemId": kopi_iid,
                "qtyUnits": qty,
                "reason": "over_prepped",
                "businessDate": today_str,
            },
        )
        assert resp.status_code == 201

    # GET /v1/prep/today: omitted outletId resolves strictly within assigned outlets
    prep_default = await api_client.get(
        f"/v1/prep/today?businessDate={today_str}", headers=sup_hdrs
    )
    assert prep_default.status_code == 200
    assert prep_default.json()["outletId"] == assigned_oid

    # Explicit unassigned same-chain -> 403 FORBIDDEN_OUTLET; cross-chain -> 404 OUTLET_NOT_FOUND
    prep_unassigned = await api_client.get(
        f"/v1/prep/today?outletId={unassigned_oid}&businessDate={today_str}", headers=sup_hdrs
    )
    assert prep_unassigned.status_code == 403
    assert prep_unassigned.json()["code"] == "FORBIDDEN_OUTLET"

    prep_cross = await api_client.get(
        f"/v1/prep/today?outletId={chain_b_oid}&businessDate={today_str}", headers=sup_hdrs
    )
    assert prep_cross.status_code == 404
    assert prep_cross.json()["code"] == "OUTLET_NOT_FOUND"

    # PATCH /v1/prep/tasks/{taskId}: 403 before 422 on unassigned, 404 on Chain B
    patch_unassigned = await api_client.patch(
        f"/v1/prep/tasks/tsk_{unassigned_oid}_{kopi_iid}_06",
        headers=sup_hdrs,
        json={"outletId": assigned_oid, "businessDate": today_str, "status": "completed"},
    )
    assert patch_unassigned.status_code == 403
    assert patch_unassigned.json()["code"] == "FORBIDDEN_OUTLET"

    patch_cross = await api_client.patch(
        f"/v1/prep/tasks/tsk_{chain_b_oid}_{chain_b_iid}_06",
        headers=sup_hdrs,
        json={"status": "completed"},
    )
    assert patch_cross.status_code == 404
    assert patch_cross.json()["code"] == "TASK_NOT_FOUND"

    # POST /v1/waste-logs: 403 on unassigned, 404 on Chain B (before 403!)
    waste_unassigned = await api_client.post(
        "/v1/waste-logs",
        headers=sup_hdrs,
        json={"outletId": unassigned_oid, "itemId": kopi_iid, "qtyUnits": 2, "reason": "other"},
    )
    assert waste_unassigned.status_code == 403
    assert waste_unassigned.json()["code"] == "FORBIDDEN_OUTLET"

    waste_cross = await api_client.post(
        "/v1/waste-logs",
        headers=sup_hdrs,
        json={"outletId": chain_b_oid, "itemId": chain_b_iid, "qtyUnits": 2, "reason": "other"},
    )
    assert waste_cross.status_code == 404
    assert waste_cross.json()["code"] == "OUTLET_NOT_FOUND"

    # GET /v1/waste-logs: omitted/ALL -> assigned only; unassigned -> 403; Chain B -> 404
    for q in ("", "?outletId=ALL"):
        listed = await api_client.get(f"/v1/waste-logs{q}", headers=sup_hdrs)
        assert listed.status_code == 200
        returned_outlets = {entry["outletId"] for entry in listed.json()["items"]}
        assert returned_outlets <= {assigned_oid}
        assert unassigned_oid not in returned_outlets

    list_unassigned = await api_client.get(
        f"/v1/waste-logs?outletId={unassigned_oid}", headers=sup_hdrs
    )
    assert list_unassigned.status_code == 403
    assert list_unassigned.json()["code"] == "FORBIDDEN_OUTLET"

    list_cross = await api_client.get(f"/v1/waste-logs?outletId={chain_b_oid}", headers=sup_hdrs)
    assert list_cross.status_code == 404
    assert list_cross.json()["code"] == "OUTLET_NOT_FOUND"

    # GET /v1/waste-logs/summary: 403 on unassigned, 404 on Chain B
    sum_unassigned = await api_client.get(
        f"/v1/waste-logs/summary?outletId={unassigned_oid}&days=7", headers=sup_hdrs
    )
    assert sum_unassigned.status_code == 403
    assert sum_unassigned.json()["code"] == "FORBIDDEN_OUTLET"

    sum_cross = await api_client.get(
        f"/v1/waste-logs/summary?outletId={chain_b_oid}&days=7", headers=sup_hdrs
    )
    assert sum_cross.status_code == 404
    assert sum_cross.json()["code"] == "OUTLET_NOT_FOUND"


# --- 3. Supervisor Empty outlet_ids=[] Semantics ---
async def test_supervisor_empty_outlet_ids_semantics(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Supervisor with outlet_ids=[] gets 403 on prep & POST waste, 200 empty on GET waste."""
    db = test_env["db"]
    settings: Settings = test_env["settings"]
    today_str: str = test_env["today_str"]
    kopi_outlets, kopi_items = await _get_chain_outlets_and_items(db, "chn_kopi_kawan")
    oid = kopi_outlets[0]
    iid = kopi_items[0]

    empty_sup_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_empty",
        outlet_ids=[],
    )

    prep_omitted = await api_client.get(
        f"/v1/prep/today?businessDate={today_str}", headers=empty_sup_hdrs
    )
    assert prep_omitted.status_code == 403
    assert prep_omitted.json()["code"] == "FORBIDDEN_OUTLET"

    prep_explicit = await api_client.get(
        f"/v1/prep/today?outletId={oid}&businessDate={today_str}", headers=empty_sup_hdrs
    )
    assert prep_explicit.status_code == 403
    assert prep_explicit.json()["code"] == "FORBIDDEN_OUTLET"

    patch_resp = await api_client.patch(
        f"/v1/prep/tasks/tsk_{oid}_{iid}_06",
        headers=empty_sup_hdrs,
        json={"status": "completed"},
    )
    assert patch_resp.status_code == 403
    assert patch_resp.json()["code"] == "FORBIDDEN_OUTLET"

    waste_post = await api_client.post(
        "/v1/waste-logs",
        headers=empty_sup_hdrs,
        json={"outletId": oid, "itemId": iid, "qtyUnits": 1, "reason": "other"},
    )
    assert waste_post.status_code == 403
    assert waste_post.json()["code"] == "FORBIDDEN_OUTLET"

    for q in ("", "?outletId=ALL"):
        waste_list = await api_client.get(f"/v1/waste-logs{q}", headers=empty_sup_hdrs)
        assert waste_list.status_code == 200
        assert waste_list.json() == {
            "items": [],
            "pageInfo": {"nextCursor": None, "hasMore": False, "limit": 100},
        }

        waste_sum = await api_client.get(
            f"/v1/waste-logs/summary{q}{'&' if q else '?'}days=7", headers=empty_sup_hdrs
        )
        assert waste_sum.status_code == 200
        body = waste_sum.json()
        assert body["entryCount"] == 0
        assert body["totalKg"] == 0.0
        assert body["totalMyrLoss"] == 0.0
        assert body["estimatedSavingsMyr"] == 0.0
        assert body["avoidedStockoutCount"] == 0
        assert body["topReason"] is None
        assert body["byReason"] == []
        assert len(body["byDay"]) == 7
        assert all(d["entryCount"] == 0 and d["myrLoss"] == 0.0 for d in body["byDay"])


# --- 4. Redis Waste Summary Cache Isolation & Invalidation ---
async def test_waste_summary_redis_cache_isolation_between_hq_and_supervisors(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """hq_ops and supervisors never poison each other's omitted-outlet waste summary cache."""
    db = test_env["db"]
    rds = test_env["redis"]
    settings: Settings = test_env["settings"]
    today_str: str = test_env["today_str"]

    kopi_outlets, kopi_items = await _get_chain_outlets_and_items(db, "chn_kopi_kawan")
    oid_a, oid_b = kopi_outlets[0], kopi_outlets[1]
    iid = kopi_items[0]

    hq_hdrs = _jwt_headers(settings, chain_id="chn_kopi_kawan", role="hq_ops", user_id="usr_hq_mei")
    sup_a_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_a",
        outlet_ids=[oid_a],
    )
    sup_empty_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_empty",
        outlet_ids=[],
    )

    # Create a distinct waste entry on oid_b (not assigned to sup_a)
    post_b = await api_client.post(
        "/v1/waste-logs",
        headers=hq_hdrs,
        json={
            "outletId": oid_b,
            "itemId": iid,
            "qtyUnits": 20,
            "reason": "burnt_spoiled",
            "businessDate": today_str,
        },
    )
    assert post_b.status_code == 201

    # 1. hq_ops warms the chain-wide "_all" cache key (disjoint from literal outletId="all")
    hq_sum = await api_client.get("/v1/waste-logs/summary?days=7", headers=hq_hdrs)
    assert hq_sum.status_code == 200
    hq_body = hq_sum.json()
    hq_key = waste_sum_key("chn_kopi_kawan", "_all", f"d7:{today_str}")
    assert hq_key != waste_sum_key("chn_kopi_kawan", "all", f"d7:{today_str}")
    assert await rds.get(hq_key) is not None

    # 2. sup_a must NOT receive hq_ops's chain-wide cached summary
    sup_a_sum = await api_client.get("/v1/waste-logs/summary?days=7", headers=sup_a_hdrs)
    assert sup_a_sum.status_code == 200
    sup_a_body = sup_a_sum.json()
    assert sup_a_body["totalMyrLoss"] < hq_body["totalMyrLoss"]

    sup_a_scope = waste_sum_scope(None, "supervisor", (oid_a,))
    sup_a_key = waste_sum_key("chn_kopi_kawan", sup_a_scope, f"d7:{today_str}")
    assert sup_a_key != hq_key
    assert await rds.get(sup_a_key) is not None

    # 3. sup_empty gets zeroed summary under its own "_sup_empty" key
    sup_empty_sum = await api_client.get("/v1/waste-logs/summary?days=7", headers=sup_empty_hdrs)
    assert sup_empty_sum.status_code == 200
    assert sup_empty_sum.json()["entryCount"] == 0
    sup_empty_key = waste_sum_key("chn_kopi_kawan", "_sup_empty", f"d7:{today_str}")
    assert await rds.get(sup_empty_key) is not None

    # 4. Writing a new waste log invalidates ALL chain waste summary keys (all + sup_*)
    post_a = await api_client.post(
        "/v1/waste-logs",
        headers=sup_a_hdrs,
        json={
            "outletId": oid_a,
            "itemId": iid,
            "qtyUnits": 5,
            "reason": "over_prepped",
            "businessDate": today_str,
        },
    )
    assert post_a.status_code == 201
    assert await rds.get(hq_key) is None
    assert await rds.get(sup_a_key) is None
    assert await rds.get(sup_empty_key) is None


# --- 5. PDPA Operational Masking & promote_model Actor Binding ---
async def test_promote_model_ignores_client_pii_and_operational_payloads_mask_staff(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """promote_model binds promotedBy to caller.user_id; operational responses carry zero PII."""
    db = test_env["db"]
    settings: Settings = test_env["settings"]
    today_str: str = test_env["today_str"]
    kopi_outlets, kopi_items = await _get_chain_outlets_and_items(db, "chn_kopi_kawan")
    oid = kopi_outlets[0]
    iid = kopi_items[0]

    # Ensure lgbm_q_v2.5.0 passes all 5 promotion gates
    await db["model_versions"].update_one(
        {"chain_id": "__global__", "model_version_id": "seasonal_naive_v1.0.0"},
        {"$set": {"wape": 0.28, "pinball_loss": 0.55}},
    )
    await db["model_versions"].update_one(
        {"chain_id": "__global__", "model_version_id": "lgbm_q_v2.5.0"},
        {
            "$set": {
                "wape": 0.16,
                "bias": 0.008,
                "pinball_loss": 0.30,
                "metrics_detail": {
                    "pinball_p10": 0.18,
                    "pinball_p50": 0.35,
                    "pinball_p90": 0.22,
                    "coverage_80": 0.80,
                },
            }
        },
    )

    ds_hdrs = _jwt_headers(
        settings, chain_id="chn_kopi_kawan", role="ds_admin", user_id="usr_ds_farid"
    )
    hq_hdrs = _jwt_headers(settings, chain_id="chn_kopi_kawan", role="hq_ops", user_id="usr_hq_mei")
    sup_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_ali",
        outlet_ids=[oid],
    )

    # Attempt to inject raw PII via promotedBy
    pii_attempt = "Farid Bin Hakim <farid@kopikawan.my>"
    prom_resp = await api_client.post(
        "/v1/models/lgbm_q_v2.5.0/promote",
        headers=ds_hdrs,
        json={"promotedBy": pii_attempt},
    )
    assert prom_resp.status_code == 200
    prom_body = prom_resp.json()
    champ = next(v for v in prom_body["versions"] if v["modelVersionId"] == "lgbm_q_v2.5.0")
    assert champ["promotedBy"] == "usr_ds_farid"
    assert pii_attempt not in json.dumps(prom_body)

    # Verify /v1/models and public /v1/public/model-card expose opaque user_id only
    models_list = (await api_client.get("/v1/models", headers=hq_hdrs)).json()
    assert pii_attempt not in json.dumps(models_list)
    public_card = await api_client.get("/v1/public/model-card")
    assert public_card.status_code == 200
    card_body = public_card.json()
    assert card_body["champion"]["promotedBy"] == "usr_ds_farid"
    assert "@" not in (card_body["champion"]["promotedBy"] or "")
    assert " " not in (card_body["champion"]["promotedBy"] or "")

    # Verify operational payloads never include raw staff PII fields
    for resp in [
        await api_client.get(
            f"/v1/prep/today?outletId={oid}&businessDate={today_str}", headers=sup_hdrs
        ),
        await api_client.get("/v1/waste-logs", headers=sup_hdrs),
        await api_client.get("/v1/waste-logs/summary", headers=sup_hdrs),
        await api_client.get(
            f"/v1/forecasts?outletId={oid}&itemId={iid}&startDate={today_str}&days=1",
            headers=hq_hdrs,
        ),
    ]:
        assert resp.status_code == 200
        serialized = json.dumps(resp.json())
        for forbidden_key in ("fullName", "full_name", "email", "passwordHash", "password_hash"):
            assert forbidden_key not in serialized


# --- 6. Safe Identifier Validation Tests ---
@pytest.mark.parametrize("bad_id", ["__proto__", "constructor", "prototype", '{"$ne":""}'])
async def test_validate_safe_identifier_rejects_injection_payloads(
    api_client: AsyncClient, test_env: dict[str, Any], bad_id: str
) -> None:
    """Direct-ID routes reject prototype-pollution and Mongo-operator strings with 400."""
    settings: Settings = test_env["settings"]
    hq_hdrs = _jwt_headers(settings, chain_id="chn_kopi_kawan", role="hq_ops", user_id="usr_hq_mei")
    ds_hdrs = _jwt_headers(
        settings, chain_id="chn_kopi_kawan", role="ds_admin", user_id="usr_ds_admin"
    )
    sup_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_ali",
        outlet_ids=["out_bangsar_01"],
    )

    checks = [
        await api_client.patch(f"/v1/outlets/{bad_id}", headers=hq_hdrs, json={"name": "Bad"}),
        await api_client.patch(f"/v1/items/{bad_id}", headers=hq_hdrs, json={"name": "Bad"}),
        await api_client.patch(
            "/v1/items/itm_curry_puff",
            headers=hq_hdrs,
            json={"outletOverrides": {bad_id: {"sellingPriceMyr": 5.0}}},
        ),
        await api_client.get(f"/v1/prep/today?outletId={bad_id}", headers=hq_hdrs),
        await api_client.patch(
            f"/v1/prep/tasks/{bad_id}", headers=sup_hdrs, json={"status": "completed"}
        ),
        await api_client.get(
            f"/v1/forecasts?outletId={bad_id}&itemId=itm_curry_puff", headers=hq_hdrs
        ),
        await api_client.get(
            f"/v1/forecasts?outletId=out_bangsar_01&itemId={bad_id}", headers=hq_hdrs
        ),
        await api_client.get(f"/v1/forecasts/grid?outletId={bad_id}", headers=hq_hdrs),
        await api_client.get(f"/v1/models/{bad_id}/backtests", headers=ds_hdrs),
        await api_client.post(
            "/v1/waste-logs",
            headers=sup_hdrs,
            json={"outletId": bad_id, "itemId": "itm_curry_puff", "qtyUnits": 1, "reason": "other"},
        ),
        await api_client.get(f"/v1/waste-logs?outletId={bad_id}", headers=hq_hdrs),
        await api_client.get(f"/v1/waste-logs/summary?outletId={bad_id}", headers=hq_hdrs),
    ]
    for resp in checks:
        assert resp.status_code == 400
        assert resp.json()["code"] == "INVALID_IDENTIFIER"


# --- 7. M3 Challenger Regression Tests ---
async def test_waste_log_idempotency_cross_outlet_blocked(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Cross-outlet idempotencyKey reuse returns 403 for unassigned supervisor and 409 otherwise."""
    from pymongo.errors import DuplicateKeyError

    from app.core.context import CallerContext
    from app.core.errors import ConflictError, ForbiddenError
    from app.schemas.waste import WasteLogCreateRequest
    from app.services.waste_service import create_waste_log

    db = test_env["db"]
    rds = test_env["redis"]
    settings: Settings = test_env["settings"]
    today_str: str = test_env["today_str"]
    kopi_outlets, kopi_items = await _get_chain_outlets_and_items(db, "chn_kopi_kawan")
    assert len(kopi_outlets) >= 2
    oid_1, oid_2 = kopi_outlets[0], kopi_outlets[1]
    iid = kopi_items[0]

    sup_1_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_1",
        outlet_ids=[oid_1],
    )
    sup_2_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_2",
        outlet_ids=[oid_2],
    )
    sup_both_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_both",
        outlet_ids=[oid_1, oid_2],
    )
    hq_hdrs = _jwt_headers(settings, chain_id="chn_kopi_kawan", role="hq_ops", user_id="usr_hq_mei")

    idem_key = "shared-cross-outlet-idem-key"
    secret_note = "SECRET_OID2_ONLY_NOTE"
    created = await api_client.post(
        "/v1/waste-logs",
        headers=sup_2_hdrs,
        json={
            "outletId": oid_2,
            "itemId": iid,
            "qtyUnits": 7,
            "reason": "burnt_spoiled",
            "notes": secret_note,
            "businessDate": today_str,
            "idempotencyKey": idem_key,
        },
    )
    assert created.status_code == 201
    created_id = created.json()["wasteLogId"]

    # Same-outlet replay by sup_2 still succeeds idempotently
    same_outlet_retry = await api_client.post(
        "/v1/waste-logs",
        headers=sup_2_hdrs,
        json={
            "outletId": oid_2,
            "itemId": iid,
            "qtyUnits": 99,
            "reason": "other",
            "businessDate": today_str,
            "idempotencyKey": idem_key,
        },
    )
    assert same_outlet_retry.status_code == 201
    assert same_outlet_retry.json()["wasteLogId"] == created_id

    # Unassigned supervisor probing the same idempotencyKey from oid_1 MUST receive 403
    probe_sup_1 = await api_client.post(
        "/v1/waste-logs",
        headers=sup_1_hdrs,
        json={
            "outletId": oid_1,
            "itemId": iid,
            "qtyUnits": 1,
            "reason": "other",
            "businessDate": today_str,
            "idempotencyKey": idem_key,
        },
    )
    assert probe_sup_1.status_code == 403
    assert probe_sup_1.json()["code"] == "FORBIDDEN_OUTLET"
    assert secret_note not in probe_sup_1.text

    # hq_ops and multi-outlet supervisor reusing key across outlets MUST receive 409 Conflict
    for caller_hdrs in (hq_hdrs, sup_both_hdrs):
        conflict_resp = await api_client.post(
            "/v1/waste-logs",
            headers=caller_hdrs,
            json={
                "outletId": oid_1,
                "itemId": iid,
                "qtyUnits": 1,
                "reason": "other",
                "businessDate": today_str,
                "idempotencyKey": idem_key,
            },
        )
        assert conflict_resp.status_code == 409
        assert conflict_resp.json()["code"] == "IDEMPOTENCY_KEY_CONFLICT"
        assert secret_note not in conflict_resp.text

    # Exercise DuplicateKeyError race-fallback branch directly to verify identical 403 / 409 guards
    class _RaceWasteLogsColl:
        def __init__(self, real_coll: Any) -> None:
            self._real = real_coll
            self._find_calls = 0

        async def find_one(self, query: dict[str, Any]) -> Any:
            self._find_calls += 1
            if self._find_calls == 1:
                return None
            return await self._real.find_one(query)

        async def insert_one(self, _doc: dict[str, Any]) -> Any:
            raise DuplicateKeyError("simulated unique key race")

    class _RaceDb:
        def __init__(self, real_db: Any) -> None:
            self._real = real_db
            self._waste_logs = _RaceWasteLogsColl(real_db["waste_logs"])

        def __getitem__(self, name: str) -> Any:
            if name == "waste_logs":
                return self._waste_logs
            return self._real[name]

    req = WasteLogCreateRequest(
        outlet_id=oid_1,
        item_id=iid,
        qty_units=1,
        reason="other",
        business_date=today_str,
        idempotency_key=idem_key,
    )
    with pytest.raises(ForbiddenError) as exc_403:
        await create_waste_log(
            _RaceDb(db),
            rds,
            CallerContext(
                chain_id="chn_kopi_kawan",
                role="supervisor",
                user_id="usr_sup_1",
                outlet_ids=(oid_1,),
            ),
            req,
        )
    assert exc_403.value.code == "FORBIDDEN_OUTLET"

    with pytest.raises(ConflictError) as exc_409:
        await create_waste_log(
            _RaceDb(db),
            rds,
            CallerContext(chain_id="chn_kopi_kawan", role="hq_ops", user_id="usr_hq_mei"),
            req,
        )
    assert exc_409.value.code == "IDEMPOTENCY_KEY_CONFLICT"


async def test_waste_summary_outlet_named_all_no_cache_collision(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """An outlet literally named 'all' (or 'sup_*') never collides with chain-wide/sup caches."""
    db = test_env["db"]
    rds = test_env["redis"]
    settings: Settings = test_env["settings"]
    today_str: str = test_env["today_str"]
    kopi_outlets, kopi_items = await _get_chain_outlets_and_items(db, "chn_kopi_kawan")
    real_oid = kopi_outlets[0]
    iid = kopi_items[0]

    hq_hdrs = _jwt_headers(settings, chain_id="chn_kopi_kawan", role="hq_ops", user_id="usr_hq_mei")
    sup_all_outlet_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_literal_all",
        outlet_ids=["all"],
    )

    # Create an outlet literally named "all" (0 waste entries) alongside real_oid waste
    create_all_outlet = await api_client.post(
        "/v1/outlets",
        headers=hq_hdrs,
        json={"outletId": "all", "code": "ALL-LIT", "name": "Literal All Outlet", "state": "KL"},
    )
    assert create_all_outlet.status_code == 201

    post_real = await api_client.post(
        "/v1/waste-logs",
        headers=hq_hdrs,
        json={
            "outletId": real_oid,
            "itemId": iid,
            "qtyUnits": 8,
            "reason": "over_prepped",
            "businessDate": today_str,
        },
    )
    assert post_real.status_code == 201

    # 1. hq_ops warms chain-wide summary, then supervisor scoped to outletId="all" queries
    hq_sum = await api_client.get("/v1/waste-logs/summary?days=7", headers=hq_hdrs)
    assert hq_sum.status_code == 200
    hq_body = hq_sum.json()
    assert hq_body["outletId"] is None
    assert hq_body["totalMyrLoss"] > 0.0

    sup_sum = await api_client.get(
        "/v1/waste-logs/summary?outletId=all&days=7", headers=sup_all_outlet_hdrs
    )
    assert sup_sum.status_code == 200
    sup_body = sup_sum.json()
    assert sup_body["outletId"] == "all"
    assert sup_body["entryCount"] == 0
    assert sup_body["totalMyrLoss"] == 0.0

    # 2. Reverse order: clear cache, supervisor warms outletId="all" first, then hq_ops queries
    keys = [k async for k in rds.scan_iter(match="sisa:v1:waste_sum:chn_kopi_kawan:*", count=100)]
    if keys:
        await rds.delete(*keys)

    sup_warm = await api_client.get(
        "/v1/waste-logs/summary?outletId=all&days=7", headers=sup_all_outlet_hdrs
    )
    assert sup_warm.status_code == 200
    assert sup_warm.json()["outletId"] == "all"
    assert sup_warm.json()["totalMyrLoss"] == 0.0

    hq_after = await api_client.get("/v1/waste-logs/summary?days=7", headers=hq_hdrs)
    assert hq_after.status_code == 200
    hq_after_body = hq_after.json()
    assert hq_after_body["outletId"] is None
    assert hq_after_body["totalMyrLoss"] == hq_body["totalMyrLoss"]

    # 3. Verify synthetic scope strings are strictly disjoint from valid outlet IDs
    sup_hash_scope = waste_sum_scope(None, "supervisor", (real_oid,))
    assert waste_sum_scope("all", "supervisor", ("all",)) == "all"
    assert waste_sum_scope("all", "supervisor", ("all",)) != waste_sum_scope(None, "hq_ops", ())
    assert waste_sum_scope("sup_empty", "supervisor", ("sup_empty",)) != waste_sum_scope(
        None, "supervisor", ()
    )
    assert waste_sum_scope(sup_hash_scope.lstrip("_"), "supervisor", (real_oid,)) != sup_hash_scope
    # Explicit normal outlet IDs retain canonical segment format for backward compatibility
    assert waste_sum_scope("out_bangsar_01", "hq_ops", ()) == "out_bangsar_01"


# --- Tier 5 Adversarial Date Parameter Validation Tests ---
async def test_t5_05_malformed_dates_return_422_invalid_date_after_rbac_and_never_500_or_persist(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """GAP-T5-05: Malformed dates return 422 INVALID_DATE post-RBAC, never 500 or 201."""
    db = test_env["db"]
    settings: Settings = test_env["settings"]
    kopi_outlets, kopi_items = await _get_chain_outlets_and_items(db, "chn_kopi_kawan")
    assigned_oid = kopi_outlets[0]
    unassigned_oid = kopi_outlets[1]
    iid = kopi_items[0]

    sup_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_ali",
        outlet_ids=[assigned_oid],
    )
    hq_hdrs = _jwt_headers(
        settings,
        chain_id="chn_kopi_kawan",
        role="hq_ops",
        user_id="usr_hq_mei",
    )

    for bad_date in ("not-a-date", "2026-99-99", "20261223"):
        # 1. GET /v1/prep/today
        prep_bad = await api_client.get(
            f"/v1/prep/today?outletId={assigned_oid}&businessDate={bad_date}",
            headers=sup_hdrs,
        )
        assert prep_bad.status_code == 422
        assert prep_bad.json()["code"] == "INVALID_DATE"

        # 2. PATCH /v1/prep/tasks/{taskId}
        patch_bad = await api_client.patch(
            f"/v1/prep/tasks/tsk_{assigned_oid}_{iid}_08",
            headers=sup_hdrs,
            json={"businessDate": bad_date, "status": "completed"},
        )
        assert patch_bad.status_code == 422
        assert patch_bad.json()["code"] == "INVALID_DATE"

        # 3. GET /v1/forecasts
        fc_bad = await api_client.get(
            f"/v1/forecasts?outletId={assigned_oid}&itemId={iid}&startDate={bad_date}",
            headers=hq_hdrs,
        )
        assert fc_bad.status_code == 422
        assert fc_bad.json()["code"] == "INVALID_DATE"

        # 4. GET /v1/forecasts/grid
        grid_bad = await api_client.get(
            f"/v1/forecasts/grid?outletId={assigned_oid}&businessDate={bad_date}",
            headers=hq_hdrs,
        )
        assert grid_bad.status_code == 422
        assert grid_bad.json()["code"] == "INVALID_DATE"

        # 5. POST /v1/waste-logs (must not persist malformed business_date as 201)
        waste_bad = await api_client.post(
            "/v1/waste-logs",
            headers=sup_hdrs,
            json={
                "outletId": assigned_oid,
                "itemId": iid,
                "qtyUnits": 2,
                "reason": "other",
                "businessDate": bad_date,
            },
        )
        assert waste_bad.status_code == 422
        assert waste_bad.json()["code"] == "INVALID_DATE"
        assert await db["waste_logs"].find_one({"business_date": bad_date}) is None

    # RBAC 403 on unassigned outlet must still precede 422 INVALID_DATE
    rbac_first = await api_client.get(
        f"/v1/prep/today?outletId={unassigned_oid}&businessDate=not-a-date",
        headers=sup_hdrs,
    )
    assert rbac_first.status_code == 403
    assert rbac_first.json()["code"] == "FORBIDDEN_OUTLET"
