import { useCallback, useMemo } from 'react';
import { AxisBottom, AxisLeft } from '@visx/axis';
import { curveMonotoneX } from '@visx/curve';
import { localPoint } from '@visx/event';
import { GridRows } from '@visx/grid';
import { Group } from '@visx/group';
import { ParentSize } from '@visx/responsive';
import { scaleLinear, scaleTime } from '@visx/scale';
import { AreaClosed, Line, LinePath } from '@visx/shape';
import { defaultStyles, TooltipWithBounds, useTooltip } from '@visx/tooltip';
import { formatMytHour } from '@/lib/utils';
import type { HourlyForecastPoint } from '@/types/domain';

export interface QuantileFanChartProps {
  data: HourlyForecastPoint[];
  showActual?: boolean;
  showLastWeek?: boolean;
  showNewsvendorQ?: boolean;
  height?: number;
  title?: string;
  subtitle?: string;
  unitLabel?: string;
}

const MARGIN = { top: 24, right: 20, bottom: 38, left: 46 };

function parseTs(tsMyt: string): Date {
  const dt = new Date(tsMyt);
  return Number.isNaN(dt.getTime()) ? new Date('2026-11-26T00:00:00+08:00') : dt;
}

function formatTickMyt(val: Date | { valueOf(): number }, isMultiDay: boolean): string {
  const dt = val instanceof Date ? val : new Date(val.valueOf());
  if (Number.isNaN(dt.getTime())) return '';
  if (isMultiDay) {
    return new Intl.DateTimeFormat('en-GB', {
      timeZone: 'Asia/Kuala_Lumpur',
      day: '2-digit',
      month: 'short',
    }).format(dt);
  }
  return new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kuala_Lumpur',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(dt);
}

interface InnerChartProps {
  width: number;
  height: number;
  data: HourlyForecastPoint[];
  showActual: boolean;
  showLastWeek: boolean;
  showNewsvendorQ: boolean;
  unitLabel: string;
  tooltipData?: HourlyForecastPoint;
  tooltipOpen: boolean;
  showTooltip: (args: {
    tooltipData?: HourlyForecastPoint;
    tooltipLeft?: number;
    tooltipTop?: number;
  }) => void;
  hideTooltip: () => void;
}

