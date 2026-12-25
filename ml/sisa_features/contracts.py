"""Pandera DataFrame contracts for sisa_features inputs, outputs, and LightGBM matrices."""

from __future__ import annotations

import numpy as np
import pandas as pd  # type: ignore[import-untyped]
import pandera.engines.polars_engine as pe
import pandera.pandas as pa_pd
import pandera.polars as pa
import polars as pl
from pandera.api.polars.types import PolarsData

from sisa_features.schema import CATEGORICAL_COLUMNS, FEATURE_COLUMNS, LAG_ROLLING_COLS

# --- Shared Polars Check Builders ---
_ANY_TZ_DATETIME = pe.DateTime(time_zone_agnostic=True)


def _non_empty_str() -> pa.Check:
    """Ensure string columns contain at least one character."""
    return pa.Check.str_length(min_value=1)


def _finite_check(
    min_value: float | None = None,
    max_value: float | None = None,
    *,
    allow_null: bool = False,
    error: str | None = None,
) -> pa.Check:
    """Verify floating-point columns contain finite values within optional bounds."""

    def _check(data: PolarsData) -> pl.LazyFrame:
        col_name = data.key or ""
        col = pl.col(col_name)
        expr = col.is_finite()
        if min_value is not None:
            expr = expr & (col >= min_value)
        if max_value is not None:
            expr = expr & (col <= max_value)
        if allow_null:
            expr = col.is_null() | expr
        return data.lazyframe.select(expr)

    return pa.Check(_check, element_wise=False, error=error)


def _pd_finite_nonneg(series: pd.Series, *, max_value: float | None = None) -> bool:
    """Check non-null Pandas values are finite and >= 0 (plus optional upper bound)."""
    vals = pd.to_numeric(series.dropna(), errors="coerce").to_numpy(dtype=np.float64)
    if len(vals) != len(series.dropna()):
        return False
    if len(vals) == 0:
        return True
    ok = bool(np.all(np.isfinite(vals) & (vals >= 0.0)))
    if max_value is not None:
        ok = ok and bool(np.all(vals <= max_value))
    return ok


# --- Input & Normalized Entity Contracts ---
SALES_INPUT_SCHEMA = pa.DataFrameSchema(
    columns={
        "chain_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "outlet_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "item_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "ts": pa.Column(_ANY_TZ_DATETIME, nullable=False),  # type: ignore[arg-type]
        "units_sold": pa.Column(
            pl.Float64,
            coerce=True,  # Coerce Int32/Int64 synthetic & POS counts to Float64
            nullable=False,
            checks=[_finite_check(error="units_sold must be finite")],
        ),
    },
    strict=False,
)

SALES_HOURLY_SCHEMA = pa.DataFrameSchema(
    columns={
        "chain_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "outlet_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "item_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "ts": pa.Column(pl.Datetime("us", "UTC"), nullable=False),
        "units_sold": pa.Column(
            pl.Float64,
            nullable=False,
            checks=[_finite_check(min_value=0.0, error="hourly units_sold must be >= 0")],
        ),
    },
    unique=["chain_id", "outlet_id", "item_id", "ts"],
    strict=False,
)

OUTLETS_INPUT_SCHEMA = pa.DataFrameSchema(
    columns={
        "chain_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "outlet_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "state": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "weekend_pattern": pa.Column(
            pl.String,
            nullable=False,
            checks=[pa.Check.isin(["FRI_SAT", "SAT_SUN"])],
        ),
        "school_group": pa.Column(
            pl.String,
            nullable=False,
            checks=[pa.Check.isin(["A", "B"])],
        ),
        "halal_status": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        # Optional fallback columns populated by normalize_outlets when absent
        "business_day_cutoff_hour": pa.Column(
            pl.Int8,
            coerce=True,
            required=False,
            nullable=False,
            checks=[pa.Check.isin([0, 4])],
        ),
        "open_hour": pa.Column(
            pl.Int8,
            coerce=True,
            required=False,
            nullable=False,
            checks=[pa.Check.in_range(0, 23)],
        ),
        "close_hour": pa.Column(
            pl.Int8,
            coerce=True,
            required=False,
            nullable=False,
            checks=[pa.Check.in_range(0, 23)],
        ),
        "is_24h": pa.Column(pl.Boolean, coerce=True, required=False, nullable=False),
        "lat": pa.Column(
            pl.Float64,
            coerce=True,
            required=False,
            nullable=True,
            checks=[_finite_check(allow_null=True, error="lat must be finite")],
        ),
        "lon": pa.Column(
            pl.Float64,
            coerce=True,
            required=False,
            nullable=True,
            checks=[_finite_check(allow_null=True, error="lon must be finite")],
        ),
        "weather_grid_id": pa.Column(
            pl.String,
            coerce=True,
            required=False,
            nullable=False,
            checks=[_non_empty_str()],
        ),
        "is_active": pa.Column(pl.Boolean, coerce=True, required=False, nullable=False),
    },
    coerce=True,
    strict=False,
)

