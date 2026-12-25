"""Pandera DataFrame contracts for sisa_ml forecasts and backtest evaluation frames."""

from __future__ import annotations

import pandera.polars as pa
import polars as pl
from pandera.api.polars.types import PolarsData

# --- Shared Check Builders ---
_MODEL_NAMES = ["seasonal_naive", "ets", "lgbm_quantile"]


def _non_empty_str() -> pa.Check:
    """Ensure identifier strings are non-empty."""
    return pa.Check.str_length(min_value=1)


def _finite_nonneg_check(error: str) -> pa.Check:
    """Verify column values are finite and >= 0.0."""

    def _check(data: PolarsData) -> pl.LazyFrame:
        col_name = data.key or ""
        col = pl.col(col_name)
        return data.lazyframe.select(col.is_finite() & (col >= 0.0))

    return pa.Check(_check, element_wise=False, error=error)


def _monotonic_triplet_check(p10_col: str, p50_col: str, p90_col: str) -> pa.Check:
    """Verify p10 <= p50 <= p90 across every row when columns are present."""

    def _check(data: PolarsData) -> pl.LazyFrame:
        cols = set(data.lazyframe.collect_schema().names())
        if not {p10_col, p50_col, p90_col}.issubset(cols):
            return data.lazyframe.select(pl.lit(True))
        return data.lazyframe.select(
            (pl.col(p10_col) <= pl.col(p50_col)) & (pl.col(p50_col) <= pl.col(p90_col))
        )

    return pa.Check(
        _check,
        element_wise=False,
        error=f"Monotonicity violated for ({p10_col}, {p50_col}, {p90_col})",
    )


# --- Forecast Output Contract ---
FORECAST_OUTPUT_SCHEMA = pa.DataFrameSchema(
    columns={
        "chain_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "outlet_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "item_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "ts": pa.Column(pl.Datetime("us", "UTC"), nullable=False),
        "p10": pa.Column(
            pl.Float64,
            nullable=False,
            checks=[_finite_nonneg_check("p10 must be finite and >= 0")],
        ),
        "p50": pa.Column(
            pl.Float64,
            nullable=False,
            checks=[_finite_nonneg_check("p50 must be finite and >= 0")],
        ),
        "p90": pa.Column(
            pl.Float64,
            nullable=False,
            checks=[_finite_nonneg_check("p90 must be finite and >= 0")],
        ),
        "model_name": pa.Column(
            pl.String,
            nullable=False,
            checks=[pa.Check.isin(_MODEL_NAMES)],
        ),
    },
    checks=[_monotonic_triplet_check("p10", "p50", "p90")],
    strict=False,
)


# --- Backtest Evaluation Contract ---
def _build_backtest_eval_schema(*, require_models: bool) -> pa.DataFrameSchema:
    """Build Pandera schema for backtest ground truth and combined model evaluation frames."""
    columns: dict[str, pa.Column] = {
        "chain_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "outlet_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "item_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "ts": pa.Column(pl.Datetime("us", "UTC"), nullable=False),
        "is_open_hour": pa.Column(pl.Boolean, nullable=False),
        "is_weekend": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_ramadan": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "y": pa.Column(
            pl.Float64,
            nullable=False,
            checks=[_finite_nonneg_check("ground truth y must be finite and >= 0")],
        ),
    }

    checks: list[pa.Check] = []
    for algo in _MODEL_NAMES:
        for q in ("p10", "p50", "p90"):
            col_name = f"{algo}_{q}"
            columns[col_name] = pa.Column(
                pl.Float64,
                required=require_models,
                nullable=False,
                checks=[_finite_nonneg_check(f"{col_name} must be finite and >= 0")],
            )
        checks.append(_monotonic_triplet_check(f"{algo}_p10", f"{algo}_p50", f"{algo}_p90"))

    return pa.DataFrameSchema(columns=columns, checks=checks, strict=False)


BACKTEST_GROUND_TRUTH_SCHEMA = _build_backtest_eval_schema(require_models=False)
BACKTEST_EVAL_SCHEMA = _build_backtest_eval_schema(require_models=True)


# --- Public Validator Functions ---
def validate_forecast_output(df: pl.DataFrame) -> pl.DataFrame:
    """Validate quantile forecast output (non-negative, finite, monotonic P10 <= P50 <= P90)."""
    return FORECAST_OUTPUT_SCHEMA.validate(df)


def validate_backtest_eval_frame(df: pl.DataFrame, require_models: bool = False) -> pl.DataFrame:
    """Validate backtest evaluation ground truth and optional model quantile columns."""
    schema = BACKTEST_EVAL_SCHEMA if require_models else BACKTEST_GROUND_TRUTH_SCHEMA
    return schema.validate(df)
