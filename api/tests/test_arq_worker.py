"""ARQ async worker task, idempotent job_runs, exponential retry, and DLQ tests."""

from __future__ import annotations

import json
import random
from datetime import timedelta
from typing import Any

import pytest
from arq import Retry

from app.core.time import today_myt_date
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
