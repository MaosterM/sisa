import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { createSisaQueryClient } from '@/lib/queries';
import { createSisaRouter } from '@/router';

function renderRoute(initialPath: string) {
  const queryClient = createSisaQueryClient();
  const router = createSisaRouter();
  router.update({
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

describe('Public Pages (Routes 1-3)', () => {
  it('renders Landing (/) with real visx fan chart hero, worked +RM 16.80/hr gain, and public CTAs', async () => {
    renderRoute('/');

    expect(
      await screen.findByRole('heading', {
        name: /Prep the exact Karipap & Kopi batch before 05:00 AM/i,
      }),
    ).toBeInTheDocument();
    expect(screen.getByTestId('quantile-fan-chart-svg')).toBeInTheDocument();
    expect(screen.getByText('+RM 16.80/hr')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Upload 90-Day POS CSV/i })).toHaveAttribute(
      'href',
      '/onboarding',
    );
    expect(screen.getByRole('link', { name: /Try \/today Tablet/i })).toHaveAttribute(
      'href',
      '/today',
    );
  });

  it('renders How It Works (/how-it-works) model card with WAPE, Bias, Pinball, and out-of-scope limits', async () => {
    renderRoute('/how-it-works');

    expect(
      await screen.findByRole('heading', {
        name: /How Sisa forecasts hourly demand/i,
      }),
    ).toBeInTheDocument();
    expect(screen.getAllByText('16.8%').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('1.42').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('80.4%').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/No POS of our own/i)).toBeInTheDocument();
    expect(screen.getByText(/FALLBACK_PRIOR_HORIZON/i)).toBeInTheDocument();
  });

  it('renders Pricing (/pricing) per-outlet MYR tiers and updates ROI estimator interactively', async () => {
    const user = userEvent.setup();
    renderRoute('/pricing');

    expect(
      await screen.findByRole('heading', {
        name: /Simple per-outlet pricing in Malaysian Ringgit/i,
      }),
    ).toBeInTheDocument();
    expect(screen.getByText('RM 189')).toBeInTheDocument();
    expect(screen.getByText('RM 149')).toBeInTheDocument();
    expect(screen.getByText('RM 119')).toBeInTheDocument();

    // Initial 18 outlets * RM 149 = RM 2,682
    expect(screen.getByText('RM 2,682')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Increase outlets' }));
    // 19 outlets * RM 149 = RM 2,831
    expect(screen.getByText('RM 2,831')).toBeInTheDocument();
  });

  it('renders 404 NotFoundPage fallback on unknown route with / and /today recovery links', async () => {
    const user = userEvent.setup();
    renderRoute('/nonexistent-sisa-page');

    expect(
      await screen.findByRole('heading', { name: /Page not found \(404\)/i }),
    ).toBeInTheDocument();

    const homeLink = screen.getByRole('link', { name: /Back to Home \(\/\)/i });
    const todayLink = screen.getByRole('link', { name: /Open \/today Prep List/i });
    expect(homeLink).toHaveAttribute('href', '/');
    expect(todayLink).toHaveAttribute('href', '/today');

    await user.click(homeLink);
    expect(
      await screen.findByRole('heading', {
        name: /Prep the exact Karipap & Kopi batch before 05:00 AM/i,
      }),
    ).toBeInTheDocument();
  });
});
