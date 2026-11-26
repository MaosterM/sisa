import { Link } from '@tanstack/react-router';
import { QuantileFanChart } from '@/components/charts/QuantileFanChart';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { useForecastSeries } from '@/lib/queries';

export function ForecastsPage() {
  const { data } = useForecastSeries('out_bangsar_01', 'itm_curry_puff', 1);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Badge variant="outline" className="font-tabular">
            Route 6 · /forecasts
          </Badge>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            HQ Forecast Explorer
          </h1>
          <p className="mt-1 text-sm text-pass">
            Outlet × Item × 7-Day horizon explorer with P10–P90 bands, last-week comparison, and virtualised pinned grid (M5).
          </p>
        </div>
        <Button asChild variant="outline">
          <Link to="/today">Back to /today</Link>
        </Button>
      </div>

      {data && (
        <QuantileFanChart
          data={data.points}
          showActual={false}
          showLastWeek
          showNewsvendorQ
          height={320}
          subtitle="Bangsar Kopitiam (BGS-01) · Sample Day-1 Series"
          title="Curry Puff (Karipap) — P10–P90 vs Last Week"
          unitLabel="pcs"
        />
      )}
    </div>
  );
}
