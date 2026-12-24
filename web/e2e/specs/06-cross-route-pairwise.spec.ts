import fs from 'node:fs';
import path from 'node:path';
import { buildValidKopitiam90dCsv } from '../fixtures/csv';
import {
  authenticateOfflineSession,
  expect,
  resetClientPersistence,
  SISA_STORAGE_KEYS,
  test,
} from '../fixtures/test-context';
import {
  assertPublicMotionAndReducedMotion,
  assertZeroDecorativeAnimations,
  ensureOfflineReadyAndGoOffline,
} from '../helpers/assertions';

const AUTH_ROUTES = [
  '/onboarding',
  '/today',
  '/forecasts',
  '/waste',
  '/model-lab',
  '/settings',
] as const;

function resolveFrontendDesignDocPath(): string {
  const fromWeb = path.resolve(process.cwd(), '../docs/03-frontend-design.md');
  if (fs.existsSync(fromWeb)) return fromWeb;
  const fromRoot = path.resolve(process.cwd(), 'docs/03-frontend-design.md');
  if (fs.existsSync(fromRoot)) return fromRoot;
  throw new Error(`Could not locate docs/03-frontend-design.md from cwd=${process.cwd()}`);
}

function hexToRgb(hex: string): string {
  const clean = hex.replace('#', '');
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  return `rgb(${r}, ${g}, ${b})`;
}

