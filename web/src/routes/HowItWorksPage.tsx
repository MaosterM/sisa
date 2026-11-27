import { Link } from '@tanstack/react-router';
import {
  AlertTriangle,
  ArrowRight,
  Calendar,
  CloudRain,
  Database,
  Layers,
  ShieldCheck,
} from 'lucide-react';
import { ShinyText } from '@/components/public/ShinyText';
import { SlantedSection } from '@/components/public/SlantedSection';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { usePublicModelCard } from '@/lib/queries';

const MALAYSIAN_DRIVERS = [
  {
    icon: Calendar,
    title: 'National & State Calendars',
    detail:
      'Separates FRI_SAT weekends (Kelantan, Terengganu) from SAT_SUN (KL, Selangor, Penang, Johor) and tracks KPM School Group A vs B balik-kampung shifts.',
  },
  {
    icon: Layers,
    title: 'Ramadan & Buka Puasa Shift',
    detail:
      'Interacts halal status with minutes-to-maghrib: captures daytime dine-in dips (07:00–16:59) and sharp 17:00–20:00 tapau & buka puasa surges.',
  },
  {
    icon: CloudRain,
    title: 'Weather Grid Alignment',
    detail:
      'Joins archived prior-day weather forecasts (rainfall >= 0.5mm / >= 5.0mm) so afternoon thunderstorm slowdowns match what is available at 01:00 MYT.',
  },
  {
    icon: Database,
    title: 'Shared Feature Module',
    detail:
      'One Polars pipeline (sisa_features) enforces strict cutoff_ts < 00:30 MYT across offline 8-fold backtests and nightly inference to prevent leakage.',
  },
];

