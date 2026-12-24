import { useEffect } from 'react';
import { Link, Outlet, useNavigate, useSearch } from '@tanstack/react-router';
import { useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ChefHat, ExternalLink, LogOut, ShieldAlert } from 'lucide-react';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { logoutAndWipe } from '@/lib/api';
import {
  canAccessRoute,
  getDefaultRouteForRole,
  useAuthSession,
} from '@/lib/auth';
import { replayPendingMutationsNow, useTodayMeta } from '@/lib/queries';

// --- Section 1: Role-Filtered Navigation Links ---

const APP_NAV_LINKS = [
  { to: '/today', label: 'Today' },
  { to: '/forecasts', label: 'Forecasts' },
  { to: '/waste', label: 'Waste' },
  { to: '/model-lab', label: 'Model Lab' },
  { to: '/settings', label: 'Settings' },
  { to: '/onboarding', label: 'Onboarding' },
  { to: '/users', label: 'Users' },
] as const;

// --- Section 2: Authenticated App Shell ---

/**
 * Authenticated / Operational App Shell.
 * Enforces strict zero-decorative-animation policy via `[data-auth-shell]`,
 * filters navigation by canonical role, renders PDPA-safe initials only,
 * and surfaces paused offline replay re-auth / logout-wipe controls.
 */
export function AppLayout() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const search = useSearch({ strict: false }) as { denied?: string | number };
  const { isAuthenticated, session, replayPausedForReauth, reauthMessage } =
    useAuthSession();
  const { data: todayMeta } = useTodayMeta();

  const pendingCount = todayMeta.pendingMutations.length;
  const role = session?.role;
  const visibleLinks = role
    ? APP_NAV_LINKS.filter((item) => canAccessRoute(role, item.to))
    : [];
  const homeRoute = role ? getDefaultRouteForRole(role) : '/login';

  // Auto-replay queued offline mutations when browser regains connectivity while authenticated
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const handleOnline = () => {
      if (isAuthenticated && !replayPausedForReauth && pendingCount > 0) {
        void replayPendingMutationsNow(queryClient);
      }
    };
    window.addEventListener('online', handleOnline);
    return () => window.removeEventListener('online', handleOnline);
  }, [isAuthenticated, pendingCount, queryClient, replayPausedForReauth]);

  const handleLogout = async () => {
    await logoutAndWipe(queryClient);
    await navigate({ to: '/login', search: {} });
  };

  return (
    <div
      data-auth-shell="true"
      className="flex min-h-screen flex-col bg-marble text-kopi"
    >
      <header className="border-b border-kopi/20 bg-kopi text-marble">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6 lg:px-8">
          <div className="flex flex-wrap items-center gap-3">
            <Link
              to={homeRoute}
              className="inline-flex items-center gap-2 font-display text-lg font-bold text-marble"
            >
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-amber text-kopi">
                <ChefHat className="h-4 w-4" aria-hidden="true" />
              </span>
              <span>SISA OPS</span>
            </Link>
            <Badge variant="warning" className="font-tabular">
              MYT · UTC+8
            </Badge>
            {session && (
              <Badge
                variant="outline"
                data-testid="auth-identity-badge"
                className="font-tabular border-marble/30 text-marble"
              >
                {session.displayInitials} · {session.role} · {session.chainId}
              </Badge>
            )}
          </div>

          <nav
            aria-label="Authenticated workspace navigation"
            className="flex flex-wrap items-center gap-1.5"
          >
            {visibleLinks.map((item) => (
              <Link
                key={item.to}
                to={item.to}
                className="inline-flex min-h-10 items-center rounded-lg px-3 py-1.5 text-sm font-semibold text-marble/90 hover:bg-marble/10 [&.active]:bg-amber [&.active]:text-kopi"
              >
                {item.label}
              </Link>
            ))}
            <Link
              to="/"
              className="ml-1 inline-flex min-h-10 items-center gap-1 rounded-lg border border-marble/25 px-3 py-1.5 text-xs font-medium text-marble/90 hover:bg-marble/10"
            >
              Public Site
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={handleLogout}
              data-testid="logout-btn"
              className="ml-1 min-h-10 border-marble/30 bg-transparent text-marble hover:bg-marble/15 hover:text-marble"
            >
              <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Logout</span>
            </Button>
          </nav>
        </div>
      </header>

      <main className="mx-auto w-full max-w-7xl flex-1 space-y-4 px-4 py-6 sm:px-6 lg:px-8">
        {replayPausedForReauth && pendingCount > 0 && (
          <Alert
            variant="warning"
            role="alert"
            data-testid="replay-reauth-banner"
            className="border-2 border-kopi bg-amber text-kopi"
          >
            <AlertTriangle className="mt-0.5 h-5 w-5 text-kopi" aria-hidden="true" />
            <AlertTitle className="font-bold text-kopi">
              Offline Sync Paused — Re-Authentication Required ({pendingCount} Queued)
            </AlertTitle>
            <AlertDescription className="flex flex-wrap items-center justify-between gap-3 text-kopi">
              <span>
                {reauthMessage ??
                  'Your session expired while offline. Sign back in as the same operator to sync queued updates, or wipe the tablet before switching users.'}
              </span>
              <div className="flex flex-wrap items-center gap-2">
                <Button asChild size="sm" className="min-h-11">
                  <Link to="/login" search={{ reauth: 1 }}>
                    Re-authenticate to Sync
                  </Link>
                </Button>
                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  className="min-h-11"
                  onClick={handleLogout}
                >
                  Logout &amp; Wipe Tablet
                </Button>
              </div>
            </AlertDescription>
          </Alert>
        )}

        {(search.denied === 1 || search.denied === '1') && (
          <Alert
            variant="warning"
            role="status"
            data-testid="rbac-denied-alert"
            className="border border-kopi/30 bg-amber text-kopi"
          >
            <ShieldAlert className="h-4 w-4 text-kopi" aria-hidden="true" />
            <AlertTitle>Role Access Restricted</AlertTitle>
            <AlertDescription>
              Redirected to your authorized workspace for role{' '}
              <span className="font-tabular font-semibold">{role}</span>.
            </AlertDescription>
          </Alert>
        )}

        <Outlet />
      </main>
    </div>
  );
}
