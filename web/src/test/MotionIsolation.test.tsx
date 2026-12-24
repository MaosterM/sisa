import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Squares } from '@/components/public/Squares';
import { setAuthSessionForTests } from '@/lib/auth';
import { createSisaQueryClient } from '@/lib/queries';
import { createSisaRouter } from '@/router';

const authModuleSources = import.meta.glob<string>(
  [
    '../components/layout/AppLayout.tsx',
    '../routes/LoginPage.tsx',
    '../routes/UsersPage.tsx',
    '../routes/OnboardingPage.tsx',
    '../routes/TodayPage.tsx',
    '../routes/ForecastsPage.tsx',
    '../routes/WastePage.tsx',
    '../routes/ModelLabPage.tsx',
    '../routes/SettingsPage.tsx',
    '../routes/NotFoundPage.tsx',
    '../components/charts/QuantileFanChart.tsx',
    '../components/charts/WasteBarChart.tsx',
    '../components/charts/BacktestChart.tsx',
    '../components/charts/DriftChart.tsx',
    '../components/tables/ForecastGrid.tsx',
    '../components/tables/WasteGrid.tsx',
  ],
  { query: '?raw', import: 'default', eager: true },
);

describe('Motion Isolation & prefers-reduced-motion Guardrails', () => {
  const originalMatchMedia = window.matchMedia;

  afterEach(() => {
    window.matchMedia = originalMatchMedia;
    vi.restoreAllMocks();
  });

  it('Squares halts requestAnimationFrame when prefers-reduced-motion: reduce is active', () => {
    const clearRectMock = vi.fn();
    const getContextSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockReturnValue({
        clearRect: clearRectMock,
        fillRect: vi.fn(),
        strokeRect: vi.fn(),
        fillStyle: '',
        strokeStyle: '',
        lineWidth: 1,
      } as unknown as CanvasRenderingContext2D);

    const rafSpy = vi.spyOn(window, 'requestAnimationFrame');

    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query === '(prefers-reduced-motion: reduce)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    const { container } = render(<Squares />);
    const canvas = container.querySelector('[data-slot="public-squares-canvas"]');
    expect(canvas).toHaveAttribute('data-reduced-motion', 'true');
    expect(getContextSpy).toHaveBeenCalledWith('2d');
    expect(clearRectMock).toHaveBeenCalledTimes(1);
    expect(rafSpy).not.toHaveBeenCalled();

    // Resizing window while reduced motion is active redraws the static grid without starting rAF
    window.dispatchEvent(new Event('resize'));
    expect(clearRectMock).toHaveBeenCalledTimes(2);
    expect(rafSpy).not.toHaveBeenCalled();
  });

  it('wraps authenticated /today route in [data-auth-shell] with zero public motion elements', async () => {
    setAuthSessionForTests('supervisor');
    const queryClient = createSisaQueryClient();
    const router = createSisaRouter();
    router.update({
      history: createMemoryHistory({ initialEntries: ['/today'] }),
    });

    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    );

    expect(
      await screen.findByRole('heading', { name: /Today's Kitchen Prep List/i }),
    ).toBeInTheDocument();

    expect(container.querySelector('[data-auth-shell="true"]')).toBeInTheDocument();
    expect(container.querySelector('[data-slot="public-squares-canvas"]')).toBeNull();
    expect(container.querySelector('[data-slot="public-shiny-text"]')).toBeNull();
    expect(container.querySelector('[data-slot="slanted-section"]')).toBeNull();
  });

  it('verifies AppLayout, authenticated routes, and new charts/tables never import from components/public', () => {
    const entries = Object.entries(authModuleSources);
    expect(entries).toHaveLength(16);

    for (const [fileName, content] of entries) {
      expect(content, `${fileName} must not import from components/public`).not.toMatch(
        /from\s+['"][^'"]*components\/public/,
      );
      expect(content, `${fileName} must not use decorative animate-* utilities`).not.toMatch(
        /animate-pulse|animate-bounce|animate-ping|animate-spin/,
      );
    }
  });
});
