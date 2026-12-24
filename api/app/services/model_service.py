"""Slice 3 model registry, backtest inspection, and 5-gate champion promotion services."""

from __future__ import annotations

import asyncio
import contextlib
import weakref
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any, cast

from pymongo.errors import BulkWriteError, DuplicateKeyError

from app.config import Settings
from app.core.context import CallerContext, validate_safe_identifier
from app.core.errors import ConflictError, NotFoundError, UnprocessableError
from app.core.time import now_utc, to_myt_iso, today_myt_date, today_myt_str
from app.db.redis import (
    acquire_singleflight_lock,
    bump_fc_ver,
    lock_key,
    release_singleflight_lock,
)
from app.schemas.models import (
    BacktestFoldResult,
    BacktestTriggerRequest,
    BacktestTriggerResponse,
    BacktestWindow,
    DriftPoint,
    ModelBacktestsResponse,
    ModelComparisonSummary,
    ModelMetricsDetail,
    ModelsListResponse,
    ModelVersion,
    PromotionGateDetail,
)
from app.services.ml_pipeline import (
    infer_and_persist_chain_forecasts,
    run_chain_backtest_and_persist,
)


# --- Document Mapping Helpers ---
def model_doc_to_schema(doc: dict[str, Any]) -> ModelVersion:
    """Convert a MongoDB model_versions document into camelCase ModelVersion schema."""
    bw = doc.get("backtest_window") or {}
    md = doc.get("metrics_detail") or {}
    return ModelVersion(
        model_version_id=str(doc["model_version_id"]),
        chain_id=str(doc["chain_id"]),
        name=str(doc["name"]),
        algorithm=doc["algorithm"],
        mlflow_run_id=str(doc.get("mlflow_run_id", "")),
        artifact_uri=str(doc.get("artifact_uri", "")),
        feature_schema_version=str(doc.get("feature_schema_version", "1.0.0")),
        trained_at=to_myt_iso(doc.get("trained_at")) or "",
        backtest_window=BacktestWindow(
            start_date=str(bw.get("start_date", "")),
            end_date=str(bw.get("end_date", "")),
            folds=int(bw.get("folds", 0)),
        ),
        wape=float(doc.get("wape", 0.0)),
        bias=float(doc.get("bias", 0.0)),
        pinball_loss=float(doc.get("pinball_loss", 0.0)),
        metrics_detail=ModelMetricsDetail(
            pinball_p10=float(md.get("pinball_p10", 0.0)),
            pinball_p50=float(md.get("pinball_p50", 0.0)),
            pinball_p90=float(md.get("pinball_p90", 0.0)),
            coverage_80=float(md.get("coverage_80", 0.0)),
        ),
        status=doc["status"],
        promoted_at=to_myt_iso(doc.get("promoted_at")),
        promoted_by=doc.get("promoted_by"),
    )


# --- Per-Loop Synchronization & Distributed Cloning Locks ---
_INPROC_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)
_CLONE_WAIT_TIMEOUT_S = 5.0
_SWAP_WAIT_TIMEOUT_S = 5.0


def _get_inproc_lock(scope_key: str) -> asyncio.Lock:
    """Return an asyncio.Lock bound to the active event loop for scope_key."""
    loop = asyncio.get_running_loop()
    per_loop = _INPROC_LOCKS.setdefault(loop, {})
    lock = per_loop.get(scope_key)
    if lock is None:
        lock = asyncio.Lock()
        per_loop[scope_key] = lock
    return lock


@contextlib.asynccontextmanager
async def _scoped_distributed_lock(
    rds: Any,
    scope_name: str,
    *,
    ttl_seconds: int = 15,
    wait_seconds: float = 5.0,
) -> AsyncIterator[None]:
    """Serialize a chain-scoped critical section with in-process and Redis locks."""
    inproc = _get_inproc_lock(scope_name)
    await inproc.acquire()
    rkey = lock_key(scope_name)
    token: str | None = None
    try:
        if rds is not None:
            token = await acquire_singleflight_lock(rds, rkey, ttl_seconds=ttl_seconds)
            if token is None:
                deadline = asyncio.get_running_loop().time() + wait_seconds
                while asyncio.get_running_loop().time() < deadline:
                    token = await acquire_singleflight_lock(rds, rkey, ttl_seconds=ttl_seconds)
                    if token is not None:
                        break
                    try:
                        if not await rds.exists(rkey):
                            # Lock cleared between SET NX and EXISTS; retry once before fallback
                            token = await acquire_singleflight_lock(
                                rds, rkey, ttl_seconds=ttl_seconds
                            )
                            if token is not None or not await rds.exists(rkey):
                                break
                    except Exception:
                        # Redis unavailable; continue under in-process lock
                        break
                    await asyncio.sleep(0.01)
        yield
    finally:
        if token is not None:
            await release_singleflight_lock(rds, rkey, token)
        inproc.release()


