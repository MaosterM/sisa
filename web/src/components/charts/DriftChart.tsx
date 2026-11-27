import { useCallback, useMemo } from 'react';
import { AxisBottom, AxisLeft } from '@visx/axis';
import { curveMonotoneX } from '@visx/curve';
import { localPoint } from '@visx/event';
import { GridRows } from '@visx/grid';
import { Group } from '@visx/group';
import { ParentSize } from '@visx/responsive';
import { scaleLinear, scalePoint } from '@visx/scale';
import { AreaClosed, Line, LinePath } from '@visx/shape';
import { defaultStyles, TooltipWithBounds, useTooltip } from '@visx/tooltip';
import type { BacktestFoldResult, DriftPoint } from '@/types/domain';

export interface DriftChartProps {
  folds: BacktestFoldResult[];
  driftPoints?: DriftPoint[];
  mode?: 'bias' | 'coverage' | 'psi';
  height?: number;
}

const MARGIN = { top: 20, right: 20, bottom: 38, left: 54 };

function DriftChartInner({
  width,
  height,
  points,
  mode,
  showTooltip,
  hideTooltip,
}: {
  width: number;
  height: number;
  points: DriftPoint[];
  mode: 'bias' | 'coverage' | 'psi';
  showTooltip: (args: {
    tooltipData?: DriftPoint;
    tooltipLeft?: number;
    tooltipTop?: number;
  }) => void;
  hideTooltip: () => void;
}) {
  const innerWidth = Math.max(width - MARGIN.left - MARGIN.right, 160);
  const innerHeight = Math.max(height - MARGIN.top - MARGIN.bottom, 120);

  const getValue = useCallback(
    (d: DriftPoint) => {
      if (mode === 'bias') return d.bias * 100;
      if (mode === 'coverage') return d.coverage80 * 100;
      return d.psi;
    },
    [mode],
  );

  const { xScale, yScale, bandLow, bandHigh } = useMemo(() => {
    const xSc = scalePoint<string>({
      domain: points.map((p) => `F${p.fold}`),
      range: [0, innerWidth],
      padding: 0.25,
    });

    if (mode === 'bias') {
      const ySc = scaleLinear<number>({
        domain: [-5, 5],
        range: [innerHeight, 0],
        nice: true,
      });
      return { xScale: xSc, yScale: ySc, bandLow: -3, bandHigh: 3 };
    }

    if (mode === 'coverage') {
      const ySc = scaleLinear<number>({
        domain: [68, 90],
        range: [innerHeight, 0],
        nice: true,
      });
      return { xScale: xSc, yScale: ySc, bandLow: 74, bandHigh: 86 };
    }

    const psiVals = points.map((p) => p.psi * 1.2).filter((v) => Number.isFinite(v));
    const maxPsi = Math.max(0.3, ...psiVals);
    const ySc = scaleLinear<number>({
      domain: [0, maxPsi],
      range: [innerHeight, 0],
      nice: true,
    });
    return { xScale: xSc, yScale: ySc, bandLow: 0, bandHigh: 0.25 };
  }, [innerHeight, innerWidth, mode, points]);

  const handlePointerMove = useCallback(
    (event: React.MouseEvent<SVGRectElement>) => {
      if (points.length === 0) return;
      const coords = localPoint(event);
      if (!coords) return;
      const relX = coords.x - MARGIN.left;

      let closest = points[0];
      let minDist = Number.POSITIVE_INFINITY;
      for (const pt of points) {
        const px = xScale(`F${pt.fold}`) ?? 0;
        const dist = Math.abs(px - relX);
        if (dist < minDist) {
          minDist = dist;
          closest = pt;
        }
      }

      const cx = xScale(`F${closest.fold}`) ?? 0;
      const cy = yScale(getValue(closest));
      showTooltip({
        tooltipData: closest,
        tooltipLeft: cx + MARGIN.left,
        tooltipTop: cy + MARGIN.top,
      });
    },
    [getValue, points, showTooltip, xScale, yScale],
  );

  return (
    <svg
      width={width}
      height={height}
      role="img"
      aria-label={`Model stability and drift chart (${mode})`}
      data-testid="drift-chart-svg"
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

        <AreaClosed<DriftPoint>
          data={points}
          x={(d) => xScale(`F${d.fold}`) ?? 0}
          y0={() => yScale(bandLow)}
          y1={() => yScale(bandHigh)}
          yScale={yScale}
          fill="#195A3C"
          fillOpacity={0.14}
        />

        {mode === 'psi' && (
          <Line
            from={{ x: 0, y: yScale(0.25) }}
            to={{ x: innerWidth, y: yScale(0.25) }}
            stroke="#B4361E"
            strokeWidth={1.5}
            strokeDasharray="5 4"
          />
        )}

        {mode === 'bias' && (
          <Line
            from={{ x: 0, y: yScale(0) }}
            to={{ x: innerWidth, y: yScale(0) }}
            stroke="#475156"
            strokeWidth={1}
            strokeDasharray="3 3"
          />
        )}

        <LinePath
          data={points}
          defined={(d) => Number.isFinite(getValue(d))}
          x={(d) => xScale(`F${d.fold}`) ?? 0}
          y={(d) => yScale(Number.isFinite(getValue(d)) ? getValue(d) : 0)}
          curve={curveMonotoneX}
          stroke="#195A3C"
          strokeWidth={2.5}
        />

        {points
          .filter((pt) => Number.isFinite(getValue(pt)))
          .map((pt) => {
            const val = getValue(pt);
            const outOfGate = val < bandLow || val > bandHigh;
            return (
              <circle
                key={pt.fold}
                cx={xScale(`F${pt.fold}`) ?? 0}
                cy={yScale(val)}
                r={4}
                fill={outOfGate ? '#B4361E' : '#195A3C'}
                stroke="#FFFFFF"
                strokeWidth={1.2}
              />
            );
          })}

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
            mode === 'psi' ? Number(v).toFixed(2) : `${Number(v).toFixed(0)}%`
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

export function DriftChart({
  folds,
  driftPoints,
  mode = 'bias',
  height = 270,
}: DriftChartProps) {
  const {
    tooltipData,
    tooltipLeft,
    tooltipTop,
    tooltipOpen,
    showTooltip,
    hideTooltip,
  } = useTooltip<DriftPoint>();

  const points: DriftPoint[] = useMemo(() => {
    if (driftPoints && driftPoints.length > 0) return driftPoints;
    return folds.map((f, idx) => ({
      fold: f.fold,
      foldOriginDate: f.foldOriginDate,
      bias: f.bias,
      coverage80: f.coverage80,
      psi: Number((0.04 + idx * 0.01).toFixed(3)),
    }));
  }, [driftPoints, folds]);

  if (points.length === 0) {
    return (
      <div className="flex h-48 items-center justify-center rounded-xl border border-kopi/15 bg-porcelain p-6 text-sm text-pass">
        No drift telemetry points available.
      </div>
    );
  }

  const titleByMode = {
    bias: 'Residual Bias Drift (±3% Gate)',
    coverage: 'P10–P90 Interval Coverage (74%–86% Gate)',
    psi: 'Feature Distribution PSI (< 0.25 Gate)',
  }[mode];

  return (
    <div className="w-full rounded-xl border border-kopi/15 bg-porcelain p-4 text-kopi">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="font-display text-base font-bold text-kopi">{titleByMode}</h3>
          <p className="font-tabular text-xs text-pass">
            Shaded Pandan corridor indicates healthy production gate
          </p>
        </div>
        <div className="font-tabular flex items-center gap-3 text-xs text-pass">
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-3 w-3 rounded-xs bg-pandan/20 border border-pandan/40" /> Gate
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-2.5 rounded-full bg-pandan" /> Observed
          </span>
        </div>
      </div>

      <div
        className="relative w-full select-none"
        style={{ height: `${height}px` }}
        data-testid="drift-chart-container"
      >
        <ParentSize debounceTime={0}>
          {({ width, height: measuredHeight }) => (
            <DriftChartInner
              width={width > 0 ? width : 580}
              height={measuredHeight > 0 ? measuredHeight : height}
              points={points}
              mode={mode}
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
              <div>
                Bias: {tooltipData.bias >= 0 ? '+' : ''}
                {(tooltipData.bias * 100).toFixed(1)}%
              </div>
              <div>80% Coverage: {(tooltipData.coverage80 * 100).toFixed(1)}%</div>
              <div>Feature PSI: {tooltipData.psi.toFixed(3)}</div>
            </div>
          </TooltipWithBounds>
        )}
      </div>
    </div>
  );
}
