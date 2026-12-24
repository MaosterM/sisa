"""Slice 3 Model Lab versions, backtests, 5-gate promotion, and live re-score tests."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from httpx import AsyncClient

from app.core.time import today_myt_date
from app.db.redis import fc_ver_key
from app.services.ml_pipeline import _derive_drivers
from sisa_features.schema import FEATURE_COLUMNS
from tests.conftest import jwt_headers


# --- Slice 3: Model Registry, Backtests & Promotion Tests ---
async def test_list_models_and_backtests(api_client: AsyncClient) -> None:
    """Verify /v1/models and /v1/models/{id}/backtests expose seeded ML artifacts."""
    hdrs = jwt_headers(chain_id="chn_kopi_kawan", role="ds_admin")
    models_resp = await api_client.get("/v1/models", headers=hdrs)
    assert models_resp.status_code == 200
    payload = models_resp.json()
    assert payload["championModelId"] == "seasonal_naive_v1.0.0"
    algos = {v["algorithm"] for v in payload["versions"]}
    assert algos == {"seasonal_naive", "ets", "lgbm_quantile"}

    bt_resp = await api_client.get("/v1/models/lgbm_q_v2.5.0/backtests", headers=hdrs)
    assert bt_resp.status_code == 200
    bt = bt_resp.json()
    assert bt["modelVersionId"] == "lgbm_q_v2.5.0"
    assert len(bt["folds"]) >= 2
    assert len(bt["drift"]) >= 2
    comp_algos = {c["algorithm"] for c in bt["comparison"]}
    assert {"seasonal_naive", "lgbm_quantile"}.issubset(comp_algos)


async def test_promote_gates_reject_422_and_accept_passing_lgbm(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Block failing promotion gates with 422 PROMOTION_GATE_FAILED; promote passing LGBM."""
    db = test_env["db"]
    rds = test_env["redis"]
    today_str = test_env["today_str"]
    hdrs = jwt_headers(test_env["settings"], chain_id="chn_kopi_kawan", role="ds_admin")

    # Configure failing ETS challenger violating pinball, wape, bias, coverage_80, and slice_guard
    await db["model_versions"].update_one(
        {"chain_id": "__global__", "model_version_id": "ets_mstl_v1.4.0"},
        {
            "$set": {
                "wape": 0.95,
                "bias": 0.12,
                "pinball_loss": 99.0,
                "metrics_detail": {
                    "pinball_p10": 50.0,
                    "pinball_p50": 99.0,
                    "pinball_p90": 60.0,
                    "coverage_80": 0.55,
                },
            }
        },
    )
    fail_resp = await api_client.post("/v1/models/ets_mstl_v1.4.0/promote", headers=hdrs)
    assert fail_resp.status_code == 422
    fail_body = fail_resp.json()
    assert fail_body["code"] == "PROMOTION_GATE_FAILED"
    failed_gate_ids = {g["gateId"] for g in fail_body["failedGates"] if not g["passed"]}
    assert {"pinball", "wape", "bias", "coverage_80", "slice_guard"}.issubset(failed_gate_ids)

    # Configure LightGBM challenger passing all 5 gates against SeasonalNaive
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

    fc_ver_before = await rds.get(fc_ver_key("chn_kopi_kawan", today_str))
    ok_resp = await api_client.post("/v1/models/lgbm_q_v2.5.0/promote", headers=hdrs)
    assert ok_resp.status_code == 200
    ok_body = ok_resp.json()
    assert ok_body["championModelId"] == "lgbm_q_v2.5.0"

    # Single-champion invariant in DB for caller.chain_id
    champs = (
        await db["model_versions"]
        .find({"chain_id": "chn_kopi_kawan", "status": "champion"})
        .to_list(length=10)
    )
    assert len(champs) == 1
    assert champs[0]["model_version_id"] == "lgbm_q_v2.5.0"

    # fc_ver bumped & forecasts re-scored with promoted LightGBM model
    fc_ver_after = await rds.get(fc_ver_key("chn_kopi_kawan", today_str))
    assert fc_ver_after is not None and fc_ver_after != fc_ver_before

    fc_after = await api_client.get(
        f"/v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff&startDate={today_str}&days=1",
        headers=hdrs,
    )
    assert fc_after.status_code == 200
    assert fc_after.json()["modelVersionId"] == "lgbm_q_v2.5.0"


