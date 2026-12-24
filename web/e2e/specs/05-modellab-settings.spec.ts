import {
  authenticateOfflineSession,
  expect,
  resetClientPersistence,
  test,
} from '../fixtures/test-context';

async function selectRadixOption(
  page: import('@playwright/test').Page,
  triggerName: string | RegExp,
  optionName: string | RegExp,
): Promise<void> {
  await page.getByRole('combobox', { name: triggerName }).click();
  await page.getByRole('option', { name: optionName, exact: typeof optionName === 'string' }).click();
}

test.describe('05 — Model Lab & Settings (F10)', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientPersistence(page);
    await authenticateOfflineSession(page, 'ds_admin');
  });

  test('T1-F10-01 + T1-F10-02 + T2-F10-03: /model-lab renders backtest & drift Visx charts across viewports and model comparison metrics', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/model-lab', { waitUntil: 'networkidle' });

    await expect(
      page.getByRole('heading', { level: 1, name: /Model Lab/i }),
    ).toBeVisible();

    for (const vp of [
      { width: 1280, height: 800 },
      { width: 768, height: 1024 },
    ]) {
      await page.setViewportSize(vp);
      const backtestSvg = page.getByTestId('backtest-chart-svg');
      const driftSvg = page.getByTestId('drift-chart-svg');
      await expect(backtestSvg).toBeVisible();
      await expect(driftSvg).toBeVisible();

      const btBox = await backtestSvg.boundingBox();
      const drBox = await driftSvg.boundingBox();
      expect(btBox!.width).toBeGreaterThanOrEqual(200);
      expect(btBox!.height).toBeGreaterThanOrEqual(120);
      expect(drBox!.width).toBeGreaterThanOrEqual(200);
      expect(drBox!.height).toBeGreaterThanOrEqual(120);

      expect(await backtestSvg.locator('text').count()).toBeGreaterThanOrEqual(4);
      expect(await driftSvg.locator('text').count()).toBeGreaterThanOrEqual(4);
    }

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.getByRole('button', { name: 'Backtest: Pinball Loss' }).click();
    await page.getByRole('button', { name: 'Drift: Coverage' }).click();
    await page.getByRole('button', { name: 'Drift: PSI' }).click();

    const table = page.locator('main table').first();
    const tableText = await table.innerText();
    expect(tableText).toMatch(/SeasonalNaive/i);
    expect(tableText).toMatch(/AutoETS/i);
    expect(tableText).toMatch(/LightGBM/i);
    expect(tableText).toMatch(/WAPE/i);
    expect(tableText).toMatch(/Bias/i);
    expect(tableText).toMatch(/Pinball Loss/i);
    expect(await table.getByText('champion', { exact: true }).count()).toBe(1);
    expect(await table.getByText('challenger', { exact: true }).count()).toBeGreaterThanOrEqual(1);
  });

  test('T1-F10-03 + T2-F10-01 + T2-F10-02: Challenger promotion Cancel guard, Confirm persistence, and active champion self-promote guard', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/model-lab', { waitUntil: 'networkidle' });

    await expect(page.getByTestId('active-champion-badge')).toContainText('lgbm_q_v2.4.0');
    // Active champion row has no Promote button
    await expect(page.getByTestId('promote-btn-lgbm_q_v2.4.0')).toHaveCount(0);

    // Click Promote on challenger -> Cancel leaves champion unchanged across reload
    await page.getByTestId('promote-btn-lgbm_q_v2.5.0_rc1').click();
    await expect(page.getByRole('alertdialog')).toBeVisible();
    await page.getByRole('button', { name: 'Cancel' }).click();
    await expect(page.getByRole('alertdialog')).toHaveCount(0);

    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('active-champion-badge')).toContainText('lgbm_q_v2.4.0');

    // Promote again -> Confirm Promotion persists in sisa:model-champion across reload
    await page.getByTestId('promote-btn-lgbm_q_v2.5.0_rc1').click();
    await page.getByRole('button', { name: 'Confirm Promotion' }).click();
    await expect(page.getByTestId('active-champion-badge')).toContainText('lgbm_q_v2.5.0_rc1');

    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('active-champion-badge')).toContainText('lgbm_q_v2.5.0_rc1');
    const stored = await page.evaluate(() => localStorage.getItem('sisa:model-champion'));
    expect(stored).not.toBeNull();
    expect(JSON.parse(stored!).championModelId).toBe('lgbm_q_v2.5.0_rc1');
  });

  test('T1-F10-04 + T2-F10-04 + T2-F10-05: /settings Cu/(Cu+Co) guardrails, CR precision ~0.67, and persistence', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/settings', { waitUntil: 'networkidle' });

    await expect(
      page.getByRole('heading', { level: 1, name: /Outlets & Menu Economics/i }),
    ).toBeVisible();

    const karipapCard = page.getByTestId('item-settings-card-itm_curry_puff');
    const priceInput = karipapCard.locator('#price-itm_curry_puff');
    const costInput = karipapCard.locator('#cost-itm_curry_puff');

    // T2-F10-04a: Cu <= 0 guard (sellingPrice 1.00 <= unitCost 1.10)
    await priceInput.fill('1.00');
    await expect(karipapCard.getByRole('alert')).toContainText(/Cu <= 0/i);
    await expect(karipapCard.getByTestId('item-cr-itm_curry_puff')).toHaveText('CR 0.5000');

    // T2-F10-04b: Co <= 0 guard (negative unitCost -1)
    await priceInput.fill('3.50');
    await costInput.fill('-1');
    await expect(karipapCard).toContainText(/Overage Cost Floored \(Co <= 0\)/i);
    const crGuardText = await karipapCard.getByTestId('item-cr-itm_curry_puff').innerText();
    expect(crGuardText).not.toMatch(/NaN|Infinity/i);

    // T2-F10-05: Cu = 4.00, Co = 2.00 -> CR = 4/6 = 0.6667 (~0.67)
    await costInput.fill('2.00');
    await priceInput.fill('6.00');
    await expect(karipapCard.getByTestId('item-cr-itm_curry_puff')).toHaveText('CR 0.6667');

    await page.getByTestId('save-economics-btn').click();
    await expect(page.getByText(/Item economics saved/i)).toBeVisible();

    await page.reload({ waitUntil: 'networkidle' });
    await expect(page.getByTestId('item-cr-itm_curry_puff')).toHaveText('CR 0.6667');

    const settingsRaw = await page.evaluate(() => localStorage.getItem('sisa:settings'));
    expect(settingsRaw).not.toBeNull();
    const settings = JSON.parse(settingsRaw!);
    const karipap = settings.items.find((i: { itemId: string }) => i.itemId === 'itm_curry_puff');
    expect(karipap.criticalRatio).toBeCloseTo(2 / 3, 2);
  });

  test('T1-F10-05: ds_admin manages chain user directory via /settings -> /users CRUD', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/settings', { waitUntil: 'networkidle' });
    await page.getByTestId('manage-users-link').click();
    await expect(page).toHaveURL(/\/users$/);
    await expect(
      page.getByRole('heading', { level: 1, name: /Chain User Directory/i }),
    ).toBeVisible();

    await page.getByTestId('new-user-fullname').fill('Nurul Huda');
    await page.getByTestId('new-user-email').fill('nurul.e2e@sisa.local');
    await page.getByTestId('new-user-password').fill('StrongPass123!');
    await selectRadixOption(page, 'New User Role', 'Outlet Supervisor');
    await page.getByTestId('create-user-submit-btn').click();

    await expect(page.getByTestId('users-notice-banner')).toContainText(/NH/i);
    const nurulRow = page.locator('tbody tr', { hasText: 'Nurul Huda' });
    await expect(nurulRow).toBeVisible();
    await nurulRow.getByRole('button', { name: /Edit/i }).click();

    await selectRadixOption(page, 'Edit User Role', 'HQ Ops Manager');
    await page.getByTestId('save-user-edit-btn').click();
    await expect(nurulRow).toContainText(/HQ Ops Manager/i);
  });
});
