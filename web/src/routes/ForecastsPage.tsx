import { useMemo, useState } from 'react';
import { Link } from '@tanstack/react-router';
import { AlertTriangle, Layers, TrendingUp } from 'lucide-react';
import { QuantileFanChart } from '@/components/charts/QuantileFanChart';
import { ForecastGrid } from '@/components/tables/ForecastGrid';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs';
import {
  FIXTURE_MENU_ITEMS,
  FIXTURE_OUTLETS,
  resolveItemForOutlet,
} from '@/data/fixtures';
import { canAccessRoute, useAuthSession } from '@/lib/auth';
import {
  useForecastSeries,
  useOnboardingState,
  useSettingsState,
  useToggleFallbackMutation,
} from '@/lib/queries';
import { formatMyr, formatMytDateTime, formatMytHour } from '@/lib/utils';

type HorizonOption = '1' | '3' | '7';

export function ForecastsPage() {
  const { session } = useAuthSession();
  const canViewToday = session ? canAccessRoute(session.role, '/today') : false;
  const { data: onboarding } = useOnboardingState();
  const settingsQuery = useSettingsState();
  const settings = settingsQuery.data;
  const [outletId, setOutletId] = useState(
    settings.outlets[0]?.outletId ?? 'out_bangsar_01',
  );
  const [itemId, setItemId] = useState(
    settings.items[0]?.itemId ?? 'itm_curry_puff',
  );
  const [horizon, setHorizon] = useState<HorizonOption>('7');
  const [showActual, setShowActual] = useState(true);
  const [showLastWeek, setShowLastWeek] = useState(true);
  const [showNewsvendorQ, setShowNewsvendorQ] = useState(true);

  const days = Number(horizon);
  const activeOutlet =
    settings.outlets.find((o) => o.outletId === outletId) ??
    settings.outlets[0] ??
    FIXTURE_OUTLETS[0];
  const rawItem =
    settings.items.find((it) => it.itemId === itemId) ??
    settings.items[0] ??
    FIXTURE_MENU_ITEMS[0];
  // Sync effective IDs to loaded tenant outlets/items so non-default chains switch off fixture defaults
  const effectiveOutletId = activeOutlet.outletId;
  const effectiveItemId = rawItem.itemId;
  const activeItem = resolveItemForOutlet(rawItem, effectiveOutletId);
  // Gate tenant-scoped forecast query until /v1/outlets & /v1/items resolve for non-default chains
  const isTenantSettingsPending =
    Boolean(onboarding.chainId) &&
    settingsQuery.isFetching &&
    settings.outlets[0]?.chainId !== onboarding.chainId;

  const { data } = useForecastSeries(
    effectiveOutletId,
    effectiveItemId,
    days,
    !isTenantSettingsPending,
  );
  const toggleFallbackMutation = useToggleFallbackMutation();

  const points = data?.points ?? [];
  const isFallback = data?.isFallback ?? false;

  const summary = useMemo(() => {
    let totalP50 = 0;
    let totalLastWeek = 0;
    let totalQ = 0;
    let peakPoint = points[0];
    let exceedances = 0;

    for (const pt of points) {
      totalP50 += pt.p50;
      totalLastWeek += pt.lastWeekActual ?? 0;
      totalQ += pt.recommendedPrepQty;
      if (!peakPoint || pt.recommendedPrepQty > peakPoint.recommendedPrepQty) {
        peakPoint = pt;
      }
      if (pt.actual !== null && pt.actual > pt.p90) {
        exceedances += 1;
      }
    }

    const wowDeltaPct =
      totalLastWeek > 0 ? ((totalP50 - totalLastWeek) / totalLastWeek) * 100 : 0;

    return {
      totalP50,
      totalLastWeek,
      totalQ,
      peakPoint,
      wowDeltaPct,
      exceedances,
    };
  }, [points]);

  const hasNegativeMargin = activeItem.marginCuMyr <= 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline" className="font-tabular">
              Route 6 · /forecasts
            </Badge>
            <Badge variant="default" className="font-tabular">
              Champion: {data?.modelVersionId ?? 'lgbm_q_v2.4.0'}
            </Badge>
            {summary.exceedances > 0 && (
              <Badge variant="destructive" className="font-tabular">
                {summary.exceedances} hr(s) &gt; P90
              </Badge>
            )}
          </div>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            HQ Forecast Explorer
          </h1>
          <p className="mt-1 text-sm text-pass">
            Inspect hourly <span className="font-tabular">P10–P90</span> demand intervals,
            last-week baselines, and Newsvendor <span className="font-tabular">Q*</span>{' '}
            decisions across Malaysia.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button asChild variant="outline">
            <Link to="/model-lab">Model Lab</Link>
          </Button>
          <Button asChild variant="outline">
            <Link to="/settings">Edit Cu/Co Economics</Link>
          </Button>
          {canViewToday && (
            <Button asChild>
              <Link to="/today">Open /today Prep</Link>
            </Button>
          )}
        </div>
      </div>

      {isFallback && data?.freshness.banner && (
        <Alert
          variant="warning"
          role="status"
          data-testid="forecasts-fallback-banner"
          className="border-2 border-kopi bg-amber text-kopi"
        >
          <AlertTriangle className="mt-0.5 h-5 w-5 text-kopi" aria-hidden="true" />
          <AlertTitle className="text-base font-bold text-kopi">
            {data.freshness.banner.title} ({data.freshness.status})
          </AlertTitle>
          <AlertDescription className="text-kopi">
            <p>{data.freshness.banner.message}</p>
            <p className="font-tabular mt-1 text-xs font-semibold">
              Source Run Date: {data.freshness.sourceRunDate} · Generated:{' '}
              {formatMytDateTime(data.freshness.generatedAtMyt)}
            </p>
          </AlertDescription>
        </Alert>
      )}

      {/* Filter & Display Controls */}
      <Card>
        <CardContent className="space-y-4 p-4">
          <div className="grid gap-3 md:grid-cols-3">
            <div className="space-y-1.5">
              <span className="block text-xs font-semibold uppercase tracking-wide text-pass">
                Outlet ({activeOutlet.state} · {activeOutlet.weekendPattern})
              </span>
              <Select value={effectiveOutletId} onValueChange={setOutletId}>
                <SelectTrigger aria-label="Select Forecast Outlet">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {settings.outlets.map((o) => (
                    <SelectItem key={o.outletId} value={o.outletId}>
                      {o.name} ({o.code})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1.5">
              <span className="block text-xs font-semibold uppercase tracking-wide text-pass">
                Menu Item ({activeItem.station})
              </span>
              <Select value={effectiveItemId} onValueChange={setItemId}>
                <SelectTrigger aria-label="Select Forecast Menu Item">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {settings.items.map((it) => (
                    <SelectItem key={it.itemId} value={it.itemId}>
                      {it.name} ({it.skuCode})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1.5">
              <span className="block text-xs font-semibold uppercase tracking-wide text-pass">
                Forecast Horizon (MYT)
              </span>
              <Tabs
                value={horizon}
                onValueChange={(val) => setHorizon(val as HorizonOption)}
              >
                <TabsList className="w-full justify-between">
                  <TabsTrigger value="1" className="flex-1">
                    24h (24)
                  </TabsTrigger>
                  <TabsTrigger value="3" className="flex-1">
                    72h (72)
                  </TabsTrigger>
                  <TabsTrigger value="7" className="flex-1">
                    7d (168)
                  </TabsTrigger>
                </TabsList>
              </Tabs>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-4 border-t border-kopi/15 pt-3">
            <div className="flex flex-wrap items-center gap-5">
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-semibold text-kopi">
                <Switch checked={showActual} onCheckedChange={setShowActual} />
                <span>Show Observed Actuals</span>
              </label>

              <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-semibold text-kopi">
                <Switch checked={showLastWeek} onCheckedChange={setShowLastWeek} />
                <span>Compare Last Week</span>
              </label>

              <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-semibold text-kopi">
                <Switch
                  checked={showNewsvendorQ}
                  onCheckedChange={setShowNewsvendorQ}
                />
                <span>Overlay Newsvendor Q*</span>
              </label>
            </div>

            <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-semibold text-kopi">
              <Switch
                checked={isFallback}
                onCheckedChange={(checked) => toggleFallbackMutation.mutate(checked)}
              />
              <span>Preview 04:00 Fallback Banner</span>
            </label>
          </div>
        </CardContent>
      </Card>

      {/* Newsvendor & Horizon KPI Cards */}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              Critical Ratio · Cu / (Cu + Co)
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p
              className="font-tabular text-2xl font-bold text-pandan"
              data-testid="forecast-cr-value"
            >
              {activeItem.criticalRatio.toFixed(4)}
            </p>
            <p className="font-tabular mt-1 text-xs text-pass">
              Cu {formatMyr(activeItem.marginCuMyr)} · Co {formatMyr(activeItem.wasteCostCoMyr)}
            </p>
            {hasNegativeMargin && (
              <p className="mt-1 text-xs font-semibold text-sambal">
                Negative margin guarded (CR = 0.50)
              </p>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              Peak Hour Newsvendor Q*
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p
              className="font-tabular text-2xl font-bold text-kopi"
              data-testid="forecast-peak-q"
            >
              {summary.peakPoint?.recommendedPrepQty ?? 0} {activeItem.unit}
            </p>
            <p className="font-tabular mt-1 text-xs text-pass">
              {summary.peakPoint ? formatMytHour(summary.peakPoint.hour) : '—'} · P50{' '}
              {summary.peakPoint?.p50 ?? 0} (
              {((summary.peakPoint?.recommendedPrepQty ?? 0) -
                (summary.peakPoint?.p50 ?? 0)) >= 0
                ? '+'
                : ''}
              {(summary.peakPoint?.recommendedPrepQty ?? 0) -
                (summary.peakPoint?.p50 ?? 0)}{' '}
              safety)
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              {days}-Day P50 Demand vs Last Wk
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="font-tabular flex items-center gap-2 text-2xl font-bold text-kopi">
              <TrendingUp className="h-5 w-5 text-pandan" aria-hidden="true" />
              <span>{summary.totalP50.toLocaleString()}</span>
            </p>
            <p className="font-tabular mt-1 text-xs text-pass">
              {summary.wowDeltaPct >= 0 ? '+' : ''}
              {summary.wowDeltaPct.toFixed(1)}% vs Last Wk · Total Q*{' '}
              {summary.totalQ.toLocaleString()} {activeItem.unit}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              Kitchen Constraints &amp; Model
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="font-tabular flex items-center gap-2 text-base font-bold text-kopi">
              <Layers className="h-4 w-4 text-pandan" aria-hidden="true" />
              <span>{data?.modelVersionId ?? 'lgbm_q_v2.4.0'}</span>
            </p>
            <p className="font-tabular mt-1 text-xs text-pass">
              Batch: {activeItem.batchSize} {activeItem.unit} · Shelf life:{' '}
              {activeItem.shelfLifeHours}h · {activeItem.station}
            </p>
          </CardContent>
        </Card>
      </div>

      {/* Quantile Fan Chart */}
      <QuantileFanChart
        data={points}
        showActual={showActual}
        showLastWeek={showLastWeek}
        showNewsvendorQ={showNewsvendorQ}
        height={340}
        subtitle={`${activeOutlet.name} (${activeOutlet.code}) · ${activeItem.station} · ${days * 24}h Horizon`}
        title={`${activeItem.name} — P10–P90 Quantile Fan vs Last Week`}
        unitLabel={activeItem.unit}
      />

      {/* Virtualised, Sortable, Pinned Grid */}
      <Card>
        <CardHeader>
          <CardTitle className="font-display text-xl">
            Hourly Forecast &amp; Newsvendor Schedule ({points.length} Rows)
          </CardTitle>
        </CardHeader>
        <CardContent>
          <ForecastGrid data={points} unitLabel={activeItem.unit} />
        </CardContent>
      </Card>
    </div>
  );
}
