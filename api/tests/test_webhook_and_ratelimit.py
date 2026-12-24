"""Milestone 4 tests for POS webhook HMAC auth, CSV RBAC, Redis rate limits, and DLQ hygiene."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any

import pytest
from httpx import AsyncClient

from app.config import Settings
from app.core.logging import REDACTED
from app.db.redis import csv_rl_key, webhook_rl_key, webhook_unauth_rl_key
from app.worker.arq_app import DLQ_REDIS_KEY, record_dlq_failure
from tests.conftest import (
    TEST_WEBHOOK_CREDENTIALS,
    jwt_headers,
    post_signed_webhook,
    webhook_headers,
)


# --- Helpers ---
def _sample_webhook_payload(test_env: dict[str, Any], receipt: str) -> dict[str, Any]:
    """Build a minimal valid StoreHub POS webhook payload."""
    return {
        "provider": "storehub",
        "events": [
            {
                "storeId": "BGS-01",
                "sku": "PST-KRP-01",
                "quantity": 1,
                "unitPrice": 3.5,
                "transactionTime": f"{test_env['today_str']}T10:15:00+08:00",
                "receiptNumber": receipt,
                "lineId": "1",
            }
        ],
    }


def _sample_mamak_payload(test_env: dict[str, Any], receipt: str) -> dict[str, Any]:
    """Build a minimal valid StoreHub POS webhook payload targeting Chain B."""
    return {
        "provider": "storehub",
        "events": [
            {
                "storeId": "out_mamak_kl_01",
                "sku": "itm_teh_o_ais_limau",
                "quantity": 2,
                "unitPrice": 2.8,
                "transactionTime": f"{test_env['today_str']}T11:15:00+08:00",
                "receiptNumber": receipt,
                "lineId": "1",
            }
        ],
    }


def _sample_csv_bytes(test_env: dict[str, Any], qty: int = 3) -> bytes:
    """Build a tiny valid CSV file payload for Kopi Kawan."""
    return "\n".join(
        [
            "timestamp,outlet,sku,units_sold,price",
            f"{test_env['today_str']} 08:00,BGS-01,PST-KRP-01,{qty},3.50",
        ]
    ).encode("utf-8")


# --- 1. Per-Chain POS Webhook HMAC Authentication Tests ---
async def test_webhook_hmac_valid_variants_and_chain_derivation(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Accept sha256=hex, raw hex, alias key header, and matching /{chainId} without user JWT."""
    db = test_env["db"]

    # Primary X-Sisa-Key-Id + sha256=<hex> for Chain A
    r_a = await post_signed_webhook(
        api_client,
        _sample_webhook_payload(test_env, "WH-M4-A1"),
        chain_id="chn_kopi_kawan",
    )
    assert r_a.status_code == 200
    assert r_a.json()["acceptedCount"] == 1

    # Chain B credential routes strictly to chn_mamak_maju
    r_b = await post_signed_webhook(
        api_client,
        _sample_mamak_payload(test_env, "WH-M4-B1"),
        chain_id="chn_mamak_maju",
    )
    assert r_b.status_code == 200
    assert r_b.json()["acceptedCount"] == 1
    assert (
        await db["sales"].find_one({"meta.chain_id": "chn_mamak_maju", "pos_tx_id": "WH-M4-B1"})
        is not None
    )

    # Raw hex X-Sisa-Signature (no sha256= prefix) and transitional X-Sisa-Webhook-Key-Id alias
    raw_body = json.dumps(
        _sample_webhook_payload(test_env, "WH-M4-ALIAS"), separators=(",", ":")
    ).encode("utf-8")
    key_a, sec_a = TEST_WEBHOOK_CREDENTIALS["chn_kopi_kawan"]
    raw_hex = hmac.new(sec_a.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    r_alias = await api_client.post(
        "/v1/ingest/pos-webhook/chn_kopi_kawan",
        content=raw_body,
        headers={
            "X-Sisa-Webhook-Key-Id": key_a,
            "X-Sisa-Signature": raw_hex,
            "Content-Type": "application/json",
        },
    )
    assert r_alias.status_code == 200
    assert r_alias.json()["acceptedCount"] == 1


async def test_webhook_hmac_rejects_missing_conflicting_unknown_inactive_and_corrupt(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Reject missing/malformed/conflicting/unknown/inactive/corrupt credentials with 401."""
    db = test_env["db"]
    payload = _sample_webhook_payload(test_env, "WH-M4-BAD")
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    key_a, sec_a = TEST_WEBHOOK_CREDENTIALS["chn_kopi_kawan"]
    valid_sig = f"sha256={hmac.new(sec_a.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()}"

    bad_header_cases = [
        {"Content-Type": "application/json"},  # missing both key and signature
        {"X-Sisa-Key-Id": key_a, "Content-Type": "application/json"},  # missing signature
        {"X-Sisa-Key-Id": key_a, "X-Sisa-Signature": "", "Content-Type": "application/json"},
        {"X-Sisa-Key-Id": key_a, "X-Sisa-Signature": "sha256=", "Content-Type": "application/json"},
        {
            "X-Sisa-Key-Id": key_a,
            "X-Sisa-Signature": "sha256=not-hex!",
            "Content-Type": "application/json",
        },
        {"X-Sisa-Key-Id": "__proto__", "X-Sisa-Signature": valid_sig},
        {
            "X-Sisa-Key-Id": key_a,
            "X-Sisa-Webhook-Key-Id": "whk_other_key",
            "X-Sisa-Signature": valid_sig,
        },
        {"X-Sisa-Key-Id": "whk_unknown_999", "X-Sisa-Signature": valid_sig},
    ]
    for hdrs in bad_header_cases:
        resp = await api_client.post("/v1/ingest/pos-webhook", content=raw_body, headers=hdrs)
        assert resp.status_code == 401
        assert resp.json()["code"] == "INVALID_WEBHOOK_SIGNATURE"

    # Deactivated key returns 401
    await db["webhook_credentials"].update_one({"key_id": key_a}, {"$set": {"is_active": False}})
    deactivated = await post_signed_webhook(api_client, payload, chain_id="chn_kopi_kawan")
    assert deactivated.status_code == 401
    assert deactivated.json()["code"] == "INVALID_WEBHOOK_SIGNATURE"

    # Corrupted secret_ciphertext returns 401 cleanly (no 500)
    await db["webhook_credentials"].update_one(
        {"key_id": key_a},
        {"$set": {"is_active": True, "secret_ciphertext": "v1:corrupted-payload"}},
    )
    corrupt = await post_signed_webhook(api_client, payload, chain_id="chn_kopi_kawan")
    assert corrupt.status_code == 401
    assert corrupt.json()["code"] == "INVALID_WEBHOOK_SIGNATURE"


async def test_webhook_hmac_tamper_malformed_json_and_spoof_isolation(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Enforce exact raw-byte signing, 401-before-422 ordering, path check, and spoof immunity."""
    settings: Settings = test_env["settings"]
    db = test_env["db"]

    # 1. Body tampering & whitespace reformatting after signing -> 401
    payload = _sample_webhook_payload(test_env, "WH-M4-TAMPER")
    compact_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    pretty_bytes = json.dumps(payload, indent=2).encode("utf-8")
    signed_hdrs = webhook_headers(compact_bytes, chain_id="chn_kopi_kawan")

    tamper_ws = await api_client.post(
        "/v1/ingest/pos-webhook", content=pretty_bytes, headers=signed_hdrs
    )
    assert tamper_ws.status_code == 401
    assert tamper_ws.json()["code"] == "INVALID_WEBHOOK_SIGNATURE"

    tamper_1b = compact_bytes.replace(b'"quantity":1', b'"quantity":9')
    tamper_resp = await api_client.post(
        "/v1/ingest/pos-webhook", content=tamper_1b, headers=signed_hdrs
    )
    assert tamper_resp.status_code == 401
    assert tamper_resp.json()["code"] == "INVALID_WEBHOOK_SIGNATURE"

    # 2. Malformed JSON without valid HMAC MUST return 401, never 422
    bad_json_bytes = b"{not-valid-json"
    unauth_bad_json = await api_client.post(
        "/v1/ingest/pos-webhook",
        content=bad_json_bytes,
        headers={
            "X-Sisa-Key-Id": "whk_chn_kopi_kawan_dev",
            "X-Sisa-Signature": "sha256=" + "0" * 64,
        },
    )
    assert unauth_bad_json.status_code == 401
    assert unauth_bad_json.json()["code"] == "INVALID_WEBHOOK_SIGNATURE"

    # Signed malformed JSON passes HMAC and returns 422 VALIDATION_ERROR
    auth_bad_json = await post_signed_webhook(api_client, bad_json_bytes, chain_id="chn_kopi_kawan")
    assert auth_bad_json.status_code == 422
    assert auth_bad_json.json()["code"] == "VALIDATION_ERROR"

    # 3. Path {chainId} mismatch returns 401
    mismatch = await post_signed_webhook(
        api_client,
        payload,
        chain_id="chn_kopi_kawan",
        path="/v1/ingest/pos-webhook/chn_mamak_maju",
    )
    assert mismatch.status_code == 401
    assert mismatch.json()["code"] == "INVALID_WEBHOOK_SIGNATURE"

    # 4. Spoofed X-Sisa-Chain-Id and Chain B Bearer JWT are ignored when Chain A HMAC is valid
    mamak_jwt = jwt_headers(settings, chain_id="chn_mamak_maju", role="hq_ops")
    spoof_resp = await post_signed_webhook(
        api_client,
        _sample_webhook_payload(test_env, "WH-M4-SPOOF"),
        chain_id="chn_kopi_kawan",
        extra_headers={**mamak_jwt, "X-Sisa-Chain-Id": "chn_mamak_maju"},
    )
    assert spoof_resp.status_code == 200
    assert (
        await db["sales"].find_one({"meta.chain_id": "chn_kopi_kawan", "pos_tx_id": "WH-M4-SPOOF"})
        is not None
    )
    assert (
        await db["sales"].find_one({"meta.chain_id": "chn_mamak_maju", "pos_tx_id": "WH-M4-SPOOF"})
        is None
    )

    # 5. User JWT alone cannot call webhook; webhook HMAC alone cannot call /v1/outlets
    jwt_on_wh = await api_client.post("/v1/ingest/pos-webhook", headers=mamak_jwt, json=payload)
    assert jwt_on_wh.status_code == 401
    assert jwt_on_wh.json()["code"] == "INVALID_WEBHOOK_SIGNATURE"

    hmac_on_user = await api_client.get("/v1/outlets", headers=signed_hdrs)
    assert hmac_on_user.status_code == 401
    assert hmac_on_user.json()["code"] == "MISSING_CALLER_CONTEXT"


# --- 2. CSV Ingestion RBAC & Rate-Limit Order Tests ---
async def test_csv_ingest_rbac_rejects_supervisor_before_rate_limit(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Supervisor gets 403 FORBIDDEN_ROLE on /v1/ingest/csv with zero sisa:v1:rl:csv keys."""
    settings: Settings = test_env["settings"]
    rds = test_env["redis"]
    csv_bytes = _sample_csv_bytes(test_env)

    sup_hdrs = jwt_headers(settings, chain_id="chn_kopi_kawan", role="supervisor")
    sup_resp = await api_client.post(
        "/v1/ingest/csv",
        headers=sup_hdrs,
        files={"file": ("sup.csv", csv_bytes, "text/csv")},
    )
    assert sup_resp.status_code == 403
    assert sup_resp.json()["code"] == "FORBIDDEN_ROLE"

    rl_keys = [k async for k in rds.scan_iter("sisa:v1:rl:csv:chn_kopi_kawan:*")]
    assert rl_keys == []

    # Both hq_ops and ds_admin are permitted
    for idx, role in enumerate(("hq_ops", "ds_admin")):
        csv_payload = _sample_csv_bytes(test_env, qty=idx + 1)
        ok_resp = await api_client.post(
            "/v1/ingest/csv",
            headers=jwt_headers(settings, chain_id="chn_kopi_kawan", role=role),
            files={"file": (f"{role}_{idx}.csv", csv_payload, "text/csv")},
        )
        assert ok_resp.status_code == 200


# --- 3. Redis Rate Limiting (429 + Retry-After + Isolation + Recovery) ---
async def test_webhook_rate_limit_boundary_isolation_unauth_and_recovery(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Enforce exact webhook 429 boundary, chain isolation, unauth IP bucket, and recovery."""
    settings: Settings = test_env["settings"]
    rds = test_env["redis"]
    settings.rate_limit_webhook_per_min = 4
    settings.rate_limit_webhook_unauth_per_min = 5

    # 1. Exact 1..N succeed and set TTL > 0; N+1 returns 429 + Retry-After >= 1
    for idx in range(4):
        ok = await post_signed_webhook(
            api_client,
            _sample_webhook_payload(test_env, f"WH-RL-A-{idx}"),
            chain_id="chn_kopi_kawan",
        )
        assert ok.status_code == 200

    wh_keys_a = [k async for k in rds.scan_iter("sisa:v1:rl:webhook:chn_kopi_kawan:*")]
    assert len(wh_keys_a) == 1
    assert await rds.ttl(wh_keys_a[0]) > 0

    over = await post_signed_webhook(
        api_client,
        _sample_webhook_payload(test_env, "WH-RL-A-OVER"),
        chain_id="chn_kopi_kawan",
    )
    assert over.status_code == 429
    assert over.json()["code"] == "RATE_LIMIT_EXCEEDED"
    assert int(over.headers["Retry-After"]) >= 1

    # 2. Chain B remains unthrottled while Chain A is 429
    chain_b_ok = await post_signed_webhook(
        api_client,
        _sample_mamak_payload(test_env, "WH-RL-B-1"),
        chain_id="chn_mamak_maju",
    )
    assert chain_b_ok.status_code == 200

    # 3. Window recovery restores 200 OK
    await rds.delete(*wh_keys_a)
    recovered = await post_signed_webhook(
        api_client,
        _sample_webhook_payload(test_env, "WH-RL-A-REC"),
        chain_id="chn_kopi_kawan",
    )
    assert recovered.status_code == 200

    # 4. Bad HMAC probes never consume Chain B's valid quota, and unauth IP bucket enforces 429
    for idx in range(5):
        bad_probe = await post_signed_webhook(
            api_client,
            _sample_mamak_payload(test_env, f"WH-BAD-{idx}"),
            chain_id="chn_mamak_maju",
            secret="wrong-secret-xyz",
        )
        assert bad_probe.status_code == 401

    unauth_keys = [k async for k in rds.scan_iter("sisa:v1:rl:webhook_unauth:*")]
    assert len(unauth_keys) == 1
    assert await rds.ttl(unauth_keys[0]) > 0

    # Chain B valid quota still intact after bad probes
    chain_b_after_probes = await post_signed_webhook(
        api_client,
        _sample_mamak_payload(test_env, "WH-RL-B-2"),
        chain_id="chn_mamak_maju",
    )
    assert chain_b_after_probes.status_code == 200

    # 6th bad probe hits unauth IP bucket 429 + Retry-After
    unauth_over = await post_signed_webhook(
        api_client,
        _sample_mamak_payload(test_env, "WH-BAD-OVER"),
        chain_id="chn_mamak_maju",
        secret="wrong-secret-xyz",
    )
    assert unauth_over.status_code == 429
    assert unauth_over.json()["code"] == "RATE_LIMIT_EXCEEDED"
    assert int(unauth_over.headers["Retry-After"]) >= 1

    # Verify key-builder names match canonical pattern
    assert (
        webhook_rl_key("chn_kopi_kawan", "127.0.0.1")
        == "sisa:v1:rl:webhook:chn_kopi_kawan:127.0.0.1"
    )
    assert webhook_unauth_rl_key("127.0.0.1") == "sisa:v1:rl:webhook_unauth:127.0.0.1"
    assert csv_rl_key("chn_kopi_kawan", "usr_hq_mei") == "sisa:v1:rl:csv:chn_kopi_kawan:usr_hq_mei"


async def test_csv_rate_limit_boundary_per_user_isolation_and_fail_open(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """Enforce exact CSV 429 boundary, per-user isolation, recovery, and fail-open offline Redis."""
    settings: Settings = test_env["settings"]
    rds = test_env["redis"]
    app = test_env["app"]
    settings.rate_limit_csv_per_min = 3

    hq_hdrs = jwt_headers(settings, chain_id="chn_kopi_kawan", role="hq_ops")
    ds_hdrs = jwt_headers(settings, chain_id="chn_kopi_kawan", role="ds_admin")

    for idx in range(3):
        resp = await api_client.post(
            "/v1/ingest/csv",
            headers=hq_hdrs,
            files={"file": (f"hq_{idx}.csv", _sample_csv_bytes(test_env, qty=idx + 1), "text/csv")},
        )
        assert resp.status_code == 200

    hq_key = csv_rl_key("chn_kopi_kawan", "usr_hq_mei")
    assert await rds.ttl(hq_key) > 0

    over = await api_client.post(
        "/v1/ingest/csv",
        headers=hq_hdrs,
        files={"file": ("hq_over.csv", _sample_csv_bytes(test_env, qty=9), "text/csv")},
    )
    assert over.status_code == 429
    assert over.json()["code"] == "RATE_LIMIT_EXCEEDED"
    assert int(over.headers["Retry-After"]) >= 1

    # Different user in same chain stays unthrottled
    ds_ok = await api_client.post(
        "/v1/ingest/csv",
        headers=ds_hdrs,
        files={"file": ("ds_ok.csv", _sample_csv_bytes(test_env, qty=10), "text/csv")},
    )
    assert ds_ok.status_code == 200

    # Clearing key restores 200
    await rds.delete(hq_key)
    recovered = await api_client.post(
        "/v1/ingest/csv",
        headers=hq_hdrs,
        files={"file": ("hq_rec.csv", _sample_csv_bytes(test_env, qty=11), "text/csv")},
    )
    assert recovered.status_code == 200

    # Offline Redis (None) fails open cleanly
    app.state.redis = None
    try:
        offline_ok = await api_client.post(
            "/v1/ingest/csv",
            headers=hq_hdrs,
            files={"file": ("hq_off.csv", _sample_csv_bytes(test_env, qty=12), "text/csv")},
        )
        assert offline_ok.status_code == 200
    finally:
        app.state.redis = rds


# --- 4. Logging & DLQ Redaction Hygiene Tests ---
async def test_ingest_logging_and_arq_dlq_redact_secrets_and_pii(
    api_client: AsyncClient, test_env: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Webhook auth logs and ARQ DLQ records must never store raw secrets, signatures, or PII."""
    db = test_env["db"]
    rds = test_env["redis"]
    fake_sig = "sha256=" + "ab" * 32

    with caplog.at_level(logging.WARNING, logger="sisa"):
        resp = await api_client.post(
            "/v1/ingest/pos-webhook",
            content=b'{"provider":"storehub","events":[]}',
            headers={
                "X-Sisa-Key-Id": "whk_chn_kopi_kawan_dev",
                "X-Sisa-Signature": fake_sig,
                "Content-Type": "application/json",
            },
        )
    assert resp.status_code == 401
    log_dump = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "dev-only-webhook-secret" not in log_dump
    assert fake_sig not in log_dump

    # ARQ DLQ failure redacts secret/email/JWT before Mongo & Redis persistence
    secret_exc = RuntimeError("Failed for email=meiling@kopikawan.my secret=super-secret-value-123")
    await record_dlq_failure(
        db=db,
        rds=rds,
        task_id="tsk_dlq_redaction",
        chain_id="chn_kopi_kawan",
        business_date=test_env["today_str"],
        stage="infer_chain_forecasts",
        exc=secret_exc,
        attempt_count=1,
    )
    dlq_doc = await db["job_dlq"].find_one({"task_id": "tsk_dlq_redaction"})
    assert dlq_doc is not None
    assert "meiling@kopikawan.my" not in dlq_doc["error_message"]
    assert "super-secret-value-123" not in dlq_doc["error_message"]
    assert REDACTED in dlq_doc["error_message"]

    redis_dlq = await rds.lrange(DLQ_REDIS_KEY, 0, 5)
    assert redis_dlq
    assert "meiling@kopikawan.my" not in redis_dlq[0]
    assert "super-secret-value-123" not in redis_dlq[0]


# --- 5. Tier 5 Adversarial Webhook 401 Non-Oracle Test ---
async def test_t5_07_webhook_401_responses_are_identical_across_key_and_hmac_failures(
    api_client: AsyncClient, test_env: dict[str, Any]
) -> None:
    """GAP-T5-07: Unknown/inactive key_id, bad HMAC, and wrong chainId return identical 401."""
    db = test_env["db"]
    payload = _sample_webhook_payload(test_env, "WH-T5-ORACLE")
    key_a, _ = TEST_WEBHOOK_CREDENTIALS["chn_kopi_kawan"]

    # 1. Unknown key_id
    r_unknown = await post_signed_webhook(
        api_client, payload, chain_id="chn_kopi_kawan", key_id="whk_nonexistent_t5"
    )
    # 2. Active key_id + bad HMAC
    r_bad_hmac = await post_signed_webhook(
        api_client, payload, chain_id="chn_kopi_kawan", secret="wrong-secret-t5"
    )
    # 3. Wrong /{chainId} path with valid Chain A signature
    r_wrong_chain = await post_signed_webhook(
        api_client,
        payload,
        chain_id="chn_kopi_kawan",
        path="/v1/ingest/pos-webhook/chn_mamak_maju",
    )
    # 4. Inactive key_id
    await db["webhook_credentials"].update_one({"key_id": key_a}, {"$set": {"is_active": False}})
    r_inactive = await post_signed_webhook(api_client, payload, chain_id="chn_kopi_kawan")

    responses = [r_unknown, r_bad_hmac, r_wrong_chain, r_inactive]
    for resp in responses:
        assert resp.status_code == 401
        assert resp.json() == {
            "detail": "Invalid webhook credentials",
            "code": "INVALID_WEBHOOK_SIGNATURE",
        }
