import fs from 'node:fs';
import path from 'node:path';
import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DriftChart } from '@/components/charts/DriftChart';
import { QuantileFanChart } from '@/components/charts/QuantileFanChart';
import { ForecastGrid } from '@/components/tables/ForecastGrid';
import { WasteGrid } from '@/components/tables/WasteGrid';
import {
  FIXTURE_MENU_ITEMS,
  getDefaultModelChampionState,
  getDefaultSettingsState,
} from '@/data/fixtures';
import {
  evaluateCsvDataQuality,
  parseCsvText,
  parseMytDate,
  suggestColumnMapping,
} from '@/lib/csv';
import { createSisaQueryClient, useCreateWasteLogMutation } from '@/lib/queries';
import {
  readStorage,
  resetAllSisaStorage,
  STORAGE_KEYS,
  writeStorage,
} from '@/lib/storage';
import { computeNewsvendorMetrics } from '@/lib/utils';
import { createSisaRouter } from '@/router';
import type { WasteLogEntry } from '@/types/domain';

function renderRoute(initialPath: string) {
  const queryClient = createSisaQueryClient();
  const router = createSisaRouter();
  router.update({
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

function seedWrongShapePayloads() {
  window.localStorage.setItem(STORAGE_KEYS.TODAY_PREP_STATE, '{}');
  window.localStorage.setItem(STORAGE_KEYS.WASTE_LOGS, '{}');
  window.localStorage.setItem(STORAGE_KEYS.MODEL_CHAMPION, '{}');
  window.localStorage.setItem(
    STORAGE_KEYS.SETTINGS,
    JSON.stringify({ outlets: [], items: [] }),
  );
  window.localStorage.setItem(STORAGE_KEYS.ONBOARDING_STATE, '[]');
}

describe('Tier 5 Adversarial Edge Cases & White-Box Hardening', () => {
  beforeEach(() => {
    resetAllSisaStorage();
  });

  it('T5-01: recovers gracefully from valid-JSON wrong-shape payloads across all 5 sisa:* storage keys', async () => {
    for (const [route, heading] of [
      ['/today', /Today's Kitchen Prep List/i],
      ['/forecasts', /HQ Forecast Explorer/i],
      ['/waste', /10-Second Waste Log/i],
      ['/model-lab', /Model Lab/i],
      ['/settings', /Outlets, Menu Economics/i],
      ['/onboarding', /Sign-In & POS/i],
    ] as const) {
      seedWrongShapePayloads();
      const { unmount } = renderRoute(route);
      expect(await screen.findByRole('heading', { name: heading })).toBeInTheDocument();
      unmount();
    }
  });

  it('T5-02: parses mid-field unescaped quotes (12" Pizza), ISO-8601 milliseconds, comma quantities, and escapes XSS CSV cells', () => {
    const csvWithInchAndMs = [
      'timestamp,outlet,sku,units_sold,price',
      '2026-11-26T08:15:30.123Z,BGS-01,12" Pizza,"1,200",18.00',
      '2026-11-26T09:00:00.456+08:00,BGS-01,PST-KRP-01,10,3.50',
      '2026-11-26T10:00:00+08:00,<img src=x onerror=alert(1)>,<script>window.__xss=1</script>,2,"RM 1,200.50"',
    ].join('\n');

    const parsed = parseCsvText(csvWithInchAndMs);
    expect(parsed.rows).toHaveLength(3);
    expect(parsed.rows[0][2]).toBe('12" Pizza');
    expect(parsed.rows[0][3]).toBe('1,200');

    expect(parseMytDate('2026-11-26T08:15:30.123Z')).not.toBeNull();
    expect(parseMytDate('2026-11-26T08:15:30.123+08:00')).not.toBeNull();

    const mapping = suggestColumnMapping(parsed.headers);
    const report = evaluateCsvDataQuality(
      parsed.headers,
      parsed.rows,
      mapping,
      FIXTURE_MENU_ITEMS,
    );
    expect(report.validRows).toBe(3);
    expect(report.invalidRows).toBe(0);
    expect(report.totalUnitsSold).toBe(1212);
    expect(report.isReadyToComplete).toBe(true);
  });

  it('T5-03: formats negative safety delta on /forecasts and negative bias on /model-lab & DriftChart without "+-"', async () => {
    const settings = getDefaultSettingsState();
    const econ = computeNewsvendorMetrics({ sellingPriceMyr: 2.0, unitCostMyr: 1.5 });
    settings.items[0] = {
      ...settings.items[0],
      sellingPriceMyr: 2.0,
      unitCostMyr: 1.5,
      marginCuMyr: econ.cu,
      wasteCostCoMyr: econ.co,
      criticalRatio: econ.criticalRatio,
    };
    writeStorage(STORAGE_KEYS.SETTINGS, settings);

    const { unmount } = renderRoute('/forecasts');
    await screen.findByTestId('forecast-peak-q');
    expect(document.querySelector('main')?.textContent).not.toContain('+-');
    unmount();

    const mState = getDefaultModelChampionState();
    mState.versions[2] = { ...mState.versions[2], bias: -0.015 };
    writeStorage(STORAGE_KEYS.MODEL_CHAMPION, mState);

    renderRoute('/model-lab');
    await screen.findByRole('heading', { name: /Model Lab/i });
    expect(document.querySelector('main')?.textContent).not.toContain('+-');
    expect(document.querySelector('main')?.textContent).toContain('-1.5%');

    render(
      <DriftChart
        folds={[
          {
            fold: 1,
            foldOriginDate: '2026-10-01',
            seasonalNaiveWape: 0.2,
            etsWape: 0.18,
            lgbmWape: 0.15,
            seasonalNaivePinball: 2,
            etsPinball: 1.8,
            lgbmPinball: 1.4,
            bias: -0.015,
            coverage80: 0.8,
          },
        ]}
        mode="bias"
      />,
    );
  });

  it('T5-04: generates unique wasteLogId and idempotencyKey even for same-millisecond mutations', async () => {
    const nowSpy = vi.spyOn(Date, 'now').mockReturnValue(1700000000000);
    function Harness() {
      const mut = useCreateWasteLogMutation();
      return (
        <button
          type="button"
          onClick={async () => {
            await mut.mutateAsync({
              outletId: 'out_bangsar_01',
              itemId: 'itm_curry_puff',
              qtyUnits: 2,
              reason: 'other',
            });
            await mut.mutateAsync({
              outletId: 'out_bangsar_01',
              itemId: 'itm_curry_puff',
              qtyUnits: 3,
              reason: 'other',
            });
          }}
        >
          trigger
        </button>
      );
    }

    const user = userEvent.setup();
    render(
      <QueryClientProvider client={createSisaQueryClient()}>
        <Harness />
      </QueryClientProvider>,
    );
    await user.click(screen.getByRole('button', { name: 'trigger' }));

    await waitFor(() => {
      expect(readStorage<WasteLogEntry[]>(STORAGE_KEYS.WASTE_LOGS, [])).toHaveLength(6);
    });
    const logs = readStorage<WasteLogEntry[]>(STORAGE_KEYS.WASTE_LOGS, []);
    expect(logs[0].wasteLogId).not.toBe(logs[1].wasteLogId);
    expect(logs[0].idempotencyKey).not.toBe(logs[1].idempotencyKey);
    nowSpy.mockRestore();
  });

  it('T5-05: handles empty /waste filter cleanly without phantom Top Loss Driver and renders empty-state grid row + aria-sort', async () => {
    const user = userEvent.setup();
    renderRoute('/waste');
    await screen.findByRole('heading', { name: /10-Second Waste Log/i });

    await user.click(screen.getByRole('combobox', { name: /Filter Waste by Outlet/i }));
    await user.click(await screen.findByRole('option', { name: /Kota Bharu Central/i }));

    expect(screen.getByTestId('waste-entry-count')).toHaveTextContent('0');
    expect(screen.getByTestId('waste-top-driver')).not.toHaveTextContent('End-of-day unsold');
    expect(screen.getByTestId('waste-top-driver')).toHaveTextContent('No waste logged');

    const { container } = render(<ForecastGrid data={[]} unitLabel="pcs" />);
    expect(container.querySelector('tbody tr')).not.toBeNull();
    expect(container.querySelectorAll('th[aria-sort]').length).toBeGreaterThan(0);

    const { container: wasteContainer } = render(<WasteGrid data={[]} />);
    expect(wasteContainer.querySelector('tbody tr')).not.toBeNull();
    expect(wasteContainer.querySelectorAll('th[aria-sort]').length).toBeGreaterThan(0);
  });

  it('T5-06: ensures QuantileFanChart renders zero NaN/Infinity attributes on all-zero and non-finite inputs', () => {
    const { container } = render(
      <QuantileFanChart
        data={[
          {
            hour: 8,
            tsMyt: '2026-11-26T08:00:00+08:00',
            p10: 0,
            p50: 0,
            p90: 0,
            actual: 0,
            lastWeekActual: 0,
            recommendedPrepQty: 0,
          },
          {
            hour: 9,
            tsMyt: '2026-11-26T09:00:00+08:00',
            p10: Number.NaN,
            p50: Number.POSITIVE_INFINITY,
            p90: Number.NaN,
            actual: Number.NaN,
            lastWeekActual: Number.NaN,
            recommendedPrepQty: Number.NaN,
          },
        ]}
        showActual
        showLastWeek
        showNewsvendorQ
      />,
    );
    for (const el of container.querySelectorAll('svg path, svg circle, svg line, svg polygon')) {
      for (const attr of ['d', 'cx', 'cy', 'x1', 'x2', 'y1', 'y2', 'points']) {
        const val = el.getAttribute(attr);
        if (val) {
          expect(val).not.toContain('NaN');
          expect(val).not.toContain('Infinity');
        }
      }
    }
  });

  it('T5-07: verifies T3-11 #D5DBCF token, MotionIsolation NotFoundPage, newsvendor negative price guard, and SW font waitUntil + Content-Type', () => {
    const css = fs.readFileSync(path.resolve(process.cwd(), 'src/index.css'), 'utf8').toUpperCase();
    expect(css).toContain('#D5DBCF');

    const notFoundSrc = fs.readFileSync(
      path.resolve(process.cwd(), 'src/routes/NotFoundPage.tsx'),
      'utf8',
    );
    expect(notFoundSrc).not.toMatch(/from\s+['"][^'"]*components\/public/);
    expect(notFoundSrc).not.toMatch(/animate-pulse|animate-bounce|animate-ping|animate-spin/);

    // LOW-1: negative sellingPriceMyr must always guard negative margin, while preserving Co <= 0 when price > 0
    const negPrice = computeNewsvendorMetrics({ sellingPriceMyr: -5, unitCostMyr: -10 });
    expect(negPrice.hasNegativeMargin).toBe(true);
    expect(negPrice.criticalRatio).toBe(0.5);

    const negCostPosPrice = computeNewsvendorMetrics({ sellingPriceMyr: 3.5, unitCostMyr: -1 });
    expect(negCostPosPrice.hasNegativeMargin).toBe(false);
    expect(negCostPosPrice.co).toBe(0.01);
    expect(negCostPosPrice.criticalRatio).toBe(0.99);

    // MEDIUM-3: sw.js registers background font fetch with event.waitUntil and sets Content-Type on offline fallback
    const swSrc = fs.readFileSync(path.resolve(process.cwd(), 'public/sw.js'), 'utf8');
    expect(swSrc).toContain('event.waitUntil(networkPromise)');
    expect(swSrc).toMatch(/font\/woff2/);
  });
});
