import { Link } from '@tanstack/react-router';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { useOnboardingState } from '@/lib/queries';

export function OnboardingPage() {
  const { data } = useOnboardingState();

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Badge variant="outline" className="font-tabular">
            Route 4 · /onboarding
          </Badge>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            Sign-In &amp; POS / 90-Day CSV Onboarding
          </h1>
          <p className="mt-1 text-sm text-pass">
            Active chain: <strong className="text-kopi">{data.chainName}</strong> · Provider preset:{' '}
            <span className="font-tabular font-semibold text-kopi">{data.posProvider}</span>
          </p>
        </div>
        <Button asChild>
          <Link to="/today">Go to /today Prep List</Link>
        </Button>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="font-display text-xl">
            M5 Interactive Workflow Scope
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm text-pass">
          <p>
            Full interactive POS webhook setup (StoreHub, FeedMe, Qashier, Loyverse), 90-day
            CSV upload + column mapping, and live <span className="font-tabular">DataQualityReport</span>{' '}
            persistence (<span className="font-tabular">sisa:onboarding-state</span>) are scheduled for Milestone M5.
          </p>
          <div className="flex flex-wrap gap-2 pt-2">
            <Button asChild variant="outline">
              <Link to="/forecasts">Open /forecasts</Link>
            </Button>
            <Button asChild variant="outline">
              <Link to="/settings">Open /settings</Link>
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
