# Phase 5 Security Opaque-Box E2E Suite (96 tests across Tiers 1-4).
# Covers SEC-F01..SEC-F08 derived strictly from ORIGINAL_REQUEST.md (R1-R7) and PROJECT.md.
# Zero imports from /api or /ml; communicates strictly via HTTP, MongoDB, Redis, and subprocesses.

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
import pytest
import redis
from pymongo.database import Database

from conftest import E2EConfig, EphemeralAuthHelper, clear_rate_limit_keys
from helpers.csv_factory import build_90_day_sales_csv
from helpers.http_client import (
    SisaApiClient,
    decode_jwt_claims_unverified,
    sign_webhook_body,
)
from helpers.schemas import (
    AdminUserModel,
    AuthConfigModel,
    AuthMeResponseModel,
    AuthTokenResponseModel,
    DataQualityReportModel,
    ErrorEnvelopeModel,
    ForecastSeriesResponseModel,
    ModelListResponseModel,
    PosWebhookResponseModel,
    PrepTaskModel,
    PrepTodayResponseModel,
    PublicModelCardResponseModel,
    UserListResponseModel,
    WasteLogEntryModel,
    WasteLogPageModel,
    WasteSummaryResponseModel,
    assert_no_snake_case_keys,
)

MYT = ZoneInfo("Asia/Kuala_Lumpur")
E2E_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = E2E_ROOT.parents[1]

# Placeholder & dev-only values that must be rejected when APP_ENV=production.
_DEV_JWT_PLACEHOLDER = "dev-only-change-me-jwt-secret-min-32-bytes"
_DEV_WEBHOOK_PLACEHOLDER = "dev-only-change-me-webhook-master-key-32b"


# --- Local Opaque-Box Test Helpers (Stdlib / MongoDB / HTTP Only) ---


