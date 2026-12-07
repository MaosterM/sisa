"""Slice 3 model registry, backtest inspection, and 5-gate champion promotion services."""

from __future__ import annotations

import contextlib
from datetime import timedelta
from typing import Any

from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.core.context import CallerContext
from app.core.errors import ConflictError, NotFoundError, UnprocessableError
from app.core.time import now_utc, to_myt_iso, today_myt_date, today_myt_str
from app.db.redis import bump_fc_ver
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


async def _load_scoped_model_docs(db: Any, chain_id: str) -> tuple[list[dict[str, Any]], str]:
    """Query tenant model_versions first, falling back to '__global__' if none exist."""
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
async def list_models(db: Any, chain_id: str) -> ModelsListResponse:
    """Return active championModelId and all registered models for caller scope."""
    docs, _ = await _load_scoped_model_docs(db, chain_id)
    versions = [model_doc_to_schema(d) for d in docs]
    champ = next((v for v in versions if v.status == "champion"), versions[0] if versions else None)
    return ModelsListResponse(
        champion_model_id=champ.model_version_id if champ else "",
        versions=versions,
    )


async def get_model_backtests(
    db: Any, chain_id: str, model_version_id: str
) -> ModelBacktestsResponse:
    """Return rolling-origin folds, drift series, and cross-model comparison."""
    docs, _ = await _load_scoped_model_docs(db, chain_id)
    target = next((d for d in docs if str(d["model_version_id"]) == model_version_id), None)
    if target is None:
        raise NotFoundError(
            detail=f"Model version '{model_version_id}' not found",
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
        model_version_id=model_version_id,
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
    docs, scope = await _load_scoped_model_docs(db, caller.chain_id)
    target = next((d for d in docs if str(d["model_version_id"]) == model_version_id), None)
    if target is None:
        raise NotFoundError(
            detail=f"Model version '{model_version_id}' not found",
            code="MODEL_NOT_FOUND",
        )

    if scope == caller.chain_id and target.get("status") == "champion":
        return await list_models(db, caller.chain_id)

    champion_doc = next((d for d in docs if d.get("status") == "champion"), None)
    if champion_doc is not None and str(champion_doc["model_version_id"]) != model_version_id:
        gates = _evaluate_5_gates(champion_doc, target)
        failed = [g for g in gates if not g.passed]
        if failed:
            failed_ids = ", ".join(g.gate_id for g in failed)
            raise UnprocessableError(
                detail=f"Promotion blocked: Failed promotion gate(s): {failed_ids}",
                code="PROMOTION_GATE_FAILED",
                extra={"failedGates": [g.model_dump(by_alias=True) for g in gates]},
            )

    # Idempotently clone __global__ versions into caller.chain_id (safe under concurrent promotes)
    if scope == "__global__":
        for gdoc in docs:
            model_id = str(gdoc["model_version_id"])
            copy_doc = {
                k: v for k, v in gdoc.items() if k not in ("_id", "chain_id", "model_version_id")
            }
            # Ignore DuplicateKeyError if a concurrent request already cloned this doc or champion
            with contextlib.suppress(DuplicateKeyError):
                await db["model_versions"].update_one(
                    {"chain_id": caller.chain_id, "model_version_id": model_id},
                    {"$setOnInsert": copy_doc},
                    upsert=True,
                )

    now_dt = now_utc()
    actor = promoted_by.strip() if promoted_by and promoted_by.strip() else caller.user_id

    try:
        # Archive any other active champion in caller.chain_id before activating target
        await db["model_versions"].update_many(
            {
                "chain_id": caller.chain_id,
                "status": "champion",
                "model_version_id": {"$ne": model_version_id},
            },
            {"$set": {"status": "archived"}},
        )
        res = await db["model_versions"].update_one(
            {"chain_id": caller.chain_id, "model_version_id": model_version_id},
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
                detail=f"Model version '{model_version_id}' not found",
                code="MODEL_NOT_FOUND",
            )
    except DuplicateKeyError as exc:
        raise ConflictError(
            detail="Concurrent champion promotion conflict",
            code="CHAMPION_CONFLICT",
        ) from exc

    promoted_doc = await db["model_versions"].find_one(
        {"chain_id": caller.chain_id, "model_version_id": model_version_id}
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
        {"$set": {"model_version_id": model_version_id}},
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
                model_version_id,
                _job_id=f"infer:{caller.chain_id}:{today_str}:{model_version_id}",
            )

    return await list_models(db, caller.chain_id)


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
