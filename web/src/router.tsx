import {
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  redirect,
} from '@tanstack/react-router';
import { AppLayout } from '@/components/layout/AppLayout';
import { PublicLayout } from '@/components/public/PublicLayout';
import { ensureAuthenticatedSession } from '@/lib/api';
import {
  canAccessRoute,
  getDefaultRouteForRole,
  isReplayPausedForReauth,
  registerLoginNavigator,
} from '@/lib/auth';
import { ForecastsPage } from '@/routes/ForecastsPage';
import { HowItWorksPage } from '@/routes/HowItWorksPage';
import { LandingPage } from '@/routes/LandingPage';
import { LoginPage } from '@/routes/LoginPage';
import { ModelLabPage } from '@/routes/ModelLabPage';
import { NotFoundPage } from '@/routes/NotFoundPage';
import { OnboardingPage } from '@/routes/OnboardingPage';
import { PricingPage } from '@/routes/PricingPage';
import { SettingsPage } from '@/routes/SettingsPage';
import { TodayPage } from '@/routes/TodayPage';
import { UsersPage } from '@/routes/UsersPage';
import { WastePage } from '@/routes/WastePage';

// --- Section 1: Root & Public Layout Routes ---

const rootRoute = createRootRoute({
  component: () => <Outlet />,
  notFoundComponent: NotFoundPage,
});

const publicLayoutRoute = createRoute({
  getParentRoute: () => rootRoute,
  id: 'public-layout',
  component: PublicLayout,
});

// --- Section 2: Login Route (Redirects Away If Already Authenticated Unless ?reauth=1) ---

export interface LoginSearchParams {
  redirect?: string;
  reauth?: number | string;
}

export interface AppLayoutSearchParams {
  denied?: number | string;
}

const loginRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/login',
  validateSearch: (search: Record<string, unknown>): LoginSearchParams => ({
    ...(typeof search.redirect === 'string' ? { redirect: search.redirect } : {}),
    ...(search.reauth === '1' || search.reauth === 1 || search.reauth === true
      ? { reauth: 1 }
      : {}),
  }),
  beforeLoad: async ({ search }) => {
    if (search.reauth === 1 || search.reauth === '1' || isReplayPausedForReauth()) {
      return;
    }
    const session = await ensureAuthenticatedSession();
    if (session) {
      const target =
        search.redirect && canAccessRoute(session.role, search.redirect)
          ? search.redirect
          : getDefaultRouteForRole(session.role);
      throw redirect({ to: target });
    }
  },
  component: LoginPage,
});

// --- Section 3: Authenticated & Role-Guarded App Layout Route ---

const appLayoutRoute = createRoute({
  getParentRoute: () => rootRoute,
  id: 'app-layout',
  validateSearch: (search: Record<string, unknown>): AppLayoutSearchParams => ({
    ...(search.denied === '1' || search.denied === 1 || search.denied === true
      ? { denied: 1 }
      : {}),
  }),
  beforeLoad: async ({ location }) => {
    const session = await ensureAuthenticatedSession();
    if (!session) {
      // Preserve reauth=1 query flag when paused pending mutations require operator re-login
      throw redirect({
        to: '/login',
        search: isReplayPausedForReauth()
          ? { redirect: location.pathname, reauth: 1 }
          : { redirect: location.pathname },
      });
    }
    if (!canAccessRoute(session.role, location.pathname)) {
      throw redirect({
        to: getDefaultRouteForRole(session.role),
        search: { denied: 1 },
      });
    }
  },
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

const usersRoute = createRoute({
  getParentRoute: () => appLayoutRoute,
  path: '/users',
  component: UsersPage,
});

export const routeTree = rootRoute.addChildren([
  publicLayoutRoute.addChildren([indexRoute, howItWorksRoute, pricingRoute]),
  loginRoute,
  appLayoutRoute.addChildren([
    onboardingRoute,
    todayRoute,
    forecastsRoute,
    wasteRoute,
    modelLabRoute,
    settingsRoute,
    usersRoute,
  ]),
]);

export function createSisaRouter() {
  const created = createRouter({
    routeTree,
    defaultPreload: 'intent',
    defaultNotFoundComponent: NotFoundPage,
  });
  registerLoginNavigator((options) => {
    void created.navigate({
      to: '/login',
      search: options?.reauth ? { reauth: '1' } : {},
    });
  });
  return created;
}

export const router = createSisaRouter();

declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router;
  }
}
