// Live browser E2E specs for Feature #12: SW /v1/ bypass, caller headers, offline fallback & sync replay
import {
  apiRequestJson,
  captureApiRequests,
  capturePrepTaskState,
  clearLocalStorageOnly,
  DEFAULT_CHAIN_ID,
  expect,
  getWasteSummary,
  listAllCachedUrls,
  parseKgText,
  parseMyrText,
  resetClientAndSw,
  restorePrepTask,
  selectRadixOption,
  SISA_STORAGE_KEYS,
  test,
  warmUpServiceWorker,
} from '../fixtures/live-context';

test.describe('01 — Live API Wiring, Caller Context, SW /v1/ Bypass & Offline Fallback (Feat #12)', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientAndSw(page);
  });

  // L-T1-01: Service Worker must bypass /v1/ and /healthz so API reads never serve stale CacheStorage
  test('L-T1-01: Service Worker bypasses /v1/ API requests and never caches /v1/ or /healthz in CacheStorage', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await warmUpServiceWorker(page, '/today');

    let prepNetworkHits = 0;
    await page.route('**/v1/prep/today*', async (route) => {
      prepNetworkHits += 1;
      await route.continue();
    });

    // Reload twice while SW controls the page and verify live network hits each time
    await page.reload({ waitUntil: 'networkidle' });
    await page.reload({ waitUntil: 'networkidle' });
    expect(prepNetworkHits, 'Expected GET /v1/prep/today to hit live network on each reload').toBeGreaterThanOrEqual(2);

    const cachesSnapshot = await listAllCachedUrls(page);
    expect(cachesSnapshot.length, 'Expected SW app-shell CacheStorage entries').toBeGreaterThan(0);

    const allCachedUrls = cachesSnapshot.flatMap((c) => c.urls);
    const leakedApiUrls = allCachedUrls.filter((u) => /\/v1\/|\/healthz/i.test(u));
    expect(leakedApiUrls, `SW CacheStorage must not store /v1/ or /healthz: ${leakedApiUrls.join(', ')}`).toEqual([]);
    expect(allCachedUrls.some((u) => /\/assets\/.*\.(js|css)/i.test(u))).toBe(true);
  });

  // L-T1-02: Protected /v1/* routes carry X-Sisa-Chain-Id and X-Sisa-Role matching /onboarding role switcher
  test('L-T1-02: Authenticated /v1/* requests send X-Sisa-Chain-Id and dynamic X-Sisa-Role headers', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await selectRadixOption(page, 'Workspace Role', 'Outlet Supervisor');
    await page.getByRole('button', { name: 'Save Sign-In Profile' }).click();
    await expect(page.getByText(/Profile saved/i)).toBeVisible();

    const capture = captureApiRequests(page, /\/v1\//);
    try {
      for (const route of ['/today', '/forecasts', '/waste', '/model-lab', '/settings'] as const) {
        await page.goto(route, { waitUntil: 'networkidle' });
      }

      const protectedCalls = capture.requests.filter((r) => !r.pathname.startsWith('/v1/public/'));
      expect(protectedCalls.length, 'Expected live /v1/* calls across authenticated routes').toBeGreaterThan(0);
      for (const req of protectedCalls) {
        expect(req.headers['x-sisa-chain-id'], `Missing X-Sisa-Chain-Id on ${req.method} ${req.pathname}`).toBe(
          DEFAULT_CHAIN_ID,
        );
        expect(req.headers['x-sisa-role'], `Expected supervisor role on ${req.method} ${req.pathname}`).toBe(
          'supervisor',
        );
      }

      // Switch role to Data Scientist / Admin and verify /v1/models reflects ds_admin
      capture.clear();
      await page.goto('/onboarding', { waitUntil: 'networkidle' });
      await selectRadixOption(page, 'Workspace Role', 'Data Scientist / Admin');
      await page.getByRole('button', { name: 'Save Sign-In Profile' }).click();

      await page.goto('/model-lab', { waitUntil: 'networkidle' });
      const modelCalls = capture.requests.filter((r) => r.pathname.startsWith('/v1/models'));
      expect(modelCalls.length).toBeGreaterThan(0);
      for (const req of modelCalls) {
        expect(req.headers['x-sisa-chain-id']).toBe(DEFAULT_CHAIN_ID);
        expect(req.headers['x-sisa-role']).toBe('ds_admin');
      }
    } finally {
      capture.stop();
    }
  });

  // L-T1-03: Live -> Offline transition preserves /today usability via SW and local persistence
  test('L-T1-03: Live /today falls back cleanly to SW and local storage when network and /v1/ disconnect', async ({
    page,
    context,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowConsoleErrorsWhileOffline = true;
    liveRuntimeGuard.allowApiErrors = true;

    await warmUpServiceWorker(page, '/today');
    await expect(page.getByTestId('online-status-badge')).toContainText(/Online/i);

    const firstCard = page.locator('[data-testid^="prep-card-"]').first();
    await expect(firstCard).toBeVisible();
    const cardTestId = await firstCard.getAttribute('data-testid');
    const taskId = cardTestId!.replace('prep-card-', '');

    // Simulate full Wi-Fi drop + unreachable /api
    await page.route('**/v1/**', (route) => route.abort('internetdisconnected'));
    await context.setOffline(true);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.getByTestId('online-status-badge')).toContainText(/Offline/i);
    await expect(page.getByTestId(`prep-card-${taskId}`)).toBeVisible();

    const toggleBtn = page.getByTestId(`prep-toggle-${taskId}`);
    const beforePressed = await toggleBtn.getAttribute('aria-pressed');
    await toggleBtn.click();
    await expect(toggleBtn).toHaveAttribute('aria-pressed', beforePressed === 'true' ? 'false' : 'true');

    await context.setOffline(false);
    await page.unroute('**/v1/**');
  });

  // L-T1-04: Offline prep mutations queue in pendingMutations and sync cleanly to backend on reconnect
  test('L-T1-04: Offline prep checkoff queues Pending Sync and replays PATCH to MongoDB/Redis on reconnect', async ({
    page,
    context,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowConsoleErrorsWhileOffline = true;
    liveRuntimeGuard.allowApiErrors = true;

    await warmUpServiceWorker(page, '/today');

    const targetTaskId = 'tsk_out_bangsar_01_itm_kaya_toast_08';
    const initialSnapshot = await capturePrepTaskState(page, targetTaskId, 'out_bangsar_01');
    const toggleBtn = page.getByTestId(`prep-toggle-${targetTaskId}`);
    await expect(toggleBtn).toBeVisible();

    const initialPressed = (await toggleBtn.getAttribute('aria-pressed')) === 'true';

    try {
      // Go offline and queue a prep toggle
      await page.route('**/v1/**', (route) => route.abort('internetdisconnected'));
      await context.setOffline(true);

      await toggleBtn.click();
      await expect(toggleBtn).toHaveAttribute('aria-pressed', initialPressed ? 'false' : 'true');
      await expect(page.getByText(/Pending Sync \(1\)/i)).toBeVisible();

      // Reconnect and replay queued mutation via Sync Now
      await page.unroute('**/v1/**');
      await context.setOffline(false);

      const syncPatchPromise = page.waitForResponse(
        (res) =>
          res.request().method() === 'PATCH' &&
          res.url().includes(`/v1/prep/tasks/${targetTaskId}`) &&
          res.status() >= 200 &&
          res.status() < 300,
      );
      await page.getByRole('button', { name: /Sync Now \(1\)/i }).click();
      await syncPatchPromise;
      await expect(page.getByText(/Pending Sync/i)).toHaveCount(0);

      // Clear browser storage only to prove server persisted the replayed mutation
      await clearLocalStorageOnly(page);
      await page.reload({ waitUntil: 'networkidle' });
      await expect(page.getByTestId(`prep-toggle-${targetTaskId}`)).toHaveAttribute(
        'aria-pressed',
        initialPressed ? 'false' : 'true',
      );
    } finally {
      await context.setOffline(false).catch(() => undefined);
      await page.unroute('**/v1/**').catch(() => undefined);
      await restorePrepTask(
        page,
        targetTaskId,
        initialSnapshot ?? {
          outletId: 'out_bangsar_01',
          status: initialPressed ? 'completed' : 'pending',
          actualPreppedQty: null,
        },
      );
    }
  });

  // L-T1-05: Browser remains online while /api returns 503; /forecasts and / render graceful fallback
  test('L-T1-05: HTTP 503 from /v1/forecasts and /v1/public/* falls back gracefully without uncaught errors', async ({
    page,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowApiErrors = true;
    liveRuntimeGuard.allowConsoleErrorsWhileOffline = true;

    await page.route('**/v1/forecasts**', (route) =>
      route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Forecast service unavailable', code: 'SERVICE_UNAVAILABLE' }),
      }),
    );
    await page.route('**/v1/public/**', (route) =>
      route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Public showcase unavailable', code: 'SERVICE_UNAVAILABLE' }),
      }),
    );

    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('quantile-fan-chart-svg')).toBeVisible();
    await expect(page.getByTestId('forecast-grid-scroll')).toBeVisible();

    await page.goto('/', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('quantile-fan-chart-svg')).toBeVisible();
  });

  // L-T2-02: First PATCH /v1/prep/tasks/* aborts mid-flight; retry/Sync Now succeeds idempotently
  test('L-T2-02: Mid-mutation PATCH abort queues retry cleanly and Sync Now succeeds without duplicates', async ({
    page,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowApiErrors = true;
    liveRuntimeGuard.allowConsoleErrorsWhileOffline = true;

    await page.goto('/today', { waitUntil: 'networkidle' });
    const targetTaskId = 'tsk_out_bangsar_01_itm_curry_puff_08';
    const initialSnapshot = await capturePrepTaskState(page, targetTaskId, 'out_bangsar_01');
    const toggleBtn = page.getByTestId(`prep-toggle-${targetTaskId}`);
    const initialPressed = (await toggleBtn.getAttribute('aria-pressed')) === 'true';

    let patchAttempts = 0;
    await page.route(`**/v1/prep/tasks/${targetTaskId}*`, async (route) => {
      if (route.request().method() === 'PATCH') {
        patchAttempts += 1;
        if (patchAttempts === 1) {
          await route.abort('failed');
          return;
        }
      }
      await route.continue();
    });

    try {
      await toggleBtn.click();
      await expect(toggleBtn).toHaveAttribute('aria-pressed', initialPressed ? 'false' : 'true');

      // First PATCH aborted -> wait explicitly for Pending Sync (1) before clicking Sync Now
      await expect(page.getByText(/Pending Sync \(1\)/i)).toBeVisible();
      const retryOk = page.waitForResponse(
        (res) =>
          res.request().method() === 'PATCH' &&
          res.url().includes(`/v1/prep/tasks/${targetTaskId}`) &&
          res.status() >= 200 &&
          res.status() < 300,
      );
      await page.getByRole('button', { name: /Sync Now/i }).click();
      await retryOk;
      expect(patchAttempts).toBeGreaterThanOrEqual(2);

      // Verify clean server state after storage clear & reload with no duplicate task cards
      await clearLocalStorageOnly(page);
      await page.reload({ waitUntil: 'networkidle' });
      await expect(page.getByTestId(`prep-card-${targetTaskId}`)).toHaveCount(1);
      await expect(page.getByTestId(`prep-toggle-${targetTaskId}`)).toHaveAttribute(
        'aria-pressed',
        initialPressed ? 'false' : 'true',
      );
    } finally {
      await page.unroute(`**/v1/prep/tasks/${targetTaskId}*`).catch(() => undefined);
      await restorePrepTask(
        page,
        targetTaskId,
        initialSnapshot ?? {
          outletId: 'out_bangsar_01',
          status: initialPressed ? 'completed' : 'pending',
          actualPreppedQty: null,
        },
      );
    }
  });

  // L-T2-03: Corrupted localStorage in all 5 sisa:* keys recovers via live /v1/* re-hydration
  test('L-T2-03: Corrupted localStorage across all 5 sisa:* keys recovers cleanly from live /api', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await page.goto('/', { waitUntil: 'load' });
    await page.evaluate((keys) => {
      keys.forEach((key, idx) => {
        localStorage.setItem(key, idx % 2 === 0 ? '{corrupt-json' : '{"unexpected":true}');
      });
    }, [...SISA_STORAGE_KEYS]);

    for (const route of ['/today', '/waste', '/model-lab', '/settings'] as const) {
      await page.goto(route, { waitUntil: 'networkidle' });
      await expect(page.locator('main')).toBeVisible();
    }
    await expect(page.getByTestId('save-all-settings-btn')).toBeVisible();

    const validStorage = await page.evaluate((keys) => {
      return keys.every((k) => {
        const raw = localStorage.getItem(k);
        if (!raw) return true;
        try {
          const parsed = JSON.parse(raw);
          return parsed !== null && typeof parsed === 'object' && !('unexpected' in parsed);
        } catch {
          return false;
        }
      });
    }, [...SISA_STORAGE_KEYS]);
    expect(validStorage).toBe(true);
  });

  // L-T2-04: SW serves HTML navigation offline while live /v1/waste-logs always reflects fresh server writes
  test('L-T2-04: SW isolates /today HTML navigation cache from fresh /v1/waste-logs API responses', async ({
    page,
    context,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowConsoleErrorsWhileOffline = true;
    liveRuntimeGuard.allowApiErrors = true;

    await warmUpServiceWorker(page, '/today');
    await page.goto('/waste', { waitUntil: 'networkidle' });

    const beforeSummary = await getWasteSummary(page);
    const beforeUiCount = Number((await page.getByTestId('waste-entry-count').innerText()).trim());
    const beforeUiMyr = parseMyrText(await page.getByTestId('waste-total-myr').innerText());
    const beforeUiKg = parseKgText(await page.getByTestId('waste-total-kg').innerText());

    const uniqueNote = `sw-isolation-${Date.now()}`;
    const postRes = await apiRequestJson<{
      wasteLogId?: string;
      myrLoss: number;
      kg: number;
    }>(page, 'POST', '/v1/waste-logs', {
      role: 'supervisor',
      body: {
        outletId: 'out_bangsar_01',
        itemId: 'itm_curry_puff',
        qtyUnits: 2,
        reason: 'other',
        notes: uniqueNote,
        idempotencyKey: `idem_${uniqueNote}`,
      },
    });
    expect(postRes.status).toBe(201);
    expect(postRes.data.myrLoss).toBeGreaterThan(0);
    expect(postRes.data.kg).toBeGreaterThan(0);

    // Verify authoritative MongoDB summary deltas (immune to GET /v1/waste-logs limit=200 pagination)
    const afterSummary = await getWasteSummary(page);
    expect(afterSummary.entryCount).toBe(beforeSummary.entryCount + 1);
    expect(afterSummary.totalMyrLoss).toBeCloseTo(
      beforeSummary.totalMyrLoss + postRes.data.myrLoss,
      2,
    );
    expect(afterSummary.totalKg).toBeCloseTo(beforeSummary.totalKg + postRes.data.kg, 2);

    // Reload /waste and assert fresh API data appears live (never cached by SW)
    const liveWasteLogsPromise = page.waitForResponse(
      (res) =>
        res.request().method() === 'GET' &&
        res.url().includes('/v1/waste-logs') &&
        !res.url().includes('/summary') &&
        res.status() === 200,
    );
    await page.reload({ waitUntil: 'networkidle' });
    const liveWasteLogsRes = await liveWasteLogsPromise;
    const liveWastePayload = (await liveWasteLogsRes.json()) as {
      items?: Array<{ wasteLogId?: string; notes?: string | null }>;
    };
    const matchedEntry = (liveWastePayload.items ?? []).find(
      (entry) =>
        (postRes.data.wasteLogId && entry.wasteLogId === postRes.data.wasteLogId) ||
        entry.notes === uniqueNote,
    );
    expect(matchedEntry).toBeTruthy();

    const afterUiCount = Number((await page.getByTestId('waste-entry-count').innerText()).trim());
    const afterUiMyr = parseMyrText(await page.getByTestId('waste-total-myr').innerText());
    const afterUiKg = parseKgText(await page.getByTestId('waste-total-kg').innerText());
    if (beforeUiCount < 200) {
      expect(afterUiCount).toBe(beforeUiCount + 1);
      expect(afterUiMyr).toBeCloseTo(beforeUiMyr + postRes.data.myrLoss, 2);
      expect(afterUiKg).toBeCloseTo(beforeUiKg + postRes.data.kg, 2);
    } else {
      expect(afterUiCount).toBe(200);
      expect(afterUiMyr).toBeGreaterThan(0);
      expect(afterUiKg).toBeGreaterThan(0);
    }

    // Confirm /today HTML navigation still works offline via SW
    await page.route('**/v1/**', (route) => route.abort('internetdisconnected'));
    await context.setOffline(true);
    try {
      await page.goto('/today', { waitUntil: 'domcontentloaded' });
      await expect(page.getByRole('heading', { level: 1, name: /Today's Kitchen Prep List/i })).toBeVisible();
    } finally {
      await context.setOffline(false);
      await page.unroute('**/v1/**').catch(() => undefined);
    }
  });

  // L-T2-05: Public routes / and /how-it-works render cleanly offline after first online visit
  test('L-T2-05: Public routes / and /how-it-works stay functional offline after initial SW warmup', async ({
    page,
    context,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowConsoleErrorsWhileOffline = true;
    liveRuntimeGuard.allowApiErrors = true;

    await warmUpServiceWorker(page, '/');
    await page.goto('/how-it-works', { waitUntil: 'networkidle' });
    await expect(page.getByRole('heading', { level: 1, name: /How Sisa forecasts/i })).toBeVisible();

    await page.route('**/v1/**', (route) => route.abort('internetdisconnected'));
    await context.setOffline(true);
    try {
      await page.goto('/', { waitUntil: 'domcontentloaded' });
      await expect(page.getByTestId('quantile-fan-chart-svg')).toBeVisible();

      await page.goto('/how-it-works', { waitUntil: 'domcontentloaded' });
      await expect(page.locator('main')).toContainText(/WAPE/i);
      await expect(page.locator('main')).toContainText(/SeasonalNaive/i);
    } finally {
      await context.setOffline(false);
      await page.unroute('**/v1/**').catch(() => undefined);
    }
  });

  // L-T2-11: Role switch propagates fresh caller headers and __proto__ outletId guards never crash /today or /forecasts
  test('L-T2-11: Switching role updates X-Sisa-Role headers and outletId=__proto__ guards prevent prototype pollution', async ({
    page,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowedApiErrorStatuses = [400, 404, 422];

    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await selectRadixOption(page, 'Workspace Role', 'HQ Ops Manager');
    await page.getByRole('button', { name: 'Save Sign-In Profile' }).click();
    await expect(page.getByText(/Profile saved/i)).toBeVisible();

    const capture = captureApiRequests(page, /\/v1\//);
    try {
      await page.goto('/forecasts', { waitUntil: 'networkidle' });
      const hqCalls = capture.requests.filter((r) => r.pathname.startsWith('/v1/forecasts'));
      expect(hqCalls.length).toBeGreaterThan(0);
      for (const req of hqCalls) {
        expect(req.headers['x-sisa-chain-id']).toBe(DEFAULT_CHAIN_ID);
        expect(req.headers['x-sisa-role']).toBe('hq_ops');
      }

      // Switch role to supervisor and verify fresh /v1/* headers immediately reflect supervisor
      capture.clear();
      await page.goto('/onboarding', { waitUntil: 'networkidle' });
      await selectRadixOption(page, 'Workspace Role', 'Outlet Supervisor');
      await page.getByRole('button', { name: 'Save Sign-In Profile' }).click();

      await page.goto('/today', { waitUntil: 'networkidle' });
      const supCalls = capture.requests.filter((r) => r.pathname.startsWith('/v1/prep/today'));
      expect(supCalls.length).toBeGreaterThan(0);
      for (const req of supCalls) {
        expect(req.headers['x-sisa-chain-id']).toBe(DEFAULT_CHAIN_ID);
        expect(req.headers['x-sisa-role']).toBe('supervisor');
      }
    } finally {
      capture.stop();
    }

    // Seed prototype-pollution key in localStorage and probe outletId=__proto__ query params
    await page.evaluate(() => {
      localStorage.setItem(
        'sisa:today-prep-state',
        JSON.stringify({
          selectedOutletId: '__proto__',
          businessDate: '2026-11-26',
          simulateFallback: false,
          tasksByOutlet: { __proto__: [] },
          pendingMutations: [],
          lastSyncedAtMyt: '2026-11-26T05:00:00+08:00',
        }),
      );
    });

    await page.goto('/today?outletId=__proto__', { waitUntil: 'networkidle' });
    await expect(page.getByRole('heading', { level: 1, name: /Today's Kitchen Prep List/i })).toBeVisible();
    await expect(page.locator('[data-testid^="prep-card-"]').first()).toBeVisible();

    await page.goto('/forecasts?outletId=__proto__', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('quantile-fan-chart-svg')).toBeVisible();

    const prototypeClean = await page.evaluate(
      () => !Object.prototype.hasOwnProperty.call(Object.prototype, 'polluted'),
    );
    expect(prototypeClean).toBe(true);
  });
});
