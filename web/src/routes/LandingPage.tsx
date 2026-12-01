import { Link } from '@tanstack/react-router';
import {
  ArrowRight,
  Clock,
  Scale,
  Smartphone,
  Sparkles,
  TrendingUp,
} from 'lucide-react';
import { QuantileFanChart } from '@/components/charts/QuantileFanChart';
import { ShinyText } from '@/components/public/ShinyText';
import { SlantedSection } from '@/components/public/SlantedSection';
import { Squares } from '@/components/public/Squares';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { useLandingSampleForecast } from '@/lib/queries';
import { formatMyr } from '@/lib/utils';

const PILLARS = [
  {
    icon: Clock,
    tag: '04:00 MYT Nightly Run',
    title: 'LightGBM P10 / P50 / P90',
    description:
      'Trains across chains and scores every outlet × item × hour over a 7-day horizon before your central kitchen unlocks.',
  },
  {
    icon: Smartphone,
    tag: '05:00 MYT Offline Tablet',
    title: 'Station & Hour Checkoffs',
    description:
      'Wet-hand >=44×44 px tap targets across Kopi Bar, Toast & Egg, Hot Kitchen, and Pastry Counter — stays usable offline.',
  },
  {
    icon: Scale,
    tag: '22:00 MYT 10-Sec Waste',
    title: 'Track kg & RM Loss',
    description:
      'Log end-of-day unsold trays in 10 seconds to compare ringgit wasted against stockout margin saved.',
  },
  {
    icon: Sparkles,
    tag: 'Malaysian Domain',
    title: 'State Holidays & Ramadan',
    description:
      'Models FRI_SAT vs SAT_SUN weekends, KPM Group A/B school terms, buka puasa surges, and tropical rain shifts.',
  },
];

const MEAL_WAVES = [
  { window: '05:00–06:30 MYT', wave: 'Pre-Dawn Batching', station: 'Pastry Counter & Hot Kitchen', focus: 'First Karipap & Nasi Lemak waves' },
  { window: '07:00–10:00 MYT', wave: 'Morning Rush', station: 'Kopi Bar & Toast', focus: 'Peak commuter Karipap (Q* 47 pcs)' },
  { window: '12:00–14:00 MYT', wave: 'Lunch Service', station: 'Hot Kitchen', focus: 'Nyonya Laksa & lunch sets' },
  { window: '15:00–17:30 MYT', wave: 'Minum Petang', station: 'Pastry Counter', focus: 'Afternoon tea tarts & kuih' },
  { window: '19:00–21:00 MYT', wave: 'Buka Puasa / Dinner', station: 'All Halal Stations', focus: 'Ramadan sunset tapau peak' },
];