function QuantileFanChartInner({
  width,
  height,
  data,
  showActual,
  showLastWeek,
  showNewsvendorQ,
  unitLabel,
  tooltipData,
  tooltipOpen,
  showTooltip,
  hideTooltip,
}: InnerChartProps) {

  const innerWidth = Math.max(width - MARGIN.left - MARGIN.right, 160);
  const innerHeight = Math.max(height - MARGIN.top - MARGIN.bottom, 120);
  const isMultiDay = data.length > 24;

  const { xScale, yScale, peakPoint } = useMemo(() => {
    const THIRTY_MIN_MS = 30 * 60 * 1000;
    const defaultMinMs = new Date('2026-11-26T00:00:00+08:00').getTime();
    const defaultMaxMs = new Date('2026-11-26T23:00:00+08:00').getTime();

    let rawMinMs = Number.POSITIVE_INFINITY;
    let rawMaxMs = Number.NEGATIVE_INFINITY;
    for (const d of data) {
      const ms = parseTs(d.tsMyt).getTime();
      if (ms < rawMinMs) rawMinMs = ms;
      if (ms > rawMaxMs) rawMaxMs = ms;
    }

    const hasDates = Number.isFinite(rawMinMs) && Number.isFinite(rawMaxMs);
    const baseMinMs = hasDates ? rawMinMs : defaultMinMs;
    const baseMaxMs = hasDates ? rawMaxMs : defaultMaxMs;
    const minDate = new Date(baseMinMs === baseMaxMs ? baseMinMs - THIRTY_MIN_MS : baseMinMs);
    const maxDate = new Date(baseMinMs === baseMaxMs ? baseMaxMs + THIRTY_MIN_MS : baseMaxMs);

    const yValues: number[] = [10];
    for (const pt of data) {
      if (Number.isFinite(pt.p90)) yValues.push(pt.p90);
      if (Number.isFinite(pt.recommendedPrepQty)) yValues.push(pt.recommendedPrepQty);
      if (showActual && pt.actual !== null && Number.isFinite(pt.actual)) {
        yValues.push(pt.actual);
      }
      if (
        showLastWeek &&
        pt.lastWeekActual !== null &&
        Number.isFinite(pt.lastWeekActual)
      ) {
        yValues.push(pt.lastWeekActual);
      }
    }
    const rawYMax = Math.max(...yValues);
    const yMax = Math.max(10, Math.ceil((Number.isFinite(rawYMax) ? rawYMax : 10) * 1.14));

    const xSc = scaleTime<number>({
      domain: [minDate, maxDate],
      range: [0, innerWidth],
    });

    const ySc = scaleLinear<number>({
      domain: [0, yMax],
      range: [innerHeight, 0],
      nice: true,
    });

    let best: HourlyForecastPoint | undefined;
    for (const pt of data) {
      if (!Number.isFinite(pt.recommendedPrepQty)) continue;
      if (!best || pt.recommendedPrepQty > best.recommendedPrepQty) {
        best = pt;
      }
    }

    return { xScale: xSc, yScale: ySc, peakPoint: best };
  }, [data, innerWidth, innerHeight, showActual, showLastWeek]);

  const handlePointerMove = useCallback(
    (event: React.PointerEvent<SVGRectElement>) => {
      if (data.length === 0) return;
      const point = localPoint(event);
      if (!point) return;

      const xRel = Math.max(0, Math.min(innerWidth, point.x - MARGIN.left));
      const targetTime = xScale.invert(xRel).getTime();

      let nearest = data[0];
      let minDist = Math.abs(parseTs(nearest.tsMyt).getTime() - targetTime);
      for (let i = 1; i < data.length; i++) {
        const dist = Math.abs(parseTs(data[i].tsMyt).getTime() - targetTime);
        if (dist < minDist) {
          minDist = dist;
          nearest = data[i];
        }
      }

      const xPos = (xScale(parseTs(nearest.tsMyt)) ?? 0) + MARGIN.left;
      const yPos = (yScale(nearest.p50) ?? 0) + MARGIN.top;

      showTooltip({
        tooltipData: nearest,
        tooltipLeft: xPos,
        tooltipTop: yPos,
      });
    },
    [data, innerWidth, xScale, yScale, showTooltip],
  );

  const diamondPoints = (cx: number, cy: number, r = 5.5) =>
    `${cx},${cy - r} ${cx + r},${cy} ${cx},${cy + r} ${cx - r},${cy}`;

  const qStarPoints = useMemo(() => {
    if (!showNewsvendorQ) return [];
    if (isMultiDay) {
      return peakPoint && Number.isFinite(peakPoint.recommendedPrepQty) ? [peakPoint] : [];
    }
    return data.filter(
      (d) => Number.isFinite(d.recommendedPrepQty) && d.recommendedPrepQty > 0,
    );
  }, [data, isMultiDay, peakPoint, showNewsvendorQ]);

  const activeTooltipX = tooltipData
    ? (xScale(parseTs(tooltipData.tsMyt)) ?? 0)
    : 0;

  return (
    <svg
      data-testid="quantile-fan-chart-svg"
      width="100%"
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label="Hourly demand forecast P10 to P90 quantile fan chart"
      className="block overflow-visible"
    >
      <Group left={MARGIN.left} top={MARGIN.top}>
        <GridRows
          scale={yScale}
          width={innerWidth}
          stroke="#475156"
          strokeOpacity={0.14}
          strokeDasharray="2,3"
          numTicks={5}
        />

        {/* P10 - P90 Uncertainty Fan Band */}
        <AreaClosed<HourlyForecastPoint>
          data={data}
          defined={(d) => Number.isFinite(d.p10) && Number.isFinite(d.p90)}
          x={(d) => xScale(parseTs(d.tsMyt)) ?? 0}
          y0={(d) => yScale(Number.isFinite(d.p10) ? d.p10 : 0) ?? innerHeight}
          y1={(d) => yScale(Number.isFinite(d.p90) ? d.p90 : 0) ?? innerHeight}
          yScale={yScale}
          curve={curveMonotoneX}
          fill="rgba(25, 90, 60, 0.15)"
          stroke="none"
        />

        {/* P90 & P10 crisp hairline envelopes */}
        <LinePath<HourlyForecastPoint>
          data={data}
          defined={(d) => Number.isFinite(d.p90)}
          x={(d) => xScale(parseTs(d.tsMyt)) ?? 0}
          y={(d) => yScale(Number.isFinite(d.p90) ? d.p90 : 0) ?? innerHeight}
          curve={curveMonotoneX}
          stroke="#195A3C"
          strokeOpacity={0.35}
          strokeWidth={1}
        />
        <LinePath<HourlyForecastPoint>
          data={data}
          defined={(d) => Number.isFinite(d.p10)}
          x={(d) => xScale(parseTs(d.tsMyt)) ?? 0}
          y={(d) => yScale(Number.isFinite(d.p10) ? d.p10 : 0) ?? innerHeight}
          curve={curveMonotoneX}
          stroke="#195A3C"
          strokeOpacity={0.35}
          strokeWidth={1}
        />

        {/* Last Week Actual (dashed Stainless Pass) */}
        {showLastWeek && (
          <LinePath<HourlyForecastPoint>
            data={data}
            defined={(d) => d.lastWeekActual !== null && Number.isFinite(d.lastWeekActual)}
            x={(d) => xScale(parseTs(d.tsMyt)) ?? 0}
            y={(d) =>
              yScale(
                d.lastWeekActual !== null && Number.isFinite(d.lastWeekActual)
                  ? d.lastWeekActual
                  : 0,
              ) ?? innerHeight
            }
            curve={curveMonotoneX}
            stroke="#475156"
            strokeWidth={1.75}
            strokeDasharray="5,4"
          />
        )}

        {/* P50 Median Forecast (solid Pandan Leaf) */}
        <LinePath<HourlyForecastPoint>
          data={data}
          defined={(d) => Number.isFinite(d.p50)}
          x={(d) => xScale(parseTs(d.tsMyt)) ?? 0}
          y={(d) => yScale(Number.isFinite(d.p50) ? d.p50 : 0) ?? innerHeight}
          curve={curveMonotoneX}
          stroke="#195A3C"
          strokeWidth={2.5}
        />

        {/* Observed Actuals (solid Kopi Kaw, with Sambal dots when actual > p90) */}
        {showActual && (
          <>
            <LinePath<HourlyForecastPoint>
              data={data}
              defined={(d) => d.actual !== null && Number.isFinite(d.actual)}
              x={(d) => xScale(parseTs(d.tsMyt)) ?? 0}
              y={(d) =>
                yScale(d.actual !== null && Number.isFinite(d.actual) ? d.actual : 0) ??
                innerHeight
              }
              curve={curveMonotoneX}
              stroke="#1E1714"
              strokeWidth={2}
              strokeDasharray="3,2"
            />
            {data
              .filter(
                (d) => d.actual !== null && Number.isFinite(d.actual) && d.actual > 0,
              )
              .map((d) => {
                const cx = xScale(parseTs(d.tsMyt)) ?? 0;
                const cy = yScale(d.actual ?? 0) ?? innerHeight;
                const isHigh = Number.isFinite(d.p90) && (d.actual ?? 0) > d.p90;
                return (
                  <circle
                    key={`act-${d.tsMyt}`}
                    cx={cx}
                    cy={cy}
                    r={isHigh ? 3.5 : 2.5}
                    fill={isHigh ? '#B4361E' : '#1E1714'}
                    stroke="#FFFFFF"
                    strokeWidth={1}
                  />
                );
              })}
          </>
        )}

        {/* Newsvendor Q* Markers */}
        {showNewsvendorQ &&
          qStarPoints.map((d) => {
            const cx = xScale(parseTs(d.tsMyt)) ?? 0;
            const cy = yScale(d.recommendedPrepQty) ?? innerHeight;
            const isPeak = peakPoint && d.tsMyt === peakPoint.tsMyt;
            return (
              <g key={`qstar-${d.tsMyt}`}>
                {isPeak && (
                  <Line
                    from={{ x: cx, y: cy }}
                    to={{ x: cx, y: innerHeight }}
                    stroke="#475156"
                    strokeOpacity={0.45}
                    strokeDasharray="2,2"
                    strokeWidth={1}
                  />
                )}
                <polygon
                  points={diamondPoints(cx, cy, isPeak ? 6.5 : 4)}
                  fill="#E8A838"
                  stroke="#1E1714"
                  strokeWidth={1.5}
                />
                {isPeak && (
                  <g transform={`translate(${Math.min(cx + 8, innerWidth - 110)}, ${Math.max(cy - 18, 4)})`}>
                    <rect
                      x={0}
                      y={0}
                      width={106}
                      height={22}
                      rx={5}
                      fill="#E8A838"
                      stroke="#1E1714"
                      strokeWidth={1.2}
                    />
                    <text
                      x={53}
                      y={15}
                      textAnchor="middle"
                      fill="#1E1714"
                      fontSize={11}
                      fontWeight={700}
                      data-chart-tick="true"
                    >
                      {`Q* = ${d.recommendedPrepQty} ${unitLabel}`}
                    </text>
                  </g>
                )}
              </g>
            );
          })}

        {/* Axes */}
        <Group data-chart-tick="true">
          <AxisLeft
            scale={yScale}
            numTicks={5}
            stroke="#475156"
            tickStroke="#475156"
            tickLabelProps={() => ({
              fill: '#475156',
              fontSize: 11,
              fontFamily: 'var(--font-mono)',
              textAnchor: 'end',
              dy: '0.33em',
            })}
          />
          <AxisBottom
            top={innerHeight}
            scale={xScale}
            numTicks={isMultiDay ? 7 : 6}
            tickFormat={(val) => formatTickMyt(val, isMultiDay)}
            stroke="#475156"
            tickStroke="#475156"
            tickLabelProps={() => ({
              fill: '#475156',
              fontSize: 11,
              fontFamily: 'var(--font-mono)',
              textAnchor: 'middle',
            })}
          />
        </Group>

        {/* Active crosshair */}
        {tooltipOpen && tooltipData && (
          <Line
            from={{ x: activeTooltipX, y: 0 }}
            to={{ x: activeTooltipX, y: innerHeight }}
            stroke="#1E1714"
            strokeWidth={1}
            strokeDasharray="3,3"
            pointerEvents="none"
          />
        )}

        {/* Pointer capture layer */}
        <rect
          x={0}
          y={0}
          width={innerWidth}
          height={innerHeight}
          fill="transparent"
          onPointerMove={handlePointerMove}
          onPointerLeave={hideTooltip}
        />
      </Group>
    </svg>
  );
}