OUTLET_OPERATING_HOURS_STRUCT_SCHEMA = pa.DataFrameSchema(
    columns={
        "open_hour": pa.Column(
            pl.Int8,
            coerce=True,
            nullable=False,
            checks=[pa.Check.in_range(0, 23)],
        ),
        "close_hour": pa.Column(
            pl.Int8,
            coerce=True,
            nullable=False,
            checks=[pa.Check.in_range(0, 23)],
        ),
        "is_24h": pa.Column(pl.Boolean, coerce=True, nullable=False),
    },
    coerce=True,
    strict=False,
)

OUTLET_LOCATION_STRUCT_SCHEMA = pa.DataFrameSchema(
    columns={
        "lat": pa.Column(
            pl.Float64,
            coerce=True,
            nullable=True,
            checks=[_finite_check(allow_null=True, error="location.lat must be finite")],
        ),
        "lon": pa.Column(
            pl.Float64,
            coerce=True,
            nullable=True,
            checks=[_finite_check(allow_null=True, error="location.lon must be finite")],
        ),
        "weather_grid_id": pa.Column(
            pl.String,
            coerce=True,
            nullable=False,
            checks=[_non_empty_str()],
        ),
    },
    coerce=True,
    strict=False,
)

OUTLETS_NORMALIZED_SCHEMA = pa.DataFrameSchema(
    columns={
        "chain_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "outlet_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "state": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "weekend_pattern": pa.Column(
            pl.String,
            nullable=False,
            checks=[pa.Check.isin(["FRI_SAT", "SAT_SUN"])],
        ),
        "school_group": pa.Column(
            pl.String,
            nullable=False,
            checks=[pa.Check.isin(["A", "B"])],
        ),
        "halal_status": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "business_day_cutoff_hour": pa.Column(
            pl.Int8,
            coerce=True,
            nullable=False,
            checks=[pa.Check.isin([0, 4])],
        ),
        "open_hour": pa.Column(
            pl.Int8,
            coerce=True,
            nullable=False,
            checks=[pa.Check.in_range(0, 23)],
        ),
        "close_hour": pa.Column(
            pl.Int8,
            coerce=True,
            nullable=False,
            checks=[pa.Check.in_range(0, 23)],
        ),
        "is_24h": pa.Column(pl.Boolean, nullable=False),
        "lat": pa.Column(
            pl.Float64,
            nullable=True,
            checks=[_finite_check(allow_null=True, error="lat must be finite")],
        ),
        "lon": pa.Column(
            pl.Float64,
            nullable=True,
            checks=[_finite_check(allow_null=True, error="lon must be finite")],
        ),
        "weather_grid_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
    },
    strict=False,
)

ITEMS_INPUT_SCHEMA = pa.DataFrameSchema(
    columns={
        "chain_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "item_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "category": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "station": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "is_active": pa.Column(pl.Boolean, coerce=True, required=False, nullable=False),
    },
    strict=False,
)

ITEMS_NORMALIZED_SCHEMA = pa.DataFrameSchema(
    columns={
        "chain_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "item_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "category": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "station": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
    },
    strict=False,
)

WEATHER_INPUT_SCHEMA = pa.DataFrameSchema(
    columns={
        "weather_grid_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "ts": pa.Column(_ANY_TZ_DATETIME, nullable=False),  # type: ignore[arg-type]
        "temp_c": pa.Column(
            pl.Float64,
            coerce=True,
            nullable=False,
            checks=[_finite_check(min_value=-10.0, max_value=60.0, error="temp_c out of range")],
        ),
        "precip_mm": pa.Column(
            pl.Float64,
            coerce=True,
            nullable=False,
            checks=[_finite_check(min_value=0.0, error="precip_mm must be >= 0")],
        ),
    },
    strict=False,
)


