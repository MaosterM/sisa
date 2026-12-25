"""Global LightGBM quantile regression (P10/P50/P90) with native categoricals."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np
import polars as pl
from lightgbm import LGBMRegressor

from sisa_features import (
    CATEGORICAL_COLUMNS,
    FEATURE_COLUMNS,
    FEATURE_SCHEMA_VERSION,
    to_lgbm_matrix,
    validate_feature_frame_pandera,
)
from sisa_features.calendar import UTC_TZ
from sisa_ml.contracts import validate_forecast_output

QUANTILE_ALPHAS: tuple[float, float, float] = (0.10, 0.50, 0.90)


# --- Trained Bundle Container ---
@dataclass(frozen=True)
class LGBMQuantileBundle:
    """Serializable bundle of P10/P50/P90 LightGBM regressors and category levels."""

    models: dict[float, Any]
    feature_columns: tuple[str, ...]
    categorical_columns: tuple[str, ...]
    category_levels: dict[str, list[str]]
    feature_schema_version: str
    trained_at: datetime


# --- Training & Inference Functions ---
def train_lgbm_quantile(
    train_df: pl.DataFrame,
    seed: int = 42,
    n_estimators: int = 90,
    learning_rate: float = 0.12,
    num_leaves: int = 31,
    min_child_samples: int = 20,
    max_bin: int = 127,
    n_jobs: int = 4,
) -> LGBMQuantileBundle:
    """Train 3 global LightGBM quantile regressors (0.10, 0.50, 0.90) on sisa_features."""
    if "y" not in train_df.columns:
        raise ValueError("train_df must contain target column 'y'")
    train_df = validate_feature_frame_pandera(train_df, require_target=True)

    # Derive global category levels before filtering so closed-hour categories stay registered
    _, full_categories = to_lgbm_matrix(train_df)

    valid_df = train_df.filter(pl.col("y").is_not_null())
    if "is_open_hour" in valid_df.columns:
        # Train strictly on active operating hours; closed hours are masked to 0 at serving
        open_df = valid_df.filter(pl.col("is_open_hour") == True)  # noqa: E712
        if not open_df.is_empty():
            valid_df = open_df

    if valid_df.is_empty():
        raise ValueError("No non-null training rows available in train_df")

    x_train, _ = to_lgbm_matrix(valid_df, categories_map=full_categories)
    y_train = valid_df["y"].to_numpy().astype(np.float64)

    models: dict[float, Any] = {}
    for alpha in QUANTILE_ALPHAS:
        regressor = LGBMRegressor(
            objective="quantile",
            alpha=alpha,
            n_estimators=n_estimators,
            learning_rate=learning_rate,
            num_leaves=num_leaves,
            min_child_samples=min_child_samples,
            max_bin=max_bin,
            subsample=1.0,
            colsample_bytree=1.0,
            random_state=seed,
            n_jobs=n_jobs,
            verbose=-1,
        )
        regressor.fit(x_train, y_train, categorical_feature=list(CATEGORICAL_COLUMNS))
        models[alpha] = regressor

    return LGBMQuantileBundle(
        models=models,
        feature_columns=FEATURE_COLUMNS,
        categorical_columns=CATEGORICAL_COLUMNS,
        category_levels=full_categories,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        trained_at=datetime.now(UTC_TZ),
    )


def predict_lgbm_quantile(
    bundle: LGBMQuantileBundle,
    feature_df: pl.DataFrame,
    model_name: str = "lgbm_quantile",
) -> pl.DataFrame:
    """Generate non-negative monotonic P10 <= P50 <= P90 forecasts from trained bundle."""
    if feature_df.is_empty():
        empty_df = pl.DataFrame(
            schema=pl.Schema(
                [
                    ("chain_id", pl.String()),
                    ("outlet_id", pl.String()),
                    ("item_id", pl.String()),
                    ("ts", pl.Datetime("us", "UTC")),
                    ("p10", pl.Float64()),
                    ("p50", pl.Float64()),
                    ("p90", pl.Float64()),
                    ("model_name", pl.String()),
                ]
            )
        )
        return validate_forecast_output(empty_df)

    feature_df = validate_feature_frame_pandera(feature_df, require_target=False)

    x_eval, _ = to_lgbm_matrix(feature_df, categories_map=bundle.category_levels)
    raw_p10 = np.asarray(bundle.models[0.10].predict(x_eval), dtype=np.float64)
    raw_p50 = np.asarray(bundle.models[0.50].predict(x_eval), dtype=np.float64)
    raw_p90 = np.asarray(bundle.models[0.90].predict(x_eval), dtype=np.float64)

    if "is_open_hour" in feature_df.columns:
        open_mask = feature_df["is_open_hour"].to_numpy().astype(bool)
        raw_p10 = np.where(open_mask, raw_p10, 0.0)
        raw_p50 = np.where(open_mask, raw_p50, 0.0)
        raw_p90 = np.where(open_mask, raw_p90, 0.0)

    # Enforce non-negative and monotonic P10 <= P50 <= P90 quantile crossing fix
    sorted_q = np.sort(np.maximum(0.0, np.column_stack([raw_p10, raw_p50, raw_p90])), axis=1)

    result = feature_df.select(
        pl.col("chain_id").cast(pl.String),
        pl.col("outlet_id").cast(pl.String),
        pl.col("item_id").cast(pl.String),
        pl.col("ts").cast(pl.Datetime("us", "UTC")),
    ).with_columns(
        pl.Series("p10", sorted_q[:, 0], dtype=pl.Float64),
        pl.Series("p50", sorted_q[:, 1], dtype=pl.Float64),
        pl.Series("p90", sorted_q[:, 2], dtype=pl.Float64),
        pl.lit(model_name, dtype=pl.String).alias("model_name"),
    )
    return validate_forecast_output(result)
