# Tier 1 E2E Tests: 3-Stage ML Models & Backtest + MLflow (#4) and Newsvendor Decision Layer (#5).

from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pymongo.database import Database

from conftest import E2EConfig
from helpers.http_client import SisaApiClient
from helpers.newsvendor_oracle import compute_newsvendor_metrics, interpolate_newsvendor_qty
from helpers.schemas import (
    ForecastSeriesResponseModel,
    MenuItemModel,
    MenuItemPageModel,
    ModelBacktestsResponseModel,
    ModelListResponseModel,
    assert_no_snake_case_keys,
)

# =============================================================================
# Feature #4: 3-Stage ML Models & Rolling-Origin Backtest + MLflow
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.ml
def test_t1_f04_01_three_stage_model_progression_registered(api_client: SisaApiClient) -> None:
    """T1-F04-01: seasonal_naive, ets, and lgbm_quantile are registered with exactly 1 champion."""
    res = api_client.get_models()
    assert res.status_code == 200, res.response.text
    payload = res.json()
    assert_no_snake_case_keys(payload)
    models = ModelListResponseModel.model_validate(payload)

    algos = {v.algorithm for v in models.versions}
    assert {"seasonal_naive", "ets", "lgbm_quantile"}.issubset(algos)

    champions = [v for v in models.versions if v.status == "champion"]
    assert len(champions) == 1
    assert champions[0].modelVersionId == models.championModelId


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f04_02_quantile_monotonicity_and_non_negativity(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F04-02: All 168 hourly points satisfy 0 <= P10 <= P50 <= P90."""
    res = api_client.get_forecasts(
        "out_bangsar_01",
        "itm_curry_puff",
        start_date=today_myt,
        days=7,
    )
    assert res.status_code == 200, res.response.text
    series = ForecastSeriesResponseModel.model_validate(res.json())
    assert len(series.points) == 168
    for pt in series.points:
        assert 0.0 <= pt.p10 <= pt.p50 <= pt.p90


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f04_03_rolling_origin_backtest_metrics(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
) -> None:
    """T1-F04-03: 4-8 rolling-origin folds with finite 3-model metrics and aligned drift points."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    lgbm = next(v for v in models.versions if v.algorithm == "lgbm_quantile")

    # Backtests endpoint requires ds_admin role
    bt_res = ds_client_a.get_model_backtests(lgbm.modelVersionId)
    assert bt_res.status_code == 200, bt_res.response.text
    bt_json = bt_res.json()
    assert_no_snake_case_keys(bt_json)
    bt = ModelBacktestsResponseModel.model_validate(bt_json)

    assert 4 <= len(bt.folds) <= 8
    assert len(bt.drift) == len(bt.folds)
    for fold in bt.folds:
        for metric_val in (
            fold.seasonalNaiveWape,
            fold.etsWape,
            fold.lgbmWape,
            fold.seasonalNaivePinball,
            fold.etsPinball,
            fold.lgbmPinball,
        ):
            assert math.isfinite(metric_val) and metric_val > 0.0
        assert 0.0 <= fold.coverage80 <= 1.0


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f04_04_mlflow_run_and_metric_linkage(
    api_client: SisaApiClient,
    mlflow_client: httpx.Client,
) -> None:
    """T1-F04-04: MLflow runs are FINISHED and logged metrics match /v1/models within tolerance."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    for mv in models.versions:
        run_resp = mlflow_client.get(
            "/api/2.0/mlflow/runs/get",
            params={"run_id": mv.mlflowRunId},
        )
        assert run_resp.status_code == 200, run_resp.text
        run_obj = run_resp.json()["run"]
        assert run_obj["info"]["status"] == "FINISHED"

        metrics_map = {m["key"]: float(m["value"]) for m in run_obj["data"].get("metrics", [])}
        assert "wape" in metrics_map
        assert "pinball_loss" in metrics_map
        assert metrics_map["wape"] == pytest.approx(mv.wape, abs=1e-3)
        assert metrics_map["pinball_loss"] == pytest.approx(mv.pinballLoss, abs=1e-3)


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f04_05_non_hardcoded_live_computed_outputs(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
    today_myt_date: Any,
) -> None:
    """T1-F04-05: Different outlets/items produce distinct quantiles and match real prior-week sales."""
    res_bg = api_client.get_forecasts(
        "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
    )
    res_kb = api_client.get_forecasts("out_kb_04", "itm_kopi_o", start_date=today_myt, days=1)
    assert res_bg.status_code == 200 and res_kb.status_code == 200

    s_bg = ForecastSeriesResponseModel.model_validate(res_bg.json())
    s_kb = ForecastSeriesResponseModel.model_validate(res_kb.json())
    bg_curve = [pt.p50 for pt in s_bg.points]
    kb_curve = [pt.p50 for pt in s_kb.points]
    assert bg_curve != kb_curve, "Expected distinct computed P50 curves across outlet/item pairs"

    # Cross-check hour 08 lastWeekActual against MongoDB sales 7 days prior.
    last_week_date = (today_myt_date - timedelta(days=7)).isoformat()
    sales_docs = list(
        mongo_db["sales"].find(
            {
                "meta.chain_id": e2e_config.chain_id,
                "meta.outlet_id": "out_bangsar_01",
                "meta.item_id": "itm_curry_puff",
                "business_date": last_week_date,
                "hour_myt": 8,
            },
        ),
    )
    pt_8 = next(pt for pt in s_bg.points if pt.hour == 8)
    if sales_docs and pt_8.lastWeekActual is not None:
        expected_lw = max(0, sum(d.get("units_sold", 0) for d in sales_docs))
        assert pt_8.lastWeekActual == pytest.approx(expected_lw, abs=1.0)


# =============================================================================
# Feature #5: Newsvendor Cu / (Cu + Co) Decision Layer
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
def test_t1_f05_01_exact_cu_co_cr_calculation(api_client: SisaApiClient) -> None:
    """T1-F05-01: Verify Karipap (3.50 / 1.10) computes Cu=2.40, Co=1.10, CR=0.6857."""
    items = MenuItemPageModel.model_validate(api_client.get_items(limit=50).json()).items
    karipap = next(it for it in items if it.itemId == "itm_curry_puff")
    oracle = compute_newsvendor_metrics(
        karipap.sellingPriceMyr,
        karipap.unitCostMyr,
        karipap.disposalCostMyr,
        karipap.salvageValueMyr,
    )
    assert karipap.marginCuMyr == pytest.approx(oracle.cu, abs=1e-2)
    assert karipap.wasteCostCoMyr == pytest.approx(oracle.co, abs=1e-2)
    assert karipap.criticalRatio == pytest.approx(oracle.critical_ratio, abs=1e-3)


@pytest.mark.tier1
def test_t1_f05_02_piecewise_linear_q_star_matches_oracle_batch_1(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F05-02: For shelfLifeHours=1 & batchSize=1, recommendedPrepQty matches oracle per hour."""
    fc_res = api_client.get_forecasts(
        "out_bangsar_01",
        "itm_curry_puff",
        start_date=today_myt,
        days=1,
    )
    assert fc_res.status_code == 200
    series = ForecastSeriesResponseModel.model_validate(fc_res.json())
    for pt in series.points:
        expected = interpolate_newsvendor_qty(
            pt.p10,
            pt.p50,
            pt.p90,
            series.criticalRatio,
            batch_size=1,
        )
        assert pt.recommendedPrepQty == expected, (
            f"Hour {pt.hour}: expected Q*={expected}, got {pt.recommendedPrepQty}"
        )


@pytest.mark.tier1
def test_t1_f05_03_high_cr_safety_buffer_above_p50(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F05-03: High-margin item (itm_kopi_o, CR > 0.50) sets Q* >= round(P50) when P90 > P50."""
    fc_res = api_client.get_forecasts(
        "out_bangsar_01",
        "itm_kopi_o",
        start_date=today_myt,
        days=1,
    )
    assert fc_res.status_code == 200
    series = ForecastSeriesResponseModel.model_validate(fc_res.json())
    assert series.criticalRatio > 0.50
    checked = 0
    for pt in series.points:
        if pt.p90 > pt.p50 and pt.p50 > 0:
            checked += 1
            assert pt.recommendedPrepQty >= round(pt.p50)
    assert checked > 0


@pytest.mark.tier1
def test_t1_f05_04_batch_size_rounding_for_tray_items(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F05-04: Tray items (itm_egg_tart batch=12, itm_nasi_lemak batch=5) emit multiples of batchSize."""
    items_map = {
        it.itemId: it
        for it in MenuItemPageModel.model_validate(api_client.get_items(limit=50).json()).items
    }
    for item_id in ("itm_egg_tart", "itm_nasi_lemak"):
        batch_size = items_map[item_id].batchSize
        assert batch_size > 1
        fc_res = api_client.get_forecasts("out_bangsar_01", item_id, start_date=today_myt, days=1)
        assert fc_res.status_code == 200
        series = ForecastSeriesResponseModel.model_validate(fc_res.json())
        for pt in series.points:
            assert pt.recommendedPrepQty % batch_size == 0


@pytest.mark.tier1
def test_t1_f05_05_outlet_specific_override_cr_and_batch_size(
    api_client: SisaApiClient,
    restore_item_state: Any,
    today_myt: str,
) -> None:
    """T1-F05-05: Outlet override updates CR & batchSize for out_gtown_02 without changing out_bangsar_01."""
    restore_item_state("itm_curry_puff")

    patch_res = api_client.patch_item(
        "itm_curry_puff",
        {
            "outletOverrides": {
                "out_gtown_02": {
                    "sellingPriceMyr": 4.20,
                    "batchSize": 6,
                },
            },
        },
    )
    assert patch_res.status_code == 200, patch_res.response.text
    MenuItemModel.model_validate(patch_res.json())

    gt_fc = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_gtown_02", "itm_curry_puff", start_date=today_myt, days=1
        ).json(),
    )
    bg_fc = ForecastSeriesResponseModel.model_validate(
        api_client.get_forecasts(
            "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
        ).json(),
    )

    # Cu = 4.20 - 1.10 = 3.10, Co = 1.10 -> CR = 3.10 / 4.20 = 0.7381
    assert gt_fc.criticalRatio == pytest.approx(0.7381, abs=1e-3)
    assert all(pt.recommendedPrepQty % 6 == 0 for pt in gt_fc.points)
    assert bg_fc.criticalRatio == pytest.approx(0.6857, abs=1e-3)
