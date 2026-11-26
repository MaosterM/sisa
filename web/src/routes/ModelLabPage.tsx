import { Link } from '@tanstack/react-router';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { useModelVersions } from '@/lib/queries';

export function ModelLabPage() {
  const { data } = useModelVersions();

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Badge variant="outline" className="font-tabular">
            Route 8 · /model-lab
          </Badge>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            Model Lab — Backtests, Drift &amp; Champion Governance
          </h1>
          <p className="mt-1 font-tabular text-sm text-pass">
            Active Champion: {data.championModelId} · Registered versions: {data.versions.length}
          </p>
        </div>
        <Button asChild variant="outline">
          <Link to="/forecasts">Open /forecasts</Link>
        </Button>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="font-display text-xl">
            M5 Model Governance Scope
          </CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-pass">
          8-fold <span className="font-tabular">BacktestChart</span>, <span className="font-tabular">DriftChart</span>,
          5 promotion gate checks, and confirmed champion promotion (<span className="font-tabular">sisa:model-champion</span>)
          will be wired in Milestone M5.
        </CardContent>
      </Card>
    </div>
  );
}
