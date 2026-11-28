# Independent spec-derived Newsvendor oracle (docs/02-system-design.md §4.5 & web/src/lib/utils.ts).
# Used in opaque-box E2E tests without importing /ml or /api source modules.

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class NewsvendorMetrics:
    """Computed Newsvendor marginal economics and clamped critical ratio."""

    cu: float
    co: float
    critical_ratio: float
    has_negative_margin: bool


def compute_newsvendor_metrics(
    selling_price_myr: float,
    unit_cost_myr: float,
    disposal_cost_myr: float = 0.0,
    salvage_value_myr: float = 0.0,
) -> NewsvendorMetrics:
    """Compute Cu, Co, and clamped Critical Ratio per docs/02-system-design.md §4.5."""
    safe_disposal = disposal_cost_myr if math.isfinite(disposal_cost_myr) else 0.0
    safe_salvage = salvage_value_myr if math.isfinite(salvage_value_myr) else 0.0

    # Guard non-finite inputs and negative prices/costs (prevents NaN propagation or sign inversion).
    if (
        not math.isfinite(selling_price_myr)
        or not math.isfinite(unit_cost_myr)
        or selling_price_myr < 0.0
        or unit_cost_myr < 0.0
    ):
        safe_co = (
            max(0.01, unit_cost_myr + safe_disposal - safe_salvage)
            if math.isfinite(unit_cost_myr)
            else 0.01
        )
        raw_cu = (
            min(0.0, selling_price_myr - unit_cost_myr)
            if math.isfinite(selling_price_myr) and math.isfinite(unit_cost_myr)
            else 0.0
        )
        return NewsvendorMetrics(
            cu=round(raw_cu, 2),
            co=round(safe_co, 2),
            critical_ratio=0.50,
            has_negative_margin=True,
        )

    raw_cu = selling_price_myr - unit_cost_myr
    raw_co = unit_cost_myr + safe_disposal - safe_salvage
    safe_co = max(0.01, raw_co)  # Floor overage cost at RM 0.01 to avoid 0/0.
    has_negative_margin = raw_cu <= 0.0

    if has_negative_margin:
        # Negative or zero margin SKU falls back to neutral 0.50 critical ratio.
        return NewsvendorMetrics(
            cu=round(raw_cu, 2),
            co=round(safe_co, 2),
            critical_ratio=0.50,
            has_negative_margin=True,
        )

    unbounded_cr = raw_cu / (raw_cu + safe_co)
    clamped_cr = min(0.99, max(0.01, unbounded_cr))  # Clamp CR strictly within [0.01, 0.99].
    return NewsvendorMetrics(
        cu=round(raw_cu, 2),
        co=round(safe_co, 2),
        critical_ratio=round(clamped_cr, 4),
        has_negative_margin=False,
    )


def _round_half_away(value: float) -> int:
    """Match standard JS Math.round / kitchen rounding semantics on non-negative floats."""
    return math.floor(value + 0.5)


def interpolate_newsvendor_qty(
    p10: float,
    p50: float,
    p90: float,
    critical_ratio: float,
    batch_size: int = 1,
) -> int:
    """Piecewise-linear quantile interpolation Q*(CR) + tray batch-size rounding."""
    if not all(math.isfinite(x) for x in (p10, p50, p90, critical_ratio)):
        return 0

    safe_batch = max(1, int(batch_size))
    cr = min(1.0, max(0.0, float(critical_ratio)))
    q10 = max(0.0, float(p10))
    q50 = max(q10, float(p50))
    q90 = max(q50, float(p90))

    # Piecewise-linear interpolation across knots (0,0), (0.10,P10), (0.50,P50), (0.90,P90).
    if cr <= 0.0:
        raw_q = 0.0
    elif cr < 0.10:
        raw_q = (cr / 0.10) * q10
    elif cr <= 0.50:
        raw_q = q10 + ((cr - 0.10) / 0.40) * (q50 - q10)
    elif cr <= 0.90:
        raw_q = q50 + ((cr - 0.50) / 0.40) * (q90 - q50)
    else:
        raw_q = q90 + ((cr - 0.90) / 0.40) * (q90 - q50)

    if safe_batch <= 1:
        return max(0, _round_half_away(raw_q))
    if raw_q <= 0.5:
        return 0  # Closed / near-zero demand collapses to 0 trays.
    return max(safe_batch, _round_half_away(raw_q / safe_batch) * safe_batch)
