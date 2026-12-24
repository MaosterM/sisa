"""ARQ async worker task, idempotent job_runs, exponential retry, and DLQ tests."""

from __future__ import annotations

import json
import random
from datetime import timedelta
from typing import Any

import pytest
from arq import Retry

from app.core.time import today_myt_date
from app.db.mongo import to_decimal128
from app.db.redis import fc_status_key, fc_ver_key
from app.worker.arq_app import (
    DLQ_REDIS_KEY,
    WorkerSettings,
    compute_retry_delay_seconds,
    infer_chain_forecasts,
    recompute_chain_features,
    run_chain_backtest,
)


# --- ARQ Worker Task & Resilience Tests ---
async def test_arq_infer_chain_forecasts_and_idempotent_job_runs(
    test_env: dict[str, Any],
) -> None:
    """Run infer_chain_forecasts against live DB/Redis, warming caches & skipping duplicate runs."""
    db = test_env["db"]
    rds = test_env["redis"]
    settings = test_env["settings"]
    future_date = (today_myt_date() + timedelta(days=1)).isoformat()

    assert infer_chain_forecasts in WorkerSettings.functions
    assert recompute_chain_features in WorkerSettings.functions
    assert run_chain_backtest in WorkerSettings.functions

    ctx = {"db": db, "redis": rds, "settings": settings, "job_try": 1}
    res1 = await infer_chain_forecasts(ctx, "chn_kopi_kawan", future_date)
    assert res1["status"] == "completed"
    assert res1["forecasts_upserted"] > 0

    job_doc = await db["job_runs"].find_one(
        {"chain_id": "chn_kopi_kawan", "business_date": future_date}
    )
    assert job_doc is not None and job_doc["status"] == "completed"
    assert await rds.get(f"sisa:v1:fc_ver:chn_kopi_kawan:{future_date}") is not None

    # Second call with same date & no model override skips idempotently
    res2 = await infer_chain_forecasts(ctx, "chn_kopi_kawan", future_date)
    assert res2["status"] == "skipped_already_completed"


async def test_arq_retry_backoff_and_deterministic_dlq(test_env: dict[str, Any]) -> None:
    """Verify bounded exponential jitter retry for transient errors and fail-fast DLQ."""
    rng = random.Random(7)
    for attempt in range(5):
        delay = compute_retry_delay_seconds(attempt, rng=rng)
        cap = min(300.0, 15.0 * (2**attempt))
        assert 0.5 * cap <= delay <= cap

    db = test_env["db"]
    rds = test_env["redis"]
    settings = test_env["settings"]

    # Transient error raises arq.Retry with defer when job_try <= 5
    with pytest.raises(Retry):
        await infer_chain_forecasts(
            {"db": None, "redis": rds, "settings": settings, "job_try": 1},
            "chn_kopi_kawan",
            test_env["today_str"],
        )

    # Deterministic error (insufficient data -> ValueError) fails fast to job_dlq & Redis DLQ
    with pytest.raises(ValueError):
        await run_chain_backtest(
            {"db": db, "redis": rds, "settings": settings, "job_try": 1},
            "chn_nonexistent_chain",
            3,
        )

    dlq_doc = await db["job_dlq"].find_one({"chain_id": "chn_nonexistent_chain"})
    assert dlq_doc is not None
    assert dlq_doc["error_type"] == "ValueError"
    assert dlq_doc["attempt_count"] == 1

    redis_dlq = await rds.lrange(DLQ_REDIS_KEY, 0, -1)
    assert any(json.loads(item)["chainId"] == "chn_nonexistent_chain" for item in redis_dlq)


class _RecordingRedisProxy:
    """Pass-through Redis proxy recording set() key order without altering live Redis calls."""

    def __init__(self, target: Any) -> None:
        self._target = target
        self.set_calls: list[tuple[str, str]] = []

    async def set(self, key: str, value: str, *args: Any, **kwargs: Any) -> Any:
        self.set_calls.append((key, value))
        return await self._target.set(key, value, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target, name)


