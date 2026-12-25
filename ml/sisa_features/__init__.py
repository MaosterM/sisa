"""Shared leakage-free Polars feature pipeline for Sisa training and serving."""

from sisa_features.contracts import (
    validate_feature_frame_pandera,
    validate_items_input,
    validate_items_normalized,
    validate_lgbm_matrix,
    validate_outlets_input,
    validate_outlets_normalized,
    validate_sales_hourly,
    validate_sales_input,
    validate_weather_input,
)
from sisa_features.pipeline import build_feature_frame, build_training_frame, to_lgbm_matrix
from sisa_features.schema import (
    CATEGORICAL_COLUMNS,
    FEATURE_COLUMNS,
    FEATURE_SCHEMA_VERSION,
)

# --- Package Metadata & Public Exports ---
__version__ = "0.1.0"

__all__ = [
    "__version__",
    "FEATURE_SCHEMA_VERSION",
    "FEATURE_COLUMNS",
    "CATEGORICAL_COLUMNS",
    "build_feature_frame",
    "build_training_frame",
    "to_lgbm_matrix",
    "validate_sales_input",
    "validate_sales_hourly",
    "validate_outlets_input",
    "validate_outlets_normalized",
    "validate_items_input",
    "validate_items_normalized",
    "validate_weather_input",
    "validate_feature_frame_pandera",
    "validate_lgbm_matrix",
]
