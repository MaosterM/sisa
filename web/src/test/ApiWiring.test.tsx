import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  FIXTURE_BACKTEST_FOLDS,
  FIXTURE_DRIFT_SERIES,
  FIXTURE_INITIAL_WASTE_LOGS,
  FIXTURE_MENU_ITEMS,
  FIXTURE_MODEL_VERSIONS,
  FIXTURE_OUTLETS,
  getDefaultOnboardingState,
  getDefaultSettingsState,
  LANDING_SAMPLE_FORECAST,
  SAMPLE_BUSINESS_DATE,
} from '@/data/fixtures';
import {
  checkApiReachable,
  createOutlet,
  getApiBaseUrl,
  normalizeOutlet,
  patchOutlet,
  probeApiReachability,
  resetApiProbeCacheForTests,
  SisaApiHttpError,
} from '@/lib/api';
import { getAccessToken, setAuthSessionForTests } from '@/lib/auth';
import { createSisaQueryClient } from '@/lib/queries';
import {
  isValidStorageShape,
  readStorage,
  resetAllSisaStorage,
  STORAGE_KEYS,
  writeStorage,
} from '@/lib/storage';
import { createSisaRouter } from '@/router';
import type {
  DataQualityReport,
  ModelChampionPersistedState,
  PrepTaskStatus,
  SettingsPersistedState,
  TodayPrepPersistedState,
  WasteLogEntry,
} from '@/types/domain';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function htmlResponse(html = '<!doctype html><html><body>SPA</body></html>'): Response {
  return new Response(html, {
    status: 200,
    headers: { 'Content-Type': 'text/html; charset=utf-8' },
  });
}

// Explicit timeouts keep parallel jsdom workers deterministic under CPU contention
const FIND_OPTS = { timeout: 5_000 };
const INTEGRATION_TEST_TIMEOUT_MS = 30_000;

