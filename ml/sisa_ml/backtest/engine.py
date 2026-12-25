"""Rolling-origin backtesting, Pinball/WAPE/Bias/Coverage80/PSI metrics, and promotion gates."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

import numpy as np
import polars as pl

from sisa_features import build_training_frame
from sisa_features.calendar import MYT_TZ, UTC_TZ
from sisa_features.lags import compute_first_sale_day_start, normalize_sales_hourly
from sisa_ml.contracts import validate_backtest_eval_frame
from sisa_ml.models.baselines import forecast_ets, forecast_seasonal_naive
from sisa_ml.models.lgbm_quantile import (
    LGBMQuantileBundle,
    predict_lgbm_quantile,
    train_lgbm_quantile,
)
from sisa_ml.observability import compute_feature_drift_psi


# --- Result Dataclasses ---
@dataclass(frozen=True)
class ForecastMetrics:
    """Aggregate accuracy, calibration, and quantile loss metrics."""

    wape: float
    bias: float
    pinball_loss: float
    pinball_p10: float
    pinball_p50: float
    pinball_p90: float
    coverage_80: float
    n_rows: int
    n_active_rows: int


@dataclass(frozen=True)
class BacktestFoldMetrics:
    """Per-fold model comparison matching web/src/types/domain.ts BacktestFoldResult."""

    fold: int
    fold_origin_date: str
    seasonal_naive_wape: float
    ets_wape: float
    lgbm_wape: float
    seasonal_naive_pinball: float
    ets_pinball: float
    lgbm_pinball: float
    bias: float
    coverage_80: float


@dataclass(frozen=True)
class DriftPoint:
    """Per-fold stability telemetry matching web/src/types/domain.ts DriftPoint."""

    fold: int
    fold_origin_date: str
    bias: float
    coverage_80: float
    psi: float


@dataclass(frozen=True)
class SliceMetrics:
    """Slice WAPE comparison between champion and challenger for Gate 5."""

    slice_name: str
    n_rows: int
    champion_wape: float
    challenger_wape: float
    delta_wape: float
    passed: bool
    note: str = ""


@dataclass(frozen=True)
class PromotionGateResult:
    """Individual promotion gate evaluation result."""

    gate_id: str
    label: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class PromotionDecision:
    """Aggregate 5-gate promotion evaluation."""

    eligible: bool
    gates: tuple[PromotionGateResult, ...]
    slice_metrics: tuple[SliceMetrics, ...]
    reason: str


@dataclass(frozen=True)
class ModelBacktestSummary:
    """Aggregate backtest metrics and slice breakdown for one algorithm."""

    algorithm: str
    metrics: ForecastMetrics
    slice_metrics: dict[str, ForecastMetrics]


@dataclass(frozen=True)
class BacktestReport:
    """Complete multi-fold backtest report across SeasonalNaive, AutoETS, and LightGBM."""

    start_date: str
    end_date: str
    n_folds: int
    horizon_hours: int
    folds: tuple[BacktestFoldMetrics, ...]
    drift: tuple[DriftPoint, ...]
    models: dict[str, ModelBacktestSummary]
    promotion_decision: PromotionDecision
    final_lgbm_bundle: LGBMQuantileBundle | None = None
    outlet_metrics: dict[str, ForecastMetrics] = field(default_factory=dict)
    feature_drift_psi: dict[str, float] = field(default_factory=dict)


# --- Core Metric & Drift Computations ---
def _pinball_loss(y: np.ndarray, y_hat: np.ndarray, q: float) -> float:
    """Compute mean quantile pinball loss L_q(y, y_hat)."""
    if len(y) == 0:
        return 0.0
    diff = y - y_hat
    loss = np.maximum(q * diff, (q - 1.0) * diff)
    return float(np.mean(loss))


def compute_forecast_metrics(
    y: np.ndarray,
    p10: np.ndarray,
    p50: np.ndarray,
    p90: np.ndarray,
    is_open_hour: np.ndarray | None = None,
) -> ForecastMetrics:
    """Compute WAPE, Bias, Pinball Loss (p10/p50/p90), and active-hour coverage_80."""
    y_arr = np.asarray(y, dtype=np.float64)
    p10_arr = np.asarray(p10, dtype=np.float64)
    p50_arr = np.asarray(p50, dtype=np.float64)
    p90_arr = np.asarray(p90, dtype=np.float64)

    n_rows = int(len(y_arr))
    if n_rows == 0:
        return ForecastMetrics(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0)

    denom = float(np.sum(y_arr))
    if denom > 0.0:
        wape = float(np.sum(np.abs(y_arr - p50_arr)) / denom)
        bias = float(np.sum(p50_arr - y_arr) / denom)
    else:
        wape = 0.0
        bias = 0.0

    # Evaluate pinball and coverage on active operating hours when mask is provided so
    # deterministic closed-hour zeros do not artificially compress loss or inflate coverage_80.
    if is_open_hour is not None:
        active_mask = np.asarray(is_open_hour, dtype=bool)
        if not np.any(active_mask):
            active_mask = np.ones(n_rows, dtype=bool)
    else:
        active_mask = np.ones(n_rows, dtype=bool)

    y_act = y_arr[active_mask]
    p10_act = p10_arr[active_mask]
    p50_act = p50_arr[active_mask]
    p90_act = p90_arr[active_mask]

    pin_10 = _pinball_loss(y_act, p10_act, 0.10)
    pin_50 = _pinball_loss(y_act, p50_act, 0.50)
    pin_90 = _pinball_loss(y_act, p90_act, 0.90)
    pin_mean = (pin_10 + pin_50 + pin_90) / 3.0

    cov_80 = float(np.mean((y_act >= p10_act) & (y_act <= p90_act)))
    return ForecastMetrics(
        wape=round(wape, 6),
        bias=round(bias, 6),
        pinball_loss=round(pin_mean, 6),
        pinball_p10=round(pin_10, 6),
        pinball_p50=round(pin_50, 6),
        pinball_p90=round(pin_90, 6),
        coverage_80=round(cov_80, 6),
        n_rows=n_rows,
        n_active_rows=int(np.sum(active_mask)),
    )


def compute_psi(
    ref_values: np.ndarray,
    cur_values: np.ndarray,
    n_bins: int = 10,
    eps: float = 1e-6,
) -> float:
    """Compute Population Stability Index (PSI) across quantile bins of reference values."""
    ref = np.asarray(ref_values, dtype=np.float64)
    cur = np.asarray(cur_values, dtype=np.float64)
    if len(ref) == 0 or len(cur) == 0:
        return 0.0

    quantiles = np.linspace(0.0, 1.0, n_bins + 1)
    edges = np.unique(np.quantile(ref, quantiles))
    if len(edges) < 2:
        return 0.0

    edges[0] = -math.inf
    edges[-1] = math.inf
    ref_counts, _ = np.histogram(ref, bins=edges)
    cur_counts, _ = np.histogram(cur, bins=edges)

    ref_probs = np.maximum(eps, ref_counts / max(1, len(ref)))
    cur_probs = np.maximum(eps, cur_counts / max(1, len(cur)))
    psi = float(np.sum((cur_probs - ref_probs) * np.log(cur_probs / ref_probs)))
    return round(max(0.0, psi), 6)


# --- Promotion Gate Evaluation ---
def evaluate_promotion_gates(
    champion_metrics: ForecastMetrics,
    challenger_metrics: ForecastMetrics,
    slice_metrics: tuple[SliceMetrics, ...] = (),
) -> PromotionDecision:
    """Evaluate all 5 quantitative champion promotion gates."""
    pinball_limit = 0.98 * champion_metrics.pinball_loss
    gate_pinball = PromotionGateResult(
        gate_id="pinball",
        label="Pinball Loss <= 0.98 x Champion",
        passed=challenger_metrics.pinball_loss <= pinball_limit,
        detail=f"{challenger_metrics.pinball_loss:.4f} <= {pinball_limit:.4f}",
    )
    gate_wape = PromotionGateResult(
        gate_id="wape",
        label="WAPE <= Champion WAPE",
        passed=challenger_metrics.wape <= champion_metrics.wape,
        detail=f"{challenger_metrics.wape:.4f} <= {champion_metrics.wape:.4f}",
    )
    gate_bias = PromotionGateResult(
        gate_id="bias",
        label="|Bias| <= 3.0% Guardrail",
        passed=abs(challenger_metrics.bias) <= 0.03,
        detail=f"|{challenger_metrics.bias:.4f}| <= 0.0300",
    )
    gate_cov = PromotionGateResult(
        gate_id="coverage_80",
        label="80% Interval Coverage in [74%, 86%]",
        passed=0.74 <= challenger_metrics.coverage_80 <= 0.86,
        detail=f"{challenger_metrics.coverage_80:.4f} in [0.7400, 0.8600]",
    )

    slice_ok = all(s.passed for s in slice_metrics)
    slice_detail = (
        "; ".join(
            f"{s.slice_name}: {'skip' if s.n_rows == 0 else f'delta={s.delta_wape:+.4f}'}"
            for s in slice_metrics
        )
        if slice_metrics
        else "No slices evaluated"
    )
    gate_slice = PromotionGateResult(
        gate_id="slice_guard",
        label="No slice WAPE regression > +2.0% (top-20% SKU, weekend, Ramadan)",
        passed=slice_ok,
        detail=slice_detail,
    )

    gates = (gate_pinball, gate_wape, gate_bias, gate_cov, gate_slice)
    eligible = all(g.passed for g in gates)
    failed = [g.gate_id for g in gates if not g.passed]
    reason = (
        "All 5 promotion gates passed"
        if eligible
        else f"Failed promotion gate(s): {', '.join(failed)}"
    )
    return PromotionDecision(
        eligible=eligible,
        gates=gates,
        slice_metrics=slice_metrics,
        reason=reason,
    )


# --- Rolling-Origin Backtest Execution ---
def _build_eval_ground_truth(
    sales_hourly: pl.DataFrame,
    feature_df: pl.DataFrame,
) -> pl.DataFrame:
    """Attach zero-filled ground-truth y onto horizon evaluation rows."""
    first_sale_df = compute_first_sale_day_start(sales_hourly)
    gt = (
        feature_df.select(
            [
                "chain_id",
                "outlet_id",
                "item_id",
                "ts",
                "is_open_hour",
                "is_weekend",
                "is_ramadan",
            ]
        )
        .join(
            sales_hourly.rename({"units_sold": "y"}),
            on=["chain_id", "outlet_id", "item_id", "ts"],
            how="left",
        )
        .join(first_sale_df, on=["chain_id", "outlet_id", "item_id"], how="left")
        .with_columns(
            pl.when(
                pl.col("first_sale_day_start_utc").is_not_null()
                & (pl.col("ts") >= pl.col("first_sale_day_start_utc"))
            )
            .then(pl.col("y").fill_null(0.0))
            .otherwise(pl.lit(0.0, dtype=pl.Float64))
            .alias("y")
        )
        .drop("first_sale_day_start_utc")
    )
    return validate_backtest_eval_frame(gt, require_models=False)


def _compute_slice_metrics(
    eval_df: pl.DataFrame,
    top_20_items: set[str],
    champ_algo: str,
    chal_algo: str,
) -> tuple[dict[str, ForecastMetrics], dict[str, ForecastMetrics], tuple[SliceMetrics, ...]]:
    """Compute top_20_sku, weekend, and ramadan slice metrics and Gate 5 checks."""
    slice_defs: list[tuple[str, pl.Expr]] = [
        ("top_20_sku", pl.col("item_id").is_in(sorted(top_20_items))),
        ("weekend", pl.col("is_weekend") == 1),
        ("ramadan", pl.col("is_ramadan") == 1),
    ]

    champ_slices: dict[str, ForecastMetrics] = {}
    chal_slices: dict[str, ForecastMetrics] = {}
    gate_slices: list[SliceMetrics] = []

    for slice_name, expr in slice_defs:
        sub = eval_df.filter(expr)
        n_rows = len(sub)
        if n_rows == 0:
            empty_m = ForecastMetrics(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0)
            champ_slices[slice_name] = empty_m
            chal_slices[slice_name] = empty_m
            gate_slices.append(
                SliceMetrics(
                    slice_name=slice_name,
                    n_rows=0,
                    champion_wape=0.0,
                    challenger_wape=0.0,
                    delta_wape=0.0,
                    passed=True,
                    note="No Ramadan hours in evaluation window"
                    if slice_name == "ramadan"
                    else "No rows in slice",
                )
            )
            continue

        y_arr = sub["y"].to_numpy()
        open_arr = sub["is_open_hour"].to_numpy()
        champ_m = compute_forecast_metrics(
            y_arr,
            sub[f"{champ_algo}_p10"].to_numpy(),
            sub[f"{champ_algo}_p50"].to_numpy(),
            sub[f"{champ_algo}_p90"].to_numpy(),
            open_arr,
        )
        chal_m = compute_forecast_metrics(
            y_arr,
            sub[f"{chal_algo}_p10"].to_numpy(),
            sub[f"{chal_algo}_p50"].to_numpy(),
            sub[f"{chal_algo}_p90"].to_numpy(),
            open_arr,
        )
        champ_slices[slice_name] = champ_m
        chal_slices[slice_name] = chal_m
        delta = round(chal_m.wape - champ_m.wape, 6)
        gate_slices.append(
            SliceMetrics(
                slice_name=slice_name,
                n_rows=n_rows,
                champion_wape=champ_m.wape,
                challenger_wape=chal_m.wape,
                delta_wape=delta,
                passed=delta <= 0.02,
            )
        )

    return champ_slices, chal_slices, tuple(gate_slices)


def run_rolling_backtest(
    sales_df: pl.DataFrame,
    outlets_df: pl.DataFrame,
    items_df: pl.DataFrame,
    end_date: date,
    weather_df: pl.DataFrame | None = None,
    n_folds: int = 8,
    stride_days: int = 7,
    horizon_hours: int = 168,
    seed: int = 42,
    ets_model: str = "ANA",
    ets_trailing_days: int = 14,
    lgbm_max_train_days: int = 126,
    lgbm_n_estimators: int = 75,
    run_ets: bool = True,
    train_final_lgbm: bool = True,
) -> BacktestReport:
    """Run rolling-origin weekly backtest across SeasonalNaive, AutoETS, and LightGBM."""
    if n_folds < 1:
        raise ValueError("n_folds must be >= 1")

    sales_hourly = normalize_sales_hourly(sales_df)
    fold_origin_dates = [
        end_date - timedelta(days=stride_days * (n_folds - k + 1) - 1)
        for k in range(1, n_folds + 1)
    ]
    earliest_origin = fold_origin_dates[0]

    # Prebuild weekly training origins strictly before each fold's eval window
    n_train_weeks = max(4, lgbm_max_train_days // 7)
    first_train_origin = earliest_origin - timedelta(days=7 * n_train_weeks)
    min_sales_ts = sales_hourly["ts"].min()
    if isinstance(min_sales_ts, datetime):
        min_sales_date = min_sales_ts.astimezone(MYT_TZ).date() + timedelta(days=28)
        if first_train_origin < min_sales_date:
            first_train_origin = min_sales_date

    cutoff_set: set[datetime] = {
        datetime.combine(d, time(0, 30), tzinfo=MYT_TZ).astimezone(UTC_TZ)
        for d in fold_origin_dates
    }
    cur_origin = first_train_origin
    last_eval_cutoff = datetime.combine(end_date, time(0, 30), tzinfo=MYT_TZ).astimezone(UTC_TZ)
    while cur_origin <= end_date:
        cutoff_dt = datetime.combine(cur_origin, time(0, 30), tzinfo=MYT_TZ).astimezone(UTC_TZ)
        if cutoff_dt <= last_eval_cutoff:
            cutoff_set.add(cutoff_dt)
        cur_origin += timedelta(days=7)

    train_cutoffs = sorted(cutoff_set)
    full_train_pool = build_training_frame(
        sales_df=sales_hourly,
        outlets_df=outlets_df,
        items_df=items_df,
        origin_cutoffs=train_cutoffs,
        horizon_hours=horizon_hours,
        weather_df=weather_df,
    )

    fold_summaries: list[BacktestFoldMetrics] = []
    drift_points: list[DriftPoint] = []
    eval_frames: list[pl.DataFrame] = []
    ref_p50_active: np.ndarray | None = None
    earliest_fold_features: pl.DataFrame | None = None
    latest_fold_features: pl.DataFrame | None = None

    for fold_idx, origin_date in enumerate(fold_origin_dates, start=1):
        fold_cutoff_ts = datetime.combine(origin_date, time(0, 30), tzinfo=MYT_TZ).astimezone(
            UTC_TZ
        )
        eval_start_utc = datetime.combine(origin_date, time(0, 0), tzinfo=MYT_TZ).astimezone(UTC_TZ)
        strict_cutoff = min(fold_cutoff_ts, eval_start_utc)
        baseline_lookback_start = strict_cutoff - timedelta(days=36)

        fold_sales_baselines = sales_hourly.filter(
            (pl.col("ts") >= baseline_lookback_start) & (pl.col("ts") < strict_cutoff)
        )
        sn_fc = forecast_seasonal_naive(
            sales_df=fold_sales_baselines,
            outlets_df=outlets_df,
            items_df=items_df,
            cutoff_ts=fold_cutoff_ts,
            horizon_hours=horizon_hours,
        )

        if run_ets:
            ets_fc = forecast_ets(
                sales_df=fold_sales_baselines,
                outlets_df=outlets_df,
                items_df=items_df,
                cutoff_ts=fold_cutoff_ts,
                horizon_hours=horizon_hours,
                ets_model=ets_model,
                trailing_days=ets_trailing_days,
                precomputed_sn=sn_fc,
            )
        else:
            ets_fc = sn_fc.with_columns(pl.lit("ets", dtype=pl.String).alias("model_name"))

        # Filter training pool strictly to targets < eval_start_utc (zero leakage!)
        fold_train = full_train_pool.filter(
            (pl.col("ts") < eval_start_utc) & (pl.col("cutoff_ts") < eval_start_utc)
        )
        if fold_train.is_empty():
            fold_train = full_train_pool.head(1)

        lgbm_bundle = train_lgbm_quantile(
            train_df=fold_train,
            seed=seed + fold_idx,
            n_estimators=lgbm_n_estimators,
        )
        # Reuse leakage-free eval features precomputed at fold_cutoff_ts
        eval_features = full_train_pool.filter(pl.col("cutoff_ts") == fold_cutoff_ts).drop("y")
        if earliest_fold_features is None:
            earliest_fold_features = eval_features
        latest_fold_features = eval_features
        lgbm_fc = predict_lgbm_quantile(lgbm_bundle, eval_features)

        eval_gt = _build_eval_ground_truth(sales_hourly, eval_features)
        combined = (
            eval_gt.join(
                sn_fc.select(
                    "chain_id",
                    "outlet_id",
                    "item_id",
                    "ts",
                    pl.col("p10").alias("seasonal_naive_p10"),
                    pl.col("p50").alias("seasonal_naive_p50"),
                    pl.col("p90").alias("seasonal_naive_p90"),
                ),
                on=["chain_id", "outlet_id", "item_id", "ts"],
                how="left",
            )
            .join(
                ets_fc.select(
                    "chain_id",
                    "outlet_id",
                    "item_id",
                    "ts",
                    pl.col("p10").alias("ets_p10"),
                    pl.col("p50").alias("ets_p50"),
                    pl.col("p90").alias("ets_p90"),
                ),
                on=["chain_id", "outlet_id", "item_id", "ts"],
                how="left",
            )
            .join(
                lgbm_fc.select(
                    "chain_id",
                    "outlet_id",
                    "item_id",
                    "ts",
                    pl.col("p10").alias("lgbm_quantile_p10"),
                    pl.col("p50").alias("lgbm_quantile_p50"),
                    pl.col("p90").alias("lgbm_quantile_p90"),
                ),
                on=["chain_id", "outlet_id", "item_id", "ts"],
                how="left",
            )
        )
        combined = validate_backtest_eval_frame(combined, require_models=True)
        eval_frames.append(combined)

        y_arr = combined["y"].to_numpy()
        open_arr = combined["is_open_hour"].to_numpy()
        sn_m = compute_forecast_metrics(
            y_arr,
            combined["seasonal_naive_p10"].to_numpy(),
            combined["seasonal_naive_p50"].to_numpy(),
            combined["seasonal_naive_p90"].to_numpy(),
            open_arr,
        )
        ets_m = compute_forecast_metrics(
            y_arr,
            combined["ets_p10"].to_numpy(),
            combined["ets_p50"].to_numpy(),
            combined["ets_p90"].to_numpy(),
            open_arr,
        )
        lgbm_m = compute_forecast_metrics(
            y_arr,
            combined["lgbm_quantile_p10"].to_numpy(),
            combined["lgbm_quantile_p50"].to_numpy(),
            combined["lgbm_quantile_p90"].to_numpy(),
            open_arr,
        )

        active_p50 = combined.filter(pl.col("is_open_hour"))["lgbm_quantile_p50"].to_numpy()
        if ref_p50_active is None:
            ref_p50_active = active_p50
            psi_val = 0.0
        else:
            psi_val = compute_psi(ref_p50_active, active_p50)

        origin_str = origin_date.isoformat()
        fold_summaries.append(
            BacktestFoldMetrics(
                fold=fold_idx,
                fold_origin_date=origin_str,
                seasonal_naive_wape=round(sn_m.wape, 4),
                ets_wape=round(ets_m.wape, 4),
                lgbm_wape=round(lgbm_m.wape, 4),
                seasonal_naive_pinball=round(sn_m.pinball_loss, 4),
                ets_pinball=round(ets_m.pinball_loss, 4),
                lgbm_pinball=round(lgbm_m.pinball_loss, 4),
                bias=round(lgbm_m.bias, 4),
                coverage_80=round(lgbm_m.coverage_80, 4),
            )
        )
        drift_points.append(
            DriftPoint(
                fold=fold_idx,
                fold_origin_date=origin_str,
                bias=round(lgbm_m.bias, 4),
                coverage_80=round(lgbm_m.coverage_80, 4),
                psi=round(psi_val, 4),
            )
        )

    all_eval = validate_backtest_eval_frame(
        pl.concat(eval_frames, how="vertical"), require_models=True
    )
    y_all = all_eval["y"].to_numpy()
    open_all = all_eval["is_open_hour"].to_numpy()

    # Determine top 20% SKUs by revenue/volume over backtest window
    item_volumes = (
        all_eval.group_by("item_id")
        .agg(pl.col("y").sum().alias("vol"))
        .sort("vol", descending=True)
    )
    top_k = max(1, math.ceil(0.20 * len(item_volumes)))
    top_20_items = set(item_volumes.head(top_k)["item_id"].to_list())

    sn_overall = compute_forecast_metrics(
        y_all,
        all_eval["seasonal_naive_p10"].to_numpy(),
        all_eval["seasonal_naive_p50"].to_numpy(),
        all_eval["seasonal_naive_p90"].to_numpy(),
        open_all,
    )
    ets_overall = compute_forecast_metrics(
        y_all,
        all_eval["ets_p10"].to_numpy(),
        all_eval["ets_p50"].to_numpy(),
        all_eval["ets_p90"].to_numpy(),
        open_all,
    )
    lgbm_overall = compute_forecast_metrics(
        y_all,
        all_eval["lgbm_quantile_p10"].to_numpy(),
        all_eval["lgbm_quantile_p50"].to_numpy(),
        all_eval["lgbm_quantile_p90"].to_numpy(),
        open_all,
    )

    sn_slices, lgbm_slices, gate_slices = _compute_slice_metrics(
        all_eval,
        top_20_items=top_20_items,
        champ_algo="seasonal_naive",
        chal_algo="lgbm_quantile",
    )
    _, ets_slices, _ = _compute_slice_metrics(
        all_eval,
        top_20_items=top_20_items,
        champ_algo="seasonal_naive",
        chal_algo="ets",
    )
    promotion_decision = evaluate_promotion_gates(
        champion_metrics=sn_overall,
        challenger_metrics=lgbm_overall,
        slice_metrics=gate_slices,
    )

    final_bundle: LGBMQuantileBundle | None = None
    if train_final_lgbm:
        final_cutoff_utc = datetime.combine(
            end_date + timedelta(days=1), time(0, 30), tzinfo=MYT_TZ
        ).astimezone(UTC_TZ)
        final_train = full_train_pool.filter(pl.col("ts") < final_cutoff_utc)
        if not final_train.is_empty():
            final_bundle = train_lgbm_quantile(
                train_df=final_train,
                seed=seed,
                n_estimators=lgbm_n_estimators,
            )

    models_summary = {
        "seasonal_naive": ModelBacktestSummary("seasonal_naive", sn_overall, sn_slices),
        "ets": ModelBacktestSummary("ets", ets_overall, ets_slices),
        "lgbm_quantile": ModelBacktestSummary("lgbm_quantile", lgbm_overall, lgbm_slices),
    }

    # Compute per-outlet accuracy/bias and feature-level PSI (earliest fold vs latest fold)
    outlet_metrics: dict[str, ForecastMetrics] = {}
    for (outlet_id_raw,), outlet_df in all_eval.group_by(["outlet_id"], maintain_order=True):
        outlet_id = str(outlet_id_raw)
        outlet_metrics[outlet_id] = compute_forecast_metrics(
            outlet_df["y"].to_numpy(),
            outlet_df["lgbm_quantile_p10"].to_numpy(),
            outlet_df["lgbm_quantile_p50"].to_numpy(),
            outlet_df["lgbm_quantile_p90"].to_numpy(),
            outlet_df["is_open_hour"].to_numpy(),
        )

    feature_drift_psi = (
        compute_feature_drift_psi(earliest_fold_features, latest_fold_features)
        if earliest_fold_features is not None and latest_fold_features is not None
        else {}
    )

    return BacktestReport(
        start_date=fold_origin_dates[0].isoformat(),
        end_date=end_date.isoformat(),
        n_folds=n_folds,
        horizon_hours=horizon_hours,
        folds=tuple(fold_summaries),
        drift=tuple(drift_points),
        models=models_summary,
        promotion_decision=promotion_decision,
        final_lgbm_bundle=final_bundle,
        outlet_metrics=outlet_metrics,
        feature_drift_psi=feature_drift_psi,
    )
