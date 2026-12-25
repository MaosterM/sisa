import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BacktestChart } from '@/components/charts/BacktestChart';
import { DriftChart } from '@/components/charts/DriftChart';
import { WasteBarChart, type EnrichedWasteLogRow } from '@/components/charts/WasteBarChart';
import { ForecastGrid } from '@/components/tables/ForecastGrid';
import { WasteGrid, type WasteGridRow } from '@/components/tables/WasteGrid';
import {
  buildForecastSeries,
  FIXTURE_BACKTEST_FOLDS,
  FIXTURE_DRIFT_SERIES,
  FIXTURE_INITIAL_WASTE_LOGS,
  SAMPLE_BUSINESS_DATE,
} from '@/data/fixtures';
import { resetApiProbeCacheForTests } from '@/lib/api';
import { getAccessToken, resetAuthStateForTests, setAuthSessionForTests } from '@/lib/auth';
import { createSisaQueryClient } from '@/lib/queries';
import {
  AUTH_SESSION_STORAGE_KEY,
  readStorage,
  resetAllSisaStorage,
  STORAGE_KEYS,
} from '@/lib/storage';
import { createSisaRouter } from '@/router';
import type { HourlyForecastPoint, OnboardingState } from '@/types/domain';

// --- Section 1: Test Harness & Response Builders ---

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function renderAt(initialPath: string) {
  const queryClient = createSisaQueryClient();
  const router = createSisaRouter();
  router.update({
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });

  const rendered = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );

  return { ...rendered, queryClient, router };
}

