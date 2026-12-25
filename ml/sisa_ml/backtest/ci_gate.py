"""CI backtest WAPE regression gate against the repository champion baseline."""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from sisa_ml.backtest.engine import run_rolling_backtest
from sisa_ml.data.synthetic import generate_synthetic_dataset

# --- Default Baseline Location ---
DEFAULT_BASELINE_PATH = (
    Path(__file__).resolve().parents[2] / "benchmarks" / "champion_baseline.json"
)
DEFAULT_MAX_REGRESSION_PP = 0.02
_EPS = 1e-12


# --- Gate Result Model ---
@dataclass(frozen=True)
class BacktestGateResult:
    """Structured CI backtest gate evaluation outcome."""

    passed: bool
    candidate_wape: float
    baseline_wape: float
    delta_wape: float
    max_regression: float
    reason: str
    model_version_id: str = "lgbm_q_v2.5.0"

    def to_dict(self) -> dict[str, Any]:
        """Serialize gate evaluation into a JSON-compatible dictionary."""
        return asdict(self)


# --- Pure Gate Evaluation ---
def evaluate_wape_regression_gate(
    candidate_wape: float,
    baseline_wape: float,
    max_regression: float = DEFAULT_MAX_REGRESSION_PP,
    *,
    model_version_id: str = "lgbm_q_v2.5.0",
) -> BacktestGateResult:
    """Fail build if candidate WAPE worsens by more than max_regression vs champion baseline."""
    if not math.isfinite(baseline_wape) or baseline_wape < 0.0:
        raise ValueError(f"baseline_wape must be finite and >= 0, got {baseline_wape!r}")
    if not math.isfinite(max_regression) or max_regression < 0.0:
        raise ValueError(f"max_regression must be finite and >= 0, got {max_regression!r}")

    if not math.isfinite(candidate_wape) or candidate_wape < 0.0:
        return BacktestGateResult(
            passed=False,
            candidate_wape=candidate_wape,
            baseline_wape=baseline_wape,
            delta_wape=math.nan,
            max_regression=max_regression,
            reason=f"Invalid candidate_wape={candidate_wape!r} (must be finite and >= 0)",
            model_version_id=model_version_id,
        )

    delta_wape = round(candidate_wape - baseline_wape, 8)
    # Apply 1e-12 epsilon against IEEE-754 subtraction drift at exact boundary
    passed = delta_wape <= (max_regression + _EPS)
    reason = (
        f"PASS: delta_wape={delta_wape:+.6f} <= max_regression={max_regression:.4f}"
        if passed
        else f"FAIL: delta_wape={delta_wape:+.6f} > max_regression={max_regression:.4f}"
    )
    return BacktestGateResult(
        passed=passed,
        candidate_wape=round(candidate_wape, 6),
        baseline_wape=round(baseline_wape, 6),
        delta_wape=delta_wape,
        max_regression=max_regression,
        reason=reason,
        model_version_id=model_version_id,
    )


# --- Baseline Loading & Deterministic Candidate Evaluation ---
def load_champion_baseline(baseline_path: Path = DEFAULT_BASELINE_PATH) -> dict[str, Any]:
    """Read champion_baseline.json from repository benchmarks directory."""
    with baseline_path.open("r", encoding="utf-8") as fh:
        payload = json.load(fh)
    if not isinstance(payload, dict):
        raise ValueError(f"Baseline file {baseline_path} must contain a JSON object")
    return payload


def run_candidate_backtest_wape(baseline_cfg: dict[str, Any]) -> float:
    """Re-run deterministic rolling backtest matching baseline configuration and return WAPE."""
    ds_cfg = baseline_cfg.get("dataset", {})
    bt_cfg = baseline_cfg.get("backtest", {})

    chain_id = str(ds_cfg.get("chain_id", "chn_kopi_kawan"))
    days = int(ds_cfg.get("days", 90))
    seed = int(ds_cfg.get("seed", 42))
    end_date = date.fromisoformat(str(ds_cfg.get("end_date", "2026-11-26")))

    ds = generate_synthetic_dataset(days=days, seed=seed, end_date=end_date)
    sales_df = ds.sales_df.filter(pl.col("chain_id") == chain_id)
    outlets_df = ds.outlets_df.filter(pl.col("chain_id") == chain_id)
    items_df = ds.items_df.filter(pl.col("chain_id") == chain_id)

    report = run_rolling_backtest(
        sales_df=sales_df,
        outlets_df=outlets_df,
        items_df=items_df,
        end_date=end_date,
        weather_df=ds.weather_df,
        n_folds=int(bt_cfg.get("n_folds", 4)),
        stride_days=int(bt_cfg.get("stride_days", 7)),
        horizon_hours=int(bt_cfg.get("horizon_hours", 168)),
        seed=seed,
        ets_model=str(bt_cfg.get("ets_model", "ANA")),
        lgbm_max_train_days=int(bt_cfg.get("lgbm_max_train_days", 42)),
        lgbm_n_estimators=int(bt_cfg.get("lgbm_n_estimators", 50)),
        train_final_lgbm=False,  # Gate only scores fold WAPE; skip extra final fit
    )
    return float(report.models["lgbm_quantile"].metrics.wape)


def run_ci_gate(
    baseline_path: Path = DEFAULT_BASELINE_PATH,
    candidate_wape: float | None = None,
    max_regression: float | None = None,
) -> BacktestGateResult:
    """Load baseline, compute candidate WAPE if omitted, and evaluate regression gate."""
    baseline = load_champion_baseline(baseline_path)
    baseline_wape = float(baseline["champion_wape"])
    resolved_max_reg = (
        float(max_regression)
        if max_regression is not None
        else float(baseline.get("max_wape_regression_pp", DEFAULT_MAX_REGRESSION_PP))
    )
    model_version_id = str(baseline.get("model_version_id", "lgbm_q_v2.5.0"))

    actual_candidate_wape = (
        float(candidate_wape)
        if candidate_wape is not None
        else run_candidate_backtest_wape(baseline)
    )
    return evaluate_wape_regression_gate(
        candidate_wape=actual_candidate_wape,
        baseline_wape=baseline_wape,
        max_regression=resolved_max_reg,
        model_version_id=model_version_id,
    )


# --- CLI Entrypoint ---
def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for CI backtest gate."""
    parser = argparse.ArgumentParser(
        description="Evaluate LightGBM candidate WAPE against repository champion baseline."
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=DEFAULT_BASELINE_PATH,
        help="Path to champion_baseline.json",
    )
    parser.add_argument(
        "--candidate-wape",
        type=float,
        default=None,
        help="Optional candidate WAPE override for regression verification",
    )
    parser.add_argument(
        "--max-regression",
        type=float,
        default=None,
        help="Optional maximum allowed WAPE regression (default from baseline JSON)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run CI backtest gate CLI, print structured JSON, and return exit code 0/1."""
    args = _parse_args(argv)
    result = run_ci_gate(
        baseline_path=args.baseline,
        candidate_wape=args.candidate_wape,
        max_regression=args.max_regression,
    )
    print(json.dumps(result.to_dict(), indent=2))
    return 0 if result.passed else 1


if __name__ == "__main__":
    sys.exit(main())
