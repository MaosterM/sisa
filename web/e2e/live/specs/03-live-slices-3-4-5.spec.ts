// Live browser E2E specs for Slices 3 (/model-lab), 4 (/waste & /settings), and 5 (public routes)
import { assertVisxFanChart } from '../../helpers/assertions';
import {
  apiRequestJson,
  captureApiRequests,
  captureItemBaseline,
  clearLocalStorageOnly,
  expect,
  findQualifyingChallenger,
  getWasteSummary,
  type LiveModelsApiPayload,
  loginInBrowser,
  parseKgText,
  parseMyrText,
  resetClientAndSw,
  restoreChampionModel,
  restoreItemBaseline,
  selectRadixOption,
  test,
} from '../fixtures/live-context';

test.describe('03 — Live Vertical Slices 3, 4 & 5 (Model Lab, Waste/Settings & Public Routes)', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientAndSw(page);
  });

  // L-T1-09: Slice 3 — /model-lab backtest/drift telemetry & challenger promotion / gate persistence
  test('L-T1-09: /model-lab renders live backtests/drift and enforces promotion & persistence across storage clear', async ({
    page,
    liveRuntimeGuard,
  }) => {
    await loginInBrowser(page, 'ds_admin');

    const modelsPromise = page.waitForResponse(
      (res) => res.request().method() === 'GET' && res.url().endsWith('/v1/models') && res.status() === 200,
    );
    await page.goto('/model-lab', { waitUntil: 'networkidle' });
    const modelsRes = await modelsPromise;
    const modelsData = (await modelsRes.json()) as LiveModelsApiPayload;

    const initialChampionId = modelsData.championModelId;
    expect(initialChampionId).toBeTruthy();
    await expect(page.getByTestId('active-champion-badge')).toContainText(initialChampionId);

    // Verify charts & multi-stage model comparison table
    await expect(page.getByTestId('backtest-chart-svg')).toBeVisible();
    await expect(page.getByTestId('drift-chart-svg')).toBeVisible();
    const tableText = await page.locator('main table').first().innerText();
    expect(tableText).toMatch(/SeasonalNaive|seasonal_naive/i);
    expect(tableText).toMatch(/LightGBM|lgbm_quantile/i);

    const championModel = modelsData.versions.find((v) => v.modelVersionId === initialChampionId);
    const qualifyingChallenger = findQualifyingChallenger(modelsData.versions, championModel);
    const fallbackCandidate = modelsData.versions
      .filter((v) => v.modelVersionId !== initialChampionId)
      .sort((a, b) => a.wape - b.wape)[0];
    const targetCandidate = qualifyingChallenger ?? fallbackCandidate;
    expect(targetCandidate).toBeDefined();

    if (!qualifyingChallenger) {
      liveRuntimeGuard.allowedApiErrorStatuses = [422];
    }

    try {
      const promotePromise = page.waitForResponse(
        (res) =>
          res.request().method() === 'POST' &&
          res.url().includes(`/v1/models/${targetCandidate!.modelVersionId}/promote`),
      );
      await page.getByTestId(`promote-btn-${targetCandidate!.modelVersionId}`).click();
      await expect(page.getByRole('alertdialog')).toBeVisible();
      await page.getByRole('button', { name: 'Confirm Promotion' }).click();

      const promoteRes = await promotePromise;
      const expectedChampionId = qualifyingChallenger
        ? qualifyingChallenger.modelVersionId
        : initialChampionId;

      if (qualifyingChallenger) {
        expect(promoteRes.status()).toBe(200);
      } else {
        expect(promoteRes.status()).toBe(422);
        const errBody = (await promoteRes.json()) as { code?: string };
        expect(errBody.code).toBe('PROMOTION_GATE_FAILED');
      }

      await expect(page.getByTestId('active-champion-badge')).toContainText(expectedChampionId);

      // Clear localStorage only & reload to verify MongoDB/Redis authoritative champion state
      await clearLocalStorageOnly(page);
      await page.reload({ waitUntil: 'networkidle' });
      await expect(page.getByTestId('active-champion-badge')).toContainText(expectedChampionId);
    } finally {
      await restoreChampionModel(page, initialChampionId);
    }
  });

  // L-T1-10: Slice 4 — /waste log creation computes server myrLoss & updates summary across reload
  test('L-T1-10: /waste submits POST /v1/waste-logs with server myrLoss and persists summary in MongoDB', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await loginInBrowser(page, 'hq_ops');
    await page.goto('/waste', { waitUntil: 'networkidle' });

    const beforeSummary = await getWasteSummary(page);
    const baselineMyr = parseMyrText(await page.getByTestId('waste-total-myr').innerText());
    const baselineKg = parseKgText(await page.getByTestId('waste-total-kg').innerText());
    // Capture UI ledger count (unfiltered limit=200) separately from 7-day /summary entryCount
    const baselineCount = Number.parseInt(await page.getByTestId('waste-entry-count').innerText(), 10);

    const postWastePromise = page.waitForResponse(
      (res) =>
        res.request().method() === 'POST' &&
        res.url().includes('/v1/waste-logs') &&
        !res.url().includes('/summary') &&
        res.status() === 201,
    );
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

    await page.getByRole('button', { name: 'Curry Puff (Karipap)' }).click();
    await page.getByLabel('Waste quantity units').fill('10');
    await page.getByRole('button', { name: 'Over-prepped' }).click();
    await page.getByTestId('submit-waste-btn').click();

    const createdRes = await postWastePromise;
    const createdEntry = (await createdRes.json()) as { myrLoss: number; kg: number; qtyUnits: number };
    await Promise.all([wasteSummaryRefresh, wasteListRefresh]);
    expect(createdEntry.qtyUnits).toBe(10);
    expect(createdEntry.myrLoss).toBeGreaterThan(0);
    expect(createdEntry.kg).toBeGreaterThan(0);

    // Assert authoritative MongoDB summary deltas (immune to GET /v1/waste-logs limit=200 pagination)
    const afterSummary = await getWasteSummary(page);
    expect(afterSummary.entryCount).toBe(beforeSummary.entryCount + 1);
    expect(afterSummary.totalMyrLoss).toBeCloseTo(
      beforeSummary.totalMyrLoss + createdEntry.myrLoss,
      2,
    );
    expect(afterSummary.totalKg).toBeCloseTo(beforeSummary.totalKg + createdEntry.kg, 2);

    const expectedUiMyr = Number((baselineMyr + createdEntry.myrLoss).toFixed(2));
    const expectedUiKg = Number((baselineKg + createdEntry.kg).toFixed(2));
    const liveUiMyr = parseMyrText(await page.getByTestId('waste-total-myr').innerText());
    const liveUiKg = parseKgText(await page.getByTestId('waste-total-kg').innerText());
    if (baselineCount < 200) {
      expect(liveUiMyr).toBeCloseTo(expectedUiMyr, 2);
      expect(liveUiKg).toBeCloseTo(expectedUiKg, 2);
    }

    // Clear browser storage only & reload to verify MongoDB persistence
    await clearLocalStorageOnly(page);
    await page.reload({ waitUntil: 'networkidle' });

    const reloadedSummary = await getWasteSummary(page);
    expect(reloadedSummary.entryCount).toBe(beforeSummary.entryCount + 1);
    expect(reloadedSummary.totalMyrLoss).toBeCloseTo(
      beforeSummary.totalMyrLoss + createdEntry.myrLoss,
      2,
    );
    expect(reloadedSummary.totalKg).toBeCloseTo(beforeSummary.totalKg + createdEntry.kg, 2);

    const reloadedUiMyr = parseMyrText(await page.getByTestId('waste-total-myr').innerText());
    const reloadedUiKg = parseKgText(await page.getByTestId('waste-total-kg').innerText());
    if (baselineCount < 200) {
      await expect(page.getByTestId('waste-entry-count')).toHaveText(`${baselineCount + 1}`);
      expect(reloadedUiMyr).toBeCloseTo(expectedUiMyr, 2);
      expect(reloadedUiKg).toBeCloseTo(expectedUiKg, 2);
    } else {
      expect(reloadedUiMyr).toBeGreaterThan(0);
      expect(reloadedUiKg).toBeGreaterThan(0);
    }
  });

  // L-T1-11: Slice 4 — /settings Cu/Co update re-projects /forecasts CR and /today Target Q*
  test('L-T1-11: /settings Cu/Co edit updates PATCH /v1/items and re-projects /forecasts CR & /today Q*', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await loginInBrowser(page, 'hq_ops');
    const baselineItem = await captureItemBaseline(page, 'itm_curry_puff');

    try {
      await page.goto('/settings', { waitUntil: 'networkidle' });
      const card = page.getByTestId('item-settings-card-itm_curry_puff');
      await card.locator('#cost-itm_curry_puff').fill('2.50');
      await card.locator('#price-itm_curry_puff').fill('3.00');
      await expect(card.getByTestId('item-cr-itm_curry_puff')).toHaveText('CR 0.1667');

      const patchPromise = page.waitForResponse(
        (res) =>
          res.request().method() === 'PATCH' &&
          res.url().includes('/v1/items/itm_curry_puff') &&
          res.status() === 200,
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
      await patchPromise;
      await Promise.all([itemsRefresh, outletsRefresh]);

      // Clear localStorage only so /forecasts and /today hydrate strictly from server
      await clearLocalStorageOnly(page);
      await page.goto('/forecasts', { waitUntil: 'networkidle' });
      await selectRadixOption(page, 'Select Forecast Menu Item', /Curry Puff/i);
      await expect(page.getByTestId('forecast-cr-value')).toHaveText('0.1667');

      await page.goto('/today', { waitUntil: 'networkidle' });
      const karipapPrepCard = page.getByTestId('prep-card-tsk_out_bangsar_01_itm_curry_puff_08');
      await expect(karipapPrepCard).toContainText(/CR\s+0\.167/);

      // Low CR (0.1667 < 0.50) must shift Target Q* below or equal to P50
      const cardText = await karipapPrepCard.innerText();
      const qMatch = cardText.match(/Target Q\*:\s*(\d+)/i);
      const p50Match = cardText.match(/P50\s+(\d+)/i);
      expect(qMatch).not.toBeNull();
      expect(p50Match).not.toBeNull();
      expect(Number(qMatch![1])).toBeLessThanOrEqual(Number(p50Match![1]));
    } finally {
      await restoreItemBaseline(page, 'itm_curry_puff', baselineItem);
    }
  });

  // L-T1-12: Slice 5 — Public / and /how-it-works load live /v1/public/* data without auth headers
  test('L-T1-12: Unauthenticated / and /how-it-works fetch /v1/public/* without X-Sisa-Chain-Id headers', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    const capture = captureApiRequests(page, /\/v1\/public\//);
    try {
      await page.goto('/', { waitUntil: 'networkidle' });
      await assertVisxFanChart(page, { requireLastWeekLabel: false });

      await page.goto('/how-it-works', { waitUntil: 'networkidle' });
      await expect(page.locator('main')).toContainText(/SeasonalNaive/i);
      await expect(page.locator('main')).toContainText(/LightGBM/i);
      await expect(page.locator('main')).toContainText(/WAPE/i);

      const sampleCalls = capture.requests.filter((r) => r.pathname.includes('/v1/public/sample-forecast'));
      const cardCalls = capture.requests.filter((r) => r.pathname.includes('/v1/public/model-card'));
      expect(sampleCalls.length).toBeGreaterThanOrEqual(1);
      expect(cardCalls.length).toBeGreaterThanOrEqual(1);

      for (const req of [...sampleCalls, ...cardCalls]) {
        expect(req.status).toBe(200);
        expect(req.headers['x-sisa-chain-id']).toBeUndefined();
        expect(req.headers['authorization']).toBeUndefined();
      }
    } finally {
      capture.stop();
    }
  });

  // L-T1-13: Slice 5 — /pricing MYR tiers + ROI estimator & offline fallback on public routes
  test('L-T1-13: /pricing displays MYR ROI estimator and public routes remain resilient when /v1/public/* is unreachable', async ({
    page,
    context,
    liveRuntimeGuard,
  }) => {
    await page.goto('/pricing', { waitUntil: 'networkidle' });
    await expect(page.locator('main')).toContainText(/RM\s*189/);
    await expect(page.locator('main')).toContainText(/RM\s*149/);
    await expect(page.locator('main')).toContainText(/RM\s*119/);

    const beforeText = await page.locator('main').innerText();
    await page.getByRole('button', { name: 'Increase outlets' }).click();
    expect(await page.locator('main').innerText()).not.toEqual(beforeText);

    // Warm public routes then simulate unreachable public API
    await page.goto('/', { waitUntil: 'networkidle' });
    await page.goto('/how-it-works', { waitUntil: 'networkidle' });

    liveRuntimeGuard.allowApiErrors = true;
    liveRuntimeGuard.allowConsoleErrorsWhileOffline = true;
    await page.route('**/v1/public/**', (route) => route.abort('internetdisconnected'));
    await context.setOffline(true);

    await page.goto('/', { waitUntil: 'domcontentloaded' });
    await expect(page.getByTestId('quantile-fan-chart-svg')).toBeVisible();
    await page.goto('/how-it-works', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('main')).toContainText(/WAPE/i);

    await context.setOffline(false);
    await page.unroute('**/v1/public/**');
  });

  // L-T2-08: Slice 3 — Cancel promotion leaves champion untouched & gate failure is handled cleanly
  test('L-T2-08: /model-lab Cancel guard sends zero promote POSTs and gate-rejected promotion handles 400/422 cleanly', async ({
    page,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowedApiErrorStatuses = [400, 422];
    await loginInBrowser(page, 'ds_admin');
    const modelsRes = await apiRequestJson<LiveModelsApiPayload>(page, 'GET', '/v1/models', {
      role: 'ds_admin',
    });
    const initialChampionId = modelsRes.data.championModelId;

    await page.goto('/model-lab', { waitUntil: 'networkidle' });
    const nonChamp = modelsRes.data.versions.find((v) => v.modelVersionId !== initialChampionId);
    expect(nonChamp).toBeDefined();

    let promotePostCount = 0;
    page.on('request', (req) => {
      if (req.method() === 'POST' && req.url().includes('/promote')) {
        promotePostCount += 1;
      }
    });

    try {
      await page.getByTestId(`promote-btn-${nonChamp!.modelVersionId}`).click();
      await expect(page.getByRole('alertdialog')).toBeVisible();
      await page.getByRole('button', { name: 'Cancel' }).click();
      await expect(page.getByRole('alertdialog')).toHaveCount(0);
      expect(promotePostCount).toBe(0);

      await page.reload({ waitUntil: 'networkidle' });
      await expect(page.getByTestId('active-champion-badge')).toContainText(initialChampionId);

      // Probe backend promotion gate guard directly with seasonal_naive when it is not champion
      const baselineModel = modelsRes.data.versions.find(
        (v) => v.algorithm === 'seasonal_naive' && v.modelVersionId !== initialChampionId,
      );
      if (baselineModel) {
        const gateRes = await apiRequestJson(
          page,
          'POST',
          `/v1/models/${baselineModel.modelVersionId}/promote`,
          { role: 'ds_admin', body: {} },
        );
        expect([200, 400, 422]).toContain(gateRes.status);
      }
    } finally {
      await restoreChampionModel(page, initialChampionId);
    }
  });

  // L-T2-09: Slice 4 — Cu <= 0 and Co <= 0 economics guardrails on /settings & /forecasts
  test('L-T2-09: /settings enforces Cu<=0 (CR=0.5000) and Co<=0 floor without NaN across /forecasts', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await loginInBrowser(page, 'hq_ops');
    const baselineItem = await captureItemBaseline(page, 'itm_curry_puff');

    try {
      await page.goto('/settings', { waitUntil: 'networkidle' });
      const card = page.getByTestId('item-settings-card-itm_curry_puff');
      const priceInput = card.locator('#price-itm_curry_puff');
      const costInput = card.locator('#cost-itm_curry_puff');

      await costInput.fill('1.10');
      await priceInput.fill('1.00');
      await expect(card.getByRole('alert')).toContainText(/Cu <= 0/i);
      await expect(card.getByTestId('item-cr-itm_curry_puff')).toHaveText('CR 0.5000');

      const patchResPromise = page.waitForResponse(
        (res) => res.request().method() === 'PATCH' && res.url().includes('/v1/items/itm_curry_puff'),
      );
      await page.getByTestId('save-economics-btn').click();
      expect((await patchResPromise).status()).toBe(200);

      await clearLocalStorageOnly(page);
      await page.goto('/forecasts', { waitUntil: 'networkidle' });
      await selectRadixOption(page, 'Select Forecast Menu Item', /Curry Puff/i);
      await expect(page.getByTestId('forecast-cr-value')).toHaveText('0.5000');
      const mainText = await page.locator('main').innerText();
      expect(mainText).not.toMatch(/NaN|\+-/);

      // Check Co <= 0 guardrail in UI
      await page.goto('/settings', { waitUntil: 'networkidle' });
      const cardAfter = page.getByTestId('item-settings-card-itm_curry_puff');
      await cardAfter.locator('#price-itm_curry_puff').fill('3.50');
      await cardAfter.locator('#cost-itm_curry_puff').fill('-1');
      await expect(cardAfter).toContainText(/Overage Cost Floored \(Co <= 0\)/i);
      expect(await cardAfter.getByTestId('item-cr-itm_curry_puff').innerText()).not.toMatch(/NaN|Infinity/i);
    } finally {
      await restoreItemBaseline(page, 'itm_curry_puff', baselineItem);
    }
  });

  // L-T2-10: Slice 4 — Negative/zero waste quantity clamping & empty-outlet filter resilience
  test('L-T2-10: /waste clamps negative/zero qty with disabled submit and renders clean empty-outlet state without NaN', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await loginInBrowser(page, 'hq_ops');
    // Ensure out_kb_04 yields an empty ledger regardless of client-side or server-side outlet filtering
    await page.route('**/v1/waste-logs*', async (route) => {
      const req = route.request();
      if (req.method() === 'GET') {
        const url = req.url();
        if (url.includes('/summary') && url.includes('outletId=out_kb_04')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              totalKg: 0,
              totalMyrLoss: 0,
              estimatedSavingsMyr: 0,
              avoidedStockoutCount: 0,
              entryCount: 0,
              byReason: {},
              byDay: [],
            }),
          });
          return;
        }
        if (!url.includes('/summary') && url.includes('outletId=out_kb_04')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              items: [],
              pageInfo: { nextCursor: null, hasMore: false, limit: 50 },
            }),
          });
          return;
        }
        if (!url.includes('/summary')) {
          const upstream = await route.fetch();
          const payload = (await upstream.json()) as {
            items?: Array<{ outletId?: string }>;
            pageInfo?: Record<string, unknown>;
          };
          const filtered = Array.isArray(payload.items)
            ? payload.items.filter((row) => row.outletId !== 'out_kb_04')
            : [];
          await route.fulfill({
            status: upstream.status(),
            contentType: 'application/json',
            body: JSON.stringify({ ...payload, items: filtered }),
          });
          return;
        }
      }
      await route.continue();
    });

    await page.goto('/waste', { waitUntil: 'networkidle' });

    const qtyInput = page.getByLabel('Waste quantity units');
    const submitBtn = page.getByTestId('submit-waste-btn');
    let postWasteSent = 0;
    page.on('request', (req) => {
      if (req.method() === 'POST' && req.url().includes('/v1/waste-logs')) {
        postWasteSent += 1;
      }
    });

    for (const invalidVal of ['-5', '0']) {
      await qtyInput.fill(invalidVal);
      await expect(qtyInput).toHaveValue('0');
      await expect(submitBtn).toBeDisabled();
    }
    expect(postWasteSent).toBe(0);

    try {
      await selectRadixOption(page, 'Filter Waste by Outlet', /Kota Bharu Central/i);
      await expect(page.getByText('No waste entries recorded for the selected filter.')).toBeVisible();
      await expect(page.getByTestId('waste-bar-chart-svg')).toHaveCount(0);
      await expect(page.getByTestId('waste-entry-count')).toHaveText('0');
      await expect(page.locator('main')).toContainText(/Waste Ledger \(0 Entries\)/i);
      await expect(page.locator('main')).toContainText(/No waste log entries match the current outlet filter\./i);
      expect(await page.locator('main').innerText()).not.toMatch(/NaN|undefined/i);
    } finally {
      await page.unroute('**/v1/waste-logs*');
    }
  });
});
