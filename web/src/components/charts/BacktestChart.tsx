import { useCallback, useMemo } from 'react';
import { AxisBottom, AxisLeft } from '@visx/axis';
import { curveMonotoneX } from '@visx/curve';
import { localPoint } from '@visx/event';
import { GridRows } from '@visx/grid';
import { Group } from '@visx/group';
import { ParentSize } from '@visx/responsive';
import { scaleLinear, scalePoint } from '@visx/scale';
import { Line, LinePath } from '@visx/shape';
import { defaultStyles, TooltipWithBounds, useTooltip } from '@visx/tooltip';
import type { BacktestFoldResult } from '@/types/domain';

export interface BacktestChartProps {
  folds: BacktestFoldResult[];
  metric?: 'wape' | 'pinball';
  height?: number;
}

const MARGIN = { top: 20, right: 20, bottom: 38, left: 54 };

function BacktestChartInner({
  width,
  height,
  folds,
  metric,
  tooltipData,
  tooltipOpen,
  showTooltip,
  hideTooltip,
}: {
  width: number;
  height: number;
  folds: BacktestFoldResult[];
  metric: 'wape' | 'pinball';
  tooltipData?: BacktestFoldResult;
  tooltipOpen: boolean;
  showTooltip: (args: {
    tooltipData?: BacktestFoldResult;
    tooltipLeft?: number;
    tooltipTop?: number;
  }) => void;
  hideTooltip: () => void;
}) {
  const innerWidth = Math.max(width - MARGIN.left - MARGIN.right, 160);
  const innerHeight = Math.max(height - MARGIN.top - MARGIN.bottom, 120);

  const getNaive = useCallback(
    (f: BacktestFoldResult) => (metric === 'wape' ? f.seasonalNaiveWape * 100 : f.seasonalNaivePinball),
    [metric],
  );
  const getEts = useCallback(
    (f: BacktestFoldResult) => (metric === 'wape' ? f.etsWape * 100 : f.etsPinball),
    [metric],
  );
  const getLgbm = useCallback(
    (f: BacktestFoldResult) => (metric === 'wape' ? f.lgbmWape * 100 : f.lgbmPinball),
    [metric],
  );

  const { xScale, yScale } = useMemo(() => {
    const xSc = scalePoint<string>({
      domain: folds.map((f) => `F${f.fold}`),
      range: [0, innerWidth],
      padding: 0.25,
    });

    const values = folds
      .flatMap((f) => [getNaive(f), getEts(f), getLgbm(f)])
      .filter((v) => Number.isFinite(v));
    const minVal = values.length > 0 ? Math.min(...values, 0) : 0;
    const maxVal = values.length > 0 ? Math.max(...values, 1) : 1;
    const yMin = Math.max(0, Math.floor(minVal * 0.8));
    const yMax = Math.max(yMin + 1, Math.ceil(maxVal * 1.12));

    const ySc = scaleLinear<number>({
      domain: [yMin, yMax],
      range: [innerHeight, 0],
      nice: true,
    });

    return { xScale: xSc, yScale: ySc };
  }, [folds, getEts, getLgbm, getNaive, innerHeight, innerWidth]);

  const handlePointerMove = useCallback(
    (event: React.MouseEvent<SVGRectElement>) => {
      if (folds.length === 0) return;
      const coords = localPoint(event);
      if (!coords) return;
      const relX = coords.x - MARGIN.left;

      let closest = folds[0];
      let minDist = Number.POSITIVE_INFINITY;
      for (const fold of folds) {
        const px = xScale(`F${fold.fold}`) ?? 0;
        const dist = Math.abs(px - relX);
        if (dist < minDist) {
          minDist = dist;
          closest = fold;
        }
      }

      const cx = xScale(`F${closest.fold}`) ?? 0;
      const cy = yScale(getLgbm(closest));
      showTooltip({
        tooltipData: closest,
        tooltipLeft: cx + MARGIN.left,
        tooltipTop: cy + MARGIN.top,
      });
    },
    [folds, getLgbm, showTooltip, xScale, yScale],
  );

  return (
    <svg
      width={width}
      height={height}
      role="img"
      aria-label={`8-fold rolling-origin backtest ${metric === 'wape' ? 'WAPE percentage' : 'Pinball loss'}`}
      data-testid="backtest-chart-svg"
      className="block overflow-visible"
    >
      <Group left={MARGIN.left} top={MARGIN.top}>
        <GridRows
          scale={yScale}
          width={innerWidth}
          stroke="#1E1714"
          strokeOpacity={0.12}
          strokeDasharray="2 3"
        />

        <LinePath
          data={folds}
          defined={(d) => Number.isFinite(getNaive(d))}
          x={(d) => xScale(`F${d.fold}`) ?? 0}
          y={(d) => yScale(Number.isFinite(getNaive(d)) ? getNaive(d) : 0)}
          curve={curveMonotoneX}
          stroke="#475156"
          strokeWidth={1.75}
          strokeDasharray="5 4"
        />

        <LinePath
          data={folds}
          defined={(d) => Number.isFinite(getEts(d))}
          x={(d) => xScale(`F${d.fold}`) ?? 0}
          y={(d) => yScale(Number.isFinite(getEts(d)) ? getEts(d) : 0)}
          curve={curveMonotoneX}
          stroke="#1E1714"
          strokeWidth={1.75}
          strokeDasharray="2 3"
        />

        <LinePath
          data={folds}
          defined={(d) => Number.isFinite(getLgbm(d))}
          x={(d) => xScale(`F${d.fold}`) ?? 0}
          y={(d) => yScale(Number.isFinite(getLgbm(d)) ? getLgbm(d) : 0)}
          curve={curveMonotoneX}
          stroke="#195A3C"
          strokeWidth={2.75}
        />

        {folds
          .filter((f) => Number.isFinite(getLgbm(f)))
          .map((f) => (
            <circle
              key={f.fold}
              cx={xScale(`F${f.fold}`) ?? 0}
              cy={yScale(getLgbm(f))}
              r={3.5}
              fill="#195A3C"
              stroke="#FFFFFF"
              strokeWidth={1.2}
            />
          ))}

        {tooltipOpen && tooltipData && (
          <Line
            from={{ x: xScale(`F${tooltipData.fold}`) ?? 0, y: 0 }}
            to={{ x: xScale(`F${tooltipData.fold}`) ?? 0, y: innerHeight }}
            stroke="#1E1714"
            strokeOpacity={0.35}
            strokeDasharray="3 3"
            pointerEvents="none"
          />
        )}

        <AxisBottom
          top={innerHeight}
          scale={xScale}
          stroke="#475156"
          tickStroke="#475156"
          tickLabelProps={() => ({
            fill: '#475156',
            fontSize: 11,
            fontFamily: 'JetBrains Mono, ui-monospace, monospace',
            textAnchor: 'middle',
            'data-chart-tick': 'true',
          })}
        />

        <AxisLeft
          scale={yScale}
          numTicks={5}
          tickFormat={(v) =>
            metric === 'wape' ? `${Number(v).toFixed(0)}%` : Number(v).toFixed(2)
          }
          stroke="#475156"
          tickStroke="#475156"
          tickLabelProps={() => ({
            fill: '#475156',
            fontSize: 11,
            fontFamily: 'JetBrains Mono, ui-monospace, monospace',
            textAnchor: 'end',
            dx: -4,
            dy: 3,
            'data-chart-tick': 'true',
          })}
        />

        <rect
          x={0}
          y={0}
          width={innerWidth}
          height={innerHeight}
          fill="transparent"
          onMouseMove={handlePointerMove}
          onMouseLeave={hideTooltip}
        />
      </Group>
    </svg>
  );
}

