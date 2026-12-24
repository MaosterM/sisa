"""Slice 2 Today Prep checklist, prep_state overlay, 3-tier fallback, and Forecasts tests."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient

from app.db.redis import fc_ver_key, prep_state_key
from app.services.forecast_helpers import encode_cursor
from tests.conftest import jwt_headers


# --- Slice 2A: Today Prep, Checkoff Overlay & Idempotency Tests ---
async def test_today_prep_cache_and_unconditional_overlay(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Verify GET /v1/prep/today warms Redis and PATCH overlays prep_state without fc_ver bump."""
    hdrs = jwt_headers(
        test_env["settings"],
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_ali",
        outlet_ids=["out_bangsar_01", "out_ss2_05"],
    )
    rds = test_env["redis"]
    today_str = test_env["today_str"]

    resp = await api_client.get(
        f"/v1/prep/today?outletId=out_bangsar_01&businessDate={today_str}",
        headers=hdrs,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["outletId"] == "out_bangsar_01"
    assert body["businessDate"] == today_str
    assert body["timezone"] == "Asia/Kuala_Lumpur"
    assert body["isFallback"] is False
    assert body["freshness"]["status"] == "READY"
    assert len(body["tasks"]) > 0

    # Hour 6 on out_bangsar_01 is pre-seeded completed via MongoDB -> hydrated into prep_state
    hr6_tasks = [t for t in body["tasks"] if t["hour"] == 6]
    assert hr6_tasks and all(t["status"] == "completed" for t in hr6_tasks)

    fc_ver_before = await rds.get(fc_ver_key("chn_kopi_kawan", today_str)) or "0"
    pending_task = next(t for t in body["tasks"] if t["status"] == "pending")
    tid = pending_task["taskId"]

    patch_resp = await api_client.patch(
        f"/v1/prep/tasks/{tid}",
        headers=hdrs,
        json={
            "businessDate": today_str,
            "status": "completed",
            "actualPreppedQty": pending_task["recommendedPrepQty"] + 2,
            "idempotencyKey": "idem-checkoff-001",
        },
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["status"] == "completed"
    assert patched["actualPreppedQty"] == pending_task["recommendedPrepQty"] + 2

    # fc_ver must NOT bump on task checkoffs
    fc_ver_after = await rds.get(fc_ver_key("chn_kopi_kawan", today_str)) or "0"
    assert fc_ver_after == fc_ver_before
    assert await rds.hget(prep_state_key("chn_kopi_kawan", "out_bangsar_01", today_str), tid)

    # Subsequent GET /v1/prep/today hits cached today payload + overlays updated prep_state
    resp2 = await api_client.get(
        f"/v1/prep/today?outletId=out_bangsar_01&businessDate={today_str}",
        headers=hdrs,
    )
    assert resp2.status_code == 200
    reloaded = next(t for t in resp2.json()["tasks"] if t["taskId"] == tid)
    assert reloaded["status"] == "completed"
    assert reloaded["actualPreppedQty"] == pending_task["recommendedPrepQty"] + 2

    # Idempotent replay returns same state cleanly
    replay = await api_client.patch(
        f"/v1/prep/tasks/{tid}",
        headers=hdrs,
        json={
            "businessDate": today_str,
            "status": "skipped",
            "actualPreppedQty": 0,
            "idempotencyKey": "idem-checkoff-001",
        },
    )
    assert replay.status_code == 200
    assert replay.json()["status"] == "completed"


# --- Slice 2B: 3-Tier Stale Fallback & Forecast Explorer / Grid Tests ---
async def test_today_prep_3_tier_fallback_and_forecasts_grid(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Verify FALLBACK_PRIOR_HORIZON and FALLBACK_SHIFTED_DAY plus paginated forecasts grid."""
    db = test_env["db"]
    rds = test_env["redis"]
    hdrs = jwt_headers(test_env["settings"], chain_id="chn_kopi_kawan", role="hq_ops")
    today_str = test_env["today_str"]

    # First verify GET /v1/forecasts for days=1 and days=7
    fc_1 = await api_client.get(
        f"/v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff&startDate={today_str}&days=1",
        headers=hdrs,
    )
    assert fc_1.status_code == 200
    assert len(fc_1.json()["points"]) == 24

    fc_7 = await api_client.get(
        f"/v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff&startDate={today_str}&days=7",
        headers=hdrs,
    )
    assert fc_7.status_code == 200
    assert len(fc_7.json()["points"]) == 168

    # Verify cursor pagination on /v1/forecasts/grid
    p1 = await api_client.get(
        f"/v1/forecasts/grid?outletId=out_bangsar_01&businessDate={today_str}&limit=30",
        headers=hdrs,
    )
    assert p1.status_code == 200
    p1_json = p1.json()
    assert len(p1_json["items"]) == 30
    assert p1_json["pageInfo"]["hasMore"] is True
    cursor = p1_json["pageInfo"]["nextCursor"]
    assert cursor

    p2 = await api_client.get(
        f"/v1/forecasts/grid?outletId=out_bangsar_01&businessDate={today_str}&limit=30&cursor={cursor}",
        headers=hdrs,
    )
    assert p2.status_code == 200
    p2_json = p2.json()
    p1_keys = {(r["itemId"], r["hour"]) for r in p1_json["items"]}
    p2_keys = {(r["itemId"], r["hour"]) for r in p2_json["items"]}
    assert p1_keys.isdisjoint(p2_keys)

    # Malformed lastKey cursor payloads on /v1/forecasts/grid must return 422 INVALID_CURSOR
    bad_cursors = [
        encode_cursor({"lastKey": None}),
        encode_cursor({"lastKey": ["out_bangsar_01", "itm_curry_puff"]}),
        encode_cursor({"lastKey": "abc"}),
        encode_cursor({"lastKey": ["out_bangsar_01", "itm_curry_puff", today_str, True]}),
        encode_cursor({"lastKey": ["out_bangsar_01", "itm_curry_puff", today_str, "8"]}),
        encode_cursor({"lastKey": [123, "itm_curry_puff", today_str, 8]}),
        encode_cursor({"unexpected": "shape"}),
    ]
    for bad_cursor in bad_cursors:
        bad_resp = await api_client.get(
            f"/v1/forecasts/grid?outletId=out_bangsar_01&businessDate={today_str}&cursor={bad_cursor}",
            headers=hdrs,
        )
        assert bad_resp.status_code == 422
        assert bad_resp.json()["code"] == "INVALID_CURSOR"

    # Simulate missing today run_date: copy a prior-horizon doc with run_date < today_str
    sample_fc = await db["forecasts"].find_one(
        {"chain_id": "chn_kopi_kawan", "outlet_id": "out_bangsar_01", "target_date": today_str}
    )
    assert sample_fc is not None
    prior_doc = {k: v for k, v in sample_fc.items() if k != "_id"}
    prior_doc["run_date"] = "2020-01-01"
    prior_doc["is_active"] = False
    await db["forecasts"].delete_many(
        {
            "chain_id": "chn_kopi_kawan",
            "outlet_id": "out_bangsar_01",
            "target_date": today_str,
            "run_date": today_str,
        }
    )
    await db["forecasts"].insert_one(prior_doc)
    await rds.flushdb()

    fb1 = await api_client.get(
        f"/v1/prep/today?outletId=out_bangsar_01&businessDate={today_str}",
        headers=hdrs,
    )
    assert fb1.status_code == 200
    assert fb1.json()["isFallback"] is True
    assert fb1.json()["freshness"]["status"] == "FALLBACK_PRIOR_HORIZON"
    assert fb1.json()["freshness"]["banner"]["severity"] == "warning"

    # Simulate Tier 2 (no forecast for target_date at all -> shift prior target_date)
    await db["forecasts"].delete_many(
        {"chain_id": "chn_kopi_kawan", "outlet_id": "out_bangsar_01", "target_date": today_str}
    )
    # Insert a yesterday target_date doc so Tier 2 always finds target_date < today_str
    shifted_src = {k: v for k, v in sample_fc.items() if k != "_id"}
    shifted_src["target_date"] = "2020-01-01"
    shifted_src["run_date"] = "2020-01-01"
    await db["forecasts"].insert_one(shifted_src)
    await rds.flushdb()

    fb2 = await api_client.get(
        f"/v1/prep/today?outletId=out_bangsar_01&businessDate={today_str}",
        headers=hdrs,
    )
    assert fb2.status_code == 200
    assert fb2.json()["isFallback"] is True
    assert fb2.json()["freshness"]["status"] == "FALLBACK_SHIFTED_DAY"
