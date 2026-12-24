import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setAuthSessionForTests } from '@/lib/auth';
import { createSisaQueryClient } from '@/lib/queries';
import { readStorage, resetAllSisaStorage, STORAGE_KEYS } from '@/lib/storage';
import { createSisaRouter } from '@/router';
import type { ModelChampionPersistedState, SettingsPersistedState } from '@/types/domain';

function renderAt(initialPath: string) {
  const queryClient = createSisaQueryClient();
  const router = createSisaRouter();
  router.update({
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });

  const result = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );

  return { ...result, router, queryClient };
}

describe('Route 8 — /model-lab & Route 9 — /settings Cross-Route State', () => {
  beforeEach(() => {
    resetAllSisaStorage();
  });

  it('renders BacktestChart & DriftChart SVGs and handles AlertDialog Cancel vs Confirm champion promotion', async () => {
    setAuthSessionForTests('ds_admin');
    const user = userEvent.setup();
    renderAt('/model-lab');

    expect(
      await screen.findByRole('heading', { name: /Model Lab/i }),
    ).toBeInTheDocument();
    expect(screen.getByTestId('backtest-chart-container')).toHaveStyle({
      height: '270px',
    });
    expect(screen.getByTestId('drift-chart-container')).toHaveStyle({
      height: '270px',
    });
    expect(screen.getByTestId('backtest-chart-svg')).toBeInTheDocument();
    expect(screen.getByTestId('drift-chart-svg')).toBeInTheDocument();
    expect(screen.getByTestId('active-champion-badge')).toHaveTextContent(
      'lgbm_q_v2.4.0',
    );

    // Click Promote on Challenger v2.5 RC1, then Cancel
    await user.click(screen.getByTestId('promote-btn-lgbm_q_v2.5.0_rc1'));
    expect(
      await screen.findByText(/Promote LightGBM Quantile v2.5 RC1/i),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /^Cancel$/i }));

    expect(screen.getByTestId('active-champion-badge')).toHaveTextContent(
      'lgbm_q_v2.4.0',
    );

    // Promote again and Confirm
    await user.click(screen.getByTestId('promote-btn-lgbm_q_v2.5.0_rc1'));
    await user.click(
      await screen.findByRole('button', { name: /Confirm Promotion/i }),
    );

    expect(await screen.findByTestId('active-champion-badge')).toHaveTextContent(
      'lgbm_q_v2.5.0_rc1',
    );

    const persisted = readStorage<ModelChampionPersistedState | null>(
      STORAGE_KEYS.MODEL_CHAMPION,
      null,
    );
    expect(persisted?.championModelId).toBe('lgbm_q_v2.5.0_rc1');

    // Navigate to /forecasts and confirm promoted champion appears
    await user.click(screen.getByRole('link', { name: /Inspect on \/forecasts/i }));
    expect(
      await screen.findByText(/Champion: lgbm_q_v2.5.0_rc1/i),
    ).toBeInTheDocument();
  });

  it('guards Cu <= 0 / Co <= 0 on /settings and immediately updates /waste MYR and /forecasts CR/Q*', async () => {
    setAuthSessionForTests('hq_ops');
    const user = userEvent.setup();
    renderAt('/settings');

    expect(
      await screen.findByRole('heading', { name: /Outlets & Menu Economics/i }),
    ).toBeInTheDocument();

    // Test Cu <= 0 guard on Curry Puff (sellingPrice = 1.00 <= unitCost = 1.10)
    const priceInput = screen.getByLabelText('Selling Price (RM)', {
      selector: '#price-itm_curry_puff',
    });
    await user.clear(priceInput);
    await user.type(priceInput, '1.00');

    const karipapCard = screen.getByTestId('item-settings-card-itm_curry_puff');
    expect(within(karipapCard).getByRole('alert')).toHaveTextContent(
      /Zero or Negative Underage Margin/i,
    );
    expect(within(karipapCard).getByTestId('item-cr-itm_curry_puff')).toHaveTextContent(
      'CR 0.5000',
    );

    // Now set unitCostMyr = 2.20 and sellingPriceMyr = 4.40 (Cu = 2.20, Co = 2.20 -> CR = 0.5000)
    // This doubles Karipap wasteCostCoMyr from 1.10 -> 2.20 (increasing baseline /waste MYR by RM 13.20!)
    await user.clear(priceInput);
    await user.type(priceInput, '4.40');
    const costInput = screen.getByLabelText('Unit Cost (RM)', {
      selector: '#cost-itm_curry_puff',
    });
    await user.clear(costInput);
    await user.type(costInput, '2.20');

    await user.click(screen.getByTestId('save-economics-btn'));
    expect(await screen.findByText(/Item economics saved/i)).toBeInTheDocument();

    const saved = readStorage<SettingsPersistedState | null>(STORAGE_KEYS.SETTINGS, null);
    const savedKaripap = saved?.items.find((i) => i.itemId === 'itm_curry_puff');
    expect(savedKaripap?.wasteCostCoMyr).toBe(2.2);
    expect(savedKaripap?.criticalRatio).toBe(0.5);

    // Navigate to /waste and verify live MYR loss immediately increased by RM 13.20 (49.40 -> 62.60)
    await user.click(screen.getByRole('link', { name: /Check \/waste/i }));
    expect(await screen.findByTestId('waste-total-myr')).toHaveTextContent(
      'RM 62.60',
    );

    // Navigate to /forecasts and verify CR updated to 0.5000
    await user.click(screen.getByRole('link', { name: /^Forecasts$/i }));
    expect(await screen.findByTestId('forecast-cr-value')).toHaveTextContent(
      '0.5000',
    );
  }, 15000);
});