async def test_trigger_chain_backtest_runs_live_sisa_ml(api_client: AsyncClient) -> None:
    """Verify POST /v1/models/backtest executes genuine sisa_ml backtesting on chain sales."""
    hdrs = jwt_headers(chain_id="chn_mamak_maju", role="ds_admin")
    resp = await api_client.post("/v1/models/backtest", headers=hdrs, json={"nFolds": 2})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "completed"
    assert body["championModelId"]


async def test_promote_invalidates_tomorrow_forecasts_and_prep_today_caches(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Verify promote_model bumps fc_ver across today+1..today+6 so tomorrow caches invalidate."""
    db = test_env["db"]
    rds = test_env["redis"]
    hdrs = jwt_headers(test_env["settings"], chain_id="chn_kopi_kawan", role="ds_admin")
    hq_hdrs = jwt_headers(test_env["settings"], chain_id="chn_kopi_kawan", role="hq_ops")
    tomorrow_str = (today_myt_date() + timedelta(days=1)).isoformat()

    # Warm Redis caches for tomorrow before promotion
    fc_before = await api_client.get(
        f"/v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff&startDate={tomorrow_str}&days=1",
        headers=hdrs,
    )
    assert fc_before.status_code == 200
    assert fc_before.json()["modelVersionId"] == "seasonal_naive_v1.0.0"

    prep_before = await api_client.get(
        f"/v1/prep/today?outletId=out_bangsar_01&businessDate={tomorrow_str}",
        headers=hq_hdrs,
    )
    assert prep_before.status_code == 200
    assert prep_before.json()["modelVersionId"] == "seasonal_naive_v1.0.0"

    tmrw_ver_before = await rds.get(fc_ver_key("chn_kopi_kawan", tomorrow_str))

    # Configure LightGBM challenger to pass all 5 gates and promote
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

    promote_resp = await api_client.post("/v1/models/lgbm_q_v2.5.0/promote", headers=hdrs)
    assert promote_resp.status_code == 200
    assert promote_resp.json()["championModelId"] == "lgbm_q_v2.5.0"

    tmrw_ver_after = await rds.get(fc_ver_key("chn_kopi_kawan", tomorrow_str))
    assert tmrw_ver_after is not None and tmrw_ver_after != tmrw_ver_before

    # Both /v1/forecasts and /v1/prep/today for tomorrow must immediately reflect new champion
    fc_after = await api_client.get(
        f"/v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff&startDate={tomorrow_str}&days=1",
        headers=hdrs,
    )
    assert fc_after.status_code == 200
    assert fc_after.json()["modelVersionId"] == "lgbm_q_v2.5.0"

    prep_after = await api_client.get(
        f"/v1/prep/today?outletId=out_bangsar_01&businessDate={tomorrow_str}",
        headers=hq_hdrs,
    )
    assert prep_after.status_code == 200
    assert prep_after.json()["modelVersionId"] == "lgbm_q_v2.5.0"


def test_derive_drivers_uses_real_sisa_features_columns() -> None:
    """Verify _derive_drivers emits drivers from real sisa_features schema columns."""
    expected_cols = {
        "hour_of_day",
        "is_buka_puasa_peak",
        "is_pre_buka_tapau_surge",
        "is_ramadan_daytime_fast",
        "is_national_holiday",
        "is_state_holiday",
        "is_weekend",
        "is_heavy_rain",
        "is_rain",
        "is_school_holiday",
        "is_payday_window",
    }
    assert expected_cols.issubset(set(FEATURE_COLUMNS))

    assert _derive_drivers(
        {
            "hour_of_day": 19,
            "is_buka_puasa_peak": 1,
            "is_national_holiday": 1,
            "is_heavy_rain": 1,
        }
    ) == ["Ramadan Buka Puasa", "Public Holiday", "Heavy Rain"]

    assert _derive_drivers(
        {
            "hour_of_day": 8,
            "is_state_holiday": 1,
            "is_rain": 1,
        }
    ) == ["Morning Rush", "Public Holiday", "Light Rain"]

    assert _derive_drivers(
        {
            "hour_of_day": 17,
            "is_pre_buka_tapau_surge": 1,
            "is_weekend": 1,
            "is_school_holiday": 1,
        }
    ) == ["Ramadan Tapau Surge", "Weekend Surge", "School Holiday"]

    assert _derive_drivers({"hour_of_day": 10, "is_payday_window": 1}) == ["Payday Window"]
    assert _derive_drivers({"hour_of_day": 10}) == ["Baseline Service"]


async def test_concurrent_global_scope_promote_no_500_and_single_champion(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Verify concurrent POST /v1/models/{id}/promote on __global__ scope returns no 500s."""
    db = test_env["db"]
    hdrs = jwt_headers(test_env["settings"], chain_id="chn_kopi_kawan", role="ds_admin")

    # Confirm tenant starts in __global__ scope with no chain-specific model_versions rows
    assert await db["model_versions"].count_documents({"chain_id": "chn_kopi_kawan"}) == 0

    # Configure LightGBM challenger in __global__ to pass all 5 promotion gates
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

    # Fire two concurrent promote requests against the fresh __global__-scoped chain
    responses = await asyncio.gather(
        api_client.post("/v1/models/lgbm_q_v2.5.0/promote", headers=hdrs),
        api_client.post("/v1/models/lgbm_q_v2.5.0/promote", headers=hdrs),
    )
    statuses = {r.status_code for r in responses}
    assert statuses <= {200, 409}, f"Unexpected status codes: {[r.status_code for r in responses]}"
    assert any(r.status_code == 200 for r in responses)
    for r in responses:
        if r.status_code == 200:
            assert r.json()["championModelId"] == "lgbm_q_v2.5.0"

    # Single-champion invariant in tenant scope and zero leakage into __global__
    tenant_champs = (
        await db["model_versions"]
        .find({"chain_id": "chn_kopi_kawan", "status": "champion"})
        .to_list(length=10)
    )
    assert len(tenant_champs) == 1
    assert tenant_champs[0]["model_version_id"] == "lgbm_q_v2.5.0"

    global_champ = await db["model_versions"].find_one(
        {"chain_id": "__global__", "status": "champion"}
    )
    assert global_champ is not None
    assert global_champ["model_version_id"] == "seasonal_naive_v1.0.0"

    # Also verify two distinct passing challengers racing from __global__ on a second chain
    lgbm_doc = await db["model_versions"].find_one(
        {"chain_id": "__global__", "model_version_id": "lgbm_q_v2.5.0"}
    )
    assert lgbm_doc is not None
    cand_doc = {k: v for k, v in lgbm_doc.items() if k != "_id"}
    cand_doc["model_version_id"] = "lgbm_q_v2.6.0"
    await db["model_versions"].insert_one(cand_doc)

    mamak_hdrs = jwt_headers(test_env["settings"], chain_id="chn_mamak_maju", role="ds_admin")
    assert await db["model_versions"].count_documents({"chain_id": "chn_mamak_maju"}) == 0
    race_responses = await asyncio.gather(
        api_client.post("/v1/models/lgbm_q_v2.5.0/promote", headers=mamak_hdrs),
        api_client.post("/v1/models/lgbm_q_v2.6.0/promote", headers=mamak_hdrs),
    )
    race_statuses = {r.status_code for r in race_responses}
    assert race_statuses <= {200, 409}, (
        f"Unexpected cross-candidate race statuses: {[r.status_code for r in race_responses]}"
    )
    assert any(r.status_code == 200 for r in race_responses)
    mamak_champs = (
        await db["model_versions"]
        .find({"chain_id": "chn_mamak_maju", "status": "champion"})
        .to_list(length=10)
    )
    assert len(mamak_champs) == 1

    # Verify concurrent GET /v1/models + GET /backtests never observe half-cloned tenant docs
    fresh_hdrs = jwt_headers(
        test_env["settings"], chain_id="chn_concurrent_read_test", role="ds_admin"
    )
    assert await db["model_versions"].count_documents({"chain_id": "chn_concurrent_read_test"}) == 0
    mixed_responses = await asyncio.gather(
        api_client.post("/v1/models/lgbm_q_v2.5.0/promote", headers=fresh_hdrs),
        api_client.get("/v1/models", headers=fresh_hdrs),
        api_client.get("/v1/models/lgbm_q_v2.5.0/backtests", headers=fresh_hdrs),
        api_client.post("/v1/models/lgbm_q_v2.5.0/promote", headers=fresh_hdrs),
    )
    for mr in mixed_responses:
        assert mr.status_code in {200, 409}, f"Unexpected status {mr.status_code}: {mr.text}"
    list_body = mixed_responses[1].json()
    assert len(list_body["versions"]) >= 3
    assert any(v["modelVersionId"] == "lgbm_q_v2.5.0" for v in list_body["versions"])
    assert mixed_responses[2].json()["modelVersionId"] == "lgbm_q_v2.5.0"