export function QuantileFanChart({
  data,
  showActual = true,
  showLastWeek = false,
  showNewsvendorQ = true,
  height = 310,
  title,
  subtitle,
  unitLabel = 'pcs',
}: QuantileFanChartProps) {
  const {
    tooltipData,
    tooltipLeft,
    tooltipTop,
    tooltipOpen,
    showTooltip,
    hideTooltip,
  } = useTooltip<HourlyForecastPoint>();

  if (!data || data.length === 0) {
    return (
      <div className="flex h-64 items-center justify-center rounded-xl border border-kopi/20 bg-porcelain p-6 text-sm text-pass">
        No hourly forecast points available for this selection.
      </div>
    );
  }

  return (
    <div
      data-slot="quantile-fan-chart"
      className="rounded-xl border border-kopi/20 bg-porcelain p-4 text-kopi shadow-sm sm:p-5"
    >
      {(title || subtitle) && (
        <div className="mb-3 flex flex-wrap items-start justify-between gap-2 border-b border-kopi/10 pb-3">
          <div>
            {subtitle && (
              <p className="font-tabular text-xs font-semibold uppercase tracking-wider text-pass">
                {subtitle}
              </p>
            )}
            {title && (
              <h3 className="font-display text-lg font-bold text-kopi sm:text-xl">
                {title}
              </h3>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-3 text-xs text-pass">
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block h-3 w-3 rounded-xs border border-pandan/40 bg-pandan/15" />
              P10–P90 Band
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block h-0.5 w-4 bg-pandan" />
              P50 Median
            </span>
            {showActual && (
              <>
                <span className="inline-flex items-center gap-1.5">
                  <span className="inline-block h-0.5 w-4 border-t-2 border-dashed border-kopi" />
                  Actual Sold
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="inline-block h-2 w-2 rounded-full bg-sambal" />
                  Actual &gt; P90
                </span>
              </>
            )}
            {showLastWeek && (
              <span className="inline-flex items-center gap-1.5">
                <span className="inline-block h-0.5 w-4 border-t-2 border-dashed border-pass" />
                Last Week
              </span>
            )}
            {showNewsvendorQ && (
              <span className="inline-flex items-center gap-1.5 font-semibold text-kopi">
                <span className="inline-block h-2.5 w-2.5 rotate-45 border border-kopi bg-amber" />
                Q* Prep Target
              </span>
            )}
          </div>
        </div>
      )}

      <div
        className="relative w-full select-none"
        style={{ height: `${height}px` }}
        data-testid="quantile-fan-chart-container"
      >
        <ParentSize debounceTime={50}>
          {({ width, height: measuredHeight }) => {
            const safeWidth = width > 0 ? width : 640;
            const safeHeight = measuredHeight > 0 ? measuredHeight : height;
            return (
              <QuantileFanChartInner
                width={safeWidth}
                height={safeHeight}
                data={data}
                showActual={showActual}
                showLastWeek={showLastWeek}
                showNewsvendorQ={showNewsvendorQ}
                unitLabel={unitLabel}
                tooltipData={tooltipData}
                tooltipOpen={tooltipOpen}
                showTooltip={showTooltip}
                hideTooltip={hideTooltip}
              />
            );
          }}
        </ParentSize>

        {tooltipOpen && tooltipData && (
          <TooltipWithBounds
            key={tooltipData.tsMyt}
            top={tooltipTop}
            left={tooltipLeft}
            style={{
              ...defaultStyles,
              backgroundColor: '#1E1714',
              color: '#F6F2E9',
              border: '1px solid #475156',
              borderRadius: '8px',
              padding: '10px 12px',
              fontSize: '12px',
              boxShadow: '0 8px 20px rgba(30, 23, 20, 0.25)',
              zIndex: 30,
              pointerEvents: 'none',
            }}
          >
            <div className="font-tabular font-semibold text-amber">
              {formatMytHour(tooltipData.hour)}
            </div>
            <div className="mt-1 grid grid-cols-2 gap-x-4 gap-y-0.5 font-tabular text-xs">
              <span className="text-marble/80">P10–P90:</span>
              <span className="text-right font-semibold">
                {tooltipData.p10}–{tooltipData.p90} {unitLabel}
              </span>
              <span className="text-marble/80">P50 Median:</span>
              <span className="text-right font-semibold">
                {tooltipData.p50} {unitLabel}
              </span>
              <span className="text-marble/80">Newsvendor Q*:</span>
              <span className="text-right font-bold text-amber">
                {tooltipData.recommendedPrepQty} {unitLabel}
              </span>
              {showActual && tooltipData.actual !== null && (
                <>
                  <span className="text-marble/80">Actual Sold:</span>
                  <span className="text-right font-semibold">
                    {tooltipData.actual} {unitLabel}
                    {tooltipData.actual > tooltipData.p90 && (
                      <span className="ml-1.5 inline-block rounded bg-sambal px-1.5 py-0.5 text-[10px] font-bold text-marble">
                        &gt; P90
                      </span>
                    )}
                  </span>
                </>
              )}
              {showLastWeek && tooltipData.lastWeekActual !== null && (
                <>
                  <span className="text-marble/80">Last Week:</span>
                  <span className="text-right font-semibold">
                    {tooltipData.lastWeekActual} {unitLabel}
                  </span>
                </>
              )}
            </div>
            {tooltipData.drivers && tooltipData.drivers.length > 0 && (
              <div className="mt-1.5 border-t border-pass/40 pt-1 text-[11px] text-marble/85">
                Drivers: {tooltipData.drivers.join(' · ')}
              </div>
            )}
          </TooltipWithBounds>
        )}
      </div>
    </div>
  );
}
