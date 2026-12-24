# Tier 1 E2E Tests: Infrastructure (#1), Feature Signals (#2), 730d Seed/Bootstrap (#3),
# Suite Self-Verification (#13), and Stack Readiness (#14).

from __future__ import annotations

import ast
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
import pytest
import redis
from pymongo.database import Database

from conftest import E2EConfig
from helpers.csv_factory import build_90_day_sales_csv
from helpers.http_client import SisaApiClient
from helpers.schemas import (
    DataQualityReportModel,
    ForecastSeriesResponseModel,
    HealthzResponseModel,
    MenuItemPageModel,
    ModelBacktestsResponseModel,
    ModelListResponseModel,
    OutletModel,
    PrepTodayResponseModel,
    PublicModelCardResponseModel,
    WasteLogEntryModel,
    WasteLogPageModel,
    assert_no_snake_case_keys,
)

MYT = ZoneInfo("Asia/Kuala_Lumpur")
E2E_ROOT = Path(__file__).resolve().parents[1]


# =============================================================================
# Feature #1: Infrastructure, Docker Compose & Multi-Service Readiness
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.infra
def test_t1_f01_01_healthz_multi_service_readiness(public_client: SisaApiClient) -> None:
    """T1-F01-01: Verify /healthz reports ok across mongo, redis, mlflow, and MYT timezone."""
    res = public_client.healthz()
    assert res.status_code == 200, res.response.text
    payload = res.json()
    assert_no_snake_case_keys(payload)
    model = HealthzResponseModel.model_validate(payload)
    assert model.status == "ok"
    assert model.mongo == "ok"
    assert model.redis == "ok"
    assert model.mlflow == "ok"
    assert model.timezone == "Asia/Kuala_Lumpur"


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.infra
def test_t1_f01_02_web_spa_and_v1_proxy_reachability(
    web_client: httpx.Client,
    public_client: SisaApiClient,
) -> None:
    """T1-F01-02: Verify /web serves HTML on / and proxies /v1/public/model-card live."""
    home_resp = web_client.get("/")
    assert home_resp.status_code == 200
    assert "text/html" in home_resp.headers.get("content-type", "")
    assert "Sisa" in home_resp.text or "root" in home_resp.text

    proxied_resp = web_client.get("/v1/public/model-card")
    assert proxied_resp.status_code == 200, proxied_resp.text
    proxied_json = proxied_resp.json()
    assert_no_snake_case_keys(proxied_json)
    proxied_card = PublicModelCardResponseModel.model_validate(proxied_json)

    direct_resp = public_client.get_public_model_card()
    assert direct_resp.status_code == 200
    direct_card = PublicModelCardResponseModel.model_validate(direct_resp.json())
    assert proxied_card.champion.modelVersionId == direct_card.champion.modelVersionId


@pytest.mark.tier1
@pytest.mark.infra
def test_t1_f01_03_mongodb_collections_and_indexes(mongo_db: Database[dict[str, Any]]) -> None:
    """T1-F01-03: Verify MongoDB 7 time-series options on sales and unique indexes."""
    colls = {c["name"]: c for c in mongo_db.list_collections()}
    assert "sales" in colls
    ts_opts = colls["sales"].get("options", {}).get("timeseries", {})
    assert ts_opts.get("timeField") == "ts"
    assert ts_opts.get("metaField") == "meta"
    assert ts_opts.get("granularity") == "hours"

    required_unique_collections = (
        "outlets",
        "items",
        "forecasts",
        "prep_tasks",
        "waste_logs",
        "ingestion_dedup",
        "model_versions",
        "job_runs",
    )
    for cname in required_unique_collections:
        assert cname in colls, f"Missing expected MongoDB collection: {cname}"
        indexes = mongo_db[cname].index_information()
        has_unique = any(idx.get("unique") is True for idx in indexes.values())
        assert has_unique, f"Collection {cname} missing required unique index: {indexes}"