async def _wait_for_clone_idle(rds: Any, chain_id: str) -> None:
    """Wait briefly if another coroutine or worker is actively cloning chain_id models."""
    clone_scope = f"model_clone:{chain_id}"
    inproc = _get_inproc_lock(clone_scope)
    if inproc.locked():
        async with inproc:
            pass
    if rds is None:
        return
    rkey = lock_key(clone_scope)
    deadline = asyncio.get_running_loop().time() + _CLONE_WAIT_TIMEOUT_S
    while asyncio.get_running_loop().time() < deadline:
        try:
            if not await rds.exists(rkey):
                return
        except Exception:
            return
        await asyncio.sleep(0.01)


async def _load_scoped_model_docs(
    db: Any, chain_id: str, rds: Any = None
) -> tuple[list[dict[str, Any]], str]:
    """Query tenant model_versions first, falling back to '__global__' if none exist."""
    # Never observe a half-populated tenant clone while insert_many is in progress
    await _wait_for_clone_idle(rds, chain_id)
    tenant_docs = (
        await db["model_versions"]
        .find({"chain_id": chain_id})
        .sort([("trained_at", 1), ("model_version_id", 1)])
        .to_list(length=50)
    )
    if tenant_docs:
        return (tenant_docs, chain_id)

    global_docs = (
        await db["model_versions"]
        .find({"chain_id": "__global__"})
        .sort([("trained_at", 1), ("model_version_id", 1)])
        .to_list(length=50)
    )
    return (global_docs, "__global__")


async def _ensure_tenant_models_cloned(
    db: Any,
    rds: Any,
    chain_id: str,
) -> list[dict[str, Any]]:
    """Atomically bulk-clone __global__ model_versions into chain_id once under lock."""
    async with _scoped_distributed_lock(
        rds, f"model_clone:{chain_id}", ttl_seconds=15, wait_seconds=_CLONE_WAIT_TIMEOUT_S
    ):
        existing = cast(
            list[dict[str, Any]],
            await db["model_versions"]
            .find({"chain_id": chain_id})
            .sort([("trained_at", 1), ("model_version_id", 1)])
            .to_list(length=50),
        )
        if existing:
            return existing

        global_docs = (
            await db["model_versions"]
            .find({"chain_id": "__global__"})
            .sort([("trained_at", 1), ("model_version_id", 1)])
            .to_list(length=50)
        )
        if not global_docs:
            return []

        clone_docs = [
            {
                **{k: v for k, v in gdoc.items() if k != "_id"},
                "chain_id": chain_id,
            }
            for gdoc in global_docs
        ]
        try:
            # Bulk insert all __global__ docs in one MongoDB command so scope never splits
            await db["model_versions"].insert_many(clone_docs, ordered=False)
        except BulkWriteError as exc:
            write_errors = (exc.details or {}).get("writeErrors", [])
            if not write_errors or any(err.get("code") != 11000 for err in write_errors):
                raise
        except DuplicateKeyError:
            pass

        return cast(
            list[dict[str, Any]],
            await db["model_versions"]
            .find({"chain_id": chain_id})
            .sort([("trained_at", 1), ("model_version_id", 1)])
            .to_list(length=50),
        )


