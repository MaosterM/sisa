import { useMemo } from 'react';
import { AxisBottom, AxisLeft } from '@visx/axis';
import { GridRows } from '@visx/grid';
import { Group } from '@visx/group';
import { ParentSize } from '@visx/responsive';
import { scaleBand, scaleLinear } from '@visx/scale';
import { Bar } from '@visx/shape';
import { defaultStyles, TooltipWithBounds, useTooltip } from '@visx/tooltip';
import { formatKg, formatMyr } from '@/lib/utils';
import type { WasteLogEntry } from '@/types/domain';

export interface EnrichedWasteLogRow extends WasteLogEntry {
  liveMyrLoss: number;
}

export interface WasteBarChartProps {
  logs: EnrichedWasteLogRow[];
  metric?: 'myr' | 'kg';
  height?: number;
}

interface DailyWasteBucket {
  businessDate: string;
  label: string;
  totalMyr: number;
  totalKg: number;
  entries: number;
}

const MARGIN = { top: 20, right: 20, bottom: 38, left: 56 };

function formatDayShort(isoDate: string): string {
  const dt = new Date(`${isoDate}T00:00:00+08:00`);
  if (Number.isNaN(dt.getTime())) return isoDate;
  return new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kuala_Lumpur',
    day: '2-digit',
    month: 'short',
  }).format(dt);
}

function WasteBarChartInner({
  width,
  height,
  buckets,
  metric,
  showTooltip,
  hideTooltip,
}: {
  width: number;
  height: number;
  buckets: DailyWasteBucket[];
  metric: 'myr' | 'kg';
  showTooltip: (args: {
    tooltipData?: DailyWasteBucket;
    tooltipLeft?: number;
    tooltipTop?: number;
  }) => void;
  hideTooltip: () => void;
}) {
  const innerWidth = Math.max(width - MARGIN.left - MARGIN.right, 160);
  const innerHeight = Math.max(height - MARGIN.top - MARGIN.bottom, 120);

  const { xScale, yScale } = useMemo(() => {
    const xSc = scaleBand<string>({
      domain: buckets.map((b) => b.businessDate),
      range: [0, innerWidth],
      padding: 0.34,
    });

    const metricValues = buckets
      .map((b) => (metric === 'myr' ? b.totalMyr : b.totalKg))
      .filter((v) => Number.isFinite(v));
    const maxVal = Math.max(metric === 'myr' ? 10 : 1, ...metricValues);

    const ySc = scaleLinear<number>({
      domain: [0, Math.ceil((Number.isFinite(maxVal) ? maxVal : 10) * 1.18)],
      range: [innerHeight, 0],
      nice: true,
    });

    return { xScale: xSc, yScale: ySc };
  }, [buckets, innerHeight, innerWidth, metric]);

  const barFill = metric === 'myr' ? '#B4361E' : '#475156';

  return (
    <svg
      width={width}
      height={height}
      role="img"
      aria-label={`Daily waste loss chart in ${metric === 'myr' ? 'MYR' : 'kilograms'}`}
      data-testid="waste-bar-chart-svg"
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

        {buckets.map((bucket) => {
          const x = xScale(bucket.businessDate) ?? 0;
          const barWidth = Math.max(xScale.bandwidth(), 12);
          const value = metric === 'myr' ? bucket.totalMyr : bucket.totalKg;
          const y = yScale(value);
          const barHeight = Math.max(0, innerHeight - y);

          return (
            <Bar
              key={bucket.businessDate}
              x={x}
              y={y}
              width={barWidth}
              height={barHeight}
              rx={4}
              fill={barFill}
              onMouseMove={() =>
                showTooltip({
                  tooltipData: bucket,
                  tooltipLeft: x + MARGIN.left + barWidth / 2,
                  tooltipTop: Math.max(12, y + MARGIN.top - 8),
                })
              }
              onMouseLeave={hideTooltip}
            />
          );
        })}

        <AxisBottom
          top={innerHeight}
          scale={xScale}
          tickFormat={(d) => formatDayShort(String(d))}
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
            metric === 'myr' ? `RM ${Number(v).toFixed(0)}` : `${Number(v).toFixed(1)}`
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
      </Group>
    </svg>
  );
}

export function WasteBarChart({
  logs,
  metric = 'myr',
  height = 260,
}: WasteBarChartProps) {
  const {
    tooltipData,
    tooltipLeft,
    tooltipTop,
    tooltipOpen,
    showTooltip,
    hideTooltip,
  } = useTooltip<DailyWasteBucket>();

  const buckets = useMemo(() => {
    const grouped = new Map<string, DailyWasteBucket>();
    for (const row of logs) {
      const safeMyr = Number.isFinite(row.liveMyrLoss) ? row.liveMyrLoss : 0;
      const safeKg = Number.isFinite(row.kg) ? row.kg : 0;
      const existing = grouped.get(row.businessDate);
      if (existing) {
        existing.totalMyr = Number((existing.totalMyr + safeMyr).toFixed(2));
        existing.totalKg = Number((existing.totalKg + safeKg).toFixed(2));
        existing.entries += 1;
      } else {
        grouped.set(row.businessDate, {
          businessDate: row.businessDate,
          label: formatDayShort(row.businessDate),
          totalMyr: Number(safeMyr.toFixed(2)),
          totalKg: Number(safeKg.toFixed(2)),
          entries: 1,
        });
      }
    }
    return Array.from(grouped.values()).sort((a, b) =>
      a.businessDate.localeCompare(b.businessDate),
    );
  }, [logs]);

  if (buckets.length === 0) {
    return (
      <div className="flex h-48 items-center justify-center rounded-xl border border-kopi/15 bg-porcelain p-6 text-sm text-pass">
        No waste entries recorded for the selected filter.
      </div>
    );
  }

  return (
    <div className="w-full rounded-xl border border-kopi/15 bg-porcelain p-4 text-kopi">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="font-display text-base font-bold text-kopi">
            Daily Waste Trend ({metric === 'myr' ? 'MYR Loss' : 'Weight kg'})
          </h3>
          <p className="font-tabular text-xs text-pass">
            Grouped by business date (MYT · UTC+8)
          </p>
        </div>
        <div className="font-tabular flex items-center gap-2 text-xs text-pass">
          <span
            className="inline-block h-3 w-3 rounded-xs"
            style={{ backgroundColor: metric === 'myr' ? '#B4361E' : '#475156' }}
          />
          <span>{metric === 'myr' ? 'Ringgit Loss (RM)' : 'Waste Weight (kg)'}</span>
        </div>
      </div>

      <div
        className="relative w-full select-none"
        style={{ height: `${height}px` }}
        data-testid="waste-bar-chart-container"
      >
        <ParentSize debounceTime={0}>
          {({ width, height: measuredHeight }) => (
            <WasteBarChartInner
              width={width > 0 ? width : 640}
              height={measuredHeight > 0 ? measuredHeight : height}
              buckets={buckets}
              metric={metric}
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
              boxShadow: '0 8px 24px rgba(30, 23, 20, 0.25)',
              zIndex: 30,
              pointerEvents: 'none',
            }}
          >
            <div className="font-tabular font-semibold">{tooltipData.label}</div>
            <div className="font-tabular mt-1 text-xs">
              Loss: {formatMyr(tooltipData.totalMyr)} · {formatKg(tooltipData.totalKg)}
            </div>
            <div className="text-[11px] text-marble/80">
              {tooltipData.entries} logged {tooltipData.entries === 1 ? 'entry' : 'entries'}
            </div>
          </TooltipWithBounds>
        )}
      </div>
    </div>
  );
}