async def test_infer_chain_forecasts_prewarms_override_cr_before_fc_ver_and_bumps_7_days(
    test_env: dict[str, Any],
) -> None:
    """Pre-warm today/fc_series with outlet-override CR before flipping fc_ver across 7 days."""
    db = test_env["db"]
    rds = test_env["redis"]
    settings = test_env["settings"]
    ref_date = today_myt_date() + timedelta(days=2)
    run_date = ref_date.isoformat()
    target_dates = [(ref_date + timedelta(days=d)).isoformat() for d in range(7)]

    # Set an outlet-specific pricing override on out_bangsar_01 (CR = 1 / 32 = 0.0313)
    await db["items"].update_one(
        {"chain_id": "chn_kopi_kawan", "item_id": "itm_curry_puff"},
        {
            "$set": {
                "outlet_overrides": {
                    "out_bangsar_01": {
                        "selling_price_myr": to_decimal128(32.00, 2),
                        "unit_cost_myr": to_decimal128(31.00, 2),
                        "disposal_cost_myr": to_decimal128(0.00, 2),
                        "salvage_value_myr": to_decimal128(0.00, 2),
                    }
                }
            }
        },
    )

    # Seed stale fc_ver values across all 7 dates to prove all 7 are bumped
    for idx, tdate in enumerate(target_dates):
        await rds.set(fc_ver_key("chn_kopi_kawan", tdate), f"stale_ver_{idx}")

    proxy = _RecordingRedisProxy(rds)
    ctx = {"db": db, "redis": proxy, "settings": settings, "job_try": 1}
    res = await infer_chain_forecasts(ctx, "chn_kopi_kawan", run_date)
    assert res["status"] == "completed"

    keys_written = [k for k, _ in proxy.set_calls]
    prewarm_indices = [
        i
        for i, k in enumerate(keys_written)
        if k.startswith("sisa:v1:today:chn_kopi_kawan:")
        or k.startswith("sisa:v1:fc:chn_kopi_kawan:")
    ]
    ver_indices = [
        i for i, k in enumerate(keys_written) if k.startswith("sisa:v1:fc_ver:chn_kopi_kawan:")
    ]
    status_indices = [
        i for i, k in enumerate(keys_written) if k.startswith("sisa:v1:fc_status:chn_kopi_kawan:")
    ]
    assert prewarm_indices and ver_indices and status_indices
    assert max(prewarm_indices) < min(ver_indices)
    assert max(prewarm_indices) < min(status_indices)

    # Verify all 7 target dates got fresh fc_ver and READY fc_status
    for idx, tdate in enumerate(target_dates):
        new_ver = await rds.get(fc_ver_key("chn_kopi_kawan", tdate))
        assert new_ver is not None and new_ver != f"stale_ver_{idx}"
        status_raw = await rds.get(fc_status_key("chn_kopi_kawan", tdate))
        assert status_raw is not None and json.loads(status_raw)["status"] == "READY"

    # Verify pre-warmed fc_series_key stores outlet-override criticalRatio for out_bangsar_01
    run_ver = await rds.get(fc_ver_key("chn_kopi_kawan", run_date))
    assert run_ver is not None
    bangsar_raw = await rds.get(
        f"sisa:v1:fc:chn_kopi_kawan:out_bangsar_01:itm_curry_puff:{run_date}:d7:v{run_ver}"
    )
    gtown_raw = await rds.get(
        f"sisa:v1:fc:chn_kopi_kawan:out_gtown_02:itm_curry_puff:{run_date}:d7:v{run_ver}"
    )
    assert bangsar_raw is not None and gtown_raw is not None
    assert json.loads(bangsar_raw)["criticalRatio"] == 0.0313
    assert json.loads(gtown_raw)["criticalRatio"] != 0.0313


