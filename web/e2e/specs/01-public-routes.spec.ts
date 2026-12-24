import { expect, test } from '../fixtures/test-context';
import {
  assertPublicMotionAndReducedMotion,
  assertVisxFanChart,
} from '../helpers/assertions';

test.describe('01 — Public Routes (F5 Hero, F6 Landing / How It Works / Pricing / Nav / 404)', () => {
  test('T1-F06-01 + T2-F06-02 + T2-F05-03: Landing hero renders real Visx quantile fan chart (zero stock photo)', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/', { waitUntil: 'networkidle' });

    await expect(
      page.getByRole('heading', { level: 1, name: /Karipap|Kopi|05:00 AM/i }),
    ).toBeVisible();

    const { pathSignature } = await assertVisxFanChart(page, {
      requireLastWeekLabel: false,
    });
    expect(pathSignature.length).toBeGreaterThan(30);

    const heroSvg = page.getByTestId('quantile-fan-chart-svg');
    await expect(heroSvg).toBeVisible();
    const axisTicksText = await heroSvg.locator('text').allTextContents();
    expect(axisTicksText.some((t) => /\b\d{2}:\d{2}\b/.test(t))).toBe(true);

    const mainText = await page.locator('main').innerText();
    expect(mainText).toMatch(/Bangsar Kopitiam/i);
    expect(mainText).toMatch(/MYT/i);
    expect(mainText).toMatch(/RM\s*16\.80/i);

    await expect(page.getByRole('link', { name: /Upload 90-Day POS CSV/i })).toHaveAttribute(
      'href',
      '/onboarding',
    );
    await expect(page.getByRole('link', { name: /Try \/today Tablet/i })).toHaveAttribute(
      'href',
      '/today',
    );
  });

  test('T1-F06-02 + T2-F06-01: Public visual craft & prefers-reduced-motion across /, /how-it-works, /pricing', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    for (const route of ['/', '/how-it-works', '/pricing'] as const) {
      await assertPublicMotionAndReducedMotion(page, route);
      await expect(page.locator('main')).toBeVisible();
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    }
  });

  test('T1-F06-03 + T2-F06-05: /how-it-works renders plain-language model card with data used, accuracy & limits', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/how-it-works', { waitUntil: 'networkidle' });

    await expect(
      page.getByRole('heading', { level: 1, name: /How Sisa forecasts hourly demand/i }),
    ).toBeVisible();

    const text = await page.locator('main').innerText();
    // Data used
    expect(text).toMatch(/POS/i);
    expect(text).toMatch(/holiday|National & State Calendars|KPM School/i);
    expect(text).toMatch(/Ramadan|Buka Puasa/i);
    expect(text).toMatch(/weather/i);
    // Accuracy metrics & model ladder
    expect(text).toMatch(/WAPE/i);
    expect(text).toMatch(/Bias/i);
    expect(text).toMatch(/Pinball/i);
    expect(text).toMatch(/SeasonalNaive/i);
    expect(text).toMatch(/AutoETS/i);
    expect(text).toMatch(/LightGBM/i);
    expect(text).toMatch(/Cu\s*\/\s*\(Cu\s*\+\s*Co\)/i);
    // Explicit limits & boundaries
    expect(text).toMatch(/Cold-start/i);
    expect(text).toMatch(/FALLBACK_PRIOR_HORIZON|yesterday/i);
    expect(text).toMatch(/No POS of our own/i);
    expect(text).toMatch(/No.*purchas/i);
    expect(text).toMatch(/No native/i);
  });

  test('T1-F06-04 + T2-F06-04: /pricing displays per-outlet MYR pricing and interactive ROI estimator', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/pricing', { waitUntil: 'networkidle' });

    await expect(
      page.getByRole('heading', { level: 1, name: /per-outlet pricing in Malaysian Ringgit/i }),
    ).toBeVisible();

    const mainText = await page.locator('main').innerText();
    expect(mainText).toMatch(/RM\s?\d+[\s\S]*\/\s*outlet/i);
    expect(mainText).toMatch(/RM\s*189/);
    expect(mainText).toMatch(/RM\s*149/);
    expect(mainText).toMatch(/RM\s*119/);
    expect(mainText).toMatch(/5[\u2013-]50/);
    expect(mainText).not.toMatch(/\$\s*\d+\s*\/\s*(outlet|month)/i);

    const beforeText = await page.locator('main').innerText();
    await page.getByRole('button', { name: 'Increase outlets' }).click();
    const afterText = await page.locator('main').innerText();
    expect(afterText).not.toEqual(beforeText);
  });

  test('T1-F06-05 + T2-F06-03: Public navigation & responsive zero horizontal overflow at 375x812 and 1440x900', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    for (const vp of [
      { width: 375, height: 812 },
      { width: 1440, height: 900 },
    ]) {
      await page.setViewportSize(vp);
      for (const route of ['/', '/how-it-works', '/pricing'] as const) {
        await page.goto(route, { waitUntil: 'networkidle' });
        const overflow = await page.evaluate(() => ({
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
        }));
        expect(
          overflow.scrollWidth,
          `Horizontal overflow on ${route} at ${vp.width}x${vp.height}`,
        ).toBeLessThanOrEqual(overflow.innerWidth);
      }
    }

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/', { waitUntil: 'networkidle' });
    const nav = page.getByRole('navigation', { name: 'Public navigation' });
    await nav.getByRole('link', { name: 'How It Works' }).click();
    await expect(page).toHaveURL(/\/how-it-works$/);

    await nav.getByRole('link', { name: 'Pricing' }).click();
    await expect(page).toHaveURL(/\/pricing$/);

    await expect(nav.getByRole('link', { name: 'Start Audit' })).toHaveAttribute(
      'href',
      '/onboarding',
    );
    await page.route('**/v1/auth/config', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          demoLoginEnabled: false,
          appEnv: 'production',
          demoAccounts: [],
        }),
      }),
    );
    await nav.getByRole('link', { name: 'Start Audit' }).click();
    await expect(page).toHaveURL(/\/login\?redirect=%2Fonboarding/);
  });

  test('T2-F05-05: Unknown route renders visible fallback UI with navigation link back to / or /today', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/nonexistent-sisa-page', { waitUntil: 'networkidle' });
    await expect(page.locator('body')).toContainText(/not found|404|back|home/i);

    const recoveryLinks = page.locator('a[href="/"], a[href="/today"]');
    await expect(recoveryLinks.first()).toBeVisible();
  });
});
