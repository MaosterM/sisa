import { Link } from '@tanstack/react-router';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { useTodayPrep } from '@/lib/queries';
import { formatMytHour } from '@/lib/utils';

export function TodayPage() {
  const { data } = useTodayPrep('out_bangsar_01');
  const tasks = data?.tasks ?? [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Badge variant="outline" className="font-tabular">
            Route 5 · /today
          </Badge>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            Today&apos;s Kitchen Prep List (MYT)
          </h1>
          <p className="mt-1 font-tabular text-sm text-pass">
            Outlet: Bangsar Kopitiam (out_bangsar_01) · Model: {data?.modelVersionId ?? 'lgbm_q_v2.4.0'} · Tasks loaded: {tasks.length}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button asChild variant="outline" size="touch">
            <Link to="/waste">Log Waste (10s)</Link>
          </Button>
          <Button asChild size="touch">
            <Link to="/forecasts">View 7-Day Forecasts</Link>
          </Button>
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="font-display text-xl">
            Sample Prep Preview (Full Offline Tablet &amp; &gt;=44×44 px Steppers in M5)
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          {tasks.slice(0, 4).map((task) => (
            <div
              key={task.taskId}
              className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-kopi/15 bg-marble px-4 py-3"
            >
              <div>
                <p className="font-semibold text-kopi">{task.itemName}</p>
                <p className="font-tabular text-xs text-pass">
                  {task.station} · {formatMytHour(task.hour)} · CR {task.criticalRatio.toFixed(3)}
                </p>
              </div>
              <Badge variant={task.status === 'completed' ? 'default' : 'warning'} className="font-tabular">
                Q* {task.recommendedPrepQty} pcs ({task.status})
              </Badge>
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
