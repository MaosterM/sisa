"""Slice 5 unauthenticated public showcase endpoints integration tests."""

from __future__ import annotations

from httpx import AsyncClient
from tests.conftest import chain_headers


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
        headers=chain_headers("chn_kopi_kawan"),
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
