import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setAuthSessionForTests } from '@/lib/auth';
import { createSisaQueryClient } from '@/lib/queries';
import { readStorage, resetAllSisaStorage, STORAGE_KEYS } from '@/lib/storage';
import { createSisaRouter } from '@/router';
import type { TodayPrepPersistedState } from '@/types/domain';

function renderTodayRoute() {
  const queryClient = createSisaQueryClient();
  const router = createSisaRouter();
  router.update({
    history: createMemoryHistory({ initialEntries: ['/today'] }),
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

describe('Route 5 — /today Tablet Prep List & Offline Persistence', () => {
  beforeEach(() => {
    resetAllSisaStorage();
    setAuthSessionForTests('supervisor');
  });

  it('renders station tabs, MYT hour groups, counters, and >=48px tap-target classes across <main>', async () => {
    renderTodayRoute();

    expect(
      await screen.findByRole('heading', { name: /Today's Kitchen Prep List/i }),
    ).toBeInTheDocument();
    expect(screen.getByText(/08:00 MYT — Morning Rush/i)).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Pastry Counter/i })).toBeInTheDocument();

    const mainEl = document.querySelector('main');
    expect(mainEl).not.toBeNull();
    // Ensure zero tiny 28px ui/switch elements inside <main>
    expect(mainEl?.querySelector('[data-slot="switch"]')).toBeNull();

    // Every interactive button/tab inside <main> enforces min-h-12 (>=48px)
    const buttons = Array.from(mainEl?.querySelectorAll('button, a, [role="tab"]') ?? []);
    expect(buttons.length).toBeGreaterThan(10);
    for (const el of buttons) {
      expect(el.className).toMatch(/min-h-12/);
    }
  });

  it('persists +/- quantity overrides, checkoffs, and fallback banner toggle in sisa:today-prep-state', async () => {
    const user = userEvent.setup();
    renderTodayRoute();

    const targetCardId = 'tsk_out_bangsar_01_itm_curry_puff_08';
    const card = await screen.findByTestId(`prep-card-${targetCardId}`);
    expect(within(card).getByTestId(`prep-qty-${targetCardId}`)).toHaveTextContent(
      '47 pcs',
    );

    const incBtn = within(card).getByRole('button', {
      name: /Increase Curry Puff \(Karipap\) at 08:00 MYT/i,
    });
    await user.click(incBtn);
    expect(within(card).getByTestId(`prep-qty-${targetCardId}`)).toHaveTextContent(
      '48 pcs',
    );

    const toggleBtn = within(card).getByTestId(`prep-toggle-${targetCardId}`);
    await user.click(toggleBtn);
    expect(toggleBtn).toHaveTextContent(/Completed/i);

    // Toggle 04:00 MYT Fallback Banner
    const fallbackSwitch = screen.getByTestId('toggle-fallback-switch');
    await user.click(fallbackSwitch);
    const banner = await screen.findByTestId('fallback-banner');
    expect(banner).toHaveAttribute('role', 'status');
    expect(banner).toHaveTextContent(/Using yesterday's 7-day forecast for today/i);
    expect(banner.className).toMatch(/bg-amber/);
    expect(banner.className).toMatch(/text-kopi/);

    const persisted = readStorage<TodayPrepPersistedState | null>(
      STORAGE_KEYS.TODAY_PREP_STATE,
      null,
    );
    expect(persisted?.simulateFallback).toBe(true);
    const persistedTask = persisted?.tasksByOutlet.out_bangsar_01.find(
      (t) => t.taskId === targetCardId,
    );
    expect(persistedTask?.status).toBe('completed');
    expect(persistedTask?.actualPreppedQty).toBe(48);
  });

  it('filters prep tasks cleanly by station tab', async () => {
    const user = userEvent.setup();
    renderTodayRoute();

    const pastryTab = await screen.findByRole('tab', { name: /Pastry Counter/i });
    await user.click(pastryTab);

    expect(screen.getAllByText(/Curry Puff \(Karipap\)/i).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Nasi Lemak Bungkus/i)).not.toBeInTheDocument();
  });

  it('filters prep tasks via search input, renders empty-state fallback, and resets search + station via min-h-12 Reset Filter button', async () => {
    const user = userEvent.setup();
    renderTodayRoute();

    const searchInput = await screen.findByTestId('today-search-input');
    expect(searchInput.className).toMatch(/min-h-12/);

    // Narrow to Karipap
    await user.type(searchInput, 'Karipap');
    expect(screen.getAllByText(/Curry Puff \(Karipap\)/i).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Nasi Lemak Bungkus/i)).not.toBeInTheDocument();

    // Select a non-matching station + bogus search to verify both reset together
    await user.click(screen.getByRole('tab', { name: /Kopi Bar/i }));
    await user.clear(searchInput);
    await user.type(searchInput, '__no_matching_prep_task__');

    const emptyState = await screen.findByTestId('today-empty-state');
    expect(emptyState).toHaveTextContent(/No matching prep tasks/i);

    const resetBtn = screen.getByRole('button', { name: /Reset Filter/i });
    expect(resetBtn.className).toMatch(/min-h-12/);
    expect(resetBtn.className).toMatch(/min-w-12/);

    await user.click(resetBtn);
    expect(
      await screen.findByTestId('prep-card-tsk_out_bangsar_01_itm_curry_puff_08'),
    ).toBeVisible();
    expect(screen.getAllByText(/Nasi Lemak Bungkus/i).length).toBeGreaterThan(0);
    expect(searchInput).toHaveValue('');
  });
});
