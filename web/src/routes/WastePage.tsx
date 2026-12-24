import { useMemo, useState } from 'react';
import { Link } from '@tanstack/react-router';
import { AlertTriangle, RefreshCw, Trash2 } from 'lucide-react';
import {
  WasteBarChart,
} from '@/components/charts/WasteBarChart';
import {
  WASTE_REASON_LABELS,
  WasteGrid,
  type WasteGridRow,
} from '@/components/tables/WasteGrid';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  FIXTURE_MENU_ITEMS,
  FIXTURE_OUTLETS,
  resolveItemForOutlet,
} from '@/data/fixtures';
import { SisaApiHttpError } from '@/lib/api';
import { canAccessRoute, useAuthSession } from '@/lib/auth';
import {
  useCreateWasteLogMutation,
  useOnboardingState,
  useOnlineStatus,
  useSettingsState,
  useSyncTodayNowMutation,
  useTodayMeta,
  useWasteLogs,
  useWasteSummary,
} from '@/lib/queries';
import { formatKg, formatMyr } from '@/lib/utils';
import type { WasteReason } from '@/types/domain';

const WASTE_REASONS: WasteReason[] = [
  'end_of_day_unsold',
  'burnt_spoiled',
  'over_prepped',
  'quality_reject',
  'other',
];

