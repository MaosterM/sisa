"""Pandera DataFrame boundary tests for api/app/services/ml_pipeline.py."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pandera.errors as pa_err
import polars as pl
import pytest

from app.core.time import MYT_TZ, UTC_TZ
from app.services import ml_pipeline


# --- MongoDB -> Polars Boundary Tests ---
def test_mongo_converters_pass_valid_and_empty_inputs() -> None:
    """Verify outlet, item, and sales converters accept valid docs and empty lists."""
    assert len(ml_pipeline._mongo_outlets_to_polars([])) == 0
    assert len(ml_pipeline._mongo_items_to_polars([])) == 0
    assert len(ml_pipeline._mongo_sales_to_polars([])) == 0

    outlets_df = ml_pipeline._mongo_outlets_to_polars(
        [
            {
                "chain_id": "chn_test",
                "outlet_id": "out_01",
                "state": "WPKL",
                "weekend_pattern": "SAT_SUN",
                "school_group": "B",
                "halal_status": "halal_certified",
                "business_day_cutoff_hour": 0,
                "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
                "location": {"lat": 3.13, "lon": 101.67, "weather_grid_id": "my_kl_03"},
                "is_active": True,
            }
        ]
    )
    items_df = ml_pipeline._mongo_items_to_polars(
        [
            {
                "chain_id": "chn_test",
                "item_id": "itm_01",
                "category": "pastry",
                "station": "Pastry Counter",
                "is_active": True,
            }
        ]
    )
    sales_df = ml_pipeline._mongo_sales_to_polars(
        [
            {
                "meta": {"chain_id": "chn_test", "outlet_id": "out_01", "item_id": "itm_01"},
                "ts": datetime(2026, 11, 20, 8, 0, tzinfo=MYT_TZ),
                "units_sold": 5,
            },
            {
                "meta": {"chain_id": "chn_test", "outlet_id": "out_01", "item_id": "itm_01"},
                "ts": datetime(2026, 11, 20, 8, 15, tzinfo=MYT_TZ),
                "units_sold": -1,
            },
        ]
    )
    assert len(outlets_df) == 1
    assert len(items_df) == 1
    assert len(sales_df) == 2


def test_mongo_converters_reject_corrupt_documents() -> None:
    """Verify corrupt MongoDB outlet, item, and sales docs raise Pandera SchemaError."""
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        ml_pipeline._mongo_outlets_to_polars(
            [
                {
                    "chain_id": "chn_test",
                    "outlet_id": "out_01",
                    "weekend_pattern": "INVALID_WEEKEND",
                }
            ]
        )

    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        ml_pipeline._mongo_outlets_to_polars(
            [
                {
                    "chain_id": "chn_test",
                    "outlet_id": "out_01",
                    "operating_hours": {"open_hour": 25, "close_hour": 22, "is_24h": False},
                }
            ]
        )

    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        ml_pipeline._mongo_items_to_polars(
            [
                {
                    "chain_id": "chn_test",
                    "item_id": "",
                    "category": "pastry",
                    "station": "Pastry Counter",
                }
            ]
        )

    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        ml_pipeline._mongo_sales_to_polars(
            [
                {
                    "meta": {"chain_id": "", "outlet_id": "out_01", "item_id": "itm_01"},
                    "ts": datetime(2026, 11, 20, 8, 0, tzinfo=UTC_TZ),
                    "units_sold": 3,
                }
            ]
        )

    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        ml_pipeline._mongo_sales_to_polars(
            [
                {
                    "meta": {"chain_id": "chn_test", "outlet_id": "out_01", "item_id": "itm_01"},
                    "ts": datetime(2026, 11, 20, 8, 0, tzinfo=UTC_TZ),
                    "units_sold": float("nan"),
                }
            ]
        )


# --- _run_sync_inference Input & Output Boundary Tests ---
def test_run_sync_inference_validates_inputs_and_output_quantiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify _run_sync_inference succeeds on valid inputs and rejects corrupt model outputs."""
    outlets_df = ml_pipeline._mongo_outlets_to_polars(
        [
            {
                "chain_id": "chn_test",
                "outlet_id": "out_01",
                "state": "WPKL",
                "weekend_pattern": "SAT_SUN",
                "school_group": "B",
                "halal_status": "halal_certified",
                "business_day_cutoff_hour": 0,
                "operating_hours": {"open_hour": 6, "close_hour": 22, "is_24h": False},
                "location": {"lat": 3.13, "lon": 101.67, "weather_grid_id": "my_kl_03"},
                "is_active": True,
            }
        ]
    )
    items_df = ml_pipeline._mongo_items_to_polars(
        [
            {
                "chain_id": "chn_test",
                "item_id": "itm_01",
                "category": "pastry",
                "station": "Pastry Counter",
                "is_active": True,
            }
        ]
    )
    cutoff_utc = datetime(2026, 11, 20, 0, 0, tzinfo=MYT_TZ).astimezone(UTC_TZ)
    sales_docs: list[dict[str, Any]] = [
        {
            "meta": {"chain_id": "chn_test", "outlet_id": "out_01", "item_id": "itm_01"},
            "ts": cutoff_utc - timedelta(hours=h),
            "units_sold": 8,
        }
        for h in range(1, 240)
    ]
    sales_df = ml_pipeline._mongo_sales_to_polars(sales_docs)

    joined, mvid = ml_pipeline._run_sync_inference(
        sales_df=sales_df,
        outlets_df=outlets_df,
        items_df=items_df,
        cutoff_utc=cutoff_utc,
        model_doc={"algorithm": "seasonal_naive", "model_version_id": "seasonal_naive_v1.0.0"},
        mlflow_uri="http://127.0.0.1:5000",
        experiment_name="sisa-test",
        allow_local_fallback=True,
    )
    assert mvid == "seasonal_naive_v1.0.0"
    assert len(joined) == 168
    assert (joined["p10"] <= joined["p50"]).all()
    assert (joined["p50"] <= joined["p90"]).all()

    # Corrupt model output violating monotonicity must be rejected by _run_sync_inference
    def _corrupt_forecast(*_args: Any, **_kwargs: Any) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "chain_id": ["chn_test"],
                "outlet_id": ["out_01"],
                "item_id": ["itm_01"],
                "ts": [cutoff_utc + timedelta(hours=8)],
                "p10": [20.0],
                "p50": [10.0],
                "p90": [15.0],
                "model_name": ["seasonal_naive"],
            }
        ).with_columns(pl.col("ts").cast(pl.Datetime("us", "UTC")))

    monkeypatch.setattr(ml_pipeline, "forecast_seasonal_naive", _corrupt_forecast)
    with pytest.raises((pa_err.SchemaError, pa_err.SchemaErrors)):
        ml_pipeline._run_sync_inference(
            sales_df=sales_df,
            outlets_df=outlets_df,
            items_df=items_df,
            cutoff_utc=cutoff_utc,
            model_doc={
                "algorithm": "seasonal_naive",
                "model_version_id": "seasonal_naive_v1.0.0",
            },
            mlflow_uri="http://127.0.0.1:5000",
            experiment_name="sisa-test",
            allow_local_fallback=True,
        )
