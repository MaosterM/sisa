import {
  authenticateOfflineSession,
  expect,
  resetClientPersistence,
  test,
} from '../fixtures/test-context';
import { assertMinTapTargets, assertZeroDecorativeAnimations } from '../helpers/assertions';

test.describe('08 — Tier 5 White-Box Adversarial E2E Checks', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientPersistence(page);
    await authenticateOfflineSession(page, 'hq_ops');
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

  test('T5-E2E-04: Nested storage corruption (HIGH-R2-1) recovers cleanly across /onboarding, /today, and /waste', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/', { waitUntil: 'load' });
    await page.evaluate(() => {
      localStorage.setItem(
        'sisa:settings',
        JSON.stringify({
          outlets: [
            {
              outletId: 'out_bangsar_01',
              chainId: 'chn_kopi_kawan',
              code: 'BGS-01',
              name: 'Bangsar Kopitiam',
              state: 'WPKL',
              weekendPattern: 'SAT_SUN',
              schoolGroup: 'B',
              stations: 'bad-stations',
            },
          ],
          items: [
            {
              itemId: 'itm_curry_puff',
              skuCode: 'PST-KRP-01',
              name: 'Curry Puff (Karipap)',
              station: 'Pastry Counter',
              unit: 'pcs',
              unitWeightKg: 0.085,
              batchSize: 1,
              unitCostMyr: 1.1,
              sellingPriceMyr: 3.5,
              marginCuMyr: 2.4,
              wasteCostCoMyr: 1.1,
              criticalRatio: 0.6857,
              posAliases: { bad: 1 },
            },
          ],
          updatedAtMyt: '2026-11-26T01:00:00+08:00',
        }),
      );
      localStorage.setItem(
        'sisa:onboarding-state',
        JSON.stringify({
          chainId: '__proto__',
          chainName: 'Kopi Kawan Malaysia Sdn Bhd',
          connectionMode: 'csv',
          posProvider: 'storehub',
          columnMapping: { timestamp: 'ts' },
          dataQualityReport: {
            totalRows: 10,
            validRows: 10,
            invalidRows: 0,
            duplicateRows: 0,
            dateSpanDays: 90,
            timezoneAssumed: 'Asia/Kuala_Lumpur',
            unmappedSkus: [],
            columnMapping: { timestamp: 'ts' },
            errors: 'not-an-array',
            warnings: 'bad-warnings',
          },
          completedAtMyt: null,
        }),
      );
    });

    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    await page.getByRole('button', { name: 'Save Chain Profile' }).click();
    await expect(page.getByText(/Chain profile saved for/i)).toBeVisible();
    await page.getByRole('button', { name: 'Load 90-Day Sample CSV' }).click();
    await expect(page.getByText(/90 \/ 90 days/i)).toBeVisible();

    // Seed posAliases: [null] before /today search
    await page.evaluate(() => {
      const raw = localStorage.getItem('sisa:settings');
      if (raw) {
        const parsed = JSON.parse(raw);
        parsed.items[0].posAliases = [null];
        localStorage.setItem('sisa:settings', JSON.stringify(parsed));
      }
    });
    await page.goto('/today', { waitUntil: 'networkidle' });
    await page.getByTestId('today-search-input').fill('karipap');
    await expect(page.getByText(/Curry Puff \(Karipap\)/i).first()).toBeVisible();

    // Seed waste log with unknown itemId and object itemName before /waste
    await page.evaluate(() => {
      localStorage.setItem(
        'sisa:waste-logs',
        JSON.stringify([
          {
            wasteLogId: 'wst_bad_1',
            outletId: 'out_bangsar_01',
            itemId: 'unknown_itm',
            itemName: {},
            businessDate: '2026-11-26',
            kg: 1.0,
            qtyUnits: 2,
            myrLoss: 3.0,
            reason: 'other',
            loggedAt: '2026-11-26T22:00:00+08:00',
          },
        ]),
      );
    });
    await page.goto('/waste', { waitUntil: 'networkidle' });
    await expect(page.getByRole('heading', { name: /10-Second Waste Log/i })).toBeVisible();
    await expect(page.getByTestId('waste-entry-count')).toHaveText('4');
  });
});
