import { buildValidKopitiam90dCsv } from '../fixtures/csv';
import {
  authenticateOfflineSession,
  expect,
  resetClientPersistence,
  test,
} from '../fixtures/test-context';
import {
  assertMinTapTargets,
  assertPublicMotionAndReducedMotion,
  assertTanStackGridCapabilities,
  assertVisxFanChart,
  assertZeroDecorativeAnimations,
  ensureOfflineReadyAndGoOffline,
} from '../helpers/assertions';

async function selectRadixOption(
  page: import('@playwright/test').Page,
  triggerName: string | RegExp,
  optionName: string | RegExp,
): Promise<void> {
  await page.getByRole('combobox', { name: triggerName }).click();
  await page.getByRole('option', { name: optionName }).click();
}

test.describe('07 — Real-World Malaysian F&B Scenarios (Tier 4: T4-S01..T4-S06)', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientPersistence(page);
  });

  test('T4-S01: Kopitiam morning prep shift (05:30 MYT) survives offline Wi-Fi drop, offline task toggles & reconnection', async ({
    page,
    context,
    runtimeGuard,
  }) => {
    runtimeGuard.allowConsoleErrorsWhileOffline = true;
    await authenticateOfflineSession(page, 'supervisor');
    await page.goto('/today', { waitUntil: 'networkidle' });

    await assertMinTapTargets(page, 44, 'main');
    await assertZeroDecorativeAnimations(page);

    const morningKaripap = page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08');
    const lunchNasi = page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_nasi_lemak_12');

    await morningKaripap.click();
    await expect(morningKaripap).toHaveAttribute('aria-pressed', 'true');

    await ensureOfflineReadyAndGoOffline(page, context);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.getByTestId('online-status-badge')).toContainText(/Offline/i);
    await expect(morningKaripap).toHaveAttribute('aria-pressed', 'true');

    await lunchNasi.click();
    await expect(lunchNasi).toHaveAttribute('aria-pressed', 'true');

    await context.setOffline(false);
    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('online-status-badge')).toContainText(/Online/i);
    await expect(morningKaripap).toHaveAttribute('aria-pressed', 'true');
    await expect(lunchNasi).toHaveAttribute('aria-pressed', 'true');
  });

  test('T4-S02: HQ Ops Monday 7-day horizon & Kelantan FRI_SAT review on /forecasts', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await authenticateOfflineSession(page, 'hq_ops');
    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await selectRadixOption(page, 'Select Forecast Outlet', /Kota Bharu Central/i);
    await selectRadixOption(page, 'Select Forecast Menu Item', /Nasi Lemak Bungkus/i);
    await expect(page.getByRole('tab', { name: '7d (168)' })).toHaveAttribute(
      'aria-selected',
      'true',
    );

    await assertVisxFanChart(page, { requireLastWeekLabel: true });
    await assertTanStackGridCapabilities(page, { expectVirtualSubsetMinTotal: 168 });
    await assertZeroDecorativeAnimations(page);
  });

  test('T4-S03: Chain supervisor 10s post-shift waste logging & /settings cost sensitivity', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await authenticateOfflineSession(page, 'hq_ops');
    await page.goto('/waste', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 49.40');
    await expect(page.getByTestId('waste-total-kg')).toHaveText('4.38 kg');

    // Batch 1: 10 pcs Karipap (+0.85 kg, +RM 11.00)
    await page.getByRole('button', { name: 'Curry Puff (Karipap)' }).click();
    await page.getByLabel('Waste quantity units').fill('10');
    await page.getByRole('button', { name: 'End-of-day unsold' }).click();
    await page.getByTestId('submit-waste-btn').click();
    await expect(page.getByTestId('waste-total-kg')).toHaveText('5.23 kg');
    await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 60.40');

    // Update Karipap Co in /settings from RM 1.10 to RM 2.00
    await page.goto('/settings', { waitUntil: 'networkidle' });
    await page.locator('#cost-itm_curry_puff').fill('2.00');
    await page.locator('#price-itm_curry_puff').fill('5.00');
    await page.getByTestId('save-economics-btn').click();
    await expect(page.getByText(/Item economics saved/i)).toBeVisible();

    // Return to /waste: existing 22 Karipap units (12 baseline + 10 logged) jump +RM 19.80 -> RM 80.20
    await page.goto('/waste', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 80.20');

    // Log 10 more Karipap at RM 2.00 => +RM 20.00 -> RM 100.20
    await page.getByRole('button', { name: 'Curry Puff (Karipap)' }).click();
    await page.getByLabel('Waste quantity units').fill('10');
    await page.getByTestId('submit-waste-btn').click();
    await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 100.20');

    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 100.20');
  });

  test('T4-S04: Data Scientist backtest & drift audit, safe Cancel, Confirm promotion & /forecasts check', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await authenticateOfflineSession(page, 'ds_admin');
    await page.goto('/model-lab', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('backtest-chart-svg')).toBeVisible();
    await expect(page.getByTestId('drift-chart-svg')).toBeVisible();

    await page.getByTestId('promote-btn-lgbm_q_v2.5.0_rc1').click();
    await page.getByRole('button', { name: 'Cancel' }).click();
    await expect(page.getByTestId('active-champion-badge')).toContainText('lgbm_q_v2.4.0');

    await page.getByTestId('promote-btn-lgbm_q_v2.5.0_rc1').click();
    await page.getByRole('button', { name: 'Confirm Promotion' }).click();
    await expect(page.getByTestId('active-champion-badge')).toContainText('lgbm_q_v2.5.0_rc1');

    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('active-champion-badge')).toContainText('lgbm_q_v2.5.0_rc1');

    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await expect(page.locator('main')).toContainText('lgbm_q_v2.5.0_rc1');
  });

  test('T4-S05: New Malaysian chain onboarding with 90-day POS CSV, column mapping & /today handoff', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await authenticateOfflineSession(page, 'hq_ops');
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await page.getByLabel(/Chain Name/i).fill('Roti Bakar Klang Chain');
    await page.getByRole('button', { name: 'Save Chain Profile' }).click();

    await page
      .locator('input[type="file"][aria-label="Upload 90-day POS CSV"]')
      .setInputFiles(buildValidKopitiam90dCsv());
    await expect(page.locator('main')).toContainText('540 / 540');
    await expect(page.locator('main')).toContainText(/90\s*\/\s*90\s*days/i);

    await page.getByTestId('complete-onboarding-btn').click();
    await expect(page).toHaveURL(/\/today$/);
    await page.reload({ waitUntil: 'networkidle' });
    await expect(page).toHaveURL(/\/today$/);

    const onboarding = await page.evaluate(() =>
      JSON.parse(localStorage.getItem('sisa:onboarding-state') || '{}'),
    );
    expect(onboarding.chainName).toBe('Roti Bakar Klang Chain');
    expect(onboarding.completedAtMyt).toBeTruthy();
  });

  test('T4-S06: Portfolio reviewer & interviewer end-to-end public + authenticated UI evaluation', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/', { waitUntil: 'networkidle' });
    await assertVisxFanChart(page);
    await assertPublicMotionAndReducedMotion(page, '/');

    await page.goto('/how-it-works', { waitUntil: 'networkidle' });
    await expect(page.locator('main')).toContainText(/WAPE/i);
    await expect(page.locator('main')).toContainText(/No POS of our own/i);

    await page.goto('/pricing', { waitUntil: 'networkidle' });
    await expect(page.locator('main')).toContainText(/RM\s?\d+[\s\S]*\/\s*outlet/i);

    await authenticateOfflineSession(page, 'hq_ops');
    for (const route of ['/onboarding', '/today', '/forecasts', '/waste', '/model-lab', '/settings']) {
      await page.goto(route, { waitUntil: 'networkidle' });
      await assertZeroDecorativeAnimations(page);
    }
  });
});
