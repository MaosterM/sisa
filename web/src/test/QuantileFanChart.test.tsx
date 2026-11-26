import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { QuantileFanChart } from '@/components/charts/QuantileFanChart';
import { LANDING_SAMPLE_FORECAST } from '@/data/fixtures';

describe('QuantileFanChart (@visx/v4 primitives)', () => {
  it('renders P10-P90 fan band, P50/actual paths, Q* diamond, axis ticks, and zero NaN paths', () => {
    const { container } = render(
      <QuantileFanChart
        data={LANDING_SAMPLE_FORECAST}
        showActual
        showNewsvendorQ
        subtitle="Bangsar Kopitiam (BGS-01) · Pastry Counter"
        title="Curry Puff (Karipap) — Forecast vs Actual"
        unitLabel="pcs"
      />,
    );

    const svg = screen.getByTestId('quantile-fan-chart-svg');
    expect(svg).toBeInTheDocument();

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
  });

  it('renders an accessible fallback state when given empty data', () => {
    render(<QuantileFanChart data={[]} />);
    expect(
      screen.getByText(/No hourly forecast points available/i),
    ).toBeInTheDocument();
  });
});
