"""Comprehensive M2 unit and API tests for Phase 5 auth, crypto, RBAC, users, and logging."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import io
import json
import logging
import time
from typing import Any

import jwt
import pytest
from httpx import AsyncClient
from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.core.context import CallerContext, require_outlet_access
from app.core.errors import ForbiddenError, InvalidCallerContextError
from app.core.logging import (
    REDACTED,
    JsonLogFormatter,
    SensitiveDataRedactionFilter,
    configure_logging,
    redact_mapping,
    redact_text,
)
from app.core.security import (
    compute_display_initials,
    create_access_token,
    decode_access_token,
    decrypt_webhook_secret,
    encrypt_webhook_secret,
    hash_password,
    hash_token,
    verify_hmac_signature,
    verify_password,
)
from sisa_ml.bootstrap import _encrypt_webhook_secret_v1
from tests.conftest import _InMemoryCollection


# --- Helpers ---
async def _seed_test_users(db: Any, password: str = "dev-only-sisa-demo-password") -> None:
    """Populate Chain A and Chain B demo users in the test DB."""
    from app.core.time import now_utc

    await db["users"].delete_many({})
    now = now_utc()
    users = [
        {
            "user_id": "usr_hq_mei",
            "chain_id": "chn_kopi_kawan",
            "email": "meiling@kopikawan.my",
            "full_name": "Mei Ling Tan",
            "display_initials": "ML",
            "role": "hq_ops",
            "outlet_ids": [],
            "password_hash": hash_password(password),
            "is_active": True,
            "created_at": now,
            "updated_at": now,
        },
        {
            "user_id": "usr_sup_ali",
            "chain_id": "chn_kopi_kawan",
            "email": "ali@kopikawan.my",
            "full_name": "Ali Rahman",
            "display_initials": "AR",
            "role": "supervisor",
            "outlet_ids": ["out_bangsar_01", "out_ss2_05"],
            "password_hash": hash_password(password),
            "is_active": True,
            "created_at": now,
            "updated_at": now,
        },
        {
            "user_id": "usr_ds_admin",
            "chain_id": "chn_kopi_kawan",
            "email": "farid@kopikawan.my",
            "full_name": "Farid Hakim",
            "display_initials": "FH",
            "role": "ds_admin",
            "outlet_ids": [],
            "password_hash": hash_password(password),
            "is_active": True,
            "created_at": now,
            "updated_at": now,
        },
        {
            "user_id": "usr_mmj_ds",
            "chain_id": "chn_mamak_maju",
            "email": "ds@mamakmaju.my",
            "full_name": "Mamak DS Admin",
            "display_initials": "MD",
            "role": "ds_admin",
            "outlet_ids": [],
            "password_hash": hash_password(password),
            "is_active": True,
            "created_at": now,
            "updated_at": now,
        },
    ]
    for doc in users:
        await db["users"].insert_one(doc)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


# --- Password Hashing, Initials & Webhook Crypto Unit Tests ---
def test_argon2id_password_hashing_and_salt_independence() -> None:
    """Verify Argon2id hashing works and is independent of chain_id/user_id."""
    pw = "SisaKitchen2026!"
    hashed = hash_password(pw)
    assert hashed.startswith("$argon2id$")
    assert verify_password(pw, hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("", hashed) is False
    assert verify_password(pw, "not-a-valid-hash") is False


@pytest.mark.parametrize(
    ("full_name", "expected"),
    [
        ("Ali Rahman", "AR"),
        ("Mei Ling Tan", "MLT"),
        ("Nurul Huda binti Ahmad", "NHBA"),
        ("Farid", "F"),
        ("1234 --- !@#", "SU"),
        ("   ", "SU"),
    ],
)
def test_compute_display_initials_pure_uppercase_alpha(full_name: str, expected: str) -> None:
    """Verify displayInitials are 1-4 pure uppercase ASCII alpha chars with zero dots/spaces."""
    initials = compute_display_initials(full_name)
    assert initials == expected
    assert 1 <= len(initials) <= 4
    assert initials.isalpha() and initials.isupper()


def test_webhook_secret_encryption_zero_aad_and_bootstrap_parity() -> None:
    """Verify v1 CTR+HMAC encryption has zero chain_id AAD and matches bootstrap.py."""
    master_key = "dev-only-change-me-webhook-master-key-32b"
    secret = "dev-only-webhook-secret-chn-kopi-kawan"

    ct1 = encrypt_webhook_secret(secret, master_key)
    ct2 = encrypt_webhook_secret(secret, master_key)
    assert ct1.startswith("v1:") and ct2.startswith("v1:")
    assert ct1 != ct2  # Random nonce produces distinct ciphertexts
    assert secret not in ct1
    assert decrypt_webhook_secret(ct1, master_key) == secret

    # Tampered interior tag byte must fail authentication on every run
    tampered = ct1[:-10] + ("A" if ct1[-10] != "A" else "B") + ct1[-9:]
    with pytest.raises(ValueError):
        decrypt_webhook_secret(tampered, master_key)

    # Non-canonical unused base64url padding bits (same decoded bytes) must also raise ValueError
    b64url_alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    flipped_pad_char = b64url_alphabet[b64url_alphabet.index(ct1[-2]) ^ 1]
    non_canonical = ct1[:-2] + flipped_pad_char + ct1[-1]
    assert base64.urlsafe_b64decode(non_canonical[3:]) == base64.urlsafe_b64decode(ct1[3:])
    with pytest.raises(ValueError, match="Invalid encrypted webhook secret payload"):
        decrypt_webhook_secret(non_canonical, master_key)

    # Wrong master key must fail authentication
    with pytest.raises(ValueError):
        decrypt_webhook_secret(ct1, "wrong-master-key-that-differs-32bytes")

    # Cross-package parity: bootstrap.py ciphertext decrypts cleanly via api security module
    boot_ct = _encrypt_webhook_secret_v1(secret, master_key)
    assert decrypt_webhook_secret(boot_ct, master_key) == secret


def test_verify_hmac_signature_strictness() -> None:
    """Verify HMAC-SHA256 verification never skips empty secrets and rejects malformed headers."""
    secret = "whsec_test_secret_12345"
    body = b'{"event":"sale","qty":3}'
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()

    assert verify_hmac_signature(secret, body, f"sha256={digest}") is True
    assert verify_hmac_signature(secret, body, digest) is True
    assert verify_hmac_signature("", body, f"sha256={digest}") is False
    assert verify_hmac_signature(secret, body, "") is False
    assert verify_hmac_signature(secret, body, "sha256=") is False
    assert verify_hmac_signature(secret, body, None) is False
    assert verify_hmac_signature(secret, body, f"sha256={'0' * 64}") is False


# --- JWT & CallerContext Unit Tests ---
def test_jwt_create_decode_claims_and_negative_cases() -> None:
    """Verify HS256 JWT claims and rejection of expired, tampered, alg:none, and wrong typ."""
    settings = Settings(APP_ENV="test")
    tok, jti, ttl = create_access_token(
        user_id="usr_hq_mei",
        chain_id="chn_kopi_kawan",
        role="hq_ops",
        outlet_ids=["out_bangsar_01"],
        settings=settings,
        family_id="fam_abc123",
    )
    assert ttl == 900
    claims = decode_access_token(tok, settings)
    assert claims["sub"] == "usr_hq_mei"
    assert claims["chain_id"] == "chn_kopi_kawan"
    assert claims["role"] == "hq_ops"
    assert claims["outlet_ids"] == ["out_bangsar_01"]
    assert claims["jti"] == jti
    assert claims["family_id"] == "fam_abc123"
    assert claims["typ"] == "access"

    # Expired JWT
    now = int(time.time())
    expired = jwt.encode(
        {
            "sub": "usr_hq_mei",
            "chain_id": "chn_kopi_kawan",
            "role": "hq_ops",
            "outlet_ids": [],
            "jti": "jti_exp",
            "iat": now - 1000,
            "exp": now - 10,
            "typ": "access",
        },
        settings.jwt_secret_key,
        algorithm="HS256",
    )
    with pytest.raises(InvalidCallerContextError):
        decode_access_token(expired, settings)

    # alg: none JWT
    alg_none = (
        _b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode())
        + "."
        + _b64url(
            json.dumps(
                {
                    "sub": "usr_ds_admin",
                    "chain_id": "chn_kopi_kawan",
                    "role": "ds_admin",
                    "jti": "jti_none",
                    "iat": now,
                    "exp": now + 600,
                    "typ": "access",
                }
            ).encode()
        )
        + "."
    )
    with pytest.raises(InvalidCallerContextError):
        decode_access_token(alg_none, settings)

    # Wrong typ="refresh"
    wrong_typ = jwt.encode(
        {
            "sub": "usr_hq_mei",
            "chain_id": "chn_kopi_kawan",
            "role": "hq_ops",
            "jti": "jti_ref",
            "iat": now,
            "exp": now + 600,
            "typ": "refresh",
        },
        settings.jwt_secret_key,
        algorithm="HS256",
    )
    with pytest.raises(InvalidCallerContextError):
        decode_access_token(wrong_typ, settings)

    # Oversized token > 4096 bytes
    with pytest.raises(InvalidCallerContextError):
        decode_access_token("a" * 4097, settings)


def test_require_outlet_access_scopes_supervisors_only() -> None:
    """Verify supervisor cannot access unassigned outlets while hq_ops is chain-wide."""
    sup = CallerContext(
        chain_id="chn_kopi_kawan",
        role="supervisor",
        user_id="usr_sup_ali",
        outlet_ids=("out_bangsar_01", "out_ss2_05"),
    )
    require_outlet_access(sup, "out_bangsar_01")
    with pytest.raises(ForbiddenError) as exc_info:
        require_outlet_access(sup, "out_gtown_02")
    assert exc_info.value.code == "FORBIDDEN_OUTLET"

    hq = CallerContext(chain_id="chn_kopi_kawan", role="hq_ops", user_id="usr_hq_mei")
    require_outlet_access(hq, "out_gtown_02")


async def test_legacy_headers_and_sisa_demo_bearer_rejected_401(
    api_client: AsyncClient,
) -> None:
    """Verify X-Sisa-* headers and Bearer sisa-demo:* tokens fail with 401 on protected routes."""
    await api_client.get("/healthz")  # Warm lifespan
    r_missing = await api_client.get("/v1/auth/me")
    assert r_missing.status_code == 401

    r_legacy_hdr = await api_client.get(
        "/v1/auth/me",
        headers={
            "X-Sisa-Chain-Id": "chn_kopi_kawan",
            "X-Sisa-Role": "hq_ops",
            "X-Sisa-User-Id": "usr_hq_mei",
        },
    )
    assert r_legacy_hdr.status_code == 401

    r_demo_bearer = await api_client.get(
        "/v1/auth/me",
        headers={"Authorization": "Bearer sisa-demo:chn_kopi_kawan:hq_ops:usr_hq_mei"},
    )
    assert r_demo_bearer.status_code == 401


# --- Auth Endpoints Lifecycle Tests ---
async def test_auth_config_non_prod_and_production_gate(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """Verify GET /v1/auth/config exposes no secrets and disables demoAccounts in production."""
    await _seed_test_users(test_env["db"])

    res = await api_client.get("/v1/auth/config")
    assert res.status_code == 200
    body = res.json()
    assert body["demoLoginEnabled"] is True
    assert len(body["demoAccounts"]) == 4
    assert "password" not in res.text.lower()
    assert "secret" not in res.text.lower()

    prod_settings = Settings(
        APP_ENV="production",
        JWT_SECRET_KEY="P" * 16 + "Q" * 16 + "R9!xZ#4m",
        WEBHOOK_MASTER_KEY="W" * 16 + "X" * 16 + "Y7@kL$2n",
        ENABLE_DEMO_LOGIN=False,
    )
    prev = test_env["app"].state.settings
    test_env["app"].state.settings = prod_settings
    try:
        prod_res = await api_client.get("/v1/auth/config")
        assert prod_res.status_code == 200
        assert prod_res.json() == {
            "demoLoginEnabled": False,
            "appEnv": "production",
            "demoAccounts": [],
        }
    finally:
        test_env["app"].state.settings = prev


async def test_login_refresh_reuse_race_logout_and_me(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """Verify login cookies, CSRF check, atomic refresh reuse detection, logout, and /me."""
    db = test_env["db"]
    rds = test_env["redis"]
    await _seed_test_users(db)

    # Wrong password -> 401 INVALID_CREDENTIALS
    bad_pw = await api_client.post(
        "/v1/auth/login",
        json={"email": "ali@kopikawan.my", "password": "wrong-password"},
    )
    assert bad_pw.status_code == 401
    assert bad_pw.json()["code"] == "INVALID_CREDENTIALS"

    # Valid supervisor login -> 200 + HttpOnly refresh cookie + CSRF cookie + no-store
    login_res = await api_client.post(
        "/v1/auth/login",
        json={"email": "ali@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert login_res.status_code == 200
    assert "no-store" in login_res.headers.get("cache-control", "").lower()
    login_data = login_res.json()
    assert login_data["tokenType"] == "Bearer"
    assert login_data["user"]["userId"] == "usr_sup_ali"
    assert login_data["user"]["displayInitials"] == "AR"
    assert "fullName" not in login_data["user"]
    assert "email" not in login_data["user"]
    assert "sisa_refresh_token" in login_res.cookies
    assert "sisa_csrf_token" in login_res.cookies

    a1 = login_data["accessToken"]
    r1 = login_data["refreshToken"]
    csrf1 = login_data["csrfToken"]

    # GET /v1/auth/me scopes supervisor assignedOutlets strictly to outletIds
    me_res = await api_client.get("/v1/auth/me", headers={"Authorization": f"Bearer {a1}"})
    assert me_res.status_code == 200
    me_data = me_res.json()
    assert me_data["userId"] == "usr_sup_ali"
    assert me_data["displayInitials"] == "AR"
    assert "fullName" not in me_data and "email" not in me_data
    assert {o["outletId"] for o in me_data["assignedOutlets"]} == {
        "out_bangsar_01",
        "out_ss2_05",
    }

    # Cookie refresh without X-Sisa-CSRF or with untrusted Origin -> 401
    no_csrf = await api_client.post("/v1/auth/refresh")
    assert no_csrf.status_code == 401
    bad_origin = await api_client.post(
        "/v1/auth/refresh",
        headers={"X-Sisa-CSRF": csrf1, "Origin": "https://evil.example.com"},
    )
    assert bad_origin.status_code == 401

    # Valid cookie refresh -> rotates R1 -> R2
    ref_cookie = await api_client.post(
        "/v1/auth/refresh",
        headers={"X-Sisa-CSRF": csrf1, "Origin": "http://127.0.0.1:4173"},
    )
    assert ref_cookie.status_code == 200
    r2 = ref_cookie.json()["refreshToken"]
    assert r2 != r1

    # Replay R1 -> triggers family reuse revocation (both R1 and R2 now fail with 401)
    api_client.cookies.clear()
    replay_r1 = await api_client.post("/v1/auth/refresh", json={"refreshToken": r1})
    assert replay_r1.status_code == 401
    replay_r2 = await api_client.post("/v1/auth/refresh", json={"refreshToken": r2})
    assert replay_r2.status_code == 401

    r1_doc = await db["refresh_tokens"].find_one({"token_hash": hash_token(r1)})
    assert r1_doc is not None and r1_doc["revoked_at"] is not None
    assert await rds.exists(f"sisa:v1:auth:revoked_family:chn_kopi_kawan:{r1_doc['family_id']}")

    # Concurrent refresh race on fresh R3 -> at most one succeeds
    login2 = await api_client.post(
        "/v1/auth/login",
        json={"email": "meiling@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert login2.status_code == 200
    a3 = login2.json()["accessToken"]
    r3 = login2.json()["refreshToken"]
    api_client.cookies.clear()
    race_results = await asyncio.gather(
        api_client.post("/v1/auth/refresh", json={"refreshToken": r3}),
        api_client.post("/v1/auth/refresh", json={"refreshToken": r3}),
    )
    statuses = [res.status_code for res in race_results]
    assert all(code in (200, 401) for code in statuses)
    assert statuses.count(200) <= 1

    # Logout is idempotent and revokes both bearer JTI and refresh family
    out1 = await api_client.post(
        "/v1/auth/logout",
        json={"refreshToken": r3},
        headers={"Authorization": f"Bearer {a3}"},
    )
    out2 = await api_client.post("/v1/auth/logout", json={"refreshToken": r3})
    assert out1.status_code == 200 and out2.status_code == 200
    chk_me = await api_client.get("/v1/auth/me", headers={"Authorization": f"Bearer {a3}"})
    assert chk_me.status_code == 401


# --- PDPA Admin User Management (/v1/users*) Tests ---
async def test_users_crud_rbac_cross_chain_404_and_disable_revocation(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """Verify /v1/users* is ds_admin-only, chain-scoped (404 cross-chain), and PDPA-safe."""
    await _seed_test_users(test_env["db"])

    async def _login(email: str) -> str:
        res = await api_client.post(
            "/v1/auth/login",
            json={"email": email, "password": "dev-only-sisa-demo-password"},
        )
        assert res.status_code == 200
        api_client.cookies.clear()
        return str(res.json()["accessToken"])

    hq_tok = await _login("meiling@kopikawan.my")
    sup_tok = await _login("ali@kopikawan.my")
    ds_a_tok = await _login("farid@kopikawan.my")
    ds_b_tok = await _login("ds@mamakmaju.my")

    # Non-ds_admin gets 403 across all /v1/users endpoints
    for tok in (hq_tok, sup_tok):
        hdrs = {"Authorization": f"Bearer {tok}"}
        assert (await api_client.get("/v1/users", headers=hdrs)).status_code == 403
        assert (
            await api_client.post(
                "/v1/users",
                headers=hdrs,
                json={
                    "email": "blocked@kopikawan.my",
                    "fullName": "Blocked",
                    "password": "pw123",
                    "role": "supervisor",
                    "outletIds": [],
                },
            )
        ).status_code == 403
        assert (
            await api_client.patch(
                "/v1/users/usr_sup_ali",
                headers=hdrs,
                json={"isActive": False},
            )
        ).status_code == 403

    # Create user as Chain A ds_admin
    ds_a_hdrs = {"Authorization": f"Bearer {ds_a_tok}"}
    create_res = await api_client.post(
        "/v1/users",
        headers=ds_a_hdrs,
        json={
            "email": "nurul@kopikawan.my",
            "fullName": "Nurul Huda binti Ahmad",
            "password": "TempPassword99!",
            "role": "supervisor",
            "outletIds": ["out_bangsar_01"],
        },
    )
    assert create_res.status_code == 201
    created = create_res.json()
    assert created["displayInitials"] == "NHBA"
    assert created["fullName"] == "Nurul Huda binti Ahmad"
    assert "password" not in create_res.text.lower()

    # Duplicate email returns 409
    dup_res = await api_client.post(
        "/v1/users",
        headers=ds_a_hdrs,
        json={
            "email": "nurul@kopikawan.my",
            "fullName": "Duplicate User",
            "password": "TempPassword99!",
            "role": "supervisor",
            "outletIds": [],
        },
    )
    assert dup_res.status_code == 409

    # Invalid payload errors never echo raw password
    secret_pw = "DoNotEchoThisPw999!"
    bad_pw_res = await api_client.post(
        "/v1/users",
        headers=ds_a_hdrs,
        json={
            "email": "bad-email",
            "fullName": "Bad Email",
            "password": secret_pw,
            "role": "supervisor",
            "outletIds": [],
        },
    )
    assert bad_pw_res.status_code == 422
    assert secret_pw not in bad_pw_res.text

    # Cross-chain isolation: Chain B ds_admin gets 404 patching Chain A user and sees 0 Chain A
    ds_b_hdrs = {"Authorization": f"Bearer {ds_b_tok}"}
    cross_patch = await api_client.patch(
        f"/v1/users/{created['userId']}",
        headers=ds_b_hdrs,
        json={"isActive": False},
    )
    assert cross_patch.status_code == 404
    list_b = await api_client.get("/v1/users", headers=ds_b_hdrs)
    assert list_b.status_code == 200
    assert all(u["chainId"] == "chn_mamak_maju" for u in list_b.json()["items"])

    # Login as new user, reassign outletIds, and verify refresh reflects updated outletIds
    nurul_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "nurul@kopikawan.my", "password": "TempPassword99!"},
    )
    assert nurul_login.status_code == 200
    nurul_refresh = nurul_login.json()["refreshToken"]
    api_client.cookies.clear()

    patch_outlets = await api_client.patch(
        f"/v1/users/{created['userId']}",
        headers=ds_a_hdrs,
        json={"outletIds": ["out_gtown_02"]},
    )
    assert patch_outlets.status_code == 200
    nurul_refreshed = await api_client.post(
        "/v1/auth/refresh",
        json={"refreshToken": nurul_refresh},
    )
    assert nurul_refreshed.status_code == 200
    assert nurul_refreshed.json()["user"]["outletIds"] == ["out_gtown_02"]
    nurul_refresh2 = nurul_refreshed.json()["refreshToken"]

    # Disabling user blocks login (403 USER_DISABLED) and revokes active refresh tokens
    disable_res = await api_client.patch(
        f"/v1/users/{created['userId']}",
        headers=ds_a_hdrs,
        json={"isActive": False},
    )
    assert disable_res.status_code == 200
    disabled_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "nurul@kopikawan.my", "password": "TempPassword99!"},
    )
    assert disabled_login.status_code == 403
    assert disabled_login.json()["code"] == "USER_DISABLED"

    disabled_refresh = await api_client.post(
        "/v1/auth/refresh",
        json={"refreshToken": nurul_refresh2},
    )
    assert disabled_refresh.status_code in (401, 403)


# --- Safe Logging Redaction Tests ---
def test_logging_redacts_secrets_tokens_and_staff_pii() -> None:
    """Verify logging filter and JSON formatter scrub PII, JWTs, passwords, and secrets."""
    sample_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ1c3JfMSJ9.signaturepart1234"
    raw = (
        f"Login fullName=Ali Rahman email=ali@kopikawan.my password=MySecretPassword! "
        f"Authorization=Bearer {sample_jwt} X-Sisa-Signature=sha256={'a' * 64}"
    )
    scrubbed = redact_text(raw)
    assert "ali@kopikawan.my" not in scrubbed
    assert "MySecretPassword!" not in scrubbed
    assert sample_jwt not in scrubbed
    assert "a" * 64 not in scrubbed
    assert REDACTED in scrubbed

    nested = redact_mapping(
        {
            "user_id": "usr_sup_ali",
            "full_name": "Ali Rahman",
            "email": "ali@kopikawan.my",
            "password": "secret-password",
            "nested": {"jwt_secret_key": "super-secret-key-123", "accessToken": sample_jwt},
        }
    )
    assert nested["user_id"] == "usr_sup_ali"
    assert nested["full_name"] == REDACTED
    assert nested["email"] == REDACTED
    assert nested["password"] == REDACTED
    assert nested["nested"]["jwt_secret_key"] == REDACTED
    assert nested["nested"]["accessToken"] == REDACTED

    record = logging.makeLogRecord(
        {
            "name": "sisa.test",
            "levelno": logging.INFO,
            "levelname": "INFO",
            "msg": "Auth check email=%s token=%s",
            "args": ("farid@kopikawan.my", sample_jwt),
            "full_name": "Farid Hakim",
            "secret_ciphertext": "v1:secretblob",
        }
    )
    assert SensitiveDataRedactionFilter().filter(record) is True
    formatted = JsonLogFormatter().format(record)
    assert "farid@kopikawan.my" not in formatted
    assert "Farid Hakim" not in formatted
    assert sample_jwt not in formatted
    assert "v1:secretblob" not in formatted


# --- M2 Remediation Security Regression Tests ---
async def test_logout_with_refresh_cookie_and_missing_csrf_cookie_rejected(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """Verify cookie logout enforces CSRF/Origin even when sisa_csrf_token cookie is absent."""
    await _seed_test_users(test_env["db"])

    login_res = await api_client.post(
        "/v1/auth/login",
        json={"email": "ali@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert login_res.status_code == 200
    r1 = login_res.json()["refreshToken"]
    csrf1 = login_res.json()["csrfToken"]

    # Remove sisa_csrf_token cookie while keeping sisa_refresh_token cookie
    api_client.cookies.delete("sisa_csrf_token")
    blocked = await api_client.post("/v1/auth/logout", headers={"X-Sisa-CSRF": csrf1})
    assert blocked.status_code == 401
    assert blocked.json()["code"] == "INVALID_CSRF_TOKEN"

    # Session family must remain active because CSRF check blocked the forged logout
    api_client.cookies.clear()
    still_ok = await api_client.post("/v1/auth/refresh", json={"refreshToken": r1})
    assert still_ok.status_code == 200

    # Valid cookie logout succeeds and expires cookies with SameSite=Lax
    valid_logout = await api_client.post(
        "/v1/auth/logout",
        headers={"X-Sisa-CSRF": still_ok.json()["csrfToken"]},
    )
    assert valid_logout.status_code == 200
    set_cookies = "\n".join(valid_logout.headers.get_list("set-cookie")).lower()
    assert "sisa_refresh_token=" in set_cookies
    assert "samesite=lax" in set_cookies


async def test_expired_rotated_refresh_replay_still_revokes_family(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """Verify replaying an expired + already-rotated refresh token triggers family revocation."""
    from datetime import timedelta

    from app.core.time import now_utc

    db = test_env["db"]
    rds = test_env["redis"]
    await _seed_test_users(db)

    login_res = await api_client.post(
        "/v1/auth/login",
        json={"email": "meiling@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert login_res.status_code == 200
    r1 = login_res.json()["refreshToken"]

    # Rotate R1 -> R2, then force R1's expires_at into the past
    api_client.cookies.clear()
    ref_res = await api_client.post("/v1/auth/refresh", json={"refreshToken": r1})
    assert ref_res.status_code == 200
    r2 = ref_res.json()["refreshToken"]

    await db["refresh_tokens"].update_one(
        {"token_hash": hash_token(r1)},
        {"$set": {"expires_at": now_utc() - timedelta(minutes=5)}},
    )

    # Replaying expired + rotated R1 must detect reuse and revoke the active R2 family
    replay = await api_client.post("/v1/auth/refresh", json={"refreshToken": r1})
    assert replay.status_code == 401
    assert replay.json()["code"] == "REFRESH_TOKEN_REUSED"

    r1_doc = await db["refresh_tokens"].find_one({"token_hash": hash_token(r1)})
    assert r1_doc is not None
    assert await rds.exists(f"sisa:v1:auth:revoked_family:chn_kopi_kawan:{r1_doc['family_id']}")

    r2_after = await api_client.post("/v1/auth/refresh", json={"refreshToken": r2})
    assert r2_after.status_code == 401


async def test_patch_user_role_change_and_outlet_downgrade_revoke_active_sessions(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """Verify role changes and strict outlet_ids downgrades revoke active refresh families."""
    db = test_env["db"]
    rds = test_env["redis"]
    await _seed_test_users(db)

    ds_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "farid@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert ds_login.status_code == 200
    ds_hdrs = {"Authorization": f"Bearer {ds_login.json()['accessToken']}"}
    api_client.cookies.clear()

    # 1. Strict outlet_ids downgrade (2 outlets -> 1 outlet) revokes supervisor's active family
    ali_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "ali@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert ali_login.status_code == 200
    ali_refresh = ali_login.json()["refreshToken"]
    api_client.cookies.clear()

    downgrade_outlets = await api_client.patch(
        "/v1/users/usr_sup_ali",
        headers=ds_hdrs,
        json={"outletIds": ["out_bangsar_01"]},
    )
    assert downgrade_outlets.status_code == 200

    ali_doc = await db["refresh_tokens"].find_one({"token_hash": hash_token(ali_refresh)})
    assert ali_doc is not None and ali_doc["revoked_at"] is not None
    assert await rds.exists(f"sisa:v1:auth:revoked_family:chn_kopi_kawan:{ali_doc['family_id']}")
    assert (
        await api_client.post("/v1/auth/refresh", json={"refreshToken": ali_refresh})
    ).status_code == 401

    # 2. Role change (hq_ops -> supervisor) revokes active refresh family immediately
    mei_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "meiling@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert mei_login.status_code == 200
    mei_refresh = mei_login.json()["refreshToken"]
    api_client.cookies.clear()

    role_patch = await api_client.patch(
        "/v1/users/usr_hq_mei",
        headers=ds_hdrs,
        json={"role": "supervisor", "outletIds": ["out_bangsar_01"]},
    )
    assert role_patch.status_code == 200

    mei_doc = await db["refresh_tokens"].find_one({"token_hash": hash_token(mei_refresh)})
    assert mei_doc is not None and mei_doc["revoked_at"] is not None
    assert await rds.exists(f"sisa:v1:auth:revoked_family:chn_kopi_kawan:{mei_doc['family_id']}")
    assert (
        await api_client.post("/v1/auth/refresh", json={"refreshToken": mei_refresh})
    ).status_code == 401


# --- M2 Iteration 2 Regression Tests (Challenger Findings) ---
def test_logging_redacts_json_dict_args_multiword_name_and_uvicorn_traceback() -> None:
    """Verify quoted JSON keys, %(key)s args, multi-word names, no ]], and tracebacks."""
    # 1. JSON and single-quoted dict representations redact all PII and secret values cleanly
    json_payload = json.dumps(
        {
            "full_name": "Ali Rahman",
            "password": "MyPassword123",
            "accessToken": "opaque_tok_123",
            "pos_webhook_secret": "whsec_999",
            "cookie": "sisa_refresh_token=cookie_val_1",
            "x-sisa-key-id": "key_prod_1",
            "user_id": "usr_sup_ali",
        }
    )
    scrubbed_json = redact_text(json_payload)
    for secret_val in (
        "Ali Rahman",
        "MyPassword123",
        "opaque_tok_123",
        "whsec_999",
        "cookie_val_1",
        "key_prod_1",
    ):
        assert secret_val not in scrubbed_json
    parsed = json.loads(scrubbed_json)
    assert parsed["full_name"] == REDACTED
    assert parsed["password"] == REDACTED
    assert parsed["accessToken"] == REDACTED
    assert parsed["user_id"] == "usr_sup_ali"

    single_quoted = redact_text("{'full_name': 'Ali Rahman', 'password': 'MyPassword123'}")
    assert "Ali Rahman" not in single_quoted
    assert "MyPassword123" not in single_quoted

    # 2. Prevent double-redaction trailing ']' corruption across repeated passes
    assert redact_text("email=a@b.com") == "email=[REDACTED]"
    assert redact_text("email=[REDACTED]") == "email=[REDACTED]"
    sig_line = f"X-Sisa-Signature=sha256={'a' * 64}"
    assert redact_text(sig_line) == "X-Sisa-Signature=sha256=[REDACTED]"
    assert redact_text(redact_text(sig_line)) == "X-Sisa-Signature=sha256=[REDACTED]"

    # 3. Unquoted multi-word staff names scrub surnames without eating trailing prose
    multi_word = redact_text("User fullName=Ali Rahman logged in")
    assert "Ali" not in multi_word
    assert "Rahman" not in multi_word
    assert multi_word == "User fullName=[REDACTED] logged in"

    malay_name = redact_text("Login full_name=Nurul Huda binti Ahmad email=nurul@kopikawan.my")
    assert "Nurul" not in malay_name
    assert "Ahmad" not in malay_name
    assert "nurul@kopikawan.my" not in malay_name

    # 4. %(key)s dict log args must be redacted prior to %-formatting
    dict_record = logging.makeLogRecord(
        {
            "name": "sisa.test",
            "levelno": logging.INFO,
            "levelname": "INFO",
            "msg": "User %(full_name)s email=%(email)s password=%(password)s",
            "args": {
                "full_name": "Ali Rahman",
                "email": "ali@kopikawan.my",
                "password": "MyPassword123",
            },
        }
    )
    assert SensitiveDataRedactionFilter().filter(dict_record) is True
    formatted_json = JsonLogFormatter().format(dict_record)
    assert "Ali Rahman" not in formatted_json
    assert "Rahman" not in formatted_json
    assert "ali@kopikawan.my" not in formatted_json
    assert "MyPassword123" not in formatted_json
    assert "[REDACTED]]" not in formatted_json

    # 5. uvicorn.error non-JSON handler must scrub exception tracebacks
    configure_logging()
    uv_logger = logging.getLogger("uvicorn.error")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s:%(message)s"))
    uv_logger.addHandler(handler)
    old_propagate = uv_logger.propagate
    uv_logger.propagate = False
    try:
        try:
            raise RuntimeError(
                'Login failed for {"full_name": "Farid Hakim", "password": "UvSecretPassword!"} '
                "email=ali@kopikawan.my"
            )
        except RuntimeError:
            uv_logger.exception("Unhandled error for user %s", "ali@kopikawan.my")
    finally:
        uv_logger.removeHandler(handler)
        uv_logger.propagate = old_propagate

    uv_output = stream.getvalue()
    assert "RuntimeError" in uv_output
    assert "Farid Hakim" not in uv_output
    assert "UvSecretPassword!" not in uv_output
    assert "ali@kopikawan.my" not in uv_output
    assert REDACTED in uv_output


async def test_patch_user_password_reset_revokes_active_sessions(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """Verify PATCH /v1/users/{id} password reset immediately revokes access and refresh tokens."""
    await _seed_test_users(test_env["db"])

    ds_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "farid@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert ds_login.status_code == 200
    ds_hdrs = {"Authorization": f"Bearer {ds_login.json()['accessToken']}"}
    api_client.cookies.clear()

    mei_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "meiling@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert mei_login.status_code == 200
    mei_access = mei_login.json()["accessToken"]
    mei_refresh = mei_login.json()["refreshToken"]
    api_client.cookies.clear()

    # Pre-reset access token works prior to password reset
    assert (
        await api_client.get("/v1/auth/me", headers={"Authorization": f"Bearer {mei_access}"})
    ).status_code == 200

    # Admin resets user's password
    reset_res = await api_client.patch(
        "/v1/users/usr_hq_mei",
        headers=ds_hdrs,
        json={"password": "NewPassword999!"},
    )
    assert reset_res.status_code == 200

    # Both prior access token and prior refresh token must be immediately rejected (401)
    assert (
        await api_client.get("/v1/auth/me", headers={"Authorization": f"Bearer {mei_access}"})
    ).status_code == 401
    assert (
        await api_client.post("/v1/auth/refresh", json={"refreshToken": mei_refresh})
    ).status_code == 401

    # User can log in with the new password
    new_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "meiling@kopikawan.my", "password": "NewPassword999!"},
    )
    assert new_login.status_code == 200


async def test_inmemory_collection_update_many_enforces_unique_constraints() -> None:
    """Verify _InMemoryCollection.update_many rejects intra-batch and existing unique collisions."""
    mv = _InMemoryCollection("model_versions")
    await mv.insert_one({"chain_id": "c1", "model_version_id": "v1", "status": "archived"})
    await mv.insert_one({"chain_id": "c1", "model_version_id": "v2", "status": "challenger"})

    # Intra-batch collision: setting two matched docs in c1 to champion raises DuplicateKeyError
    with pytest.raises(DuplicateKeyError):
        await mv.update_many({"chain_id": "c1"}, {"$set": {"status": "champion"}})

    # Docs must remain unmutated when pre-validation fails
    docs = await mv.find({"chain_id": "c1"}).to_list(length=10)
    statuses = {d["model_version_id"]: d["status"] for d in docs}
    assert statuses == {"v1": "archived", "v2": "challenger"}

    # Collision with an unmatched existing champion doc also raises DuplicateKeyError
    await mv.insert_one({"chain_id": "c1", "model_version_id": "v3", "status": "champion"})
    with pytest.raises(DuplicateKeyError):
        await mv.update_many({"model_version_id": "v1"}, {"$set": {"status": "champion"}})
    v1_doc = await mv.find_one({"model_version_id": "v1"})
    assert v1_doc is not None and v1_doc["status"] == "archived"


# --- Uvicorn AccessFormatter + Redaction Regression Test ---
def test_uvicorn_access_formatter_preserves_5tuple_and_redacts_query_pii() -> None:
    """Verify uvicorn.access records keep 5-tuple args for AccessFormatter while scrubbing PII."""
    from uvicorn.logging import AccessFormatter

    sample_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ1c3JfMSJ9.signaturepart1234"
    record = logging.makeLogRecord(
        {
            "name": "uvicorn.access",
            "levelno": logging.INFO,
            "levelname": "INFO",
            "msg": '%s - "%s %s HTTP/%s" %s',
            "args": (
                "127.0.0.1:51234",
                "GET",
                f"/v1/outlets?email=ali@kopikawan.my&token={sample_jwt}",
                "1.1",
                200,
            ),
        }
    )
    assert SensitiveDataRedactionFilter().filter(record) is True
    # Filter must preserve the 5-tuple so AccessFormatter.formatMessage unpacks without ValueError
    assert isinstance(record.args, tuple) and len(record.args) == 5

    formatter = AccessFormatter(
        fmt='%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
        use_colors=False,
    )
    rendered = formatter.format(record)
    assert "ali@kopikawan.my" not in rendered
    assert sample_jwt not in rendered
    assert REDACTED in rendered
    assert "127.0.0.1:51234" in rendered
    assert "200" in rendered


# --- Tier 5 Adversarial Security Regression Tests ---
async def test_t5_01_supervisor_outlet_reassignment_immediately_revokes_stale_access_jwt(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """GAP-T5-01: Outlet reassignment revokes stale access JWTs (401); refresh updates claims."""
    await _seed_test_users(test_env["db"])

    ds_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "farid@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert ds_login.status_code == 200
    ds_hdrs = {"Authorization": f"Bearer {ds_login.json()['accessToken']}"}
    api_client.cookies.clear()

    # Create a supervisor assigned strictly to out_bangsar_01
    create_res = await api_client.post(
        "/v1/users",
        headers=ds_hdrs,
        json={
            "email": "sup_reassign_t5@kopikawan.my",
            "fullName": "Reassign Supervisor",
            "password": "TempPassword99!",
            "role": "supervisor",
            "outletIds": ["out_bangsar_01"],
        },
    )
    assert create_res.status_code == 201
    sup_id = create_res.json()["userId"]

    sup_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "sup_reassign_t5@kopikawan.my", "password": "TempPassword99!"},
    )
    assert sup_login.status_code == 200
    old_access = sup_login.json()["accessToken"]
    old_refresh = sup_login.json()["refreshToken"]
    api_client.cookies.clear()

    # Prior access token works on Bangsar before reassignment
    pre_bangsar = await api_client.get(
        "/v1/prep/today?outletId=out_bangsar_01",
        headers={"Authorization": f"Bearer {old_access}"},
    )
    assert pre_bangsar.status_code == 200

    # Reassign supervisor from ['out_bangsar_01'] -> ['out_gtown_02'] (disjoint replacement)
    patch_res = await api_client.patch(
        f"/v1/users/{sup_id}",
        headers=ds_hdrs,
        json={"outletIds": ["out_gtown_02"]},
    )
    assert patch_res.status_code == 200

    # Stale access token MUST immediately fail with 401 TOKEN_REVOKED (not 200)
    stale_bangsar = await api_client.get(
        "/v1/prep/today?outletId=out_bangsar_01",
        headers={"Authorization": f"Bearer {old_access}"},
    )
    assert stale_bangsar.status_code == 401
    assert stale_bangsar.json()["code"] == "TOKEN_REVOKED"

    # Refresh succeeds (200) and issues updated outletIds=['out_gtown_02']
    ref_res = await api_client.post("/v1/auth/refresh", json={"refreshToken": old_refresh})
    assert ref_res.status_code == 200
    assert ref_res.json()["user"]["outletIds"] == ["out_gtown_02"]
    new_access = ref_res.json()["accessToken"]

    # New access token is forbidden on Bangsar (403) and authorized on Gtown (200)
    new_bangsar = await api_client.get(
        "/v1/prep/today?outletId=out_bangsar_01",
        headers={"Authorization": f"Bearer {new_access}"},
    )
    assert new_bangsar.status_code == 403
    new_gtown = await api_client.get(
        "/v1/prep/today?outletId=out_gtown_02",
        headers={"Authorization": f"Bearer {new_access}"},
    )
    assert new_gtown.status_code == 200


def test_t5_03_redact_text_handles_escaped_json_and_nested_braced_objects() -> None:
    """GAP-T5-03: redact_text scrubs escaped JSON-in-JSON and nested {...} secret objects."""
    # 1. Nested JSON serialized inside JSON string (backslash-escaped quotes)
    nested_json_log = json.dumps(
        {
            "raw": json.dumps(
                {
                    "password": "MySecretPassword123",
                    "email": "alice@example.com",
                    "refresh_token": "tok_abc_123",
                    "ok_field": "safe-value",
                }
            )
        }
    )
    scrubbed_nested = redact_text(nested_json_log)
    for leak in ("MySecretPassword123", "alice@example.com", "tok_abc_123"):
        assert leak not in scrubbed_nested
    parsed_outer = json.loads(scrubbed_nested)
    parsed_inner = json.loads(parsed_outer["raw"])
    assert parsed_inner["password"] == REDACTED
    assert parsed_inner["email"] == REDACTED
    assert parsed_inner["refresh_token"] == REDACTED
    assert parsed_inner["ok_field"] == "safe-value"

    # 2. Direct backslash-escaped JSON fragment
    escaped_raw = (
        r"{\"password\": \"MySecretPassword123\", "
        r"\"webhook_secret\": \"whs_secret99\", \"email\": \"bob@example.com\"}"
    )
    scrubbed_escaped = redact_text(escaped_raw)
    assert "MySecretPassword123" not in scrubbed_escaped
    assert "whs_secret99" not in scrubbed_escaped
    assert "bob@example.com" not in scrubbed_escaped

    # 3. Nested {...} object literals under sensitive keys (JSON, Python repr, and unquoted KV)
    obj_json = redact_text('{"secret": {"value": "MyTopSecret999"}, "ok": "keep"}')
    assert "MyTopSecret999" not in obj_json
    assert json.loads(obj_json) == {"secret": REDACTED, "ok": "keep"}

    auth_obj = redact_text('"Authorization": {"raw": "BearerSecret123"}')
    assert "BearerSecret123" not in auth_obj
    assert auth_obj == f'"Authorization": "{REDACTED}"'

    cookie_obj = redact_text(
        "'cookie': {'sisa_refresh_token': 'ref_secret_123', 'note': 'KeepSafe99'}"
    )
    assert "ref_secret_123" not in cookie_obj
    assert "KeepSafe99" not in cookie_obj
    assert cookie_obj == f"'cookie': '{REDACTED}'"

    kv_obj = redact_text('password={"nested":"InnerLeak123"} user_id=usr_1')
    assert "InnerLeak123" not in kv_obj
    assert kv_obj == f"password={REDACTED} user_id=usr_1"

    # 4. Backslash-escaped braced secret object preserves trailing non-secret keys
    escaped_obj = redact_text(r"{\"secret\": {\"value\": \"MyTopSecret999\"}, \"ok\": 1}")
    assert "MyTopSecret999" not in escaped_obj
    assert r"\"ok\": 1" in escaped_obj
    assert escaped_obj == r"{\"secret\": \"" + REDACTED + r"\", \"ok\": 1}"


async def test_t5_08_logout_enforces_csrf_and_origin_even_with_dummy_body_refresh_token(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """GAP-T5-08: Logout with cookies + dummy body refreshToken cannot bypass CSRF/Origin."""
    await _seed_test_users(test_env["db"])

    login_res = await api_client.post(
        "/v1/auth/login",
        json={"email": "ali@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert login_res.status_code == 200
    r1 = login_res.json()["refreshToken"]
    csrf1 = login_res.json()["csrfToken"]

    # 1. Cross-origin POST with dummy JSON refreshToken and no X-Sisa-CSRF -> 401 and no cookie wipe
    evil_res = await api_client.post(
        "/v1/auth/logout",
        json={"refreshToken": "dummy_16_chars_xx"},
        headers={"Origin": "https://evil.example.com"},
    )
    assert evil_res.status_code == 401
    assert evil_res.json()["code"] == "INVALID_ORIGIN"
    assert evil_res.headers.get_list("set-cookie") == []

    # 2. Missing-Origin POST with dummy JSON refreshToken and no X-Sisa-CSRF -> 401, no wipe
    no_csrf_res = await api_client.post(
        "/v1/auth/logout",
        json={"refreshToken": "dummy_16_chars_xx"},
    )
    assert no_csrf_res.status_code == 401
    assert no_csrf_res.json()["code"] == "INVALID_CSRF_TOKEN"
    assert no_csrf_res.headers.get_list("set-cookie") == []

    # Session must still be active and refreshable after blocked CSRF logout attempts
    valid_ref = await api_client.post(
        "/v1/auth/refresh",
        headers={"X-Sisa-CSRF": csrf1, "Origin": "http://127.0.0.1:4173"},
    )
    assert valid_ref.status_code == 200
    assert valid_ref.json()["refreshToken"] != r1


# --- Cookie Logout Bearer Fallback Defense-in-Depth Test ---
async def test_t5_08_logout_cookie_bearer_fallback_requires_unrevoked_matching_family(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """Bearer fallback on cookie logout without CSRF must be unrevoked and match cookie family."""
    await _seed_test_users(test_env["db"])

    # Session A (ali): keeps refresh cookie in api_client jar
    ali_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "ali@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert ali_login.status_code == 200
    ali_access = ali_login.json()["accessToken"]
    ali_refresh = ali_login.json()["refreshToken"]
    ali_cookies = dict(api_client.cookies)
    api_client.cookies.clear()

    # Session B (meiling): different user & family, plus a revoked access token
    mei_login = await api_client.post(
        "/v1/auth/login",
        json={"email": "meiling@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert mei_login.status_code == 200
    mei_access = mei_login.json()["accessToken"]
    mei_refresh = mei_login.json()["refreshToken"]
    api_client.cookies.clear()

    # Revoke Session B's token family via explicit logout
    mei_out = await api_client.post(
        "/v1/auth/logout",
        json={"refreshToken": mei_refresh},
        headers={"Authorization": f"Bearer {mei_access}"},
    )
    assert mei_out.status_code == 200

    # Session C (ali, second login): unrevoked Bearer from a DIFFERENT family_id
    ali_login_2 = await api_client.post(
        "/v1/auth/login",
        json={"email": "ali@kopikawan.my", "password": "dev-only-sisa-demo-password"},
    )
    assert ali_login_2.status_code == 200
    ali_access_2 = ali_login_2.json()["accessToken"]
    api_client.cookies.clear()

    # Restore Session A's refresh cookie only (no CSRF header)
    for cname, cval in ali_cookies.items():
        api_client.cookies.set(cname, cval)

    # 1. Revoked Bearer token cannot bypass CSRF to log out Session A
    revoked_attempt = await api_client.post(
        "/v1/auth/logout",
        headers={"Authorization": f"Bearer {mei_access}"},
    )
    assert revoked_attempt.status_code == 401
    assert revoked_attempt.json()["code"] == "INVALID_CSRF_TOKEN"
    assert revoked_attempt.headers.get_list("set-cookie") == []

    # 2. Unrevoked Bearer from a different session family cannot bypass CSRF for Session A
    diff_family_attempt = await api_client.post(
        "/v1/auth/logout",
        headers={"Authorization": f"Bearer {ali_access_2}"},
    )
    assert diff_family_attempt.status_code == 401
    assert diff_family_attempt.json()["code"] == "INVALID_CSRF_TOKEN"
    assert diff_family_attempt.headers.get_list("set-cookie") == []

    # 3. Unrevoked Bearer matching Session A's family_id and sub succeeds
    same_family_logout = await api_client.post(
        "/v1/auth/logout",
        headers={"Authorization": f"Bearer {ali_access}"},
    )
    assert same_family_logout.status_code == 200
    api_client.cookies.clear()
    assert (
        await api_client.post("/v1/auth/refresh", json={"refreshToken": ali_refresh})
    ).status_code == 401


async def test_t5_09_weak_password_rejected_post_rbac_and_redis_error_fails_closed_503(
    api_client: AsyncClient,
    test_env: dict[str, Any],
) -> None:
    """GAP-T5-09: Enforce >=8 char password post-RBAC (422) and fail closed 503 on Redis error."""
    await _seed_test_users(test_env["db"])

    async def _login(email: str) -> str:
        res = await api_client.post(
            "/v1/auth/login",
            json={"email": email, "password": "dev-only-sisa-demo-password"},
        )
        assert res.status_code == 200
        api_client.cookies.clear()
        return str(res.json()["accessToken"])

    hq_tok = await _login("meiling@kopikawan.my")
    ds_tok = await _login("farid@kopikawan.my")

    # (a) Non-ds_admin sending weak password still gets 403 FORBIDDEN_ROLE (RBAC before 422)
    hq_weak = await api_client.post(
        "/v1/users",
        headers={"Authorization": f"Bearer {hq_tok}"},
        json={
            "email": "blocked_weak@kopikawan.my",
            "fullName": "Blocked Weak",
            "password": "pw123",
            "role": "supervisor",
            "outletIds": [],
        },
    )
    assert hq_weak.status_code == 403

    # ds_admin sending <8 char password gets 422 WEAK_PASSWORD on create & patch
    ds_hdrs = {"Authorization": f"Bearer {ds_tok}"}
    ds_weak_create = await api_client.post(
        "/v1/users",
        headers=ds_hdrs,
        json={
            "email": "weak_pw@kopikawan.my",
            "fullName": "Weak Password User",
            "password": "short7",
            "role": "supervisor",
            "outletIds": ["out_bangsar_01"],
        },
    )
    assert ds_weak_create.status_code == 422
    assert ds_weak_create.json()["code"] == "WEAK_PASSWORD"

    ds_weak_patch = await api_client.patch(
        "/v1/users/usr_sup_ali",
        headers=ds_hdrs,
        json={"password": "short7"},
    )
    assert ds_weak_patch.status_code == 422
    assert ds_weak_patch.json()["code"] == "WEAK_PASSWORD"

    # (b) Redis failure during get_caller_context fails closed with structured 503 JSON envelope
    class _BrokenRedis:
        async def exists(self, *_args: Any, **_kwargs: Any) -> int:
            raise ConnectionError("Redis connection lost")

        async def get(self, *_args: Any, **_kwargs: Any) -> str | None:
            raise ConnectionError("Redis connection lost")

    app = test_env["app"]
    orig_redis = app.state.redis
    app.state.redis = _BrokenRedis()
    try:
        err_res = await api_client.get("/v1/auth/me", headers=ds_hdrs)
        assert err_res.status_code == 503
        assert err_res.json()["code"] == "SERVICE_UNAVAILABLE"
    finally:
        app.state.redis = orig_redis
