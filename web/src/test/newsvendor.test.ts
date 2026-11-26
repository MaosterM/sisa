import { describe, expect, it } from 'vitest';
import {
  buildForecastSeries,
  FIXTURE_MENU_ITEMS,
  FIXTURE_OUTLETS,
  LANDING_SAMPLE_FORECAST,
} from '@/data/fixtures';
import {
  computeNewsvendorMetrics,
  formatKg,
  formatMyr,
  formatMytHour,
  interpolateNewsvendorQty,
} from '@/lib/utils';

describe('Newsvendor Decision Engine & Malaysian Fixtures', () => {
  it('computes exact Phase 2 §4.5 Karipap worked example (CR=0.6857, Q*=47, +RM 16.80/hr)', () => {
    const metrics = computeNewsvendorMetrics({
      sellingPriceMyr: 3.5,
      unitCostMyr: 1.1,
      disposalCostMyr: 0,
      salvageValueMyr: 0,
    });

    expect(metrics.cu).toBe(2.4);
    expect(metrics.co).toBe(1.1);
    expect(metrics.criticalRatio).toBe(0.6857);
    expect(metrics.hasNegativeMargin).toBe(false);

    const qStar = interpolateNewsvendorQty(28, 40, 56, metrics.criticalRatio, 1);
    expect(qStar).toBe(47);

    const worked = LANDING_SAMPLE_FORECAST.find((pt) => pt.hour === 8);
    expect(worked).toBeDefined();
    expect(worked?.p10).toBe(28);
    expect(worked?.p50).toBe(40);
    expect(worked?.p90).toBe(56);
    expect(worked?.actual).toBe(48);
    expect(worked?.lastWeekActual).toBe(38);
    expect(worked?.recommendedPrepQty).toBe(47);

    const naiveLoss = (48 - 40) * metrics.cu;
    const newsvendorLoss = (48 - qStar) * metrics.cu;
    expect(Number((naiveLoss - newsvendorLoss).toFixed(2))).toBe(16.8);
  });

  it('guards negative margin (Cu <= 0) and zero/negative overage (Co <= 0)', () => {
    const negMargin = computeNewsvendorMetrics({
      sellingPriceMyr: 2.0,
      unitCostMyr: 2.5,
    });
    expect(negMargin.hasNegativeMargin).toBe(true);
    expect(negMargin.criticalRatio).toBe(0.5);

    const highSalvage = computeNewsvendorMetrics({
      sellingPriceMyr: 5.0,
      unitCostMyr: 1.5,
      salvageValueMyr: 2.0,
    });
    expect(highSalvage.co).toBeGreaterThanOrEqual(0.01);
    expect(highSalvage.co).toBe(0.01);
    expect(highSalvage.criticalRatio).toBe(0.99);
    expect(Number.isFinite(highSalvage.criticalRatio)).toBe(true);
  });

  it('guards NaN and non-finite numeric inputs without propagating NaN', () => {
    const nanPrice = computeNewsvendorMetrics({
      sellingPriceMyr: Number.NaN,
      unitCostMyr: 1.0,
    });
    expect(Number.isFinite(nanPrice.cu)).toBe(true);
    expect(Number.isFinite(nanPrice.co)).toBe(true);
    expect(Number.isFinite(nanPrice.criticalRatio)).toBe(true);
    expect(nanPrice.co).toBeGreaterThanOrEqual(0.01);
    expect(nanPrice.criticalRatio).toBe(0.5);
    expect(nanPrice.hasNegativeMargin).toBe(true);

    const infSalvage = computeNewsvendorMetrics({
      sellingPriceMyr: 3.5,
      unitCostMyr: 1.1,
      disposalCostMyr: Number.POSITIVE_INFINITY,
      salvageValueMyr: Number.NaN,
    });
    expect(Number.isFinite(infSalvage.co)).toBe(true);
    expect(Number.isFinite(infSalvage.criticalRatio)).toBe(true);
    expect(infSalvage.criticalRatio).toBe(0.6857);

    expect(interpolateNewsvendorQty(Number.NaN, 40, 56, 0.6857, 1)).toBe(0);
    expect(interpolateNewsvendorQty(28, 40, 56, Number.NaN, 1)).toBe(0);
    expect(interpolateNewsvendorQty(28, 40, Number.POSITIVE_INFINITY, 0.6857, 1)).toBe(0);
    expect(interpolateNewsvendorQty(28, 40, 56, 0.6857, Number.NaN)).toBe(47);
    expect(interpolateNewsvendorQty(28, 40, 56, 0.6857, 0)).toBe(47);
  });

  it('handles piecewise quantiles below P50, above P90, and batch rounding', () => {
    expect(interpolateNewsvendorQty(10, 20, 30, 0.05, 1)).toBe(5);
    expect(interpolateNewsvendorQty(10, 20, 30, 0.3, 1)).toBe(15);
    expect(interpolateNewsvendorQty(10, 20, 30, 0.95, 1)).toBe(31);
    expect(interpolateNewsvendorQty(4, 8, 12, 0.5, 12)).toBe(12);
    expect(interpolateNewsvendorQty(0, 0, 0, 0.68, 12)).toBe(0);
  });

  it('builds deterministic 7-day (168h) series and formats MYR/kg/MYT cleanly', () => {
    const series = buildForecastSeries('out_kb_04', 'itm_egg_tart', 7);
    expect(series).toHaveLength(168);
    expect(FIXTURE_OUTLETS.find((o) => o.outletId === 'out_kb_04')?.weekendPattern).toBe('FRI_SAT');
    expect(FIXTURE_MENU_ITEMS.length).toBe(8);

    expect(formatMyr(13.2)).toBe('RM 13.20');
    expect(formatMyr(16.8, { signed: true })).toBe('+RM 16.80');
    expect(formatKg(1.02)).toBe('1.02 kg');
    expect(formatMytHour(8)).toBe('08:00 MYT');
  });
});
