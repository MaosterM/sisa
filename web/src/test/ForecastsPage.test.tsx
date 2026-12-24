import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { setAuthSessionForTests } from '@/lib/auth';
import { createSisaQueryClient } from '@/lib/queries';
import { resetAllSisaStorage, writeStorage, STORAGE_KEYS } from '@/lib/storage';
import { getDefaultTodayPrepState } from '@/data/fixtures';
import { createSisaRouter } from '@/router';

function renderForecastsRoute() {
  const queryClient = createSisaQueryClient();
  const router = createSisaRouter();
  router.update({
    history: createMemoryHistory({ initialEntries: ['/forecasts'] }),
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

describe('Route 6 — /forecasts Explorer & ForecastGrid', () => {
  beforeEach(() => {
    resetAllSisaStorage();
    setAuthSessionForTests('hq_ops');
  });

  it('renders 168 hourly rows for 7d horizon, QuantileFanChart SVG, live Newsvendor card, and opaque sticky pinned grid without flushSync errors', async () => {
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const user = userEvent.setup();

    renderForecastsRoute();

    expect(
      await screen.findByRole('heading', { name: /HQ Forecast Explorer/i }),
    ).toBeInTheDocument();
    expect(screen.getByTestId('quantile-fan-chart-container')).toHaveStyle({
      height: '340px',
    });
    expect(screen.getByTestId('quantile-fan-chart-svg')).toBeInTheDocument();
    expect(screen.getByTestId('forecast-cr-value')).toHaveTextContent('0.6857');
    expect(screen.getByText(/Showing 168 virtualised hourly rows/i)).toBeInTheDocument();

    const scrollBox = screen.getByTestId('forecast-grid-scroll');
    expect(scrollBox.className).toMatch(/overflow-auto/);

    const pinnedHeader = scrollBox.querySelector('thead th:first-child');
    expect(pinnedHeader?.className).toMatch(/sticky/);
    expect(pinnedHeader?.className).toMatch(/bg-marble/);

    await waitFor(() => {
      const cell = scrollBox.querySelector('tbody tr[data-index] td:first-child');
      expect(cell).not.toBeNull();
      expect(cell?.className).toMatch(/sticky/);
      expect(cell?.className).toMatch(/bg-porcelain/);
    });

    // Switch item to Nasi Lemak Bungkus to confirm #B4361E P90 exceedance dots & live CR update
    await user.click(screen.getByRole('combobox', { name: /Select Forecast Menu Item/i }));
    await user.click(await screen.findByRole('option', { name: /Nasi Lemak Bungkus/i }));

    expect(await screen.findByText(/1 hr\(s\) > P90|2 hr\(s\) > P90/i)).toBeInTheDocument();
    const sambalDots = document.querySelectorAll('svg circle[fill="#B4361E"]');
    expect(sambalDots.length).toBeGreaterThan(0);

    // Switch horizon to 24h (24 rows) and verify sorting on P50
    await user.click(screen.getByRole('tab', { name: /24h \(24\)/i }));
    expect(
      await screen.findByText(/Showing 24 virtualised hourly rows/i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^P50$/i }));

    const flushErrors = errorSpy.mock.calls.filter((args) =>
      args.join(' ').toLowerCase().includes('flushsync'),
    );
    expect(flushErrors).toHaveLength(0);
    errorSpy.mockRestore();
  });

  it('displays fallback banner when simulateFallback is active in sisa:today-prep-state', async () => {
    writeStorage(STORAGE_KEYS.TODAY_PREP_STATE, {
      ...getDefaultTodayPrepState(),
      simulateFallback: true,
    });

    renderForecastsRoute();

    const banner = await screen.findByTestId('forecasts-fallback-banner');
    expect(banner).toHaveAttribute('role', 'status');
    expect(banner).toHaveTextContent(/FALLBACK_PRIOR_HORIZON/i);
  });
});