export function WastePage() {
  const { session } = useAuthSession();
  const isOnline = useOnlineStatus();
  const isSupervisor = session?.role === 'supervisor';
  const canViewSettings = session ? canAccessRoute(session.role, '/settings') : false;
  const { data: logs } = useWasteLogs();
  const { data: onboarding } = useOnboardingState();
  const { data: todayMeta } = useTodayMeta();
  const settingsQuery = useSettingsState();
  const settings = settingsQuery.data;
  const createWasteMutation = useCreateWasteLogMutation();
  const syncNowMutation = useSyncTodayNowMutation();
  const pendingCount = todayMeta.pendingMutations.length;

  const [entryOutletId, setEntryOutletId] = useState(
    settings.outlets[0]?.outletId ?? 'out_bangsar_01',
  );
  const [entryItemId, setEntryItemId] = useState(
    settings.items[0]?.itemId ?? 'itm_curry_puff',
  );
  const [qtyUnits, setQtyUnits] = useState<number>(5);
  const [reason, setReason] = useState<WasteReason>('end_of_day_unsold');
  const [notes, setNotes] = useState('');
  const [filterOutletId, setFilterOutletId] = useState<string>('ALL');
  const [chartMetric, setChartMetric] = useState<'myr' | 'kg'>('myr');
  const [lastLoggedBanner, setLastLoggedBanner] = useState<string | null>(null);
  const [wasteSubmitError, setWasteSubmitError] = useState<string | null>(null);

  const activeOutlet =
    settings.outlets.find((o) => o.outletId === entryOutletId) ??
    settings.outlets[0] ??
    FIXTURE_OUTLETS[0];
  // Sync effective outlet IDs to loaded tenant outlets so non-default chains never submit or filter stale fixture IDs
  const effectiveOutletId = activeOutlet.outletId;
  const effectiveFilterOutletId =
    filterOutletId === 'ALL' ||
    settings.outlets.some((o) => o.outletId === filterOutletId)
      ? filterOutletId
      : 'ALL';
  const isTenantSettingsPending =
    Boolean(onboarding.chainId) &&
    settingsQuery.isFetching &&
    settings.outlets[0]?.chainId !== onboarding.chainId;

  const { data: wasteSummary } = useWasteSummary(effectiveFilterOutletId, 7);

  const selectedRawItem =
    settings.items.find((it) => it.itemId === entryItemId) ??
    settings.items[0] ??
    FIXTURE_MENU_ITEMS[0];
  const selectedItem = resolveItemForOutlet(selectedRawItem, effectiveOutletId);

  const estimatedKg = Number((Math.max(0, qtyUnits) * selectedItem.unitWeightKg).toFixed(2));
  const estimatedMyr = Number((Math.max(0, qtyUnits) * selectedItem.wasteCostCoMyr).toFixed(2));

  // Enrich logs using LIVE wasteCostCoMyr from sisa:settings so /settings edits propagate immediately
  const enrichedRows: WasteGridRow[] = useMemo(() => {
    const outletMap = new Map(settings.outlets.map((o) => [o.outletId, o]));
    const itemMap = new Map(settings.items.map((it) => [it.itemId, it]));

    return logs.map((entry) => {
      const outlet = outletMap.get(entry.outletId);
      const rawItem = itemMap.get(entry.itemId);
      const liveItem = rawItem ? resolveItemForOutlet(rawItem, entry.outletId) : undefined;
      const liveMyrLoss = liveItem
        ? Number((entry.qtyUnits * liveItem.wasteCostCoMyr).toFixed(2))
        : entry.myrLoss;
      const safeEntryItemName =
        typeof entry.itemName === 'string' && entry.itemName.trim().length > 0
          ? entry.itemName
          : undefined;
      const safeEntryStation =
        typeof entry.station === 'string' && entry.station.trim().length > 0
          ? entry.station
          : undefined;

      return {
        ...entry,
        station: liveItem?.station ?? safeEntryStation,
        outletName: outlet ? `${outlet.name} (${outlet.code})` : entry.outletId,
        resolvedItemName: liveItem?.name ?? safeEntryItemName ?? entry.itemId,
        liveMyrLoss,
      };
    });
  }, [logs, settings.items, settings.outlets]);

  const filteredRows = useMemo(() => {
    if (effectiveFilterOutletId === 'ALL') return enrichedRows;
    return enrichedRows.filter((row) => row.outletId === effectiveFilterOutletId);
  }, [effectiveFilterOutletId, enrichedRows]);

  const weeklySummary = useMemo(() => {
    let totalKg = 0;
    let totalMyr = 0;
    const reasonCounts = new Map<WasteReason, number>();

    for (const row of filteredRows) {
      totalKg += row.kg;
      totalMyr += row.liveMyrLoss;
      reasonCounts.set(row.reason, (reasonCounts.get(row.reason) ?? 0) + row.liveMyrLoss);
    }

    let topReason: WasteReason | null = null;
    let topVal = -1;
    for (const [r, val] of reasonCounts.entries()) {
      if (val > topVal) {
        topVal = val;
        topReason = r;
      }
    }

    return {
      totalKg: Number(totalKg.toFixed(2)),
      totalMyr: Number(totalMyr.toFixed(2)),
      topReason,
    };
  }, [filteredRows]);

  const handleSubmitWaste = async (event: React.FormEvent) => {
    event.preventDefault();
    if (qtyUnits <= 0) return;
    setWasteSubmitError(null);

    try {
      const trimmedNotes = notes.trim();
      const result = await createWasteMutation.mutateAsync({
        outletId: effectiveOutletId,
        itemId: selectedItem.itemId,
        qtyUnits,
        ...(estimatedKg > 0 ? { kg: estimatedKg } : {}),
        reason,
        ...(trimmedNotes ? { notes: trimmedNotes } : {}),
      });

      setNotes('');
      setLastLoggedBanner(
        `Logged ${result.newEntry.qtyUnits} ${selectedItem.unit} (${formatKg(result.newEntry.kg)}) of ${selectedItem.name} · ${formatMyr(result.newEntry.myrLoss)}`,
      );
    } catch (err) {
      setLastLoggedBanner(null);
      if (err instanceof SisaApiHttpError) {
        setWasteSubmitError(err.detail);
      } else {
        setWasteSubmitError(err instanceof Error ? err.message : 'Failed to log waste.');
      }
    }
  };

  return (
    <div className="min-w-0 space-y-6 overflow-x-hidden">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline" className="font-tabular">
              Route 7 · /waste
            </Badge>
            {pendingCount > 0 && (
              <Badge variant="warning" className="font-tabular" data-testid="waste-pending-sync-badge">
                Pending Sync ({pendingCount})
              </Badge>
            )}
          </div>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            10-Second Waste Log &amp; Weekly Ringgit Loss
          </h1>
          <p className="mt-1 text-sm text-pass">
            Tap item → tap quantity → tap reason → submit. Valued live using{' '}
            <span className="font-tabular font-semibold text-kopi">Co</span> from{' '}
            <span className="font-tabular font-semibold text-kopi">/settings</span>.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {pendingCount > 0 && (
            <Button
              type="button"
              variant="outline"
              size="touch"
              className="min-h-12 min-w-12 gap-2"
              disabled={!isOnline || syncNowMutation.isPending}
              onClick={() => syncNowMutation.mutate()}
              data-testid="waste-sync-now-btn"
            >
              <RefreshCw className="h-4 w-4" aria-hidden="true" />
              <span>Sync Now ({pendingCount})</span>
            </Button>
          )}
          {canViewSettings && (
            <Button asChild variant="outline" size="touch" className="min-h-12 min-w-12">
              <Link to="/settings">Adjust Unit Waste Costs</Link>
            </Button>
          )}
          <Button asChild size="touch" className="min-h-12 min-w-12">
            <Link to="/today">Back to /today</Link>
          </Button>
        </div>
      </div>

      {/* 10-Second (<=4-Step) Waste Entry Card */}
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle className="font-display text-xl">
                Quick Closing Waste Entry (22:00 MYT Flow)
              </CardTitle>
              <CardDescription>
                Live cost rate for {selectedItem.name}:{' '}
                <span className="font-tabular font-semibold text-kopi">
                  Co = {formatMyr(selectedItem.wasteCostCoMyr)} / {selectedItem.unit}
                </span>{' '}
                ({selectedItem.unitWeightKg.toFixed(3)} kg/{selectedItem.unit})
              </CardDescription>
            </div>

            <Select value={effectiveOutletId} onValueChange={setEntryOutletId}>
              <SelectTrigger
                aria-label="Entry Outlet"
                className="min-h-12 w-full sm:w-[240px]"
              >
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
        </CardHeader>

        <CardContent>
          <form onSubmit={handleSubmitWaste} className="space-y-5">
            {/* Step 1: Item Quick-Tap Grid */}
            <div className="space-y-2">
              <p className="text-xs font-semibold uppercase tracking-wide text-pass">
                Step 1 · Tap Menu Item
              </p>
              <div className="flex flex-wrap gap-2">
                {settings.items.map((item) => {
                  const isSelected = item.itemId === selectedItem.itemId;
                  return (
                    <Button
                      key={item.itemId}
                      type="button"
                      variant={isSelected ? 'secondary' : 'outline'}
                      size="touch"
                      className="min-h-12 min-w-12"
                      aria-pressed={isSelected}
                      onClick={() => setEntryItemId(item.itemId)}
                    >
                      {item.name}
                    </Button>
                  );
                })}
              </div>
            </div>

            {/* Step 2: Quantity Quick-Tap & Synced Weight */}
            <div className="space-y-2">
              <p className="text-xs font-semibold uppercase tracking-wide text-pass">
                Step 2 · Quantity ({selectedItem.unit}) &amp; Weight
              </p>
              <div className="flex flex-wrap items-center gap-2">
                {[1, 5, 10, 20].map((inc) => (
                  <Button
                    key={inc}
                    type="button"
                    variant="outline"
                    size="touch"
                    className="font-tabular min-h-12 min-w-12"
                    onClick={() => setQtyUnits((prev) => prev + inc)}
                  >
                    +{inc}
                  </Button>
                ))}

                <div className="flex flex-wrap items-center gap-2">
                  <Input
                    type="number"
                    min={1}
                    step={1}
                    aria-label="Waste quantity units"
                    value={qtyUnits}
                    onChange={(e) =>
                      setQtyUnits(Math.max(0, Math.round(Number(e.target.value) || 0)))
                    }
                    className="font-tabular h-12 min-h-12 w-28"
                  />
                  <span className="font-tabular text-sm text-pass">
                    {selectedItem.unit} · {formatKg(estimatedKg)} ·{' '}
                    <strong className="text-sambal">{formatMyr(estimatedMyr)}</strong>
                  </span>
                </div>
              </div>
            </div>

            {/* Step 3: Reason Quick-Tap */}
            <div className="space-y-2">
              <p className="text-xs font-semibold uppercase tracking-wide text-pass">
                Step 3 · Waste Reason
              </p>
              <div className="flex flex-wrap gap-2">
                {WASTE_REASONS.map((r) => (
                  <Button
                    key={r}
                    type="button"
                    variant={reason === r ? 'secondary' : 'outline'}
                    size="touch"
                    className="min-h-12 min-w-12"
                    aria-pressed={reason === r}
                    onClick={() => setReason(r)}
                  >
                    {WASTE_REASON_LABELS[r]}
                  </Button>
                ))}
              </div>
            </div>

            {/* Step 4: Optional note + Submit */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-kopi/15 pt-4">
              <Input
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                aria-label="Optional waste note"
                placeholder="Optional kitchen note (e.g. afternoon rain)"
                className="h-12 min-h-12 w-full max-w-md"
              />

              <Button
                type="submit"
                variant="destructive"
                size="touch"
                className="min-h-12 min-w-12"
                disabled={qtyUnits <= 0 || createWasteMutation.isPending || isTenantSettingsPending}
                data-testid="submit-waste-btn"
              >
                <Trash2 className="h-4 w-4" aria-hidden="true" />
                <span>Log Waste · {formatMyr(estimatedMyr)}</span>
              </Button>
            </div>

            {wasteSubmitError && (
              <Alert variant="destructive" role="alert" data-testid="waste-error-alert">
                <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                <AlertTitle>Waste Log Rejected</AlertTitle>
                <AlertDescription>{wasteSubmitError}</AlertDescription>
              </Alert>
            )}

            {lastLoggedBanner && (
              <p className="text-sm font-semibold text-pandan" role="status">
                {lastLoggedBanner}
              </p>
            )}
          </form>
        </CardContent>
      </Card>

      {/* Weekly Totals & Filter */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="font-display text-xl font-bold text-kopi">
            Weekly Waste Summary
          </h2>
          {wasteSummary && wasteSummary.estimatedSavingsMyr > 0 && (
            <p className="font-tabular text-xs font-medium text-pandan">
              Estimated Newsvendor savings: {formatMyr(wasteSummary.estimatedSavingsMyr)} ·{' '}
              {wasteSummary.avoidedStockoutCount} avoided stockouts
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Select value={effectiveFilterOutletId} onValueChange={setFilterOutletId}>
            <SelectTrigger aria-label="Filter Waste by Outlet" className="min-h-12 w-full sm:w-[220px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="ALL">
                {isSupervisor
                  ? `All Assigned Outlets (${settings.outlets.length})`
                  : `All Outlets (${settings.outlets.length})`}
              </SelectItem>
              {settings.outlets.map((o) => (
                <SelectItem key={o.outletId} value={o.outletId}>
                  {o.name} ({o.code})
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <Button
            type="button"
            variant={chartMetric === 'myr' ? 'secondary' : 'outline'}
            size="touch"
            className="min-h-12 min-w-12"
            onClick={() => setChartMetric('myr')}
          >
            MYR (RM)
          </Button>
          <Button
            type="button"
            variant={chartMetric === 'kg' ? 'secondary' : 'outline'}
            size="touch"
            className="min-h-12 min-w-12"
            onClick={() => setChartMetric('kg')}
          >
            Weight (kg)
          </Button>
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              Weekly Waste (MYR)
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p
              className="font-tabular text-2xl font-bold text-sambal"
              data-testid="waste-total-myr"
            >
              {formatMyr(weeklySummary.totalMyr)}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              Weekly Waste (kg)
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p
              className="font-tabular text-2xl font-bold text-kopi"
              data-testid="waste-total-kg"
            >
              {formatKg(weeklySummary.totalKg)}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              Logged Events
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p
              className="font-tabular text-2xl font-bold text-kopi"
              data-testid="waste-entry-count"
            >
              {filteredRows.length}
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-xs font-semibold uppercase tracking-wide text-pass">
              Top Loss Driver
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-base font-bold text-kopi" data-testid="waste-top-driver">
              {weeklySummary.topReason
                ? WASTE_REASON_LABELS[weeklySummary.topReason]
                : 'No waste logged'}
            </p>
          </CardContent>
        </Card>
      </div>

      <WasteBarChart logs={filteredRows} metric={chartMetric} height={260} />

      <Card>
        <CardHeader>
          <CardTitle className="font-display text-xl">
            Waste Ledger ({filteredRows.length} Entries)
          </CardTitle>
        </CardHeader>
        <CardContent>
          <WasteGrid data={filteredRows} />
        </CardContent>
      </Card>
    </div>
  );
}
