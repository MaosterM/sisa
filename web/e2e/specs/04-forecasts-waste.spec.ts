import {
  authenticateOfflineSession,
  expect,
  resetClientPersistence,
  test,
} from '../fixtures/test-context';
import {
  assertTanStackGridCapabilities,
  assertVisxFanChart,
} from '../helpers/assertions';

async function selectRadixOption(
  page: import('@playwright/test').Page,
  triggerName: string | RegExp,
  optionName: string | RegExp,
): Promise<void> {
  await page.getByRole('combobox', { name: triggerName }).click();
  await page.getByRole('option', { name: optionName }).click();
}

test.describe('04 — Forecast Explorer & Waste Log (F9)', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientPersistence(page);
    await authenticateOfflineSession(page, 'hq_ops');
  });

  test('T1-F09-01 + T1-F09-02 + T1-F05-03: /forecasts dynamic filters & Visx P10-P90 + last-week fan chart with MYT ticks', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/forecasts', { waitUntil: 'networkidle' });

    await expect(
      page.getByRole('heading', { level: 1, name: /HQ Forecast Explorer/i }),
    ).toBeVisible();

    const sig1 = await assertVisxFanChart(page, { requireLastWeekLabel: true });

    // Switch to 24h (24) to verify MYT hourly axis ticks (06:00, 12:00)
    await page.getByRole('tab', { name: '24h (24)' }).click();
    const svg24hTicks = await page
      .getByTestId('quantile-fan-chart-svg')
      .locator('text')
      .allTextContents();
    expect(svg24hTicks.some((t) => /\b06:00\b/.test(t))).toBe(true);
    expect(svg24hTicks.some((t) => /\b12:00\b/.test(t))).toBe(true);

    // Switch to 7d (168) + another outlet & item -> dynamic SVG path recalculation
    await page.getByRole('tab', { name: '7d (168)' }).click();
    await selectRadixOption(page, 'Select Forecast Outlet', /George Town Heritage/i);
    await selectRadixOption(page, 'Select Forecast Menu Item', /Kaya Butter Toast/i);

    const sig2 = await assertVisxFanChart(page, { requireLastWeekLabel: true });
    expect(sig2.pathSignature).not.toEqual(sig1.pathSignature);
  });

  test('T1-F09-03 + T2-F09-01 + T2-F09-02: /forecasts TanStack Table is virtualised (<168 DOM rows), sortable, and sticky-pinned', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await expect(page.getByRole('tab', { name: '7d (168)' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    await expect(page.locator('main')).toContainText(/168 Rows/i);

    await assertTanStackGridCapabilities(page, { expectVirtualSubsetMinTotal: 168 });
  });

  test('T2-F09-03: Overnight zero-demand hours (00:00-05:00 MYT) render cleanly without SVG NaN', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/forecasts', { waitUntil: 'networkidle' });

    const { pathSignature } = await assertVisxFanChart(page, { requireLastWeekLabel: true });
    expect(pathSignature).not.toMatch(/NaN|undefined/i);

    const tableText = await page.getByTestId('forecast-grid-scroll').innerText();
    expect(tableText).toMatch(/00:00 MYT/);
    expect(tableText).toMatch(/05:00 MYT/);
  });

  test('T1-F09-04 + T1-F09-05 + T1-F09-06: /waste 10-second unit entry, weekly kg & RM totals, Visx bar chart, TanStack Table & persistence', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/waste', { waitUntil: 'networkidle' });

    await expect(
      page.getByRole('heading', { level: 1, name: /10-Second Waste Log/i }),
    ).toBeVisible();

    const baselineMyr = await page.getByTestId('waste-total-myr').innerText();
    const baselineKg = await page.getByTestId('waste-total-kg').innerText();
    const baselineCount = await page.getByTestId('waste-entry-count').innerText();
    expect(baselineMyr).toBe('RM 49.40');
    expect(baselineKg).toBe('4.38 kg');
    expect(baselineCount).toBe('4');

    // <= 4-step quick entry: Karipap (0.085 kg/pc, RM 1.10/pc) * 10 units = +0.85 kg, +RM 11.00
    await page.getByRole('button', { name: 'Curry Puff (Karipap)' }).click();
    await page.getByLabel('Waste quantity units').fill('10');
    await page.getByRole('button', { name: 'Over-prepped' }).click();
    await page.getByTestId('submit-waste-btn').click();

    await expect(page.getByTestId('waste-total-kg')).toHaveText('5.23 kg');
    await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 60.40');
    await expect(page.getByTestId('waste-entry-count')).toHaveText('5');

    // Visx bar chart renders SVG rects and axis text without NaN
    const wasteChart = page.getByTestId('waste-bar-chart-svg');
    await expect(wasteChart).toBeVisible();
    expect(await wasteChart.locator('rect').count()).toBeGreaterThanOrEqual(1);
    expect(await wasteChart.locator('text').count()).toBeGreaterThanOrEqual(4);

    // TanStack WasteGrid supports sorting and sticky pinned leading column
    await assertTanStackGridCapabilities(page);

    // Reload verifies sisa:waste-logs persistence
    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('waste-total-kg')).toHaveText('5.23 kg');
    await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 60.40');
    await expect(page.getByTestId('waste-entry-count')).toHaveText('5');

    const stored = await page.evaluate(() => localStorage.getItem('sisa:waste-logs'));
    expect(stored).not.toBeNull();
    expect(JSON.parse(stored!).length).toBe(5);
  });

  test('T2-F09-04 + T2-F09-05: Invalid negative/zero/non-numeric waste input clamps to 0 & disables submit; 2-decimal RM formatting has zero float tails', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/waste', { waitUntil: 'networkidle' });

    const qtyInput = page.getByLabel('Waste quantity units');
    const submitBtn = page.getByTestId('submit-waste-btn');

    for (const invalidVal of ['-2.5', '0']) {
      await qtyInput.fill(invalidVal);
      await expect(qtyInput).toHaveValue('0');
      await expect(submitBtn).toBeDisabled();
      await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 49.40');
      await expect(page.getByTestId('waste-total-kg')).toHaveText('4.38 kg');
    }

    // Typing non-numeric characters into number input leaves value clamped at 0 & submit disabled
    await qtyInput.pressSequentially('abc');
    await expect(qtyInput).toHaveValue('0');
    await expect(submitBtn).toBeDisabled();

    // Valid unit entry via +1/+5 quick buttons -> exact 2-decimal RM formatting
    await page.getByRole('button', { name: '+1', exact: true }).click();
    await page.getByRole('button', { name: '+1', exact: true }).click();
    await page.getByRole('button', { name: '+1', exact: true }).click();
    await expect(submitBtn).toBeEnabled();
    await submitBtn.click();

    const totalMyrText = (await page.getByTestId('waste-total-myr').innerText()).trim();
    expect(totalMyrText).toMatch(/^RM\s*\d+\.\d{2}$/);
    expect(totalMyrText).toBe('RM 52.70');
  });
});
