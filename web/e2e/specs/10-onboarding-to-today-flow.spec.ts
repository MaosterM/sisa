import { buildReorderedHeaders90dCsv } from '../fixtures/csv';
import {
  authenticateOfflineSession,
  expect,
  resetClientPersistence,
  test,
} from '../fixtures/test-context';
import {
  assertZeroDecorativeAnimations,
  ensureOfflineReadyAndGoOffline,
} from '../helpers/assertions';

// --- Section 1: Radix Select Helper & Test Suite Setup ---

async function selectRadixOption(
  page: import('@playwright/test').Page,
  triggerName: string | RegExp,
  optionName: string | RegExp,
): Promise<void> {
  const trigger = page.getByRole('combobox', { name: triggerName });
  await trigger.click();
  await page.getByRole('option', { name: optionName, exact: typeof optionName === 'string' }).click();
}

test.describe('10 — End-to-End Onboarding -> Today User Flow & Offline Continuity', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientPersistence(page);
  });

  // --- Section 2: HQ Ops Onboarding -> Today Offline & Reconnect Flow ---

  test('E2E-10-01: unauthenticated /onboarding -> /login, hq_ops completes 90-day CSV onboarding -> /today read-only, filters, offline & reconnect', async ({
    page,
    context,
    runtimeGuard,
  }) => {
    // Stub /v1/auth/config before unauthenticated redirect so /login renders cleanly without 404 console error
    await page.route('**/v1/auth/config', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          demoLoginEnabled: false,
          appEnv: 'production',
          demoAccounts: [],
        }),
      });
    });

    // 1. Unauthenticated access to /onboarding redirects cleanly to /login
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await expect(page).toHaveURL(/\/login\?redirect=%2Fonboarding/);
    await page.unroute('**/v1/auth/config');

    // 2. Authenticate as hq_ops and navigate to /onboarding
    await authenticateOfflineSession(page, 'hq_ops');
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await expect(
      page.getByRole('heading', { level: 1, name: /POS & 90-Day CSV Onboarding/i }),
    ).toBeVisible();

    // 3. Save Chain Profile
    await page.getByLabel(/Chain Name/i).fill('Kopi Kawan HQ Operations');
    await page.getByRole('button', { name: 'Save Chain Profile' }).click();
    await expect(
      page.getByText(/Chain profile saved for Kopi Kawan HQ Operations/i),
    ).toBeVisible();

    // 4. Upload reordered 90-day CSV and verify column mapping + DataQualityReport
    const fileInput = page.locator('input[type="file"][aria-label="Upload 90-day POS CSV"]');
    await fileInput.setInputFiles(buildReorderedHeaders90dCsv());

    await expect(page.getByRole('combobox', { name: 'Map timestamp column' })).toContainText(
      'date_myt',
    );
    await expect(page.getByRole('combobox', { name: 'Map outlet column' })).toContainText(
      'branch_name',
    );
    await expect(page.getByRole('combobox', { name: 'Map sku column' })).toContainText(
      'item_title',
    );
    await expect(page.getByRole('combobox', { name: 'Map units_sold column' })).toContainText(
      'qty_sold',
    );
    await expect(page.getByRole('combobox', { name: 'Map price column' })).toContainText('unit_rm');

    await expect(page.locator('main')).toContainText('540 / 540');
    await expect(page.locator('main')).toContainText(/90\s*\/\s*90\s*days/i);
    await expect(page.locator('main')).toContainText(/Asia\/Kuala_Lumpur/i);
    await expect(page.locator('main')).toContainText(/Ready for \/today/i);

    // 5. Complete onboarding -> lands on /today with sisa:onboarding-state persisted
    await page.getByTestId('complete-onboarding-btn').click();
    await expect(page).toHaveURL(/\/today$/);
    await expect(
      page.getByRole('heading', { level: 1, name: /Today's Kitchen Prep List \(MYT\)/i }),
    ).toBeVisible();

    const onboardingRaw = await page.evaluate(() => localStorage.getItem('sisa:onboarding-state'));
    expect(onboardingRaw).not.toBeNull();
    const onboardingState = JSON.parse(onboardingRaw!);
    expect(onboardingState.completedAtMyt).toBeTruthy();
    expect(onboardingState.dataQualityReport.validRows).toBe(540);
    expect(onboardingState.dataQualityReport.dateSpanDays).toBe(90);

    // 6. Verify read-only indicator & disabled prep toggle for hq_ops
    await expect(page.getByTestId('today-readonly-badge')).toBeVisible();
    await expect(
      page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08'),
    ).toBeDisabled();

    // 7. Verify outlet selector, station tabs, and search filter
    await selectRadixOption(page, 'Select Outlet for Prep List', /SS2 Kopitiam \(SS2-05\)/i);
    await expect(page.locator('main')).toContainText(/SS2 Kopitiam \(SS2-05\)/i);
    await selectRadixOption(page, 'Select Outlet for Prep List', /Bangsar Kopitiam \(BGS-01\)/i);
    await expect(page.locator('main')).toContainText(/Bangsar Kopitiam \(BGS-01\)/i);

    await page.getByRole('tab', { name: /Pastry Counter/i }).click();
    await expect(page.getByTestId('prep-card-tsk_out_bangsar_01_itm_curry_puff_08')).toBeVisible();
    await expect(page.getByTestId('prep-card-tsk_out_bangsar_01_itm_kopi_o_08')).toHaveCount(0);

    await page.getByTestId('today-search-input').fill('Karipap');
    await expect(page.getByTestId('prep-card-tsk_out_bangsar_01_itm_curry_puff_08')).toBeVisible();
    await expect(page.getByTestId('prep-card-tsk_out_bangsar_01_itm_egg_tart_08')).toHaveCount(0);

    // Reset filter before offline reload so full list is verified offline
    await page.getByTestId('today-search-input').fill('');
    await page.getByRole('tab', { name: /All Stations/i }).click();
    await assertZeroDecorativeAnimations(page);

    // 8. Go offline (SW cached) & reload /today -> state intact offline
    runtimeGuard.allowConsoleErrorsWhileOffline = true;
    await ensureOfflineReadyAndGoOffline(page, context);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page).toHaveURL(/\/today$/);
    await expect(page.getByTestId('online-status-badge')).toContainText(/Offline/i);
    await expect(page.getByTestId('today-readonly-badge')).toBeVisible();
    await expect(page.getByTestId('prep-card-tsk_out_bangsar_01_itm_curry_puff_08')).toBeVisible();
    const offlineOnboardingRaw = await page.evaluate(() =>
      localStorage.getItem('sisa:onboarding-state'),
    );
    expect(offlineOnboardingRaw).toEqual(onboardingRaw);

    // 9. Reconnect online & reload /today -> state intact after reconnect
    await context.setOffline(false);
    await page.reload({ waitUntil: 'networkidle' });
    await expect(page).toHaveURL(/\/today$/);
    await expect(page.getByTestId('online-status-badge')).toContainText(/Online/i);
    await expect(page.getByTestId('today-readonly-badge')).toBeVisible();
    const reconnectOnboardingRaw = await page.evaluate(() =>
      localStorage.getItem('sisa:onboarding-state'),
    );
    expect(reconnectOnboardingRaw).toEqual(onboardingRaw);
  });

  // --- Section 3: Supervisor /today Prep Execution & Offline Persistence ---

  test('E2E-10-02: supervisor executes batch stepper & task checkoff on /today and mutations persist offline', async ({
    page,
    context,
    runtimeGuard,
  }) => {
    // Authenticate directly as supervisor via clean session (no in-UI role switcher)
    await authenticateOfflineSession(page, 'supervisor');
    await page.goto('/today', { waitUntil: 'networkidle' });

    await expect(page.getByTestId('auth-identity-badge')).toContainText(
      'SD · supervisor · chn_kopi_kawan',
    );
    await expect(page.getByTestId('today-readonly-badge')).toHaveCount(0);

    const toastQtyLocator = page.getByTestId('prep-qty-tsk_out_bangsar_01_itm_kaya_toast_08');
    const karipapToggle = page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08');

    const initialToastQty = parseInt((await toastQtyLocator.innerText()).trim(), 10);
    await expect(karipapToggle).toHaveAttribute('aria-pressed', 'false');

    // Increment Kaya Butter Toast batch stepper (+2) and check off Karipap task
    await page.getByRole('button', { name: 'Increase Kaya Butter Toast at 08:00 MYT' }).click();
    await expect(toastQtyLocator).toContainText(`${initialToastQty + 2}`);

    await karipapToggle.click();
    await expect(karipapToggle).toHaveAttribute('aria-pressed', 'true');

    // Go offline and reload /today -> prep mutations persist cleanly
    runtimeGuard.allowConsoleErrorsWhileOffline = true;
    await ensureOfflineReadyAndGoOffline(page, context);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page).toHaveURL(/\/today$/);
    await expect(page.getByTestId('online-status-badge')).toContainText(/Offline/i);
    await expect(toastQtyLocator).toContainText(`${initialToastQty + 2}`);
    await expect(karipapToggle).toHaveAttribute('aria-pressed', 'true');

    // Reconnect and verify persistence remains intact
    await context.setOffline(false);
    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('online-status-badge')).toContainText(/Online/i);
    await expect(toastQtyLocator).toContainText(`${initialToastQty + 2}`);
    await expect(karipapToggle).toHaveAttribute('aria-pressed', 'true');
  });
});
