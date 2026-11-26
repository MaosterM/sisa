import { Link } from '@tanstack/react-router';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { useWasteLogs } from '@/lib/queries';
import { formatKg, formatMyr } from '@/lib/utils';

export function WastePage() {
  const { data } = useWasteLogs();
  const totalKg = data.reduce((acc, row) => acc + row.kg, 0);
  const totalMyr = data.reduce((acc, row) => acc + row.myrLoss, 0);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Badge variant="outline" className="font-tabular">
            Route 7 · /waste
          </Badge>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            10-Second Waste Log &amp; Weekly Ringgit Loss
          </h1>
          <p className="mt-1 font-tabular text-sm text-pass">
            Baseline seeded entries: {data.length} · Total: {formatKg(totalKg)} ({formatMyr(totalMyr)})
          </p>
        </div>
        <Button asChild variant="outline">
          <Link to="/today">Back to /today</Link>
        </Button>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="font-display text-xl">
            M5 Waste Entry &amp; Virtualised Grid Scope
          </CardTitle>
        </CardHeader>
        <CardContent className="text-sm text-pass">
          Interactive 10-second entry flow, <span className="font-tabular">WasteBarChart</span>, and
          virtualised pinned <span className="font-tabular">WasteGrid</span> backed by{' '}
          <span className="font-tabular">sisa:waste-logs</span> arrive in Milestone M5.
        </CardContent>
      </Card>
    </div>
  );
}
