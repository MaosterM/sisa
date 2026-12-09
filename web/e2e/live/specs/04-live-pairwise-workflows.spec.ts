// Live browser E2E specs for Tier 3 cross-slice pairwise combinations and Tier 4 Malaysian F&B workflows
import {
  assertMinTapTargets,
  assertTanStackGridCapabilities,
  assertVisxFanChart,
  assertZeroDecorativeAnimations,
} from '../../helpers/assertions';
import {
  apiRequestJson,
  buildRunUniqueKopitiam90dCsv,
  captureItemBaseline,
  capturePrepTaskState,
  clearLocalStorageOnly,
  expect,
  findQualifyingChallenger,
  getWasteSummary,
  type LiveModelsApiPayload,
  parseKgText,
  parseMyrText,
  resetClientAndSw,
  restoreChampionModel,
  restoreItemBaseline,
  restorePrepTask,
  selectRadixOption,
  test,
  warmUpServiceWorker,
} from '../fixtures/live-context';

test.describe('04 — Live Tier 3 Pairwise & Tier 4 Real-World Malaysian F&B Browser Workflows', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientAndSw(page);
  });

  // L-T3-01: Slice 1 x Slice 2 — Reordered CSV onboarding -> /today task toggle -> /forecasts SS2 168h
  test('L-T3-01 (Slice 1 x Slice 2): Reordered 90d CSV onboarding flows into /today and /forecasts SS2 168h', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });

    const ingestPromise = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes('/v1/ingest/csv'),
    );
    await page
      .locator('input[type="file"][aria-label="Upload 90-day POS CSV"]')
      .setInputFiles(buildRunUniqueKopitiam90dCsv('pairwise-reordered', { reorderedHeaders: true }));
    const ingestRes = await ingestPromise;
    expect(ingestRes.status()).toBeLessThan(300);
    const report = (await ingestRes.json()) as {
      totalRows: number;
      validRows: number;
      invalidRows: number;
      duplicateRows: number;
      dateSpanDays: number;
      unmappedSkus: string[];
    };
    expect(report.totalRows).toBe(540);
    // validRows and duplicateRows are counted independently by ingest_service
    expect(report.validRows).toBe(540);
    expect(report.duplicateRows).toBeGreaterThanOrEqual(0);
    expect(report.duplicateRows).toBeLessThanOrEqual(540);
    expect(report.invalidRows).toBe(0);
    expect(report.dateSpanDays).toBe(90);
    expect(report.unmappedSkus).toEqual([]);

    await expect(page.getByRole('combobox', { name: 'Map timestamp column' })).toContainText('date_myt');
    await expect(page.getByRole('combobox', { name: 'Map outlet column' })).toContainText('branch_name');
    await expect(page.locator('main')).toContainText(/540\s*\/\s*540/);

    const completeBtn = page.getByTestId('complete-onboarding-btn');
    await expect(completeBtn).toBeEnabled();
    await completeBtn.click();
    await expect(page).toHaveURL(/\/today$/);

    const targetTaskId = 'tsk_out_bangsar_01_itm_curry_puff_08';
    const initialSnapshot = await capturePrepTaskState(page, targetTaskId, 'out_bangsar_01');
    const toggleBtn = page.getByTestId(`prep-toggle-${targetTaskId}`);

    try {
      const patchPromise = page.waitForResponse(
        (res) => res.request().method() === 'PATCH' && res.url().includes(`/v1/prep/tasks/${targetTaskId}`),
      );
      await toggleBtn.click();
      expect((await patchPromise).status()).toBeLessThan(300);

      await page.goto('/forecasts', { waitUntil: 'networkidle' });
      // Await the live SS2 series fetch so synchronous initialData does not race grid/chart assertions
      const ss2FcPromise = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/forecasts') &&
          !res.url().includes('/grid') &&
          res.url().includes('outletId=out_ss2_05') &&
          res.status() === 200,
      );
      await selectRadixOption(page, 'Select Forecast Outlet', /SS2 Kopitiam/i);
      await ss2FcPromise;
      await page.getByRole('tab', { name: '7d (168)' }).click();
      await assertVisxFanChart(page, { requireLastWeekLabel: true });
      await assertTanStackGridCapabilities(page, { expectVirtualSubsetMinTotal: 168 });
    } finally {
      await restorePrepTask(page, targetTaskId, initialSnapshot);
    }
  });

  // L-T3-02: Slice 4 x Slice 2 — /settings batchSize & price edit re-projects /today & /forecasts Q* alignment
  test('L-T3-02 (Slice 4 x Slice 2): /settings batchSize=5 & price edit aligns /today and /forecasts Q* after reload', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    const baselineItem = await captureItemBaseline(page, 'itm_curry_puff');

    try {
      await page.goto('/settings', { waitUntil: 'networkidle' });
      const card = page.getByTestId('item-settings-card-itm_curry_puff');
      await card.locator('#batch-itm_curry_puff').fill('5');
      await card.locator('#price-itm_curry_puff').fill('5.50');

      const patchPromise = page.waitForResponse(
        (res) => res.request().method() === 'PATCH' && res.url().includes('/v1/items/itm_curry_puff'),
      );
      const itemsRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/items') &&
          res.status() === 200,
      );
      const outletsRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/outlets') &&
          res.status() === 200,
      );
      await page.getByTestId('save-economics-btn').click();
      expect((await patchPromise).status()).toBe(200);
      await Promise.all([itemsRefresh, outletsRefresh]);

      await clearLocalStorageOnly(page);
      await page.goto('/today', { waitUntil: 'networkidle' });
      const prepCard = page.getByTestId('prep-card-tsk_out_bangsar_01_itm_curry_puff_08');
      const prepCardText = await prepCard.innerText();
      const qMatch = prepCardText.match(/Target Q\*:\s*(\d+)/i);
      expect(qMatch).not.toBeNull();
      const todayQ = Number(qMatch![1]);
      expect(todayQ % 5, `Expected Q* (${todayQ}) rounded to batchSize=5`).toBe(0);

      await page.goto('/forecasts', { waitUntil: 'networkidle' });
      // Ensure Curry Puff is selected even when /v1/items sorts HOT-LKS-02 first
      const itemTrigger = page.getByRole('combobox', { name: 'Select Forecast Menu Item' });
      if (!/Curry Puff/i.test(await itemTrigger.innerText())) {
        const curryFcPromise = page.waitForResponse(
          (res) =>
            res.request().method() === 'GET' &&
            res.url().includes('/v1/forecasts') &&
            !res.url().includes('/grid') &&
            res.url().includes('itemId=itm_curry_puff') &&
            res.status() === 200,
        );
        await selectRadixOption(page, 'Select Forecast Menu Item', /Curry Puff/i);
        await curryFcPromise;
      }
      // Await the 24h series response and React render before reading forecast-peak-q
      const fc1dPromise = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/forecasts') &&
          !res.url().includes('/grid') &&
          res.url().includes('itemId=itm_curry_puff') &&
          res.url().includes('days=1') &&
          res.status() === 200,
      );
      await page.getByRole('tab', { name: '24h (24)' }).click();
      await fc1dPromise;
      await expect(async () => {
        const peakQ = Number.parseInt(await page.getByTestId('forecast-peak-q').innerText(), 10);
        expect(peakQ % 5).toBe(0);
      }).toPass();
    } finally {
      await restoreItemBaseline(page, 'itm_curry_puff', baselineItem);
    }
  });

  // L-T3-03: Slice 3 x Slice 2 — /model-lab champion promotion propagates to /forecasts & /today
  test('L-T3-03 (Slice 3 x Slice 2): /model-lab promotion & gate guard synchronize /forecasts and /today modelVersionId', async ({
    page,
    liveRuntimeGuard,
  }) => {
    const modelsRes = await apiRequestJson<LiveModelsApiPayload>(page, 'GET', '/v1/models', {
      role: 'ds_admin',
    });
    const initialChampionId = modelsRes.data.championModelId;
    const championModel = modelsRes.data.versions.find(
      (v) => v.modelVersionId === initialChampionId,
    );
    const qualifyingChallenger = findQualifyingChallenger(modelsRes.data.versions, championModel);
    const fallbackCandidate = modelsRes.data.versions
      .filter((v) => v.modelVersionId !== initialChampionId)
      .sort((a, b) => a.wape - b.wape)[0];
    const candidate = qualifyingChallenger ?? fallbackCandidate;
    expect(candidate).toBeDefined();

    if (!qualifyingChallenger) {
      liveRuntimeGuard.allowedApiErrorStatuses = [422];
    }

    try {
      await page.goto('/model-lab', { waitUntil: 'networkidle' });
      const promotePromise = page.waitForResponse(
        (res) =>
          res.request().method() === 'POST' &&
          res.url().includes(`/v1/models/${candidate!.modelVersionId}/promote`),
      );
      const modelsRefresh = qualifyingChallenger
        ? page.waitForResponse(
            (res) =>
              res.request().method() === 'GET' &&
              /\/v1\/models$/.test(res.url()) &&
              res.status() === 200,
          )
        : null;
      const backtestsRefresh = qualifyingChallenger
        ? page.waitForResponse(
            (res) =>
              res.request().method() === 'GET' &&
              /\/v1\/models\/[^/]+\/backtests$/.test(res.url()) &&
              res.status() === 200,
          )
        : null;
      await page.getByTestId(`promote-btn-${candidate!.modelVersionId}`).click();
      await page.getByRole('button', { name: 'Confirm Promotion' }).click();
      const promoteRes = await promotePromise;

      const expectedChampionId = qualifyingChallenger
        ? qualifyingChallenger.modelVersionId
        : initialChampionId;
      if (qualifyingChallenger) {
        expect(promoteRes.status()).toBe(200);
        await Promise.all([modelsRefresh!, backtestsRefresh!]);
      } else {
        expect(promoteRes.status()).toBe(422);
        const errBody = (await promoteRes.json()) as { code?: string };
        expect(errBody.code).toBe('PROMOTION_GATE_FAILED');
      }
      await expect(page.getByTestId('active-champion-badge')).toContainText(expectedChampionId);

      await clearLocalStorageOnly(page);
      await page.goto('/forecasts', { waitUntil: 'networkidle' });
      await expect(page.locator('main')).toContainText(expectedChampionId);

      await page.goto('/today', { waitUntil: 'networkidle' });
      await expect(page.locator('main')).toContainText(expectedChampionId);
    } finally {
      await restoreChampionModel(page, initialChampionId);
    }
  });

  // L-T3-04: Slice 4 x Slice 4 — /settings unitCostMyr edit immediately changes new /waste POST myrLoss
  test('L-T3-04 (Slice 4 x Slice 4): /settings unitCostMyr edit drives server myrLoss on subsequent /waste entries', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    const baselineItem = await captureItemBaseline(page, 'itm_curry_puff');

    try {
      await page.goto('/waste', { waitUntil: 'networkidle' });
      const firstPost = page.waitForResponse(
        (res) =>
          res.request().method() === 'POST' &&
          res.url().includes('/v1/waste-logs') &&
          !res.url().includes('/summary'),
      );
      // Wait for post-mutation query invalidation refetches so navigating away never aborts them
      const firstSummaryRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/waste-logs/summary') &&
          res.status() === 200,
      );
      const firstListRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/waste-logs') &&
          !res.url().includes('/summary') &&
          res.status() === 200,
      );
      await page.getByRole('button', { name: 'Curry Puff (Karipap)' }).click();
      await page.getByLabel('Waste quantity units').fill('5');
      await page.getByTestId('submit-waste-btn').click();
      const firstEntry = (await (await firstPost).json()) as { myrLoss: number };
      await Promise.all([firstSummaryRefresh, firstListRefresh]);

      // Double unitCostMyr in /settings and verify subsequent waste log reflects updated Co
      const newCost = Number(((baselineItem?.unitCostMyr ?? 1.1) + 1.0).toFixed(2));
      const newPrice = Number(Math.max(baselineItem?.sellingPriceMyr ?? 3.5, newCost + 1.5).toFixed(2));
      await page.goto('/settings', { waitUntil: 'networkidle' });
      const card = page.getByTestId('item-settings-card-itm_curry_puff');
      await card.locator('#cost-itm_curry_puff').fill(newCost.toFixed(2));
      await card.locator('#price-itm_curry_puff').fill(newPrice.toFixed(2));
      const patchPromise = page.waitForResponse(
        (res) => res.request().method() === 'PATCH' && res.url().includes('/v1/items/itm_curry_puff'),
      );
      const itemsRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/items') &&
          res.status() === 200,
      );
      await page.getByTestId('save-economics-btn').click();
      expect((await patchPromise).status()).toBe(200);
      await itemsRefresh;

      await clearLocalStorageOnly(page);
      await page.goto('/waste', { waitUntil: 'networkidle' });
      const beforeSecondSummary = await getWasteSummary(page);
      const preSecondTotal = parseMyrText(await page.getByTestId('waste-total-myr').innerText());

      const secondPost = page.waitForResponse(
        (res) =>
          res.request().method() === 'POST' &&
          res.url().includes('/v1/waste-logs') &&
          !res.url().includes('/summary') &&
          res.status() === 201,
      );
      const secondSummaryRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/waste-logs/summary') &&
          res.status() === 200,
      );
      const secondListRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/waste-logs') &&
          !res.url().includes('/summary') &&
          res.status() === 200,
      );
      await page.getByRole('button', { name: 'Curry Puff (Karipap)' }).click();
      await page.getByLabel('Waste quantity units').fill('5');
      await page.getByTestId('submit-waste-btn').click();
      const secondEntry = (await (await secondPost).json()) as { myrLoss: number; kg: number };
      await Promise.all([secondSummaryRefresh, secondListRefresh]);
      expect(secondEntry.myrLoss).toBeGreaterThan(firstEntry.myrLoss);
      expect(secondEntry.kg).toBeGreaterThan(0);

      // Verify authoritative MongoDB summary deltas before and after reload
      const afterSecondSummary = await getWasteSummary(page);
      expect(afterSecondSummary.entryCount).toBe(beforeSecondSummary.entryCount + 1);
      expect(afterSecondSummary.totalMyrLoss).toBeCloseTo(
        beforeSecondSummary.totalMyrLoss + secondEntry.myrLoss,
        2,
      );
      expect(afterSecondSummary.totalKg).toBeCloseTo(
        beforeSecondSummary.totalKg + secondEntry.kg,
        2,
      );

      await clearLocalStorageOnly(page);
      await page.reload({ waitUntil: 'networkidle' });
      const reloadedSummary = await getWasteSummary(page);
      expect(reloadedSummary.entryCount).toBe(beforeSecondSummary.entryCount + 1);
      expect(reloadedSummary.totalMyrLoss).toBeCloseTo(
        beforeSecondSummary.totalMyrLoss + secondEntry.myrLoss,
        2,
      );

      const postReloadTotal = parseMyrText(await page.getByTestId('waste-total-myr').innerText());
      if (
        beforeSecondSummary.entryCount < 50 ||
        Math.abs(postReloadTotal - reloadedSummary.totalMyrLoss) < 0.02
      ) {
        expect(postReloadTotal).toBeCloseTo(preSecondTotal + secondEntry.myrLoss, 2);
      } else {
        expect(postReloadTotal).toBeGreaterThan(0);
      }
    } finally {
      await restoreItemBaseline(page, 'itm_curry_puff', baselineItem);
    }
  });

  // L-T3-05: Slice 5 x Slice 3 — /model-lab promotion updates /how-it-works public model card
  test('L-T3-05 (Slice 5 x Slice 3): /model-lab promotion & gate state reflect in unauthenticated /how-it-works model card', async ({
    page,
    liveRuntimeGuard,
  }) => {
    const modelsRes = await apiRequestJson<LiveModelsApiPayload>(page, 'GET', '/v1/models', {
      role: 'ds_admin',
    });
    const initialChampionId = modelsRes.data.championModelId;
    const championModel = modelsRes.data.versions.find(
      (v) => v.modelVersionId === initialChampionId,
    );
    const qualifyingChallenger = findQualifyingChallenger(modelsRes.data.versions, championModel);
    const fallbackCandidate = modelsRes.data.versions
      .filter((v) => v.modelVersionId !== initialChampionId)
      .sort((a, b) => a.wape - b.wape)[0];
    const candidate = qualifyingChallenger ?? fallbackCandidate;
    expect(candidate).toBeDefined();

    if (!qualifyingChallenger) {
      liveRuntimeGuard.allowedApiErrorStatuses = [422];
    }

    try {
      await page.goto('/model-lab', { waitUntil: 'networkidle' });
      const promotePromise = page.waitForResponse(
        (res) =>
          res.request().method() === 'POST' &&
          res.url().includes(`/v1/models/${candidate!.modelVersionId}/promote`),
      );
      const modelsRefresh = qualifyingChallenger
        ? page.waitForResponse(
            (res) =>
              res.request().method() === 'GET' &&
              /\/v1\/models$/.test(res.url()) &&
              res.status() === 200,
          )
        : null;
      const backtestsRefresh = qualifyingChallenger
        ? page.waitForResponse(
            (res) =>
              res.request().method() === 'GET' &&
              /\/v1\/models\/[^/]+\/backtests$/.test(res.url()) &&
              res.status() === 200,
          )
        : null;
      await page.getByTestId(`promote-btn-${candidate!.modelVersionId}`).click();
      await page.getByRole('button', { name: 'Confirm Promotion' }).click();
      const promoteRes = await promotePromise;

      const expectedChampionId = qualifyingChallenger
        ? qualifyingChallenger.modelVersionId
        : initialChampionId;
      if (qualifyingChallenger) {
        expect(promoteRes.status()).toBe(200);
        await Promise.all([modelsRefresh!, backtestsRefresh!]);
      } else {
        expect(promoteRes.status()).toBe(422);
        const errBody = (await promoteRes.json()) as { code?: string };
        expect(errBody.code).toBe('PROMOTION_GATE_FAILED');
      }
      await expect(page.getByTestId('active-champion-badge')).toContainText(expectedChampionId);

      await clearLocalStorageOnly(page);
      const cardRes = page.waitForResponse(
        (res) => res.request().method() === 'GET' && res.url().includes('/v1/public/model-card'),
      );
      await page.goto('/how-it-works', { waitUntil: 'networkidle' });
      expect((await cardRes).status()).toBe(200);
      await expect(page.locator('main')).toContainText(
        new RegExp(expectedChampionId.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i'),
      );
    } finally {
      await restoreChampionModel(page, initialChampionId);
    }
  });

  // L-T3-06: Feat #12 x Slice 2 — Role switcher supervisor + touch tap targets + offline sync
  test('L-T3-06 (Feat #12 x Slice 2): Supervisor role, >=44px tap targets, zero animations & offline sync on /today', async ({
    page,
    context,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowConsoleErrorsWhileOffline = true;
    liveRuntimeGuard.allowApiErrors = true;

    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await selectRadixOption(page, 'Workspace Role', 'Outlet Supervisor');
    await page.getByRole('button', { name: 'Save Sign-In Profile' }).click();
    await expect(page.getByText(/Profile saved/i)).toBeVisible();

    await warmUpServiceWorker(page, '/today');
    await assertMinTapTargets(page, 44, 'main');
    await assertZeroDecorativeAnimations(page);

    const targetTaskId = 'tsk_out_bangsar_01_itm_kaya_toast_08';
    const initialSnapshot = await capturePrepTaskState(page, targetTaskId, 'out_bangsar_01');
    const toggleBtn = page.getByTestId(`prep-toggle-${targetTaskId}`);

    try {
      await page.route('**/v1/**', (route) => route.abort('internetdisconnected'));
      await context.setOffline(true);

      await toggleBtn.click();
      await expect(page.getByText(/Pending Sync \(1\)/i)).toBeVisible();

      await page.unroute('**/v1/**');
      await context.setOffline(false);

      const syncPatch = page.waitForResponse(
        (res) =>
          res.request().method() === 'PATCH' &&
          res.url().includes(`/v1/prep/tasks/${targetTaskId}`) &&
          res.status() < 300,
      );
      await page.getByRole('button', { name: /Sync Now \(1\)/i }).click();
      await syncPatch;
    } finally {
      await context.setOffline(false).catch(() => undefined);
      await page.unroute('**/v1/**').catch(() => undefined);
      await restorePrepTask(page, targetTaskId, initialSnapshot);
    }
  });

  // L-T4-01: 05:30 MYT Bangsar Kopitiam Supervisor Shift (Wi-Fi Drop, 3 Mutations & Replay Persistence)
  test('L-T4-01: 05:30 MYT Bangsar Kopitiam Supervisor shift survives Wi-Fi drop and replays all mutations to server', async ({
    page,
    context,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowConsoleErrorsWhileOffline = true;
    liveRuntimeGuard.allowApiErrors = true;

    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await selectRadixOption(page, 'Workspace Role', 'Outlet Supervisor');
    await page.getByRole('button', { name: 'Save Sign-In Profile' }).click();
    await expect(page.getByText(/Profile saved/i)).toBeVisible();

    await warmUpServiceWorker(page, '/today');
    await expect(page.getByTestId('online-status-badge')).toContainText(/Online/i);

    const karipapId = 'tsk_out_bangsar_01_itm_curry_puff_08';
    const toastId = 'tsk_out_bangsar_01_itm_kaya_toast_08';
    const nasiId = 'tsk_out_bangsar_01_itm_nasi_lemak_12';

    const karipapSnapshot = await capturePrepTaskState(page, karipapId, 'out_bangsar_01');
    const toastSnapshot = await capturePrepTaskState(page, toastId, 'out_bangsar_01');
    const nasiSnapshot = await capturePrepTaskState(page, nasiId, 'out_bangsar_01');

    const initKaripapPressed = (await page.getByTestId(`prep-toggle-${karipapId}`).getAttribute('aria-pressed')) === 'true';
    const initToastQty = Number.parseInt(await page.getByTestId(`prep-qty-${toastId}`).innerText(), 10);
    const initNasiPressed = (await page.getByTestId(`prep-toggle-${nasiId}`).getAttribute('aria-pressed')) === 'true';

    try {
      // 1. Online checkoff before Wi-Fi drops
      const onlinePatch = page.waitForResponse(
        (res) => res.request().method() === 'PATCH' && res.url().includes(`/v1/prep/tasks/${karipapId}`),
      );
      await page.getByTestId(`prep-toggle-${karipapId}`).click();
      expect((await onlinePatch).status()).toBeLessThan(300);

      // 2. Drop Wi-Fi & reload offline
      await page.route('**/v1/**', (route) => route.abort('internetdisconnected'));
      await context.setOffline(true);
      await page.reload({ waitUntil: 'domcontentloaded' });
      await expect(page.getByTestId('online-status-badge')).toContainText(/Offline/i);

      // 3. Perform 2 offline mutations (stepper + toggle)
      await page.getByRole('button', { name: 'Increase Kaya Butter Toast at 08:00 MYT' }).click();
      const offlineToastQty = Number.parseInt(await page.getByTestId(`prep-qty-${toastId}`).innerText(), 10);
      expect(offlineToastQty).toBeGreaterThan(initToastQty);

      await page.getByTestId(`prep-toggle-${nasiId}`).click();
      await expect(page.getByText(/Pending Sync \(2\)/i)).toBeVisible();

      // 4. Reconnect & sync all queued mutations
      await page.unroute('**/v1/**');
      await context.setOffline(false);
      // Await both replayed PATCH mutations and the /today invalidation refetch before clearing storage
      const syncToastPatch = page.waitForResponse(
        (res) =>
          res.request().method() === 'PATCH' &&
          res.url().includes(`/v1/prep/tasks/${toastId}`) &&
          res.status() < 300,
      );
      const syncNasiPatch = page.waitForResponse(
        (res) =>
          res.request().method() === 'PATCH' &&
          res.url().includes(`/v1/prep/tasks/${nasiId}`) &&
          res.status() < 300,
      );
      const syncTodayRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/prep/today') &&
          res.status() === 200,
      );
      await page.getByRole('button', { name: /Sync Now \(2\)/i }).click();
      await Promise.all([syncToastPatch, syncNasiPatch, syncTodayRefresh]);
      await expect(page.getByText(/Pending Sync/i)).toHaveCount(0);

      // 5. Clear browser storage & reload -> all 3 mutations persist from MongoDB/Redis
      await clearLocalStorageOnly(page);
      await page.reload({ waitUntil: 'networkidle' });
      await expect(page.getByTestId(`prep-toggle-${karipapId}`)).toHaveAttribute(
        'aria-pressed',
        initKaripapPressed ? 'false' : 'true',
      );
      await expect(page.getByTestId(`prep-qty-${toastId}`)).toContainText(`${offlineToastQty}`);
      await expect(page.getByTestId(`prep-toggle-${nasiId}`)).toHaveAttribute(
        'aria-pressed',
        initNasiPressed ? 'false' : 'true',
      );
    } finally {
      await context.setOffline(false).catch(() => undefined);
      await page.unroute('**/v1/**').catch(() => undefined);
      await restorePrepTask(page, karipapId, karipapSnapshot);
      await restorePrepTask(page, toastId, toastSnapshot);
      await restorePrepTask(page, nasiId, nasiSnapshot);
    }
  });

  // L-T4-02: HQ Ops Weekly Review Across Kelantan FRI_SAT (out_kb_04) vs WPKL SAT_SUN (out_bangsar_01)
  test('L-T4-02: HQ Ops weekly review compares WPKL SAT_SUN vs Kelantan FRI_SAT across /forecasts and /today', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await selectRadixOption(page, 'Workspace Role', 'HQ Ops Manager');
    await page.getByRole('button', { name: 'Save Sign-In Profile' }).click();
    await expect(page.getByText(/Profile saved/i)).toBeVisible();

    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await page.getByRole('tab', { name: '7d (168)' }).click();
    const wpklSig = await assertVisxFanChart(page, { requireLastWeekLabel: true });
    await assertTanStackGridCapabilities(page, { expectVirtualSubsetMinTotal: 168 });

    // Switch to Kota Bharu Central (FRI_SAT, Group A) and await live forecast fetch before asserting chart
    const kbFcPromise = page.waitForResponse(
      (res) =>
        res.request().method() === 'GET' &&
        res.url().includes('/v1/forecasts') &&
        !res.url().includes('/grid') &&
        res.url().includes('outletId=out_kb_04') &&
        res.status() === 200,
    );
    await selectRadixOption(page, 'Select Forecast Outlet', /Kota Bharu Central/i);
    await kbFcPromise;
    await expect(page.locator('main')).toContainText(/FRI_SAT/i);
    const kbSig = await assertVisxFanChart(page, { requireLastWeekLabel: true });
    expect(kbSig.pathSignature).not.toEqual(wpklSig.pathSignature);

    await page.goto('/today', { waitUntil: 'networkidle' });
    // Await live /v1/prep/today fetch for out_kb_04 so initialData does not race assertZeroDecorativeAnimations
    const kbPrepPromise = page.waitForResponse(
      (res) =>
        res.request().method() === 'GET' &&
        res.url().includes('/v1/prep/today') &&
        res.url().includes('outletId=out_kb_04') &&
        res.status() === 200,
    );
    await selectRadixOption(page, 'Select Outlet for Prep List', /Kota Bharu Central/i);
    await kbPrepPromise;
    await expect(page.locator('[data-testid^="prep-card-tsk_out_kb_04_"]').first()).toBeVisible();
    await assertZeroDecorativeAnimations(page);
  });

  // L-T4-03: 22:00 MYT Closing Waste Audit & Margin Re-Calibration
  test('L-T4-03: 22:00 MYT closing Teh Tarik waste audit & /settings cost re-calibration persist on server', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    const baselineTeh = await captureItemBaseline(page, 'itm_teh_tarik');

    try {
      await page.goto('/waste', { waitUntil: 'networkidle' });
      const beforeSummary = await getWasteSummary(page);
      const beforeTotal = parseMyrText(await page.getByTestId('waste-total-myr').innerText());
      const beforeKg = parseKgText(await page.getByTestId('waste-total-kg').innerText());

      const wastePost = page.waitForResponse(
        (res) =>
          res.request().method() === 'POST' &&
          res.url().includes('/v1/waste-logs') &&
          !res.url().includes('/summary') &&
          res.status() === 201,
      );
      // Await post-mutation invalidation refetches so navigating to /settings never aborts them
      const wasteSummaryRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/waste-logs/summary') &&
          res.status() === 200,
      );
      const wasteListRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/waste-logs') &&
          !res.url().includes('/summary') &&
          res.status() === 200,
      );
      await page.getByRole('button', { name: 'Teh Tarik' }).click();
      await page.getByLabel('Waste quantity units').fill('8');
      await page.getByRole('button', { name: 'End-of-day unsold' }).click();
      await page.getByLabel('Optional waste note').fill('Rainy evening');
      await page.getByTestId('submit-waste-btn').click();

      const logged = (await (await wastePost).json()) as { myrLoss: number; kg: number };
      await Promise.all([wasteSummaryRefresh, wasteListRefresh]);
      expect(logged.myrLoss).toBeGreaterThan(0);
      expect(logged.kg).toBeGreaterThan(0);

      // Verify authoritative MongoDB summary deltas independent of limit=50 pagination
      const afterSummary = await getWasteSummary(page);
      expect(afterSummary.entryCount).toBe(beforeSummary.entryCount + 1);
      expect(afterSummary.totalMyrLoss).toBeCloseTo(
        beforeSummary.totalMyrLoss + logged.myrLoss,
        2,
      );
      expect(afterSummary.totalKg).toBeCloseTo(beforeSummary.totalKg + logged.kg, 2);

      await expect(page.getByTestId('waste-bar-chart-svg')).toBeVisible();
      const afterUiMyr = parseMyrText(await page.getByTestId('waste-total-myr').innerText());
      const afterUiKg = parseKgText(await page.getByTestId('waste-total-kg').innerText());
      if (beforeSummary.entryCount < 50 || Math.abs(afterUiMyr - afterSummary.totalMyrLoss) < 0.02) {
        expect(afterUiMyr).toBeCloseTo(beforeTotal + logged.myrLoss, 2);
        expect(afterUiKg).toBeCloseTo(beforeKg + logged.kg, 2);
      } else {
        expect(afterUiMyr).toBeGreaterThan(0);
        expect(afterUiKg).toBeGreaterThan(0);
      }

      // Update Teh Tarik cost in /settings and verify /forecasts CR updates on server
      const updatedCost = Number(((baselineTeh?.unitCostMyr ?? 0.9) + 0.5).toFixed(2));
      const updatedPrice = Number(Math.max(baselineTeh?.sellingPriceMyr ?? 3.8, updatedCost + 1.0).toFixed(2));
      const expectedCr = ((updatedPrice - updatedCost) / (updatedPrice - updatedCost + updatedCost)).toFixed(4);

      await page.goto('/settings', { waitUntil: 'networkidle' });
      const tehCard = page.getByTestId('item-settings-card-itm_teh_tarik');
      await tehCard.locator('#cost-itm_teh_tarik').fill(updatedCost.toFixed(2));
      await tehCard.locator('#price-itm_teh_tarik').fill(updatedPrice.toFixed(2));
      const patchPromise = page.waitForResponse(
        (res) => res.request().method() === 'PATCH' && res.url().includes('/v1/items/itm_teh_tarik'),
      );
      // Await settings query invalidation refetches before clearing storage
      const itemsRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/items') &&
          res.status() === 200,
      );
      const outletsRefresh = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/outlets') &&
          res.status() === 200,
      );
      await page.getByTestId('save-economics-btn').click();
      expect((await patchPromise).status()).toBe(200);
      await Promise.all([itemsRefresh, outletsRefresh]);

      await clearLocalStorageOnly(page);
      await page.goto('/forecasts', { waitUntil: 'networkidle' });
      const tehFcPromise = page.waitForResponse(
        (res) =>
          res.request().method() === 'GET' &&
          res.url().includes('/v1/forecasts') &&
          !res.url().includes('/grid') &&
          res.url().includes('itemId=itm_teh_tarik') &&
          res.status() === 200,
      );
      await selectRadixOption(page, 'Select Forecast Menu Item', /Teh Tarik/i);
      await tehFcPromise;
      await expect(page.getByTestId('forecast-cr-value')).toHaveText(expectedCr);
    } finally {
      await restoreItemBaseline(page, 'itm_teh_tarik', baselineTeh);
    }
  });

  // L-T4-04: DS Admin Rolling-Origin Audit, Champion Promotion & Public Showcase Sync
  test('L-T4-04: DS Admin audits 8-fold backtest/drift, tests promotion/gate & verifies /forecasts + /how-it-works', async ({
    page,
    liveRuntimeGuard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await selectRadixOption(page, 'Workspace Role', 'Data Scientist / Admin');
    await page.getByRole('button', { name: 'Save Sign-In Profile' }).click();
    await expect(page.getByText(/Profile saved/i)).toBeVisible();

    const modelsRes = await apiRequestJson<LiveModelsApiPayload>(page, 'GET', '/v1/models', {
      role: 'ds_admin',
    });
    const initialChampionId = modelsRes.data.championModelId;
    const championModel = modelsRes.data.versions.find(
      (v) => v.modelVersionId === initialChampionId,
    );
    const qualifyingChallenger = findQualifyingChallenger(modelsRes.data.versions, championModel);
    const fallbackCandidate = modelsRes.data.versions
      .filter((v) => v.modelVersionId !== initialChampionId)
      .sort((a, b) => a.wape - b.wape)[0];
    const candidate = qualifyingChallenger ?? fallbackCandidate;
    expect(candidate).toBeDefined();

    if (!qualifyingChallenger) {
      liveRuntimeGuard.allowedApiErrorStatuses = [422];
    }

    try {
      await page.goto('/model-lab', { waitUntil: 'networkidle' });
      await expect(page.getByTestId('backtest-chart-svg')).toBeVisible();
      await expect(page.getByTestId('drift-chart-svg')).toBeVisible();

      // Toggle all metric & drift inspection modes
      await page.getByRole('button', { name: 'Backtest: Pinball Loss' }).click();
      await page.getByRole('button', { name: 'Drift: Coverage' }).click();
      await page.getByRole('button', { name: 'Drift: PSI' }).click();

      // Cancel once safely, then test promotion / gate check
      await page.getByTestId(`promote-btn-${candidate!.modelVersionId}`).click();
      await page.getByRole('button', { name: 'Cancel' }).click();
      await expect(page.getByTestId('active-champion-badge')).toContainText(initialChampionId);

      const promotePromise = page.waitForResponse(
        (res) =>
          res.request().method() === 'POST' &&
          res.url().includes(`/v1/models/${candidate!.modelVersionId}/promote`),
      );
      const modelsRefresh = qualifyingChallenger
        ? page.waitForResponse(
            (res) =>
              res.request().method() === 'GET' &&
              /\/v1\/models$/.test(res.url()) &&
              res.status() === 200,
          )
        : null;
      const backtestsRefresh = qualifyingChallenger
        ? page.waitForResponse(
            (res) =>
              res.request().method() === 'GET' &&
              /\/v1\/models\/[^/]+\/backtests$/.test(res.url()) &&
              res.status() === 200,
          )
        : null;
      await page.getByTestId(`promote-btn-${candidate!.modelVersionId}`).click();
      await page.getByRole('button', { name: 'Confirm Promotion' }).click();
      const promoteRes = await promotePromise;

      const expectedChampionId = qualifyingChallenger
        ? qualifyingChallenger.modelVersionId
        : initialChampionId;
      if (qualifyingChallenger) {
        expect(promoteRes.status()).toBe(200);
        await Promise.all([modelsRefresh!, backtestsRefresh!]);
      } else {
        expect(promoteRes.status()).toBe(422);
        const errBody = (await promoteRes.json()) as { code?: string };
        expect(errBody.code).toBe('PROMOTION_GATE_FAILED');
      }
      await expect(page.getByTestId('active-champion-badge')).toContainText(expectedChampionId);

      await clearLocalStorageOnly(page);
      await page.goto('/forecasts', { waitUntil: 'networkidle' });
      await expect(page.locator('main')).toContainText(expectedChampionId);

      await page.goto('/how-it-works', { waitUntil: 'networkidle' });
      await expect(page.locator('main')).toContainText(
        new RegExp(expectedChampionId.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i'),
      );
    } finally {
      await restoreChampionModel(page, initialChampionId);
    }
  });
});
