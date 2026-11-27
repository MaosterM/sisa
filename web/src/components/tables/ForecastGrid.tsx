import { useMemo, useRef, useState } from 'react';
import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  type SortingState,
  useReactTable,
} from '@tanstack/react-table';
import { useVirtualizer, type Virtualizer } from '@tanstack/react-virtual';
import { ArrowDown, ArrowUp, ArrowUpDown } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { cn, formatMytHour } from '@/lib/utils';
import type { HourlyForecastPoint } from '@/types/domain';

function observeForecastGridRect(
  instance: Virtualizer<HTMLDivElement, Element>,
  cb: (rect: { width: number; height: number }) => void,
) {
  const el = instance.scrollElement;
  if (!el) return;
  let lastW = -1;
  let lastH = -1;
  const notify = () => {
    const width = el.clientWidth > 0 ? el.clientWidth : 960;
    const height = el.clientHeight > 0 ? el.clientHeight : 400;
    if (width !== lastW || height !== lastH) {
      lastW = width;
      lastH = height;
      cb({ width, height });
    }
  };
  notify();
  if (typeof ResizeObserver === 'undefined') return;
  const ro = new ResizeObserver(notify);
  ro.observe(el);
  return () => ro.disconnect();
}

export interface ForecastGridProps {
  data: HourlyForecastPoint[];
  unitLabel?: string;
}

const columnHelper = createColumnHelper<HourlyForecastPoint>();

function formatDateHourMyt(tsMyt: string, hour: number): string {
  const dt = new Date(tsMyt);
  if (Number.isNaN(dt.getTime())) {
    return formatMytHour(hour);
  }
  const dayStr = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kuala_Lumpur',
    day: '2-digit',
    month: 'short',
  }).format(dt);
  return `${dayStr} · ${formatMytHour(hour)}`;
}