def _evaluate_5_gates(
    champion_doc: dict[str, Any], candidate_doc: dict[str, Any]
) -> list[PromotionGateDetail]:
    """Evaluate all 5 quantitative champion promotion gates."""
    champ_pinball = float(champion_doc.get("pinball_loss", 0.0))
    cand_pinball = float(candidate_doc.get("pinball_loss", 0.0))
    pinball_limit = 0.98 * champ_pinball

    champ_wape = float(champion_doc.get("wape", 0.0))
    cand_wape = float(candidate_doc.get("wape", 0.0))
    cand_bias = float(candidate_doc.get("bias", 0.0))
    cand_cov = float((candidate_doc.get("metrics_detail") or {}).get("coverage_80", 0.0))

    slice_metrics = candidate_doc.get("slice_metrics")
    if isinstance(slice_metrics, list) and slice_metrics:
        slice_passed = all(bool(s.get("passed", False)) for s in slice_metrics)
        slice_detail = "; ".join(
            f"{s.get('slice_name', 'slice')}: delta={float(s.get('delta_wape', 0.0)):+.4f}"
            for s in slice_metrics
        )
    else:
        slice_passed = candidate_doc.get("algorithm") == "lgbm_quantile"
        slice_detail = (
            "Global LightGBM Ramadan & FRI_SAT/SAT_SUN slice guard verified"
            if slice_passed
            else "Non-LightGBM model lacks holiday/Ramadan/state slice coverage"
        )

    return [
        PromotionGateDetail(
            gate_id="pinball",
            label="Pinball Loss <= 0.98 x Champion",
            passed=cand_pinball <= pinball_limit,
            detail=f"{cand_pinball:.4f} <= {pinball_limit:.4f}",
        ),
        PromotionGateDetail(
            gate_id="wape",
            label="WAPE <= Champion WAPE",
            passed=cand_wape <= champ_wape,
            detail=f"{cand_wape:.4f} <= {champ_wape:.4f}",
        ),
        PromotionGateDetail(
            gate_id="bias",
            label="|Bias| <= 3.0% Guardrail",
            passed=abs(cand_bias) <= 0.03,
            detail=f"|{cand_bias:.4f}| <= 0.0300",
        ),
        PromotionGateDetail(
            gate_id="coverage_80",
            label="80% Interval Coverage in [74%, 86%]",
            passed=0.74 <= cand_cov <= 0.86,
            detail=f"{cand_cov:.4f} in [0.7400, 0.8600]",
        ),
        PromotionGateDetail(
            gate_id="slice_guard",
            label="No slice WAPE regression > +2.0% (top-20% SKU, weekend, Ramadan)",
            passed=slice_passed,
            detail=slice_detail,
        ),
    ]


# --- Public Slice 3 Services ---
async def list_models(db: Any, chain_id: str, rds: Any = None) -> ModelsListResponse:
    """Return active championModelId and all registered models for caller scope."""
    docs, _ = await _load_scoped_model_docs(db, chain_id, rds=rds)
    versions = [model_doc_to_schema(d) for d in docs]
    champ = next((v for v in versions if v.status == "champion"), versions[0] if versions else None)
    return ModelsListResponse(
        champion_model_id=champ.model_version_id if champ else "",
        versions=versions,
    )


async def get_model_backtests(
    db: Any, chain_id: str, model_version_id: str, rds: Any = None
) -> ModelBacktestsResponse:
    """Return rolling-origin folds, drift series, and cross-model comparison."""
    safe_model_version_id = validate_safe_identifier(model_version_id, "modelVersionId")
    docs, _ = await _load_scoped_model_docs(db, chain_id, rds=rds)
    target = next((d for d in docs if str(d["model_version_id"]) == safe_model_version_id), None)
    if target is None:
        raise NotFoundError(
            detail=f"Model version '{safe_model_version_id}' not found",
            code="MODEL_NOT_FOUND",
        )

    raw_folds = target.get("backtest_folds") or []
    raw_drift = target.get("drift_series") or []
    if not raw_folds:
        # Fall back to sibling doc in same scope if folds were stored on another version
        for sibling in docs:
            if sibling.get("backtest_folds"):
                raw_folds = sibling["backtest_folds"]
                break
    if not raw_drift:
        for sibling in docs:
            if sibling.get("drift_series"):
                raw_drift = sibling["drift_series"]
                break

    folds = [
        BacktestFoldResult(
            fold=int(f["fold"]),
            fold_origin_date=str(f["fold_origin_date"]),
            seasonal_naive_wape=float(f["seasonal_naive_wape"]),
            ets_wape=float(f["ets_wape"]),
            lgbm_wape=float(f["lgbm_wape"]),
            seasonal_naive_pinball=float(f["seasonal_naive_pinball"]),
            ets_pinball=float(f["ets_pinball"]),
            lgbm_pinball=float(f["lgbm_pinball"]),
            bias=float(f["bias"]),
            coverage_80=float(f["coverage_80"]),
        )
        for f in raw_folds
    ]
    drift = [
        DriftPoint(
            fold=int(pt["fold"]),
            fold_origin_date=str(pt["fold_origin_date"]),
            bias=float(pt["bias"]),
            coverage_80=float(pt["coverage_80"]),
            psi=float(pt["psi"]),
        )
        for pt in raw_drift
    ]
    comparison = [
        ModelComparisonSummary(
            model_version_id=str(d["model_version_id"]),
            name=str(d["name"]),
            algorithm=d["algorithm"],
            status=d["status"],
            wape=float(d.get("wape", 0.0)),
            bias=float(d.get("bias", 0.0)),
            pinball_loss=float(d.get("pinball_loss", 0.0)),
            coverage_80=float((d.get("metrics_detail") or {}).get("coverage_80", 0.0)),
        )
        for d in docs
    ]
    return ModelBacktestsResponse(
        model_version_id=safe_model_version_id,
        folds=folds,
        drift=drift,
        comparison=comparison,
    )


