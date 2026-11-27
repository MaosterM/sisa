import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { QuantileFanChart } from '@/components/charts/QuantileFanChart';
import { LANDING_SAMPLE_FORECAST } from '@/data/fixtures';
import type { HourlyForecastPoint } from '@/types/domain';

describe('QuantileFanChart (@visx/v4 primitives)', () => {
  it('renders P10-P90 fan band, P50/actual paths, Q* diamond, axis ticks, explicit ParentSize height wrapper, and zero NaN paths', () => {
    const { container } = render(
      <QuantileFanChart
        data={LANDING_SAMPLE_FORECAST}
        showActual
        showNewsvendorQ
        height={320}
        subtitle="Bangsar Kopitiam (BGS-01) · Pastry Counter"
        title="Curry Puff (Karipap) — Forecast vs Actual"
        unitLabel="pcs"
      />,
    );

    const wrapper = screen.getByTestId('quantile-fan-chart-container');
    expect(wrapper).toHaveStyle({ height: '320px' });

    const svg = screen.getByTestId('quantile-fan-chart-svg');
    expect(svg).toBeInTheDocument();

    // Verify TooltipWithBounds renders outside ParentSize's overflow:hidden container on hover
    const hitRect = svg.querySelector('rect[fill="transparent"]');
    expect(hitRect).not.toBeNull();
    fireEvent.pointerMove(hitRect!, { clientX: 200, clientY: 120 });
    const tooltipText = screen.getByText(/P50 Median:/i);
    expect(tooltipText).toBeInTheDocument();
    expect(wrapper.contains(tooltipText)).toBe(true);
    expect(svg.parentElement?.contains(tooltipText)).toBe(false);

    const paths = container.querySelectorAll('svg path');
    expect(paths.length).toBeGreaterThanOrEqual(4);
    for (const p of paths) {
      const d = p.getAttribute('d') ?? '';
      expect(d).not.toContain('NaN');
      expect(d).not.toContain('Infinity');
    }

    const ticks = container.querySelectorAll('[data-chart-tick] text');
    expect(ticks.length).toBeGreaterThanOrEqual(4);

    expect(screen.getByText('Q* = 47 pcs')).toBeInTheDocument();

    // LANDING_SAMPLE_FORECAST has zero hours exceeding P90
    const sambalDots = container.querySelectorAll('svg circle[fill="#B4361E"]');
    const kopiDots = container.querySelectorAll('svg circle[fill="#1E1714"]');
    expect(sambalDots).toHaveLength(0);
    expect(kopiDots.length).toBeGreaterThan(0);
  });

  it('highlights Sambal Terracotta (#B4361E) dots ONLY when actual > p90, not when p50 < actual <= p90', () => {
    const testSeries: HourlyForecastPoint[] = [
      {
        tsMyt: '2026-11-26T07:00:00+08:00',
        hour: 7,
        p10: 20,
        p50: 30,
        p90: 45,
        actual: 35, // p50 < actual <= p90 -> must NOT be #B4361E
        lastWeekActual: 28,
        recommendedPrepQty: 37,
      },
      {
        tsMyt: '2026-11-26T08:00:00+08:00',
        hour: 8,
        p10: 28,
        p50: 40,
        p90: 56,
        actual: 56, // actual === p90 -> must NOT be #B4361E
        lastWeekActual: 38,
        recommendedPrepQty: 47,
      },
      {
        tsMyt: '2026-11-26T09:00:00+08:00',
        hour: 9,
        p10: 25,
        p50: 35,
        p90: 40,
        actual: 45, // actual > p90 -> MUST be #B4361E
        lastWeekActual: 34,
        recommendedPrepQty: 38,
      },
    ];

    const { container } = render(
      <QuantileFanChart data={testSeries} showActual showNewsvendorQ />,
    );

    const sambalDots = container.querySelectorAll('svg circle[fill="#B4361E"]');
    const kopiDots = container.querySelectorAll('svg circle[fill="#1E1714"]');
    expect(sambalDots).toHaveLength(1);
    expect(kopiDots).toHaveLength(2);
  });

  it('pads single-point time domain safely without NaN or Infinity coordinates', () => {
    const singlePoint: HourlyForecastPoint[] = [
      {
        tsMyt: '2026-11-26T08:00:00+08:00',
        hour: 8,
        p10: 28,
        p50: 40,
        p90: 56,
        actual: 60,
        lastWeekActual: 38,
        recommendedPrepQty: 47,
      },
    ];

    const { container } = render(
      <QuantileFanChart data={singlePoint} showActual showNewsvendorQ />,
    );

    const svg = screen.getByTestId('quantile-fan-chart-svg');
    expect(svg).toBeInTheDocument();
    expect(container.querySelectorAll('svg circle[fill="#B4361E"]')).toHaveLength(1);

    for (const el of container.querySelectorAll('svg path, svg circle, svg line, svg polygon')) {
      for (const attr of ['d', 'cx', 'cy', 'x1', 'x2', 'y1', 'y2', 'points']) {
        const val = el.getAttribute(attr);
        if (val !== null) {
          expect(val).not.toContain('NaN');
          expect(val).not.toContain('Infinity');
        }
      }
    }
  });

  it('renders an accessible fallback state when given empty data', () => {
    render(<QuantileFanChart data={[]} />);
    expect(
      screen.getByText(/No hourly forecast points available/i),
    ).toBeInTheDocument();
  });
});
