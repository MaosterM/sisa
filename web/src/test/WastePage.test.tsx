import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setAuthSessionForTests } from '@/lib/auth';
import { createSisaQueryClient } from '@/lib/queries';
import { readStorage, resetAllSisaStorage, STORAGE_KEYS } from '@/lib/storage';
import { createSisaRouter } from '@/router';
import type { WasteLogEntry } from '@/types/domain';

function renderWasteRoute() {
  const queryClient = createSisaQueryClient();
  const router = createSisaRouter();
  router.update({
    history: createMemoryHistory({ initialEntries: ['/waste'] }),
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

describe('Route 7 — /waste 10-Second Entry, WasteBarChart & WasteGrid', () => {
  beforeEach(() => {
    resetAllSisaStorage();
    setAuthSessionForTests('hq_ops');
  });

  it('displays weekly kg/MYR totals, renders WasteBarChart SVG without NaN, and logs a new waste entry cleanly', async () => {
    const user = userEvent.setup();
    renderWasteRoute();

    expect(
      await screen.findByRole('heading', { name: /10-Second Waste Log/i }),
    ).toBeInTheDocument();

    expect(screen.getByTestId('waste-total-myr')).toHaveTextContent('RM 49.40');
    expect(screen.getByTestId('waste-total-kg')).toHaveTextContent('4.38 kg');
    expect(screen.getByTestId('waste-entry-count')).toHaveTextContent('4');

    expect(screen.getByTestId('waste-bar-chart-container')).toHaveStyle({
      height: '260px',
    });
    const chartSvg = screen.getByTestId('waste-bar-chart-svg');
    expect(chartSvg).toBeInTheDocument();
    for (const rect of chartSvg.querySelectorAll('rect')) {
      expect(rect.getAttribute('height')).not.toContain('NaN');
      expect(rect.getAttribute('width')).not.toContain('NaN');
    }

    // 10-second entry flow: default item Curry Puff (Co RM 1.10), tap +5 -> qty 10 (RM 11.00) -> Submit
    await user.click(screen.getByRole('button', { name: '+5' }));
    await user.click(screen.getByRole('button', { name: /Over-prepped/i }));
    await user.click(screen.getByTestId('submit-waste-btn'));

    expect(await screen.findByTestId('waste-entry-count')).toHaveTextContent('5');
    expect(screen.getByTestId('waste-total-myr')).toHaveTextContent('RM 60.40');

    const stored = readStorage<WasteLogEntry[]>(STORAGE_KEYS.WASTE_LOGS, []);
    expect(stored).toHaveLength(5);
    expect(stored[0].qtyUnits).toBe(10);
    expect(stored[0].myrLoss).toBe(11);
    expect(stored[0].reason).toBe('over_prepped');

    // Verify WasteGrid sticky column & sorting
    const gridScroll = screen.getByTestId('waste-grid-scroll');
    expect(gridScroll.querySelector('thead th:first-child')?.className).toMatch(
      /sticky.*bg-marble/,
    );
    await user.click(screen.getByRole('button', { name: /Loss \(MYR\)/i }));
  });
});