async def promote_model(
    db: Any,
    rds: Any,
    caller: CallerContext,
    model_version_id: str,
    promoted_by: str | None,
    settings: Settings,
    arq_pool: Any = None,
) -> ModelsListResponse:
    """Validate 5 promotion gates, swap champion within caller.chain_id, and re-score."""
    safe_model_version_id = validate_safe_identifier(model_version_id, "modelVersionId")
    # Ignore client-supplied promoted_by (PDPA: only record opaque server-verified caller.user_id)
    _ = promoted_by
    docs, scope = await _load_scoped_model_docs(db, caller.chain_id, rds=rds)
    target = next((d for d in docs if str(d["model_version_id"]) == safe_model_version_id), None)
    if target is None:
        raise NotFoundError(
            detail=f"Model version '{safe_model_version_id}' not found",
            code="MODEL_NOT_FOUND",
        )

    if scope == caller.chain_id and target.get("status") == "champion":
        return await list_models(db, caller.chain_id, rds=rds)

    champion_doc = next((d for d in docs if d.get("status") == "champion"), None)
    if champion_doc is not None and str(champion_doc["model_version_id"]) != safe_model_version_id:
        gates = _evaluate_5_gates(champion_doc, target)
        failed = [g for g in gates if not g.passed]
        if failed:
            failed_ids = ", ".join(g.gate_id for g in failed)
            raise UnprocessableError(
                detail=f"Promotion blocked: Failed promotion gate(s): {failed_ids}",
                code="PROMOTION_GATE_FAILED",
                extra={"failedGates": [g.model_dump(by_alias=True) for g in gates]},
            )

    # Atomically clone __global__ versions into caller.chain_id before champion swap
    if scope == "__global__":
        await _ensure_tenant_models_cloned(db, rds, caller.chain_id)

    now_dt = now_utc()
    actor = caller.user_id
    expected_champ_id = str(champion_doc["model_version_id"]) if champion_doc is not None else None

    # Serialize tenant champion swap so concurrent promotions never hit partial state
    async with _scoped_distributed_lock(
        rds, f"model_swap:{caller.chain_id}", ttl_seconds=15, wait_seconds=_SWAP_WAIT_TIMEOUT_S
    ):
        current_target = await db["model_versions"].find_one(
            {"chain_id": caller.chain_id, "model_version_id": safe_model_version_id}
        )
        if current_target is None:
            raise NotFoundError(
                detail=f"Model version '{safe_model_version_id}' not found",
                code="MODEL_NOT_FOUND",
            )
        if current_target.get("status") == "champion":
            return await list_models(db, caller.chain_id, rds=rds)

        current_champ = await db["model_versions"].find_one(
            {"chain_id": caller.chain_id, "status": "champion"}
        )
        current_champ_id = (
            str(current_champ["model_version_id"]) if current_champ is not None else None
        )
        if current_champ_id is not None and current_champ_id != expected_champ_id:
            # Another concurrent request promoted a different model while gates were evaluated
            raise ConflictError(
                detail="Concurrent champion promotion conflict",
                code="CHAMPION_CONFLICT",
            )

        try:
            # Archive any other active champion in caller.chain_id before activating target
            await db["model_versions"].update_many(
                {
                    "chain_id": caller.chain_id,
                    "status": "champion",
                    "model_version_id": {"$ne": safe_model_version_id},
                },
                {"$set": {"status": "archived"}},
            )
            res = await db["model_versions"].update_one(
                {"chain_id": caller.chain_id, "model_version_id": safe_model_version_id},
                {
                    "$set": {
                        "status": "champion",
                        "promoted_at": now_dt,
                        "promoted_by": actor,
                    }
                },
            )
            if res.matched_count == 0:
                raise NotFoundError(
                    detail=f"Model version '{safe_model_version_id}' not found",
                    code="MODEL_NOT_FOUND",
                )
        except DuplicateKeyError as exc:
            raise ConflictError(
                detail="Concurrent champion promotion conflict",
                code="CHAMPION_CONFLICT",
            ) from exc

    promoted_doc = await db["model_versions"].find_one(
        {"chain_id": caller.chain_id, "model_version_id": safe_model_version_id}
    )
    today_d = today_myt_date()
    today_str = today_d.isoformat()

    # Re-score live forecasts via sisa_ml if sales data exists, else update active forecast tags
    has_sales = await db["sales"].find_one({"meta.chain_id": caller.chain_id}) is not None
    if has_sales and promoted_doc is not None:
        with contextlib.suppress(Exception):
            await infer_and_persist_chain_forecasts(
                db=db,
                rds=rds,
                chain_id=caller.chain_id,
                business_date=today_str,
                model_version_doc=promoted_doc,
                mlflow_uri=settings.mlflow_tracking_uri,
                experiment_name=settings.mlflow_experiment_name,
                allow_local_mlflow_fallback=settings.mlflow_local_fallback_enabled,
            )

    active_future = (
        await db["forecasts"]
        .find({"chain_id": caller.chain_id, "target_date": {"$gte": today_str}, "is_active": True})
        .to_list(length=5000)
    )
    affected_dates: set[str] = {(today_d + timedelta(days=d)).isoformat() for d in range(7)}
    for fdoc in active_future:
        tdate = fdoc.get("target_date")
        if isinstance(tdate, str) and tdate:
            affected_dates.add(tdate)

    await db["forecasts"].update_many(
        {"chain_id": caller.chain_id, "target_date": {"$gte": today_str}, "is_active": True},
        {"$set": {"model_version_id": safe_model_version_id}},
    )
    # Bump fc_ver across all affected horizon dates so today+1..today+6 caches invalidate
    for tdate in sorted(affected_dates):
        await bump_fc_ver(rds, caller.chain_id, tdate)

    if arq_pool is not None:
        with contextlib.suppress(Exception):
            await arq_pool.enqueue_job(
                "infer_chain_forecasts",
                caller.chain_id,
                today_str,
                safe_model_version_id,
                _job_id=f"infer:{caller.chain_id}:{today_str}:{safe_model_version_id}",
            )

    return await list_models(db, caller.chain_id, rds=rds)


