import { useMemo, useState } from 'react';
import { Link } from '@tanstack/react-router';
import {
  AlertTriangle,
  Check,
  Clock,
  Minus,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Wifi,
  WifiOff,
} from 'lucide-react';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Progress } from '@/components/ui/progress';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { canAccessRoute, useAuthSession } from '@/lib/auth';
import {
  useOnboardingState,
  useOnlineStatus,
  useOverridePrepQtyMutation,
  useSelectTodayOutletMutation,
  useSettingsState,
  useSyncTodayNowMutation,
  useTodayMeta,
  useTodayPrep,
  useToggleFallbackMutation,
  useTogglePrepTaskMutation,
} from '@/lib/queries';
import { cn, formatMytDateTime, formatMytHour } from '@/lib/utils';
import type { PrepTask } from '@/types/domain';

const HOUR_WAVE_LABELS: Record<number, string> = {
  6: 'Pre-Dawn Bake & Brew',
  8: 'Morning Rush',
  12: 'Lunch Service',
  15: 'Minum Petang (Afternoon Tea)',
};

export function TodayPage() {
  const { session } = useAuthSession();
  const isOnline = useOnlineStatus();
  const canMutatePrep = session?.role === 'supervisor';
  const canViewForecasts = session ? canAccessRoute(session.role, '/forecasts') : false;
  const { data: onboarding } = useOnboardingState();
  const settingsQuery = useSettingsState();
  const settings = settingsQuery.data;
  const { data: meta } = useTodayMeta();
  const candidateOutletId =
    meta.selectedOutletId || settings.outlets[0]?.outletId || 'out_bangsar_01';
  const activeOutlet =
    settings.outlets.find((o) => o.outletId === candidateOutletId) ?? settings.outlets[0];
  // Resolve against loaded tenant outlets so non-default chains do not query stale fixture outletId
  const activeOutletId = activeOutlet?.outletId ?? candidateOutletId;
  // Gate tenant-scoped prep query until /v1/outlets resolves when onboarding chain differs from cached settings
  const isTenantSettingsPending =
    Boolean(onboarding.chainId) &&
    settingsQuery.isFetching &&
    settings.outlets[0]?.chainId !== onboarding.chainId;

  const { data: todayData } = useTodayPrep(activeOutletId, !isTenantSettingsPending);
  const selectOutletMutation = useSelectTodayOutletMutation();
  const toggleTaskMutation = useTogglePrepTaskMutation();
  const overrideQtyMutation = useOverridePrepQtyMutation();
  const toggleFallbackMutation = useToggleFallbackMutation();
  const syncNowMutation = useSyncTodayNowMutation();

  const [selectedStation, setSelectedStation] = useState<string>('ALL');
  const [searchQuery, setSearchQuery] = useState<string>('');

  const tasks = todayData?.tasks ?? [];
  const isFallback = todayData?.isFallback ?? meta.simulateFallback;
  const freshness = todayData?.freshness;
  const pendingCount = meta.pendingMutations.length;

  const itemById = useMemo(
    () => new Map(settings.items.map((item) => [item.itemId, item])),
    [settings.items],
  );

  const stations = useMemo(() => {
    const counts = new Map<string, number>();
    for (const task of tasks) {
      counts.set(task.station, (counts.get(task.station) ?? 0) + 1);
    }
    return Array.from(counts.entries());
  }, [tasks]);

  const filteredTasks = useMemo(() => {
    const normalizedQuery = searchQuery.trim().toLowerCase();
    return tasks.filter((task) => {
      if (selectedStation !== 'ALL' && task.station !== selectedStation) {
        return false;
      }
      if (!normalizedQuery) return true;
      const itemMeta = itemById.get(task.itemId);
      const safeAliases = Array.isArray(itemMeta?.posAliases)
        ? itemMeta.posAliases.filter((alias): alias is string => typeof alias === 'string')
        : [];
      const safeDrivers = Array.isArray(task.drivers)
        ? task.drivers.filter((drv): drv is string => typeof drv === 'string')
        : [];
      const haystacks = [
        typeof task.itemName === 'string' ? task.itemName : '',
        typeof task.station === 'string' ? task.station : '',
        typeof itemMeta?.skuCode === 'string' ? itemMeta.skuCode : '',
        ...safeAliases,
        ...safeDrivers,
      ];
      return haystacks.some((value) => value.toLowerCase().includes(normalizedQuery));
    });
  }, [itemById, searchQuery, selectedStation, tasks]);

  const groupedByHour = useMemo(() => {
    const groups = new Map<number, PrepTask[]>();
    for (const task of filteredTasks) {
      const existing = groups.get(task.hour);
      if (existing) {
        existing.push(task);
      } else {
        groups.set(task.hour, [task]);
      }
    }
    return Array.from(groups.entries()).sort((a, b) => a[0] - b[0]);
  }, [filteredTasks]);

  const totalCount = tasks.length;
  const completedCount = tasks.filter((t) => t.status === 'completed').length;
  const remainingCount = totalCount - completedCount;
  const completionPct = totalCount > 0 ? Math.round((completedCount / totalCount) * 100) : 0;
  const totalTargetUnits = tasks.reduce((acc, t) => acc + t.recommendedPrepQty, 0);

  return (
    <div className="min-w-0 space-y-5 overflow-x-hidden">
      {/* Header & Tablet-First Primary Actions (All >= 48x48px inside <main>) */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline" className="font-tabular">
              Route 5 · /today
            </Badge>
            <Badge
              variant={isOnline ? 'default' : 'warning'}
              className="font-tabular"
              data-testid="online-status-badge"
            >
              {isOnline ? (
                <>
                  <Wifi className="h-3.5 w-3.5" aria-hidden="true" />
                  Online · Synced
                </>
              ) : (
                <>
                  <WifiOff className="h-3.5 w-3.5" aria-hidden="true" />
                  Offline · Cached Locally
                </>
              )}
            </Badge>
            {pendingCount > 0 && (
              <Badge variant="warning" className="font-tabular">
                Pending Sync ({pendingCount})
              </Badge>
            )}
            {!canMutatePrep && (
              <Badge variant="outline" className="font-tabular" data-testid="today-readonly-badge">
                Read-Only (Supervisor required for checkoffs)
              </Badge>
            )}
          </div>

          <h1 className="font-display text-2xl font-bold text-kopi sm:text-3xl">
            Today&apos;s Kitchen Prep List (MYT)
          </h1>

          <p className="font-tabular text-xs text-pass sm:text-sm">
            {activeOutlet?.name} ({activeOutlet?.code}) · Model:{' '}
            {todayData?.modelVersionId ?? 'lgbm_q_v2.4.0'} · Last MYT Sync:{' '}
            {formatMytDateTime(meta.lastSyncedAtMyt)}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button asChild variant="outline" size="touch" className="min-h-12 min-w-12">
            <Link to="/waste">Log Waste (10s)</Link>
          </Button>
          {canViewForecasts && (
            <Button asChild size="touch" className="min-h-12 min-w-12">
              <Link to="/forecasts">View 7-Day Forecasts</Link>
            </Button>
          )}
        </div>
      </div>

      {/* Tablet Operational Bar: Outlet Selector, Sync, Fallback Toggle (>=48px tap targets) */}
      <Card>
        <CardContent className="flex flex-wrap items-center justify-between gap-3 p-4">
          <div className="flex flex-wrap items-center gap-2">
            <Select
              value={activeOutletId}
              onValueChange={(val) => {
                setSelectedStation('ALL');
                selectOutletMutation.mutate(val);
              }}
            >
              <SelectTrigger
                aria-label="Select Outlet for Prep List"
                className="min-h-12 min-w-[230px] text-sm font-semibold"
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {settings.outlets.map((outlet) => (
                  <SelectItem key={outlet.outletId} value={outlet.outletId}>
                    {outlet.name} ({outlet.code})
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            <Button
              type="button"
              variant="outline"
              size="touch"
              className="min-h-12 min-w-12 gap-2"
              onClick={() => syncNowMutation.mutate()}
              disabled={!isOnline || syncNowMutation.isPending}
            >
              <RefreshCw className="h-4 w-4" aria-hidden="true" />
              <span>Sync Now{pendingCount > 0 ? ` (${pendingCount})` : ''}</span>
            </Button>
          </div>

          <Button
            type="button"
            role="switch"
            aria-checked={isFallback}
            variant={isFallback ? 'amber' : 'outline'}
            size="touch"
            className="min-h-12 min-w-12 font-semibold"
            onClick={() => toggleFallbackMutation.mutate(!isFallback)}
            data-testid="toggle-fallback-switch"
          >
            <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            <span>
              {isFallback ? '04:00 Fallback Active' : 'Simulate 04:00 Fallback'}
            </span>
          </Button>
        </CardContent>
      </Card>

      {/* Fallback Banner (Ticket Amber #E8A838 / Kopi Kaw #1E1714, 8.49:1) */}
      {isFallback && freshness?.banner && (
        <Alert
          variant="warning"
          role="status"
          data-testid="fallback-banner"
          className="border-2 border-kopi bg-amber text-kopi"
        >
          <AlertTriangle className="mt-0.5 h-5 w-5 text-kopi" aria-hidden="true" />
          <AlertTitle className="text-base font-bold text-kopi">
            {freshness.banner.title} ({freshness.status})
          </AlertTitle>
          <AlertDescription className="text-kopi">
            <p>{freshness.banner.message}</p>
            <p className="font-tabular mt-1 text-xs font-semibold">
              Source Run Date: {freshness.sourceRunDate} · Generated:{' '}
              {formatMytDateTime(freshness.generatedAtMyt)}
            </p>
          </AlertDescription>
        </Alert>
      )}

      {/* Prep Progress & Summary Counters */}
      <div className="grid gap-3 sm:grid-cols-3">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              Remaining Tasks
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p
              className="font-tabular text-3xl font-bold text-kopi"
              data-testid="today-remaining-count"
            >
              {remainingCount}
            </p>
            <p className="text-xs text-pass">Station batches still pending</p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              Completed Tasks
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p
              className="font-tabular text-3xl font-bold text-pandan"
              data-testid="today-completed-count"
            >
              {completedCount} / {totalCount}
            </p>
            <Progress
              value={completionPct}
              aria-label="Daily prep completion progress"
              className="mt-2"
            />
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              Total Newsvendor Q* Target
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="font-tabular text-3xl font-bold text-kopi">
              {totalTargetUnits.toLocaleString()}
            </p>
            <p className="font-tabular text-xs text-pass">
              {completionPct}% shift completion · MYT {todayData?.businessDate}
            </p>
          </CardContent>
        </Card>
      </div>

      {/* Search / Filter Prep Tasks (>= 48px height, zero horizontal overflow) */}
      <div className="relative min-w-0">
        <Search
          className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-pass"
          aria-hidden="true"
        />
        <Input
          type="search"
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          aria-label="Search or filter prep tasks"
          placeholder="Search menu item, SKU, station, or driver..."
          data-testid="today-search-input"
          className="min-h-12 w-full pl-10 pr-4 text-sm sm:text-base"
        />
      </div>

      {/* Station Filter Tabs (all >= 48px high, gap-2 >= 8px) */}
      <Tabs value={selectedStation} onValueChange={setSelectedStation}>
        <TabsList className="w-full justify-start gap-2 overflow-x-auto p-2">
          <TabsTrigger value="ALL" className="min-h-12 min-w-12 px-4">
            All Stations ({totalCount})
          </TabsTrigger>
          {stations.map(([stationName, count]) => (
            <TabsTrigger
              key={stationName}
              value={stationName}
              className="min-h-12 min-w-12 px-4"
            >
              {stationName} ({count})
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      {/* Station & Hour Grouped Prep List */}
      <div className="space-y-6">
        {groupedByHour.length === 0 ? (
          <Card
            data-testid="today-empty-state"
            className="border-kopi/20 bg-porcelain"
          >
            <CardContent className="flex flex-col items-start gap-4 p-6 sm:flex-row sm:items-center sm:justify-between">
              <div className="min-w-0 space-y-1">
                <h2 className="font-display text-lg font-bold text-kopi">
                  No matching prep tasks
                </h2>
                <p className="text-sm text-pass">
                  No prep tasks match the current search or station filter.
                </p>
              </div>
              <Button
                type="button"
                variant="outline"
                size="touch"
                className="min-h-12 min-w-12 px-5"
                data-testid="reset-prep-filter-btn"
                onClick={() => {
                  setSearchQuery('');
                  setSelectedStation('ALL');
                }}
              >
                <RotateCcw className="h-4 w-4" aria-hidden="true" />
                <span>Reset Filter</span>
              </Button>
            </CardContent>
          </Card>
        ) : (
          groupedByHour.map(([hour, hourTasks]) => (
          <section key={hour} className="space-y-3" aria-label={formatMytHour(hour)}>
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-kopi/20 pb-2">
              <div className="flex items-center gap-2">
                <Clock className="h-4 w-4 text-pandan" aria-hidden="true" />
                <h2 className="font-tabular text-lg font-bold text-kopi">
                  {formatMytHour(hour)} — {HOUR_WAVE_LABELS[hour] ?? 'Service Wave'}
                </h2>
              </div>
              <Badge variant="outline" className="font-tabular">
                {hourTasks.filter((t) => t.status === 'completed').length} /{' '}
                {hourTasks.length} Done
              </Badge>
            </div>

            <div className="grid gap-3">
              {hourTasks.map((task) => {
                const itemMeta = itemById.get(task.itemId);
                const unitLabel = itemMeta?.unit ?? 'pcs';
                const stepSize = Math.max(1, itemMeta?.batchSize ?? 1);
                const displayedQty = task.actualPreppedQty ?? task.recommendedPrepQty;
                const isDone = task.status === 'completed';

                return (
                  <div
                    key={task.taskId}
                    data-testid={`prep-card-${task.taskId}`}
                    className={cn(
                      'flex flex-col gap-4 rounded-xl border p-4 md:flex-row md:items-center md:justify-between',
                      isDone
                        ? 'border-pandan/40 bg-pandan/5'
                        : 'border-kopi/20 bg-porcelain',
                    )}
                  >
                    <div className="min-w-0 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-base font-bold text-kopi sm:text-lg">
                          {task.itemName}
                        </span>
                        <Badge variant="secondary">{task.station}</Badge>
                        {itemMeta?.skuCode && (
                          <Badge variant="outline" className="font-tabular">
                            {itemMeta.skuCode}
                          </Badge>
                        )}
                      </div>

                      <p className="font-tabular text-xs text-pass sm:text-sm">
                        Target Q*:{' '}
                        <strong className="text-kopi">
                          {task.recommendedPrepQty} {unitLabel}
                        </strong>{' '}
                        · P10 {task.p10} / P50 {task.p50} / P90 {task.p90} · CR{' '}
                        {task.criticalRatio.toFixed(3)}
                        {stepSize > 1 ? ` · Batch ${stepSize}` : ''}
                      </p>

                      {Array.isArray(task.drivers) && task.drivers.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {task.drivers
                            .filter((drv): drv is string => typeof drv === 'string')
                            .map((drv) => (
                              <Badge key={drv} variant="outline" className="text-[11px]">
                                {drv}
                              </Badge>
                            ))}
                        </div>
                      )}
                    </div>

                    {/* Touch Controls: >= 48x48 px, gap-2 (>= 8px); read-only disabled for hq_ops */}
                    <div className="flex flex-wrap items-center gap-2">
                      <Button
                        type="button"
                        variant="outline"
                        size="touch"
                        className="min-h-12 min-w-12 px-3"
                        disabled={!canMutatePrep}
                        aria-label={`Decrease ${task.itemName} at ${formatMytHour(task.hour)}`}
                        onClick={() =>
                          overrideQtyMutation.mutate({
                            outletId: activeOutletId,
                            taskId: task.taskId,
                            delta: -stepSize,
                            isOffline: !isOnline,
                          })
                        }
                      >
                        <Minus className="h-5 w-5" aria-hidden="true" />
                      </Button>

                      <div
                        className="font-tabular flex min-h-12 min-w-[92px] items-center justify-center rounded-lg border border-kopi/20 bg-marble px-3 text-base font-bold text-kopi"
                        data-testid={`prep-qty-${task.taskId}`}
                      >
                        {displayedQty} {unitLabel}
                      </div>

                      <Button
                        type="button"
                        variant="outline"
                        size="touch"
                        className="min-h-12 min-w-12 px-3"
                        disabled={!canMutatePrep}
                        aria-label={`Increase ${task.itemName} at ${formatMytHour(task.hour)}`}
                        onClick={() =>
                          overrideQtyMutation.mutate({
                            outletId: activeOutletId,
                            taskId: task.taskId,
                            delta: stepSize,
                            isOffline: !isOnline,
                          })
                        }
                      >
                        <Plus className="h-5 w-5" aria-hidden="true" />
                      </Button>

                      <Button
                        type="button"
                        variant={isDone ? 'default' : 'secondary'}
                        size="touch"
                        className="min-h-12 min-w-[152px] px-4"
                        disabled={!canMutatePrep}
                        aria-pressed={isDone}
                        data-testid={`prep-toggle-${task.taskId}`}
                        onClick={() =>
                          toggleTaskMutation.mutate({
                            outletId: activeOutletId,
                            taskId: task.taskId,
                            isOffline: !isOnline,
                          })
                        }
                      >
                        <Check className="h-5 w-5" aria-hidden="true" />
                        <span>{isDone ? 'Completed' : 'Mark Done'}</span>
                      </Button>
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
          ))
        )}
      </div>
    </div>
  );
}