# --- Feature Frame & LightGBM Matrix Contracts ---
def _build_feature_frame_schema(*, require_target: bool) -> pa.DataFrameSchema:
    """Construct Pandera Polars schema covering all 52 features and meta columns."""
    columns: dict[str, pa.Column] = {
        # Categorical string identifiers
        "chain_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "outlet_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "item_id": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "category": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "station": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "state": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "halal_status": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        "holiday_type": pa.Column(pl.String, nullable=False, checks=[_non_empty_str()]),
        # Calendar & horizon features
        "hour_of_day": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.in_range(0, 23)]),
        "hour_sin": pa.Column(pl.Float64, nullable=False, checks=[_finite_check(-1.0001, 1.0001)]),
        "hour_cos": pa.Column(pl.Float64, nullable=False, checks=[_finite_check(-1.0001, 1.0001)]),
        "day_of_week": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.in_range(0, 6)]),
        "dow_sin": pa.Column(pl.Float64, nullable=False, checks=[_finite_check(-1.0001, 1.0001)]),
        "dow_cos": pa.Column(pl.Float64, nullable=False, checks=[_finite_check(-1.0001, 1.0001)]),
        "is_weekend": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_payday_window": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "horizon_hours": pa.Column(
            pl.Int16, nullable=False, checks=[pa.Check.greater_than_or_equal_to(1)]
        ),
        "horizon_day": pa.Column(
            pl.Int8, nullable=False, checks=[pa.Check.greater_than_or_equal_to(1)]
        ),
        # Lag & origin rolling stats
        "lag_1h": pa.Column(
            pl.Float64, nullable=True, checks=[_finite_check(0.0, allow_null=True)]
        ),
        "lag_24h": pa.Column(
            pl.Float64, nullable=True, checks=[_finite_check(0.0, allow_null=True)]
        ),
        "lag_168h": pa.Column(
            pl.Float64, nullable=True, checks=[_finite_check(0.0, allow_null=True)]
        ),
        "lag_336h": pa.Column(
            pl.Float64, nullable=True, checks=[_finite_check(0.0, allow_null=True)]
        ),
        "lag_504h": pa.Column(
            pl.Float64, nullable=True, checks=[_finite_check(0.0, allow_null=True)]
        ),
        "same_hour_roll_mean_4w": pa.Column(
            pl.Float64, nullable=True, checks=[_finite_check(0.0, allow_null=True)]
        ),
        "same_hour_roll_std_4w": pa.Column(
            pl.Float64, nullable=True, checks=[_finite_check(0.0, allow_null=True)]
        ),
        "roll_mean_7d": pa.Column(
            pl.Float64, nullable=True, checks=[_finite_check(0.0, allow_null=True)]
        ),
        "roll_std_7d": pa.Column(
            pl.Float64, nullable=True, checks=[_finite_check(0.0, allow_null=True)]
        ),
        "roll_mean_28d": pa.Column(
            pl.Float64, nullable=True, checks=[_finite_check(0.0, allow_null=True)]
        ),
        "zero_sales_rate_28d": pa.Column(
            pl.Float64,
            nullable=True,
            checks=[_finite_check(0.0, 1.0, allow_null=True)],
        ),
        # Malaysian holidays & school holidays
        "is_national_holiday": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_state_holiday": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_holiday_eve": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_post_holiday": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_long_weekend": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_school_holiday": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "school_holiday_day_num": pa.Column(
            pl.Int16, nullable=False, checks=[pa.Check.greater_than_or_equal_to(0)]
        ),
        "is_school_holiday_weekend": pa.Column(
            pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]
        ),
        # Ramadan & Maghrib solar alignment
        "is_ramadan": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "ramadan_day_index": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.in_range(0, 30)]),
        "is_first_week_ramadan": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_last_10_nights": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "minutes_to_maghrib_myt": pa.Column(
            pl.Float64, nullable=False, checks=[_finite_check(error="maghrib mins must be finite")]
        ),
        "is_sahur_window": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_ramadan_daytime_fast": pa.Column(
            pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]
        ),
        "is_pre_buka_tapau_surge": pa.Column(
            pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]
        ),
        "is_buka_puasa_peak": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_moreh_supper": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        # Weather features
        "temp_c": pa.Column(pl.Float64, nullable=False, checks=[_finite_check(-10.0, 60.0)]),
        "precip_mm": pa.Column(pl.Float64, nullable=False, checks=[_finite_check(0.0)]),
        "is_rain": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "is_heavy_rain": pa.Column(pl.Int8, nullable=False, checks=[pa.Check.isin([0, 1])]),
        "precip_roll_3h_mm": pa.Column(pl.Float64, nullable=False, checks=[_finite_check(0.0)]),
        # Metadata columns
        "ts": pa.Column(pl.Datetime("us", "UTC"), nullable=False),
        "business_date": pa.Column(pl.Date, nullable=False),
        "is_open_hour": pa.Column(pl.Boolean, nullable=False),
        "cutoff_ts": pa.Column(pl.Datetime("us", "UTC"), nullable=False),
    }
    if require_target:
        columns["y"] = pa.Column(
            pl.Float64,
            nullable=True,
            checks=[_finite_check(0.0, allow_null=True, error="target y must be finite and >= 0")],
        )
    return pa.DataFrameSchema(columns=columns, strict=False)


FEATURE_FRAME_SCHEMA = _build_feature_frame_schema(require_target=False)
TRAINING_FRAME_SCHEMA = _build_feature_frame_schema(require_target=True)


