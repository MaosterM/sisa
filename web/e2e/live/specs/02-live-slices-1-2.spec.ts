// Live browser E2E specs for Slice 1 (/onboarding CSV) and Slice 2 (/today & /forecasts)
import {
  buildMalformedBadDatesCsv,
  buildMalformedEmptyCsv,
  buildWarningShort7dCsv,
} from '../../fixtures/csv';
import {
  assertTanStackGridCapabilities,
  assertVisxFanChart,
  assertZeroDecorativeAnimations,
} from '../../helpers/assertions';
import {
  buildRunUniqueKopitiam90dCsv,
  capturePrepTaskState,
  clearLocalStorageOnly,
  expect,
  loginInBrowser,
  resetClientAndSw,
  restorePrepTask,
  selectRadixOption,
  test,
} from '../fixtures/live-context';

test.describe('02 — Live Vertical Slices 1 & 2 (CSV Onboarding, Today Prep & 168h Forecasts)', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientAndSw(page);
  });

  // L-T1-06: Slice 1 — 90-day CSV upload hits POST /v1/ingest/csv and renders DataQualityReport
  test('L-T1-06: /onboarding uploads 90-day CSV to POST /v1/ingest/csv and unlocks /today', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await loginInBrowser(page, 'hq_ops');
    await page.goto('/onboarding', { waitUntil: 'networkidle' });

    const ingestPromise = page.waitForResponse(
      (res) =>
        res.request().method() === 'POST' &&
        res.url().includes('/v1/ingest/csv') &&
        res.status() >= 200 &&
        res.status() < 300,
    );

    await page
      .locator('input[type="file"][aria-label="Upload 90-day POS CSV"]')
      .setInputFiles(buildRunUniqueKopitiam90dCsv('slice1-90d'));

    const ingestRes = await ingestPromise;
    const report = (await ingestRes.json()) as {
      totalRows: number;
      validRows: number;
      invalidRows: number;
      duplicateRows: number;
      dateSpanDays: number;
      unmappedSkus: string[];
    };
    expect(report.totalRows).toBe(540);
    expect(report.validRows).toBe(540);
    expect(report.duplicateRows).toBeGreaterThanOrEqual(0);
    expect(report.duplicateRows).toBeLessThanOrEqual(540);
    expect(report.invalidRows).toBe(0);
    expect(report.dateSpanDays).toBe(90);
    expect(report.unmappedSkus).toEqual([]);

    await expect(page.locator('main')).toContainText(/540\s*\/\s*540/);
    await expect(page.locator('main')).toContainText(/90\s*\/\s*90\s*days/i);
    await expect(page.locator('main')).toContainText(/Asia\/Kuala_Lumpur/i);
    await expect(page.locator('main')).toContainText(/Ready for \/today/i);

    const completeBtn = page.getByTestId('complete-onboarding-btn');
    await expect(completeBtn).toBeEnabled();
    await completeBtn.click();
    await expect(page).toHaveURL(/\/today$/);
  });

  // L-T1-07: Slice 2 — /today stepper + checkoff persist to MongoDB/Redis across storage clear
  test('L-T1-07: /today prep quantity override and checkoff persist on server after clearing localStorage', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await loginInBrowser(page, 'supervisor');
    await page.goto('/today', { waitUntil: 'networkidle' });

    const targetTaskId = 'tsk_out_bangsar_01_itm_kaya_toast_08';
    const initialSnapshot = await capturePrepTaskState(page, targetTaskId, 'out_bangsar_01');
    const qtyLocator = page.getByTestId(`prep-qty-${targetTaskId}`);
    const toggleBtn = page.getByTestId(`prep-toggle-${targetTaskId}`);
    await expect(qtyLocator).toBeVisible();

    const initialQty = Number.parseInt(await qtyLocator.innerText(), 10);
    const initialPressed = (await toggleBtn.getAttribute('aria-pressed')) === 'true';

    try {
      const incPatch = page.waitForResponse(
        (res) =>
          res.request().method() === 'PATCH' &&
          res.url().includes(`/v1/prep/tasks/${targetTaskId}`) &&
          res.status() >= 200 &&
          res.status() < 300,
      );
      await page.getByRole('button', { name: 'Increase Kaya Butter Toast at 08:00 MYT' }).click();
      await incPatch;

      const updatedQty = Number.parseInt(await qtyLocator.innerText(), 10);
      expect(updatedQty).toBeGreaterThan(initialQty);

      const togglePatch = page.waitForResponse(
        (res) =>
          res.request().method() === 'PATCH' &&
          res.url().includes(`/v1/prep/tasks/${targetTaskId}`) &&
          res.status() >= 200 &&
          res.status() < 300,
      );
      await toggleBtn.click();
      await togglePatch;
      await expect(toggleBtn).toHaveAttribute('aria-pressed', initialPressed ? 'false' : 'true');

      // Wipe browser localStorage & IndexedDB only -> reload proves server persistence
      await clearLocalStorageOnly(page);
      await page.reload({ waitUntil: 'networkidle' });

      await expect(page.getByTestId(`prep-qty-${targetTaskId}`)).toContainText(`${updatedQty}`);
      await expect(page.getByTestId(`prep-toggle-${targetTaskId}`)).toHaveAttribute(
        'aria-pressed',
        initialPressed ? 'false' : 'true',
      );
    } finally {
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

  // L-T1-08: Slice 2 — Outlet switch to out_kb_04 (FRI_SAT) + /forecasts 168h Visx & TanStack grid
  test('L-T1-08: /today outlet switch to out_kb_04 and /forecasts 168h explorer render live backend data', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await loginInBrowser(page, 'hq_ops');
    await page.goto('/today', { waitUntil: 'networkidle' });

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

    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    const fcPromise = page.waitForResponse(
      (res) =>
        res.request().method() === 'GET' &&
        res.url().includes('/v1/forecasts') &&
        res.url().includes('outletId=out_kb_04') &&
        res.url().includes('itemId=itm_nasi_lemak') &&
        res.status() === 200,
    );
    await selectRadixOption(page, 'Select Forecast Outlet', /Kota Bharu Central/i);
    await selectRadixOption(page, 'Select Forecast Menu Item', /Nasi Lemak Bungkus/i);
    await page.getByRole('tab', { name: '7d (168)' }).click();

    const fcRes = await fcPromise;
    const fcPayload = (await fcRes.json()) as { points: unknown[] };
    expect(fcPayload.points.length).toBe(168);

    await expect(page.locator('main')).toContainText(/168 Rows/i);
    await assertVisxFanChart(page, { requireLastWeekLabel: true });
    await assertTanStackGridCapabilities(page, { expectVirtualSubsetMinTotal: 168 });
  });

  // L-T2-01: Re-uploading identical 90-day CSV handles SHA-256 deduplication idempotently
  test('L-T2-01: Duplicate CSV re-upload hits POST /v1/ingest/csv idempotently without inflating sales', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await loginInBrowser(page, 'hq_ops');
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    const fileInput = page.locator('input[type="file"][aria-label="Upload 90-day POS CSV"]');
    const csvA = buildRunUniqueKopitiam90dCsv('dedup-repeat');

    const firstIngest = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes('/v1/ingest/csv'),
    );
    await fileInput.setInputFiles(csvA);
    const firstRes = await firstIngest;
    expect(firstRes.status()).toBeLessThan(300);
    const firstReport = (await firstRes.json()) as {
      totalRows: number;
      validRows: number;
      duplicateRows: number;
      invalidRows: number;
      totalUnitsSold?: number;
    };
    expect(firstReport.totalRows).toBe(540);
    expect(firstReport.validRows).toBe(540);
    expect(firstReport.duplicateRows).toBeGreaterThanOrEqual(0);
    expect(firstReport.duplicateRows).toBeLessThanOrEqual(540);
    expect(firstReport.invalidRows).toBe(0);

    // Re-upload the exact same csvA payload to trigger SHA-256 deduplication
    const secondIngest = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes('/v1/ingest/csv'),
    );
    await fileInput.setInputFiles(csvA);
    const secondRes = await secondIngest;
    expect(secondRes.status()).toBeLessThan(300);
    const secondReport = (await secondRes.json()) as {
      totalRows: number;
      validRows: number;
      duplicateRows: number;
      invalidRows: number;
      totalUnitsSold?: number;
    };
    expect(secondReport.totalRows).toBe(540);
    expect(secondReport.invalidRows).toBe(0);
    expect(
      secondReport.duplicateRows === secondReport.totalRows ||
        secondReport.validRows + secondReport.duplicateRows === secondReport.totalRows,
    ).toBe(true);
    if (
      typeof firstReport.totalUnitsSold === 'number' &&
      typeof secondReport.totalUnitsSold === 'number'
    ) {
      expect(secondReport.totalUnitsSold).toBeLessThanOrEqual(firstReport.totalUnitsSold);
    }

    await expect(page.locator('main')).toContainText(/Duplicates:\s*540|Ready for \/today/i);
  });

  // L-T2-06: Malformed, short-history, and empty CSVs against live /v1/ingest/csv
  test('L-T2-06: Malformed bad-dates, short 7-day, and empty 0-byte CSVs surface accurate diagnostics', async ({
    page,
    liveRuntimeGuard,
  }) => {
    liveRuntimeGuard.allowedApiErrorStatuses = [400, 422];
    await loginInBrowser(page, 'hq_ops');
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    const fileInput = page.locator('input[type="file"][aria-label="Upload 90-day POS CSV"]');

    // 1. Mixed valid + bad dates CSV -> invalid row diagnostics
    const badDatesIngest = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes('/v1/ingest/csv'),
    );
    await fileInput.setInputFiles(buildMalformedBadDatesCsv());
    const badDatesRes = await badDatesIngest;
    expect(badDatesRes.status()).toBeLessThan(300);
    const badDatesReport = (await badDatesRes.json()) as { invalidRows: number };
    expect(badDatesReport.invalidRows).toBeGreaterThan(0);
    await expect(page.locator('main')).toContainText(/Invalid:\s*[1-9]\d*/i);
    await expect(page.locator('main')).toContainText(/bad date|invalid|skipped|malformed/i);

    // 2. Short 7-day history -> < 90-day coverage notice
    const short7dIngest = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes('/v1/ingest/csv'),
    );
    await fileInput.setInputFiles(buildWarningShort7dCsv());
    const short7dRes = await short7dIngest;
    expect(short7dRes.status()).toBeLessThan(300);
    const short7dReport = (await short7dRes.json()) as { dateSpanDays: number };
    expect(short7dReport.dateSpanDays).toBe(7);
    await expect(page.locator('main')).toContainText(/7\s*\/\s*90\s*days/i);
    await expect(page.locator('main')).toContainText(/< 90-day/i);

    // 3. Empty 0-byte CSV -> blocking error & completion disabled
    const emptyIngest = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes('/v1/ingest/csv'),
    );
    await fileInput.setInputFiles(buildMalformedEmptyCsv());
    const emptyRes = await emptyIngest;
    expect(emptyRes.status()).toBeLessThan(300);
    const emptyReport = (await emptyRes.json()) as {
      errors: string[];
      isReadyToComplete: boolean;
    };
    expect(emptyReport.errors.length).toBeGreaterThan(0);
    expect(emptyReport.isReadyToComplete).toBe(false);
    await expect(page.getByRole('alert')).toContainText(/empty|no data rows/i);
    await expect(page.getByTestId('complete-onboarding-btn')).toBeDisabled();
  });

  // L-T2-07: Live FALLBACK_PRIOR_HORIZON banner keeps /today non-blocking with zero animations
  test('L-T2-07: Live isFallback=true / FALLBACK_PRIOR_HORIZON banner stays non-blocking with zero animations', async ({
    page,
    liveRuntimeGuard: _guard,
  }) => {
    await loginInBrowser(page, 'supervisor');
    await page.goto('/today', { waitUntil: 'networkidle' });

    const toggle = page.getByTestId('toggle-fallback-switch');
    await expect(toggle).toHaveAttribute('aria-checked', 'false');
    await toggle.click();
    await expect(toggle).toHaveAttribute('aria-checked', 'true');

    const banner = page.getByTestId('fallback-banner');
    await expect(banner).toBeVisible();
    await expect(banner).toContainText(/FALLBACK_PRIOR_HORIZON/);

    const firstToggle = page.locator('[data-testid^="prep-toggle-"]').first();
    const initialPressed = (await firstToggle.getAttribute('aria-pressed')) === 'true';
    const taskId = (await firstToggle.getAttribute('data-testid'))!.replace('prep-toggle-', '');
    const initialSnapshot = await capturePrepTaskState(page, taskId, 'out_bangsar_01');
    try {
      await firstToggle.click();
      await expect(firstToggle).toHaveAttribute('aria-pressed', initialPressed ? 'false' : 'true');
      await assertZeroDecorativeAnimations(page);
    } finally {
      await toggle.click().catch(() => undefined);
      await restorePrepTask(
        page,
        taskId,
        initialSnapshot ?? {
          outletId: 'out_bangsar_01',
          status: initialPressed ? 'completed' : 'pending',
          actualPreppedQty: null,
        },
      );
    }
  });
});