describe('Phase 6D — OnboardingPage, AppLayout & Chart/Grid Components', () => {
  beforeEach(() => {
    resetAllSisaStorage();
    resetAuthStateForTests();
    resetApiProbeCacheForTests();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    resetAuthStateForTests();
    resetApiProbeCacheForTests();
  });

  // --- Section 2: OnboardingPage POS Webhook & DataQualityReport Flow ---

  it('supports POS Webhook provider selection (StoreHub/FeedMe/Qashier/Loyverse), Connect POS readiness, and completion to /today', async () => {
    const user = userEvent.setup();
    setAuthSessionForTests('hq_ops');
    renderAt('/onboarding');

    expect(
      await screen.findByRole('heading', { name: /POS & 90-Day CSV Onboarding/i }),
    ).toBeInTheDocument();

    // Completion starts disabled until POS or CSV validation succeeds
    expect(screen.getByTestId('complete-onboarding-btn')).toBeDisabled();

    // Switch to POS Webhook Connector tab and inspect all 4 Malaysian POS providers
    await user.click(screen.getByRole('tab', { name: /POS Webhook Connector/i }));
    const providerTrigger = await screen.findByRole('combobox', {
      name: /Malaysian POS Provider/i,
    });
    await user.click(providerTrigger);

    expect(await screen.findByRole('option', { name: 'StoreHub POS' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'FeedMe POS' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Qashier POS' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Loyverse POS' })).toBeInTheDocument();

    // Select Loyverse POS and verify provider note updates
    await user.click(screen.getByRole('option', { name: 'Loyverse POS' }));
    expect(
      screen.getByText(/REST receipt sync with Asia\/Kuala_Lumpur offset/i),
    ).toBeInTheDocument();

    // Trigger Connect POS & Verify Readiness and inspect DataQualityReport metrics
    await user.click(screen.getByRole('button', { name: /Connect POS & Verify Readiness/i }));

    expect(await screen.findByText(/10,784 \/ 10,800/i)).toBeInTheDocument();
    expect(screen.getByText(/90 \/ 90 days/i)).toBeInTheDocument();
    expect(screen.getByText('Asia/Kuala_Lumpur')).toBeInTheDocument();
    expect(screen.getByText(/All SKUs matched to Menu Settings/i)).toBeInTheDocument();
    expect(screen.getByTestId('complete-onboarding-btn')).toBeEnabled();

    // Complete onboarding -> navigates to /today and persists POS state
    await user.click(screen.getByTestId('complete-onboarding-btn'));
    expect(
      await screen.findByRole('heading', { name: /Today's Kitchen Prep List/i }),
    ).toBeInTheDocument();

    const saved = readStorage<OnboardingState | null>(STORAGE_KEYS.ONBOARDING_STATE, null);
    expect(saved?.connectionMode).toBe('pos');
    expect(saved?.posProvider).toBe('loyverse');
    expect(saved?.dataQualityReport?.validRows).toBe(10_784);
    expect(saved?.dataQualityReport?.dateSpanDays).toBe(90);
    expect(saved?.dataQualityReport?.unmappedSkus).toEqual([]);
    expect(saved?.completedAtMyt).toMatch(/\+08:00$/);
  });

  it('saves Chain Profile and renders DataQualityReport unmappedSkus & MYT diagnostics on CSV upload', async () => {
    const user = userEvent.setup();
    setAuthSessionForTests('hq_ops');
    renderAt('/onboarding');

    const chainInput = await screen.findByLabelText(/Chain Name/i);
    await user.clear(chainInput);
    await user.type(chainInput, 'Kopi Test Malaysia');
    await user.click(screen.getByRole('button', { name: /Save Chain Profile/i }));
    expect(
      await screen.findByText(/Chain profile saved for Kopi Test Malaysia/i),
    ).toBeInTheDocument();

    // Upload a CSV containing 1 mapped SKU and 1 unmapped SKU with +08:00 timestamps
    const csvFile = new File(
      [
        'receipt_time_myt,outlet_code,item_sku,qty,unit_price_myr\n' +
          '2026-11-25T08:00:00+08:00,BGS-01,PST-KRP-01,10,3.50\n' +
          '2026-11-26T09:00:00+08:00,BGS-01,KUIH-UNKNOWN-99,5,2.00\n',
      ],
      'custom_unmapped.csv',
      { type: 'text/csv' },
    );
    await user.upload(screen.getByLabelText(/Upload 90-day POS CSV/i), csvFile);

    expect(await screen.findByText('2 / 2')).toBeInTheDocument();
    expect(screen.getByText('2 / 90 days')).toBeInTheDocument();
    expect(screen.getByText('Asia/Kuala_Lumpur')).toBeInTheDocument();
    const unmappedCard = screen.getByText('Unmapped SKUs').closest('div')!;
    expect(within(unmappedCard).getByText('1')).toBeInTheDocument();
    expect(within(unmappedCard).getByText('KUIH-UNKNOWN-99')).toBeInTheDocument();
  });

  // --- Section 3: AppLayout Role-Aware Navigation, Identity Badge & Logout ---

  it('renders role-aware navigation links and auth-identity-badge across supervisor, hq_ops, and ds_admin', async () => {
    // 1. supervisor -> Today, Waste only
    setAuthSessionForTests('supervisor');
    const sup = renderAt('/today');
    expect(await screen.findByTestId('auth-identity-badge')).toHaveTextContent(
      'AR · supervisor · chn_kopi_kawan',
    );
    const supNav = screen.getByRole('navigation', { name: /Authenticated workspace navigation/i });
    expect(within(supNav).getByRole('link', { name: /^Today$/i })).toBeInTheDocument();
    expect(within(supNav).getByRole('link', { name: /^Waste$/i })).toBeInTheDocument();
    expect(within(supNav).queryByRole('link', { name: /^Forecasts$/i })).not.toBeInTheDocument();
    expect(within(supNav).queryByRole('link', { name: /^Model Lab$/i })).not.toBeInTheDocument();
    expect(within(supNav).queryByRole('link', { name: /^Settings$/i })).not.toBeInTheDocument();
    expect(within(supNav).queryByRole('link', { name: /^Onboarding$/i })).not.toBeInTheDocument();
    expect(within(supNav).queryByRole('link', { name: /^Users$/i })).not.toBeInTheDocument();
    sup.unmount();

    // 2. hq_ops -> Today, Forecasts, Waste, Model Lab, Settings, Onboarding (no Users)
    setAuthSessionForTests('hq_ops');
    const hq = renderAt('/forecasts');
    expect(await screen.findByTestId('auth-identity-badge')).toHaveTextContent(
      'ML · hq_ops · chn_kopi_kawan',
    );
    const hqNav = screen.getByRole('navigation', { name: /Authenticated workspace navigation/i });
    for (const label of ['Today', 'Forecasts', 'Waste', 'Model Lab', 'Settings', 'Onboarding']) {
      expect(within(hqNav).getByRole('link', { name: new RegExp(`^${label}$`, 'i') })).toBeInTheDocument();
    }
    expect(within(hqNav).queryByRole('link', { name: /^Users$/i })).not.toBeInTheDocument();
    hq.unmount();

    // 3. ds_admin -> Forecasts, Model Lab, Settings, Onboarding, Users (no Today or Waste)
    setAuthSessionForTests('ds_admin');
    const ds = renderAt('/model-lab');
    expect(await screen.findByTestId('auth-identity-badge')).toHaveTextContent(
      'FH · ds_admin · chn_kopi_kawan',
    );
    const dsNav = screen.getByRole('navigation', { name: /Authenticated workspace navigation/i });
    for (const label of ['Forecasts', 'Model Lab', 'Settings', 'Onboarding', 'Users']) {
      expect(within(dsNav).getByRole('link', { name: new RegExp(`^${label}$`, 'i') })).toBeInTheDocument();
    }
    expect(within(dsNav).queryByRole('link', { name: /^Today$/i })).not.toBeInTheDocument();
    expect(within(dsNav).queryByRole('link', { name: /^Waste$/i })).not.toBeInTheDocument();
    ds.unmount();
  });

  it('invokes logout callback on logout-btn click, clears session, and navigates to /login', async () => {
    const user = userEvent.setup();
    let logoutCalled = false;

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/logout')) {
          logoutCalled = true;
          return jsonResponse({ status: 'ok' });
        }
        if (url.endsWith('/v1/auth/config')) {
          return jsonResponse({ demoLoginEnabled: false, appEnv: 'production', demoAccounts: [] });
        }
        return jsonResponse({}, 404);
      }),
    );

    setAuthSessionForTests('hq_ops');
    renderAt('/onboarding');

    const logoutBtn = await screen.findByTestId('logout-btn');
    await user.click(logoutBtn);

    expect(
      await screen.findByRole('heading', { name: /Sign in to Sisa Ops/i }),
    ).toBeInTheDocument();
    expect(logoutCalled).toBe(true);
    expect(getAccessToken()).toBeNull();
    expect(window.localStorage.getItem(AUTH_SESSION_STORAGE_KEY)).toBeNull();
  });

  // --- Section 4: Chart Components (BacktestChart, DriftChart, WasteBarChart) ---

  it('renders BacktestChart in wape & pinball modes with hover tooltip and empty state', () => {
    const { rerender } = render(<BacktestChart folds={FIXTURE_BACKTEST_FOLDS} metric="wape" />);

    expect(
      screen.getByText('8-Fold Rolling-Origin Backtest (WAPE %)'),
    ).toBeInTheDocument();
    const svgWape = screen.getByTestId('backtest-chart-svg');
    expect(svgWape).toHaveAttribute('aria-label', '8-fold rolling-origin backtest WAPE percentage');

    const hitRect = svgWape.querySelector('rect[fill="transparent"]');
    expect(hitRect).not.toBeNull();
    fireEvent.mouseMove(hitRect!, { clientX: 160, clientY: 100 });
    expect(screen.getByText(/LightGBM:/i)).toHaveTextContent('%');

    // Switch metric to pinball loss
    rerender(<BacktestChart folds={FIXTURE_BACKTEST_FOLDS} metric="pinball" />);
    expect(
      screen.getByText('8-Fold Rolling-Origin Backtest (Pinball Loss)'),
    ).toBeInTheDocument();
    expect(screen.getByTestId('backtest-chart-svg')).toHaveAttribute(
      'aria-label',
      '8-fold rolling-origin backtest Pinball loss',
    );

    // Empty state fallback
    rerender(<BacktestChart folds={[]} metric="wape" />);
    expect(screen.getByText(/No backtest fold metrics available/i)).toBeInTheDocument();
  });

  it('renders DriftChart across bias, coverage, and psi modes plus empty state', () => {
    const { rerender } = render(
      <DriftChart folds={FIXTURE_BACKTEST_FOLDS} driftPoints={FIXTURE_DRIFT_SERIES} mode="bias" />,
    );
    expect(screen.getByText(/Residual Bias Drift/i)).toBeInTheDocument();
    expect(screen.getByTestId('drift-chart-svg')).toHaveAttribute(
      'aria-label',
      'Model stability and drift chart (bias)',
    );

    // Coverage mode
    rerender(
      <DriftChart
        folds={FIXTURE_BACKTEST_FOLDS}
        driftPoints={FIXTURE_DRIFT_SERIES}
        mode="coverage"
      />,
    );
    expect(screen.getByText(/P10–P90 Interval Coverage/i)).toBeInTheDocument();
    expect(screen.getByTestId('drift-chart-svg')).toHaveAttribute(
      'aria-label',
      'Model stability and drift chart (coverage)',
    );

    // PSI mode renders threshold line (#B4361E)
    rerender(
      <DriftChart folds={FIXTURE_BACKTEST_FOLDS} driftPoints={FIXTURE_DRIFT_SERIES} mode="psi" />,
    );
    expect(screen.getByText(/Feature Distribution PSI/i)).toBeInTheDocument();
    const psiSvg = screen.getByTestId('drift-chart-svg');
    expect(psiSvg).toHaveAttribute('aria-label', 'Model stability and drift chart (psi)');
    expect(psiSvg.querySelector('line[stroke="#B4361E"]')).not.toBeNull();

    // Hover tooltip renders bias, coverage, and PSI telemetry
    const hitRect = psiSvg.querySelector('rect[fill="transparent"]');
    expect(hitRect).not.toBeNull();
    fireEvent.mouseMove(hitRect!, { clientX: 160, clientY: 100 });
    expect(screen.getByText(/Feature PSI:/i)).toBeInTheDocument();

    // Empty state fallback
    rerender(<DriftChart folds={[]} driftPoints={[]} mode="psi" />);
    expect(screen.getByText(/No drift telemetry points available/i)).toBeInTheDocument();
  });

  it('renders WasteBarChart in myr & kg aggregation modes, hover tooltip, and empty state', () => {
    const logs: EnrichedWasteLogRow[] = FIXTURE_INITIAL_WASTE_LOGS.map((entry) => ({
      ...entry,
      liveMyrLoss: entry.myrLoss,
    }));

    const { rerender } = render(<WasteBarChart logs={logs} metric="myr" />);
    expect(screen.getByText('Daily Waste Trend (MYR Loss)')).toBeInTheDocument();
    expect(screen.getByText('Ringgit Loss (RM)')).toBeInTheDocument();

    // Hover over first bar rect -> tooltip aggregates 2026-11-25 entries (RM 28.40 · 2.52 kg · 2 logged entries)
    const bars = screen.getByTestId('waste-bar-chart-svg').querySelectorAll('rect');
    expect(bars.length).toBe(3); // 24 Nov, 25 Nov, 26 Nov
    fireEvent.mouseMove(bars[1]);
    expect(screen.getByText(/2 logged entries/i)).toBeInTheDocument();
    expect(screen.getByText(/RM 28\.40/i)).toBeInTheDocument();
    fireEvent.mouseLeave(bars[1]);

    // Switch metric to kg
    rerender(<WasteBarChart logs={logs} metric="kg" />);
    expect(screen.getByText('Daily Waste Trend (Weight kg)')).toBeInTheDocument();
    expect(screen.getByText('Waste Weight (kg)')).toBeInTheDocument();

    // Empty state fallback
    rerender(<WasteBarChart logs={[]} metric="myr" />);
    expect(
      screen.getByText(/No waste entries recorded for the selected filter/i),
    ).toBeInTheDocument();
  });

  // --- Section 5: Virtualised Grids (ForecastGrid & WasteGrid) ---

  it('supports ForecastGrid column sorting toggles and empty state', async () => {
    const user = userEvent.setup();
    const series: HourlyForecastPoint[] = buildForecastSeries(
      'out_bangsar_01',
      'itm_curry_puff',
      1,
      undefined,
      undefined,
      SAMPLE_BUSINESS_DATE,
    ).slice(0, 5);

    const { rerender } = render(<ForecastGrid data={series} unitLabel="pcs" />);

    const scrollBox = screen.getByTestId('forecast-grid-scroll');
    const p50HeaderBtn = screen.getByRole('button', { name: /^P50$/i });
    const p50Th = p50HeaderBtn.closest('th')!;
    expect(p50Th).toHaveAttribute('aria-sort', 'none');

    // Click once -> descending P50 (highest P50 row first)
    await user.click(p50HeaderBtn);
    expect(p50Th).toHaveAttribute('aria-sort', 'descending');
    await waitFor(() => {
      const firstRowP50 = scrollBox.querySelector('tbody tr[data-index="0"] td:nth-child(3)');
      expect(firstRowP50?.textContent?.trim()).toBe(
        String(Math.max(...series.map((s) => s.p50))),
      );
    });

    // Click twice -> ascending P50 (lowest P50 row first)
    await user.click(p50HeaderBtn);
    expect(p50Th).toHaveAttribute('aria-sort', 'ascending');
    await waitFor(() => {
      const firstRowP50 = scrollBox.querySelector('tbody tr[data-index="0"] td:nth-child(3)');
      expect(firstRowP50?.textContent?.trim()).toBe(
        String(Math.min(...series.map((s) => s.p50))),
      );
    });

    // Empty state fallback
    rerender(<ForecastGrid data={[]} unitLabel="pcs" />);
    expect(
      screen.getByText(/No hourly forecast rows available for this selection/i),
    ).toBeInTheDocument();
  });

  it('supports WasteGrid column sorting toggles and empty state', async () => {
    const user = userEvent.setup();
    const rows: WasteGridRow[] = FIXTURE_INITIAL_WASTE_LOGS.map((entry) => ({
      ...entry,
      outletName: entry.outletId === 'out_bangsar_01' ? 'Bangsar Kopitiam' : 'Outlet',
      resolvedItemName: entry.itemName ?? entry.itemId,
      liveMyrLoss: entry.myrLoss,
    }));

    const { rerender } = render(<WasteGrid data={rows} />);

    const scrollBox = screen.getByTestId('waste-grid-scroll');
    const lossBtn = screen.getByRole('button', { name: /Loss \(MYR\)/i });
    const lossTh = lossBtn.closest('th')!;
    expect(lossTh).toHaveAttribute('aria-sort', 'none');

    // Click once -> descending Loss (RM 16.80 Nasi Lemak first)
    await user.click(lossBtn);
    expect(lossTh).toHaveAttribute('aria-sort', 'descending');
    await waitFor(() => {
      const firstItem = scrollBox.querySelector('tbody tr[data-index="0"] td:first-child');
      expect(firstItem?.textContent).toContain('Nasi Lemak Bungkus');
    });

    // Click twice -> ascending Loss (RM 7.80 Kaya Butter Toast first)
    await user.click(lossBtn);
    expect(lossTh).toHaveAttribute('aria-sort', 'ascending');
    await waitFor(() => {
      const firstItem = scrollBox.querySelector('tbody tr[data-index="0"] td:first-child');
      expect(firstItem?.textContent).toContain('Kaya Butter Toast');
    });

    // Empty state fallback
    rerender(<WasteGrid data={[]} />);
    expect(
      screen.getByText(/No waste log entries match the current outlet filter/i),
    ).toBeInTheDocument();
  });
});