test.describe('06 — Cross-Route Invariants, Auth Motion Cutoff & Pairwise Suite (F5, F11, T3-01..T3-13)', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientPersistence(page);
    await authenticateOfflineSession(page, 'hq_ops');
  });

  test('T1-F05-02 + T1-F05-04: Palette, typography, tabular numerals & Malaysian F&B fixtures across app views', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/', { waitUntil: 'networkidle' });
    const rootTokens = await page.evaluate(() => {
      const cs = getComputedStyle(document.documentElement);
      return {
        marble: cs.getPropertyValue('--color-marble').trim().toUpperCase(),
        kopi: cs.getPropertyValue('--color-kopi').trim().toUpperCase(),
        pandan: cs.getPropertyValue('--color-pandan').trim().toUpperCase(),
        sambal: cs.getPropertyValue('--color-sambal').trim().toUpperCase(),
        amber: cs.getPropertyValue('--color-amber').trim().toUpperCase(),
      };
    });
    expect(rootTokens.marble).toBe('#F6F2E9');
    expect(rootTokens.kopi).toBe('#1E1714');
    expect(rootTokens.pandan).toBe('#195A3C');
    expect(rootTokens.sambal).toBe('#B4361E');
    expect(rootTokens.amber).toBe('#E8A838');

    await page.goto('/today', { waitUntil: 'networkidle' });
    const todayFontVariant = await page
      .getByTestId('today-remaining-count')
      .evaluate((el) => getComputedStyle(el).fontVariantNumeric);
    expect(todayFontVariant).toContain('tabular-nums');
    await expect(page.locator('main')).toContainText(/MYT/);

    await page.goto('/waste', { waitUntil: 'networkidle' });
    await expect(page.locator('main')).toContainText(/RM\s*\d+\.\d{2}/);
  });

  test('T1-F05-05 + T2-F05-02: Zero decorative CSS, WAAPI, SMIL, rAF, non-chart canvas, or ASCII animations across all auth routes', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    for (const route of AUTH_ROUTES) {
      await page.goto(route, { waitUntil: 'networkidle' });
      await assertZeroDecorativeAnimations(page);
    }

    await authenticateOfflineSession(page, 'ds_admin');
    await page.goto('/users', { waitUntil: 'networkidle' });
    await assertZeroDecorativeAnimations(page);

    await page.getByTestId('logout-btn').click();
    await expect(page).toHaveURL(/\/login/);
    await assertZeroDecorativeAnimations(page);
  });

  test('T2-F05-04: Corrupted JSON in all 5 sisa:* localStorage keys recovers cleanly to fixture defaults', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/', { waitUntil: 'load' });
    await page.evaluate((keys) => {
      for (const k of keys) {
        localStorage.setItem(k, '{bad-json');
      }
    }, [...SISA_STORAGE_KEYS]);

    for (const route of ['/today', '/waste', '/model-lab', '/settings'] as const) {
      await page.goto(route, { waitUntil: 'networkidle' });
      await expect(page.locator('main')).toBeVisible();
    }
    await expect(page.getByTestId('save-all-settings-btn')).toBeVisible();
  });

  test('T3-01 (F7 x F8): Onboarding 90-day CSV persists sisa:onboarding-state and /today works with Bangsar & SS2 Kopitiam prep tasks', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await page
      .locator('input[type="file"][aria-label="Upload 90-day POS CSV"]')
      .setInputFiles(buildValidKopitiam90dCsv());
    await expect(page.locator('main')).toContainText('540 / 540');

    await page.getByTestId('complete-onboarding-btn').click();
    await expect(page).toHaveURL(/\/today$/);

    const onboardingRaw = await page.evaluate(() => localStorage.getItem('sisa:onboarding-state'));
    expect(onboardingRaw).not.toBeNull();
    expect(JSON.parse(onboardingRaw!).completedAtMyt).toBeTruthy();

    // Switch to supervisor role to execute /today prep checkoffs
    await authenticateOfflineSession(page, 'supervisor');
    await page.goto('/today', { waitUntil: 'networkidle' });

    const prepToggle = page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08');
    await prepToggle.click();
    await expect(prepToggle).toHaveAttribute('aria-pressed', 'true');

    // Switch outlet to SS2 Kopitiam
    await page.getByRole('combobox', { name: 'Select Outlet for Prep List' }).click();
    await page.getByRole('option', { name: /SS2 Kopitiam/i }).click();
    await expect(page.locator('main')).toContainText(/Kaya Butter Toast/i);
    await expect(page.locator('main')).toContainText(/Nasi Lemak Bungkus/i);

    await page.reload({ waitUntil: 'networkidle' });
    const todayRaw = await page.evaluate(() => localStorage.getItem('sisa:today-prep-state'));
    expect(todayRaw).not.toBeNull();
  });

  test('T3-02 (F8 x F5) + T3-13 (F11 x F8): Online + offline SW mutations survive offline reload and reconnection on production build', async ({
    page,
    context,
    runtimeGuard,
  }) => {
    runtimeGuard.allowConsoleErrorsWhileOffline = true;
    await authenticateOfflineSession(page, 'supervisor');
    await page.goto('/today', { waitUntil: 'networkidle' });

    const taskA = page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08');
    const taskB = page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_egg_tart_08');
    const taskC = page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_kaya_toast_08');

    await taskA.click();
    await taskB.click();
    await expect(taskA).toHaveAttribute('aria-pressed', 'true');
    await expect(taskB).toHaveAttribute('aria-pressed', 'true');

    await ensureOfflineReadyAndGoOffline(page, context);

    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.getByTestId('online-status-badge')).toContainText(/Offline/i);
    await taskC.click();
    await expect(taskC).toHaveAttribute('aria-pressed', 'true');

    await context.setOffline(false);
    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('online-status-badge')).toContainText(/Online/i);
    await expect(taskA).toHaveAttribute('aria-pressed', 'true');
    await expect(taskB).toHaveAttribute('aria-pressed', 'true');
    await expect(taskC).toHaveAttribute('aria-pressed', 'true');
  });

  test('T3-03 (F10 x F9): Settings Co cost edit updates /waste RM calculations and persists', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/settings', { waitUntil: 'networkidle' });
    await page.locator('#cost-itm_curry_puff').fill('2.20');
    await page.locator('#price-itm_curry_puff').fill('4.40');
    await page.getByTestId('save-economics-btn').click();
    await expect(page.getByText(/Item economics saved/i)).toBeVisible();

    await page.goto('/waste', { waitUntil: 'networkidle' });
    // Baseline Karipap (12 pcs) shifts from RM 13.20 to RM 26.40 => RM 49.40 + 13.20 = RM 62.60
    await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 62.60');

    // Log 10 pcs Karipap @ RM 2.20 = RM 22.00 => RM 84.60
    await page.getByRole('button', { name: 'Curry Puff (Karipap)' }).click();
    await page.getByLabel('Waste quantity units').fill('10');
    await page.getByTestId('submit-waste-btn').click();

    await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 84.60');
    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('waste-total-myr')).toHaveText('RM 84.60');
  });

  test('T3-04 (F9 x F8): Forecast Explorer Prep Q* matches /today prep card Target Q*', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await page.getByRole('tab', { name: '24h (24)' }).click();
    const peakQText = await page.getByTestId('forecast-peak-q').innerText();
    const peakQty = parseInt(peakQText, 10);
    expect(peakQty).toBeGreaterThan(0);

    await page.goto('/today', { waitUntil: 'networkidle' });
    await expect(
      page.getByTestId('prep-card-tsk_out_bangsar_01_itm_curry_puff_08'),
    ).toContainText(`Target Q*: ${peakQty} pcs`);
  });

  test('T3-05 (F10 x F9): Model Lab challenger promotion updates /forecasts champion badge across reload', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await authenticateOfflineSession(page, 'ds_admin');
    await page.goto('/model-lab', { waitUntil: 'networkidle' });
    await page.getByTestId('promote-btn-lgbm_q_v2.5.0_rc1').click();
    await page.getByRole('button', { name: 'Confirm Promotion' }).click();
    await expect(page.getByTestId('active-champion-badge')).toContainText('lgbm_q_v2.5.0_rc1');

    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await expect(page.locator('main')).toContainText('lgbm_q_v2.5.0_rc1');
    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.locator('main')).toContainText('lgbm_q_v2.5.0_rc1');
  });

  test('T3-06 (F6 x F7) + T3-07 (F6 x F5 + T2-F05-01): Public-to-auth motion cutoff & zero React Bits on auth routes', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    // Clear pre-authenticated beforeEach session so Start Audit exercises unauthenticated /login redirect
    await resetClientPersistence(page);
    await assertPublicMotionAndReducedMotion(page, '/');
    await page.goto('/how-it-works', { waitUntil: 'networkidle' });
    await page.goto('/pricing', { waitUntil: 'networkidle' });
    await page.getByRole('navigation', { name: 'Public navigation' }).getByRole('link', { name: 'Start Audit' }).click();
    await expect(page).toHaveURL(/\/login/);

    await authenticateOfflineSession(page, 'hq_ops');
    for (const route of AUTH_ROUTES) {
      await page.goto(route, { waitUntil: 'networkidle' });
      await assertZeroDecorativeAnimations(page);
      const publicSlotsCount = await page
        .locator('[data-slot="public-shiny-text"], [data-slot="public-squares-canvas"], [data-slot="slanted-section"]')
        .count();
      expect(publicSlotsCount, `Public React Bits / slanted element leaked into ${route}`).toBe(0);
    }
  });

  test('T3-08 (F7 x F9): Onboarding 90-day CSV persists and /forecasts works cleanly with Bangsar & SS2 Kopitiam', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await page
      .locator('input[type="file"][aria-label="Upload 90-day POS CSV"]')
      .setInputFiles(buildValidKopitiam90dCsv());
    await page.getByTestId('complete-onboarding-btn').click();
    await expect(page).toHaveURL(/\/today$/);

    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await page.getByRole('combobox', { name: 'Select Forecast Outlet' }).click();
    await page.getByRole('option', { name: /SS2 Kopitiam/i }).click();
    await expect(page.getByTestId('quantile-fan-chart-svg')).toBeVisible();
    await expect(page.getByTestId('forecast-grid-scroll')).toBeVisible();
  });

  test('T3-09 (F10 x F8): Renaming outlet in /settings propagates to /today outlet selector & header', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/settings', { waitUntil: 'networkidle' });
    await page.getByRole('tab', { name: /Outlets & Holidays/i }).click();
    await page.locator('#outlet-name-out_bangsar_01').fill('Bangsar Utama Kopitiam');
    await page.getByRole('button', { name: 'Save Outlets' }).click();
    await expect(page.getByText(/Outlets saved/i)).toBeVisible();

    await page.goto('/today', { waitUntil: 'networkidle' });
    await expect(page.locator('main')).toContainText('Bangsar Utama Kopitiam');
  });

  test('T3-10 (F3 x F8/F9): Yesterday forecast fallback banner synchronizes cleanly across /today and /forecasts', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/today', { waitUntil: 'networkidle' });
    await page.getByTestId('toggle-fallback-switch').click();
    await expect(page.getByTestId('fallback-banner')).toContainText('FALLBACK_PRIOR_HORIZON');
    await assertZeroDecorativeAnimations(page);

    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('forecasts-fallback-banner')).toContainText(
      'FALLBACK_PRIOR_HORIZON',
    );
    await assertZeroDecorativeAnimations(page);
  });

  test('T3-11 (F4 x F6/F8/F9): Documented 6-color palette and 3 typefaces from docs/03-frontend-design.md match live computed styles', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    const docText = fs.readFileSync(resolveFrontendDesignDocPath(), 'utf-8');
    const paletteSectionMatch = docText.match(
      /### 1\.1 Palette Tokens & Cultural Origins([\s\S]*?)### 1\.2/,
    );
    expect(paletteSectionMatch, 'Missing ### 1.1 Palette Tokens section').not.toBeNull();
    const paletteTableLines = paletteSectionMatch![1]
      .split(/\r?\n/)
      .filter((line) => line.trim().startsWith('|'))
      .join('\n');
    const docHexes = Array.from(
      new Set((paletteTableLines.match(/#[0-9A-Fa-f]{6}/g) ?? []).map((h) => h.toUpperCase())),
    );
    expect(docHexes.length).toBeGreaterThanOrEqual(4);
    expect(docHexes.length).toBeLessThanOrEqual(6);

    const typoSectionMatch = docText.match(/## 2\. Typefaces([\s\S]*?)## 3\./);
    expect(typoSectionMatch, 'Missing ## 2. Typefaces section').not.toBeNull();
    for (const face of ['Fraunces', 'Plus Jakarta Sans', 'JetBrains Mono']) {
      expect(typoSectionMatch![1]).toContain(face);
    }

    const expectedRgbs = new Set(docHexes.map(hexToRgb));
    const observedRgbs = new Set<string>();
    const observedFonts = new Set<string>();

    for (const route of ['/', '/today', '/forecasts'] as const) {
      await page.goto(route, { waitUntil: 'networkidle' });
      const snap = await page.evaluate(() => {
        const colors: string[] = [];
        const fonts: string[] = [];
        const nodes = [
          document.body,
          ...Array.from(document.querySelectorAll('h1, h2, p, a, button, td, [data-testid]')).slice(
            0,
            120,
          ),
        ];
        for (const el of nodes) {
          if (!el) continue;
          const cs = getComputedStyle(el);
          colors.push(cs.color, cs.backgroundColor);
          fonts.push(cs.fontFamily);
        }
        return { colors, fonts };
      });
      for (const c of snap.colors) observedRgbs.add(c);
      for (const f of snap.fonts) observedFonts.add(f);
    }

    const matchedRgbs = [...expectedRgbs].filter((rgb) => observedRgbs.has(rgb));
    expect(matchedRgbs.length, `Matched RGBs: ${matchedRgbs.join(', ')}`).toBeGreaterThanOrEqual(3);

    const joinedFonts = [...observedFonts].join(' | ');
    expect(joinedFonts).toMatch(/Fraunces/i);
    expect(joinedFonts).toMatch(/Plus Jakarta Sans/i);
    expect(joinedFonts).toMatch(/JetBrains Mono/i);
  });

  test('T3-12 (F2/F3 x F5-F10): Domain contract terms (RM/MYR, MYT, Cu/(Cu+Co), WAPE/Bias/Pinball, SeasonalNaive/AutoETS/LightGBM) consistent across UI', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    const collected: string[] = [];
    for (const route of ['/pricing', '/how-it-works', '/today', '/forecasts', '/waste', '/model-lab', '/settings']) {
      await page.goto(route, { waitUntil: 'networkidle' });
      collected.push(await page.locator('main').innerText());
    }
    const allUiText = collected.join('\n');
    expect(allUiText).toMatch(/\b(MYR|RM)\b/);
    expect(allUiText).toMatch(/\bMYT\b|Asia\/Kuala_Lumpur/i);
    expect(allUiText).toMatch(/Cu\s*\/\s*\(?\s*Cu\s*\+\s*Co/i);
    expect(allUiText).toMatch(/WAPE/i);
    expect(allUiText).toMatch(/Bias/i);
    expect(allUiText).toMatch(/Pinball/i);
    expect(allUiText).toMatch(/SeasonalNaive|seasonal[_-]naive/i);
    expect(allUiText).toMatch(/AutoETS|\bETS\b/i);
    expect(allUiText).toMatch(/LightGBM/i);
  });
});
