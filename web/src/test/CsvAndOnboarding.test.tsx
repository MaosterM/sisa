import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { FIXTURE_MENU_ITEMS, generateSample90DayCsv } from '@/data/fixtures';
import { setAuthSessionForTests } from '@/lib/auth';
import {
  evaluateCsvDataQuality,
  normalizeCsvHeaders,
  parseCsvText,
  suggestColumnMapping,
} from '@/lib/csv';
import { createSisaQueryClient } from '@/lib/queries';
import { readStorage, resetAllSisaStorage, STORAGE_KEYS } from '@/lib/storage';
import { createSisaRouter } from '@/router';
import type { OnboardingState } from '@/types/domain';

describe('CSV Parser & Data Quality Engine (lib/csv.ts)', () => {
  it('parses the 90-day sample Malaysian POS CSV with 90 inclusive days and zero errors', () => {
    const csvText = generateSample90DayCsv();
    const parsed = parseCsvText(csvText);
    expect(parsed.headers).toEqual([
      'receipt_time_myt',
      'outlet_code',
      'item_sku',
      'qty',
      'unit_price_myr',
    ]);
    expect(parsed.rows).toHaveLength(360); // 90 days * 4 items

    const mapping = suggestColumnMapping(parsed.headers);
    expect(mapping).toEqual({
      timestamp: 'receipt_time_myt',
      outlet: 'outlet_code',
      sku: 'item_sku',
      units_sold: 'qty',
      price: 'unit_price_myr',
    });

    const report = evaluateCsvDataQuality(
      parsed.headers,
      parsed.rows,
      mapping,
      FIXTURE_MENU_ITEMS,
      'csv',
    );
    expect(report.dateSpanDays).toBe(90);
    expect(report.validRows).toBe(360);
    expect(report.invalidRows).toBe(0);
    expect(report.timezoneAssumed).toBe('Asia/Kuala_Lumpur');
    expect(report.unmappedSkus).toHaveLength(0);
    expect(report.isReadyToComplete).toBe(true);
  });

  it('handles reordered headers, BOM, quoted fields with commas, DD/MM/YYYY MYT dates, and RM prefix', () => {
    const raw =
      '\uFEFF"price_myr","branch","item","sold_at","qty_sold"\r\n' +
      '"RM 3.50","BGS-01","Curry Puff, Special","26/11/2026 08:15","12"\r\n' +
      '"MYR 4.80","BGS-01","Kaya Butter Toast","26/11/2026 09:00","8"\r\n';
    const parsed = parseCsvText(raw);
    const mapping = suggestColumnMapping(parsed.headers);
    expect(mapping).toEqual({
      timestamp: 'sold_at',
      outlet: 'branch',
      sku: 'item',
      units_sold: 'qty_sold',
      price: 'price_myr',
    });

    const report = evaluateCsvDataQuality(
      parsed.headers,
      parsed.rows,
      mapping,
      FIXTURE_MENU_ITEMS,
    );
    expect(report.validRows).toBe(2);
    expect(report.dateSpanDays).toBe(1);
    expect(report.timezoneAssumed).toBe('naive_tz_assumed_myt');
    expect(report.unmappedSkus).toEqual(['Curry Puff, Special']);
    expect(report.isReadyToComplete).toBe(true);
    expect(report.warnings?.some((w) => w.includes('< 90-day'))).toBe(true);
  });

  it('blocks empty files, missing mapped columns, and duplicate column mappings', () => {
    const emptyReport = evaluateCsvDataQuality([], [], {}, FIXTURE_MENU_ITEMS);
    expect(emptyReport.isReadyToComplete).toBe(false);
    expect(emptyReport.errors?.[0]).toMatch(/empty/i);

    const parsed = parseCsvText(
      'ts,outlet,sku,qty,price\n2026-11-26,BGS-01,PST-KRP-01,10,3.50\n',
    );

    const missingColReport = evaluateCsvDataQuality(
      parsed.headers,
      parsed.rows,
      { timestamp: 'ts', outlet: 'outlet', sku: '', units_sold: 'qty', price: 'price' },
      FIXTURE_MENU_ITEMS,
    );
    expect(missingColReport.isReadyToComplete).toBe(false);
    expect(missingColReport.errors?.some((e) => e.includes('Missing required'))).toBe(true);

    const dupColReport = evaluateCsvDataQuality(
      parsed.headers,
      parsed.rows,
      { timestamp: 'ts', outlet: 'ts', sku: 'sku', units_sold: 'qty', price: 'price' },
      FIXTURE_MENU_ITEMS,
    );
    expect(dupColReport.isReadyToComplete).toBe(false);
    expect(dupColReport.errors?.some((e) => e.includes('Duplicate column'))).toBe(true);
  });

  it('rejects bad calendar dates, negative quantities, and non-numeric prices', () => {
    const raw = [
      'timestamp,outlet,sku,units_sold,price',
      '2026-02-30,BGS-01,PST-KRP-01,10,3.50', // invalid Feb 30
      '2026-11-26,BGS-01,PST-KRP-01,-4,3.50', // negative qty
      '2026-11-26,BGS-01,PST-KRP-01,10,abc', // non-numeric price
      '2026-11-26,BGS-01,PST-KRP-01,10,3.50', // valid
    ].join('\n');
    const parsed = parseCsvText(raw);
    const mapping = suggestColumnMapping(parsed.headers);
    const report = evaluateCsvDataQuality(
      parsed.headers,
      parsed.rows,
      mapping,
      FIXTURE_MENU_ITEMS,
    );
    expect(report.totalRows).toBe(4);
    expect(report.validRows).toBe(1);
    expect(report.invalidRows).toBe(3);
    expect(report.invalidReasons).toEqual({
      badDates: 1,
      badQuantities: 1,
      badPrices: 1,
      missingRequiredValues: 0,
    });
  });

  it('preserves positional column indices for blank middle headers and disambiguates duplicate raw headers', () => {
    expect(
      normalizeCsvHeaders(['timestamp', '', 'outlet', 'price', 'price', 'price']),
    ).toEqual(['timestamp', 'Column 2', 'outlet', 'price', 'price (2)', 'price (3)']);

    const raw = [
      'timestamp,,outlet,sku,units_sold,price,price',
      '2026-11-26T08:00:00+08:00,ignored_blank,BGS-01,PST-KRP-01,10,3.50,99.00',
    ].join('\n');

    const parsed = parseCsvText(raw);
    expect(parsed.headers).toEqual([
      'timestamp',
      'Column 2',
      'outlet',
      'sku',
      'units_sold',
      'price',
      'price (2)',
    ]);

    const mapping = suggestColumnMapping(parsed.headers);
    expect(mapping).toEqual({
      timestamp: 'timestamp',
      outlet: 'outlet',
      sku: 'sku',
      units_sold: 'units_sold',
      price: 'price',
    });

    const report = evaluateCsvDataQuality(
      parsed.headers,
      parsed.rows,
      mapping,
      FIXTURE_MENU_ITEMS,
    );
    expect(report.validRows).toBe(1);
    expect(report.totalRevenueMyr).toBe(35);
    expect(report.isReadyToComplete).toBe(true);

    // Explicitly mapping the disambiguated second price column targets index 6 (99.00)
    const secondPriceReport = evaluateCsvDataQuality(
      parsed.headers,
      parsed.rows,
      { ...mapping, price: 'price (2)' },
      FIXTURE_MENU_ITEMS,
    );
    expect(secondPriceReport.totalRevenueMyr).toBe(990);
  });
});

