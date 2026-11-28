"""Newsvendor Cu / (Cu + Co) economics, quantile interpolation, and freshness-wave prep planning."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


# --- Data Models & Protocols ---
@dataclass(frozen=True)
class NewsvendorMetrics:
    """Computed underage/overage marginal economics and optimal critical ratio."""

    cu: float
    co: float
    critical_ratio: float
    has_negative_margin: bool


@runtime_checkable
class QuantilePointLike(Protocol):
    """Structural protocol for objects exposing P10, P50, and P90 forecast quantiles."""

    @property
    def p10(self) -> float: ...

    @property
    def p50(self) -> float: ...

    @property
    def p90(self) -> float: ...


QuantileInput = QuantilePointLike | Mapping[str, float] | tuple[float, float, float]


# --- Rounding & Quantile Interpolation Helpers ---
def _round_half_up(value: float) -> int:
    """Round non-negative numbers using JS Math.round half-up semantics."""
    return int(math.floor(value + 0.5))


def _round_to_batch(raw_qty: float, batch_size: int) -> int:
    """Round a continuous target quantity to kitchen batch multiples."""
    if not math.isfinite(raw_qty) or raw_qty <= 0.0:
        return 0
    if batch_size <= 1:
        return max(0, _round_half_up(raw_qty))
    if raw_qty <= 0.5:
        return 0
    return max(batch_size, _round_half_up(raw_qty / batch_size) * batch_size)


def _interpolate_raw(p10: float, p50: float, p90: float, critical_ratio: float) -> float:
    """Compute continuous Q* from piecewise-linear (0, P10, P50, P90) + upper tail slope."""
    if (
        not math.isfinite(p10)
        or not math.isfinite(p50)
        or not math.isfinite(p90)
        or not math.isfinite(critical_ratio)
    ):
        return 0.0

    cr = min(1.0, max(0.0, critical_ratio))
    q10 = max(0.0, p10)
    q50 = max(q10, p50)
    q90 = max(q50, p90)

    if cr <= 0.0:
        return 0.0
    if cr < 0.10:
        return (cr / 0.10) * q10
    if cr <= 0.50:
        return q10 + ((cr - 0.10) / 0.40) * (q50 - q10)
    if cr <= 0.90:
        return q50 + ((cr - 0.50) / 0.40) * (q90 - q50)
    return q90 + ((cr - 0.90) / 0.40) * (q90 - q50)


def _extract_quantiles(point: QuantileInput) -> tuple[float, float, float]:
    """Normalize tuple, dict/mapping, or attribute-bearing quantile points to (p10, p50, p90)."""
    if isinstance(point, tuple):
        return (float(point[0]), float(point[1]), float(point[2]))
    if isinstance(point, Mapping):
        return (float(point["p10"]), float(point["p50"]), float(point["p90"]))
    return (float(point.p10), float(point.p50), float(point.p90))


# --- Public Newsvendor Decision Functions ---
def compute_newsvendor_metrics(
    selling_price_myr: float,
    unit_cost_myr: float,
    disposal_cost_myr: float = 0.0,
    salvage_value_myr: float = 0.0,
) -> NewsvendorMetrics:
    """Compute Cu, Co, and clamped critical ratio CR = Cu / (Cu + Co)."""
    safe_disposal = disposal_cost_myr if math.isfinite(disposal_cost_myr) else 0.0
    safe_salvage = salvage_value_myr if math.isfinite(salvage_value_myr) else 0.0

    # Guard non-finite selling/unit inputs or negative selling price without propagating NaN/Inf
    if (
        not math.isfinite(selling_price_myr)
        or not math.isfinite(unit_cost_myr)
        or selling_price_myr < 0.0
    ):
        safe_co = (
            max(0.01, unit_cost_myr + safe_disposal - safe_salvage)
            if math.isfinite(unit_cost_myr)
            else 0.01
        )
        raw_cu = (
            min(0.0, selling_price_myr - unit_cost_myr)
            if (math.isfinite(selling_price_myr) and math.isfinite(unit_cost_myr))
            else 0.0
        )
        return NewsvendorMetrics(
            cu=round(raw_cu, 2),
            co=round(safe_co, 2),
            critical_ratio=0.5,
            has_negative_margin=True,
        )

    raw_cu = selling_price_myr - unit_cost_myr
    raw_co = unit_cost_myr + safe_disposal - safe_salvage
    safe_co = max(0.01, raw_co)  # Floor Co at RM 0.01 to avoid divide-by-zero
    has_negative_margin = raw_cu <= 0.0

    if has_negative_margin:
        return NewsvendorMetrics(
            cu=round(raw_cu, 2),
            co=round(safe_co, 2),
            critical_ratio=0.5,  # Guard negative-margin SKUs at P50
            has_negative_margin=True,
        )

    unbounded_cr = raw_cu / (raw_cu + safe_co)
    clamped_cr = min(0.99, max(0.01, unbounded_cr))

    return NewsvendorMetrics(
        cu=round(raw_cu, 2),
        co=round(safe_co, 2),
        critical_ratio=round(clamped_cr, 4),
        has_negative_margin=False,
    )


def interpolate_newsvendor_qty(
    p10: float,
    p50: float,
    p90: float,
    critical_ratio: float,
    batch_size: int = 1,
) -> int:
    """Interpolate Q* at critical_ratio over (P10, P50, P90) and round to batch_size."""
    if (
        not math.isfinite(p10)
        or not math.isfinite(p50)
        or not math.isfinite(p90)
        or not math.isfinite(critical_ratio)
    ):
        return 0

    safe_batch_size = int(batch_size) if math.isfinite(float(batch_size)) else 1
    raw_q = _interpolate_raw(p10, p50, p90, critical_ratio)
    return _round_to_batch(raw_q, safe_batch_size)


def compute_freshness_wave_prep_qty(
    hourly_points: Sequence[QuantileInput],
    shelf_life_hours: int,
    critical_ratio: float,
    batch_size: int = 1,
) -> list[int]:
    """Compute hourly prep quantities with FIFO carry-over across shelf_life_hours."""
    if not hourly_points:
        return []

    parsed = [_extract_quantiles(pt) for pt in hourly_points]
    if not math.isfinite(critical_ratio):
        return [0] * len(parsed)

    safe_batch = int(batch_size) if math.isfinite(float(batch_size)) else 1
    safe_shelf = int(shelf_life_hours) if math.isfinite(float(shelf_life_hours)) else 1

    # Single-hour shelf life evaluates each hour independently
    if safe_shelf <= 1:
        return [
            interpolate_newsvendor_qty(p10, p50, p90, critical_ratio, safe_batch)
            for p10, p50, p90 in parsed
        ]

    # Multi-hour shelf life runs FIFO inventory-age simulation across freshness waves
    n_hours = len(parsed)
    sanitized: list[tuple[float, float, float]] = []
    for p10, p50, p90 in parsed:
        if not (math.isfinite(p10) and math.isfinite(p50) and math.isfinite(p90)):
            sanitized.append((0.0, 0.0, 0.0))
        else:
            q10 = max(0.0, p10)
            q50 = max(q10, p50)
            q90 = max(q50, p90)
            sanitized.append((q10, q50, q90))

    lots: list[list[float]] = []  # Each lot is [units_remaining, remaining_life_hours]
    prep_qtys: list[int] = []

    for idx in range(n_hours):
        _, q50_now, q90_now = sanitized[idx]
        if q90_now <= 0.0:
            qty_t = 0
        else:
            wave_end = min(n_hours, idx + safe_shelf)
            wave_p10 = sum(sanitized[u][0] for u in range(idx, wave_end))
            wave_p50 = sum(sanitized[u][1] for u in range(idx, wave_end))
            wave_p90 = sum(sanitized[u][2] for u in range(idx, wave_end))
            raw_wave_target = _interpolate_raw(wave_p10, wave_p50, wave_p90, critical_ratio)
            carry_over = sum(lot[0] for lot in lots if lot[1] >= 1.0)
            net_need = max(0.0, raw_wave_target - carry_over)
            qty_t = _round_to_batch(net_need, safe_batch)
            if qty_t > 0:
                lots.append([float(qty_t), float(safe_shelf)])

        prep_qtys.append(qty_t)

        # Consume expected P50 demand FIFO (oldest batches first), then age remaining inventory
        remaining_demand = q50_now
        for lot in lots:
            if remaining_demand <= 0.0:
                break
            consumed = min(lot[0], remaining_demand)
            lot[0] -= consumed
            remaining_demand -= consumed

        lots = [[lot[0], lot[1] - 1.0] for lot in lots if lot[0] > 1e-9 and lot[1] - 1.0 > 0.0]

    return prep_qtys
