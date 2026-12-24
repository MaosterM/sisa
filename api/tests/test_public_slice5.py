"""Slice 5 unauthenticated public showcase endpoints integration tests."""

from __future__ import annotations

from httpx import AsyncClient

from tests.conftest import jwt_headers


# --- Slice 5: Unauthenticated Public Endpoints Tests ---
async def test_public_sample_forecast_and_model_card_live_db(api_client: AsyncClient) -> None:
    """Serve live seeded chn_kopi_kawan forecasts & model card without auth headers."""
    fc_resp = await api_client.get("/v1/public/sample-forecast")
    assert fc_resp.status_code == 200
    fc = fc_resp.json()
    assert fc["outletId"] == "out_bangsar_01"
    assert fc["itemId"] == "itm_curry_puff"
    assert fc["timezone"] == "Asia/Kuala_Lumpur"
    assert len(fc["points"]) == 24
    initial_cr = fc["criticalRatio"]

    # Mutate item economics via authenticated /v1/items -> public endpoint reflects live change
    await api_client.patch(
        "/v1/items/itm_curry_puff",
        headers=jwt_headers(chain_id="chn_kopi_kawan", role="hq_ops"),
        json={"sellingPriceMyr": 9.5},
    )
    fc_updated = (await api_client.get("/v1/public/sample-forecast")).json()
    assert fc_updated["criticalRatio"] != initial_cr

    mc_resp = await api_client.get("/v1/public/model-card")
    assert mc_resp.status_code == 200
    mc = mc_resp.json()
    assert mc["champion"]["modelVersionId"] == "seasonal_naive_v1.0.0"
    assert len(mc["versions"]) >= 3
    assert len(mc["folds"]) >= 2
    assert len(mc["drift"]) >= 2


# --- Tier 5 Adversarial Public Showcase Allowlist Tests ---
async def test_t5_06_public_sample_forecast_restricts_non_curated_outlets_items_and_days(
    api_client: AsyncClient,
) -> None:
    """GAP-T5-06: Unauthenticated /v1/public/sample-forecast rejects non-curated params."""
    # Exact curated showcase params return 200
    exact_ok = await api_client.get(
        "/v1/public/sample-forecast?outletId=out_bangsar_01&itemId=itm_curry_puff&days=1"
    )
    assert exact_ok.status_code == 200

    # Non-curated outlet, SKU, or multi-day window must be rejected (403)
    for query in (
        "outletId=out_ss2_05&itemId=itm_nasi_lemak&days=7",
        "outletId=out_ss2_05&itemId=itm_curry_puff&days=1",
        "outletId=out_bangsar_01&itemId=itm_nasi_lemak&days=1",
        "outletId=out_bangsar_01&itemId=itm_curry_puff&days=7",
    ):
        rejected = await api_client.get(f"/v1/public/sample-forecast?{query}")
        assert rejected.status_code == 403
        assert rejected.json()["code"] == "PUBLIC_SAMPLE_RESTRICTED"