def _b64url_encode(raw: bytes) -> str:
    """Encode bytes using unpadded URL-safe base64 for JWT segments."""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _build_jwt_token(
    header: dict[str, Any],
    payload: dict[str, Any],
    *,
    hs256_secret: str | None = None,
    sig_override: str | None = None,
) -> str:
    """Construct a compact JWT string using stdlib only for negative token tests."""
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    if sig_override is not None:
        return f"{h_b64}.{p_b64}.{sig_override}"
    if hs256_secret is None:
        return f"{h_b64}.{p_b64}."
    sig = hmac.new(hs256_secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def _seed_ephemeral_catalog(
    mongo_db: Database[dict[str, Any]],
    source_chain_id: str,
    target_chain_id: str,
    *,
    outlet_id: str = "out_e2e_01",
    outlet_code: str = "BGS-01",
) -> None:
    """Populate an isolated ephemeral chain with one outlet and cloned catalog items."""
    now_utc = datetime.now(UTC)
    mongo_db["outlets"].insert_one(
        {
            "outlet_id": outlet_id,
            "chain_id": target_chain_id,
            "code": outlet_code,
            "name": f"E2E Security Outlet {outlet_code}",
            "state": "WPKL",
            "weekend_pattern": "SAT_SUN",
            "school_group": "B",
            "timezone": "Asia/Kuala_Lumpur",
            "business_day_cutoff_hour": 0,
            "halal_status": "halal_certified",
            "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
            "location": {"lat": 3.1304, "lon": 101.6712, "weather_grid_id": "my_kl_03"},
            "stations": ["Pastry Counter", "Kopi Bar"],
            "pos_provider": "storehub",
            "is_active": True,
            "created_at": now_utc,
            "updated_at": now_utc,
        },
    )
    cloned_items = []
    for doc in mongo_db["items"].find({"chain_id": source_chain_id}):
        copy_doc = {k: v for k, v in doc.items() if k != "_id"}
        copy_doc["chain_id"] = target_chain_id
        cloned_items.append(copy_doc)
    if cloned_items:
        mongo_db["items"].insert_many(cloned_items)


def _create_temp_user(
    ds_client: SisaApiClient,
    *,
    role: str,
    outlet_ids: list[str],
    full_name: str,
    email: str,
    password: str,
    is_active: bool = True,
) -> AdminUserModel:
    """Create a user via ds_admin POST /v1/users and validate strict camelCase schema."""
    res = ds_client.create_user(
        {
            "email": email,
            "fullName": full_name,
            "password": password,
            "role": role,
            "outletIds": outlet_ids,
            "isActive": is_active,
        },
    )
    assert res.status_code in (200, 201), f"User creation failed: {res.response.text}"
    assert_no_snake_case_keys(res.json())
    return AdminUserModel.model_validate(res.json())


def _cleanup_temp_users(
    mongo_db: Database[dict[str, Any]],
    chain_id: str,
    user_ids: list[str],
) -> None:
    """Remove temporary users and their refresh token families from MongoDB."""
    if not user_ids:
        return
    mongo_db["refresh_tokens"].delete_many({"chain_id": chain_id, "user_id": {"$in": user_ids}})
    mongo_db["users"].delete_many({"chain_id": chain_id, "user_id": {"$in": user_ids}})


def _cleanup_webhook_sales(
    mongo_db: Database[dict[str, Any]],
    chain_id: str,
    tx_ids: list[str],
) -> None:
    """Remove webhook sales and ingestion_dedup docs created by security tests."""
    if not tx_ids:
        return
    mongo_db["sales"].delete_many({"meta.chain_id": chain_id, "pos_tx_id": {"$in": tx_ids}})
    for tx_id in tx_ids:
        mongo_db["ingestion_dedup"].delete_many(
            {"chain_id": chain_id, "key": {"$regex": re.escape(tx_id)}},
        )


def _clear_waste_summary_cache(redis_client: redis.Redis, chain_id: str) -> None:
    """Clear sisa:v1:waste_sum:{chain_id}:* via SCAN so deleted waste logs never poison totals."""
    pattern = f"sisa:v1:waste_sum:{chain_id}:*"
    cursor = 0
    while True:
        cursor, keys = cast(
            tuple[int, list[str]],
            redis_client.scan(cursor=cursor, match=pattern, count=200),
        )
        if keys:
            redis_client.delete(*keys)
        if cursor == 0:
            break


def _restore_prep_task_state(
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    chain_id: str,
    outlet_id: str,
    business_date: str,
    baseline_task: PrepTaskModel,
    actor: SisaApiClient | None = None,
) -> None:
    """Restore mutated prep task in MongoDB & Redis matching test_t4_e2e_01 baseline semantics."""
    if baseline_task.status == "pending" and baseline_task.actualPreppedQty is None:
        mongo_db["prep_tasks"].delete_many(
            {
                "chain_id": chain_id,
                "outlet_id": outlet_id,
                "business_date": business_date,
                "task_id": baseline_task.taskId,
            },
        )
        # Evict hydrated Redis hash entry so prep_service does not serve stale completed state.
        redis_client.hdel(
            f"sisa:v1:prep_state:{chain_id}:{outlet_id}:{business_date}",
            baseline_task.taskId,
        )
    elif actor is not None:
        actor.patch_prep_task(
            baseline_task.taskId,
            {
                "status": baseline_task.status,
                "actualPreppedQty": baseline_task.actualPreppedQty,
                "idempotencyKey": f"sec_rst_{uuid.uuid4().hex[:8]}",
            },
            outlet_id=outlet_id,
            business_date=business_date,
        )
    else:
        mongo_db["prep_tasks"].update_one(
            {
                "chain_id": chain_id,
                "outlet_id": outlet_id,
                "business_date": business_date,
                "task_id": baseline_task.taskId,
            },
            {
                "$set": {
                    "status": baseline_task.status,
                    "actual_prepped_qty": baseline_task.actualPreppedQty,
                },
            },
        )
        redis_client.hdel(
            f"sisa:v1:prep_state:{chain_id}:{outlet_id}:{business_date}",
            baseline_task.taskId,
        )


# --- Stdlib Raw HTTP Probe & Challenger Staging Helpers ---
def _stage_qualifying_challenger(
    ds_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    *,
    force_new: bool = False,
) -> tuple[str, str | None]:
    """Find a qualifying challenger or insert a tenant-scoped temporary one for promotion tests."""
    models = ModelListResponseModel.model_validate(ds_client.get_models().json())
    champ = next(v for v in models.versions if v.modelVersionId == models.championModelId)
    if not force_new:
        for cand in models.versions:
            if cand.modelVersionId == champ.modelVersionId:
                continue
            if (
                cand.pinballLoss <= champ.pinballLoss * 0.98
                and cand.wape <= champ.wape
                and abs(cand.bias) <= 0.03
                and 0.74 <= cand.metricsDetail.coverage80 <= 0.86
            ):
                return cand.modelVersionId, None

    # Clone __global__ docs into ds_client.chain_id first so staged challenger never enters __global__
    if champ.chainId == "__global__" or (
        mongo_db["model_versions"].count_documents({"chain_id": ds_client.chain_id}) == 0
    ):
        global_docs = list(mongo_db["model_versions"].find({"chain_id": "__global__"}))
        if global_docs:
            clone_docs = [
                {
                    **{k: v for k, v in gdoc.items() if k != "_id"},
                    "chain_id": ds_client.chain_id,
                }
                for gdoc in global_docs
            ]
            mongo_db["model_versions"].insert_many(clone_docs, ordered=False)

    staged_id = f"lgbm_sec_cand_{uuid.uuid4().hex[:8]}"
    orig = mongo_db["model_versions"].find_one(
        {"chain_id": ds_client.chain_id, "model_version_id": champ.modelVersionId},
    )
    assert orig is not None
    doc = {k: v for k, v in orig.items() if k != "_id"}
    doc.update(
        {
            "chain_id": ds_client.chain_id,  # Scope staged candidate strictly to caller's chain
            "model_version_id": staged_id,
            "name": f"Security Challenger {staged_id[-4:]}",
            "algorithm": "lgbm_quantile",
            "status": "challenger",
            "wape": round(max(0.01, champ.wape * 0.91), 4),
            "pinball_loss": round(max(0.01, champ.pinballLoss * 0.91), 4),
            "bias": 0.005,
            "metrics_detail": {
                "pinball_p10": round(max(0.01, champ.metricsDetail.pinballP10 * 0.91), 4),
                "pinball_p50": round(max(0.01, champ.metricsDetail.pinballP50 * 0.91), 4),
                "pinball_p90": round(max(0.01, champ.metricsDetail.pinballP90 * 0.91), 4),
                "coverage_80": 0.80,
            },
            "promoted_at": None,
            "promoted_by": None,
        },
    )
    mongo_db["model_versions"].insert_one(doc)
    return staged_id, staged_id


def _make_webhook_payload(
    outlet_id: str,
    sku: str,
    pos_tx_id: str,
    *,
    units_sold: int = 2,
    ts_iso: str | None = None,
) -> dict[str, Any]:
    """Build a minimal valid StoreHub POS webhook payload."""
    eff_ts = (
        ts_iso or datetime.now(MYT).replace(hour=9, minute=15, second=0, microsecond=0).isoformat()
    )
    return {
        "provider": "storehub",
        "outletId": outlet_id,
        "events": [
            {
                "posTxId": pos_tx_id,
                "lineSeq": 1,
                "outletId": outlet_id,
                "sku": sku,
                "timestamp": eff_ts,
                "unitsSold": units_sold,
                "unitPriceMyr": 3.50,
                "eventType": "sale",
            },
        ],
    }


def _run_api_prod_guard_probe(
    tmp_path: Path,
    env_overrides: dict[str, str | None],
) -> subprocess.CompletedProcess[str]:
    """Spawn an isolated subprocess to test API APP_ENV=production startup guard."""
    api_dir = REPO_ROOT / "api"
    ml_dir = REPO_ROOT / "ml"
    # Probe Settings, optional named validators, and lifespan startup guard without /api imports.
    probe_code = (
        "import asyncio, importlib, inspect\n"
        "cfg_mod = importlib.import_module('app.config')\n"
        "cfg_mod.get_settings.cache_clear()\n"
        "settings = cfg_mod.get_settings()\n"
        "main_mod = importlib.import_module('app.main')\n"
        "for fn_name in ('validate_production_settings', 'validate_runtime_security'):\n"
        "    fn = getattr(main_mod, fn_name, None)\n"
        "    if callable(fn):\n"
        "        sig = inspect.signature(fn)\n"
        "        fn(settings) if len(sig.parameters) == 1 else fn()\n"
        "async def _probe_lifespan() -> None:\n"
        "    app_factory = getattr(main_mod, 'create_app', None)\n"
        "    target_app = app_factory() if callable(app_factory) else getattr(main_mod, 'app', None)\n"
        "    if target_app is not None and hasattr(target_app, 'router'):\n"
        "        async with target_app.router.lifespan_context(target_app):\n"
        "            pass\n"
        "try:\n"
        "    asyncio.run(asyncio.wait_for(_probe_lifespan(), timeout=10.0))\n"
        "except (RuntimeError, ValueError):\n"
        "    raise\n"
        "except (OSError, TimeoutError):\n"
        "    pass\n"
        "print('GUARD_OK')\n"
    )
    env = os.environ.copy()
    for key in (
        "APP_ENV",
        "JWT_SECRET_KEY",
        "WEBHOOK_MASTER_KEY",
        "ENABLE_DEMO_LOGIN",
        "DEMO_USER_PASSWORD",
    ):
        env.pop(key, None)
    for k, v in env_overrides.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    env["PYTHONPATH"] = os.pathsep.join([str(api_dir), str(ml_dir)])

    # Check if local python has api dependencies (fastapi + pydantic_settings).
    dep_check = subprocess.run(
        [sys.executable, "-c", "import fastapi, pydantic_settings"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if dep_check.returncode == 0:
        return subprocess.run(
            [sys.executable, "-c", probe_code],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    pytest.skip("Local api python dependencies unavailable for subprocess production guard probe")


# =============================================================================
# TIER 1 — SEC-F01: Public vs Protected Route Enforcement & Legacy Bypass Removal
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.auth
def test_t1_sec_f01_01_public_routes_accessible_without_auth(
    public_client: SisaApiClient,
) -> None:
    """T1-SEC-F01-01: Public endpoints (/healthz, /v1/public/*, /v1/auth/config, /logout) succeed without auth."""
    for call in (
        public_client.healthz(),
        public_client.get_public_sample_forecast(),
        public_client.get_public_model_card(),
        public_client.get_auth_config(),
    ):
        assert call.status_code == 200, f"Public GET failed: {call.response.text}"
        assert_no_snake_case_keys(call.json())

    logout_res = public_client.logout(include_bearer=False)
    assert logout_res.status_code == 200, logout_res.response.text


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.auth
def test_t1_sec_f01_02_protected_get_routes_reject_unauthenticated_401(
    public_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-SEC-F01-02: Every protected GET /v1/* route rejects unauthenticated calls with 401."""
    protected_gets = (
        "/v1/auth/me",
        "/v1/users",
        f"/v1/prep/today?outletId=out_bangsar_01&businessDate={today_myt}",
        f"/v1/forecasts?outletId=out_bangsar_01&itemId=itm_curry_puff&startDate={today_myt}&days=1",
        f"/v1/forecasts/grid?outletId=out_bangsar_01&businessDate={today_myt}",
        "/v1/waste-logs",
        "/v1/waste-logs/summary",
        "/v1/models",
        "/v1/models/seasonal_naive_v1.0.0/backtests",
        "/v1/outlets",
        "/v1/items",
    )
    for path in protected_gets:
        res = public_client.request("GET", path, include_auth=False)
        assert res.status_code == 401, f"GET {path} returned {res.status_code}, expected 401"
        ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.auth
def test_t1_sec_f01_03_protected_mutating_routes_reject_unauthenticated_401(
    public_client: SisaApiClient,
) -> None:
    """T1-SEC-F01-03: Every protected mutating /v1/* route rejects unauthenticated calls with 401."""
    mutating_calls: tuple[tuple[str, str, dict[str, Any]], ...] = (
        ("POST", "/v1/ingest/csv", {}),
        (
            "PATCH",
            "/v1/prep/tasks/tsk_out_bangsar_01_itm_curry_puff_08",
            {"json": {"status": "completed"}},
        ),
        (
            "POST",
            "/v1/waste-logs",
            {
                "json": {
                    "outletId": "out_bangsar_01",
                    "itemId": "itm_curry_puff",
                    "qtyUnits": 1,
                    "reason": "other",
                }
            },
        ),
        ("POST", "/v1/models/seasonal_naive_v1.0.0/promote", {"json": {}}),
        ("POST", "/v1/models/backtest", {"json": {}}),
        ("POST", "/v1/outlets", {"json": {}}),
        ("PATCH", "/v1/outlets/out_bangsar_01", {"json": {"name": "Blocked"}}),
        ("POST", "/v1/items", {"json": {}}),
        ("PATCH", "/v1/items/itm_curry_puff", {"json": {"sellingPriceMyr": 9.99}}),
        ("POST", "/v1/users", {"json": {}}),
        ("PATCH", "/v1/users/usr_sup_ali", {"json": {"isActive": False}}),
    )
    for method, path, kwargs in mutating_calls:
        res = public_client.request(method, path, include_auth=False, **kwargs)
        assert res.status_code == 401, f"{method} {path} returned {res.status_code}, expected 401"
        ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.auth
def test_t1_sec_f01_04_legacy_xsisa_headers_rejected_401(
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F01-04: Legacy X-Sisa-Chain-Id / Role / User-Id headers are rejected with 401."""
    for path in ("/v1/outlets", "/v1/prep/today", "/v1/users", "/v1/models"):
        res = public_client.request(
            "GET",
            path,
            chain_id=e2e_config.chain_id,
            role="ds_admin",
            user_id="usr_ds_admin",
            legacy_headers=True,
            use_bearer=False,
        )
        assert res.status_code == 401, f"Legacy headers accepted on {path}: {res.status_code}"
        ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.auth
def test_t1_sec_f01_05_legacy_sisa_demo_bearer_rejected_401(
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F01-05: Legacy Authorization: Bearer sisa-demo:* bypass is rejected with 401."""
    for path in ("/v1/outlets", "/v1/auth/me", "/v1/prep/today"):
        res = public_client.request(
            "GET",
            path,
            chain_id=e2e_config.chain_id,
            role="hq_ops",
            user_id="usr_hq_mei",
            legacy_headers=True,
            use_bearer=True,
        )
        assert res.status_code == 401, f"sisa-demo bearer accepted on {path}: {res.status_code}"
        ErrorEnvelopeModel.model_validate(res.json())


# =============================================================================
# TIER 1 — SEC-F02: User Login, Refresh Rotation, Reuse Detection, Logout & CSRF
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.auth
def test_t1_sec_f02_01_login_issues_jwt_refresh_csrf_and_cookies(
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F02-01: POST /v1/auth/login returns camelCase token payload and sets HttpOnly/CSRF cookies."""
    with SisaApiClient(e2e_config.api_url) as cli:
        res = cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert res.status_code == 200, res.response.text
        payload = res.json()
        assert_no_snake_case_keys(payload)
        parsed = AuthTokenResponseModel.model_validate(payload)
        assert parsed.user.chainId == e2e_config.chain_id
        assert parsed.user.role == "hq_ops"
        assert parsed.expiresIn > 0

        claims = decode_jwt_claims_unverified(parsed.accessToken)
        assert claims.get("sub") == parsed.user.userId
        assert claims.get("chain_id") == e2e_config.chain_id
        assert claims.get("role") == "hq_ops"
        assert claims.get("typ") == "access"

        set_cookies = res.response.headers.get_list("set-cookie")
        joined_cookies = "\n".join(set_cookies).lower()
        assert "sisa_refresh_token=" in joined_cookies
        assert "httponly" in joined_cookies
        assert "sisa_csrf_token=" in joined_cookies


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.auth
def test_t1_sec_f02_02_auth_me_returns_profile_and_assigned_outlets(
    sup_client_a: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F02-02: GET /v1/auth/me returns user profile and assignedOutlets without raw PII."""
    res = sup_client_a.get_auth_me()
    assert res.status_code == 200, res.response.text
    payload = res.json()
    assert_no_snake_case_keys(payload)
    me = AuthMeResponseModel.model_validate(payload)
    assert me.chainId == e2e_config.chain_id
    assert me.role == "supervisor"
    assert len(me.assignedOutlets) == len(me.outletIds)
    assert {o.outletId for o in me.assignedOutlets} == set(me.outletIds)


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.auth
def test_t1_sec_f02_03_cookie_and_csrf_refresh_rotates_tokens(
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F02-03: POST /v1/auth/refresh via HttpOnly cookie + X-Sisa-CSRF rotates tokens."""
    with SisaApiClient(e2e_config.api_url) as cli:
        login_res = cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert login_res.status_code == 200
        old_refresh = login_res.json()["refreshToken"]

        ref_res = cli.refresh(use_cookie=True)
        assert ref_res.status_code == 200, ref_res.response.text
        assert_no_snake_case_keys(ref_res.json())
        rotated = AuthTokenResponseModel.model_validate(ref_res.json())
        assert rotated.refreshToken != old_refresh
        assert cli.get_auth_me().status_code == 200


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.auth
def test_t1_sec_f02_04_json_refresh_rotates_and_hashes_token_in_mongo(
    e2e_config: E2EConfig,
    mongo_db: Database[dict[str, Any]],
) -> None:
    """T1-SEC-F02-04: JSON body refresh rotates token and stores SHA-256 hash in MongoDB."""
    with SisaApiClient(e2e_config.api_url) as cli:
        login_res = cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert login_res.status_code == 200
        old_refresh = str(login_res.json()["refreshToken"])
        old_hash = hashlib.sha256(old_refresh.encode("utf-8")).hexdigest()

        # Clear cookies so refresh exercises pure JSON body mode.
        cli._client.cookies.clear()
        ref_res = cli.refresh(old_refresh, use_cookie=False)
        assert ref_res.status_code == 200, ref_res.response.text
        new_refresh = str(ref_res.json()["refreshToken"])
        assert new_refresh != old_refresh

        old_doc = mongo_db["refresh_tokens"].find_one(
            {"chain_id": e2e_config.chain_id, "token_hash": old_hash},
        )
        assert old_doc is not None, "Expected SHA-256 hashed refresh_tokens record in MongoDB"
        assert old_doc.get("replaced_by_hash") is not None
        assert old_doc.get("family_id") is not None


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.auth
def test_t1_sec_f02_05_logout_revokes_jti_and_refresh_family(
    e2e_config: E2EConfig,
    redis_client: redis.Redis,
) -> None:
    """T1-SEC-F02-05: POST /v1/auth/logout blacklists access jti and revokes refresh family."""
    with SisaApiClient(e2e_config.api_url) as cli:
        login_res = cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert login_res.status_code == 200
        old_access = str(login_res.json()["accessToken"])
        old_refresh = str(login_res.json()["refreshToken"])
        jti = str(decode_jwt_claims_unverified(old_access)["jti"])

        out_res = cli.logout(refresh_token=old_refresh, use_cookie=False, include_bearer=True)
        assert out_res.status_code == 200, out_res.response.text

        # Confirm Redis revocation key for jti exists and old tokens are rejected.
        jti_keys = list(
            redis_client.scan_iter(f"sisa:v1:auth:revoked_jti:{e2e_config.chain_id}:{jti}*")
        )
        assert len(jti_keys) >= 1

        with SisaApiClient(e2e_config.api_url, access_token=old_access) as replay_cli:
            assert replay_cli.get_auth_me().status_code == 401
            assert replay_cli.refresh(old_refresh, use_cookie=False).status_code == 401


# =============================================================================
# TIER 1 — SEC-F03: Per-Chain POS Webhook HMAC-SHA256
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.ingestion
def test_t1_sec_f03_01_webhook_valid_chain_a_hmac_ingests_sales(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F03-01: Valid Chain A HMAC-SHA256 webhook ingests into chn_kopi_kawan without user JWT."""
    tx_id = f"sec_wh_a_{uuid.uuid4().hex[:8]}"
    payload = _make_webhook_payload("out_bangsar_01", "PST-KRP-01", tx_id)
    try:
        res = api_client.ingest_pos_webhook(payload)
        assert res.status_code == 200, res.response.text
        parsed = PosWebhookResponseModel.model_validate(res.json())
        assert parsed.acceptedCount == 1
        assert parsed.deduplicatedCount == 0
        sale_doc = mongo_db["sales"].find_one(
            {"meta.chain_id": e2e_config.chain_id, "pos_tx_id": tx_id},
        )
        assert sale_doc is not None
    finally:
        _cleanup_webhook_sales(mongo_db, e2e_config.chain_id, [tx_id])


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.ingestion
def test_t1_sec_f03_02_webhook_chain_path_matching_verified_key_succeeds(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F03-02: POST /v1/ingest/pos-webhook/{chainId} succeeds when path matches key_id chain."""
    tx_id = f"sec_wh_path_{uuid.uuid4().hex[:8]}"
    payload = _make_webhook_payload("out_bangsar_01", "PST-KRP-01", tx_id)
    try:
        res = api_client.ingest_pos_webhook(payload, chain_path_id=e2e_config.chain_id)
        assert res.status_code == 200, res.response.text
        assert PosWebhookResponseModel.model_validate(res.json()).acceptedCount == 1
    finally:
        _cleanup_webhook_sales(mongo_db, e2e_config.chain_id, [tx_id])


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.ingestion
def test_t1_sec_f03_03_webhook_valid_chain_b_hmac_routes_to_chain_b(
    api_client_b: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F03-03: Chain B webhook key routes sales strictly to chn_mamak_maju."""
    b_outlets = api_client_b.get_outlets().json()
    b_items = api_client_b.get_items(limit=10).json()["items"]
    tx_id = f"sec_wh_b_{uuid.uuid4().hex[:8]}"
    payload = _make_webhook_payload(b_outlets[0]["outletId"], b_items[0]["skuCode"], tx_id)
    try:
        res = api_client_b.ingest_pos_webhook(payload)
        assert res.status_code == 200, res.response.text
        assert PosWebhookResponseModel.model_validate(res.json()).acceptedCount == 1
        assert (
            mongo_db["sales"].count_documents(
                {"meta.chain_id": e2e_config.chain_b_id, "pos_tx_id": tx_id},
            )
            == 1
        )
        assert (
            mongo_db["sales"].count_documents(
                {"meta.chain_id": e2e_config.chain_id, "pos_tx_id": tx_id},
            )
            == 0
        )
    finally:
        _cleanup_webhook_sales(mongo_db, e2e_config.chain_b_id, [tx_id])


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.ingestion
def test_t1_sec_f03_04_webhook_replay_deduplicates_idempotently(
    api_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F03-04: Replaying identical signed webhook deduplicates cleanly without duplicate sales."""
    tx_id = f"sec_wh_rep_{uuid.uuid4().hex[:8]}"
    payload = _make_webhook_payload("out_bangsar_01", "PST-KRP-01", tx_id)
    try:
        r1 = api_client.ingest_pos_webhook(payload)
        r2 = api_client.ingest_pos_webhook(payload)
        assert r1.status_code == 200 and r2.status_code == 200
        assert PosWebhookResponseModel.model_validate(r1.json()).acceptedCount == 1
        p2 = PosWebhookResponseModel.model_validate(r2.json())
        assert p2.deduplicatedCount == 1 and p2.acceptedCount == 0
    finally:
        _cleanup_webhook_sales(mongo_db, e2e_config.chain_id, [tx_id])


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.ingestion
def test_t1_sec_f03_05_webhook_credentials_encrypted_and_uniquely_indexed(
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F03-05: MongoDB webhook_credentials stores ciphertext (no plaintext) and unique indexes."""
    doc_a = mongo_db["webhook_credentials"].find_one(
        {"chain_id": e2e_config.chain_id, "is_active": True},
    )
    assert doc_a is not None
    assert "secret_ciphertext" in doc_a
    assert doc_a["secret_ciphertext"] != e2e_config.webhook_secret_a
    assert "secret" not in doc_a and "plaintext_secret" not in doc_a

    indexes = mongo_db["webhook_credentials"].index_information()
    unique_keys = [
        tuple(k[0] for k in idx.get("key", []))
        for idx in indexes.values()
        if idx.get("unique") is True
    ]
    assert ("chain_id", "key_id") in unique_keys
    assert ("key_id",) in unique_keys


# =============================================================================
# TIER 1 — SEC-F04: Canonical RBAC & Supervisor Outlet Scoping
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.rbac
def test_t1_sec_f04_01_hq_ops_allowed_routes_succeed(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
    today_myt_date: Any,
) -> None:
    """T1-SEC-F04-01: hq_ops succeeds across outlets, items, forecasts, grid, today, waste, models, csv."""
    for call in (
        api_client.get_outlets(),
        api_client.get_items(limit=20),
        api_client.get_forecasts("out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1),
        api_client.get_forecasts_grid("out_bangsar_01", business_date=today_myt, limit=5),
        api_client.get_prep_today("out_bangsar_01", today_myt),
        api_client.get_waste_logs(limit=10),
        api_client.get_waste_summary(days=7),
        api_client.get_models(),
    ):
        assert call.status_code == 200, call.response.text

    chain_id = ephemeral_chain_factory("rbac_csv")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    scoped_hq = api_client.with_context(chain_id=chain_id, role="hq_ops")
    csv_res = scoped_hq.ingest_csv(
        build_90_day_sales_csv(end_date=today_myt_date, days=2, outlet_code="BGS-01"),
        filename="hq_ok.csv",
    )
    assert csv_res.status_code in (200, 201), csv_res.response.text
    DataQualityReportModel.model_validate(csv_res.json())


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.rbac
def test_t1_sec_f04_02_supervisor_assigned_outlets_allowed(
    sup_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T1-SEC-F04-02: supervisor succeeds on assigned out_bangsar_01 and out_ss2_05 ops endpoints."""
    prep_res = sup_client_a.get_prep_today("out_bangsar_01", today_myt)
    assert prep_res.status_code == 200, prep_res.response.text
    task = PrepTodayResponseModel.model_validate(prep_res.json()).tasks[0]

    waste_id: str | None = None
    try:
        p_res = sup_client_a.patch_prep_task(
            task.taskId,
            {
                "status": "completed",
                "actualPreppedQty": 25,
                "idempotencyKey": f"sec_sup_{uuid.uuid4().hex[:8]}",
            },
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        )
        assert p_res.status_code == 200, p_res.response.text

        w_res = sup_client_a.create_waste_log(
            {
                "outletId": "out_ss2_05",
                "itemId": "itm_curry_puff",
                "qtyUnits": 2,
                "reason": "other",
                "idempotencyKey": f"sec_w_{uuid.uuid4().hex[:8]}",
            },
        )
        assert w_res.status_code == 201, w_res.response.text
        waste_id = WasteLogEntryModel.model_validate(w_res.json()).wasteLogId

        assert sup_client_a.get_waste_logs(outlet_id="out_bangsar_01").status_code == 200
        assert sup_client_a.get_waste_summary(outlet_id="out_bangsar_01").status_code == 200
    finally:
        if waste_id:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": waste_id},
            )
            _clear_waste_summary_cache(redis_client, e2e_config.chain_id)
        _restore_prep_task_state(
            mongo_db,
            redis_client,
            e2e_config.chain_id,
            "out_bangsar_01",
            today_myt,
            task,
            sup_client_a,
        )


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.rbac
def test_t1_sec_f04_03_ds_admin_allowed_routes_succeed(
    ds_client_a: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-SEC-F04-03: ds_admin succeeds on models, backtests, forecasts, outlets, items, and /v1/users."""
    models_res = ds_client_a.get_models()
    assert models_res.status_code == 200
    champ_id = ModelListResponseModel.model_validate(models_res.json()).championModelId

    for call in (
        ds_client_a.get_model_backtests(champ_id),
        ds_client_a.get_forecasts("out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1),
        ds_client_a.get_outlets(),
        ds_client_a.get_items(limit=20),
        ds_client_a.list_users(),
    ):
        assert call.status_code == 200, call.response.text


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.rbac
def test_t1_sec_f04_04_supervisor_omitted_outlet_filters_to_assigned_outlets(
    api_client: SisaApiClient,
    sup_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T1-SEC-F04-04: Omitting outletId scopes /prep/today & /waste-logs* strictly to assigned outlets."""
    me = AuthMeResponseModel.model_validate(sup_client_a.get_auth_me().json())
    assigned = set(me.outletIds)
    assert "out_kb_04" not in assigned

    # Create a waste log on unassigned out_kb_04 via hq_ops, then verify supervisor cannot see it.
    kb_waste_res = api_client.create_waste_log(
        {
            "outletId": "out_kb_04",
            "itemId": "itm_curry_puff",
            "qtyUnits": 3,
            "reason": "other",
            "idempotencyKey": f"sec_kb_hid_{uuid.uuid4().hex[:8]}",
        },
    )
    assert kb_waste_res.status_code == 201
    kb_waste_id = kb_waste_res.json()["wasteLogId"]

    try:
        today_res = sup_client_a.get_prep_today(outlet_id=None, business_date=today_myt)
        assert today_res.status_code == 200, today_res.response.text
        prep = PrepTodayResponseModel.model_validate(today_res.json())
        assert prep.outletId in assigned

        logs_res = sup_client_a.get_waste_logs(outlet_id=None, limit=100)
        assert logs_res.status_code == 200
        page = WasteLogPageModel.model_validate(logs_res.json())
        assert all(entry.outletId in assigned for entry in page.items)
        assert all(entry.wasteLogId != kb_waste_id for entry in page.items)

        sum_res = sup_client_a.get_waste_summary(outlet_id=None, days=7)
        assert sum_res.status_code == 200
        WasteSummaryResponseModel.model_validate(sum_res.json())
    finally:
        mongo_db["waste_logs"].delete_many(
            {"chain_id": e2e_config.chain_id, "waste_log_id": kb_waste_id},
        )
        _clear_waste_summary_cache(redis_client, e2e_config.chain_id)


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.rbac
def test_t1_sec_f04_05_canonical_rbac_denial_matrix_returns_403(
    api_client: SisaApiClient,
    sup_client_a: SisaApiClient,
    ds_client_a: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-SEC-F04-05: Every unauthorized canonical role-endpoint pair returns 403 ErrorEnvelopeModel."""
    models = ModelListResponseModel.model_validate(api_client.get_models().json())
    champ_id = models.championModelId

    denied_calls = [
        # supervisor denied HQ/DS routes
        sup_client_a.get_forecasts(
            "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
        ),
        sup_client_a.get_forecasts_grid("out_bangsar_01", business_date=today_myt),
        sup_client_a.get_outlets(),
        sup_client_a.get_items(limit=10),
        sup_client_a.get_models(),
        sup_client_a.list_users(),
        sup_client_a.ingest_csv("timestamp,outlet,sku,units_sold,price\n", filename="denied.csv"),
        # hq_ops denied supervisor-only & ds_admin-only routes
        api_client.patch_prep_task(
            "tsk_out_bangsar_01_itm_curry_puff_08",
            {"status": "completed", "actualPreppedQty": 1},
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        ),
        api_client.get_model_backtests(champ_id),
        api_client.promote_model(champ_id, body={}),
        api_client.trigger_backtest(),
        api_client.list_users(),
        # ds_admin denied supervisor/ops-only routes
        ds_client_a.get_prep_today("out_bangsar_01", today_myt),
        ds_client_a.patch_prep_task(
            "tsk_out_bangsar_01_itm_curry_puff_08",
            {"status": "completed", "actualPreppedQty": 1},
            outlet_id="out_bangsar_01",
            business_date=today_myt,
        ),
        ds_client_a.get_forecasts_grid("out_bangsar_01", business_date=today_myt),
        ds_client_a.create_waste_log(
            {
                "outletId": "out_bangsar_01",
                "itemId": "itm_curry_puff",
                "qtyUnits": 1,
                "reason": "other",
            },
        ),
        ds_client_a.get_waste_logs(),
    ]
    for call in denied_calls:
        assert call.status_code == 403, (
            f"{call.response.request.method} {call.response.request.url} "
            f"returned {call.status_code}: {call.response.text}"
        )
        ErrorEnvelopeModel.model_validate(call.json())


# =============================================================================
# TIER 1 — SEC-F05: Cross-Tenant chain_id Isolation (404 Direct IDs & Indexes)
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.tenancy
def test_t1_sec_f05_01_cross_tenant_direct_ids_return_404(
    api_client: SisaApiClient,
    api_client_b: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-SEC-F05-01: Chain A requesting Chain B outletId/itemId returns 404 (never 403/200)."""
    b_outlet = api_client_b.get_outlets().json()[0]["outletId"]
    b_item = api_client_b.get_items(limit=5).json()["items"][0]["itemId"]

    for call in (
        api_client.patch_outlet(b_outlet, {"name": "CrossTenant"}),
        api_client.patch_item(b_item, {"sellingPriceMyr": 9.99}),
        api_client.get_prep_today(b_outlet, today_myt),
        api_client.get_forecasts(b_outlet, b_item, start_date=today_myt, days=1),
        api_client.get_waste_logs(outlet_id=b_outlet),
        api_client.get_waste_summary(outlet_id=b_outlet),
        api_client.create_waste_log(
            {"outletId": b_outlet, "itemId": b_item, "qtyUnits": 1, "reason": "other"},
        ),
    ):
        assert call.status_code == 404, (
            f"Expected 404 for cross-tenant ID, got {call.status_code}: {call.response.text}"
        )
        ErrorEnvelopeModel.model_validate(call.json())


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.tenancy
def test_t1_sec_f05_02_cross_tenant_prep_task_patch_returns_404(
    sup_client_a: SisaApiClient,
    api_client_b: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-SEC-F05-02: Chain A supervisor patching Chain B taskId returns 404 (not 403)."""
    b_outlet = api_client_b.get_outlets().json()[0]["outletId"]
    b_prep = PrepTodayResponseModel.model_validate(
        api_client_b.get_prep_today(b_outlet, today_myt).json(),
    )
    b_task_id = b_prep.tasks[0].taskId
    res = sup_client_a.patch_prep_task(
        b_task_id,
        {"status": "completed", "actualPreppedQty": 10},
        outlet_id=b_outlet,
        business_date=today_myt,
    )
    assert res.status_code == 404, res.response.text
    ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.tenancy
def test_t1_sec_f05_03_cross_tenant_user_lookup_and_patch_returns_404(
    ds_client_a: SisaApiClient,
    ds_client_b: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F05-03: Chain B ds_admin cannot list or patch Chain A userId (404)."""
    temp_user = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name="CrossTenant User",
        email=f"xchain_{uuid.uuid4().hex[:8]}@kopikawan.my",
        password=e2e_config.demo_password,
    )
    try:
        b_users = UserListResponseModel.model_validate(ds_client_b.list_users().json())
        assert all(u.userId != temp_user.userId for u in b_users.items)

        patch_res = ds_client_b.patch_user(temp_user.userId, {"isActive": False})
        assert patch_res.status_code == 404, patch_res.response.text
        ErrorEnvelopeModel.model_validate(patch_res.json())
    finally:
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [temp_user.userId])


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.tenancy
def test_t1_sec_f05_04_cross_tenant_model_isolation_returns_404(
    ds_client_a: SisaApiClient,
    ds_client_b: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
) -> None:
    """T1-SEC-F05-04: Chain B ds_admin cannot see or access Chain A tenant-scoped modelVersionId (404)."""
    cand_id, staged_id = _stage_qualifying_challenger(ds_client_a, mongo_db)
    # Ensure staged doc is strictly scoped to Chain A if __global__ was cloned.
    if staged_id is None:
        staged_id = f"chain_a_only_{uuid.uuid4().hex[:8]}"
        models = ModelListResponseModel.model_validate(ds_client_a.get_models().json())
        orig = mongo_db["model_versions"].find_one({"model_version_id": models.championModelId})
        assert orig is not None
        doc = {k: v for k, v in orig.items() if k != "_id"}
        doc.update(
            {"chain_id": "chn_kopi_kawan", "model_version_id": staged_id, "status": "challenger"}
        )
        mongo_db["model_versions"].insert_one(doc)
        cand_id = staged_id
    else:
        mongo_db["model_versions"].update_one(
            {"model_version_id": cand_id},
            {"$set": {"chain_id": "chn_kopi_kawan"}},
        )
    try:
        b_list = ModelListResponseModel.model_validate(ds_client_b.get_models().json())
        assert all(v.modelVersionId != cand_id for v in b_list.versions)

        assert ds_client_b.get_model_backtests(cand_id).status_code == 404
        assert ds_client_b.promote_model(cand_id, body={}).status_code == 404
    finally:
        mongo_db["model_versions"].delete_many({"model_version_id": cand_id})


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.tenancy
def test_t1_sec_f05_05_mongodb_and_redis_chain_id_keyspace_audit(
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    api_client: SisaApiClient,
    today_myt: str,
) -> None:
    """T1-SEC-F05-05: Security collections have chain_id unique/TTL indexes and Redis keys embed chain_id."""
    for cname, expected_prefix in (
        ("users", ("chain_id", "user_id")),
        ("refresh_tokens", ("chain_id", "token_hash")),
        ("webhook_credentials", ("chain_id", "key_id")),
    ):
        indexes = mongo_db[cname].index_information()
        unique_keys = [
            tuple(k[0] for k in idx.get("key", []))
            for idx in indexes.values()
            if idx.get("unique") is True
        ]
        assert expected_prefix in unique_keys, f"{cname} missing unique {expected_prefix}"

    rt_indexes = mongo_db["refresh_tokens"].index_information()
    assert any(
        idx.get("expireAfterSeconds") == 0 and "expires_at" in [k[0] for k in idx.get("key", [])]
        for idx in rt_indexes.values()
    )

    api_client.get_prep_today("out_bangsar_01", today_myt)
    keys = list(redis_client.scan_iter(f"sisa:v1:*:{e2e_config.chain_id}*"))
    assert len(keys) >= 1


# =============================================================================
# TIER 1 — SEC-F06: Redis Ingestion Rate Limiting (429 + Retry-After)
# =============================================================================


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.ratelimit
def test_t1_sec_f06_01_webhook_within_limit_succeeds_and_sets_redis_ttl(
    ephemeral_chain_factory: Any,
    ephemeral_auth_helper: EphemeralAuthHelper,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F06-01: Signed webhooks within limit succeed (200) and create Redis TTL key."""
    chain_id = ephemeral_chain_factory("rl_wh_ok")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    key_id, secret = ephemeral_auth_helper.provision_ephemeral_webhook(chain_id)
    clear_rate_limit_keys(redis_client)

    tx_ids: list[str] = []
    try:
        with SisaApiClient(e2e_config.api_url, webhook_key_id=key_id, webhook_secret=secret) as cli:
            for _ in range(3):
                tx_id = f"rl_ok_{uuid.uuid4().hex[:8]}"
                tx_ids.append(tx_id)
                res = cli.ingest_pos_webhook(
                    _make_webhook_payload("out_e2e_01", "PST-KRP-01", tx_id)
                )
                assert res.status_code == 200, res.response.text

        rl_keys = list(redis_client.scan_iter(f"sisa:v1:rl:webhook:{chain_id}:*"))
        assert len(rl_keys) >= 1
        assert cast(int, redis_client.ttl(rl_keys[0])) > 0
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.ratelimit
def test_t1_sec_f06_02_webhook_exceeding_limit_returns_429_retry_after(
    ephemeral_chain_factory: Any,
    ephemeral_auth_helper: EphemeralAuthHelper,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F06-02: Exceeding webhook rate limit N returns 429 with Retry-After and ErrorEnvelopeModel."""
    chain_id = ephemeral_chain_factory("rl_wh_429")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    key_id, secret = ephemeral_auth_helper.provision_ephemeral_webhook(chain_id)
    clear_rate_limit_keys(redis_client)

    limit = e2e_config.rl_webhook_limit
    tx_id = f"rl_burst_{uuid.uuid4().hex[:8]}"
    payload = _make_webhook_payload("out_e2e_01", "PST-KRP-01", tx_id)
    try:
        with SisaApiClient(e2e_config.api_url, webhook_key_id=key_id, webhook_secret=secret) as cli:
            statuses: list[int] = []
            throttled_res = None
            for _ in range(limit + 5):
                r = cli.ingest_pos_webhook(payload)
                statuses.append(r.status_code)
                if r.status_code == 429:
                    throttled_res = r
                    break
            assert 200 in statuses
            assert throttled_res is not None, (
                f"Expected 429 within {limit + 5} calls, got {statuses}"
            )
            retry_after = throttled_res.response.headers.get("Retry-After")
            assert retry_after is not None and int(retry_after) >= 1
            ErrorEnvelopeModel.model_validate(throttled_res.json())
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.ratelimit
def test_t1_sec_f06_03_csv_within_limit_succeeds_and_sets_redis_ttl(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T1-SEC-F06-03: CSV uploads within limit M succeed and set sisa:v1:rl:csv:{chain}:{user} TTL."""
    chain_id = ephemeral_chain_factory("rl_csv_ok")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    clear_rate_limit_keys(redis_client)

    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")
    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=1, outlet_code="BGS-01")
    try:
        res = scoped.ingest_csv(csv_text, filename="rl_ok.csv")
        assert res.status_code in (200, 201), res.response.text
        rl_keys = list(redis_client.scan_iter(f"sisa:v1:rl:csv:{chain_id}:*"))
        assert len(rl_keys) >= 1
        assert cast(int, redis_client.ttl(rl_keys[0])) > 0
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.ratelimit
def test_t1_sec_f06_04_csv_exceeding_limit_returns_429_retry_after(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T1-SEC-F06-04: Exceeding CSV rate limit M returns 429 with Retry-After and ErrorEnvelopeModel."""
    chain_id = ephemeral_chain_factory("rl_csv_429")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    clear_rate_limit_keys(redis_client)

    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")
    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=1, outlet_code="BGS-01")
    limit = e2e_config.rl_csv_limit
    try:
        throttled_res = None
        for idx in range(limit + 5):
            r = scoped.ingest_csv(csv_text, filename=f"rl_burst_{idx}.csv")
            if r.status_code == 429:
                throttled_res = r
                break
            assert r.status_code in (200, 201), r.response.text
        assert throttled_res is not None, f"Expected CSV 429 within {limit + 5} uploads"
        retry_after = throttled_res.response.headers.get("Retry-After")
        assert retry_after is not None and int(retry_after) >= 1
        ErrorEnvelopeModel.model_validate(throttled_res.json())
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.ratelimit
def test_t1_sec_f06_05_webhook_rate_limit_isolated_per_chain(
    ephemeral_chain_factory: Any,
    ephemeral_auth_helper: EphemeralAuthHelper,
    api_client_b: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F06-05: Exhausting webhook bucket on Chain A leaves Chain B webhook unthrottled (200)."""
    chain_a = ephemeral_chain_factory("rl_iso_a")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_a)
    key_a, sec_a = ephemeral_auth_helper.provision_ephemeral_webhook(chain_a)
    clear_rate_limit_keys(redis_client)

    b_out = api_client_b.get_outlets().json()[0]["outletId"]
    b_sku = api_client_b.get_items(limit=5).json()["items"][0]["skuCode"]
    tx_b = f"rl_b_ok_{uuid.uuid4().hex[:8]}"
    try:
        with SisaApiClient(e2e_config.api_url, webhook_key_id=key_a, webhook_secret=sec_a) as cli_a:
            hit_429 = False
            for _ in range(e2e_config.rl_webhook_limit + 5):
                if (
                    cli_a.ingest_pos_webhook(
                        _make_webhook_payload("out_e2e_01", "PST-KRP-01", "rl_a_1")
                    ).status_code
                    == 429
                ):
                    hit_429 = True
                    break
            assert hit_429

        res_b = api_client_b.ingest_pos_webhook(_make_webhook_payload(b_out, b_sku, tx_b))
        assert res_b.status_code == 200, res_b.response.text
    finally:
        _cleanup_webhook_sales(mongo_db, e2e_config.chain_b_id, [tx_b])
        clear_rate_limit_keys(redis_client)


# =============================================================================
# TIER 1 — SEC-F07: PDPA Staff Name Protection & ds_admin /v1/users*
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.pdpa
def test_t1_sec_f07_01_login_and_auth_me_omit_raw_pii(
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F07-01: /v1/auth/login and /v1/auth/me omit fullName, email, and passwordHash."""
    sentinel_name = "PdpaTest StaffName"
    sentinel_email = f"pdpa_sent_{uuid.uuid4().hex[:8]}@kopikawan.my"
    user = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name=sentinel_name,
        email=sentinel_email,
        password=e2e_config.demo_password,
    )
    try:
        with SisaApiClient(e2e_config.api_url) as cli:
            login_res = cli.login(sentinel_email, e2e_config.demo_password)
            assert login_res.status_code == 200
            AuthTokenResponseModel.model_validate(login_res.json())
            assert sentinel_name not in login_res.response.text
            assert sentinel_email not in login_res.response.text
            assert "passwordHash" not in login_res.response.text

            me_res = cli.get_auth_me()
            assert me_res.status_code == 200
            AuthMeResponseModel.model_validate(me_res.json())
            assert sentinel_name not in me_res.response.text
            assert sentinel_email not in me_res.response.text
    finally:
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [user.userId])


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.pdpa
def test_t1_sec_f07_02_operational_endpoints_never_expose_staff_pii(
    api_client: SisaApiClient,
    sup_client_a: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T1-SEC-F07-02: /prep/today, /waste-logs*, /forecasts* never expose sentinel staff name or email."""
    sentinel_name = "Nurul Ops Sentinel"
    sentinel_email = f"pdpa_ops_{uuid.uuid4().hex[:8]}@kopikawan.my"
    user = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name=sentinel_name,
        email=sentinel_email,
        password=e2e_config.demo_password,
    )
    waste_id: str | None = None
    orig_task: PrepTaskModel | None = None
    try:
        with SisaApiClient(e2e_config.api_url) as sup_cli:
            assert sup_cli.login(sentinel_email, e2e_config.demo_password).status_code == 200
            orig_task = PrepTodayResponseModel.model_validate(
                sup_cli.get_prep_today("out_bangsar_01", today_myt).json(),
            ).tasks[0]
            assert (
                sup_cli.patch_prep_task(
                    orig_task.taskId,
                    {"status": "completed", "actualPreppedQty": 21},
                    outlet_id="out_bangsar_01",
                    business_date=today_myt,
                ).status_code
                == 200
            )
            w_res = sup_cli.create_waste_log(
                {
                    "outletId": "out_bangsar_01",
                    "itemId": "itm_curry_puff",
                    "qtyUnits": 2,
                    "reason": "other",
                    "idempotencyKey": f"pdpa_w_{uuid.uuid4().hex[:8]}",
                },
            )
            assert w_res.status_code == 201
            waste_id = w_res.json()["wasteLogId"]

        for call in (
            api_client.get_prep_today("out_bangsar_01", today_myt),
            api_client.get_waste_logs(outlet_id="out_bangsar_01", limit=20),
            api_client.get_waste_summary(outlet_id="out_bangsar_01", days=7),
            api_client.get_forecasts(
                "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
            ),
            api_client.get_forecasts_grid("out_bangsar_01", business_date=today_myt, limit=5),
        ):
            assert call.status_code == 200
            assert sentinel_name not in call.response.text
            assert sentinel_email not in call.response.text
    finally:
        if orig_task is not None:
            _restore_prep_task_state(
                mongo_db,
                redis_client,
                e2e_config.chain_id,
                "out_bangsar_01",
                today_myt,
                orig_task,
                sup_client_a,
            )
        if waste_id:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": waste_id},
            )
            _clear_waste_summary_cache(redis_client, e2e_config.chain_id)
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [user.userId])


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.pdpa
def test_t1_sec_f07_03_models_and_public_endpoints_omit_raw_staff_names(
    ds_client_a: SisaApiClient,
    public_client: SisaApiClient,
) -> None:
    """T1-SEC-F07-03: /v1/models and /v1/public/* expose zero emails or unmasked staff names."""
    models_res = ds_client_a.get_models()
    pub_card_res = public_client.get_public_model_card()
    pub_fc_res = public_client.get_public_sample_forecast()

    for res in (models_res, pub_card_res, pub_fc_res):
        assert res.status_code == 200
        assert "@" not in res.response.text

    models = ModelListResponseModel.model_validate(models_res.json())
    PublicModelCardResponseModel.model_validate(pub_card_res.json())
    for mv in models.versions:
        if mv.promotedBy:
            assert " " not in mv.promotedBy


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.pdpa
def test_t1_sec_f07_04_ds_admin_users_crud_within_chain_never_returns_hash(
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F07-04: ds_admin can list/create/patch users within own chain without passwordHash leak."""
    email = f"crud_{uuid.uuid4().hex[:8]}@kopikawan.my"
    created = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name="Aisyah Crud Test",
        email=email,
        password=e2e_config.demo_password,
    )
    try:
        listed = UserListResponseModel.model_validate(ds_client_a.list_users().json())
        matched = next(u for u in listed.items if u.userId == created.userId)
        assert matched.fullName == "Aisyah Crud Test"
        assert matched.email == email

        patch_res = ds_client_a.patch_user(created.userId, {"outletIds": ["out_ss2_05"]})
        assert patch_res.status_code == 200, patch_res.response.text
        assert "passwordHash" not in patch_res.response.text
        patched = AdminUserModel.model_validate(patch_res.json())
        assert patched.outletIds == ["out_ss2_05"]
    finally:
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [created.userId])


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.pdpa
def test_t1_sec_f07_05_error_envelopes_and_logs_omit_pii_and_secrets(
    ds_client_a: SisaApiClient,
    public_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F07-05: Error responses and available API logs redact passwords, tokens, and staff PII."""
    sentinel_name = "LogSentinel Staff"
    sentinel_email = f"log_sentinel_{uuid.uuid4().hex[:8]}@kopikawan.my"
    sentinel_pw = "SuperSecretLogPw123!"
    user = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name=sentinel_name,
        email=sentinel_email,
        password=sentinel_pw,
    )
    try:
        with SisaApiClient(e2e_config.api_url) as cli:
            bad_login = cli.login(sentinel_email, "WrongPassword999!")
            assert bad_login.status_code == 401
            assert "WrongPassword999!" not in bad_login.response.text
            assert sentinel_email not in bad_login.response.text

            ok_login = cli.login(sentinel_email, sentinel_pw)
            assert ok_login.status_code == 200
            access_tok = str(ok_login.json()["accessToken"])

            denied_res = cli.list_users()
            assert denied_res.status_code == 403
            assert sentinel_name not in denied_res.response.text
            assert sentinel_email not in denied_res.response.text

        unauth_res = public_client.get_auth_me()
        assert unauth_res.status_code == 401

        if shutil.which("docker"):
            proc = subprocess.run(
                ["docker", "compose", "logs", "--no-color", "--tail=150", "api"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                logs = proc.stdout
                assert sentinel_name not in logs
                assert sentinel_email not in logs
                assert sentinel_pw not in logs
                assert access_tok not in logs
    finally:
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [user.userId])


# =============================================================================
# TIER 1 — SEC-F08: Production Guard & Non-Prod Demo Gate
# =============================================================================


@pytest.mark.tier1
@pytest.mark.smoke
@pytest.mark.security
@pytest.mark.prodguard
def test_t1_sec_f08_01_auth_config_contract_and_no_secrets(
    public_client: SisaApiClient,
) -> None:
    """T1-SEC-F08-01: GET /v1/auth/config matches strict schema and exposes zero passwords/secrets."""
    res = public_client.get_auth_config()
    assert res.status_code == 200, res.response.text
    assert_no_snake_case_keys(res.json())
    cfg = AuthConfigModel.model_validate(res.json())
    raw_lower = res.response.text.lower()
    assert "password" not in raw_lower
    assert "secret" not in raw_lower
    if cfg.appEnv.lower() == "production":
        assert cfg.demoLoginEnabled is False
        assert cfg.demoAccounts == []


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.prodguard
def test_t1_sec_f08_02_env_example_and_gitignore_hygiene() -> None:
    """T1-SEC-F08-02: .env.example contains dev-only placeholders; .gitignore excludes .env* secrets."""
    env_text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("JWT_SECRET_KEY", "WEBHOOK_MASTER_KEY", "DEMO_USER_PASSWORD"):
        assert key in env_text, f"Missing {key} in .env.example"
        line = next(ln for ln in env_text.splitlines() if ln.startswith(f"{key}="))
        assert "dev-only" in line.lower()

    gi_text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gi_text
    assert "!.env.example" in gi_text


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.prodguard
def test_t1_sec_f08_03_production_guard_allows_strong_secrets(tmp_path: Path) -> None:
    """T1-SEC-F08-03: APP_ENV=production with strong 64-char secrets and demo disabled passes guard."""
    strong_jwt = uuid.uuid4().hex + uuid.uuid4().hex
    strong_wh = uuid.uuid4().hex + uuid.uuid4().hex
    proc = _run_api_prod_guard_probe(
        tmp_path,
        {
            "APP_ENV": "production",
            "JWT_SECRET_KEY": strong_jwt,
            "WEBHOOK_MASTER_KEY": strong_wh,
            "ENABLE_DEMO_LOGIN": "false",
        },
    )
    assert proc.returncode == 0, f"Strong production config failed:\n{proc.stdout}\n{proc.stderr}"
    assert "GUARD_OK" in proc.stdout


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.prodguard
def test_t1_sec_f08_04_tracked_files_contain_no_live_secrets() -> None:
    """T1-SEC-F08-04: Tracked config and source files contain no committed private keys or live tokens."""
    forbidden_patterns = (
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        re.compile(r"sk_live_[A-Za-z0-9]{16,}"),
        re.compile(r"AIza[0-9A-Za-z\-_]{35}"),
    )
    for rel in (".env.example", "docker-compose.yml"):
        content = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for pat in forbidden_patterns:
            assert not pat.search(content), f"Secret pattern {pat.pattern} found in {rel}"
    for py_path in (REPO_ROOT / "api" / "app").rglob("*.py"):
        content = py_path.read_text(encoding="utf-8")
        for pat in forbidden_patterns:
            assert not pat.search(content), f"Secret pattern found in {py_path}"


@pytest.mark.tier1
@pytest.mark.security
@pytest.mark.prodguard
def test_t1_sec_f08_05_demo_accounts_authenticate_without_leaking_hashes(
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T1-SEC-F08-05: Non-prod demoAccounts authenticate via /v1/auth/login without leaking hashes."""
    cfg = AuthConfigModel.model_validate(public_client.get_auth_config().json())
    if not cfg.demoLoginEnabled:
        assert cfg.demoAccounts == []
        return
    assert len(cfg.demoAccounts) >= 1
    for acct in cfg.demoAccounts[:3]:
        with SisaApiClient(e2e_config.api_url) as cli:
            res = cli.login(acct.email, e2e_config.demo_password)
            assert res.status_code == 200, f"Demo account {acct.email} failed: {res.response.text}"
            assert "passwordHash" not in res.response.text


# =============================================================================
# TIER 2 — SEC-F01..SEC-F08 Boundary & Corner Cases (40 Tests)
# =============================================================================


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.auth
def test_t2_sec_f01_01_expired_jwt_rejected_401(
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F01-01: Expired access JWT (exp in past) is rejected with 401 ErrorEnvelopeModel."""
    secret = os.environ.get("JWT_SECRET_KEY", _DEV_JWT_PLACEHOLDER)
    now_ts = int(time.time())
    expired_jwt = _build_jwt_token(
        {"alg": "HS256", "typ": "JWT"},
        {
            "sub": "usr_hq_mei",
            "chain_id": e2e_config.chain_id,
            "role": "hq_ops",
            "outlet_ids": ["out_bangsar_01"],
            "jti": uuid.uuid4().hex,
            "iat": now_ts - 7200,
            "exp": now_ts - 3600,
            "typ": "access",
        },
        hs256_secret=secret,
    )
    res = public_client.request(
        "GET",
        "/v1/outlets",
        include_auth=False,
        extra_headers={"Authorization": f"Bearer {expired_jwt}"},
    )
    assert res.status_code == 401
    ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.auth
def test_t2_sec_f01_02_tampered_and_alg_none_jwt_rejected_401(
    api_client: SisaApiClient,
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F01-02: Tampered JWT signature and alg:none JWT are rejected with 401."""
    valid_tok = api_client.ensure_authenticated()
    assert valid_tok is not None
    parts = valid_tok.split(".")
    flipped_char = "A" if parts[2][-1] != "A" else "B"
    tampered_tok = f"{parts[0]}.{parts[1]}.{parts[2][:-1]}{flipped_char}"

    alg_none_tok = _build_jwt_token(
        {"alg": "none", "typ": "JWT"},
        {
            "sub": "usr_ds_admin",
            "chain_id": e2e_config.chain_id,
            "role": "ds_admin",
            "outlet_ids": ["out_bangsar_01"],
            "jti": uuid.uuid4().hex,
            "iat": int(time.time()),
            "exp": int(time.time()) + 900,
            "typ": "access",
        },
        sig_override="",
    )
    for bad_tok in (tampered_tok, alg_none_tok):
        res = public_client.request(
            "GET",
            "/v1/outlets",
            include_auth=False,
            extra_headers={"Authorization": f"Bearer {bad_tok}"},
        )
        assert res.status_code == 401
        ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.auth
def test_t2_sec_f01_03_refresh_typ_jwt_rejected_on_protected_routes_401(
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F01-03: JWT carrying typ='refresh' or missing typ is rejected with 401 on protected routes."""
    secret = os.environ.get("JWT_SECRET_KEY", _DEV_JWT_PLACEHOLDER)
    now_ts = int(time.time())
    for bad_typ in ("refresh", None):
        claims: dict[str, Any] = {
            "sub": "usr_hq_mei",
            "chain_id": e2e_config.chain_id,
            "role": "hq_ops",
            "outlet_ids": ["out_bangsar_01"],
            "jti": uuid.uuid4().hex,
            "iat": now_ts,
            "exp": now_ts + 900,
        }
        if bad_typ is not None:
            claims["typ"] = bad_typ
        tok = _build_jwt_token({"alg": "HS256", "typ": "JWT"}, claims, hs256_secret=secret)
        res = public_client.request(
            "GET",
            "/v1/auth/me",
            include_auth=False,
            extra_headers={"Authorization": f"Bearer {tok}"},
        )
        assert res.status_code == 401
        ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.auth
def test_t2_sec_f01_04_malformed_and_oversized_authorization_rejected_401(
    public_client: SisaApiClient,
) -> None:
    """T2-SEC-F01-04: Non-Bearer, empty Bearer, and 8KB oversized tokens fail cleanly with 401."""
    import http.client
    from urllib.parse import urlparse

    oversized = "Bearer " + ("a" * 8192)
    for bad_hdr in ("Basic dXNlcjpwYXNz", "Bearer", "Bearer   ", "Token abc", oversized):
        try:
            res = public_client.request(
                "GET",
                "/v1/outlets",
                include_auth=False,
                extra_headers={"Authorization": bad_hdr},
            )
            assert res.status_code == 401, f"Header {bad_hdr[:20]!r} returned {res.status_code}"
            ErrorEnvelopeModel.model_validate(res.json())
        except httpx.LocalProtocolError:
            # Fall back to stdlib http.client when h11 rejects trailing whitespace (e.g. 'Bearer   ')
            parsed = urlparse(public_client.base_url)
            assert parsed.hostname is not None
            conn_cls = (
                http.client.HTTPSConnection
                if parsed.scheme == "https"
                else http.client.HTTPConnection
            )
            conn = conn_cls(parsed.hostname, parsed.port, timeout=15.0)
            try:
                req_path = f"{parsed.path.rstrip('/')}/v1/outlets"
                conn.request("GET", req_path, headers={"Authorization": bad_hdr})
                raw_resp = conn.getresponse()
                body_bytes = raw_resp.read()
                assert raw_resp.status == 401, f"Header {bad_hdr[:20]!r} returned {raw_resp.status}"
                ErrorEnvelopeModel.model_validate(json.loads(body_bytes.decode("utf-8")))
            finally:
                conn.close()


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.auth
def test_t2_sec_f01_05_public_routes_ignore_spoofed_headers_and_demo_bearer(
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F01-05: /v1/public/* ignores spoofed X-Sisa-Chain-Id and Bearer sisa-demo:* headers."""
    spoof_headers = {
        "X-Sisa-Chain-Id": e2e_config.chain_b_id,
        "Authorization": f"Bearer sisa-demo:{e2e_config.chain_b_id}:ds_admin:usr_fake",
    }
    sf = public_client.get_public_sample_forecast(extra_headers=spoof_headers)
    mc = public_client.get_public_model_card(extra_headers=spoof_headers)
    assert sf.status_code == 200 and mc.status_code == 200
    assert ForecastSeriesResponseModel.model_validate(sf.json()).outletId == "out_bangsar_01"
    assert e2e_config.chain_b_id not in sf.response.text


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.auth
def test_t2_sec_f02_01_invalid_credentials_401_and_disabled_user_403(
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F02-01: Wrong/unknown login returns 401; inactive user returns 403 USER_DISABLED."""
    disabled_email = f"disabled_{uuid.uuid4().hex[:8]}@kopikawan.my"
    disabled_user = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name="Disabled User",
        email=disabled_email,
        password=e2e_config.demo_password,
        is_active=False,
    )
    try:
        with SisaApiClient(e2e_config.api_url) as cli:
            bad_pw = cli.login(e2e_config.kopi_hq_email, "wrong-password-123")
            assert bad_pw.status_code == 401
            assert ErrorEnvelopeModel.model_validate(bad_pw.json()).code == "INVALID_CREDENTIALS"

            unknown_em = cli.login(f"nobody_{uuid.uuid4().hex[:6]}@kopikawan.my", "anypw")
            assert unknown_em.status_code == 401
            ErrorEnvelopeModel.model_validate(unknown_em.json())

            dis_res = cli.login(disabled_email, e2e_config.demo_password)
            assert dis_res.status_code == 403
            assert ErrorEnvelopeModel.model_validate(dis_res.json()).code == "USER_DISABLED"
    finally:
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [disabled_user.userId])


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.auth
def test_t2_sec_f02_02_cookie_refresh_requires_matching_csrf_header(
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F02-02: Cookie-based POST /v1/auth/refresh rejects missing or mismatched X-Sisa-CSRF."""
    with SisaApiClient(e2e_config.api_url) as cli:
        assert cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password).status_code == 200

        no_csrf = cli.refresh(use_cookie=True, include_csrf=False)
        assert no_csrf.status_code == 401
        ErrorEnvelopeModel.model_validate(no_csrf.json())

        bad_csrf = cli.refresh(use_cookie=True, csrf_token="invalid_csrf_token_xyz")
        assert bad_csrf.status_code == 401
        ErrorEnvelopeModel.model_validate(bad_csrf.json())


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.auth
def test_t2_sec_f02_03_refresh_token_reuse_revokes_entire_family(
    e2e_config: E2EConfig,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
) -> None:
    """T2-SEC-F02-03: Replaying rotated refresh token R1 revokes entire family_id (R2 also 401)."""
    with SisaApiClient(e2e_config.api_url) as cli:
        login_res = cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert login_res.status_code == 200
        r1 = str(login_res.json()["refreshToken"])

        cli._client.cookies.clear()
        ref_res = cli.refresh(r1, use_cookie=False)
        assert ref_res.status_code == 200
        r2 = str(ref_res.json()["refreshToken"])

        # Replay R1 -> triggers family reuse detection.
        replay_r1 = cli.refresh(r1, use_cookie=False)
        assert replay_r1.status_code == 401
        ErrorEnvelopeModel.model_validate(replay_r1.json())

        # Subsequent refresh with R2 MUST also fail (entire family revoked).
        replay_r2 = cli.refresh(r2, use_cookie=False)
        assert replay_r2.status_code == 401

        r1_hash = hashlib.sha256(r1.encode("utf-8")).hexdigest()
        r1_doc = mongo_db["refresh_tokens"].find_one(
            {"chain_id": e2e_config.chain_id, "token_hash": r1_hash},
        )
        assert r1_doc is not None and r1_doc.get("revoked_at") is not None
        fam_id = r1_doc["family_id"]
        fam_keys = list(
            redis_client.scan_iter(f"sisa:v1:auth:revoked_family:{e2e_config.chain_id}:{fam_id}*"),
        )
        assert len(fam_keys) >= 1


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.auth
def test_t2_sec_f02_04_logout_is_idempotent_and_revokes_tokens(
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F02-04: Calling POST /v1/auth/logout twice returns 200 and revokes bearer + refresh."""
    with SisaApiClient(e2e_config.api_url) as cli:
        login_res = cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert login_res.status_code == 200
        a1 = str(login_res.json()["accessToken"])
        r1 = str(login_res.json()["refreshToken"])

        out1 = cli.logout(refresh_token=r1, use_cookie=False, include_bearer=True)
        out2 = cli.logout(refresh_token=r1, use_cookie=False, include_bearer=False)
        assert out1.status_code == 200 and out2.status_code == 200

        with SisaApiClient(e2e_config.api_url, access_token=a1) as chk:
            assert chk.get_auth_me().status_code == 401
            assert chk.refresh(r1, use_cookie=False).status_code == 401


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.auth
@pytest.mark.slow
def test_t2_sec_f02_05_concurrent_refresh_race_at_most_one_succeeds(
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F02-05: Two concurrent refresh requests with identical R1 yield at most one 200."""
    with SisaApiClient(e2e_config.api_url) as cli:
        login_res = cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert login_res.status_code == 200
        r1 = str(login_res.json()["refreshToken"])

    def _race() -> int:
        with SisaApiClient(e2e_config.api_url) as worker:
            return worker.refresh(r1, use_cookie=False).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _: _race(), range(2)))

    assert all(c in (200, 401) for c in codes), f"Unexpected status codes: {codes}"
    assert codes.count(200) <= 1, f"Both concurrent refreshes succeeded: {codes}"


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.ingestion
def test_t2_sec_f03_01_webhook_missing_or_empty_hmac_headers_401(
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F03-01: Missing X-Sisa-Key-Id, missing X-Sisa-Signature, or empty signature returns 401."""
    payload = _make_webhook_payload("out_bangsar_01", "PST-KRP-01", "wh_missing_hdr")
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    valid_sig = sign_webhook_body(e2e_config.webhook_secret_a, raw_body)

    bad_header_sets = [
        {},
        {"X-Sisa-Key-Id": e2e_config.webhook_key_id_a},
        {"X-Sisa-Signature": valid_sig},
        {"X-Sisa-Key-Id": e2e_config.webhook_key_id_a, "X-Sisa-Signature": ""},
        {"X-Sisa-Key-Id": e2e_config.webhook_key_id_a, "X-Sisa-Signature": "sha256="},
    ]
    for hdrs in bad_header_sets:
        res = public_client.request(
            "POST",
            "/v1/ingest/pos-webhook",
            include_auth=False,
            content=raw_body,
            headers={"Content-Type": "application/json", **hdrs},
        )
        assert res.status_code == 401, f"Headers {hdrs} returned {res.status_code}"
        assert ErrorEnvelopeModel.model_validate(res.json()).code == "INVALID_WEBHOOK_SIGNATURE"


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.ingestion
def test_t2_sec_f03_02_webhook_unknown_or_inactive_key_id_401(
    public_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F03-02: Unknown or deactivated (is_active=False) webhook key_id returns 401."""
    payload = _make_webhook_payload("out_bangsar_01", "PST-KRP-01", "wh_bad_key")
    res_unk = public_client.ingest_pos_webhook(
        payload,
        key_id="whk_nonexistent_999",
        secret=e2e_config.webhook_secret_a,
    )
    assert res_unk.status_code == 401

    template = mongo_db["webhook_credentials"].find_one(
        {"chain_id": e2e_config.chain_id, "is_active": True},
    )
    assert template is not None
    inactive_kid = f"whk_inact_{uuid.uuid4().hex[:6]}"
    mongo_db["webhook_credentials"].insert_one(
        {
            "chain_id": e2e_config.chain_id,
            "key_id": inactive_kid,
            "secret_ciphertext": template["secret_ciphertext"],
            "is_active": False,
            "created_at": datetime.now(UTC),
        },
    )
    try:
        res_inact = public_client.ingest_pos_webhook(
            payload,
            key_id=inactive_kid,
            secret=e2e_config.webhook_secret_a,
        )
        assert res_inact.status_code == 401
    finally:
        mongo_db["webhook_credentials"].delete_many({"key_id": inactive_kid})


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.ingestion
def test_t2_sec_f03_03_webhook_tampered_body_or_whitespace_mismatch_401(
    api_client: SisaApiClient,
) -> None:
    """T2-SEC-F03-03: Modifying 1 byte or adding whitespace after signing fails HMAC check (401)."""
    orig = _make_webhook_payload("out_bangsar_01", "PST-KRP-01", "wh_tamper_body", units_sold=1)
    tampered = _make_webhook_payload("out_bangsar_01", "PST-KRP-01", "wh_tamper_body", units_sold=2)
    orig_bytes = json.dumps(orig, separators=(",", ":")).encode("utf-8")
    tampered_bytes = json.dumps(tampered, separators=(",", ":")).encode("utf-8")
    padded_bytes = json.dumps(orig, indent=2).encode("utf-8")

    assert api_client.webhook_secret is not None
    sig = sign_webhook_body(api_client.webhook_secret, orig_bytes)
    for bad_body in (tampered_bytes, padded_bytes):
        res = api_client.request(
            "POST",
            "/v1/ingest/pos-webhook",
            include_auth=False,
            content=bad_body,
            headers={
                "Content-Type": "application/json",
                "X-Sisa-Key-Id": api_client.webhook_key_id or "",
                "X-Sisa-Signature": sig,
            },
        )
        assert res.status_code == 401
        ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.ingestion
def test_t2_sec_f03_04_webhook_path_chain_id_mismatch_401(
    api_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F03-04: Chain A key targeting /v1/ingest/pos-webhook/chn_mamak_maju returns 401."""
    payload = _make_webhook_payload("out_mamak_kl_01", "MMK-RC-01", "wh_path_mismatch")
    res = api_client.ingest_pos_webhook(payload, chain_path_id=e2e_config.chain_b_id)
    assert res.status_code == 401
    assert ErrorEnvelopeModel.model_validate(res.json()).code == "INVALID_WEBHOOK_SIGNATURE"


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.ingestion
def test_t2_sec_f03_05_webhook_ignores_spoofed_chain_header_and_bearer(
    api_client: SisaApiClient,
    api_client_b: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F03-05: Spoofed X-Sisa-Chain-Id and Chain B JWT are ignored; key_id dictates chain_id."""
    b_token = api_client_b.ensure_authenticated()
    b_out = api_client_b.get_outlets().json()[0]["outletId"]
    b_sku = api_client_b.get_items(limit=5).json()["items"][0]["skuCode"]
    tx_id = f"wh_spoof_{uuid.uuid4().hex[:8]}"
    payload = _make_webhook_payload(b_out, b_sku, tx_id)

    res = api_client.ingest_pos_webhook(
        payload,
        extra_headers={
            "X-Sisa-Chain-Id": e2e_config.chain_b_id,
            "Authorization": f"Bearer {b_token}",
        },
    )
    # Chain A rejects Chain B outlet/sku cleanly; Chain B sales MUST remain untouched.
    assert res.status_code in (200, 400, 404, 422)
    if res.status_code == 200:
        wh = PosWebhookResponseModel.model_validate(res.json())
        assert wh.acceptedCount == 0
        assert wh.rejectedCount == 1
    assert (
        mongo_db["sales"].count_documents(
            {"meta.chain_id": e2e_config.chain_b_id, "pos_tx_id": tx_id},
        )
        == 0
    )


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.rbac
def test_t2_sec_f04_01_supervisor_unassigned_same_chain_prep_today_403(
    sup_client_a: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-SEC-F04-01: usr_sup_ali requesting unassigned same-chain out_kb_04 returns 403."""
    res = sup_client_a.get_prep_today("out_kb_04", today_myt)
    assert res.status_code == 403, res.response.text
    ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.rbac
def test_t2_sec_f04_02_supervisor_unassigned_same_chain_prep_patch_403(
    api_client: SisaApiClient,
    sup_client_a: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-SEC-F04-02: supervisor patching unassigned out_kb_04 task returns 403 without mutating KB."""
    kb_prep = PrepTodayResponseModel.model_validate(
        api_client.get_prep_today("out_kb_04", today_myt).json(),
    )
    kb_task = kb_prep.tasks[0]
    res = sup_client_a.patch_prep_task(
        kb_task.taskId,
        {"status": "completed", "actualPreppedQty": 99},
        outlet_id="out_kb_04",
        business_date=today_myt,
    )
    assert res.status_code == 403, res.response.text
    ErrorEnvelopeModel.model_validate(res.json())

    # Also test mismatched outletId query/body pointing to unassigned out_kb_04.
    bg_task = PrepTodayResponseModel.model_validate(
        sup_client_a.get_prep_today("out_bangsar_01", today_myt).json(),
    ).tasks[0]
    mismatch = sup_client_a.patch_prep_task(
        bg_task.taskId,
        {"status": "completed", "actualPreppedQty": 99, "outletId": "out_kb_04"},
        outlet_id="out_kb_04",
        business_date=today_myt,
    )
    assert mismatch.status_code in (403, 422)


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.rbac
def test_t2_sec_f04_03_supervisor_unassigned_same_chain_waste_routes_403(
    sup_client_a: SisaApiClient,
) -> None:
    """T2-SEC-F04-03: supervisor accessing out_kb_04 on /v1/waste-logs* returns 403."""
    for call in (
        sup_client_a.create_waste_log(
            {"outletId": "out_kb_04", "itemId": "itm_curry_puff", "qtyUnits": 1, "reason": "other"},
        ),
        sup_client_a.get_waste_logs(outlet_id="out_kb_04"),
        sup_client_a.get_waste_summary(outlet_id="out_kb_04", days=7),
    ):
        assert call.status_code == 403, call.response.text
        ErrorEnvelopeModel.model_validate(call.json())


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.rbac
def test_t2_sec_f04_04_non_canonical_aliased_roles_rejected(
    ds_client_a: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F04-04: Non-canonical aliased roles (admin, manager, owner, etc.) are rejected."""
    for bad_role in ("admin", "manager", "owner", "SUPER_ADMIN", ""):
        res = ds_client_a.create_user(
            {
                "email": f"badrole_{uuid.uuid4().hex[:6]}@kopikawan.my",
                "fullName": "Bad Role",
                "password": e2e_config.demo_password,
                "role": bad_role,
                "outletIds": ["out_bangsar_01"],
            },
        )
        assert res.status_code in (400, 422), f"Role {bad_role!r} returned {res.status_code}"
        ErrorEnvelopeModel.model_validate(res.json())


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.rbac
def test_t2_sec_f04_05_zero_outlet_supervisor_cannot_access_outlets(
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T2-SEC-F04-05: Supervisor with outletIds=[] receives 403 on /prep/today and empty /waste-logs."""
    email = f"zero_out_{uuid.uuid4().hex[:8]}@kopikawan.my"
    user = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=[],
        full_name="Zero Outlet Sup",
        email=email,
        password=e2e_config.demo_password,
    )
    try:
        with SisaApiClient(e2e_config.api_url) as cli:
            assert cli.login(email, e2e_config.demo_password).status_code == 200
            assert cli.get_prep_today(outlet_id=None, business_date=today_myt).status_code == 403
            assert cli.get_prep_today("out_bangsar_01", today_myt).status_code == 403

            w_res = cli.get_waste_logs()
            assert w_res.status_code == 200
            assert WasteLogPageModel.model_validate(w_res.json()).items == []

            s_res = cli.get_waste_summary(days=7)
            assert s_res.status_code == 200
            assert WasteSummaryResponseModel.model_validate(s_res.json()).entryCount == 0
    finally:
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [user.userId])


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.tenancy
def test_t2_sec_f05_01_prototype_pollution_and_nosql_ids_rejected(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-SEC-F05-01: Prototype-pollution and NoSQL injection IDs never return 500 or leak Chain B."""
    for bad_id in ("__proto__", "constructor", "prototype", '{"$ne":""}'):
        for call in (
            api_client.patch_outlet(bad_id, {"name": "Blocked"}),
            api_client.patch_item(bad_id, {"sellingPriceMyr": 4.0}),
            api_client.get_prep_today(bad_id, today_myt),
            ds_client_a.patch_user(bad_id, {"isActive": False}),
        ):
            assert call.status_code in (400, 404, 422), (
                f"Bad ID {bad_id!r} returned {call.status_code}"
            )


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.tenancy
def test_t2_sec_f05_02_cross_tenant_404_vs_same_chain_403_distinction(
    sup_client_a: SisaApiClient,
    api_client_b: SisaApiClient,
    today_myt: str,
) -> None:
    """T2-SEC-F05-02: supervisor gets 404 on Chain B outlet vs 403 on unassigned same-chain outlet."""
    b_outlet = api_client_b.get_outlets().json()[0]["outletId"]
    cross_res = sup_client_a.get_prep_today(b_outlet, today_myt)
    same_unassigned_res = sup_client_a.get_prep_today("out_kb_04", today_myt)

    assert cross_res.status_code == 404
    assert same_unassigned_res.status_code == 403


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.tenancy
def test_t2_sec_f05_03_cross_tenant_item_isolation_404_and_sku_independence(
    api_client: SisaApiClient,
    api_client_b: SisaApiClient,
) -> None:
    """T2-SEC-F05-03: Chain A patching Chain B itemId returns 404; Chain A/B SKUs stay isolated."""
    b_item = api_client_b.get_items(limit=5).json()["items"][0]
    res = api_client.patch_item(b_item["itemId"], {"sellingPriceMyr": 88.88})
    assert res.status_code == 404
    ErrorEnvelopeModel.model_validate(res.json())

    b_after = next(
        it
        for it in api_client_b.get_items(limit=20).json()["items"]
        if it["itemId"] == b_item["itemId"]
    )
    assert b_after["sellingPriceMyr"] == b_item["sellingPriceMyr"]


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.tenancy
def test_t2_sec_f05_04_cross_tenant_webhook_dedup_isolation(
    ephemeral_chain_factory: Any,
    ephemeral_auth_helper: EphemeralAuthHelper,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F05-04: Identical posTxId signed for two distinct chains succeeds independently in both."""
    c1 = ephemeral_chain_factory("wh_dedup_1")
    c2 = ephemeral_chain_factory("wh_dedup_2")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, c1)
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, c2)
    k1, s1 = ephemeral_auth_helper.provision_ephemeral_webhook(c1)
    k2, s2 = ephemeral_auth_helper.provision_ephemeral_webhook(c2)

    shared_tx = f"shared_tx_{uuid.uuid4().hex[:8]}"
    payload = _make_webhook_payload("out_e2e_01", "PST-KRP-01", shared_tx)
    with (
        SisaApiClient(e2e_config.api_url, webhook_key_id=k1, webhook_secret=s1) as cli1,
        SisaApiClient(e2e_config.api_url, webhook_key_id=k2, webhook_secret=s2) as cli2,
    ):
        r1 = cli1.ingest_pos_webhook(payload)
        r2 = cli2.ingest_pos_webhook(payload)
        assert r1.status_code == 200 and r2.status_code == 200
        assert PosWebhookResponseModel.model_validate(r1.json()).acceptedCount == 1
        assert PosWebhookResponseModel.model_validate(r2.json()).acceptedCount == 1


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.tenancy
def test_t2_sec_f05_05_cross_tenant_user_isolation_and_same_chain_email_409(
    ds_client_a: SisaApiClient,
    ds_client_b: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F05-05: Duplicate email returns 409; Chain B ds_admin gets 404 on Chain A userId."""
    dup_email = f"dup_usr_{uuid.uuid4().hex[:8]}@kopikawan.my"
    u1 = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name="First User",
        email=dup_email,
        password=e2e_config.demo_password,
    )
    try:
        dup_res = ds_client_a.create_user(
            {
                "email": dup_email,
                "fullName": "Duplicate Email User",
                "password": e2e_config.demo_password,
                "role": "supervisor",
                "outletIds": ["out_bangsar_01"],
            },
        )
        assert dup_res.status_code == 409
        ErrorEnvelopeModel.model_validate(dup_res.json())

        cross_patch = ds_client_b.patch_user(u1.userId, {"fullName": "Tampered"})
        assert cross_patch.status_code == 404
    finally:
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [u1.userId])


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.ratelimit
def test_t2_sec_f06_01_webhook_exact_limit_n_vs_n_plus_1_boundary(
    ephemeral_chain_factory: Any,
    ephemeral_auth_helper: EphemeralAuthHelper,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F06-01: Exact webhook boundary N succeeds (200) and N+1 returns 429 + Retry-After."""
    chain_id = ephemeral_chain_factory("rl_wh_exact")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    key_id, secret = ephemeral_auth_helper.provision_ephemeral_webhook(chain_id)
    clear_rate_limit_keys(redis_client)

    n = e2e_config.rl_webhook_limit
    payload = _make_webhook_payload("out_e2e_01", "PST-KRP-01", f"rl_ex_{uuid.uuid4().hex[:8]}")
    try:
        with SisaApiClient(e2e_config.api_url, webhook_key_id=key_id, webhook_secret=secret) as cli:
            for idx in range(n):
                r = cli.ingest_pos_webhook(payload)
                assert r.status_code == 200, (
                    f"Request {idx + 1}/{n} throttled early: {r.status_code}"
                )
            over = cli.ingest_pos_webhook(payload)
            assert over.status_code == 429, f"Expected 429 at N+1 ({n + 1}), got {over.status_code}"
            retry_after = int(over.response.headers["Retry-After"])
            assert retry_after >= 1
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.ratelimit
def test_t2_sec_f06_02_csv_exact_limit_m_vs_m_plus_1_boundary(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T2-SEC-F06-02: Exact CSV boundary M succeeds (200/201) and M+1 returns 429 + Retry-After."""
    chain_id = ephemeral_chain_factory("rl_csv_exact")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    clear_rate_limit_keys(redis_client)

    scoped = api_client.with_context(chain_id=chain_id, role="hq_ops")
    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=1, outlet_code="BGS-01")
    m = e2e_config.rl_csv_limit
    try:
        for idx in range(m):
            r = scoped.ingest_csv(csv_text, filename=f"exact_{idx}.csv")
            assert r.status_code in (200, 201), f"Upload {idx + 1}/{m} failed: {r.status_code}"
        over = scoped.ingest_csv(csv_text, filename="exact_over.csv")
        assert over.status_code == 429, f"Expected 429 at M+1 ({m + 1}), got {over.status_code}"
        assert int(over.response.headers["Retry-After"]) >= 1
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.ratelimit
def test_t2_sec_f06_03_csv_rate_limit_isolated_per_user_within_chain(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T2-SEC-F06-03: Exhausting CSV rate limit for hq_ops leaves ds_admin in same chain unthrottled."""
    chain_id = ephemeral_chain_factory("rl_csv_user")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    clear_rate_limit_keys(redis_client)

    hq = api_client.with_context(chain_id=chain_id, role="hq_ops")
    ds = api_client.with_context(chain_id=chain_id, role="ds_admin")
    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=1, outlet_code="BGS-01")
    try:
        hit_429 = False
        for idx in range(e2e_config.rl_csv_limit + 5):
            if hq.ingest_csv(csv_text, filename=f"u1_{idx}.csv").status_code == 429:
                hit_429 = True
                break
        assert hit_429

        res_ds = ds.ingest_csv(csv_text, filename="u2_ok.csv")
        assert res_ds.status_code in (200, 201), res_ds.response.text
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.ratelimit
def test_t2_sec_f06_04_bad_hmac_does_not_exhaust_valid_chain_bucket(
    ephemeral_chain_factory: Any,
    ephemeral_auth_helper: EphemeralAuthHelper,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F06-04: Unauthenticated invalid-HMAC probes never consume valid chain webhook quota."""
    chain_id = ephemeral_chain_factory("rl_badhmac")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    key_id, secret = ephemeral_auth_helper.provision_ephemeral_webhook(chain_id)
    clear_rate_limit_keys(redis_client)

    payload = _make_webhook_payload("out_e2e_01", "PST-KRP-01", f"rl_bad_{uuid.uuid4().hex[:8]}")
    try:
        with SisaApiClient(e2e_config.api_url) as anon:
            for _ in range(e2e_config.rl_webhook_limit + 5):
                r = anon.ingest_pos_webhook(payload, key_id=key_id, secret="wrong-secret-xyz")
                assert r.status_code == 401

        with SisaApiClient(
            e2e_config.api_url, webhook_key_id=key_id, webhook_secret=secret
        ) as valid:
            ok = valid.ingest_pos_webhook(payload)
            assert ok.status_code == 200, ok.response.text
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.ratelimit
def test_t2_sec_f06_05_rate_limit_window_recovery_allows_new_requests(
    ephemeral_chain_factory: Any,
    ephemeral_auth_helper: EphemeralAuthHelper,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F06-05: Clearing/expiring Redis rate-limit bucket restores 200 OK cleanly."""
    chain_id = ephemeral_chain_factory("rl_recov")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    key_id, secret = ephemeral_auth_helper.provision_ephemeral_webhook(chain_id)
    clear_rate_limit_keys(redis_client)

    payload = _make_webhook_payload("out_e2e_01", "PST-KRP-01", f"rl_rec_{uuid.uuid4().hex[:8]}")
    try:
        with SisaApiClient(e2e_config.api_url, webhook_key_id=key_id, webhook_secret=secret) as cli:
            for _ in range(e2e_config.rl_webhook_limit):
                assert cli.ingest_pos_webhook(payload).status_code == 200
            assert cli.ingest_pos_webhook(payload).status_code == 429

            clear_rate_limit_keys(redis_client, chain_id)
            recovered = cli.ingest_pos_webhook(payload)
            assert recovered.status_code == 200, recovered.response.text
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.pdpa
def test_t2_sec_f07_01_promote_model_overrides_raw_pii_with_caller_user_id(
    ds_client_a: SisaApiClient,
    public_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    restore_champion_state: None,
) -> None:
    """T2-SEC-F07-01: promote_model ignores raw PII in promotedBy and records caller.user_id."""
    cand_id, staged_id = _stage_qualifying_challenger(ds_client_a, mongo_db)
    me = AuthMeResponseModel.model_validate(ds_client_a.get_auth_me().json())
    raw_pii = "Ali Bin Abu <ali@secret.my>"
    try:
        promo = ds_client_a.promote_model(cand_id, body={"promotedBy": raw_pii})
        assert promo.status_code == 200, promo.response.text
        assert raw_pii not in promo.response.text

        models = ModelListResponseModel.model_validate(promo.json())
        champ = next(v for v in models.versions if v.modelVersionId == cand_id)
        assert champ.promotedBy == me.userId

        card_res = public_client.get_public_model_card()
        assert card_res.status_code == 200
        assert raw_pii not in card_res.response.text
    finally:
        if staged_id:
            mongo_db["model_versions"].delete_many({"model_version_id": staged_id})


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.pdpa
def test_t2_sec_f07_02_multi_word_malaysian_name_masked_to_initials(
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F07-02: Multi-word Malaysian name produces masked displayInitials without fullName in /me."""
    email = f"nurul_{uuid.uuid4().hex[:8]}@kopikawan.my"
    full_name = "Nurul Huda binti Ahmad"
    user = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name=full_name,
        email=email,
        password=e2e_config.demo_password,
    )
    try:
        with SisaApiClient(e2e_config.api_url) as cli:
            assert cli.login(email, e2e_config.demo_password).status_code == 200
            me_res = cli.get_auth_me()
            assert me_res.status_code == 200
            me = AuthMeResponseModel.model_validate(me_res.json())
            assert 1 <= len(me.displayInitials) <= 4
            assert me.displayInitials.isalpha() and me.displayInitials.isupper()
            assert full_name not in me_res.response.text
            assert "Nurul" not in me_res.response.text
            assert email not in me_res.response.text
    finally:
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [user.userId])


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.pdpa
def test_t2_sec_f07_03_invalid_user_payload_errors_never_echo_password(
    ds_client_a: SisaApiClient,
) -> None:
    """T2-SEC-F07-03: Validation errors on POST /v1/users never echo raw password or passwordHash."""
    secret_pw = "MySecretPassNeverEcho99!"
    for bad_payload in (
        {
            "email": "not-an-email",
            "fullName": "Bad",
            "password": secret_pw,
            "role": "supervisor",
            "outletIds": [],
        },
        {
            "email": f"ok_{uuid.uuid4().hex[:6]}@kopikawan.my",
            "fullName": "   ",
            "password": secret_pw,
            "role": "supervisor",
            "outletIds": [],
        },
        {
            "email": f"ok2_{uuid.uuid4().hex[:6]}@kopikawan.my",
            "fullName": "Weak",
            "password": "",
            "role": "supervisor",
            "outletIds": [],
        },
    ):
        res = ds_client_a.create_user(bad_payload)
        assert res.status_code in (400, 422)
        assert secret_pw not in res.response.text
        assert "passwordHash" not in res.response.text


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.pdpa
def test_t2_sec_f07_04_non_ds_admin_rejected_403_on_all_users_endpoints(
    api_client: SisaApiClient,
    sup_client_a: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T2-SEC-F07-04: hq_ops and supervisor receive 403 across GET/POST/PATCH /v1/users*."""
    for cli in (api_client, sup_client_a):
        for call in (
            cli.list_users(),
            cli.create_user(
                {
                    "email": "blocked@kopikawan.my",
                    "fullName": "Blocked",
                    "password": e2e_config.demo_password,
                    "role": "supervisor",
                    "outletIds": [],
                },
            ),
            cli.patch_user("usr_sup_ali", {"isActive": False}),
        ):
            assert call.status_code == 403
            ErrorEnvelopeModel.model_validate(call.json())


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.pdpa
def test_t2_sec_f07_05_mongo_ops_docs_store_opaque_user_ids_only(
    sup_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T2-SEC-F07-05: MongoDB prep_tasks and waste_logs store opaque user_ids with zero raw PII."""
    me = AuthMeResponseModel.model_validate(sup_client_a.get_auth_me().json())
    task = PrepTodayResponseModel.model_validate(
        sup_client_a.get_prep_today("out_bangsar_01", today_myt).json(),
    ).tasks[0]
    waste_id: str | None = None
    try:
        assert (
            sup_client_a.patch_prep_task(
                task.taskId,
                {"status": "completed", "actualPreppedQty": 19},
                outlet_id="out_bangsar_01",
                business_date=today_myt,
            ).status_code
            == 200
        )
        w_res = sup_client_a.create_waste_log(
            {
                "outletId": "out_bangsar_01",
                "itemId": "itm_curry_puff",
                "qtyUnits": 2,
                "reason": "other",
                "idempotencyKey": f"pdpa_db_{uuid.uuid4().hex[:8]}",
            },
        )
        assert w_res.status_code == 201
        waste_id = w_res.json()["wasteLogId"]

        pt_doc = mongo_db["prep_tasks"].find_one(
            {"chain_id": e2e_config.chain_id, "task_id": task.taskId, "business_date": today_myt},
        )
        assert pt_doc is not None
        assert "full_name" not in pt_doc and "email" not in pt_doc
        if pt_doc.get("updated_by"):
            assert pt_doc["updated_by"] == me.userId

        wl_doc = mongo_db["waste_logs"].find_one(
            {"chain_id": e2e_config.chain_id, "waste_log_id": waste_id},
        )
        assert wl_doc is not None
        assert "full_name" not in wl_doc and "email" not in wl_doc
        if wl_doc.get("logged_by_user_id"):
            assert wl_doc["logged_by_user_id"] == me.userId
    finally:
        _restore_prep_task_state(
            mongo_db,
            redis_client,
            e2e_config.chain_id,
            "out_bangsar_01",
            today_myt,
            task,
            sup_client_a,
        )
        if waste_id:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": waste_id},
            )
            _clear_waste_summary_cache(redis_client, e2e_config.chain_id)


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.prodguard
def test_t2_sec_f08_01_production_guard_fails_on_missing_jwt_secret(tmp_path: Path) -> None:
    """T2-SEC-F08-01: APP_ENV=production with missing/empty JWT_SECRET_KEY fails fast."""
    strong_wh = uuid.uuid4().hex + uuid.uuid4().hex
    for val in (None, ""):
        proc = _run_api_prod_guard_probe(
            tmp_path,
            {
                "APP_ENV": "production",
                "JWT_SECRET_KEY": val,
                "WEBHOOK_MASTER_KEY": strong_wh,
                "ENABLE_DEMO_LOGIN": "false",
            },
        )
        assert proc.returncode != 0, "Expected fail-fast exit when JWT_SECRET_KEY is missing/empty"


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.prodguard
def test_t2_sec_f08_02_production_guard_fails_on_short_secrets(tmp_path: Path) -> None:
    """T2-SEC-F08-02: APP_ENV=production with < 32-char signing secrets fails fast."""
    strong_key = uuid.uuid4().hex + uuid.uuid4().hex
    for overrides in (
        {"JWT_SECRET_KEY": "short-jwt-key", "WEBHOOK_MASTER_KEY": strong_key},
        {"JWT_SECRET_KEY": strong_key, "WEBHOOK_MASTER_KEY": "short-wh-key"},
    ):
        proc = _run_api_prod_guard_probe(
            tmp_path,
            {"APP_ENV": "production", "ENABLE_DEMO_LOGIN": "false", **overrides},
        )
        assert proc.returncode != 0, f"Expected fail-fast on short secret: {overrides}"


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.prodguard
def test_t2_sec_f08_03_production_guard_fails_on_placeholder_secrets(tmp_path: Path) -> None:
    """T2-SEC-F08-03: APP_ENV=production rejects >=32-char .env.example dev-only placeholders."""
    strong_key = uuid.uuid4().hex + uuid.uuid4().hex
    for overrides in (
        {"JWT_SECRET_KEY": _DEV_JWT_PLACEHOLDER, "WEBHOOK_MASTER_KEY": strong_key},
        {"JWT_SECRET_KEY": strong_key, "WEBHOOK_MASTER_KEY": _DEV_WEBHOOK_PLACEHOLDER},
    ):
        proc = _run_api_prod_guard_probe(
            tmp_path,
            {"APP_ENV": "production", "ENABLE_DEMO_LOGIN": "false", **overrides},
        )
        assert proc.returncode != 0, f"Expected fail-fast on placeholder secret: {overrides}"


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.prodguard
def test_t2_sec_f08_04_production_guard_fails_or_disables_demo_login(tmp_path: Path) -> None:
    """T2-SEC-F08-04: APP_ENV=production refuses ENABLE_DEMO_LOGIN=true or forces demoLoginEnabled=False."""
    strong_jwt = uuid.uuid4().hex + uuid.uuid4().hex
    strong_wh = uuid.uuid4().hex + uuid.uuid4().hex
    proc = _run_api_prod_guard_probe(
        tmp_path,
        {
            "APP_ENV": "production",
            "JWT_SECRET_KEY": strong_jwt,
            "WEBHOOK_MASTER_KEY": strong_wh,
            "ENABLE_DEMO_LOGIN": "true",
        },
    )
    assert proc.returncode != 0, "Expected APP_ENV=production + ENABLE_DEMO_LOGIN=true to fail fast"


@pytest.mark.tier2
@pytest.mark.security
@pytest.mark.prodguard
def test_t2_sec_f08_05_production_guard_case_insensitive_app_env(tmp_path: Path) -> None:
    """T2-SEC-F08-05: APP_ENV=PRODUCTION (uppercase) enforces the same fail-fast secret guard."""
    proc = _run_api_prod_guard_probe(
        tmp_path,
        {
            "APP_ENV": "PRODUCTION",
            "JWT_SECRET_KEY": _DEV_JWT_PLACEHOLDER,
            "WEBHOOK_MASTER_KEY": _DEV_WEBHOOK_PLACEHOLDER,
            "ENABLE_DEMO_LOGIN": "false",
        },
    )
    assert proc.returncode != 0, "Expected APP_ENV=PRODUCTION to enforce production guard"


# =============================================================================
# TIER 3 — Pairwise Cross-Feature Security Combinations (10 Tests)
# =============================================================================


@pytest.mark.tier3
@pytest.mark.security
@pytest.mark.auth
@pytest.mark.rbac
@pytest.mark.tenancy
def test_t3_sec_01_auth_rbac_tenancy_supervisor_matrix(
    sup_client_a: SisaApiClient,
    api_client_b: SisaApiClient,
    today_myt: str,
) -> None:
    """T3-SEC-01: Auth + RBAC + Tenancy matrix (200 assigned, 403 unassigned same-chain, 404 Chain B)."""
    me = AuthMeResponseModel.model_validate(sup_client_a.get_auth_me().json())
    assert "out_bangsar_01" in me.outletIds
    assert "out_kb_04" not in me.outletIds
    b_outlet = api_client_b.get_outlets().json()[0]["outletId"]

    assert sup_client_a.get_prep_today("out_bangsar_01", today_myt).status_code == 200
    assert sup_client_a.get_prep_today("out_kb_04", today_myt).status_code == 403
    assert sup_client_a.get_prep_today(b_outlet, today_myt).status_code == 404


@pytest.mark.tier3
@pytest.mark.security
@pytest.mark.ingestion
@pytest.mark.tenancy
@pytest.mark.ratelimit
def test_t3_sec_02_webhook_hmac_tenancy_and_rate_limit_isolation(
    ephemeral_chain_factory: Any,
    ephemeral_auth_helper: EphemeralAuthHelper,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
) -> None:
    """T3-SEC-02: Signed webhooks isolate dedup, sales, and 429 buckets across two tenants."""
    c1 = ephemeral_chain_factory("t3_wh_1")
    c2 = ephemeral_chain_factory("t3_wh_2")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, c1)
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, c2)
    k1, s1 = ephemeral_auth_helper.provision_ephemeral_webhook(c1)
    k2, s2 = ephemeral_auth_helper.provision_ephemeral_webhook(c2)
    clear_rate_limit_keys(redis_client)

    shared_tx = f"t3_wh_{uuid.uuid4().hex[:8]}"
    payload = _make_webhook_payload("out_e2e_01", "PST-KRP-01", shared_tx)
    try:
        with (
            SisaApiClient(e2e_config.api_url, webhook_key_id=k1, webhook_secret=s1) as cli1,
            SisaApiClient(e2e_config.api_url, webhook_key_id=k2, webhook_secret=s2) as cli2,
        ):
            assert (
                PosWebhookResponseModel.model_validate(
                    cli1.ingest_pos_webhook(payload).json()
                ).acceptedCount
                == 1
            )
            for _ in range(e2e_config.rl_webhook_limit):
                if cli1.ingest_pos_webhook(payload).status_code == 429:
                    break
            assert cli1.ingest_pos_webhook(payload).status_code == 429
            assert (
                PosWebhookResponseModel.model_validate(
                    cli2.ingest_pos_webhook(payload).json()
                ).acceptedCount
                == 1
            )
            assert (
                mongo_db["sales"].count_documents({"meta.chain_id": c1, "pos_tx_id": shared_tx})
                == 1
            )
            assert (
                mongo_db["sales"].count_documents({"meta.chain_id": c2, "pos_tx_id": shared_tx})
                == 1
            )
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier3
@pytest.mark.security
@pytest.mark.auth
def test_t3_sec_03_refresh_rotation_logout_and_protected_routes(
    e2e_config: E2EConfig,
) -> None:
    """T3-SEC-03: Login -> A1 works -> Refresh R1->R2 -> A2 works -> Logout -> A2 & R2 both 401."""
    with SisaApiClient(e2e_config.api_url) as cli:
        l_res = cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert l_res.status_code == 200
        r1 = str(l_res.json()["refreshToken"])
        assert cli.get_outlets().status_code == 200

        cli._client.cookies.clear()
        ref_res = cli.refresh(r1, use_cookie=False)
        assert ref_res.status_code == 200
        a2 = str(ref_res.json()["accessToken"])
        r2 = str(ref_res.json()["refreshToken"])
        assert cli.get_outlets().status_code == 200

        assert (
            cli.logout(refresh_token=r2, use_cookie=False, include_bearer=True).status_code == 200
        )
        with SisaApiClient(e2e_config.api_url, access_token=a2) as post_out:
            assert post_out.get_prep_today("out_bangsar_01").status_code == 401
            assert post_out.refresh(r2, use_cookie=False).status_code == 401


@pytest.mark.tier3
@pytest.mark.security
@pytest.mark.auth
@pytest.mark.rbac
@pytest.mark.pdpa
def test_t3_sec_04_admin_user_create_login_rbac_and_pdpa(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T3-SEC-04: New out_jb_03 supervisor logs in, patches JB, gets 403 on Bangsar, emits zero PII."""
    jb_email = f"jb_sup_{uuid.uuid4().hex[:8]}@kopikawan.my"
    jb_name = "Harith Johor Supervisor"
    jb_user = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_jb_03"],
        full_name=jb_name,
        email=jb_email,
        password=e2e_config.demo_password,
    )
    orig_task: PrepTaskModel | None = None
    waste_id: str | None = None
    try:
        with SisaApiClient(e2e_config.api_url) as jb_cli:
            assert jb_cli.login(jb_email, e2e_config.demo_password).status_code == 200
            me = AuthMeResponseModel.model_validate(jb_cli.get_auth_me().json())
            assert [o.outletId for o in me.assignedOutlets] == ["out_jb_03"]
            assert jb_cli.get_prep_today("out_bangsar_01", today_myt).status_code == 403

            orig_task = PrepTodayResponseModel.model_validate(
                jb_cli.get_prep_today("out_jb_03", today_myt).json(),
            ).tasks[0]
            assert (
                jb_cli.patch_prep_task(
                    orig_task.taskId,
                    {"status": "completed", "actualPreppedQty": 14},
                    outlet_id="out_jb_03",
                    business_date=today_myt,
                ).status_code
                == 200
            )
            w_res = jb_cli.create_waste_log(
                {
                    "outletId": "out_jb_03",
                    "itemId": "itm_curry_puff",
                    "qtyUnits": 1,
                    "reason": "other",
                    "idempotencyKey": f"t3_jb_{uuid.uuid4().hex[:8]}",
                },
            )
            assert w_res.status_code == 201
            waste_id = w_res.json()["wasteLogId"]

        for ops_res in (
            api_client.get_prep_today("out_jb_03", today_myt),
            api_client.get_waste_logs(outlet_id="out_jb_03", limit=10),
        ):
            assert ops_res.status_code == 200
            assert jb_name not in ops_res.response.text
            assert jb_email not in ops_res.response.text
    finally:
        if orig_task is not None:
            _restore_prep_task_state(
                mongo_db,
                redis_client,
                e2e_config.chain_id,
                "out_jb_03",
                today_myt,
                orig_task,
            )
        if waste_id:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": waste_id},
            )
            _clear_waste_summary_cache(redis_client, e2e_config.chain_id)
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [jb_user.userId])


@pytest.mark.tier3
@pytest.mark.security
@pytest.mark.auth
@pytest.mark.rbac
@pytest.mark.tenancy
def test_t3_sec_05_user_disable_auth_revocation_and_cross_chain_404(
    ds_client_a: SisaApiClient,
    ds_client_b: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
) -> None:
    """T3-SEC-05: Disabling user blocks login and refresh; Chain B ds_admin gets 404 patching it."""
    email = f"disable_{uuid.uuid4().hex[:8]}@kopikawan.my"
    user = _create_temp_user(
        ds_client_a,
        role="hq_ops",
        outlet_ids=["out_bangsar_01"],
        full_name="To Disable",
        email=email,
        password=e2e_config.demo_password,
    )
    try:
        with SisaApiClient(e2e_config.api_url) as cli:
            l_res = cli.login(email, e2e_config.demo_password)
            assert l_res.status_code == 200
            refresh_tok = str(l_res.json()["refreshToken"])

            assert ds_client_b.patch_user(user.userId, {"isActive": False}).status_code == 404
            assert ds_client_a.patch_user(user.userId, {"isActive": False}).status_code == 200

            assert cli.login(email, e2e_config.demo_password).status_code == 403
            cli._client.cookies.clear()
            assert cli.refresh(refresh_tok, use_cookie=False).status_code in (401, 403)
    finally:
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [user.userId])


@pytest.mark.tier3
@pytest.mark.security
@pytest.mark.rbac
@pytest.mark.ratelimit
def test_t3_sec_06_csv_rate_limit_enforced_after_rbac_check(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T3-SEC-06: supervisor receives 403 before consuming CSV limit; hq_ops hits 429 at M+1."""
    chain_id = ephemeral_chain_factory("t3_csv_rbac")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    clear_rate_limit_keys(redis_client)

    sup = api_client.with_context(chain_id=chain_id, role="supervisor")
    hq = api_client.with_context(chain_id=chain_id, role="hq_ops")
    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=1, outlet_code="BGS-01")
    try:
        assert sup.ingest_csv(csv_text, filename="sup_denied.csv").status_code == 403
        assert list(redis_client.scan_iter(f"sisa:v1:rl:csv:{chain_id}:*")) == []

        for idx in range(e2e_config.rl_csv_limit):
            r = hq.ingest_csv(csv_text, filename=f"hq_{idx}.csv")
            assert r.status_code in (200, 201)
        over = hq.ingest_csv(csv_text, filename="hq_over.csv")
        assert over.status_code == 429
        assert int(over.response.headers["Retry-After"]) >= 1
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier3
@pytest.mark.security
@pytest.mark.rbac
@pytest.mark.pdpa
@pytest.mark.tenancy
def test_t3_sec_07_model_promotion_rbac_pdpa_and_tenancy(
    api_client: SisaApiClient,
    ds_client_a: SisaApiClient,
    ds_client_b: SisaApiClient,
    public_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    restore_champion_state: None,
) -> None:
    """T3-SEC-07: hq_ops gets 403 promoting; ds_admin overrides PII promotedBy; Chain B gets 404."""
    # Force a fresh Chain-A-only challenger so Chain B never observes it in __global__
    cand_id, staged_id = _stage_qualifying_challenger(ds_client_a, mongo_db, force_new=True)
    me = AuthMeResponseModel.model_validate(ds_client_a.get_auth_me().json())
    raw_pii = "Farid Hakim Secret Name"
    try:
        assert api_client.promote_model(cand_id, body={"promotedBy": raw_pii}).status_code == 403

        promo = ds_client_a.promote_model(cand_id, body={"promotedBy": raw_pii})
        assert promo.status_code == 200
        assert raw_pii not in promo.response.text
        champ = next(
            v
            for v in ModelListResponseModel.model_validate(promo.json()).versions
            if v.modelVersionId == cand_id
        )
        assert champ.promotedBy == me.userId

        assert raw_pii not in public_client.get_public_model_card().response.text
        assert ds_client_b.promote_model(cand_id, body={}).status_code == 404
    finally:
        if staged_id:
            # Scope cleanup strictly to Chain A's staged model row
            mongo_db["model_versions"].delete_many(
                {"chain_id": ds_client_a.chain_id, "model_version_id": staged_id}
            )


@pytest.mark.tier3
@pytest.mark.security
@pytest.mark.auth
@pytest.mark.rbac
def test_t3_sec_08_supervisor_outlet_reassignment_reflected_on_refresh(
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T3-SEC-08: Reassigning supervisor outletIds via PATCH /v1/users/{id} updates RBAC after refresh."""
    email = f"reassign_{uuid.uuid4().hex[:8]}@kopikawan.my"
    user = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name="Reassign Sup",
        email=email,
        password=e2e_config.demo_password,
    )
    try:
        with SisaApiClient(e2e_config.api_url) as cli:
            l_res = cli.login(email, e2e_config.demo_password)
            assert l_res.status_code == 200
            r1 = str(l_res.json()["refreshToken"])
            assert cli.get_prep_today("out_bangsar_01", today_myt).status_code == 200
            assert cli.get_prep_today("out_gtown_02", today_myt).status_code == 403

            assert (
                ds_client_a.patch_user(user.userId, {"outletIds": ["out_gtown_02"]}).status_code
                == 200
            )
            cli._client.cookies.clear()
            assert cli.refresh(r1, use_cookie=False).status_code == 200
            assert cli.get_prep_today("out_gtown_02", today_myt).status_code == 200
            assert cli.get_prep_today("out_bangsar_01", today_myt).status_code == 403
    finally:
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [user.userId])


@pytest.mark.tier3
@pytest.mark.security
@pytest.mark.auth
@pytest.mark.ingestion
def test_t3_sec_09_webhook_vs_user_jwt_auth_isolation(
    api_client: SisaApiClient,
    public_client: SisaApiClient,
    e2e_config: E2EConfig,
) -> None:
    """T3-SEC-09: User JWT fails on /v1/ingest/pos-webhook (401); webhook HMAC fails on /v1/outlets (401)."""
    payload = _make_webhook_payload("out_bangsar_01", "PST-KRP-01", "t3_iso_jwt")
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

    # User JWT alone (without HMAC headers) must fail on webhook endpoint.
    wh_with_jwt = api_client.ingest_pos_webhook(payload, include_signature=False, include_auth=True)
    assert wh_with_jwt.status_code == 401

    # Webhook HMAC headers alone (without user JWT) must fail on user-protected routes.
    sig = sign_webhook_body(e2e_config.webhook_secret_a, raw_body)
    outlets_with_hmac = public_client.request(
        "GET",
        "/v1/outlets",
        include_auth=False,
        extra_headers={"X-Sisa-Key-Id": e2e_config.webhook_key_id_a, "X-Sisa-Signature": sig},
    )
    assert outlets_with_hmac.status_code == 401


@pytest.mark.tier3
@pytest.mark.security
@pytest.mark.auth
@pytest.mark.infra
def test_t3_sec_10_nginx_proxy_auth_cookies_csrf_and_no_store(
    e2e_config: E2EConfig,
) -> None:
    """T3-SEC-10: /web Nginx proxy forwards /v1/auth/{config,login,refresh,logout} cookies and CSRF."""
    with SisaApiClient(e2e_config.web_url) as web_cli:
        cfg_res = web_cli.get_auth_config()
        assert cfg_res.status_code == 200, cfg_res.response.text
        AuthConfigModel.model_validate(cfg_res.json())

        login_res = web_cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert login_res.status_code == 200, login_res.response.text
        assert "no-store" in login_res.response.headers.get("cache-control", "").lower()

        ref_res = web_cli.refresh(use_cookie=True)
        assert ref_res.status_code == 200, ref_res.response.text

        out_res = web_cli.logout(use_cookie=True, include_bearer=True)
        assert out_res.status_code == 200


# =============================================================================
# TIER 4 — Real-World Security Scenarios (6 Scenarios)
# =============================================================================


@pytest.mark.tier4
@pytest.mark.security
@pytest.mark.auth
@pytest.mark.rbac
@pytest.mark.pdpa
def test_t4_sec_01_shared_kitchen_tablet_shift_handover_and_offline_replay(
    sup_client_a: SisaApiClient,
    ds_client_a: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
) -> None:
    """T4-SEC-01: Shared tablet shift handover revokes Shift-1 session and isolates Shift-2 supervisor."""
    s1_name = "ShiftOne Morning"
    s1_email = f"shift1_{uuid.uuid4().hex[:8]}@kopikawan.my"
    s2_name = "ShiftTwo Kelantan"
    s2_email = f"shift2_{uuid.uuid4().hex[:8]}@kopikawan.my"
    u1 = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name=s1_name,
        email=s1_email,
        password=e2e_config.demo_password,
    )
    u2 = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_kb_04"],
        full_name=s2_name,
        email=s2_email,
        password=e2e_config.demo_password,
    )
    created_waste_ids: list[str] = []
    reset_tasks: list[tuple[str, PrepTaskModel]] = []
    try:
        # Shift 1 supervisor operates out_bangsar_01 via browser cookie+CSRF flow and logs out.
        with SisaApiClient(e2e_config.api_url) as tablet:
            l1 = tablet.login(s1_email, e2e_config.demo_password)
            assert l1.status_code == 200
            a1 = str(l1.json()["accessToken"])
            r1 = str(l1.json()["refreshToken"])

            bg_tasks = PrepTodayResponseModel.model_validate(
                tablet.get_prep_today("out_bangsar_01", today_myt).json(),
            ).tasks[:2]
            for idx, tsk in enumerate(bg_tasks):
                reset_tasks.append(("out_bangsar_01", tsk))
                p = tablet.patch_prep_task(
                    tsk.taskId,
                    {
                        "status": "completed",
                        "actualPreppedQty": 20 + idx,
                        "idempotencyKey": f"t4_s1_{idx}_{uuid.uuid4().hex[:6]}",
                    },
                    outlet_id="out_bangsar_01",
                    business_date=today_myt,
                )
                assert p.status_code == 200
            w1 = tablet.create_waste_log(
                {
                    "outletId": "out_bangsar_01",
                    "itemId": "itm_curry_puff",
                    "qtyUnits": 2,
                    "reason": "other",
                    "idempotencyKey": f"t4_s1_w_{uuid.uuid4().hex[:8]}",
                },
            )
            assert w1.status_code == 201
            created_waste_ids.append(w1.json()["wasteLogId"])
            assert tablet.logout(use_cookie=True, include_bearer=True).status_code == 200

        # Old Shift 1 tokens must be completely unusable on the shared tablet.
        with SisaApiClient(e2e_config.api_url, access_token=a1) as stale:
            assert stale.get_prep_today("out_bangsar_01", today_myt).status_code == 401
            assert stale.refresh(r1, use_cookie=False).status_code == 401

        # Shift 2 supervisor logs in for out_kb_04, cannot touch out_bangsar_01, and replays idempotent checkoff.
        with SisaApiClient(e2e_config.api_url) as tablet2:
            assert tablet2.login(s2_email, e2e_config.demo_password).status_code == 200
            assert tablet2.get_prep_today("out_bangsar_01", today_myt).status_code == 403
            kb_res = tablet2.get_prep_today("out_kb_04", today_myt)
            assert kb_res.status_code == 200
            assert s1_name not in kb_res.response.text and s1_email not in kb_res.response.text

            kb_task = PrepTodayResponseModel.model_validate(kb_res.json()).tasks[0]
            reset_tasks.append(("out_kb_04", kb_task))
            idem_kb = f"t4_s2_replay_{uuid.uuid4().hex[:8]}"
            for _ in range(2):
                rep = tablet2.patch_prep_task(
                    kb_task.taskId,
                    {"status": "completed", "actualPreppedQty": 18, "idempotencyKey": idem_kb},
                    outlet_id="out_kb_04",
                    business_date=today_myt,
                )
                assert rep.status_code == 200
                assert s1_name not in rep.response.text
    finally:
        for oid, tsk in reset_tasks:
            _restore_prep_task_state(
                mongo_db,
                redis_client,
                e2e_config.chain_id,
                oid,
                today_myt,
                tsk,
                sup_client_a if oid == "out_bangsar_01" else None,
            )
        if created_waste_ids:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": {"$in": created_waste_ids}},
            )
            _clear_waste_summary_cache(redis_client, e2e_config.chain_id)
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [u1.userId, u2.userId])


@pytest.mark.tier4
@pytest.mark.security
@pytest.mark.ingestion
@pytest.mark.tenancy
@pytest.mark.ratelimit
def test_t4_sec_02_rogue_pos_webhook_replay_tampering_and_chain_spoofing(
    ephemeral_chain_factory: Any,
    ephemeral_auth_helper: EphemeralAuthHelper,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
) -> None:
    """T4-SEC-02: Attacker replay, body tamper, path mismatch, header spoof, and flood stay contained."""
    chain_id = ephemeral_chain_factory("t4_rogue_wh")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, chain_id)
    key_id, secret = ephemeral_auth_helper.provision_ephemeral_webhook(chain_id)
    clear_rate_limit_keys(redis_client)

    tx_id = f"t4_wh_{uuid.uuid4().hex[:8]}"
    orig = _make_webhook_payload("out_e2e_01", "PST-KRP-01", tx_id, units_sold=1)
    orig_bytes = json.dumps(orig, separators=(",", ":")).encode("utf-8")
    sig = sign_webhook_body(secret, orig_bytes)
    b_sales_before = mongo_db["sales"].count_documents({"meta.chain_id": e2e_config.chain_b_id})

    try:
        with SisaApiClient(e2e_config.api_url, webhook_key_id=key_id, webhook_secret=secret) as cli:
            # 1. Legitimate request + exact replay (deduplicated).
            assert (
                PosWebhookResponseModel.model_validate(
                    cli.ingest_pos_webhook(orig).json()
                ).acceptedCount
                == 1
            )
            assert (
                PosWebhookResponseModel.model_validate(
                    cli.ingest_pos_webhook(orig).json()
                ).deduplicatedCount
                == 1
            )

            # 2. Tamper quantity keeping original signature -> 401.
            tampered = _make_webhook_payload("out_e2e_01", "PST-KRP-01", tx_id, units_sold=999)
            tamper_res = cli.request(
                "POST",
                "/v1/ingest/pos-webhook",
                include_auth=False,
                content=json.dumps(tampered, separators=(",", ":")).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-Sisa-Key-Id": key_id,
                    "X-Sisa-Signature": sig,
                },
            )
            assert tamper_res.status_code == 401

            # 3. Path chainId mismatch targeting Chain B -> 401.
            assert (
                cli.ingest_pos_webhook(orig, chain_path_id=e2e_config.chain_b_id).status_code == 401
            )

            # 4. Spoofed X-Sisa-Chain-Id ignored (still lands in chain_id dedup, never Chain B).
            spoof_res = cli.ingest_pos_webhook(
                orig,
                extra_headers={"X-Sisa-Chain-Id": e2e_config.chain_b_id},
            )
            assert spoof_res.status_code == 200
            assert PosWebhookResponseModel.model_validate(spoof_res.json()).deduplicatedCount == 1

            # 5. Flood burst hits 429 + Retry-After.
            hit_429 = False
            for _ in range(e2e_config.rl_webhook_limit + 5):
                burst = cli.ingest_pos_webhook(orig)
                if burst.status_code == 429:
                    assert int(burst.response.headers["Retry-After"]) >= 1
                    hit_429 = True
                    break
            assert hit_429

        assert (
            mongo_db["sales"].count_documents({"meta.chain_id": e2e_config.chain_b_id})
            == b_sales_before
        )
    finally:
        clear_rate_limit_keys(redis_client)


@pytest.mark.tier4
@pytest.mark.security
@pytest.mark.auth
@pytest.mark.rbac
@pytest.mark.tenancy
def test_t4_sec_03_disgruntled_supervisor_lateral_movement_and_escalation(
    sup_client_a: SisaApiClient,
    api_client_b: SisaApiClient,
    today_myt: str,
) -> None:
    """T4-SEC-03: Supervisor lateral movement (KB=403), privilege escalation (403), and Chain B (404)."""
    b_outlet = api_client_b.get_outlets().json()[0]["outletId"]
    b_item = api_client_b.get_items(limit=5).json()["items"][0]["itemId"]
    b_task = (
        PrepTodayResponseModel.model_validate(
            api_client_b.get_prep_today(b_outlet, today_myt).json(),
        )
        .tasks[0]
        .taskId
    )

    # 1. Lateral movement to unassigned same-chain out_kb_04 -> 403.
    for call in (
        sup_client_a.get_prep_today("out_kb_04", today_myt),
        sup_client_a.patch_prep_task(
            "tsk_out_kb_04_itm_curry_puff_08",
            {"status": "completed", "actualPreppedQty": 5},
            outlet_id="out_kb_04",
            business_date=today_myt,
        ),
        sup_client_a.create_waste_log(
            {"outletId": "out_kb_04", "itemId": "itm_curry_puff", "qtyUnits": 1, "reason": "other"},
        ),
        sup_client_a.get_waste_logs(outlet_id="out_kb_04"),
    ):
        assert call.status_code == 403

    # 2. Privilege escalation + forged X-Sisa-Role: ds_admin header -> still 403.
    escalation_calls: tuple[tuple[str, str, dict[str, Any]], ...] = (
        ("GET", f"/v1/forecasts/grid?outletId=out_bangsar_01&businessDate={today_myt}", {}),
        ("POST", "/v1/models/seasonal_naive_v1.0.0/promote", {"json": {}}),
        ("GET", "/v1/users", {}),
        (
            "POST",
            "/v1/ingest/csv",
            {"files": {"file": ("probe.csv", b"date,outlet_code,sku_code,qty_sold\n", "text/csv")}},
        ),
    )
    for method, path, req_kwargs in escalation_calls:
        r = sup_client_a.request(
            method,
            path,
            extra_headers={"X-Sisa-Role": "ds_admin"},
            **req_kwargs,
        )
        assert r.status_code == 403

    # 3. Cross-tenant ID enumeration -> 404 (never 403).
    assert sup_client_a.get_prep_today(b_outlet, today_myt).status_code == 404
    assert sup_client_a.get_waste_logs(outlet_id=b_outlet).status_code == 404
    assert (
        sup_client_a.patch_prep_task(
            b_task,
            {"status": "completed", "actualPreppedQty": 1},
            outlet_id=b_outlet,
            business_date=today_myt,
        ).status_code
        == 404
    )
    assert (
        sup_client_a.create_waste_log(
            {"outletId": b_outlet, "itemId": b_item, "qtyUnits": 1, "reason": "other"},
        ).status_code
        == 404
    )


@pytest.mark.tier4
@pytest.mark.security
@pytest.mark.auth
def test_t4_sec_04_compromised_refresh_token_theft_and_family_revocation(
    e2e_config: E2EConfig,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
) -> None:
    """T4-SEC-04: Stolen refresh token R1 replay triggers family revocation; fresh login recovers."""
    with SisaApiClient(e2e_config.api_url) as leg_cli, SisaApiClient(e2e_config.api_url) as atk_cli:
        l1 = leg_cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert l1.status_code == 200
        r1 = str(l1.json()["refreshToken"])

        # Legitimate user rotates R1 -> R2.
        leg_cli._client.cookies.clear()
        r2_res = leg_cli.refresh(r1, use_cookie=False)
        assert r2_res.status_code == 200
        r2 = str(r2_res.json()["refreshToken"])

        # Attacker replays stolen R1 -> 401 + whole family revoked.
        assert atk_cli.refresh(r1, use_cookie=False).status_code == 401
        assert leg_cli.refresh(r2, use_cookie=False).status_code == 401

        r1_hash = hashlib.sha256(r1.encode("utf-8")).hexdigest()
        r1_doc = mongo_db["refresh_tokens"].find_one(
            {"chain_id": e2e_config.chain_id, "token_hash": r1_hash},
        )
        assert r1_doc is not None and r1_doc.get("revoked_at") is not None
        fam_id = r1_doc["family_id"]
        assert any(
            redis_client.scan_iter(f"sisa:v1:auth:revoked_family:{e2e_config.chain_id}:{fam_id}*"),
        )

        # Legitimate user re-authenticates with fresh family_id.
        l2 = leg_cli.login(e2e_config.kopi_hq_email, e2e_config.demo_password)
        assert l2.status_code == 200
        r_fresh_hash = hashlib.sha256(str(l2.json()["refreshToken"]).encode("utf-8")).hexdigest()
        fresh_doc = mongo_db["refresh_tokens"].find_one(
            {"chain_id": e2e_config.chain_id, "token_hash": r_fresh_hash},
        )
        assert fresh_doc is not None and fresh_doc["family_id"] != fam_id


@pytest.mark.tier4
@pytest.mark.security
@pytest.mark.rbac
@pytest.mark.tenancy
@pytest.mark.pdpa
def test_t4_sec_05_full_chain_lifecycle_pdpa_audit(
    api_client: SisaApiClient,
    sup_client_a: SisaApiClient,
    ds_client_a: SisaApiClient,
    ds_client_b: SisaApiClient,
    public_client: SisaApiClient,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt: str,
    restore_champion_state: None,
) -> None:
    """T4-SEC-05: Full lifecycle PDPA audit verifies zero raw staff PII across ops, public, DB, & logs."""
    sentinel_name = "Zainab Binti Yusof"
    sentinel_email = f"zainab_pdpa_{uuid.uuid4().hex[:8]}@kopikawan.my"
    user = _create_temp_user(
        ds_client_a,
        role="supervisor",
        outlet_ids=["out_bangsar_01"],
        full_name=sentinel_name,
        email=sentinel_email,
        password=e2e_config.demo_password,
    )
    cand_id, staged_id = _stage_qualifying_challenger(ds_client_a, mongo_db)
    waste_id: str | None = None
    orig_task: PrepTaskModel | None = None
    try:
        with SisaApiClient(e2e_config.api_url) as staff_cli:
            assert staff_cli.login(sentinel_email, e2e_config.demo_password).status_code == 200
            me_res = staff_cli.get_auth_me()
            assert me_res.status_code == 200
            assert sentinel_name not in me_res.response.text
            assert sentinel_email not in me_res.response.text

            orig_task = PrepTodayResponseModel.model_validate(
                staff_cli.get_prep_today("out_bangsar_01", today_myt).json(),
            ).tasks[0]
            assert (
                staff_cli.patch_prep_task(
                    orig_task.taskId,
                    {"status": "completed", "actualPreppedQty": 27},
                    outlet_id="out_bangsar_01",
                    business_date=today_myt,
                ).status_code
                == 200
            )
            w_res = staff_cli.create_waste_log(
                {
                    "outletId": "out_bangsar_01",
                    "itemId": "itm_curry_puff",
                    "qtyUnits": 2,
                    "reason": "other",
                    "idempotencyKey": f"t4_pdpa_w_{uuid.uuid4().hex[:8]}",
                },
            )
            assert w_res.status_code == 201
            waste_id = w_res.json()["wasteLogId"]

        promo = ds_client_a.promote_model(cand_id, body={"promotedBy": sentinel_name})
        assert promo.status_code == 200

        for call in (
            api_client.get_prep_today("out_bangsar_01", today_myt),
            api_client.get_waste_logs(outlet_id="out_bangsar_01", limit=20),
            api_client.get_waste_summary(outlet_id="out_bangsar_01", days=7),
            api_client.get_forecasts(
                "out_bangsar_01", "itm_curry_puff", start_date=today_myt, days=1
            ),
            ds_client_a.get_models(),
            public_client.get_public_model_card(),
            public_client.get_public_sample_forecast(),
        ):
            assert call.status_code == 200
            assert sentinel_name not in call.response.text
            assert sentinel_email not in call.response.text

        # MongoDB operational collections must not contain sentinel PII.
        for coll_name in ("prep_tasks", "waste_logs", "model_versions"):
            hits = mongo_db[coll_name].count_documents(
                {
                    "$or": [
                        {"promoted_by": sentinel_name},
                        {"updated_by": sentinel_name},
                        {"logged_by_user_id": sentinel_name},
                        {"full_name": sentinel_name},
                        {"email": sentinel_email},
                    ],
                },
            )
            assert hits == 0, f"Sentinel PII leaked into MongoDB {coll_name}"

        # Only Chain A ds_admin /v1/users exposes sentinel; Chain B ds_admin gets 404 / empty.
        a_users = UserListResponseModel.model_validate(ds_client_a.list_users().json())
        assert any(u.userId == user.userId and u.fullName == sentinel_name for u in a_users.items)
        b_users = UserListResponseModel.model_validate(ds_client_b.list_users().json())
        assert all(u.userId != user.userId for u in b_users.items)
        assert ds_client_b.patch_user(user.userId, {"isActive": False}).status_code == 404
    finally:
        if orig_task is not None:
            _restore_prep_task_state(
                mongo_db,
                redis_client,
                e2e_config.chain_id,
                "out_bangsar_01",
                today_myt,
                orig_task,
                sup_client_a,
            )
        if waste_id:
            mongo_db["waste_logs"].delete_many(
                {"chain_id": e2e_config.chain_id, "waste_log_id": waste_id},
            )
            _clear_waste_summary_cache(redis_client, e2e_config.chain_id)
        if staged_id:
            mongo_db["model_versions"].delete_many({"model_version_id": staged_id})
        _cleanup_temp_users(mongo_db, e2e_config.chain_id, [user.userId])


@pytest.mark.tier4
@pytest.mark.security
@pytest.mark.ingestion
@pytest.mark.rbac
@pytest.mark.tenancy
@pytest.mark.ratelimit
def test_t4_sec_06_dual_channel_ingestion_burst_and_multi_tenant_recovery(
    api_client: SisaApiClient,
    ephemeral_chain_factory: Any,
    ephemeral_auth_helper: EphemeralAuthHelper,
    mongo_db: Database[dict[str, Any]],
    redis_client: redis.Redis,
    e2e_config: E2EConfig,
    today_myt_date: Any,
) -> None:
    """T4-SEC-06: Dual webhook + CSV burst throttling isolates tenants/users and recovers cleanly."""
    c_a = ephemeral_chain_factory("t4_burst_a")
    c_b = ephemeral_chain_factory("t4_burst_b")
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, c_a)
    _seed_ephemeral_catalog(mongo_db, e2e_config.chain_id, c_b)
    ka, sa = ephemeral_auth_helper.provision_ephemeral_webhook(c_a)
    kb, sb = ephemeral_auth_helper.provision_ephemeral_webhook(c_b)
    clear_rate_limit_keys(redis_client)

    hq_a = api_client.with_context(chain_id=c_a, role="hq_ops")
    ds_a = api_client.with_context(chain_id=c_a, role="ds_admin")
    csv_text = build_90_day_sales_csv(end_date=today_myt_date, days=1, outlet_code="BGS-01")
    wh_payload_a = _make_webhook_payload(
        "out_e2e_01", "PST-KRP-01", f"t4_ba_{uuid.uuid4().hex[:8]}"
    )
    wh_payload_b = _make_webhook_payload(
        "out_e2e_01", "PST-KRP-01", f"t4_bb_{uuid.uuid4().hex[:8]}"
    )
    dlq_before = mongo_db["job_dlq"].count_documents({})

    try:
        with (
            SisaApiClient(e2e_config.api_url, webhook_key_id=ka, webhook_secret=sa) as cli_a,
            SisaApiClient(e2e_config.api_url, webhook_key_id=kb, webhook_secret=sb) as cli_b,
        ):
            # Webhook burst on Chain A hits 429 while Chain B stays 200.
            wh_429 = False
            for _ in range(e2e_config.rl_webhook_limit + 5):
                if cli_a.ingest_pos_webhook(wh_payload_a).status_code == 429:
                    wh_429 = True
                    break
            assert wh_429
            assert cli_b.ingest_pos_webhook(wh_payload_b).status_code == 200

            # CSV burst on Chain A hq_ops hits 429 while ds_admin in Chain A succeeds.
            csv_429 = False
            for idx in range(e2e_config.rl_csv_limit + 5):
                if hq_a.ingest_csv(csv_text, filename=f"t4_csv_{idx}.csv").status_code == 429:
                    csv_429 = True
                    break
            assert csv_429
            assert ds_a.ingest_csv(csv_text, filename="t4_ds_ok.csv").status_code in (200, 201)

            # Reset rate-limit window and confirm Chain A recovers cleanly with zero DLQ entries.
            clear_rate_limit_keys(redis_client, c_a)
            assert cli_a.ingest_pos_webhook(wh_payload_a).status_code == 200
            assert hq_a.ingest_csv(csv_text, filename="t4_hq_recov.csv").status_code in (200, 201)
            assert mongo_db["job_dlq"].count_documents({}) == dlq_before
    finally:
        clear_rate_limit_keys(redis_client)