def _build_lgbm_matrix_schema() -> pa_pd.DataFrameSchema:
    """Construct strict Pandas Pandera schema matching exact 52 LightGBM input columns."""
    cat_set = set(CATEGORICAL_COLUMNS)
    lag_set = set(LAG_ROLLING_COLS)
    columns: dict[str, pa_pd.Column] = {}

    for col in FEATURE_COLUMNS:
        if col in cat_set:
            # Unseen serving categories map to NaN inside pd.Categorical(categories=levels)
            columns[col] = pa_pd.Column("category", nullable=True)
        elif col in lag_set:
            max_val = 1.0 if col == "zero_sales_rate_28d" else None
            columns[col] = pa_pd.Column(
                float,
                nullable=True,
                checks=[
                    pa_pd.Check(
                        lambda s, mv=max_val: _pd_finite_nonneg(s, max_value=mv),
                        error=f"{col} must be finite and >= 0",
                    )
                ],
            )
        else:
            columns[col] = pa_pd.Column(nullable=False)

    return pa_pd.DataFrameSchema(columns=columns, strict=True, ordered=True)


LGBM_MATRIX_SCHEMA = _build_lgbm_matrix_schema()


# --- Public Boundary Validator Functions ---
def validate_sales_input(df: pl.DataFrame) -> pl.DataFrame:
    """Validate raw sales input (flat or nested MongoDB meta struct; allows 0-row frames)."""
    working = df
    if "meta" in working.columns and "chain_id" not in working.columns:
        if not isinstance(working["meta"].dtype, pl.Struct):
            raise pa.errors.SchemaError(
                schema=SALES_INPUT_SCHEMA,
                data=working,
                message=(
                    "Column 'meta' must be a Polars Struct containing chain_id/outlet_id/item_id"
                ),
            )
        working = working.unnest("meta")
    return SALES_INPUT_SCHEMA.validate(working)


def validate_sales_hourly(df: pl.DataFrame) -> pl.DataFrame:
    """Validate post-normalization hourly UTC sales (non-negative clamped sums & unique keys)."""
    return SALES_HOURLY_SCHEMA.validate(df)


def validate_outlets_input(df: pl.DataFrame) -> pl.DataFrame:
    """Validate outlet metadata (nested operating_hours/location structs or flat columns)."""
    validated = OUTLETS_INPUT_SCHEMA.validate(df)

    if "operating_hours" in validated.columns:
        if not isinstance(validated["operating_hours"].dtype, pl.Struct):
            raise pa.errors.SchemaError(
                schema=OUTLETS_INPUT_SCHEMA,
                data=validated,
                message="Column 'operating_hours' must be a Polars Struct",
            )
        OUTLET_OPERATING_HOURS_STRUCT_SCHEMA.validate(
            validated.select("operating_hours").unnest("operating_hours")
        )

    if "location" in validated.columns:
        if not isinstance(validated["location"].dtype, pl.Struct):
            raise pa.errors.SchemaError(
                schema=OUTLETS_INPUT_SCHEMA,
                data=validated,
                message="Column 'location' must be a Polars Struct",
            )
        OUTLET_LOCATION_STRUCT_SCHEMA.validate(validated.select("location").unnest("location"))

    return validated


def validate_outlets_normalized(df: pl.DataFrame) -> pl.DataFrame:
    """Validate flattened outlet metadata produced by normalize_outlets()."""
    return OUTLETS_NORMALIZED_SCHEMA.validate(df)


def validate_items_input(df: pl.DataFrame) -> pl.DataFrame:
    """Validate raw item metadata input frame."""
    return ITEMS_INPUT_SCHEMA.validate(df)


def validate_items_normalized(df: pl.DataFrame) -> pl.DataFrame:
    """Validate active normalized item metadata produced by normalize_items()."""
    return ITEMS_NORMALIZED_SCHEMA.validate(df)


def validate_weather_input(df: pl.DataFrame) -> pl.DataFrame:
    """Validate weather grid input frame before diurnal/precipitation feature join."""
    return WEATHER_INPUT_SCHEMA.validate(df)


def validate_feature_frame_pandera(df: pl.DataFrame, require_target: bool = False) -> pl.DataFrame:
    """Validate engineered 52-feature Polars DataFrame (plus optional target column y)."""
    schema = TRAINING_FRAME_SCHEMA if require_target else FEATURE_FRAME_SCHEMA
    return schema.validate(df)


def validate_lgbm_matrix(df: pd.DataFrame) -> pd.DataFrame:
    """Validate LightGBM Pandas design matrix (exact 52 columns & CategoricalDtype)."""
    return LGBM_MATRIX_SCHEMA.validate(df)