function renderAppRoute(initialPath: string) {
  const queryClient = createSisaQueryClient();
  const router = createSisaRouter();
  router.update({
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  const result = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { ...result, queryClient, router };
}

describe('M4 API Client, Caller Context, Probe & Slice 1–5 Integration', () => {
  beforeEach(() => {
    resetAllSisaStorage();
    resetApiProbeCacheForTests();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    resetApiProbeCacheForTests();
  });

  // --- Section 1: api.ts unit invariants (base URL, Bearer JWT, single-flight 401 refresh, probe, errors) ---

  it('sends Bearer JWT on protected routes, omits auth headers on public routes, and performs single-flight 401 refresh + retry', async () => {
    expect(getApiBaseUrl()).toBe('');

    setAuthSessionForTests('supervisor', { chainId: 'chn_mamak_maju' }, 'expired-jwt-1');
    document.cookie = 'sisa_csrf_token=csrf-cookie-abc; path=/';

    const recordedCalls: Array<{
      url: string;
      auth: string | null;
      csrf: string | null;
      headerKeys: string[];
      credentials: RequestCredentials | undefined;
    }> = [];
    let refreshCount = 0;

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const headers = new Headers(init?.headers);
        recordedCalls.push({
          url,
          auth: headers.get('Authorization'),
          csrf: headers.get('X-Sisa-CSRF'),
          headerKeys: Array.from(headers.keys()).map((k) => k.toLowerCase()),
          credentials: init?.credentials,
        });

        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/public/model-card')) {
          return jsonResponse({
            champion: FIXTURE_MODEL_VERSIONS[2],
            versions: FIXTURE_MODEL_VERSIONS,
            folds: FIXTURE_BACKTEST_FOLDS,
            drift: FIXTURE_DRIFT_SERIES,
          });
        }
        if (url.endsWith('/v1/auth/refresh')) {
          refreshCount += 1;
          return jsonResponse({
            accessToken: 'fresh-jwt-2',
            refreshToken: 'rot-refresh-2',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-cookie-abc',
            user: {
              userId: 'usr_sup_01',
              chainId: 'chn_mamak_maju',
              role: 'supervisor',
              outletIds: ['out_bangsar_01'],
              displayInitials: 'AR',
            },
          });
        }
        if (url.includes('/v1/prep/today')) {
          if (headers.get('Authorization') === 'Bearer expired-jwt-1') {
            return jsonResponse({ detail: 'Token expired', code: 'TOKEN_EXPIRED' }, 401);
          }
          return jsonResponse({
            outletId: 'out_bangsar_01',
            businessDate: SAMPLE_BUSINESS_DATE,
            timezone: 'Asia/Kuala_Lumpur',
            modelVersionId: 'lgbm_q_v2.4.0',
            isFallback: false,
            freshness: {
              status: 'READY',
              sourceRunDate: SAMPLE_BUSINESS_DATE,
              generatedAtMyt: `${SAMPLE_BUSINESS_DATE}T04:00:00+08:00`,
              banner: null,
            },
            tasks: [],
          });
        }
        return jsonResponse({}, 404);
      }),
    );

    expect(await checkApiReachable()).toBe(true);
    const { fetchPrepToday, fetchPublicModelCard } = await import('@/lib/api');
    await fetchPublicModelCard();

    // Concurrent 401s on protected endpoints must trigger exactly ONE /v1/auth/refresh
    await Promise.all([
      fetchPrepToday('out_bangsar_01'),
      fetchPrepToday('out_bangsar_01'),
    ]);

    expect(refreshCount).toBe(1);
    expect(getAccessToken()).toBe('fresh-jwt-2');

    const refreshCall = recordedCalls.find((c) => c.url.endsWith('/v1/auth/refresh'));
    expect(refreshCall?.credentials).toBe('include');
    expect(refreshCall?.csrf).toBe('csrf-cookie-abc');

    const publicCall = recordedCalls.find((c) => c.url.endsWith('/v1/public/model-card'));
    expect(publicCall?.auth).toBeNull();

    for (const call of recordedCalls) {
      for (const headerKey of call.headerKeys) {
        expect(headerKey).not.toMatch(/^x-sisa-(chain-id|role|user-id)$/);
      }
    }
  });

  it('treats 200 text/html on /healthz as static SPA fallback (unreachable) and distinguishes 4xx vs 5xx errors', async () => {
    setAuthSessionForTests('ds_admin');
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => htmlResponse()),
    );

    const probeHtml = await probeApiReachability();
    expect(probeHtml).toEqual({ reachable: false, mode: 'static_html' });

    resetApiProbeCacheForTests();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => jsonResponse({ detail: 'Server exploded' }, 500)),
    );
    expect(await checkApiReachable()).toBe(false);

    const { promoteModel, SisaApiUnavailableError } = await import('@/lib/api');
    await expect(promoteModel('lgbm_q_v2.5.0_rc1')).rejects.toBeInstanceOf(
      SisaApiUnavailableError,
    );

    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        jsonResponse(
          {
            detail: 'Promotion blocked: Failed promotion gate(s): wape',
            code: 'PROMOTION_GATE_FAILED',
            failedGates: [
              { gateId: 'wape', label: 'WAPE <= Champion WAPE', passed: false, detail: '22.0% > 16.8%' },
            ],
          },
          422,
        ),
      ),
    );

    try {
      await promoteModel('lgbm_q_v2.5.0_rc1');
      expect.unreachable('Expected SisaApiHttpError');
    } catch (err) {
      expect(err).toBeInstanceOf(SisaApiHttpError);
      const httpErr = err as SisaApiHttpError;
      expect(httpErr.status).toBe(422);
      expect(httpErr.code).toBe('PROMOTION_GATE_FAILED');
      expect(httpErr.failedGates).toHaveLength(1);
    }
  });

  // --- Section 2: Slice 1 (/onboarding CSV FormData) ---

  it('Slice 1: sends POST /v1/ingest/csv FormData with exact fields and updates report on upload & remapping', async () => {
    setAuthSessionForTests('hq_ops', {}, 'jwt-hq-1');
    const user = userEvent.setup();
    const ingestRequests: Array<{
      fileName: string | null;
      columnMapping: string | null;
      posProvider: string | null;
      authHeader: string | null;
      headerKeys: string[];
    }> = [];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/outlets')) {
          return jsonResponse(FIXTURE_OUTLETS);
        }
        if (url.includes('/v1/items')) {
          return jsonResponse({
            items: FIXTURE_MENU_ITEMS,
            pageInfo: { nextCursor: null, hasMore: false, limit: 200 },
          });
        }
        if (url.endsWith('/v1/ingest/csv')) {
          const headers = new Headers(init?.headers);
          const fd = init?.body as FormData;
          const fileEntry = fd.get('file') as File | null;
          const mappingStr = fd.get('columnMapping') as string | null;
          ingestRequests.push({
            fileName: fileEntry?.name ?? null,
            columnMapping: mappingStr,
            posProvider: fd.get('posProvider') as string | null,
            authHeader: headers.get('Authorization'),
            headerKeys: Array.from(headers.keys()).map((k) => k.toLowerCase()),
          });
          const parsedMapping = mappingStr ? (JSON.parse(mappingStr) as Record<string, string>) : {};
          const serverReport: DataQualityReport = {
            totalRows: 120,
            validRows: 118,
            invalidRows: 2,
            duplicateRows: 0,
            dateSpanDays: 90,
            timezoneAssumed: 'Asia/Kuala_Lumpur',
            unmappedSkus: [],
            posProvider: 'csv',
            columnMapping: parsedMapping,
            warnings: ['Server verified 118 rows in MongoDB sales time-series.'],
            errors: [],
            minDateMyt: '2026-08-29',
            maxDateMyt: '2026-11-26',
            totalUnitsSold: 1200,
            totalRevenueMyr: 4200,
            isReadyToComplete: true,
          };
          return jsonResponse(serverReport);
        }
        return jsonResponse({}, 404);
      }),
    );

    renderAppRoute('/onboarding');
    const csvFile = new File(
      [
        'receipt_time_myt,outlet_code,item_sku,qty,unit_price_myr\n' +
          '2026-11-26T08:00:00+08:00,BGS-01,PST-KRP-01,10,3.50\n',
      ],
      'kopi_test.csv',
      { type: 'text/csv' },
    );
    await user.upload(
      await screen.findByLabelText(/Upload 90-day POS CSV/i, {}, FIND_OPTS),
      csvFile,
    );

    await waitFor(() => expect(ingestRequests.length).toBeGreaterThanOrEqual(1), FIND_OPTS);
    expect(ingestRequests[0]).toMatchObject({
      fileName: 'kopi_test.csv',
      posProvider: 'csv',
      authHeader: 'Bearer jwt-hq-1',
    });
    for (const headerKey of ingestRequests[0].headerKeys) {
      expect(headerKey).not.toMatch(/^x-sisa-(chain-id|role|user-id)$/);
    }
    expect(JSON.parse(ingestRequests[0].columnMapping ?? '{}')).toMatchObject({
      timestamp: 'receipt_time_myt',
      outlet: 'outlet_code',
      sku: 'item_sku',
      units_sold: 'qty',
      price: 'unit_price_myr',
    });
    expect(await screen.findByText(/118 \/ 120/i, {}, FIND_OPTS)).toBeInTheDocument();

    // Remapping column re-submits POST /v1/ingest/csv with retained CSV content
    await user.click(screen.getByRole('combobox', { name: /Map price column/i }));
    await user.click(await screen.findByRole('option', { name: '-- Unmapped --' }, FIND_OPTS));
    await waitFor(() => expect(ingestRequests.length).toBeGreaterThanOrEqual(2), FIND_OPTS);
  }, INTEGRATION_TEST_TIMEOUT_MS);

  // --- Section 3: Slice 2 (/today prep tasks, offline queue replay, /forecasts) ---

  it('Slice 2: hydrates /today from GET /v1/prep/today (normalizing nulls), queues offline edits, and replays succeeded mutations on Sync Now', async () => {
    setAuthSessionForTests('supervisor');
    const user = userEvent.setup();
    const patchPayloads: Array<{ url: string; body: Record<string, unknown> }> = [];
    let failSecondPatch = false;

    const liveTask = {
      taskId: 'tsk_out_bangsar_01_itm_curry_puff_08',
      outletId: 'out_bangsar_01',
      itemId: 'itm_curry_puff',
      itemName: 'Curry Puff (Karipap)',
      station: 'Pastry Counter',
      hour: 8,
      recommendedPrepQty: 52,
      p10: 30,
      p50: 44,
      p90: 60,
      criticalRatio: 0.6857,
      drivers: ['Morning Rush', 'Live API'],
      status: 'pending',
      actualPreppedQty: null,
      updatedAt: null, // FastAPI emits null for unset optional strings
      idempotencyKey: null,
    };

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/outlets')) {
          return jsonResponse(FIXTURE_OUTLETS);
        }
        if (url.includes('/v1/items')) {
          return jsonResponse({
            items: FIXTURE_MENU_ITEMS,
            pageInfo: { nextCursor: null, hasMore: false, limit: 200 },
          });
        }
        if (url.includes('/v1/prep/today')) {
          return jsonResponse({
            outletId: 'out_bangsar_01',
            businessDate: SAMPLE_BUSINESS_DATE,
            timezone: 'Asia/Kuala_Lumpur',
            modelVersionId: 'lgbm_q_v2.4.0',
            isFallback: false,
            freshness: {
              status: 'READY',
              sourceRunDate: SAMPLE_BUSINESS_DATE,
              generatedAtMyt: `${SAMPLE_BUSINESS_DATE}T04:01:00+08:00`,
              banner: null,
            },
            tasks: [liveTask],
          });
        }
        if (url.includes('/v1/prep/tasks/') && init?.method === 'PATCH') {
          const body = JSON.parse(String(init.body)) as Record<string, unknown>;
          patchPayloads.push({ url, body });
          if (failSecondPatch && patchPayloads.length >= 3) {
            return jsonResponse({ detail: 'Transient error' }, 503);
          }
          return jsonResponse({
            ...liveTask,
            status: body.status ?? 'completed',
            actualPreppedQty: body.actualPreppedQty ?? 52,
            updatedAt: `${SAMPLE_BUSINESS_DATE}T08:05:00+08:00`,
            idempotencyKey: body.idempotencyKey ?? null,
          });
        }
        return jsonResponse({}, 404);
      }),
    );

    renderAppRoute('/today');

    const qtyEl = await screen.findByTestId(
      'prep-qty-tsk_out_bangsar_01_itm_curry_puff_08',
      {},
      FIND_OPTS,
    );
    await waitFor(() => expect(qtyEl).toHaveTextContent('52 pcs'), FIND_OPTS);

    // Verify storage.ts accepted normalized task without wiping localStorage
    const storedToday = readStorage<TodayPrepPersistedState | null>(
      STORAGE_KEYS.TODAY_PREP_STATE,
      null,
    );
    expect(storedToday?.tasksByOutlet.out_bangsar_01[0]?.recommendedPrepQty).toBe(52);

    // Online toggle fires PATCH /v1/prep/tasks/{taskId}
    await user.click(screen.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08'));
    await waitFor(() => expect(patchPayloads).toHaveLength(1), FIND_OPTS);
    expect(patchPayloads[0].body).toMatchObject({
      outletId: 'out_bangsar_01',
      businessDate: SAMPLE_BUSINESS_DATE,
      status: 'completed',
      actualPreppedQty: 52,
    });
    expect(typeof patchPayloads[0].body.idempotencyKey).toBe('string');

    // Simulate two queued offline mutations, where the 2nd fails during Sync Now replay
    writeStorage<TodayPrepPersistedState>(STORAGE_KEYS.TODAY_PREP_STATE, {
      ...(storedToday as TodayPrepPersistedState),
      pendingMutations: [
        {
          idempotencyKey: 'key_ok_1',
          endpoint: '/v1/prep/tasks/tsk_out_bangsar_01_itm_curry_puff_08',
          payload: { outletId: 'out_bangsar_01', businessDate: SAMPLE_BUSINESS_DATE, status: 'completed', actualPreppedQty: 53 },
          createdAtMyt: `${SAMPLE_BUSINESS_DATE}T08:10:00+08:00`,
        },
        {
          idempotencyKey: 'key_fail_2',
          endpoint: '/v1/prep/tasks/tsk_out_bangsar_01_itm_curry_puff_08',
          payload: { outletId: 'out_bangsar_01', businessDate: SAMPLE_BUSINESS_DATE, status: 'pending', actualPreppedQty: 54 },
          createdAtMyt: `${SAMPLE_BUSINESS_DATE}T08:11:00+08:00`,
        },
      ],
    });
    failSecondPatch = true;
    await user.click(screen.getByRole('button', { name: /Sync Now/i }));

    await waitFor(() => expect(patchPayloads).toHaveLength(3), FIND_OPTS);
    const afterReplay = readStorage<TodayPrepPersistedState | null>(
      STORAGE_KEYS.TODAY_PREP_STATE,
      null,
    );
    expect(afterReplay?.pendingMutations.map((m) => m.idempotencyKey)).toEqual(['key_fail_2']);
    // Failed newer mutation (status: pending, qty: 54) must remain overlaid over earlier succeeded one
    expect(afterReplay?.tasksByOutlet.out_bangsar_01[0]?.status).toBe('pending');
    expect(afterReplay?.tasksByOutlet.out_bangsar_01[0]?.actualPreppedQty).toBe(54);
  }, INTEGRATION_TEST_TIMEOUT_MS);

  // --- Section 4: Slice 3 (/model-lab 422 PROMOTION_GATE_FAILED handling) ---

  it('Slice 3: fetches /v1/models + backtests and catches 422 PROMOTION_GATE_FAILED cleanly with inline alert & zero unhandled rejections', async () => {
    setAuthSessionForTests('ds_admin');
    const user = userEvent.setup();
    const unhandledRejections: unknown[] = [];
    const onUnhandled = (reason: unknown) => unhandledRejections.push(reason);
    process.on('unhandledRejection', onUnhandled);

    try {
      vi.stubGlobal(
        'fetch',
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          if (url.endsWith('/healthz')) {
            return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
          }
          if (url.endsWith('/v1/models')) {
            return jsonResponse({
              championModelId: 'lgbm_q_v2.4.0',
              versions: FIXTURE_MODEL_VERSIONS,
            });
          }
          if (url.includes('/backtests')) {
            return jsonResponse({
              modelVersionId: 'lgbm_q_v2.4.0',
              folds: FIXTURE_BACKTEST_FOLDS,
              drift: FIXTURE_DRIFT_SERIES,
              comparison: [],
            });
          }
          if (url.endsWith('/promote') && init?.method === 'POST') {
            return jsonResponse(
              {
                detail: 'Promotion blocked: Failed promotion gate(s): pinball, wape',
                code: 'PROMOTION_GATE_FAILED',
                failedGates: [
                  {
                    gateId: 'pinball',
                    label: 'Pinball Loss <= 0.98 × Champion',
                    passed: false,
                    detail: '1.89 > 1.39',
                  },
                  {
                    gateId: 'wape',
                    label: 'WAPE <= Champion WAPE',
                    passed: false,
                    detail: '25.4% > 16.8%',
                  },
                ],
              },
              422,
            );
          }
          return jsonResponse({}, 404);
        }),
      );

      renderAppRoute('/model-lab');
      expect(await screen.findByTestId('active-champion-badge', {}, FIND_OPTS)).toHaveTextContent(
        'lgbm_q_v2.4.0',
      );

      await user.click(screen.getByTestId('promote-btn-seasonal_naive_v1.0.0'));
      await user.click(
        await screen.findByRole('button', { name: /Confirm Promotion/i }, FIND_OPTS),
      );

      const errAlert = await screen.findByTestId('promotion-error-alert', {}, FIND_OPTS);
      expect(errAlert).toHaveAttribute('role', 'alert');
      expect(errAlert).toHaveTextContent(/Failed promotion gate\(s\): pinball, wape/i);
      expect(errAlert).toHaveTextContent(/1\.89 > 1\.39/);

      // Local champion must NOT be overwritten on 422 rejection
      const persistedModel = readStorage<ModelChampionPersistedState | null>(
        STORAGE_KEYS.MODEL_CHAMPION,
        null,
      );
      expect(persistedModel?.championModelId).toBe('lgbm_q_v2.4.0');
      expect(screen.getByTestId('active-champion-badge')).toHaveTextContent(
        'lgbm_q_v2.4.0',
      );
      expect(unhandledRejections).toHaveLength(0);
    } finally {
      process.off('unhandledRejection', onUnhandled);
    }
  }, INTEGRATION_TEST_TIMEOUT_MS);

  // --- Section 5: Slice 4 (/waste & /settings CRUD) ---

  it('Slice 4: wires /waste (GET/POST + summary) and /settings (GET outlets/items + PATCH /v1/items)', async () => {
    setAuthSessionForTests('hq_ops');
    const user = userEvent.setup();
    const apiCalls: Array<{ method: string; url: string; body?: string }> = [];
    const serverWasteLogs: Array<Record<string, unknown>> = FIXTURE_INITIAL_WASTE_LOGS.map(
      (w) => ({ ...w, notes: null }),
    );

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = init?.method ?? 'GET';
        apiCalls.push({ method, url, body: init?.body ? String(init.body) : undefined });

        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/outlets')) {
          return jsonResponse(
            FIXTURE_OUTLETS.map((o) => ({ ...o, location: null })),
          );
        }
        if (url.includes('/v1/items/') && method === 'PATCH') {
          const patchBody = JSON.parse(String(init?.body)) as Record<string, unknown>;
          const base = FIXTURE_MENU_ITEMS[0];
          return jsonResponse({
            ...base,
            ...patchBody,
            outletOverrides: { out_bangsar_01: { batchSize: 4, sellingPriceMyr: null } },
          });
        }
        if (url.includes('/v1/items')) {
          return jsonResponse({
            items: FIXTURE_MENU_ITEMS,
            pageInfo: { nextCursor: null, hasMore: false, limit: 200 },
          });
        }
        if (url.includes('/v1/waste-logs/summary')) {
          return jsonResponse({
            outletId: null,
            days: 7,
            startDate: '2026-11-20',
            endDate: '2026-11-26',
            totalKg: 4.38,
            totalMyrLoss: 49.4,
            estimatedSavingsMyr: 128.5,
            avoidedStockoutCount: 42,
            entryCount: 4,
            topReason: 'end_of_day_unsold',
            byReason: [],
            byDay: [],
          });
        }
        if (url.includes('/v1/waste-logs') && method === 'GET') {
          return jsonResponse({
            items: serverWasteLogs,
            pageInfo: { nextCursor: null, hasMore: false, limit: 200 },
          });
        }
        if (url.endsWith('/v1/waste-logs') && method === 'POST') {
          const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
          const created = {
            wasteLogId: 'wst_api_001',
            outletId: body.outletId,
            itemId: body.itemId,
            itemName: 'Curry Puff (Karipap)',
            station: 'Pastry Counter',
            businessDate: SAMPLE_BUSINESS_DATE,
            kg: body.kg ?? 0.43,
            qtyUnits: body.qtyUnits,
            unitCostMyrSnapshot: 1.1,
            myrLoss: 5.5,
            reason: body.reason,
            notes: body.notes ?? null,
            loggedAt: `${SAMPLE_BUSINESS_DATE}T22:05:00+08:00`,
            idempotencyKey: body.idempotencyKey ?? null,
          };
          serverWasteLogs.unshift(created);
          return jsonResponse(created, 201);
        }
        return jsonResponse({}, 404);
      }),
    );

    // Test /waste GET logs + summary + POST waste log
    renderAppRoute('/waste');
    expect(
      await screen.findByText(/Estimated Newsvendor savings: RM 128\.50/i, {}, FIND_OPTS),
    ).toBeInTheDocument();

    await user.click(screen.getByTestId('submit-waste-btn'));
    await waitFor(
      () => expect(screen.getByTestId('waste-entry-count')).toHaveTextContent('5'),
      FIND_OPTS,
    );
    const postWasteCall = apiCalls.find(
      (c) => c.method === 'POST' && c.url.endsWith('/v1/waste-logs'),
    );
    expect(postWasteCall).toBeDefined();
    const storedWaste = readStorage<WasteLogEntry[]>(STORAGE_KEYS.WASTE_LOGS, []);
    expect(storedWaste[0]?.wasteLogId).toBe('wst_api_001');

    // Test /settings PATCH /v1/items/{itemId} cleanly without storing teamMembers PII
    renderAppRoute('/settings');
    const priceInput = await screen.findByLabelText(
      'Selling Price (RM)',
      { selector: '#price-itm_curry_puff' },
      FIND_OPTS,
    );
    await user.clear(priceInput);
    await user.type(priceInput, '4.00');
    await user.click(screen.getByTestId('save-economics-btn'));
    expect(await screen.findByText(/Item economics saved/i, {}, FIND_OPTS)).toBeInTheDocument();

    const patchItemCall = apiCalls.find(
      (c) => c.method === 'PATCH' && c.url.includes('/v1/items/itm_curry_puff'),
    );
    expect(patchItemCall).toBeDefined();
    expect(JSON.parse(patchItemCall?.body ?? '{}')).toMatchObject({
      sellingPriceMyr: 4,
    });
    const persistedSettings = readStorage<SettingsPersistedState | null>(
      STORAGE_KEYS.SETTINGS,
      null,
    );
    expect(persistedSettings?.items.length).toBeGreaterThan(0);
    expect('teamMembers' in (persistedSettings ?? {})).toBe(false);
  }, INTEGRATION_TEST_TIMEOUT_MS);

  // --- Section 6: Slice 5 (Public Pages live API + actual: null guard) ---

  it('Slice 5: loads /v1/public/sample-forecast (handling actual: null) and /v1/public/model-card on public routes', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.includes('/v1/public/sample-forecast')) {
          return jsonResponse({
            outletId: 'out_bangsar_01',
            itemId: 'itm_curry_puff',
            timezone: 'Asia/Kuala_Lumpur',
            modelVersionId: 'lgbm_q_v2.4.0',
            criticalRatio: 0.6857,
            isFallback: false,
            freshness: {
              status: 'READY',
              sourceRunDate: SAMPLE_BUSINESS_DATE,
              generatedAtMyt: `${SAMPLE_BUSINESS_DATE}T04:00:00+08:00`,
              banner: null,
            },
            points: LANDING_SAMPLE_FORECAST.map((pt) =>
              pt.hour === 8 ? { ...pt, actual: null, recommendedPrepQty: 49 } : pt,
            ),
          });
        }
        if (url.endsWith('/v1/public/model-card')) {
          return jsonResponse({
            champion: FIXTURE_MODEL_VERSIONS[2],
            versions: FIXTURE_MODEL_VERSIONS,
            folds: FIXTURE_BACKTEST_FOLDS,
            drift: FIXTURE_DRIFT_SERIES,
          });
        }
        return jsonResponse({}, 404);
      }),
    );

    renderAppRoute('/');
    expect(await screen.findByText('Pending', {}, FIND_OPTS)).toBeInTheDocument();
    expect(screen.getByText('49 pcs')).toBeInTheDocument();

    renderAppRoute('/how-it-works');
    expect(
      await screen.findByText(/LightGBM Quantile v2\.5 RC1/i, {}, FIND_OPTS),
    ).toBeInTheDocument();
  }, INTEGRATION_TEST_TIMEOUT_MS);

  // --- Section 7: FastAPI OperatingHours.is24H <-> is24h Schema Parity ---

  it('normalizes FastAPI OperatingHours.is24H -> is24h for storage.ts validation and serializes is24H on POST/PATCH /v1/outlets', async () => {
    setAuthSessionForTests('hq_ops');
    const user = userEvent.setup();
    const outletMutations: Array<{ method: string; url: string; body: Record<string, unknown> }> = [];

    const fastApiOutlets: Array<Record<string, unknown>> = FIXTURE_OUTLETS.map((o, idx) => {
      const { operatingHours, ...rest } = o;
      return {
        ...rest,
        location: null,
        createdAt: null,
        operatingHours: {
          openHour: operatingHours.openHour,
          closeHour: operatingHours.closeHour,
          // FastAPI Pydantic v2 to_camel serializes is_24h as is24H
          is24H: idx === 0,
        },
      };
    });

    const normalized = fastApiOutlets.map((o) =>
      normalizeOutlet(o as unknown as (typeof FIXTURE_OUTLETS)[number]),
    );
    expect(normalized[0].operatingHours).toEqual({
      openHour: FIXTURE_OUTLETS[0].operatingHours.openHour,
      closeHour: FIXTURE_OUTLETS[0].operatingHours.closeHour,
      is24h: true,
    });
    expect('is24H' in normalized[0].operatingHours).toBe(false);
    expect(
      isValidStorageShape(STORAGE_KEYS.SETTINGS, {
        ...getDefaultSettingsState(),
        outlets: normalized,
      }),
    ).toBe(true);

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = init?.method ?? 'GET';
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/outlets') && method === 'GET') {
          return jsonResponse(fastApiOutlets);
        }
        if (url.endsWith('/v1/outlets') && method === 'POST') {
          const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
          outletMutations.push({ method, url, body });
          return jsonResponse(
            {
              ...fastApiOutlets[0],
              outletId: body.outletId ?? 'out_new',
              code: body.code ?? 'NEW-01',
              name: body.name ?? 'New Outlet',
              operatingHours: body.operatingHours,
            },
            201,
          );
        }
        if (url.includes('/v1/outlets/') && method === 'PATCH') {
          const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
          outletMutations.push({ method, url, body });
          const targetId = url.split('/v1/outlets/')[1];
          const idx = fastApiOutlets.findIndex((o) => o.outletId === targetId);
          const updated = {
            ...(idx >= 0 ? fastApiOutlets[idx] : fastApiOutlets[0]),
            ...body,
            operatingHours:
              body.operatingHours ??
              (idx >= 0 ? fastApiOutlets[idx] : fastApiOutlets[0]).operatingHours,
          };
          if (idx >= 0) {
            fastApiOutlets[idx] = updated;
          }
          return jsonResponse(updated);
        }
        if (url.includes('/v1/items')) {
          return jsonResponse({
            items: FIXTURE_MENU_ITEMS,
            pageInfo: { nextCursor: null, hasMore: false, limit: 200 },
          });
        }
        return jsonResponse({}, 404);
      }),
    );

    // Direct POST /v1/outlets and PATCH /v1/outlets/{id} send is24H (for FastAPI model_validate)
    const created = await createOutlet({
      outletId: 'out_24h_test',
      code: 'TST-24',
      name: '24H Test Outlet',
      state: 'Selangor',
      operatingHours: { openHour: 0, closeHour: 23, is24h: true },
    });
    expect(created.operatingHours.is24h).toBe(true);
    expect(outletMutations[0].body.operatingHours).toEqual({
      openHour: 0,
      closeHour: 23,
      is24H: true,
    });

    const patched = await patchOutlet('out_klcc_02', {
      operatingHours: { openHour: 6, closeHour: 22, is24h: false },
    });
    expect(patched.operatingHours.is24h).toBe(false);
    expect(outletMutations[1].body.operatingHours).toEqual({
      openHour: 6,
      closeHour: 22,
      is24H: false,
    });

    // Live /settings roundtrip with FastAPI is24H response must persist in localStorage without wiping
    renderAppRoute('/settings');
    await user.click(await screen.findByRole('tab', { name: /Outlets & Holidays/i }, FIND_OPTS));
    const nameInput = await screen.findByLabelText(
      'Outlet Name',
      { selector: '#outlet-name-out_bangsar_01' },
      FIND_OPTS,
    );
    await user.clear(nameInput);
    await user.type(nameInput, 'Bangsar Flagship');
    await user.click(screen.getByRole('button', { name: /Save Outlets/i }));

    expect(await screen.findByText(/Outlets saved/i, {}, FIND_OPTS)).toBeInTheDocument();
    const persisted = readStorage<SettingsPersistedState | null>(
      STORAGE_KEYS.SETTINGS,
      null,
    );
    expect(persisted).not.toBeNull();
    expect(persisted?.outlets[0]?.name).toBe('Bangsar Flagship');
    expect(persisted?.outlets[0]?.operatingHours.is24h).toBe(true);
    expect(outletMutations.at(-1)?.method).toBe('PATCH');
    expect((outletMutations.at(-1)?.body.operatingHours as Record<string, unknown>)?.is24H).toBe(true);
  }, INTEGRATION_TEST_TIMEOUT_MS);

  // --- Section 8: Multi-Tenant Zero-404 Isolation, Per-Task FIFO Replay & Offline Preservation ---

  it('emits zero out_bangsar_01 / itm_curry_puff requests and zero 404s on fresh chn_mamak_maju /today, /forecasts, and /waste', async () => {
    const user = userEvent.setup();
    const traffic: Array<{ method: string; url: string; status: number; body?: string }> = [];

    const mamakOutlet = {
      ...FIXTURE_OUTLETS[0],
      outletId: 'out_mamak_01',
      chainId: 'chn_mamak_maju',
      code: 'MMK-01',
      name: 'Mamak Maju Subang',
      operatingHours: { openHour: 0, closeHour: 23, is24H: true },
    };
    const mamakItem = {
      ...FIXTURE_MENU_ITEMS[0],
      itemId: 'itm_roti_canai',
      chainId: 'chn_mamak_maju',
      skuCode: 'RT-01',
      name: 'Roti Canai',
    };

    // Start with ONLY sisa:onboarding-state set (sisa:settings intentionally absent)
    writeStorage(STORAGE_KEYS.ONBOARDING_STATE, {
      ...getDefaultOnboardingState(),
      chainId: 'chn_mamak_maju',
    });
    expect(localStorage.getItem(STORAGE_KEYS.SETTINGS)).toBeNull();

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = init?.method ?? 'GET';
        const bodyText = init?.body ? String(init.body) : undefined;
        const respond = (payload: unknown, status = 200) => {
          traffic.push({ method, url, status, body: bodyText });
          return jsonResponse(payload, status);
        };

        if (url.endsWith('/healthz')) {
          return respond({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/outlets')) {
          return respond([mamakOutlet]);
        }
        if (url.includes('/v1/items')) {
          return respond({
            items: [mamakItem],
            pageInfo: { nextCursor: null, hasMore: false, limit: 200 },
          });
        }
        if (url.includes('/v1/prep/today')) {
          if (url.includes('out_bangsar_01')) {
            return respond({ detail: 'Outlet not found', code: 'OUTLET_NOT_FOUND' }, 404);
          }
          return respond({
            outletId: 'out_mamak_01',
            businessDate: SAMPLE_BUSINESS_DATE,
            timezone: 'Asia/Kuala_Lumpur',
            modelVersionId: 'lgbm_q_v2.4.0',
            isFallback: false,
            freshness: {
              status: 'READY',
              sourceRunDate: SAMPLE_BUSINESS_DATE,
              generatedAtMyt: `${SAMPLE_BUSINESS_DATE}T04:01:00+08:00`,
              banner: null,
            },
            tasks: [
              {
                taskId: 'tsk_out_mamak_01_itm_roti_canai_08',
                outletId: 'out_mamak_01',
                itemId: 'itm_roti_canai',
                itemName: 'Roti Canai',
                station: 'Pastry Counter',
                hour: 8,
                recommendedPrepQty: 40,
                p10: 25,
                p50: 36,
                p90: 50,
                criticalRatio: 0.7,
                drivers: ['Morning Rush'],
                status: 'pending',
                actualPreppedQty: null,
                updatedAt: null,
                idempotencyKey: null,
              },
            ],
          });
        }
        if (url.includes('/v1/forecasts?')) {
          if (url.includes('out_bangsar_01') || url.includes('itm_curry_puff')) {
            return respond({ detail: 'Outlet or item not found', code: 'OUTLET_NOT_FOUND' }, 404);
          }
          return respond({
            outletId: 'out_mamak_01',
            itemId: 'itm_roti_canai',
            timezone: 'Asia/Kuala_Lumpur',
            modelVersionId: 'lgbm_q_v2.4.0',
            criticalRatio: 0.7,
            isFallback: false,
            freshness: {
              status: 'READY',
              sourceRunDate: SAMPLE_BUSINESS_DATE,
              generatedAtMyt: `${SAMPLE_BUSINESS_DATE}T04:01:00+08:00`,
              banner: null,
            },
            points: LANDING_SAMPLE_FORECAST,
          });
        }
        if (url.includes('/v1/waste-logs/summary')) {
          return respond({
            outletId: null,
            days: 7,
            startDate: '2026-11-20',
            endDate: '2026-11-26',
            totalKg: 0,
            totalMyrLoss: 0,
            estimatedSavingsMyr: 15.0,
            avoidedStockoutCount: 3,
            entryCount: 0,
            topReason: null,
            byReason: [],
            byDay: [],
          });
        }
        if (url.includes('/v1/waste-logs') && method === 'GET') {
          return respond({
            items: [],
            pageInfo: { nextCursor: null, hasMore: false, limit: 200 },
          });
        }
        if (url.endsWith('/v1/waste-logs') && method === 'POST') {
          const body = JSON.parse(bodyText ?? '{}') as Record<string, unknown>;
          if (body.outletId === 'out_bangsar_01' || body.itemId === 'itm_curry_puff') {
            return respond({ detail: 'Outlet not found', code: 'OUTLET_NOT_FOUND' }, 404);
          }
          return respond(
            {
              wasteLogId: 'wst_mamak_001',
              outletId: body.outletId,
              itemId: body.itemId,
              itemName: 'Roti Canai',
              station: 'Pastry Counter',
              businessDate: SAMPLE_BUSINESS_DATE,
              kg: body.kg ?? 0.43,
              qtyUnits: body.qtyUnits,
              unitCostMyrSnapshot: 1.1,
              myrLoss: 5.5,
              reason: body.reason,
              notes: body.notes ?? null,
              loggedAt: `${SAMPLE_BUSINESS_DATE}T22:05:00+08:00`,
              idempotencyKey: body.idempotencyKey ?? null,
            },
            201,
          );
        }
        return respond({}, 404);
      }),
    );

    // 1. /today as supervisor (using assignedOutlets, zero /v1/outlets or /v1/items calls) must fetch out_mamak_01 directly
    setAuthSessionForTests('supervisor', {
      chainId: 'chn_mamak_maju',
      outletIds: ['out_mamak_01'],
      assignedOutlets: [
        { outletId: 'out_mamak_01', name: 'Mamak Maju Subang', state: 'Selangor' },
      ],
    });
    renderAppRoute('/today');
    const mamakQtyEl = await screen.findByTestId(
      'prep-qty-tsk_out_mamak_01_itm_roti_canai_08',
      {},
      FIND_OPTS,
    );
    await waitFor(() => expect(mamakQtyEl).toHaveTextContent('40 pcs'), FIND_OPTS);

    // 2. /forecasts as hq_ops must wait for /v1/outlets + /v1/items and fetch out_mamak_01 + itm_roti_canai directly
    setAuthSessionForTests('hq_ops', {
      chainId: 'chn_mamak_maju',
      outletIds: ['out_mamak_01'],
      assignedOutlets: [
        { outletId: 'out_mamak_01', name: 'Mamak Maju Subang', state: 'Selangor' },
      ],
    });
    renderAppRoute('/forecasts');
    await waitFor(
      () =>
        expect(
          traffic.some((t) =>
            t.url.includes('/v1/forecasts?outletId=out_mamak_01&itemId=itm_roti_canai'),
          ),
        ).toBe(true),
      FIND_OPTS,
    );

    // 3. /waste must resolve entryOutletId to out_mamak_01 before POST /v1/waste-logs
    renderAppRoute('/waste');
    expect(
      await screen.findByText(/Estimated Newsvendor savings: RM 15\.00/i, {}, FIND_OPTS),
    ).toBeInTheDocument();
    const submitWasteBtn = screen.getByTestId('submit-waste-btn');
    await waitFor(() => expect(submitWasteBtn).toBeEnabled(), FIND_OPTS);
    await user.click(submitWasteBtn);
    expect(await screen.findByText(/Logged 5 pcs.*Roti Canai/i, {}, FIND_OPTS)).toBeInTheDocument();

    // Assert zero cross-tenant fixture leaks and zero 404s across all routes
    const badFixtureRequests = traffic.filter(
      (t) =>
        t.url.includes('out_bangsar_01') ||
        t.url.includes('itm_curry_puff') ||
        (t.body ?? '').includes('out_bangsar_01') ||
        (t.body ?? '').includes('itm_curry_puff'),
    );
    expect(badFixtureRequests).toEqual([]);
    expect(traffic.filter((t) => t.status === 404)).toEqual([]);

    const postWaste = traffic.find(
      (t) => t.method === 'POST' && t.url.endsWith('/v1/waste-logs'),
    );
    expect(postWaste).toBeDefined();
    expect(JSON.parse(postWaste?.body ?? '{}')).toMatchObject({
      outletId: 'out_mamak_01',
      itemId: 'itm_roti_canai',
    });
  }, INTEGRATION_TEST_TIMEOUT_MS);

  it('preserves per-task FIFO replay order on transient 503 while dropping permanent 4xx errors', async () => {
    setAuthSessionForTests('supervisor', {
      chainId: 'chn_mamak_maju',
      outletIds: ['out_mamak_01'],
      assignedOutlets: [
        { outletId: 'out_mamak_01', name: 'Mamak Maju Subang', state: 'Selangor' },
      ],
    });
    const user = userEvent.setup();
    const patchCalls: Array<{ taskId: string; idempotencyKey: unknown }> = [];

    const mamakOutlet = {
      ...FIXTURE_OUTLETS[0],
      outletId: 'out_mamak_01',
      chainId: 'chn_mamak_maju',
      code: 'MMK-01',
      name: 'Mamak Maju Subang',
      operatingHours: { openHour: 0, closeHour: 23, is24H: true },
    };
    const mamakItem = {
      ...FIXTURE_MENU_ITEMS[0],
      itemId: 'itm_roti_canai',
      chainId: 'chn_mamak_maju',
      skuCode: 'RT-01',
      name: 'Roti Canai',
    };
    const rotiTask = {
      taskId: 'tsk_mamak_roti_08',
      outletId: 'out_mamak_01',
      itemId: 'itm_roti_canai',
      itemName: 'Roti Canai',
      station: 'Pastry Counter',
      hour: 8,
      recommendedPrepQty: 40,
      p10: 25,
      p50: 36,
      p90: 50,
      criticalRatio: 0.7,
      drivers: ['Morning Rush'],
      status: 'pending' as const,
      actualPreppedQty: 54,
      updatedAt: `${SAMPLE_BUSINESS_DATE}T07:02:00+08:00`,
      idempotencyKey: 'k_fifo_2',
    };
    const tehTask = {
      ...rotiTask,
      taskId: 'tsk_mamak_teh_08',
      itemId: 'itm_teh_tarik',
      itemName: 'Teh Tarik',
      recommendedPrepQty: 30,
      actualPreppedQty: 30,
      idempotencyKey: 'k_other_ok',
    };

    writeStorage(STORAGE_KEYS.ONBOARDING_STATE, {
      ...getDefaultOnboardingState(),
      chainId: 'chn_mamak_maju',
    });
    writeStorage<TodayPrepPersistedState>(STORAGE_KEYS.TODAY_PREP_STATE, {
      selectedOutletId: 'out_mamak_01',
      businessDate: SAMPLE_BUSINESS_DATE,
      simulateFallback: false,
      tasksByOutlet: { out_mamak_01: [rotiTask, tehTask] },
      pendingMutations: [
        {
          idempotencyKey: 'k_404_drop',
          endpoint: '/v1/prep/tasks/tsk_stale_bad',
          payload: { outletId: 'out_mamak_01', businessDate: SAMPLE_BUSINESS_DATE, status: 'completed' },
          createdAtMyt: `${SAMPLE_BUSINESS_DATE}T07:00:00+08:00`,
        },
        {
          idempotencyKey: 'k_fifo_1',
          endpoint: '/v1/prep/tasks/tsk_mamak_roti_08',
          payload: { outletId: 'out_mamak_01', businessDate: SAMPLE_BUSINESS_DATE, status: 'completed', actualPreppedQty: 53 },
          createdAtMyt: `${SAMPLE_BUSINESS_DATE}T07:01:00+08:00`,
        },
        {
          idempotencyKey: 'k_fifo_2',
          endpoint: '/v1/prep/tasks/tsk_mamak_roti_08',
          payload: { outletId: 'out_mamak_01', businessDate: SAMPLE_BUSINESS_DATE, status: 'pending', actualPreppedQty: 54 },
          createdAtMyt: `${SAMPLE_BUSINESS_DATE}T07:02:00+08:00`,
        },
        {
          idempotencyKey: 'k_other_ok',
          endpoint: '/v1/prep/tasks/tsk_mamak_teh_08',
          payload: { outletId: 'out_mamak_01', businessDate: SAMPLE_BUSINESS_DATE, status: 'completed', actualPreppedQty: 30 },
          createdAtMyt: `${SAMPLE_BUSINESS_DATE}T07:03:00+08:00`,
        },
      ],
      lastSyncedAtMyt: `${SAMPLE_BUSINESS_DATE}T06:00:00+08:00`,
    });

    const serverRotiTask = {
      ...rotiTask,
      status: 'pending' as PrepTaskStatus,
      actualPreppedQty: null as number | null,
    };
    let serverTehTask = {
      ...tehTask,
      status: 'pending' as PrepTaskStatus,
      actualPreppedQty: null as number | null,
    };

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/outlets')) {
          return jsonResponse([mamakOutlet]);
        }
        if (url.includes('/v1/items')) {
          return jsonResponse({
            items: [mamakItem],
            pageInfo: { nextCursor: null, hasMore: false, limit: 200 },
          });
        }
        if (url.includes('/v1/prep/today')) {
          return jsonResponse({
            outletId: 'out_mamak_01',
            businessDate: SAMPLE_BUSINESS_DATE,
            timezone: 'Asia/Kuala_Lumpur',
            modelVersionId: 'lgbm_q_v2.4.0',
            isFallback: false,
            freshness: {
              status: 'READY',
              sourceRunDate: SAMPLE_BUSINESS_DATE,
              generatedAtMyt: `${SAMPLE_BUSINESS_DATE}T04:01:00+08:00`,
              banner: null,
            },
            tasks: [serverRotiTask, serverTehTask],
          });
        }
        if (url.includes('/v1/prep/tasks/') && init?.method === 'PATCH') {
          const taskId = url.split('/v1/prep/tasks/')[1];
          const body = JSON.parse(String(init.body)) as Record<string, unknown>;
          patchCalls.push({ taskId, idempotencyKey: body.idempotencyKey });
          if (taskId === 'tsk_stale_bad') {
            return jsonResponse({ detail: 'Unknown task', code: 'NOT_FOUND' }, 404);
          }
          if (taskId === 'tsk_mamak_roti_08') {
            return jsonResponse({ detail: 'Transient unavailable' }, 503);
          }
          serverTehTask = {
            ...tehTask,
            status: (body.status as 'pending' | 'completed' | 'skipped') ?? 'completed',
            actualPreppedQty: (body.actualPreppedQty as number | null | undefined) ?? 30,
            idempotencyKey: String(body.idempotencyKey ?? ''),
          };
          return jsonResponse(serverTehTask);
        }
        return jsonResponse({}, 404);
      }),
    );

    renderAppRoute('/today');
    expect(await screen.findByTestId('prep-qty-tsk_mamak_roti_08', {}, FIND_OPTS)).toBeInTheDocument();
    await waitFor(
      () => expect(screen.getByTestId('prep-toggle-tsk_mamak_teh_08')).toHaveTextContent('Completed'),
      FIND_OPTS,
    );

    await user.click(screen.getByRole('button', { name: /Sync Now/i }));
    await waitFor(() => {
      const state = readStorage<TodayPrepPersistedState | null>(STORAGE_KEYS.TODAY_PREP_STATE, null);
      expect(state?.pendingMutations.map((m) => m.idempotencyKey)).toEqual([
        'k_fifo_1',
        'k_fifo_2',
      ]);
    }, FIND_OPTS);

    // k_fifo_2 must NOT be dispatched after k_fifo_1 failed transiently for the same taskId
    expect(patchCalls.map((c) => c.idempotencyKey)).toEqual([
      'k_404_drop',
      'k_fifo_1',
      'k_other_ok',
    ]);
    const finalState = readStorage<TodayPrepPersistedState | null>(
      STORAGE_KEYS.TODAY_PREP_STATE,
      null,
    );
    expect(finalState?.tasksByOutlet.out_mamak_01[0]).toMatchObject({
      taskId: 'tsk_mamak_roti_08',
      status: 'pending',
      actualPreppedQty: 54,
    });
    expect(finalState?.tasksByOutlet.out_mamak_01[1]).toMatchObject({
      taskId: 'tsk_mamak_teh_08',
      status: 'completed',
      actualPreppedQty: 30,
    });
  }, INTEGRATION_TEST_TIMEOUT_MS);

  it('preserves static_html offline fallback on /today, /forecasts, and /waste even with non-default onboarding chainId', async () => {
    setAuthSessionForTests('hq_ops', { chainId: 'chn_mamak_maju' });
    writeStorage(STORAGE_KEYS.ONBOARDING_STATE, {
      ...getDefaultOnboardingState(),
      chainId: 'chn_mamak_maju',
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/healthz')) {
          return htmlResponse();
        }
        throw new Error(`Unexpected API call in offline mode: ${url}`);
      }),
    );

    renderAppRoute('/today');
    expect(
      await screen.findByText(/Today's Kitchen Prep List/i, {}, FIND_OPTS),
    ).toBeInTheDocument();
    expect(
      await screen.findByTestId('prep-qty-tsk_out_bangsar_01_itm_curry_puff_08', {}, FIND_OPTS),
    ).toBeInTheDocument();

    renderAppRoute('/forecasts');
    expect(
      await screen.findByText(/HQ Forecast Explorer/i, {}, FIND_OPTS),
    ).toBeInTheDocument();

    renderAppRoute('/waste');
    expect(
      await screen.findByText(/10-Second Waste Log/i, {}, FIND_OPTS),
    ).toBeInTheDocument();
  }, INTEGRATION_TEST_TIMEOUT_MS);
});