# --- Tier 5 Adversarial DLQ Redaction Tests ---
async def test_t5_04_record_dlq_failure_redacts_full_traceback_before_tail_slicing(
    test_env: dict[str, Any],
) -> None:
    """GAP-T5-04: Secrets straddling the -4000 traceback slice boundary must be redacted."""
    import traceback

    from app.core.logging import REDACTED, redact_text
    from app.worker.arq_app import record_dlq_failure

    db = test_env["db"]
    rds = test_env["redis"]
    sample_jwt = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiJ1c3JfZGxxX3Q1In0."
        "BoundarySignatureToken12345"
    )

    def _raise_with_pad(msg: str) -> BaseException:
        try:
            raise RuntimeError(msg)
        except RuntimeError as exc:
            return exc

    # Measure base traceback tail from 'ord=' so padding aligns -4000 mid-key ('password=')
    base_msg = f"password=BoundarySecretLeak999 Bearer {sample_jwt} "
    probe_exc = _raise_with_pad(base_msg)
    probe_tb = "".join(
        traceback.format_exception(type(probe_exc), probe_exc, probe_exc.__traceback__)
    )
    tail_from_ord = len(probe_tb) - probe_tb.index("ord=BoundarySecretLeak999")
    pad_len = max(0, 4000 - tail_from_ord)
    boundary_exc = _raise_with_pad(base_msg + ("Z" * pad_len))

    full_tb = "".join(
        traceback.format_exception(type(boundary_exc), boundary_exc, boundary_exc.__traceback__)
    )
    # Confirm pre-fix bug: slicing [-4000:] first cuts 'password=' -> 'ord=' and leaks secret
    assert full_tb[-4000:].startswith("ord=BoundarySecretLeak999")
    assert "BoundarySecretLeak999" in redact_text(full_tb[-4000:])

    await record_dlq_failure(
        db=db,
        rds=rds,
        task_id="tsk_t5_04_boundary",
        chain_id="chn_kopi_kawan",
        business_date=test_env["today_str"],
        stage="infer_chain_forecasts",
        exc=boundary_exc,
        attempt_count=1,
    )

    dlq_doc = await db["job_dlq"].find_one({"task_id": "tsk_t5_04_boundary"})
    assert dlq_doc is not None
    tb_stored = str(dlq_doc["traceback"])
    assert len(tb_stored) <= 4000
    assert "BoundarySecretLeak999" not in tb_stored
    assert "BoundarySignatureToken12345" not in tb_stored
    assert sample_jwt not in tb_stored
    assert REDACTED in tb_stored

    # Also verify a Bearer JWT directly straddling -4000 leaks post-slice but is scrubbed by DLQ
    jwt_base_msg = f"Bearer {sample_jwt} "
    jwt_probe_exc = _raise_with_pad(jwt_base_msg)
    jwt_probe_tb = "".join(
        traceback.format_exception(type(jwt_probe_exc), jwt_probe_exc, jwt_probe_exc.__traceback__)
    )
    jwt_tail = len(jwt_probe_tb) - jwt_probe_tb.index("GciOiJIUzI1Ni")
    jwt_boundary_exc = _raise_with_pad(jwt_base_msg + ("Z" * max(0, 4000 - jwt_tail)))
    jwt_full_tb = "".join(
        traceback.format_exception(
            type(jwt_boundary_exc), jwt_boundary_exc, jwt_boundary_exc.__traceback__
        )
    )
    assert jwt_full_tb[-4000:].startswith("GciOiJIUzI1Ni")
    assert "BoundarySignatureToken12345" in redact_text(jwt_full_tb[-4000:])

    await record_dlq_failure(
        db=db,
        rds=rds,
        task_id="tsk_t5_04_jwt_boundary",
        chain_id="chn_kopi_kawan",
        business_date=test_env["today_str"],
        stage="infer_chain_forecasts",
        exc=jwt_boundary_exc,
        attempt_count=1,
    )

    jwt_dlq_doc = await db["job_dlq"].find_one({"task_id": "tsk_t5_04_jwt_boundary"})
    assert jwt_dlq_doc is not None
    jwt_tb_stored = str(jwt_dlq_doc["traceback"])
    assert len(jwt_tb_stored) <= 4000
    assert "BoundarySignatureToken12345" not in jwt_tb_stored
    assert sample_jwt not in jwt_tb_stored
    assert REDACTED in jwt_tb_stored
