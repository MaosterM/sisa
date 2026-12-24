import {
  authenticateOfflineSession,
  expect,
  resetClientPersistence,
  test,
} from '../fixtures/test-context';
import {
  assertMinTapTargets,
  assertZeroDecorativeAnimations,
  ensureOfflineReadyAndGoOffline,
} from '../helpers/assertions';

test.describe('03 — Today Tablet-First Prep List & Offline SW Persistence (F8)', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientPersistence(page);
    await authenticateOfflineSession(page, 'supervisor');
  });

  test('T1-F08-01 + T1-F08-02: /today renders station & MYT hour prep list with newsvendor targets and zero overflow', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/today', { waitUntil: 'networkidle' });

    await expect(
      page.getByRole('heading', { level: 1, name: /Today's Kitchen Prep List \(MYT\)/i }),
    ).toBeVisible();
    await expect(page.getByRole('combobox', { name: 'Select Outlet for Prep List' })).toBeVisible();

    // Station tabs
    await expect(page.getByRole('tab', { name: /All Stations/i })).toBeVisible();
    await expect(page.getByRole('tab', { name: /Pastry Counter/i })).toBeVisible();
    await expect(page.getByRole('tab', { name: /Kopi Bar/i })).toBeVisible();

    // MYT hour sections
    const mainText = await page.locator('main').innerText();
    expect(mainText).toMatch(/06:00 MYT/);
    expect(mainText).toMatch(/08:00 MYT/);
    expect(mainText).toMatch(/12:00 MYT/);
    expect(mainText).toMatch(/15:00 MYT/);

    // Card details include Target Q*, P10/P50/P90, CR
    const card = page.getByTestId('prep-card-tsk_out_bangsar_01_itm_curry_puff_08');
    await expect(card).toContainText('Curry Puff (Karipap)');
    await expect(card).toContainText(/Target Q\*:\s*\d+\s*pcs/i);
    await expect(card).toContainText(/P10\s+\d+\s*\/\s*P50\s+\d+\s*\/\s*P90\s+\d+/);
    await expect(card).toContainText(/CR\s+0\.\d{3}/);

    // Filter by station narrows cards
    await page.getByRole('tab', { name: /Pastry Counter/i }).click();
    await expect(card).toBeVisible();
    await expect(page.getByTestId('prep-card-tsk_out_bangsar_01_itm_kopi_o_08')).toHaveCount(0);

    const overflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.innerWidth);
  });

  test('T1-F08-03 + T2-F08-01: All visible interactive tap targets on /today are >= 44x44 px', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/today', { waitUntil: 'networkidle' });
    await assertMinTapTargets(page, 44, 'main');
  });

  test('T1-F08-04 + T2-F08-02 + T2-F08-03: Service Worker warmup + offline reload + offline mutations persist across second reload', async ({
    page,
    context,
    runtimeGuard,
  }) => {
    runtimeGuard.allowConsoleErrorsWhileOffline = true;

    await page.goto('/today', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('online-status-badge')).toContainText(/Online/i);

    const karipapToggle = page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08');
    const toastToggle = page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_kaya_toast_08');
    const toastQtyLocator = page.getByTestId('prep-qty-tsk_out_bangsar_01_itm_kaya_toast_08');

    await expect(karipapToggle).toHaveAttribute('aria-pressed', 'false');
    await karipapToggle.click();
    await expect(karipapToggle).toHaveAttribute('aria-pressed', 'true');

    const initialToastQtyText = (await toastQtyLocator.innerText()).trim();
    const initialToastQty = parseInt(initialToastQtyText, 10);

    await ensureOfflineReadyAndGoOffline(page, context);

    // First offline reload
    await page.reload({ waitUntil: 'domcontentloaded' });
    expect(page.url()).toMatch(/\/today$/);
    await expect(page.getByTestId('online-status-badge')).toContainText(/Offline/i);
    await expect(karipapToggle).toHaveAttribute('aria-pressed', 'true');

    // Mutate task completion + quantity override while offline
    await toastToggle.click();
    await expect(toastToggle).toHaveAttribute('aria-pressed', 'true');
    await page.getByRole('button', { name: 'Increase Kaya Butter Toast at 08:00 MYT' }).click();
    await expect(toastQtyLocator).toContainText(`${initialToastQty + 2}`);

    // Second offline reload preserves all offline mutations
    await page.reload({ waitUntil: 'domcontentloaded' });
    expect(page.url()).toMatch(/\/today$/);
    await expect(page.getByTestId('online-status-badge')).toContainText(/Offline/i);
    await expect(karipapToggle).toHaveAttribute('aria-pressed', 'true');
    await expect(toastToggle).toHaveAttribute('aria-pressed', 'true');
    await expect(toastQtyLocator).toContainText(`${initialToastQty + 2}`);

    // Reconnect online and verify continuity
    await context.setOffline(false);
    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('online-status-badge')).toContainText(/Online/i);
    await expect(karipapToggle).toHaveAttribute('aria-pressed', 'true');
    await expect(toastToggle).toHaveAttribute('aria-pressed', 'true');
    await expect(toastQtyLocator).toContainText(`${initialToastQty + 2}`);
  });

  test('T2-F08-04: Empty filter/search state renders clean fallback message with >= 44x44 px reset button', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/today', { waitUntil: 'networkidle' });

    const searchInput = page
      .locator('main input[type="search"], main input[placeholder*="search" i], main input[aria-label*="search" i], main input[aria-label*="filter" i]')
      .first();
    await expect(
      searchInput,
      'Expected a filter/search input on /today capable of yielding an empty-filter state',
    ).toBeVisible();

    await searchInput.fill('__no_matching_prep_task__');
    await expect(page.locator('main')).toContainText(/no matching|no prep tasks|empty/i);

    const resetBtn = page.getByRole('button', { name: /reset|clear/i }).first();
    await expect(resetBtn).toBeVisible();
    const box = await resetBtn.boundingBox();
    expect(box).not.toBeNull();
    expect(box!.width).toBeGreaterThanOrEqual(44);
    expect(box!.height).toBeGreaterThanOrEqual(44);

    await resetBtn.click();
    await expect(page.getByTestId('prep-card-tsk_out_bangsar_01_itm_curry_puff_08')).toBeVisible();
  });

  test('T1-F08-05 + T2-F08-05: Yesterday forecast fallback banner is visible, non-blocking, and has zero animations', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/today', { waitUntil: 'networkidle' });

    const toggle = page.getByTestId('toggle-fallback-switch');
    await expect(toggle).toHaveAttribute('aria-checked', 'false');
    await toggle.click();
    await expect(toggle).toHaveAttribute('aria-checked', 'true');

    const banner = page.getByTestId('fallback-banner');
    await expect(banner).toBeVisible();
    await expect(banner).toContainText(/yesterday/i);
    await expect(banner).toContainText(/FALLBACK_PRIOR_HORIZON/);
    await expect(banner).toContainText(/25 Nov/i);

    // Prep tasks remain interactive while fallback banner is active
    const karipapToggle = page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08');
    await karipapToggle.click();
    await expect(karipapToggle).toHaveAttribute('aria-pressed', 'true');

    await assertZeroDecorativeAnimations(page);
  });
});
