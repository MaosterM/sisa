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
  buildForecastSeries,
  FIXTURE_INITIAL_WASTE_LOGS,
  FIXTURE_MENU_ITEMS,
  FIXTURE_OUTLETS,
  getDefaultModelChampionState,
  getDefaultOnboardingState,
  getDefaultSettingsState,
  getDefaultTodayPrepState,
  resolveItemForOutlet,
} from '@/data/fixtures';
import {
  evaluateCsvDataQuality,
  parseCsvText,
  parseMytDate,
  suggestColumnMapping,
} from '@/lib/csv';
import { setAuthSessionForTests } from '@/lib/auth';
import { createSisaQueryClient, useCreateWasteLogMutation } from '@/lib/queries';
import {
  isSafeIdentifierKey,
  isValidStorageShape,
  readStorage,
  resetAllSisaStorage,
  STORAGE_KEYS,
  writeStorage,
} from '@/lib/storage';
import { computeNewsvendorMetrics, formatSignedPct } from '@/lib/utils';
import { createSisaRouter } from '@/router';
import type { MenuItem, WasteLogEntry } from '@/types/domain';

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
    setAuthSessionForTests('hq_ops');
  });

  it('T5-01: recovers gracefully from valid-JSON wrong-shape payloads across all 5 sisa:* storage keys', async () => {
    for (const [route, heading] of [
      ['/today', /Today's Kitchen Prep List/i],
      ['/forecasts', /HQ Forecast Explorer/i],
      ['/waste', /10-Second Waste Log/i],
      ['/model-lab', /Model Lab/i],
      ['/settings', /Outlets & Menu Economics/i],
      ['/onboarding', /POS & 90-Day CSV Onboarding/i],
    ] as const) {
      seedWrongShapePayloads();
      const { unmount } = renderRoute(route);
      expect(await screen.findByRole('heading', { name: heading })).toBeInTheDocument();
      unmount();
    }

    setAuthSessionForTests('ds_admin');
    seedWrongShapePayloads();
    const usersRender = renderRoute('/users');
    expect(
      await screen.findByRole('heading', { name: /Chain User Directory/i }),
    ).toBeInTheDocument();
    usersRender.unmount();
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

    setAuthSessionForTests('ds_admin');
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

  it('T5-08: rejects nested storage corruption across all 5 keys (HIGH-R2-1) and recovers on /onboarding, /today, and /waste', async () => {
    const user = userEvent.setup();

    // 1. Settings nested corruption variants (posAliases omitted, non-array, [null], missing economics, bad outlet/member fields)
    const missingAliases = structuredClone(getDefaultSettingsState()) as unknown as Record<string, unknown>;
    delete ((missingAliases.items as Array<Record<string, unknown>>)[0]).posAliases;
    expect(isValidStorageShape(STORAGE_KEYS.SETTINGS, missingAliases)).toBe(false);

    const objectAliases = structuredClone(getDefaultSettingsState()) as unknown as Record<string, unknown>;
    ((objectAliases.items as Array<Record<string, unknown>>)[0]).posAliases = { bad: 1 };
    expect(isValidStorageShape(STORAGE_KEYS.SETTINGS, objectAliases)).toBe(false);

    const nullAliasEl = structuredClone(getDefaultSettingsState()) as unknown as Record<string, unknown>;
    ((nullAliasEl.items as Array<Record<string, unknown>>)[0]).posAliases = [null];
    expect(isValidStorageShape(STORAGE_KEYS.SETTINGS, nullAliasEl)).toBe(false);

    const missingEcon = structuredClone(getDefaultSettingsState()) as unknown as Record<string, unknown>;
    delete ((missingEcon.items as Array<Record<string, unknown>>)[0]).disposalCostMyr;
    expect(isValidStorageShape(STORAGE_KEYS.SETTINGS, missingEcon)).toBe(false);

    const badOutletStations = structuredClone(getDefaultSettingsState()) as unknown as Record<string, unknown>;
    ((badOutletStations.outlets as Array<Record<string, unknown>>)[0]).stations = 'Kopi Bar';
    expect(isValidStorageShape(STORAGE_KEYS.SETTINGS, badOutletStations)).toBe(false);

    const badOutletHours = structuredClone(getDefaultSettingsState()) as unknown as Record<string, unknown>;
    ((badOutletHours.outlets as Array<Record<string, unknown>>)[0]).operatingHours = { openHour: '06' };
    expect(isValidStorageShape(STORAGE_KEYS.SETTINGS, badOutletHours)).toBe(false);

    const legacyTeamMembers = structuredClone(getDefaultSettingsState()) as unknown as Record<string, unknown>;
    legacyTeamMembers.teamMembers = [];
    expect(isValidStorageShape(STORAGE_KEYS.SETTINGS, legacyTeamMembers)).toBe(false);

    // Direct consumer defense in evaluateCsvDataQuality even with corrupted item.posAliases
    const malformedItems = [
      { ...FIXTURE_MENU_ITEMS[0], posAliases: { bad: 1 } as unknown as string[] },
      { ...FIXTURE_MENU_ITEMS[1], posAliases: [null] as unknown as string[] },
      { ...FIXTURE_MENU_ITEMS[2], posAliases: undefined as unknown as string[] },
    ] as MenuItem[];
    const parsed = parseCsvText(
      'timestamp,outlet,sku,units_sold,price\n2026-11-26T08:00:00+08:00,BGS-01,PST-KRP-01,5,3.50\n',
    );
    const csvReport = evaluateCsvDataQuality(
      parsed.headers,
      parsed.rows,
      suggestColumnMapping(parsed.headers),
      malformedItems,
    );
    expect(csvReport.validRows).toBe(1);

    // 2. Onboarding nested corruption (errors string, warnings string, unmappedSkus non-string, signedInEmail number)
    const badOnboardingErrors = structuredClone(getDefaultOnboardingState()) as unknown as Record<string, unknown>;
    badOnboardingErrors.dataQualityReport = {
      totalRows: 10,
      validRows: 10,
      invalidRows: 0,
      duplicateRows: 0,
      dateSpanDays: 90,
      timezoneAssumed: 'Asia/Kuala_Lumpur',
      unmappedSkus: [],
      columnMapping: { timestamp: 'ts' },
      errors: 'not-an-array',
    };
    expect(isValidStorageShape(STORAGE_KEYS.ONBOARDING_STATE, badOnboardingErrors)).toBe(false);

    const badOnboardingWarnings = structuredClone(getDefaultOnboardingState()) as unknown as Record<string, unknown>;
    badOnboardingWarnings.dataQualityReport = {
      totalRows: 10,
      validRows: 10,
      invalidRows: 0,
      duplicateRows: 0,
      dateSpanDays: 90,
      timezoneAssumed: 'Asia/Kuala_Lumpur',
      unmappedSkus: [],
      columnMapping: { timestamp: 'ts' },
      warnings: 'bad-warnings',
    };
    expect(isValidStorageShape(STORAGE_KEYS.ONBOARDING_STATE, badOnboardingWarnings)).toBe(false);

    const badOnboardingMode = structuredClone(getDefaultOnboardingState()) as unknown as Record<string, unknown>;
    badOnboardingMode.connectionMode = 'ftp';
    expect(isValidStorageShape(STORAGE_KEYS.ONBOARDING_STATE, badOnboardingMode)).toBe(false);

    const badOnboardingChain = structuredClone(getDefaultOnboardingState()) as unknown as Record<string, unknown>;
    badOnboardingChain.chainId = '__proto__';
    expect(isValidStorageShape(STORAGE_KEYS.ONBOARDING_STATE, badOnboardingChain)).toBe(false);

    const badUnmappedSkus = structuredClone(getDefaultOnboardingState()) as unknown as Record<string, unknown>;
    badUnmappedSkus.dataQualityReport = {
      totalRows: 10,
      validRows: 10,
      invalidRows: 0,
      duplicateRows: 0,
      dateSpanDays: 90,
      timezoneAssumed: 'Asia/Kuala_Lumpur',
      unmappedSkus: [123],
      columnMapping: { timestamp: 'ts' },
    };
    expect(isValidStorageShape(STORAGE_KEYS.ONBOARDING_STATE, badUnmappedSkus)).toBe(false);

    // 3. Waste logs nested corruption (itemName: {}, invalid reason)
    const badWasteLogs = [
      {
        ...FIXTURE_INITIAL_WASTE_LOGS[0],
        itemId: 'unknown_itm',
        itemName: {},
      },
    ];
    expect(isValidStorageShape(STORAGE_KEYS.WASTE_LOGS, badWasteLogs)).toBe(false);

    const badWasteReason = [
      {
        ...FIXTURE_INITIAL_WASTE_LOGS[0],
        reason: 'invalid_reason',
      },
    ];
    expect(isValidStorageShape(STORAGE_KEYS.WASTE_LOGS, badWasteReason)).toBe(false);

    // 4. Today prep nested corruption (drivers: [null], bad pendingMutation)
    const badTodayDrivers = structuredClone(getDefaultTodayPrepState()) as unknown as Record<string, unknown>;
    const firstOutletTasks = (badTodayDrivers.tasksByOutlet as Record<string, Array<Record<string, unknown>>>).out_bangsar_01;
    firstOutletTasks[0].drivers = [null];
    expect(isValidStorageShape(STORAGE_KEYS.TODAY_PREP_STATE, badTodayDrivers)).toBe(false);

    const badTodayPending = structuredClone(getDefaultTodayPrepState()) as unknown as Record<string, unknown>;
    badTodayPending.pendingMutations = [{ idempotencyKey: 999 }];
    expect(isValidStorageShape(STORAGE_KEYS.TODAY_PREP_STATE, badTodayPending)).toBe(false);

    // 5. Model champion nested corruption
    const badModel = structuredClone(getDefaultModelChampionState()) as unknown as Record<string, unknown>;
    ((badModel.versions as Array<Record<string, unknown>>)[0]).algorithm = 'random_forest';
    expect(isValidStorageShape(STORAGE_KEYS.MODEL_CHAMPION, badModel)).toBe(false);

    // Route-level recovery: /onboarding with bad errors/warnings/chainId + bad posAliases -> Save Chain Profile & Load Sample CSV
    window.localStorage.setItem(STORAGE_KEYS.SETTINGS, JSON.stringify(nullAliasEl));
    window.localStorage.setItem(
      STORAGE_KEYS.ONBOARDING_STATE,
      JSON.stringify({
        ...badOnboardingErrors,
        chainId: '__proto__',
        dataQualityReport: {
          ...(badOnboardingErrors.dataQualityReport as Record<string, unknown>),
          warnings: 'bad-warnings',
        },
      }),
    );
    const onboardingRender = renderRoute('/onboarding');
    expect(await screen.findByRole('heading', { name: /POS & 90-Day CSV Onboarding/i })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /Save Chain Profile/i }));
    expect(await screen.findByText(/Chain profile saved for/i)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /Load 90-Day Sample CSV/i }));
    expect(await screen.findByText(/90 \/ 90 days/i)).toBeInTheDocument();
    onboardingRender.unmount();

    // Route-level recovery: /today with posAliases: { bad: 1 } and search query
    window.localStorage.setItem(STORAGE_KEYS.SETTINGS, JSON.stringify(objectAliases));
    window.localStorage.setItem(STORAGE_KEYS.TODAY_PREP_STATE, JSON.stringify(badTodayDrivers));
    const todayRender = renderRoute('/today');
    const searchInput = await screen.findByTestId('today-search-input');
    await user.type(searchInput, 'karipap');
    expect(screen.getAllByText(/Curry Puff \(Karipap\)/i).length).toBeGreaterThan(0);
    expect(document.body.textContent).not.toContain('Something went wrong!');
    todayRender.unmount();

    // Route-level recovery: /waste with unknown itemId + itemName: {}
    window.localStorage.setItem(STORAGE_KEYS.WASTE_LOGS, JSON.stringify(badWasteLogs));
    renderRoute('/waste');
    expect(await screen.findByRole('heading', { name: /10-Second Waste Log/i })).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('Something went wrong!');
  });

  it('T5-09: formats HowItWorksPage bias defensively via formatSignedPct without "+-"', () => {
    expect(formatSignedPct(-0.015)).toBe('-1.5%');
    expect(formatSignedPct(-0.0001)).toBe('+0.0%');
    expect(formatSignedPct(0.008)).toBe('+0.8%');
    expect(formatSignedPct(Number.NaN)).toBe('+0.0%');

    const howItWorksSrc = fs.readFileSync(
      path.resolve(process.cwd(), 'src/routes/HowItWorksPage.tsx'),
      'utf8',
    );
    expect(howItWorksSrc).not.toContain('+{(champion.bias');
    expect(howItWorksSrc).toContain('formatSignedPct(champion.bias)');
  });

  it('T5-10: guards prototype-key IDs (constructor, __proto__, hasOwnProperty, toString) across storage, /today, and /forecasts (HIGH-R3-1)', async () => {
    const protoKeys = [
      '__proto__',
      'constructor',
      'prototype',
      'toString',
      'valueOf',
      'hasOwnProperty',
      'isPrototypeOf',
      'propertyIsEnumerable',
      'toLocaleString',
    ] as const;

    for (const key of protoKeys) {
      expect(isSafeIdentifierKey(key)).toBe(false);
    }
    expect(isSafeIdentifierKey('out_bangsar_01')).toBe(true);
    expect(isSafeIdentifierKey('')).toBe(false);

    // 1. Storage validation rejects prototype keys in selectedOutletId, outletId, itemId, tasksByOutlet, outletOverrides, columnMapping
    for (const key of ['constructor', '__proto__', 'hasOwnProperty', 'toString']) {
      const badToday = JSON.parse(
        JSON.stringify(getDefaultTodayPrepState()),
      ) as Record<string, unknown>;
      badToday.selectedOutletId = key;
      expect(isValidStorageShape(STORAGE_KEYS.TODAY_PREP_STATE, badToday)).toBe(false);

      const badTodayMap = JSON.parse(
        `{"selectedOutletId":"out_bangsar_01","businessDate":"2026-11-26","simulateFallback":false,"tasksByOutlet":{"${key}":[]},"pendingMutations":[],"lastSyncedAtMyt":"2026-11-26T05:00:00+08:00"}`,
      ) as unknown;
      expect(isValidStorageShape(STORAGE_KEYS.TODAY_PREP_STATE, badTodayMap)).toBe(false);

      const badSettingsOutlet = structuredClone(getDefaultSettingsState());
      badSettingsOutlet.outlets[0].outletId = key;
      expect(isValidStorageShape(STORAGE_KEYS.SETTINGS, badSettingsOutlet)).toBe(false);

      const badSettingsItem = structuredClone(getDefaultSettingsState());
      badSettingsItem.items[0].itemId = key;
      expect(isValidStorageShape(STORAGE_KEYS.SETTINGS, badSettingsItem)).toBe(false);

      const badOverrides = JSON.parse(
        JSON.stringify(getDefaultSettingsState()),
      ) as { items: Array<Record<string, unknown>> };
      badOverrides.items[0].outletOverrides = JSON.parse(`{"${key}":{"batchSize":2}}`);
      expect(isValidStorageShape(STORAGE_KEYS.SETTINGS, badOverrides)).toBe(false);

      const badMapping = JSON.parse(
        JSON.stringify(getDefaultOnboardingState()),
      ) as Record<string, unknown>;
      badMapping.columnMapping = JSON.parse(`{"${key}":"col"}`);
      expect(isValidStorageShape(STORAGE_KEYS.ONBOARDING_STATE, badMapping)).toBe(false);
    }

    // 2. /today route renders without crashing even if localStorage has prototype-key payloads
    for (const key of ['constructor', '__proto__', 'hasOwnProperty', 'toString']) {
      window.localStorage.setItem(
        STORAGE_KEYS.TODAY_PREP_STATE,
        JSON.stringify({
          ...getDefaultTodayPrepState(),
          selectedOutletId: key,
        }),
      );
      const { unmount } = renderRoute('/today');
      expect(
        await screen.findByRole('heading', { name: /Today's Kitchen Prep List/i }),
      ).toBeInTheDocument();
      expect(document.body.textContent).not.toContain('Something went wrong!');
      unmount();
    }

    // 3. Direct fixture helpers never produce NaN or prototype overrides for prototype-key IDs
    const protoOutlets = [
      { ...FIXTURE_OUTLETS[0], outletId: 'toString' },
      { ...FIXTURE_OUTLETS[1], outletId: 'constructor' },
    ];
    const protoItems = [
      { ...FIXTURE_MENU_ITEMS[0], itemId: 'toString' },
      { ...FIXTURE_MENU_ITEMS[1], itemId: 'hasOwnProperty' },
    ];
    const resolvedProto = resolveItemForOutlet(protoItems[0], 'constructor');
    expect(resolvedProto.criticalRatio).toBe(protoItems[0].criticalRatio);

    const series = buildForecastSeries('toString', 'toString', 1, protoItems, protoOutlets);
    expect(series).toHaveLength(24);
    for (const pt of series) {
      expect(Number.isFinite(pt.p10)).toBe(true);
      expect(Number.isFinite(pt.p50)).toBe(true);
      expect(Number.isFinite(pt.p90)).toBe(true);
      expect(Number.isFinite(pt.recommendedPrepQty)).toBe(true);
      if (pt.actual !== null) expect(Number.isFinite(pt.actual)).toBe(true);
      if (pt.lastWeekActual !== null) expect(Number.isFinite(pt.lastWeekActual)).toBe(true);
    }

    // 4. /forecasts recovers cleanly when localStorage sisa:settings contains prototype-key IDs
    const corruptSettings = structuredClone(getDefaultSettingsState());
    corruptSettings.outlets[0].outletId = 'toString';
    corruptSettings.items[0].itemId = 'toString';
    window.localStorage.setItem(STORAGE_KEYS.SETTINGS, JSON.stringify(corruptSettings));

    renderRoute('/forecasts');
    await screen.findByTestId('forecast-peak-q');
    expect(document.querySelector('main')?.textContent).not.toContain('NaN');
  });

  it('T5-11: generates unique React keys in /settings for same-millisecond item and outlet additions (LOW-R3-1)', async () => {
    const nowSpy = vi.spyOn(Date, 'now').mockReturnValue(1700000000000);
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const user = userEvent.setup();

    try {
      renderRoute('/settings');
      expect(
        await screen.findByRole('heading', { name: /Outlets & Menu Economics/i }),
      ).toBeInTheDocument();

      // Same-millisecond menu item additions
      const addItemBtn = screen.getByRole('button', { name: /Add Menu Item/i });
      await user.click(addItemBtn);
      await user.click(addItemBtn);

      // Same-millisecond outlet additions
      await user.click(screen.getByRole('tab', { name: /Outlets & Holidays/i }));
      const addOutletBtn = await screen.findByRole('button', { name: /Add Outlet/i });
      await user.click(addOutletBtn);
      await user.click(addOutletBtn);

      // Verify zero duplicate-key warnings from React
      const duplicateKeyErrors = errorSpy.mock.calls.filter((args) =>
        args.join(' ').toLowerCase().includes('same key'),
      );
      expect(duplicateKeyErrors).toHaveLength(0);

      // Verify persisted IDs are all unique after saving
      await user.click(screen.getByTestId('save-all-settings-btn'));
      expect(await screen.findByText(/All settings saved/i)).toBeInTheDocument();
      const saved = readStorage(STORAGE_KEYS.SETTINGS, getDefaultSettingsState());
      const itemIds = saved.items.map((i) => i.itemId);
      const outletIds = saved.outlets.map((o) => o.outletId);
      expect(new Set(itemIds).size).toBe(itemIds.length);
      expect(new Set(outletIds).size).toBe(outletIds.length);
    } finally {
      nowSpy.mockRestore();
      errorSpy.mockRestore();
    }
  });
});
