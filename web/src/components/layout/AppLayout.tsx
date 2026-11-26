import { Link, Outlet } from '@tanstack/react-router';
import { ChefHat, ExternalLink } from 'lucide-react';
import { Badge } from '@/components/ui/badge';

const APP_NAV_LINKS = [
  { to: '/today', label: 'Today' },
  { to: '/forecasts', label: 'Forecasts' },
  { to: '/waste', label: 'Waste' },
  { to: '/model-lab', label: 'Model Lab' },
  { to: '/settings', label: 'Settings' },
  { to: '/onboarding', label: 'Onboarding' },
] as const;

/**
 * Authenticated / Operational App Shell.
 * Enforces strict zero-decorative-animation policy via `[data-auth-shell]`
 * and NEVER imports from `src/components/public/`.
 */
export function AppLayout() {
  return (
    <div
      data-auth-shell="true"
      className="flex min-h-screen flex-col bg-marble text-kopi"
    >
      <header className="border-b border-kopi/20 bg-kopi text-marble">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6 lg:px-8">
          <div className="flex items-center gap-3">
            <Link
              to="/today"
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
          </div>

          <nav
            aria-label="Authenticated workspace navigation"
            className="flex flex-wrap items-center gap-1.5"
          >
            {APP_NAV_LINKS.map((item) => (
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
              className="ml-2 inline-flex min-h-10 items-center gap-1 rounded-lg border border-marble/25 px-3 py-1.5 text-xs font-medium text-marble/90 hover:bg-marble/10"
            >
              Public Site
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          </nav>
        </div>
      </header>

      <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6 lg:px-8">
        <Outlet />
      </main>
    </div>
  );
}
