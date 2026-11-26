import { useMemo, useState } from 'react';
import { Link } from '@tanstack/react-router';
import { ArrowRight, Check, Minus, Plus } from 'lucide-react';
import { SlantedSection } from '@/components/public/SlantedSection';
import { Squares } from '@/components/public/Squares';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from '@/components/ui/card';
import { formatMyr } from '@/lib/utils';

interface PricingTier {
  id: string;
  name: string;
  outletRange: string;
  priceMyrPerOutlet: number;
  highlight?: boolean;
  summary: string;
  features: string[];
}

const PRICING_TIERS: PricingTier[] = [
  {
    id: 'starter',
    name: 'Kopitiam Starter',
    outletRange: '5 – 14 outlets',
    priceMyrPerOutlet: 189,
    summary: 'Everything needed to replace gut-feel 05:00 AM prep across growing chains.',
    features: [
      'Nightly 04:00 MYT P10/P50/P90 forecasts',
      'Offline-ready /today tablet prep tickets',
      '10-second /waste logger in kg & RM',
      '90-day CSV onboarding + 1 POS webhook',
    ],
  },
  {
    id: 'chain',
    name: 'Chain Ops',
    outletRange: '15 – 35 outlets',
    priceMyrPerOutlet: 149,
    highlight: true,
    summary: 'Built for multi-state Malaysian F&B chains balancing margin and spoilage.',
    features: [
      'Everything in Kopitiam Starter',
      '7-day /forecasts HQ explorer (virtualised grid)',
      'FRI_SAT vs SAT_SUN & KPM Group A/B calendars',
      'Ramadan buka puasa & weather grid drivers',
      'Per-outlet Cu / Co price & tray overrides',
    ],
  },
  {
    id: 'enterprise',
    name: 'Enterprise Chain',
    outletRange: '36 – 50+ outlets',
    priceMyrPerOutlet: 119,
    summary: 'Dedicated chain partitioning, custom POS adapters, and ML governance.',
    features: [
      'Everything in Chain Ops',
      '/model-lab 8-fold backtest & drift monitoring',
      'Champion vs Challenger gated promotion',
      'Multi-POS adapter mixing (StoreHub + FeedMe + Qashier)',
      '99.5% 05:00–23:00 MYT operational SLA',
    ],
  },
];

function getRateForOutlets(outlets: number): { rate: number; tierName: string } {
  if (outlets >= 36) return { rate: 119, tierName: 'Enterprise Chain' };
  if (outlets >= 15) return { rate: 149, tierName: 'Chain Ops' };
  return { rate: 189, tierName: 'Kopitiam Starter' };
}

