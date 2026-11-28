"""Unit tests for Newsvendor Cu/(Cu+Co) economics, rounding, and freshness-wave carry-over."""

from __future__ import annotations

import math
from dataclasses import dataclass

from sisa_ml.newsvendor import (
    compute_freshness_wave_prep_qty,
    compute_newsvendor_metrics,
    interpolate_newsvendor_qty,
)


# --- Local Test Helper ---
@dataclass(frozen=True)
class _Point:
    p10: float
    p50: float
    p90: float


# --- Economics & Guardrail Tests ---
def test_karipap_worked_example_matches_web_parity() -> None:
    """Verify exact Phase 2 §4.5 Curry Puff worked example (CR=0.6857, Q*=47)."""
    metrics = compute_newsvendor_metrics(
        selling_price_myr=3.50,
        unit_cost_myr=1.10,
        disposal_cost_myr=0.0,
        salvage_value_myr=0.0,
    )
    assert metrics.cu == 2.4
    assert metrics.co == 1.1
    assert metrics.critical_ratio == 0.6857
    assert metrics.has_negative_margin is False

    q_star = interpolate_newsvendor_qty(28, 40, 56, metrics.critical_ratio, batch_size=1)
    assert q_star == 47

    naive_loss = (48 - 40) * metrics.cu
    newsvendor_loss = (48 - q_star) * metrics.cu
    assert round(naive_loss - newsvendor_loss, 2) == 16.8


def test_negative_margin_and_low_overage_guards() -> None:
    """Ensure Cu <= 0 defaults CR=0.50 and Co <= 0 floors Co=0.01."""
    neg = compute_newsvendor_metrics(selling_price_myr=2.0, unit_cost_myr=2.5)
    assert neg.has_negative_margin is True
    assert neg.critical_ratio == 0.5
    assert neg.cu == -0.5
    assert neg.co == 2.5

    zero_margin = compute_newsvendor_metrics(selling_price_myr=2.5, unit_cost_myr=2.5)
    assert zero_margin.has_negative_margin is True
    assert zero_margin.critical_ratio == 0.5

    high_salvage = compute_newsvendor_metrics(
        selling_price_myr=5.0,
        unit_cost_myr=1.5,
        salvage_value_myr=2.0,
    )
    assert high_salvage.co == 0.01
    assert high_salvage.critical_ratio == 0.99
    assert high_salvage.has_negative_margin is False


def test_nan_and_inf_inputs_do_not_propagate() -> None:
    """Verify non-finite inputs match web/src/test/newsvendor.test.ts guards."""
    nan_price = compute_newsvendor_metrics(selling_price_myr=math.nan, unit_cost_myr=1.0)
    assert math.isfinite(nan_price.cu)
    assert math.isfinite(nan_price.co)
    assert math.isfinite(nan_price.critical_ratio)
    assert nan_price.co == 1.0
    assert nan_price.critical_ratio == 0.5
    assert nan_price.has_negative_margin is True

    inf_extras = compute_newsvendor_metrics(
        selling_price_myr=3.5,
        unit_cost_myr=1.1,
        disposal_cost_myr=math.inf,
        salvage_value_myr=math.nan,
    )
    assert inf_extras.critical_ratio == 0.6857

    assert interpolate_newsvendor_qty(math.nan, 40, 56, 0.6857, 1) == 0
    assert interpolate_newsvendor_qty(28, 40, 56, math.nan, 1) == 0
    assert interpolate_newsvendor_qty(28, 40, math.inf, 0.6857, 1) == 0


# --- Piecewise Quantile & Batch Rounding Tests ---
def test_piecewise_interpolation_and_half_up_batch_rounding() -> None:
    """Verify lower tail, mid-lower, upper extrapolation, and batch rounding edges."""
    assert interpolate_newsvendor_qty(10, 20, 30, 0.05, 1) == 5
    assert interpolate_newsvendor_qty(10, 20, 30, 0.30, 1) == 15
    assert interpolate_newsvendor_qty(10, 20, 30, 0.95, 1) == 31
    assert interpolate_newsvendor_qty(4, 8, 12, 0.50, 12) == 12
    assert interpolate_newsvendor_qty(0, 0, 0, 0.68, 12) == 0
    # Half-up check (2.5 -> 3 rather than Python banker's round -> 2)
    assert interpolate_newsvendor_qty(1, 2, 4, 0.60, 1) == 3
    # Batch size > 1 with Q* == 0.5 -> 0, Q* > 0.5 -> batch_size
    assert interpolate_newsvendor_qty(0, 0.5, 0.5, 0.50, 12) == 0
    assert interpolate_newsvendor_qty(0, 0.6, 0.6, 0.50, 12) == 12


# --- Freshness-Wave Carry-Over Tests ---
def test_freshness_wave_single_hour_matches_direct_interpolation() -> None:
    """Ensure shelf_life_hours=1 produces exact per-hour Newsvendor quantities."""
    pts = [(0, 0, 0), (18, 26, 36), (28, 40, 56)]
    qtys = compute_freshness_wave_prep_qty(pts, shelf_life_hours=1, critical_ratio=0.6857)
    assert qtys == [interpolate_newsvendor_qty(p10, p50, p90, 0.6857, 1) for p10, p50, p90 in pts]
    assert qtys[2] == 47


def test_freshness_wave_multi_hour_carryover_reduces_subsequent_prep() -> None:
    """Verify multi-hour shelf life deducts unexpired inventory across wave hours."""
    # Egg tart style: batch=12, shelf_life=3h, CR=0.6548 across 4 active hours + closed hour
    pts = [
        _Point(0, 0, 0),
        _Point(6, 10, 14),
        _Point(8, 12, 18),
        _Point(5, 8, 12),
        _Point(0, 0, 0),
    ]
    wave_qtys = compute_freshness_wave_prep_qty(
        pts,
        shelf_life_hours=3,
        critical_ratio=0.6548,
        batch_size=12,
    )
    direct_qtys = [interpolate_newsvendor_qty(pt.p10, pt.p50, pt.p90, 0.6548, 12) for pt in pts]

    # Closed hour stays 0; hour 1 covers 3-hour wave and carry-over reduces total batches needed
    assert wave_qtys[0] == 0
    assert wave_qtys[4] == 0
    assert wave_qtys[1] >= 24
    assert sum(wave_qtys) <= sum(direct_qtys)