export function BacktestChart({
  folds,
  metric = 'wape',
  height = 270,
}: BacktestChartProps) {
  const {
    tooltipData,
    tooltipLeft,
    tooltipTop,
    tooltipOpen,
    showTooltip,
    hideTooltip,
  } = useTooltip<BacktestFoldResult>();

  if (folds.length === 0) {
    return (
      <div className="flex h-48 items-center justify-center rounded-xl border border-kopi/15 bg-porcelain p-6 text-sm text-pass">
        No backtest fold metrics available.
      </div>
    );
  }

  return (
    <div className="w-full rounded-xl border border-kopi/15 bg-porcelain p-4 text-kopi">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="font-display text-base font-bold text-kopi">
            8-Fold Rolling-Origin Backtest ({metric === 'wape' ? 'WAPE %' : 'Pinball Loss'})
          </h3>
          <p className="font-tabular text-xs text-pass">
            Weekly origin folds (28 Sep – 16 Nov 2026)
          </p>
        </div>
        <div className="font-tabular flex flex-wrap items-center gap-3 text-xs text-pass">
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-0.5 w-4 bg-pandan" /> LightGBM
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-0.5 w-4 border-t-2 border-dotted border-kopi" /> AutoETS
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-0.5 w-4 border-t-2 border-dashed border-pass" /> SeasonalNaive
          </span>
        </div>
      </div>

      <div
        className="relative w-full select-none"
        style={{ height: `${height}px` }}
        data-testid="backtest-chart-container"
      >
        <ParentSize debounceTime={0}>
          {({ width, height: measuredHeight }) => (
            <BacktestChartInner
              width={width > 0 ? width : 580}
              height={measuredHeight > 0 ? measuredHeight : height}
              folds={folds}
              metric={metric}
              tooltipData={tooltipData}
              tooltipOpen={tooltipOpen}
              showTooltip={showTooltip}
              hideTooltip={hideTooltip}
            />
          )}
        </ParentSize>

        {tooltipOpen && tooltipData && (
          <TooltipWithBounds
            left={tooltipLeft}
            top={tooltipTop}
            style={{
              ...defaultStyles,
              backgroundColor: '#1E1714',
              color: '#F6F2E9',
              borderRadius: '8px',
              padding: '8px 10px',
              fontSize: '12px',
              border: '1px solid rgba(246, 242, 233, 0.2)',
              zIndex: 30,
              pointerEvents: 'none',
            }}
          >
            <div className="font-tabular font-semibold">
              Fold {tooltipData.fold} · {tooltipData.foldOriginDate}
            </div>
            <div className="font-tabular mt-1 space-y-0.5 text-xs">
              <div className="text-amber">
                LightGBM: {metric === 'wape' ? `${(tooltipData.lgbmWape * 100).toFixed(1)}%` : tooltipData.lgbmPinball.toFixed(2)}
              </div>
              <div>
                AutoETS: {metric === 'wape' ? `${(tooltipData.etsWape * 100).toFixed(1)}%` : tooltipData.etsPinball.toFixed(2)}
              </div>
              <div>
                SeasonalNaive: {metric === 'wape' ? `${(tooltipData.seasonalNaiveWape * 100).toFixed(1)}%` : tooltipData.seasonalNaivePinball.toFixed(2)}
              </div>
            </div>
          </TooltipWithBounds>
        )}
      </div>
    </div>
  );
}
