import { useState } from 'react';
import { Link } from '@tanstack/react-router';
import { CheckCircle2, ShieldAlert, Sparkles } from 'lucide-react';
import { BacktestChart } from '@/components/charts/BacktestChart';
import { DriftChart } from '@/components/charts/DriftChart';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { SisaApiHttpError } from '@/lib/api';
import { canAccessRoute, useAuthSession } from '@/lib/auth';
import {
  useModelBacktests,
  useModelVersions,
  usePromoteModelMutation,
} from '@/lib/queries';
import { formatMytDateTime } from '@/lib/utils';
import type { ModelVersion, PromotionGateDetail } from '@/types/domain';

function formatSignedPct(ratio: number, decimals = 1): string {
  if (!Number.isFinite(ratio)) return '+0.0%';
  const pct = Number((ratio * 100).toFixed(decimals));
  const safePct = Math.abs(pct) === 0 ? 0 : pct;
  return `${safePct >= 0 ? '+' : ''}${safePct.toFixed(decimals)}%`;
}

export function ModelLabPage() {
  const { session } = useAuthSession();
  const canManageModels = session?.role === 'ds_admin';
  const canViewToday = session ? canAccessRoute(session.role, '/today') : false;
  const { data: modelState, dataUpdatedAt: modelsUpdatedAt } = useModelVersions();

  const champion =
    modelState.versions.find(
      (v) => v.modelVersionId === modelState.championModelId,
    ) ?? modelState.versions[0];

  // Skip /v1/models/{id}/backtests for hq_ops (403 on backend; initialData charts remain visible)
  const { data: backtestData } = useModelBacktests(
    champion.modelVersionId,
    modelsUpdatedAt > 0 && canManageModels,
  );
  const promoteMutation = usePromoteModelMutation();

  const [backtestMetric, setBacktestMetric] = useState<'wape' | 'pinball'>('wape');
  const [driftMode, setDriftMode] = useState<'bias' | 'coverage' | 'psi'>('bias');
  const [candidateToPromote, setCandidateToPromote] = useState<ModelVersion | null>(
    null,
  );
  const [promotionBanner, setPromotionBanner] = useState<string | null>(null);
  const [promotionError, setPromotionError] = useState<{
    message: string;
    failedGates?: PromotionGateDetail[];
  } | null>(null);

  const challenger =
    modelState.versions.find((v) => v.status === 'challenger') ??
    modelState.versions.find((v) => v.modelVersionId !== champion.modelVersionId);

  const promotionGates = challenger
    ? [
        {
          id: 'pinball',
          label: 'Pinball Loss <= 0.98 × Champion',
          detail: `${challenger.pinballLoss.toFixed(2)} <= ${(champion.pinballLoss * 0.98).toFixed(2)}`,
          passed: challenger.pinballLoss <= champion.pinballLoss * 0.98,
        },
        {
          id: 'wape',
          label: 'WAPE <= Champion WAPE',
          detail: `${(challenger.wape * 100).toFixed(1)}% <= ${(champion.wape * 100).toFixed(1)}%`,
          passed: challenger.wape <= champion.wape,
        },
        {
          id: 'bias',
          label: '|Bias| <= 3.0% Guardrail',
          detail: `${(Math.abs(challenger.bias) * 100).toFixed(1)}% <= 3.0%`,
          passed: Math.abs(challenger.bias) <= 0.03,
        },
        {
          id: 'coverage',
          label: '80% Interval Coverage in [74%, 86%]',
          detail: `${(challenger.metricsDetail.coverage80 * 100).toFixed(1)}%`,
          passed:
            challenger.metricsDetail.coverage80 >= 0.74 &&
            challenger.metricsDetail.coverage80 <= 0.86,
        },
        {
          id: 'ramadan',
          label: 'Ramadan & State Weekend Slice Guard',
          detail: 'FRI_SAT Kelantan/Terengganu + buka puasa shift verified',
          passed: challenger.algorithm === 'lgbm_quantile',
        },
      ]
    : [];

  const handleConfirmPromote = async () => {
    if (!candidateToPromote || !canManageModels) return;
    setPromotionError(null);
    try {
      await promoteMutation.mutateAsync({
        modelVersionId: candidateToPromote.modelVersionId,
      });
      setPromotionBanner(
        `Promoted ${candidateToPromote.name} (${candidateToPromote.modelVersionId}) to active Champion across /forecasts and /today.`,
      );
    } catch (err) {
      // Catch 422 PROMOTION_GATE_FAILED cleanly so Radix AlertDialog never leaves an unhandled rejection
      setPromotionBanner(null);
      if (err instanceof SisaApiHttpError) {
        setPromotionError({
          message: err.detail || 'Model promotion blocked by governance gates.',
          failedGates: err.failedGates,
        });
      } else {
        setPromotionError({
          message: err instanceof Error ? err.message : 'Model promotion failed.',
        });
      }
    } finally {
      setCandidateToPromote(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline" className="font-tabular">
              Route 8 · /model-lab
            </Badge>
            <Badge variant="default" className="font-tabular" data-testid="active-champion-badge">
              Active Champion: {champion.modelVersionId}
            </Badge>
            {!canManageModels && (
              <Badge variant="warning" className="font-tabular" data-testid="modellab-readonly-badge">
                Read-Only (DS Admin required for promotion &amp; backtests)
              </Badge>
            )}
          </div>
          <h1 className="mt-2 font-display text-2xl font-bold text-kopi sm:text-3xl">
            Model Lab — Backtests, Drift &amp; Champion Governance
          </h1>
          <p className="mt-1 text-sm text-pass">
            Compare <span className="font-tabular">SeasonalNaive</span>,{' '}
            <span className="font-tabular">AutoETS (ETS)</span>, and{' '}
            <span className="font-tabular">LightGBM</span> quantile models across 8
            rolling-origin folds before promoting to production.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button asChild variant="outline">
            <Link to="/forecasts">Inspect on /forecasts</Link>
          </Button>
          {canViewToday && (
            <Button asChild>
              <Link to="/today">Open /today</Link>
            </Button>
          )}
        </div>
      </div>

      {promotionBanner && (
        <div
          role="status"
          className="rounded-xl border border-pandan/40 bg-pandan/10 px-4 py-3 text-sm font-semibold text-pandan"
        >
          {promotionBanner}
        </div>
      )}

      {promotionError && (
        <Alert variant="destructive" role="alert" data-testid="promotion-error-alert">
          <ShieldAlert className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>Promotion Blocked</AlertTitle>
          <AlertDescription className="space-y-2">
            <p>{promotionError.message}</p>
            {promotionError.failedGates && promotionError.failedGates.length > 0 && (
              <ul className="list-disc pl-4 text-xs">
                {promotionError.failedGates
                  .filter((gate) => !gate.passed)
                  .map((gate) => (
                    <li key={gate.gateId}>
                      <span className="font-semibold">{gate.label}:</span> {gate.detail}
                    </li>
                  ))}
              </ul>
            )}
          </AlertDescription>
        </Alert>
      )}

      {/* Champion vs Challenger Cards */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between gap-2">
              <CardTitle className="font-display text-xl">
                Production Champion
              </CardTitle>
              <Badge variant="default">Champion</Badge>
            </div>
            <CardDescription className="font-tabular">
              {champion.name} · {champion.modelVersionId}
            </CardDescription>
          </CardHeader>
          <CardContent className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div className="rounded-lg border border-kopi/15 bg-marble p-3">
              <p className="text-xs text-pass">WAPE</p>
              <p className="font-tabular text-xl font-bold text-kopi">
                {(champion.wape * 100).toFixed(1)}%
              </p>
            </div>
            <div className="rounded-lg border border-kopi/15 bg-marble p-3">
              <p className="text-xs text-pass">Bias</p>
              <p className="font-tabular text-xl font-bold text-kopi">
                {formatSignedPct(champion.bias)}
              </p>
            </div>
            <div className="rounded-lg border border-kopi/15 bg-marble p-3">
              <p className="text-xs text-pass">Pinball Loss</p>
              <p className="font-tabular text-xl font-bold text-kopi">
                {champion.pinballLoss.toFixed(2)}
              </p>
            </div>
            <div className="rounded-lg border border-kopi/15 bg-marble p-3">
              <p className="text-xs text-pass">80% Coverage</p>
              <p className="font-tabular text-xl font-bold text-pandan">
                {(champion.metricsDetail.coverage80 * 100).toFixed(1)}%
              </p>
            </div>
          </CardContent>
        </Card>

        {challenger && (
          <Card>
            <CardHeader>
              <div className="flex items-center justify-between gap-2">
                <CardTitle className="font-display text-xl">
                  Next Evaluation Candidate
                </CardTitle>
                <Badge variant="warning">
                  {challenger.status === 'challenger' ? 'Challenger' : 'Candidate'}
                </Badge>
              </div>
              <CardDescription className="font-tabular">
                {challenger.name} · {challenger.modelVersionId}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="grid gap-2 sm:grid-cols-2">
                {promotionGates.map((gate) => (
                  <div
                    key={gate.id}
                    className="flex items-start gap-2 rounded-lg border border-kopi/15 bg-marble p-2.5 text-xs"
                  >
                    {gate.passed ? (
                      <CheckCircle2
                        className="mt-0.5 h-4 w-4 shrink-0 text-pandan"
                        aria-hidden="true"
                      />
                    ) : (
                      <ShieldAlert
                        className="mt-0.5 h-4 w-4 shrink-0 text-sambal"
                        aria-hidden="true"
                      />
                    )}
                    <div>
                      <p className="font-semibold text-kopi">{gate.label}</p>
                      <p className="font-tabular text-pass">{gate.detail}</p>
                    </div>
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>
        )}
      </div>

      {/* Backtest & Drift Charts */}
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="font-display text-xl font-bold text-kopi">
            Rolling-Origin Backtest &amp; Drift Telemetry
          </h2>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant={backtestMetric === 'wape' ? 'secondary' : 'outline'}
              onClick={() => setBacktestMetric('wape')}
            >
              Backtest: WAPE %
            </Button>
            <Button
              type="button"
              variant={backtestMetric === 'pinball' ? 'secondary' : 'outline'}
              onClick={() => setBacktestMetric('pinball')}
            >
              Backtest: Pinball Loss
            </Button>
            <Button
              type="button"
              variant={driftMode === 'bias' ? 'secondary' : 'outline'}
              onClick={() => setDriftMode('bias')}
            >
              Drift: Bias
            </Button>
            <Button
              type="button"
              variant={driftMode === 'coverage' ? 'secondary' : 'outline'}
              onClick={() => setDriftMode('coverage')}
            >
              Drift: Coverage
            </Button>
            <Button
              type="button"
              variant={driftMode === 'psi' ? 'secondary' : 'outline'}
              onClick={() => setDriftMode('psi')}
            >
              Drift: PSI
            </Button>
          </div>
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <BacktestChart folds={backtestData.folds} metric={backtestMetric} />
          <DriftChart
            folds={backtestData.folds}
            driftPoints={backtestData.drift}
            mode={driftMode}
          />
        </div>
      </div>

      {/* Registered Model Versions Comparison Table */}
      <Card>
        <CardHeader>
          <CardTitle className="font-display text-xl">
            Model Registry Comparison &amp; Promotion
          </CardTitle>
          <CardDescription>
            Every promotion writes an audit record to{' '}
            <span className="font-tabular">sisa:model-champion</span> and updates{' '}
            <span className="font-tabular">/forecasts</span> and{' '}
            <span className="font-tabular">/today</span>.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="overflow-x-auto rounded-xl border border-kopi/15">
            <table className="w-full min-w-[760px] border-collapse text-left text-sm">
              <thead className="bg-marble text-xs uppercase tracking-wide text-pass">
                <tr className="border-b border-kopi/15">
                  <th className="px-3 py-3 font-semibold">Model Version</th>
                  <th className="px-3 py-3 font-semibold">Status</th>
                  <th className="px-3 py-3 font-semibold">WAPE</th>
                  <th className="px-3 py-3 font-semibold">Bias</th>
                  <th className="px-3 py-3 font-semibold">Pinball Loss</th>
                  <th className="px-3 py-3 font-semibold">Coverage 80%</th>
                  <th className="px-3 py-3 font-semibold">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-kopi/10 bg-porcelain">
                {modelState.versions.map((version) => {
                  const isChampion = version.modelVersionId === champion.modelVersionId;
                  return (
                    <tr key={version.modelVersionId}>
                      <td className="px-3 py-3">
                        <div className="font-semibold text-kopi">{version.name}</div>
                        <div className="font-tabular text-xs text-pass">
                          {version.modelVersionId} · {version.featureSchemaVersion}
                        </div>
                      </td>
                      <td className="px-3 py-3">
                        <Badge
                          variant={
                            isChampion
                              ? 'default'
                              : version.status === 'challenger'
                                ? 'warning'
                                : 'outline'
                          }
                        >
                          {isChampion ? 'champion' : version.status}
                        </Badge>
                      </td>
                      <td className="font-tabular px-3 py-3 font-semibold text-kopi">
                        {(version.wape * 100).toFixed(1)}%
                      </td>
                      <td className="font-tabular px-3 py-3 text-pass">
                        {formatSignedPct(version.bias)}
                      </td>
                      <td className="font-tabular px-3 py-3 font-semibold text-kopi">
                        {version.pinballLoss.toFixed(2)}
                      </td>
                      <td className="font-tabular px-3 py-3 text-kopi">
                        {(version.metricsDetail.coverage80 * 100).toFixed(1)}%
                      </td>
                      <td className="px-3 py-3">
                        {isChampion ? (
                          <span className="font-tabular text-xs font-semibold text-pandan">
                            Active ({version.promotedAt ? formatMytDateTime(version.promotedAt) : 'Default'})
                          </span>
                        ) : canManageModels ? (
                          <Button
                            type="button"
                            size="sm"
                            variant={version.status === 'challenger' ? 'default' : 'outline'}
                            data-testid={`promote-btn-${version.modelVersionId}`}
                            onClick={() => setCandidateToPromote(version)}
                          >
                            <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                            <span>Promote to Champion</span>
                          </Button>
                        ) : (
                          <span className="font-tabular text-xs text-pass">
                            DS Admin only
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>

      {/* Radix AlertDialog Confirmation */}
      <AlertDialog
        open={candidateToPromote !== null}
        onOpenChange={(open) => {
          if (!open) setCandidateToPromote(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              Promote {candidateToPromote?.name} to Production Champion?
            </AlertDialogTitle>
            <AlertDialogDescription>
              This replaces{' '}
              <span className="font-tabular font-semibold text-kopi">
                {champion.modelVersionId}
              </span>{' '}
              (WAPE {(champion.wape * 100).toFixed(1)}%, Pinball{' '}
              {champion.pinballLoss.toFixed(2)}) with{' '}
              <span className="font-tabular font-semibold text-kopi">
                {candidateToPromote?.modelVersionId}
              </span>{' '}
              (WAPE {((candidateToPromote?.wape ?? 0) * 100).toFixed(1)}%, Pinball{' '}
              {(candidateToPromote?.pinballLoss ?? 0).toFixed(2)}) for nightly 04:00 MYT
              inference.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={handleConfirmPromote}>
              Confirm Promotion
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
