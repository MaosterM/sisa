import { Link, Outlet } from '@tanstack/react-router';
import { ArrowRight, ChefHat } from 'lucide-react';
import { Button } from '@/components/ui/button';

export function PublicLayout() {
  return (
    <div className="flex min-h-screen flex-col bg-marble text-kopi">
      <header className="sticky top-0 z-40 border-b border-kopi/15 bg-kopi text-marble">
        <div className="mx-auto flex h-16 max-w-7xl items-center justify-between gap-4 px-4 sm:px-6 lg:px-8">
          <div className="flex items-center gap-3">
            <Link
              to="/"
              className="inline-flex items-center gap-2 font-display text-xl font-bold tracking-tight text-marble hover:text-amber"
            >
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-amber text-kopi">
                <ChefHat className="h-4 w-4" aria-hidden="true" />
              </span>
              <span>SISA</span>
            </Link>
            <span className="hidden border-l border-pass/60 pl-3 text-xs font-medium text-marble/80 sm:inline">
              Kopitiam &amp; Chain Prep AI · MYT
            </span>
          </div>

          <nav aria-label="Public navigation" className="flex items-center gap-2 sm:gap-5">
            <Link
              to="/how-it-works"
              className="rounded-md px-2.5 py-1.5 text-sm font-medium text-marble/90 hover:text-amber [&.active]:font-semibold [&.active]:text-amber"
            >
              How It Works
            </Link>
            <Link
              to="/pricing"
              className="rounded-md px-2.5 py-1.5 text-sm font-medium text-marble/90 hover:text-amber [&.active]:font-semibold [&.active]:text-amber"
            >
              Pricing
            </Link>
            <Button
              asChild
              variant="outline"
              size="sm"
              className="hidden border-marble/30 bg-transparent text-marble hover:bg-marble/10 hover:text-marble sm:inline-flex"
            >
              <Link to="/today">
                Open App <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
              </Link>
            </Button>
            <Button asChild variant="amber" size="sm">
              <Link to="/onboarding">Start Audit</Link>
            </Button>
          </nav>
        </div>
      </header>

      <main className="flex-1">
        <Outlet />
      </main>

      <footer className="border-t border-kopi/20 bg-kopi text-marble">
        <div className="mx-auto flex max-w-7xl flex-col gap-4 px-4 py-8 sm:flex-row sm:items-center sm:justify-between sm:px-6 lg:px-8">
          <div>
            <p className="font-display text-base font-bold text-marble">
              Sisa — Demand Forecasting &amp; Newsvendor Prep Planning
            </p>
            <p className="mt-1 text-xs text-marble/80">
              Built for 5–50 outlet Malaysian kopitiams, cafés &amp; bakeries · Asia/Kuala_Lumpur (MYT) · MYR
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-4 text-xs font-medium text-marble/85">
            <Link to="/" className="hover:text-amber">
              Overview
            </Link>
            <Link to="/how-it-works" className="hover:text-amber">
              Model Card
            </Link>
            <Link to="/pricing" className="hover:text-amber">
              Pricing (MYR)
            </Link>
            <Link to="/onboarding" className="hover:text-amber">
              90-Day CSV Audit
            </Link>
            <Link to="/today" className="hover:text-amber">
              /today Tablet
            </Link>
          </div>
        </div>
      </footer>
    </div>
  );
}