export function ForecastGrid({ data, unitLabel = 'pcs' }: ForecastGridProps) {
  const [sorting, setSorting] = useState<SortingState>([]);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const columns = useMemo(
    () => [
      columnHelper.accessor('tsMyt', {
        id: 'dateHour',
        header: 'Date / Hour (MYT)',
        size: 190,
        cell: (info) => (
          <span className="font-tabular whitespace-nowrap text-kopi">
            {formatDateHourMyt(info.getValue(), info.row.original.hour)}
          </span>
        ),
      }),
      columnHelper.accessor('p10', {
        id: 'p10',
        header: 'P10',
        size: 90,
        cell: (info) => (
          <span className="font-tabular text-pass">{info.getValue()}</span>
        ),
      }),
      columnHelper.accessor('p50', {
        id: 'p50',
        header: 'P50',
        size: 90,
        cell: (info) => (
          <span className="font-tabular font-semibold text-kopi">{info.getValue()}</span>
        ),
      }),
      columnHelper.accessor('p90', {
        id: 'p90',
        header: 'P90',
        size: 90,
        cell: (info) => (
          <span className="font-tabular text-pass">{info.getValue()}</span>
        ),
      }),
      columnHelper.accessor('recommendedPrepQty', {
        id: 'recommendedPrepQty',
        header: `Prep Q* (${unitLabel})`,
        size: 130,
        cell: (info) => (
          <span className="font-tabular font-bold text-pandan">
            {info.getValue()} {unitLabel}
          </span>
        ),
      }),
      columnHelper.accessor((row) => row.actual ?? -1, {
        id: 'actual',
        header: 'Actual',
        size: 110,
        cell: (info) => {
          const raw = info.row.original.actual;
          if (raw === null) {
            return <span className="font-tabular text-pass">—</span>;
          }
          const exceedsP90 = raw > info.row.original.p90;
          return exceedsP90 ? (
            <Badge variant="destructive" className="font-tabular">
              {raw} (&gt;P90)
            </Badge>
          ) : (
            <span className="font-tabular font-medium text-kopi">{raw}</span>
          );
        },
      }),
      columnHelper.accessor((row) => row.lastWeekActual ?? -1, {
        id: 'lastWeekActual',
        header: 'Last Wk',
        size: 100,
        cell: (info) => {
          const raw = info.row.original.lastWeekActual;
          return (
            <span className="font-tabular text-pass">
              {raw === null ? '—' : raw}
            </span>
          );
        },
      }),
      columnHelper.accessor((row) => (row.drivers ?? []).join(', '), {
        id: 'drivers',
        header: 'MYT Drivers',
        size: 200,
        enableSorting: false,
        cell: (info) => {
          const drivers = info.row.original.drivers ?? [];
          if (drivers.length === 0) {
            return <span className="text-xs text-pass">Off-peak / Closed</span>;
          }
          return (
            <span className="text-xs text-pass">{drivers.join(' · ')}</span>
          );
        },
      }),
    ],
    [unitLabel],
  );

  const table = useReactTable({
    data,
    columns,
    state: {
      sorting,
      columnPinning: { left: ['dateHour'] },
    },
    enableColumnPinning: true,
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });

  const rows = table.getRowModel().rows;

  const rowVirtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 44,
    overscan: 8,
    useFlushSync: false,
    initialRect: { width: 960, height: 400 },
    observeElementRect: observeForecastGridRect,
  });

  const virtualRows = rowVirtualizer.getVirtualItems();
  const totalHeight = rowVirtualizer.getTotalSize();
  const paddingTop = virtualRows.length > 0 ? virtualRows[0].start : 0;
  const paddingBottom =
    virtualRows.length > 0
      ? Math.max(0, totalHeight - virtualRows[virtualRows.length - 1].end)
      : 0;

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-pass">
        <span className="font-tabular">
          Showing {rows.length} virtualised hourly rows (Date/Hour column pinned left)
        </span>
        <span>Click numeric column headers to sort</span>
      </div>

      <div
        ref={scrollRef}
        data-testid="forecast-grid-scroll"
        className="max-h-[420px] w-full overflow-auto rounded-xl border border-kopi/20 bg-porcelain"
      >
        <table className="w-full min-w-[960px] border-collapse text-left text-sm text-kopi">
          <thead>
            {table.getHeaderGroups().map((headerGroup) => (
              <tr key={headerGroup.id} className="border-b border-kopi/20">
                {headerGroup.headers.map((header) => {
                  const isPinnedLeft = header.column.getIsPinned() === 'left';
                  const canSort = header.column.getCanSort();
                  const sorted = header.column.getIsSorted();
                  const ariaSort = canSort
                    ? sorted === 'asc'
                      ? 'ascending'
                      : sorted === 'desc'
                        ? 'descending'
                        : 'none'
                    : undefined;
                  return (
                    <th
                      key={header.id}
                      aria-sort={ariaSort}
                      style={{
                        width: header.getSize(),
                        left: isPinnedLeft ? header.column.getStart('left') : undefined,
                      }}
                      className={cn(
                        'h-12 px-3 py-1 text-xs font-semibold uppercase tracking-wide text-pass select-none',
                        isPinnedLeft
                          ? 'sticky top-0 left-0 z-30 border-r border-kopi/20 bg-marble'
                          : 'sticky top-0 z-20 bg-marble',
                      )}
                    >
                      {canSort ? (
                        <button
                          type="button"
                          onClick={header.column.getToggleSortingHandler()}
                          className="inline-flex min-h-11 min-w-11 cursor-pointer items-center gap-1.5 font-semibold text-kopi hover:text-pandan"
                        >
                          <span>
                            {flexRender(
                              header.column.columnDef.header,
                              header.getContext(),
                            )}
                          </span>
                          {sorted === 'asc' ? (
                            <ArrowUp className="h-3.5 w-3.5 text-pandan" aria-hidden="true" />
                          ) : sorted === 'desc' ? (
                            <ArrowDown className="h-3.5 w-3.5 text-pandan" aria-hidden="true" />
                          ) : (
                            <ArrowUpDown className="h-3.5 w-3.5 text-pass" aria-hidden="true" />
                          )}
                        </button>
                      ) : (
                        flexRender(header.column.columnDef.header, header.getContext())
                      )}
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>

          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td
                  colSpan={columns.length}
                  className="px-4 py-8 text-center text-sm text-pass"
                >
                  No hourly forecast rows available for this selection.
                </td>
              </tr>
            ) : (
              <>
                {paddingTop > 0 && (
                  <tr aria-hidden="true">
                    <td colSpan={columns.length} style={{ height: `${paddingTop}px`, padding: 0 }} />
                  </tr>
                )}

                {virtualRows.map((virtualRow) => {
                  const row = rows[virtualRow.index];
                  return (
                    <tr
                      key={row.id}
                      data-index={virtualRow.index}
                      className="group h-11 border-b border-kopi/10 hover:bg-marble"
                    >
                      {row.getVisibleCells().map((cell) => {
                        const isPinnedLeft = cell.column.getIsPinned() === 'left';
                        const isNumeric =
                          cell.column.id !== 'dateHour' && cell.column.id !== 'drivers';
                        return (
                          <td
                            key={cell.id}
                            data-numeric={isNumeric ? 'true' : undefined}
                            style={{
                              left: isPinnedLeft ? cell.column.getStart('left') : undefined,
                            }}
                            className={cn(
                              'px-3 py-2 align-middle',
                              isPinnedLeft &&
                                'sticky left-0 z-10 border-r border-kopi/20 bg-porcelain font-tabular font-semibold group-hover:bg-marble',
                            )}
                          >
                            {flexRender(cell.column.columnDef.cell, cell.getContext())}
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}

                {paddingBottom > 0 && (
                  <tr aria-hidden="true">
                    <td colSpan={columns.length} style={{ height: `${paddingBottom}px`, padding: 0 }} />
                  </tr>
                )}
              </>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