export function PricingPage() {
  const [outletCount, setOutletCount] = useState<number>(18);
  const [dailyWasteMyrPerOutlet, setDailyWasteMyrPerOutlet] = useState<number>(75);
  const [reductionPct, setReductionPct] = useState<number>(25);

  const roi = useMemo(() => {
    const { rate, tierName } = getRateForOutlets(outletCount);
    const monthlySubscriptionMyr = outletCount * rate;
    const monthlyBaselineWasteMyr = outletCount * dailyWasteMyrPerOutlet * 30;
    const monthlySavedMyr = monthlyBaselineWasteMyr * (reductionPct / 100);
    const netMonthlyGainMyr = monthlySavedMyr - monthlySubscriptionMyr;
    const multiple =
      monthlySubscriptionMyr > 0 ? monthlySavedMyr / monthlySubscriptionMyr : 0;

    return {
      rate,
      tierName,
      monthlySubscriptionMyr,
      monthlySavedMyr,
      netMonthlyGainMyr,
      multiple,
    };
  }, [outletCount, dailyWasteMyrPerOutlet, reductionPct]);

  return (
    <div>
      {/* Dark Header */}
      <SlantedSection variant="dark" slantDirection="flat-top" className="pt-10 pb-16">
        <div className="max-w-3xl space-y-4">
          <Badge variant="warning" className="font-tabular">
            TRANSPARENT MYR PRICING · 5–50 OUTLETS
          </Badge>
          <h1 className="font-display text-3xl font-bold text-marble sm:text-4xl">
            Simple per-outlet pricing in Malaysian Ringgit (RM)
          </h1>
          <p className="text-base leading-relaxed text-marble/85">
            No per-seat tablet fees. Every outlet gets unlimited kitchen supervisor prep
            checkoffs, HQ forecast explorer access, and 10-second waste logging.
          </p>
        </div>
      </SlantedSection>

      {/* Slanted 3-Tier MYR Columns */}
      <SlantedSection variant="marble" slantDirection="top-left" className="py-10">
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
          {PRICING_TIERS.map((tier) => (
            <Card
              key={tier.id}
              className={
                tier.highlight
                  ? 'flex flex-col border-2 border-pandan bg-porcelain shadow-md'
                  : 'flex flex-col border-kopi/20 bg-porcelain'
              }
            >
              <CardHeader>
                <div className="flex items-center justify-between gap-2">
                  <span className="font-tabular text-xs font-semibold uppercase tracking-wider text-pass">
                    {tier.outletRange}
                  </span>
                  {tier.highlight && (
                    <Badge variant="default">Most Popular</Badge>
                  )}
                </div>
                <CardTitle className="mt-2 font-display text-2xl">
                  {tier.name}
                </CardTitle>
                <div className="mt-3 flex items-baseline gap-1.5">
                  <span className="font-tabular text-4xl font-bold text-kopi">
                    {formatMyr(tier.priceMyrPerOutlet, { decimals: 0 })}
                  </span>
                  <span className="text-sm text-pass">/ outlet / month</span>
                </div>
                <p className="mt-2 text-sm text-pass">{tier.summary}</p>
              </CardHeader>

              <CardContent className="flex-1">
                <ul className="space-y-2.5 text-sm text-kopi">
                  {tier.features.map((feat) => (
                    <li key={feat} className="flex items-start gap-2">
                      <Check className="mt-0.5 h-4 w-4 shrink-0 text-pandan" aria-hidden="true" />
                      <span>{feat}</span>
                    </li>
                  ))}
                </ul>
              </CardContent>

              <CardFooter>
                <Button
                  asChild
                  className="w-full"
                  variant={tier.highlight ? 'default' : 'outline'}
                >
                  <Link to="/onboarding">
                    Start 90-Day Audit
                    <ArrowRight className="h-4 w-4" aria-hidden="true" />
                  </Link>
                </Button>
              </CardFooter>
            </Card>
          ))}
        </div>
      </SlantedSection>

      {/* Interactive Chain ROI Estimator in MYR */}
      <section className="mx-auto max-w-7xl px-4 py-10 sm:px-6 lg:px-8">
        <Card className="border-kopi/20 bg-porcelain">
          <CardHeader>
            <Badge variant="outline" className="w-fit font-tabular">
              MYR Chain ROI Estimator
            </Badge>
            <CardTitle className="mt-2 font-display text-2xl">
              Estimate monthly waste savings across your outlets
            </CardTitle>
          </CardHeader>
          <CardContent className="grid grid-cols-1 gap-8 lg:grid-cols-12">
            <div className="space-y-5 lg:col-span-6">
              <div>
                <div className="flex items-center justify-between">
                  <label htmlFor="outlet-count-range" className="text-sm font-semibold text-kopi">
                    Number of Outlets
                  </label>
                  <div className="flex items-center gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="icon"
                      aria-label="Decrease outlets"
                      onClick={() => setOutletCount((c) => Math.max(5, c - 1))}
                    >
                      <Minus className="h-4 w-4" />
                    </Button>
                    <span className="font-tabular w-14 text-center text-base font-bold text-kopi">
                      {outletCount}
                    </span>
                    <Button
                      type="button"
                      variant="outline"
                      size="icon"
                      aria-label="Increase outlets"
                      onClick={() => setOutletCount((c) => Math.min(50, c + 1))}
                    >
                      <Plus className="h-4 w-4" />
                    </Button>
                  </div>
                </div>
                <input
                  id="outlet-count-range"
                  type="range"
                  min={5}
                  max={50}
                  value={outletCount}
                  onChange={(e) => setOutletCount(Number(e.target.value))}
                  className="mt-2 w-full accent-pandan"
                />
              </div>

              <div>
                <div className="flex items-center justify-between">
                  <label htmlFor="daily-waste-range" className="text-sm font-semibold text-kopi">
                    Current Unsold Waste / Outlet / Day
                  </label>
                  <span className="font-tabular text-sm font-bold text-kopi">
                    {formatMyr(dailyWasteMyrPerOutlet, { decimals: 0 })}
                  </span>
                </div>
                <input
                  id="daily-waste-range"
                  type="range"
                  min={30}
                  max={200}
                  step={5}
                  value={dailyWasteMyrPerOutlet}
                  onChange={(e) => setDailyWasteMyrPerOutlet(Number(e.target.value))}
                  className="mt-2 w-full accent-pandan"
                />
              </div>

              <div>
                <div className="flex items-center justify-between">
                  <label htmlFor="reduction-range" className="text-sm font-semibold text-kopi">
                    Waste Reduction with Newsvendor Q*
                  </label>
                  <span className="font-tabular text-sm font-bold text-pandan">
                    {reductionPct}%
                  </span>
                </div>
                <input
                  id="reduction-range"
                  type="range"
                  min={15}
                  max={35}
                  step={1}
                  value={reductionPct}
                  onChange={(e) => setReductionPct(Number(e.target.value))}
                  className="mt-2 w-full accent-pandan"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:col-span-6">
              <div className="rounded-xl border border-kopi/15 bg-marble p-4">
                <p className="text-xs font-semibold uppercase tracking-wider text-pass">
                  Applicable Tier
                </p>
                <p className="mt-1 font-display text-lg font-bold text-kopi">
                  {roi.tierName}
                </p>
                <p className="mt-1 font-tabular text-sm text-pass">
                  {formatMyr(roi.rate, { decimals: 0 })} / outlet / mo
                </p>
              </div>

              <div className="rounded-xl border border-kopi/15 bg-marble p-4">
                <p className="text-xs font-semibold uppercase tracking-wider text-pass">
                  Monthly Sisa Fee ({outletCount} outlets)
                </p>
                <p className="mt-1 font-tabular text-2xl font-bold text-kopi">
                  {formatMyr(roi.monthlySubscriptionMyr, { decimals: 0 })}
                </p>
              </div>

              <div className="rounded-xl border border-pandan/30 bg-marble p-4">
                <p className="text-xs font-semibold uppercase tracking-wider text-pass">
                  Est. Monthly Waste Recovered
                </p>
                <p className="mt-1 font-tabular text-2xl font-bold text-pandan">
                  {formatMyr(roi.monthlySavedMyr, { decimals: 0 })}
                </p>
              </div>

              <div className="rounded-xl border border-kopi bg-amber p-4 text-kopi">
                <p className="text-xs font-semibold uppercase tracking-wider">
                  Net Monthly Gain
                </p>
                <p className="mt-1 font-tabular text-2xl font-bold">
                  {formatMyr(roi.netMonthlyGainMyr, { signed: true, decimals: 0 })}
                </p>
                <p className="mt-1 font-tabular text-xs font-semibold">
                  {roi.multiple.toFixed(1)}× subscription payback
                </p>
              </div>
            </div>
          </CardContent>
        </Card>
      </section>

      {/* Dark Squares CTA Band */}
      <SlantedSection variant="dark" slantDirection="top-right" className="mt-4">
        <Squares />
        <div className="relative z-10 flex flex-col items-start justify-between gap-6 sm:flex-row sm:items-center">
          <div>
            <h2 className="font-display text-2xl font-bold text-marble sm:text-3xl">
              Run a 90-day POS export audit before committing an outlet
            </h2>
            <p className="mt-1 text-sm text-marble/80">
              Upload a CSV export from StoreHub, FeedMe, Qashier, or Loyverse and inspect data quality immediately.
            </p>
          </div>
          <Button asChild variant="amber" size="lg">
            <Link to="/onboarding">
              Upload 90-Day POS CSV
              <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </Link>
          </Button>
        </div>
      </SlantedSection>
    </div>
  );
}
