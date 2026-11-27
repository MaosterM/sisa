import {
  buildMalformedBadDatesCsv,
  buildMalformedEmptyCsv,
  buildMalformedMissingColumnsCsv,
  buildMalformedNegativeQtyCsv,
  buildReorderedHeaders90dCsv,
  buildValidKopitiam90dCsv,
  buildWarningShort7dCsv,
} from '../fixtures/csv';
import { expect, resetClientPersistence, test } from '../fixtures/test-context';
import { assertZeroDecorativeAnimations } from '../helpers/assertions';

async function selectRadixOption(
  page: import('@playwright/test').Page,
  triggerName: string | RegExp,
  optionName: string | RegExp,
): Promise<void> {
  const trigger = page.getByRole('combobox', { name: triggerName });
  await trigger.click();
  await page.getByRole('option', { name: optionName, exact: typeof optionName === 'string' }).click();
}

test.describe('02 — Sign-In & Onboarding Flow (F7)', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientPersistence(page);
  });

  test('T1-F07-01: Sign-in controls and both POS Webhook Connector and 90-Day CSV Upload channels are accessible', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });

    await expect(
      page.getByRole('heading', { level: 1, name: /Sign-In & POS \/ 90-Day CSV Onboarding/i }),
    ).toBeVisible();

    await page.getByLabel(/Chain Name/i).fill('Kopi Warisan Sdn Bhd');
    await page.getByLabel(/Operator Email/i).fill('supervisor@kopiwarisan.my');
    await selectRadixOption(page, 'Workspace Role', 'Outlet Supervisor');
    await page.getByRole('button', { name: 'Save Sign-In Profile' }).click();
    await expect(page.getByText(/Profile saved for supervisor@kopiwarisan\.my/i)).toBeVisible();

    // CSV upload tab is default and exposes file input
    await expect(page.getByRole('tab', { name: /90-Day POS CSV Upload/i })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    await expect(page.locator('input[type="file"][aria-label="Upload 90-day POS CSV"]')).toHaveCount(
      1,
    );

    // POS webhook connector tab exposes Malaysian POS providers & verification button
    await page.getByRole('tab', { name: /POS Webhook Connector/i }).click();
    await expect(page.getByRole('combobox', { name: 'Malaysian POS Provider' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Connect POS & Verify Readiness' })).toBeVisible();
  });

  test('T1-F07-02 + T1-F07-03 + T1-F07-04 + T1-F07-05: Reordered & canonical 90-day CSV mapping, quality report, and /today persistence', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });

    const fileInput = page.locator('input[type="file"][aria-label="Upload 90-day POS CSV"]');

    // 1. T1-F07-03: Upload non-canonical, reordered headers CSV
    await fileInput.setInputFiles(buildReorderedHeaders90dCsv());
    await expect(page.getByText(/Loaded file: reordered-kopitiam-90d\.csv/i)).toBeVisible();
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

    // Interactive unmap -> blocking error -> remap back
    await selectRadixOption(page, 'Map sku column', '-- Unmapped --');
    await expect(page.getByRole('alert')).toContainText(/Missing required column mapping: sku/i);
    await expect(page.getByTestId('complete-onboarding-btn')).toBeDisabled();

    // Interactive duplicate mapping -> blocking error
    await selectRadixOption(page, 'Map sku column', 'date_myt');
    await expect(page.getByRole('alert')).toContainText(/Duplicate|mapped to multiple/i);
    await expect(page.getByTestId('complete-onboarding-btn')).toBeDisabled();

    // Remap back to item_title -> clean report
    await selectRadixOption(page, 'Map sku column', 'item_title');
    await expect(page.getByRole('alert')).toHaveCount(0);
    await expect(page.locator('main')).toContainText('540 / 540');
    await expect(page.locator('main')).toContainText(/90\s*\/\s*90\s*days/i);
    await expect(page.locator('main')).toContainText(/Invalid:\s*0/i);
    await expect(page.locator('main')).toContainText(/Asia\/Kuala_Lumpur/i);
    await expect(page.locator('main')).toContainText(/Ready for \/today/i);

    // 2. Upload canonical valid-kopitiam-90d.csv & complete onboarding
    await fileInput.setInputFiles(buildValidKopitiam90dCsv());
    await expect(page.getByText(/Loaded file: valid-kopitiam-90d\.csv/i)).toBeVisible();
    await expect(page.locator('main')).toContainText('540 / 540');
    await expect(page.locator('main')).toContainText(/Invalid:\s*0/i);
    await expect(page.getByTestId('complete-onboarding-btn')).toBeEnabled();

    await page.getByTestId('complete-onboarding-btn').click();
    await expect(page).toHaveURL(/\/today$/);

    const persistedRaw = await page.evaluate(() => localStorage.getItem('sisa:onboarding-state'));
    expect(persistedRaw).not.toBeNull();
    const persisted = JSON.parse(persistedRaw!);
    expect(persisted.uploadedFileName).toBe('valid-kopitiam-90d.csv');
    expect(persisted.completedAtMyt).toBeTruthy();
    expect(persisted.dataQualityReport.validRows).toBe(540);
    expect(persisted.dataQualityReport.dateSpanDays).toBe(90);

    // Survives reload on /today
    await page.reload({ waitUntil: 'networkidle' });
    await expect(page).toHaveURL(/\/today$/);
    const afterReloadRaw = await page.evaluate(() => localStorage.getItem('sisa:onboarding-state'));
    expect(afterReloadRaw).toEqual(persistedRaw);
  });

  test('T2-F07-01: Empty 0-byte CSV is rejected with user-visible error and blocks completion', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await page
      .locator('input[type="file"][aria-label="Upload 90-day POS CSV"]')
      .setInputFiles(buildMalformedEmptyCsv());

    await expect(page.getByRole('alert')).toContainText(/empty|no data rows/i);
    await expect(page.getByTestId('complete-onboarding-btn')).toBeDisabled();
  });

  test('T2-F07-02: CSV missing required columns flags missing mappings and blocks completion', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await page
      .locator('input[type="file"][aria-label="Upload 90-day POS CSV"]')
      .setInputFiles(buildMalformedMissingColumnsCsv());

    const alert = page.getByRole('alert');
    await expect(alert).toContainText(/sku/i);
    await expect(alert).toContainText(/units_sold/i);
    await expect(alert).toContainText(/price/i);
    await expect(page.getByTestId('complete-onboarding-btn')).toBeDisabled();
  });

  test('T2-F07-03: Malformed bad dates CSV surfaces 4 invalid rows and MYT diagnostics without crashing', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    await page
      .locator('input[type="file"][aria-label="Upload 90-day POS CSV"]')
      .setInputFiles(buildMalformedBadDatesCsv());

    await expect(page.locator('main')).toContainText(/Invalid:\s*4/i);
    await expect(page.locator('main')).toContainText(/4 row\(s\) rejected/i);
    await expect(page.locator('main')).toContainText(/3 bad date/i);
    await expect(page.locator('main')).toContainText(/Asia\/Kuala_Lumpur|MYT/i);
  });

  test('T2-F07-04: Negative/non-numeric quantities flagged and 7-day history triggers <90d coverage warning', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    const fileInput = page.locator('input[type="file"][aria-label="Upload 90-day POS CSV"]');

    await fileInput.setInputFiles(buildMalformedNegativeQtyCsv());
    await expect(page.locator('main')).toContainText(/Invalid:\s*4/i);
    await expect(page.locator('main')).toContainText(/3 invalid qty/i);
    await expect(page.locator('main')).toContainText(/1 invalid MYR price/i);

    await fileInput.setInputFiles(buildWarningShort7dCsv());
    await expect(page.locator('main')).toContainText(/7\s*\/\s*90\s*days/i);
    await expect(page.locator('main')).toContainText(/7 days.*< 90-day recommended history/i);
  });

  test('T2-F07-05: Repeated POS <-> CSV tab switching keeps clean state and zero decorative animations', async ({
    page,
    runtimeGuard: _runtimeGuard,
  }) => {
    await page.goto('/onboarding', { waitUntil: 'networkidle' });
    const csvTab = page.getByRole('tab', { name: /90-Day POS CSV Upload/i });
    const posTab = page.getByRole('tab', { name: /POS Webhook Connector/i });

    for (let i = 0; i < 3; i++) {
      await posTab.click();
      await expect(posTab).toHaveAttribute('aria-selected', 'true');
      await csvTab.click();
      await expect(csvTab).toHaveAttribute('aria-selected', 'true');
    }

    await expect(page.getByRole('alert')).toHaveCount(0);
    await assertZeroDecorativeAnimations(page);
  });
});