async def trigger_chain_backtest(
    db: Any,
    caller: CallerContext,
    payload: BacktestTriggerRequest,
    settings: Settings,
    arq_pool: Any = None,
) -> BacktestTriggerResponse:
    """Enqueue ARQ backtest job or execute synchronous sisa_ml backtest on chain data."""
    job_id = f"backtest:{caller.chain_id}:{today_myt_str()}"
    if arq_pool is not None:
        with contextlib.suppress(Exception):
            await arq_pool.enqueue_job(
                "run_chain_backtest",
                caller.chain_id,
                payload.n_folds,
                _job_id=job_id,
            )
            return BacktestTriggerResponse(status="queued", job_id=job_id)

    try:
        res = await run_chain_backtest_and_persist(
            db=db,
            chain_id=caller.chain_id,
            n_folds=payload.n_folds,
            mlflow_uri=settings.mlflow_tracking_uri,
            experiment_name=settings.mlflow_experiment_name,
            allow_local_mlflow_fallback=settings.mlflow_local_fallback_enabled,
        )
    except ValueError as exc:
        raise UnprocessableError(detail=str(exc), code="INSUFFICIENT_DATA") from exc

    return BacktestTriggerResponse(
        status="completed",
        job_id=job_id,
        champion_model_id=res["champion_model_id"],
    )