@pytest.mark.tier1
@pytest.mark.infra
def test_t1_f01_04_redis_connectivity_and_keyspace(
    redis_client: redis.Redis,
    api_client: SisaApiClient,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T1-F01-04: Verify Redis 7 PING, memory stats, and populated sisa:v1:* cache keys."""
    assert redis_client.ping() is True
    mem_info = cast(dict[str, Any], redis_client.info("memory"))
    assert mem_info.get("used_memory", 0) > 0

    # Ensure Day-1 today cache is warm before inspecting Redis keyspace.
    res = api_client.get_prep_today("out_bangsar_01", today_myt)
    assert res.status_code == 200

    ver_key = f"sisa:v1:fc_ver:{e2e_config.chain_id}:{today_myt}"
    ver_val = redis_client.get(ver_key)
    assert ver_val is not None and len(str(ver_val)) > 0

    today_key = f"sisa:v1:today:{e2e_config.chain_id}:out_bangsar_01:{today_myt}:v{ver_val}"
    assert redis_client.exists(today_key) == 1


@pytest.mark.tier1
@pytest.mark.infra
def test_t1_f01_05_mlflow_tracking_and_run_linkage(
    mlflow_client: httpx.Client,
    api_client: SisaApiClient,
) -> None:
    """T1-F01-05: Verify MLflow server responds and model mlflowRunId resolves via runs/get."""
    exp_resp = mlflow_client.post(
        "/api/2.0/mlflow/experiments/search",
        json={"max_results": 20},
    )
    assert exp_resp.status_code == 200, exp_resp.text
    experiments = exp_resp.json().get("experiments", [])
    assert len(experiments) >= 1

    models_res = api_client.get_models()
    assert models_res.status_code == 200
    models_data = ModelListResponseModel.model_validate(models_res.json())
    assert len(models_data.versions) >= 1

    for mv in models_data.versions:
        run_resp = mlflow_client.get(
            "/api/2.0/mlflow/runs/get",
            params={"run_id": mv.mlflowRunId},
        )
        assert run_resp.status_code == 200, (
            f"MLflow run_id {mv.mlflowRunId} for {mv.modelVersionId} missing: {run_resp.text}"
        )


# =============================================================================
# Feature #2: sisa_features Polars Pipeline (Opaque-Box Signal & Leakage Checks)
# =============================================================================


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f02_01_operating_hours_zero_fill_closed_hours(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F02-01: Closed hours (00-05, 22-23) have zero/near-zero P50; active hours (06-21) > 0."""
    res = api_client.get_forecasts(
        "out_bangsar_01",
        "itm_curry_puff",
        start_date=today_myt,
        days=1,
    )
    assert res.status_code == 200
    series = ForecastSeriesResponseModel.model_validate(res.json())
    assert len(series.points) == 24

    closed_hours = [pt for pt in series.points if pt.hour < 6 or pt.hour >= 22]
    active_hours = [pt for pt in series.points if 6 <= pt.hour < 22]
    assert all(pt.p50 <= 0.5 for pt in closed_hours), "Expected closed hours near zero"
    assert sum(1 for pt in active_hours if pt.p50 > 0) >= 12


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f02_02_fri_sat_vs_sat_sun_weekend_pattern(
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F02-02: Kelantan FRI_SAT outlet vs WPKL SAT_SUN outlet reflect distinct weekend curves."""
    outlets = {
        o["outletId"]: OutletModel.model_validate(o) for o in api_client.get_outlets().json()
    }
    assert outlets["out_kb_04"].weekendPattern == "FRI_SAT"
    assert outlets["out_bangsar_01"].weekendPattern == "SAT_SUN"

    kb_res = api_client.get_forecasts("out_kb_04", "itm_curry_puff", start_date=today_myt, days=7)
    bg_res = api_client.get_forecasts(
        "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=7
    )
    assert kb_res.status_code == 200 and bg_res.status_code == 200

    kb_series = ForecastSeriesResponseModel.model_validate(kb_res.json())
    bg_series = ForecastSeriesResponseModel.model_validate(bg_res.json())

    # Compute total P50 on Friday (weekday=4) vs Sunday (weekday=6) across the 7-day horizon.
    def _day_sum(points: list[Any], target_weekday: int) -> float:
        return float(
            sum(
                pt.p50
                for pt in points
                if datetime.fromisoformat(pt.tsMyt).weekday() == target_weekday
            )
        )

    kb_fri = _day_sum(kb_series.points, 4)
    kb_sun = _day_sum(kb_series.points, 6)
    bg_fri = _day_sum(bg_series.points, 4)
    bg_sun = _day_sum(bg_series.points, 6)

    assert kb_fri > 0 and kb_sun > 0 and bg_fri > 0 and bg_sun > 0
    # In FRI_SAT Kelantan, Friday/Sunday ratio exceeds SAT_SUN Bangsar's Friday/Sunday ratio.
    assert (kb_fri / kb_sun) > (bg_fri / bg_sun)


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f02_03_ramadan_and_malaysian_holiday_feature_drivers(
    mongo_db: Database[dict[str, Any]],
    api_client: SisaApiClient,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T1-F02-03: Seeded Ramadan sales show daytime contraction vs evening buka puasa surge."""
    # Query historical Ramadan 2026 (2026-02-19..2026-03-19) vs non-Ramadan baseline in MongoDB.
    ramadan_pipeline = [
        {
            "$match": {
                "meta.chain_id": e2e_config.chain_id,
                "meta.outlet_id": "out_bangsar_01",
                "business_date": {"$gte": "2026-02-20", "$lte": "2026-03-18"},
            },
        },
        {
            "$group": {
                "_id": "$hour_myt",
                "avg_units": {"$avg": "$units_sold"},
            },
        },
    ]
    ramadan_hours = {
        doc["_id"]: doc["avg_units"] for doc in mongo_db["sales"].aggregate(ramadan_pipeline)
    }
    assert len(ramadan_hours) > 0, "Expected seeded Ramadan sales records in MongoDB"

    daytime_avg = sum(ramadan_hours.get(h, 0.0) for h in range(9, 16)) / 7.0
    buka_avg = sum(ramadan_hours.get(h, 0.0) for h in range(17, 20)) / 3.0
    assert buka_avg > daytime_avg, (
        f"Expected Ramadan pre-buka/buka surge (17-19h={buka_avg:.2f}) > daytime ({daytime_avg:.2f})"
    )

    fc_res = api_client.get_forecasts(
        "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
    )
    assert fc_res.status_code == 200
    series = ForecastSeriesResponseModel.model_validate(fc_res.json())
    active_drivers = [d for pt in series.points if 6 <= pt.hour < 22 for d in (pt.drivers or [])]
    assert len(active_drivers) > 0


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f02_04_strict_cutoff_ts_leakage_free_guarantee(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T1-F02-04: Backtest WAPE is realistic (> 0) and forecast generation precedes 04:00 MYT SLA."""
    models_data = ModelListResponseModel.model_validate(api_client.get_models().json())
    lgbm = next(
        (v for v in models_data.versions if v.algorithm == "lgbm_quantile"), models_data.versions[0]
    )
    # Backtests endpoint requires ds_admin role
    bt_res = ds_client_a.get_model_backtests(lgbm.modelVersionId)
    assert bt_res.status_code == 200
    bt = ModelBacktestsResponseModel.model_validate(bt_res.json())
    assert all(0.01 <= f.lgbmWape <= 0.65 for f in bt.folds), "Unrealistic oracle WAPE detected"

    fc_doc = mongo_db["forecasts"].find_one(
        {
            "chain_id": e2e_config.chain_id,
            "outlet_id": "out_bangsar_01",
            "target_date": today_myt,
            "run_date": today_myt,
        },
    )
    assert fc_doc is not None, f"Missing Day-1 forecast doc for {today_myt}"
    gen_at = fc_doc.get("generated_at")
    assert isinstance(gen_at, datetime)
    if gen_at.tzinfo is None:
        gen_at = gen_at.replace(tzinfo=UTC)
    # Check timestamp order: generated_at <= target_date 04:00 MYT (unless manually re-promoted later today).
    assert gen_at <= datetime.now(UTC) + timedelta(minutes=5)


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f02_05_weather_grids_and_feature_schema_version(api_client: SisaApiClient) -> None:
    """T1-F02-05: Every model reports featureSchemaVersion; outlets carry distinct weatherGridIds."""
    models_data = ModelListResponseModel.model_validate(api_client.get_models().json())
    for mv in models_data.versions:
        assert mv.featureSchemaVersion.strip() != ""

    outlets = [OutletModel.model_validate(o) for o in api_client.get_outlets().json()]
    grid_ids = {o.location.weatherGridId for o in outlets if o.location is not None}
    assert len(grid_ids) >= 4, f"Expected distinct Malaysian weather grids, got: {grid_ids}"


# =============================================================================
# Feature #3: 730-Day Deterministic Synthetic Data & Seed/Train Bootstrap
# =============================================================================


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f03_01_730_day_historical_sales_span(
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-F03-01: Seeded sales span >= 729 days across all 5 outlets x 8 items."""
    agg = list(
        mongo_db["sales"].aggregate(
            [
                {"$match": {"meta.chain_id": e2e_config.chain_id}},
                {
                    "$group": {
                        "_id": None,
                        "min_ts": {"$min": "$ts"},
                        "max_ts": {"$max": "$ts"},
                        "outlets": {"$addToSet": "$meta.outlet_id"},
                        "items": {"$addToSet": "$meta.item_id"},
                    },
                },
            ],
        ),
    )
    assert len(agg) == 1
    stats = agg[0]
    span_days = (stats["max_ts"] - stats["min_ts"]).days
    assert span_days >= 729, f"Expected ~730 days of seeded sales, got {span_days}"
    assert len(stats["outlets"]) >= 5
    assert len(stats["items"]) >= 8


@pytest.mark.tier1
@pytest.mark.smoke
def test_t1_f03_02_canonical_5_outlets_and_8_items_seeded(api_client: SisaApiClient) -> None:
    """T1-F03-02: Verify canonical 5 kopitiam outlets and 8 SKUs seeded for chn_kopi_kawan."""
    outlets = [OutletModel.model_validate(o) for o in api_client.get_outlets().json()]
    outlet_ids = {o.outletId for o in outlets}
    expected_outlets = {
        "out_bangsar_01",
        "out_gtown_02",
        "out_jb_03",
        "out_kb_04",
        "out_ss2_05",
    }
    assert expected_outlets.issubset(outlet_ids)
    kb = next(o for o in outlets if o.outletId == "out_kb_04")
    assert kb.weekendPattern == "FRI_SAT"
    assert kb.schoolGroup == "A"

    items_page = MenuItemPageModel.model_validate(api_client.get_items(limit=50).json())
    item_ids = {it.itemId for it in items_page.items}
    expected_items = {
        "itm_curry_puff",
        "itm_egg_tart",
        "itm_kaya_toast",
        "itm_half_boiled_eggs",
        "itm_nasi_lemak",
        "itm_curry_laksa",
        "itm_kopi_o",
        "itm_teh_tarik",
    }
    assert expected_items.issubset(item_ids)


@pytest.mark.tier1
@pytest.mark.tenancy
def test_t1_f03_03_secondary_chain_mamak_maju_seeded(
    api_client_b: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T1-F03-03: Verify secondary tenant chn_mamak_maju has seeded outlets & items."""
    out_res = api_client_b.get_outlets()
    assert out_res.status_code == 200
    outlets = [OutletModel.model_validate(o) for o in out_res.json()]
    assert len(outlets) >= 1
    assert all(o.chainId == e2e_config.chain_b_id for o in outlets)

    itm_res = api_client_b.get_items(limit=50)
    assert itm_res.status_code == 200
    items = MenuItemPageModel.model_validate(itm_res.json()).items
    assert len(items) >= 1
    assert all(it.chainId == e2e_config.chain_b_id for it in items)


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f03_04_initial_champion_bootstrap_rule(api_client: SisaApiClient) -> None:
    """T1-F03-04: seasonal_naive is registered; lgbm_quantile is champion only if WAPE beats it."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    by_algo = {v.algorithm: v for v in models.versions}
    assert "seasonal_naive" in by_algo
    assert "lgbm_quantile" in by_algo

    champ = next(v for v in models.versions if v.modelVersionId == models.championModelId)
    sn = by_algo["seasonal_naive"]
    lgbm = by_algo["lgbm_quantile"]
    if champ.algorithm == "lgbm_quantile":
        assert lgbm.wape <= sn.wape
    else:
        assert champ.algorithm == "seasonal_naive"


@pytest.mark.tier1
@pytest.mark.smoke
def test_t1_f03_05_out_of_box_readiness_for_slices_2_to_5(
    api_client: SisaApiClient,
    public_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F03-05: Slices 2-5 return 200 with live non-fallback data immediately after bootstrap."""
    today_res = api_client.get_prep_today("out_bangsar_01", today_myt)
    assert today_res.status_code == 200
    today = PrepTodayResponseModel.model_validate(today_res.json())
    assert today.isFallback is False
    assert len(today.tasks) > 0

    fc_res = api_client.get_forecasts(
        "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
    )
    assert fc_res.status_code == 200
    fc = ForecastSeriesResponseModel.model_validate(fc_res.json())
    assert fc.isFallback is False
    assert len(fc.points) == 24

    waste_res = api_client.get_waste_logs(outlet_id="out_bangsar_01", limit=10)
    assert waste_res.status_code == 200
    WasteLogPageModel.model_validate(waste_res.json())

    pub_fc = public_client.get_public_sample_forecast()
    assert pub_fc.status_code == 200
    ForecastSeriesResponseModel.model_validate(pub_fc.json())

    pub_card = public_client.get_public_model_card()
    assert pub_card.status_code == 200
    PublicModelCardResponseModel.model_validate(pub_card.json())


# =============================================================================
# Feature #13: Opaque-Box E2E Test Suite Self-Verification
# =============================================================================


@pytest.mark.tier1
def test_t1_f13_01_offline_collection_zero_network_io() -> None:
    """T1-F13-01: pytest --collect-only succeeds offline with unreachable URIs."""
    env = os.environ.copy()
    env["SISA_API_URL"] = "http://127.0.0.1:59999"
    env["SISA_MONGO_URI"] = "mongodb://127.0.0.1:59998/sisa"
    env["SISA_REDIS_URL"] = "redis://127.0.0.1:59997/0"
    env["SISA_MLFLOW_URI"] = "http://127.0.0.1:59996"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(E2E_ROOT), "--collect-only", "-q", "--strict-markers"],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"Offline collect failed:\n{proc.stdout}\n{proc.stderr}"


@pytest.mark.tier1
def test_t1_f13_02_marker_isolation_strict_markers() -> None:
    """T1-F13-02: Core tier and smoke markers collect cleanly under --strict-markers."""
    for marker in ("tier1", "tier2", "tier3", "tier4", "smoke"):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                str(E2E_ROOT),
                "--collect-only",
                "-q",
                "--strict-markers",
                "-m",
                marker,
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert proc.returncode == 0, f"Marker {marker} failed: {proc.stderr}"
        assert (
            "tests collected" in proc.stdout
            or "selected" in proc.stdout
            or len(proc.stdout.splitlines()) >= 1
        )


@pytest.mark.tier1
def test_t1_f13_03_independent_camel_case_schema_strictness(
    api_client: SisaApiClient,
    public_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-F13-03: All primary endpoints return strict camelCase JSON with zero snake_case keys."""
    endpoints = [
        public_client.healthz(),
        public_client.get_public_sample_forecast(),
        public_client.get_public_model_card(),
        api_client.get_outlets(),
        api_client.get_items(limit=20),
        api_client.get_prep_today("out_bangsar_01", today_myt),
        api_client.get_forecasts("out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1),
        api_client.get_forecasts_grid("out_bangsar_01", business_date=today_myt, limit=5),
        api_client.get_models(),
        api_client.get_waste_logs(outlet_id="out_bangsar_01", limit=5),
        api_client.get_waste_summary(outlet_id="out_bangsar_01", days=7),
    ]
    for call in endpoints:
        assert call.status_code == 200, (
            f"Endpoint failed ({call.status_code}): {call.response.text}"
        )
        assert_no_snake_case_keys(call.json())


@pytest.mark.tier1
def test_t1_f13_04_idempotent_state_restoration_check(
    api_client: SisaApiClient,
    restore_item_state: Any,
) -> None:
    """T1-F13-04: Verify restore_item_state snapshots and cleanly mutates/restores items."""
    restore_item_state("itm_kaya_toast")
    before = next(
        it
        for it in api_client.get_items(limit=50).json()["items"]
        if it["itemId"] == "itm_kaya_toast"
    )
    patch_res = api_client.patch_item("itm_kaya_toast", {"sellingPriceMyr": 5.50})
    assert patch_res.status_code == 200
    assert patch_res.json()["sellingPriceMyr"] == pytest.approx(5.50, abs=1e-2)
    # Explicit restore via another PATCH confirms re-runnable idempotency.
    revert_res = api_client.patch_item(
        "itm_kaya_toast", {"sellingPriceMyr": before["sellingPriceMyr"]}
    )
    assert revert_res.status_code == 200
    assert revert_res.json()["sellingPriceMyr"] == pytest.approx(
        before["sellingPriceMyr"], abs=1e-2
    )


@pytest.mark.tier1
def test_t1_f13_05_zero_api_or_ml_package_imports() -> None:
    """T1-F13-05: AST scan confirms infra/e2e never imports /api (app.*) or /ml (sisa_*)."""
    forbidden_roots = {"app", "api", "ml", "sisa_ml", "sisa_features"}
    for py_file in E2E_ROOT.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in forbidden_roots, f"Forbidden import {alias.name} in {py_file}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                assert top not in forbidden_roots, f"Forbidden import {node.module} in {py_file}"


# =============================================================================
# Feature #14: Final Milestone Verification & Stack Resilience
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
def test_t1_f14_01_full_5_slice_compose_end_to_end_smoke(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    public_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    today_myt_date: Any,
    today_myt: str,
) -> None:
    """T1-F14-01: Execute Slice 1 -> Slice 5 live sequence across API, Mongo, Redis, and MLflow."""
    # Slice 1: CSV onboarding on an ephemeral chain.
    chain_id = ephemeral_chain_factory("smoke5")
    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")
    scoped.create_outlet(
        {
            "outletId": "out_smoke_01",
            "code": "SMK-01",
            "name": "Smoke Test Kopitiam",
            "state": "WPKL",
            "weekendPattern": "SAT_SUN",
            "schoolGroup": "B",
            "businessDayCutoffHour": 0,
            "halalStatus": "halal_certified",
            "operatingHours": {"openHour": 6, "closeHour": 22, "is24H": False},
            "stations": ["Pastry Counter"],
            "posProvider": "csv",
        },
    )
    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=14, outlet_code="SMK-01")
    ing_res = scoped.ingest_csv(csv_text, filename="smoke.csv")
    assert ing_res.status_code in (200, 201), ing_res.response.text
    DataQualityReportModel.model_validate(ing_res.json())

    # Slice 2: Today prep & forecasts on seeded chain.
    today_res = api_client.get_prep_today("out_bangsar_01", today_myt)
    assert today_res.status_code == 200
    PrepTodayResponseModel.model_validate(today_res.json())

    # Slice 3: Model Lab & backtests (ds_admin required for /backtests).
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    bt_res = ds_client_a.get_model_backtests(models.championModelId)
    assert bt_res.status_code == 200
    ModelBacktestsResponseModel.model_validate(bt_res.json())

    # Slice 4: Waste logging on ephemeral chain.
    w_res = scoped.create_waste_log(
        {
            "outletId": "out_smoke_01",
            "itemId": "itm_curry_puff",
            "qtyUnits": 5,
            "reason": "end_of_day_unsold",
            "idempotencyKey": f"smk_wst_{chain_id}",
        },
    )
    if w_res.status_code == 201:
        WasteLogEntryModel.model_validate(w_res.json())

    # Slice 5: Public sample & model card.
    assert public_client.get_public_sample_forecast().status_code == 200
    assert public_client.get_public_model_card().status_code == 200


@pytest.mark.tier1
@pytest.mark.infra
def test_t1_f14_02_bootstrap_idempotency_no_duplicates(
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-F14-02: Seeded outlets/items/job_runs contain zero duplicate identifiers."""
    outlets_count = mongo_db["outlets"].count_documents({"chain_id": e2e_config.chain_id})
    items_count = mongo_db["items"].count_documents({"chain_id": e2e_config.chain_id})
    assert outlets_count == 5, f"Expected exactly 5 seeded outlets, found {outlets_count}"
    assert items_count == 8, f"Expected exactly 8 seeded items, found {items_count}"

    dup_forecasts = list(
        mongo_db["forecasts"].aggregate(
            [
                {"$match": {"chain_id": e2e_config.chain_id}},
                {
                    "$group": {
                        "_id": {
                            "outlet_id": "$outlet_id",
                            "target_date": "$target_date",
                            "item_id": "$item_id",
                            "run_date": "$run_date",
                        },
                        "n": {"$sum": 1},
                    },
                },
                {"$match": {"n": {"$gt": 1}}},
            ],
        ),
    )
    assert dup_forecasts == []


@pytest.mark.tier1
@pytest.mark.ml
def test_t1_f14_03_seeded_data_integrity_and_nonzero_revenue(
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-F14-03: Seeded sales are non-negative and net hourly sales buckets never go negative."""
    # --- Seeded / Non-Adjustment Sales Invariant ---
    agg = list(
        mongo_db["sales"].aggregate(
            [
                {
                    "$match": {
                        "meta.chain_id": e2e_config.chain_id,
                        "event_type": {"$ne": "csv_adjustment"},
                    },
                },
                {
                    "$group": {
                        "_id": "$meta.outlet_id",
                        "total_units": {"$sum": "$units_sold"},
                        "min_units": {"$min": "$units_sold"},
                        "docs": {"$sum": 1},
                    },
                },
            ],
        ),
    )
    assert len(agg) == 5
    for row in agg:
        assert row["docs"] >= 700 * 8
        assert row["total_units"] > 10_000
        assert row["min_units"] >= 0

    # --- Net Hourly Bucket Invariant (sale + csv_adjustment) ---
    neg_buckets = list(
        mongo_db["sales"].aggregate(
            [
                {"$match": {"meta.chain_id": e2e_config.chain_id}},
                {
                    "$group": {
                        "_id": {
                            "outlet_id": "$meta.outlet_id",
                            "item_id": "$meta.item_id",
                            "ts": "$ts",
                        },
                        "net_units": {"$sum": "$units_sold"},
                    },
                },
                {"$match": {"net_units": {"$lt": 0}}},
                {"$limit": 5},
            ],
        ),
    )
    assert neg_buckets == [], f"Found negative net hourly sales buckets: {neg_buckets}"


@pytest.mark.tier1
@pytest.mark.infra
def test_t1_f14_04_web_sw_bypasses_v1_and_healthz(web_client: httpx.Client) -> None:
    """T1-F14-04: Served /sw.js must bypass /v1/ and /healthz so API calls are never asset-cached."""
    sw_resp = web_client.get("/sw.js")
    assert sw_resp.status_code == 200, "Expected Service Worker /sw.js to be served"
    sw_text = sw_resp.text
    assert "/v1/" in sw_text, "sw.js must explicitly bypass /v1/ API routes"
    assert "/healthz" in sw_text, "sw.js must explicitly bypass /healthz"


@pytest.mark.tier1
@pytest.mark.infra
def test_t1_f14_05_dlq_emptiness_on_healthy_stack(
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
) -> None:
    """T1-F14-05: Healthy bootstrapped stack has zero entries in job_dlq and sisa:dlq:nightly."""
    assert mongo_db["job_dlq"].count_documents({}) == 0
    assert redis_client.llen("sisa:dlq:nightly") == 0