export function LandingPage() {
  const { data } = useLandingSampleForecast();
  const worked = data.workedHour;

  return (
    <div>
      {/* Hero: Dark Kopi Kaw (#1E1714) slanted band + Squares backdrop + real visx QuantileFanChart */}
      <SlantedSection variant="dark" slantDirection="flat-top" className="pt-10 pb-16 sm:pt-14 sm:pb-24">
        <Squares />

        <div className="relative z-10 grid grid-cols-1 items-center gap-10 lg:grid-cols-12">
          {/* Left 5 columns: Editorial Value Proposition */}
          <div className="space-y-6 lg:col-span-5">
            <div className="inline-flex items-center gap-2 rounded-full border border-marble/25 bg-kopi/80 px-3.5 py-1.5 text-xs">
              <span className="inline-block h-2 w-2 rounded-full bg-amber" aria-hidden="true" />
              <ShinyText text="04:00 MYT SLA · 5–50 OUTLETS" />
            </div>

            <h1 className="font-display text-3xl font-bold leading-tight tracking-tight text-marble sm:text-4xl lg:text-[2.65rem]">
              Prep the exact Karipap &amp; Kopi batch before 05:00 AM — not by gut feel.
            </h1>

            <p className="text-base leading-relaxed text-marble/85">
              Sisa turns your POS sales, Ramadan demand shifts, and rain forecasts into
              station-by-hour Newsvendor prep lists that cut <strong className="font-semibold text-marble">RM</strong> waste
              without starving your morning rush.
            </p>

            <div className="flex flex-wrap items-center gap-3">
              <Button asChild size="lg" className="bg-pandan text-marble hover:bg-pandan/90">
                <Link to="/onboarding">
                  Upload 90-Day POS CSV
                  <ArrowRight className="h-4 w-4" aria-hidden="true" />
                </Link>
              </Button>
              <Button asChild variant="amber" size="lg">
                <Link to="/today">Try /today Tablet</Link>
              </Button>
            </div>

            {/* Worked Newsvendor Gain Callout — #E8A838 on #1E1714 passes 8.49:1 AAA */}
            <div className="rounded-xl border border-amber/40 bg-kopi/90 p-4">
              <div className="flex items-center justify-between gap-2">
                <span className="font-tabular text-xs font-semibold uppercase tracking-wider text-amber">
                  Worked Gain ({String(worked.hour).padStart(2, '0')}:00 MYT Peak)
                </span>
                <Badge variant="warning" className="font-tabular">
                  +RM 16.80/hr
                </Badge>
              </div>
              <p className="mt-2 font-tabular text-sm font-medium text-marble">
                Cu {formatMyr(data.item.marginCuMyr)} / Co {formatMyr(data.item.wasteCostCoMyr)} → CR{' '}
                {data.item.criticalRatio.toFixed(3)} (Q* {worked.recommendedPrepQty} {data.item.unit})
              </p>
              <p className="mt-1 text-xs text-marble/75">
                At 48 sold vs naive P50 (40 pcs), Newsvendor Q* = 47 avoids 7 stockouts for +RM 16.80 net margin in a single hour.
              </p>
            </div>
          </div>

          {/* Right 7 columns: Live visx QuantileFanChart inside elevated Porcelain ticket card */}
          <div className="lg:col-span-7">
            <QuantileFanChart
              data={data.points}
              showActual
              showLastWeek={false}
              showNewsvendorQ
              height={320}
              subtitle={`${data.outlet.name} (${data.outlet.code}) · ${data.item.station}`}
              title={`${data.item.name} — Forecast vs Actual`}
              unitLabel={data.item.unit}
            />
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-5">
              <div className="rounded-lg border border-marble/15 bg-kopi/80 px-3 py-2 text-center">
                <div className="text-[11px] uppercase tracking-wider text-marble/70">08:00 P10</div>
                <div className="font-tabular text-sm font-bold text-marble">{worked.p10} pcs</div>
              </div>
              <div className="rounded-lg border border-marble/15 bg-kopi/80 px-3 py-2 text-center">
                <div className="text-[11px] uppercase tracking-wider text-marble/70">08:00 P50</div>
                <div className="font-tabular text-sm font-bold text-marble">{worked.p50} pcs</div>
              </div>
              <div className="rounded-lg border border-marble/15 bg-kopi/80 px-3 py-2 text-center">
                <div className="text-[11px] uppercase tracking-wider text-marble/70">08:00 P90</div>
                <div className="font-tabular text-sm font-bold text-marble">{worked.p90} pcs</div>
              </div>
              <div className="rounded-lg border border-marble/15 bg-kopi/80 px-3 py-2 text-center">
                <div className="text-[11px] uppercase tracking-wider text-marble/70">Actual Sold</div>
                <div className="font-tabular text-sm font-bold text-marble">
                  {worked.actual !== null ? `${worked.actual} pcs` : 'Pending'}
                </div>
              </div>
              <div className="col-span-2 rounded-lg border border-amber/50 bg-amber px-3 py-2 text-center text-kopi sm:col-span-1">
                <div className="text-[11px] font-semibold uppercase tracking-wider">Target Q*</div>
                <div className="font-tabular text-sm font-bold">{worked.recommendedPrepQty} pcs</div>
              </div>
            </div>
          </div>
        </div>
      </SlantedSection>

      {/* Slanted Bike Bear-style Operational Pillars */}
      <SlantedSection variant="marble" slantDirection="top-left" className="py-12">
        <div className="mb-8 flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="font-tabular text-xs font-semibold uppercase tracking-wider text-pandan">
              Built for Malaysian Commercial Kitchens
            </p>
            <h2 className="mt-1 font-display text-2xl font-bold text-kopi sm:text-3xl">
              From raw POS exports to 05:00 AM station prep tickets
            </h2>
          </div>
          <Link
            to="/how-it-works"
            className="inline-flex items-center gap-1.5 text-sm font-semibold text-pandan hover:underline"
          >
            Read the plain-language Model Card
            <ArrowRight className="h-4 w-4" aria-hidden="true" />
          </Link>
        </div>

        <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-4">
          {PILLARS.map((pillar) => {
            const Icon = pillar.icon;
            return (
              <Card key={pillar.tag} className="border-kopi/15 bg-porcelain">
                <CardContent className="p-5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex h-10 w-10 items-center justify-center rounded-lg bg-marble text-pandan">
                      <Icon className="h-5 w-5" aria-hidden="true" />
                    </span>
                    <span className="font-tabular text-xs font-semibold text-pass">
                      {pillar.tag}
                    </span>
                  </div>
                  <h3 className="mt-4 font-display text-lg font-bold text-kopi">
                    {pillar.title}
                  </h3>
                  <p className="mt-2 text-sm leading-relaxed text-pass">
                    {pillar.description}
                  </p>
                </CardContent>
              </Card>
            );
          })}
        </div>
      </SlantedSection>

      {/* Malaysian Meal-Wave Cadence & Chain Workflow */}
      <section className="mx-auto max-w-7xl px-4 py-12 sm:px-6 lg:px-8">
        <div className="grid grid-cols-1 gap-8 lg:grid-cols-12">
          <div className="space-y-4 lg:col-span-5">
            <Badge variant="outline" className="font-tabular">
              Asia/Kuala_Lumpur (UTC+8)
            </Badge>
            <h2 className="font-display text-2xl font-bold text-kopi sm:text-3xl">
              Station-by-hour prep aligned to Malaysian service waves
            </h2>
            <p className="text-sm leading-relaxed text-pass">
              Alphabetical SKU spreadsheets fail mid-rush. Sisa groups hourly Newsvendor
              targets by kitchen pass station so supervisors check off batches cleanly under
              pre-dawn fluorescent lighting — even when shoplot Wi-Fi drops.
            </p>
            <div className="flex flex-wrap gap-3 pt-2">
              <Button asChild>
                <Link to="/pricing">
                  View Per-Outlet Pricing (MYR)
                  <TrendingUp className="h-4 w-4" aria-hidden="true" />
                </Link>
              </Button>
              <Button asChild variant="outline">
                <Link to="/forecasts">Inspect 7-Day Forecast Explorer</Link>
              </Button>
            </div>
          </div>

          <div className="lg:col-span-7">
            <Card className="overflow-hidden border-kopi/20 bg-porcelain">
              <div className="border-b border-kopi/15 bg-kopi px-5 py-3 text-marble">
                <span className="font-tabular text-xs font-semibold uppercase tracking-wider text-amber">
                  Daily Kopitiam Prep Cadence (MYT)
                </span>
              </div>
              <div className="divide-y divide-kopi/10">
                {MEAL_WAVES.map((row) => (
                  <div
                    key={row.window}
                    className="grid grid-cols-1 gap-2 px-5 py-3.5 sm:grid-cols-12 sm:items-center"
                  >
                    <div className="font-tabular text-xs font-bold text-pandan sm:col-span-3">
                      {row.window}
                    </div>
                    <div className="font-semibold text-kopi sm:col-span-3">
                      {row.wave}
                    </div>
                    <div className="text-xs font-medium text-pass sm:col-span-3">
                      {row.station}
                    </div>
                    <div className="text-xs text-kopi/85 sm:col-span-3">
                      {row.focus}
                    </div>
                  </div>
                ))}
              </div>
            </Card>
          </div>
        </div>
      </section>
    </div>
  );
}
