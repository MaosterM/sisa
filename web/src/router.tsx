import {
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
} from '@tanstack/react-router';
import { AppLayout } from '@/components/layout/AppLayout';
import { PublicLayout } from '@/components/public/PublicLayout';
import { ForecastsPage } from '@/routes/ForecastsPage';
import { HowItWorksPage } from '@/routes/HowItWorksPage';
import { LandingPage } from '@/routes/LandingPage';
import { ModelLabPage } from '@/routes/ModelLabPage';
import { NotFoundPage } from '@/routes/NotFoundPage';
import { OnboardingPage } from '@/routes/OnboardingPage';
import { PricingPage } from '@/routes/PricingPage';
import { SettingsPage } from '@/routes/SettingsPage';
import { TodayPage } from '@/routes/TodayPage';
import { WastePage } from '@/routes/WastePage';

const rootRoute = createRootRoute({
  component: () => <Outlet />,
  notFoundComponent: NotFoundPage,
});

const publicLayoutRoute = createRoute({
  getParentRoute: () => rootRoute,
  id: 'public-layout',
  component: PublicLayout,
});

const appLayoutRoute = createRoute({
  getParentRoute: () => rootRoute,
  id: 'app-layout',
  component: AppLayout,
});

const indexRoute = createRoute({
  getParentRoute: () => publicLayoutRoute,
  path: '/',
  component: LandingPage,
});

const howItWorksRoute = createRoute({
  getParentRoute: () => publicLayoutRoute,
  path: '/how-it-works',
  component: HowItWorksPage,
});

const pricingRoute = createRoute({
  getParentRoute: () => publicLayoutRoute,
  path: '/pricing',
  component: PricingPage,
});

const onboardingRoute = createRoute({
  getParentRoute: () => appLayoutRoute,
  path: '/onboarding',
  component: OnboardingPage,
});

const todayRoute = createRoute({
  getParentRoute: () => appLayoutRoute,
  path: '/today',
  component: TodayPage,
});

const forecastsRoute = createRoute({
  getParentRoute: () => appLayoutRoute,
  path: '/forecasts',
  component: ForecastsPage,
});

const wasteRoute = createRoute({
  getParentRoute: () => appLayoutRoute,
  path: '/waste',
  component: WastePage,
});

const modelLabRoute = createRoute({
  getParentRoute: () => appLayoutRoute,
  path: '/model-lab',
  component: ModelLabPage,
});

const settingsRoute = createRoute({
  getParentRoute: () => appLayoutRoute,
  path: '/settings',
  component: SettingsPage,
});

export const routeTree = rootRoute.addChildren([
  publicLayoutRoute.addChildren([indexRoute, howItWorksRoute, pricingRoute]),
  appLayoutRoute.addChildren([
    onboardingRoute,
    todayRoute,
    forecastsRoute,
    wasteRoute,
    modelLabRoute,
    settingsRoute,
  ]),
]);

export function createSisaRouter() {
  return createRouter({
    routeTree,
    defaultPreload: 'intent',
    defaultNotFoundComponent: NotFoundPage,
  });
}

export const router = createSisaRouter();

declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router;
  }
}
