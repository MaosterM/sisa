"""OpenTelemetry tracing and Prometheus ML drift/accuracy metrics for Sisa ML."""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, cast

import numpy as np
import polars as pl
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from prometheus_client import REGISTRY, Gauge

# --- Feature Drift Constants ---
DRIFT_FEATURE_COLUMNS: tuple[str, ...] = (
    "lag_168h",
    "roll_mean_7d",
    "roll_mean_28d",
    "temp_c",
    "precip_mm",
)
_AttributeValue = str | bool | int | float


# --- Safe Prometheus Metric Registration ---
def _get_or_create_gauge(
    name: str,
    documentation: str,
    labelnames: tuple[str, ...],
) -> Gauge:
    """Register a Prometheus Gauge idempotently across module reloads."""
    existing = getattr(REGISTRY, "_names_to_collectors", {}).get(name)
    if isinstance(existing, Gauge):
        return existing
    try:
        return Gauge(name, documentation, labelnames)
    except ValueError:
        recovered = getattr(REGISTRY, "_names_to_collectors", {}).get(name)
        if isinstance(recovered, Gauge):
            return recovered
        raise


sisa_forecast_bias_by_outlet = _get_or_create_gauge(
    "sisa_forecast_bias_by_outlet",
    "Signed forecast bias ((sum(p50 - y)) / sum(y)) by outlet and model version",
    ("chain_id", "outlet_id", "model_version_id"),
)
sisa_forecast_wape_by_outlet = _get_or_create_gauge(
    "sisa_forecast_wape_by_outlet",
    "Weighted Absolute Percentage Error (WAPE) by outlet and model version",
    ("chain_id", "outlet_id", "model_version_id"),
)
sisa_feature_drift_psi = _get_or_create_gauge(
    "sisa_feature_drift_psi",
    "Population Stability Index (PSI) for key input demand and weather features",
    ("chain_id", "feature_name", "model_version_id"),
)
sisa_model_drift_psi = _get_or_create_gauge(
    "sisa_model_drift_psi",
    "Population Stability Index (PSI) of P50 predictions across rolling backtest folds",
    ("chain_id", "fold", "model_version_id"),
)


# --- OpenTelemetry ML Tracing Helpers ---
def init_ml_tracer(service_name: str = "sisa-ml") -> trace.Tracer:
    """Return the sisa_ml OTel tracer, initializing an SDK provider if none is active."""
    provider = trace.get_tracer_provider()
    if isinstance(provider, trace.ProxyTracerProvider):
        # Set default SDK provider only when API/worker has not configured one yet
        sdk_provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
        trace.set_tracer_provider(sdk_provider)
    return trace.get_tracer("sisa_ml")


@contextmanager
def start_ml_span(
    name: str,
    attributes: Mapping[str, _AttributeValue] | None = None,
) -> Iterator[trace.Span]:
    """Context manager creating an OTel span under sisa_ml without emitting PII."""
    tracer = init_ml_tracer()
    with tracer.start_as_current_span(name) as span:
        if attributes:
            for key, value in attributes.items():
                span.set_attribute(key, value)
        yield span


# --- Feature Drift PSI Calculation ---
def _compute_numeric_psi(
    ref_values: np.ndarray,
    cur_values: np.ndarray,
    n_bins: int = 10,
    eps: float = 1e-6,
) -> float:
    """Compute Population Stability Index (PSI) over finite 1D numeric arrays."""
    ref = ref_values[np.isfinite(ref_values)]
    cur = cur_values[np.isfinite(cur_values)]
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


def compute_feature_drift_psi(
    reference_df: pl.DataFrame,
    current_df: pl.DataFrame,
    columns: Sequence[str] | None = None,
) -> dict[str, float]:
    """Compute feature-level PSI between reference and current feature DataFrames."""
    target_cols = tuple(columns) if columns is not None else DRIFT_FEATURE_COLUMNS
    results: dict[str, float] = {}

    for col in target_cols:
        if col not in reference_df.columns or col not in current_df.columns:
            results[col] = 0.0
            continue
        ref_arr = reference_df.get_column(col).drop_nulls().cast(pl.Float64).to_numpy()
        cur_arr = current_df.get_column(col).drop_nulls().cast(pl.Float64).to_numpy()
        results[col] = _compute_numeric_psi(ref_arr, cur_arr)

    return results


# --- Metric Recording Helper ---
def record_ml_observability_metrics(
    *,
    chain_id: str,
    model_version_id: str,
    outlet_metrics: Mapping[str, Any] | None = None,
    feature_drift_psi: Mapping[str, float] | None = None,
    drift_points: Sequence[Any] | None = None,
) -> None:
    """Update Prometheus ML bias, WAPE, feature PSI, and model fold PSI gauges."""
    if not chain_id or not model_version_id:
        return

    if outlet_metrics:
        for outlet_id, metrics_obj in outlet_metrics.items():
            if isinstance(metrics_obj, Mapping):
                wape_val = float(metrics_obj.get("wape", 0.0))
                bias_val = float(metrics_obj.get("bias", 0.0))
            else:
                wape_val = float(getattr(metrics_obj, "wape", 0.0))
                bias_val = float(getattr(metrics_obj, "bias", 0.0))
            sisa_forecast_wape_by_outlet.labels(
                chain_id=chain_id,
                outlet_id=str(outlet_id),
                model_version_id=model_version_id,
            ).set(wape_val)
            sisa_forecast_bias_by_outlet.labels(
                chain_id=chain_id,
                outlet_id=str(outlet_id),
                model_version_id=model_version_id,
            ).set(bias_val)

    if feature_drift_psi:
        for feature_name, psi_val in feature_drift_psi.items():
            sisa_feature_drift_psi.labels(
                chain_id=chain_id,
                feature_name=str(feature_name),
                model_version_id=model_version_id,
            ).set(float(psi_val))

    if drift_points:
        for point in drift_points:
            if isinstance(point, Mapping):
                fold_num = point.get("fold", 0)
                psi_raw = point.get("psi", 0.0)
            else:
                fold_num = getattr(point, "fold", 0)
                psi_raw = getattr(point, "psi", 0.0)
            sisa_model_drift_psi.labels(
                chain_id=chain_id,
                fold=str(cast(int, fold_num)),
                model_version_id=model_version_id,
            ).set(float(psi_raw))