describe('Route 4 — /onboarding Interactive Workflow', () => {
  beforeEach(() => {
    resetAllSisaStorage();
    setAuthSessionForTests('hq_ops');
  });

  it('loads 90-day sample CSV, allows column remapping, and completes onboarding to /today', async () => {
    const user = userEvent.setup();
    const queryClient = createSisaQueryClient();
    const router = createSisaRouter();
    router.update({
      history: createMemoryHistory({ initialEntries: ['/onboarding'] }),
    });

    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    );

    const completeBtn = await screen.findByTestId('complete-onboarding-btn');
    expect(completeBtn).toBeDisabled();

    await user.click(screen.getByRole('button', { name: /Load 90-Day Sample CSV/i }));
    expect(await screen.findByText(/90 \/ 90 days/i)).toBeInTheDocument();
    expect(screen.getByTestId('complete-onboarding-btn')).toBeEnabled();

    // Verify duplicate mapping blocks completion
    await user.click(screen.getByRole('combobox', { name: /Map outlet column/i }));
    await user.click(
      await screen.findByRole('option', { name: 'receipt_time_myt' }),
    );
    expect(await screen.findByRole('alert')).toHaveTextContent(/Duplicate column/i);
    expect(screen.getByTestId('complete-onboarding-btn')).toBeDisabled();

    // Restore valid mapping
    await user.click(screen.getByRole('combobox', { name: /Map outlet column/i }));
    await user.click(await screen.findByRole('option', { name: 'outlet_code' }));
    expect(screen.getByTestId('complete-onboarding-btn')).toBeEnabled();

    await user.click(screen.getByTestId('complete-onboarding-btn'));

    expect(
      await screen.findByRole('heading', { name: /Today's Kitchen Prep List/i }),
    ).toBeInTheDocument();

    const saved = readStorage<OnboardingState | null>(
      STORAGE_KEYS.ONBOARDING_STATE,
      null,
    );
    expect(saved?.completedAtMyt).toMatch(/\+08:00$/);
    expect(saved?.dataQualityReport?.dateSpanDays).toBe(90);
  });

  it('renders uploaded CSVs with blank middle and duplicate raw headers cleanly without React key collisions', async () => {
    const user = userEvent.setup();
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const queryClient = createSisaQueryClient();
    const router = createSisaRouter();
    router.update({
      history: createMemoryHistory({ initialEntries: ['/onboarding'] }),
    });

    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    );

    const csvFile = new File(
      [
        'timestamp,,outlet,sku,units_sold,price,price\n' +
          '2026-11-26T08:00:00+08:00,meta_note,BGS-01,PST-KRP-01,10,3.50,4.00\n',
      ],
      'dup_and_blank_headers.csv',
      { type: 'text/csv' },
    );

    const fileInput = await screen.findByLabelText(/Upload 90-day POS CSV/i);
    await user.upload(fileInput, csvFile);

    expect(await screen.findByText(/1 \/ 1/i)).toBeInTheDocument();
    expect(screen.getByTestId('complete-onboarding-btn')).toBeEnabled();

    await user.click(screen.getByRole('combobox', { name: /Map price column/i }));
    expect(await screen.findByRole('option', { name: 'price' })).toBeInTheDocument();
    expect(await screen.findByRole('option', { name: 'price (2)' })).toBeInTheDocument();
    expect(await screen.findByRole('option', { name: 'Column 2' })).toBeInTheDocument();

    const keyErrors = errorSpy.mock.calls.filter((args) =>
      args.join(' ').toLowerCase().includes('same key'),
    );
    expect(keyErrors).toHaveLength(0);
    errorSpy.mockRestore();
  });
});