export function HowItWorksPage() {
  const { data } = usePublicModelCard();
  const { champion, models } = data;

  return (
    <div>
      {/* Header Band */}
      <SlantedSection variant="dark" slantDirection="flat-top" className="pt-10 pb-16">
        <div className="max-w-3xl space-y-4">
          <div className="inline-flex items-center gap-2 rounded-full border border-marble/25 bg-kopi px-3.5 py-1.5 text-xs">
            <ShinyText text={`MODEL CARD · ${champion.modelVersionId.toUpperCase()}`} />
          </div>
          <h1 className="font-display text-3xl font-bold text-marble sm:text-4xl">
            How Sisa forecasts hourly demand &amp; chooses prep quantities
          </h1>
          <p className="text-base leading-relaxed text-marble/85">
            A plain-language model card explaining the data we ingest, how LightGBM
            Quantile forecasts outperform naive averages, how Newsvendor math turns
            margins into prep targets, and where Sisa explicitly stops.
          </p>
        </div>
      </SlantedSection>

      {/* Model Progression & 8-Fold Backtest Accuracy */}
      <section className="mx-auto max-w-7xl px-4 py-10 sm:px-6 lg:px-8">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Card>
            <CardContent className="p-5">
              <p className="text-xs font-semibold uppercase tracking-wider text-pass">
                Champion WAPE
              </p>
              <p className="mt-1 font-tabular text-3xl font-bold text-pandan">
                {(champion.wape * 100).toFixed(1)}%
              </p>
              <p className="mt-1 text-xs text-pass">
                Down from 25.4% seasonal-naive baseline
              </p>
            </CardContent>
          </Card>
          <Card>
            <CardContent className="p-5">
              <p className="text-xs font-semibold uppercase tracking-wider text-pass">
                Forecast Bias
              </p>
              <p className="mt-1 font-tabular text-3xl font-bold text-kopi">
                +{(champion.bias * 100).toFixed(1)}%
              </p>
              <p className="mt-1 text-xs text-pass">
                Within ±3.0% chain promotion gate
              </p>
            </CardContent>
          </Card>
          <Card>
            <CardContent className="p-5">
              <p className="text-xs font-semibold uppercase tracking-wider text-pass">
                Mean Pinball Loss
              </p>
              <p className="mt-1 font-tabular text-3xl font-bold text-kopi">
                {champion.pinballLoss.toFixed(2)}
              </p>
              <p className="mt-1 text-xs text-pass">
                Scored equally across P10, P50, and P90
              </p>
            </CardContent>
          </Card>
          <Card>
            <CardContent className="p-5">
              <p className="text-xs font-semibold uppercase tracking-wider text-pass">
                80% Interval Coverage
              </p>
              <p className="mt-1 font-tabular text-3xl font-bold text-pandan">
                {(champion.metricsDetail.coverage80 * 100).toFixed(1)}%
              </p>
              <p className="mt-1 text-xs text-pass">
                Target [74.0%, 86.0%] across 8 weekly folds
              </p>
            </CardContent>
          </Card>
        </div>

        <Card className="mt-6">
          <CardHeader>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle className="font-display text-xl">
                Three-Stage Model Progression (8-Fold Rolling-Origin Backtest)
              </CardTitle>
              <Badge variant="outline" className="font-tabular">
                {champion.backtestWindow.startDate} → {champion.backtestWindow.endDate}
              </Badge>
            </div>
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Stage / Model</TableHead>
                  <TableHead>Algorithm</TableHead>
                  <TableHead className="text-right">WAPE</TableHead>
                  <TableHead className="text-right">Bias</TableHead>
                  <TableHead className="text-right">Pinball Loss</TableHead>
                  <TableHead className="text-right">80% Coverage</TableHead>
                  <TableHead>Role</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {models.map((m) => (
                  <TableRow key={m.modelVersionId}>
                    <TableCell className="font-semibold text-kopi">{m.name}</TableCell>
                    <TableCell className="font-tabular text-xs text-pass">
                      {m.algorithm}
                    </TableCell>
                    <TableCell data-numeric="true" className="text-right font-semibold">
                      {(m.wape * 100).toFixed(1)}%
                    </TableCell>
                    <TableCell data-numeric="true" className="text-right">
                      {m.bias >= 0 ? `+${(m.bias * 100).toFixed(1)}%` : `${(m.bias * 100).toFixed(1)}%`}
                    </TableCell>
                    <TableCell data-numeric="true" className="text-right font-semibold">
                      {m.pinballLoss.toFixed(2)}
                    </TableCell>
                    <TableCell data-numeric="true" className="text-right">
                      {(m.metricsDetail.coverage80 * 100).toFixed(1)}%
                    </TableCell>
                    <TableCell>
                      <Badge variant={m.status === 'champion' ? 'default' : 'secondary'}>
                        {m.status === 'champion' ? 'Champion' : 'Benchmark'}
                      </Badge>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </section>

      {/* Malaysian Features & Newsvendor Economics */}
      <SlantedSection variant="marble" slantDirection="top-right" className="border-y border-kopi/15">
        <div className="grid grid-cols-1 gap-8 lg:grid-cols-12">
          <div className="space-y-4 lg:col-span-7">
            <h2 className="font-display text-2xl font-bold text-kopi">
              Data used: built for Malaysian F&amp;B realities
            </h2>
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              {MALAYSIAN_DRIVERS.map((drv) => {
                const Icon = drv.icon;
                return (
                  <Card key={drv.title}>
                    <CardContent className="p-4">
                      <Icon className="h-5 w-5 text-pandan" aria-hidden="true" />
                      <h3 className="mt-2.5 font-semibold text-kopi">{drv.title}</h3>
                      <p className="mt-1 text-xs leading-relaxed text-pass">
                        {drv.detail}
                      </p>
                    </CardContent>
                  </Card>
                );
              })}
            </div>
          </div>

          <div className="lg:col-span-5">
            <Card className="h-full border-kopi/20 bg-porcelain">
              <CardHeader>
                <Badge className="w-fit font-tabular">Newsvendor Decision Layer</Badge>
                <CardTitle className="mt-2 font-display text-xl">
                  Why Q* exceeds P50 for high-margin SKUs
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-3 text-sm text-pass">
                <p>
                  Forecasting the median (<span className="font-tabular font-semibold text-kopi">P50</span>)
                  assumes a missed sale costs the same as throwing away unsold food. In kopitiams,
                  losing a RM 3.50 Karipap (<span className="font-tabular font-semibold text-kopi">Cu = RM 2.40</span>)
                  hurts over 2× more than wasting one (<span className="font-tabular font-semibold text-kopi">Co = RM 1.10</span>).
                </p>
                <div className="rounded-lg border border-kopi/15 bg-marble p-3.5 font-tabular text-xs text-kopi">
                  <div>CR = Cu / (Cu + Co) = 2.40 / (2.40 + 1.10) = 0.6857</div>
                  <div className="mt-1">08:00 MYT: P10 = 28 · P50 = 40 · P90 = 56</div>
                  <div className="mt-1 font-bold text-pandan">
                    Q*(0.6857) = 40 + ((0.6857 - 0.50) / 0.40) × (56 - 40) = 47 pcs
                  </div>
                </div>
                <p className="text-xs">
                  Low-margin/high-spoilage items automatically interpolate below P50 toward P10, and
                  multi-unit trays round cleanly to each SKU&apos;s batch size.
                </p>
              </CardContent>
            </Card>
          </div>
        </div>
      </SlantedSection>

      {/* Model Limits, Graceful Fallback & Out-of-Scope Boundaries */}
      <section className="mx-auto max-w-7xl px-4 py-12 sm:px-6 lg:px-8">
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 font-display text-xl">
                <ShieldCheck className="h-5 w-5 text-pandan" aria-hidden="true" />
                Known Model Limits &amp; Fallbacks
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3 text-sm text-pass">
              <p>
                <strong className="text-kopi">Cold-start SKUs (&lt; 14 days POS history):</strong>{' '}
                Automatically routed to <span className="font-tabular">SeasonalNaive(168h)</span> until
                two full weekly cycles accumulate.
              </p>
              <p>
                <strong className="text-kopi">Menu shocks &amp; unannounced promos:</strong>{' '}
                Flash voucher campaigns or unscheduled outlet renovations are outside historical
                POS lags; supervisors can adjust batch steppers directly on <span className="font-tabular">/today</span>.
              </p>
              <Alert variant="warning" className="mt-3">
                <AlertTriangle className="h-4 w-4 text-kopi" aria-hidden="true" />
                <AlertTitle>04:00 MYT Nightly Failure Fallback</AlertTitle>
                <AlertDescription>
                  If a nightly job misses 04:00 MYT, Sisa automatically serves yesterday&apos;s Day+2
                  forecast (<span className="font-tabular font-semibold">FALLBACK_PRIOR_HORIZON</span>) with a
                  visible warning banner — never blocking morning prep.
                </AlertDescription>
              </Alert>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="font-display text-xl">
                Explicit Product Boundaries (What Sisa Is Not)
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3 text-sm text-pass">
              <ul className="space-y-2.5">
                <li>
                  <strong className="text-kopi">1. No POS of our own:</strong> Ingests sales via
                  webhook or 90-day CSV from StoreHub, FeedMe, Qashier, or Loyverse — no cashiering or LHDN e-Invoicing.
                </li>
                <li>
                  <strong className="text-kopi">2. No raw-ingredient purchasing:</strong> Outputs
                  finished-item and batch prep quantities for kitchen stations — not supplier POs or GRNs.
                </li>
                <li>
                  <strong className="text-kopi">3. No native App Store app:</strong> Runs as a
                  tablet-first offline web app with Service Worker caching for <span className="font-tabular">/today</span>.
                </li>
              </ul>
              <div className="pt-3">
                <Button asChild>
                  <Link to="/onboarding">
                    Test Your 90-Day POS CSV
                    <ArrowRight className="h-4 w-4" aria-hidden="true" />
                  </Link>
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      </section>
    </div>
  );
}
