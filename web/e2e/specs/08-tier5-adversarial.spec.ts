import { expect, resetClientPersistence, test } from '../fixtures/test-context';
import { assertMinTapTargets, assertZeroDecorativeAnimations } from '../helpers/assertions';

test.describe('08 — Tier 5 White-Box Adversarial E2E Checks', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientPersistence(page);
  });

  test('T5-E2E-01: Wrong-shape JSON in all 5 sisa:* keys recovers cleanly across all app routes', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/', { waitUntil: 'load' });
    for (const route of ['/onboarding', '/today', '/forecasts', '/waste', '/model-lab', '/settings']) {
      await page.evaluate(() => {
        localStorage.setItem('sisa:today-prep-state', '{}');
        localStorage.setItem('sisa:waste-logs', '{}');
        localStorage.setItem('sisa:model-champion', '{}');
        localStorage.setItem('sisa:settings', JSON.stringify({ outlets: [], items: [] }));
        localStorage.setItem('sisa:onboarding-state', '[]');
      });

      await page.goto(route, { waitUntil: 'networkidle' });
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
      await assertZeroDecorativeAnimations(page);
    }
  });

  test('T5-E2E-02: /waste tap targets >= 44x44 px, zero overflow on desktop & tablet, and clean empty-outlet filter state', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/waste', { waitUntil: 'networkidle' });
    await assertMinTapTargets(page, 44, 'main');

    await page.setViewportSize({ width: 768, height: 1024 });
    await assertMinTapTargets(page, 44, 'main');

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.getByRole('combobox', { name: 'Filter Waste by Outlet' }).click();
    await page.getByRole('option', { name: /Kota Bharu Central/i }).click();
    await expect(page.getByTestId('waste-entry-count')).toHaveText('0');
    await expect(page.getByTestId('waste-top-driver')).not.toContainText('End-of-day unsold');
    await expect(page.getByTestId('waste-top-driver')).toHaveText('No waste logged');
    await expect(page.locator('main table tbody tr')).toHaveCount(1);
  });

  test('T5-E2E-03: /settings low-margin Cu < Co propagates negative safety delta to /forecasts without "+-"', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/settings', { waitUntil: 'networkidle' });
    await page.locator('#cost-itm_curry_puff').fill('2.50');
    await page.locator('#price-itm_curry_puff').fill('3.00');
    await page.getByTestId('save-economics-btn').click();
    await expect(page.getByText(/Item economics saved/i)).toBeVisible();

    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('forecast-peak-q')).toBeVisible();
    const mainText = await page.locator('main').innerText();
    expect(mainText).not.toContain('+-');
  });
});
