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
import { cn, formatKg, formatMyr, formatMytDateTime } from '@/lib/utils';
import type { WasteLogEntry, WasteReason } from '@/types/domain';

function observeWasteGridRect(
  instance: Virtualizer<HTMLDivElement, Element>,
  cb: (rect: { width: number; height: number }) => void,
) {
  const el = instance.scrollElement;
  if (!el) return;
  let lastW = -1;
  let lastH = -1;
  const notify = () => {
    const width = el.clientWidth > 0 ? el.clientWidth : 920;
    const height = el.clientHeight > 0 ? el.clientHeight : 340;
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

export interface WasteGridRow extends WasteLogEntry {
  outletName: string;
  resolvedItemName: string;
  liveMyrLoss: number;
}

export interface WasteGridProps {
  data: WasteGridRow[];
}

export const WASTE_REASON_LABELS: Record<WasteReason, string> = {
  end_of_day_unsold: 'End-of-day unsold',
  burnt_spoiled: 'Burnt / spoiled',
  over_prepped: 'Over-prepped',
  quality_reject: 'Quality reject',
  other: 'Other',
};

const columnHelper = createColumnHelper<WasteGridRow>();

export function WasteGrid({ data }: WasteGridProps) {
  const [sorting, setSorting] = useState<SortingState>([]);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const columns = useMemo(
    () => [
      columnHelper.accessor('resolvedItemName', {
        id: 'itemName',
        header: 'Menu Item',
        size: 200,
        cell: (info) => (
          <span className="font-semibold text-kopi">{info.getValue()}</span>
        ),
      }),
      columnHelper.accessor('loggedAt', {
        id: 'loggedAt',
        header: 'Logged (MYT)',
        size: 185,
        cell: (info) => (
          <span className="font-tabular whitespace-nowrap text-xs text-pass">
            {formatMytDateTime(info.getValue())}
          </span>
        ),
      }),
      columnHelper.accessor('outletName', {
        id: 'outletName',
        header: 'Outlet',
        size: 170,
        cell: (info) => <span className="text-kopi">{info.getValue()}</span>,
      }),
      columnHelper.accessor('qtyUnits', {
        id: 'qtyUnits',
        header: 'Qty Units',
        size: 100,
        cell: (info) => (
          <span className="font-tabular text-kopi">{info.getValue()}</span>
        ),
      }),
      columnHelper.accessor('kg', {
        id: 'kg',
        header: 'Weight (kg)',
        size: 110,
        cell: (info) => (
          <span className="font-tabular text-pass">{formatKg(info.getValue())}</span>
        ),
      }),
      columnHelper.accessor('liveMyrLoss', {
        id: 'liveMyrLoss',
        header: 'Loss (MYR)',
        size: 120,
        cell: (info) => (
          <span className="font-tabular font-bold text-sambal">
            {formatMyr(info.getValue())}
          </span>
        ),
      }),
      columnHelper.accessor('reason', {
        id: 'reason',
        header: 'Reason',
        size: 170,
        cell: (info) => (
          <Badge variant="outline">
            {WASTE_REASON_LABELS[info.getValue()] ?? info.getValue()}
          </Badge>
        ),
      }),
    ],
    [],
  );

  const table = useReactTable({
    data,
    columns,
    state: {
      sorting,
      columnPinning: { left: ['itemName'] },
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
    estimateSize: () => 48,
    overscan: 6,
    useFlushSync: false,
    initialRect: { width: 920, height: 340 },
    observeElementRect: observeWasteGridRect,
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
          {rows.length} waste log entries (Menu Item column pinned left)
        </span>
        <span>Click column headers to sort</span>
      </div>

      <div
        ref={scrollRef}
        data-testid="waste-grid-scroll"
        className="max-h-[380px] w-full overflow-auto rounded-xl border border-kopi/20 bg-porcelain"
      >
        <table className="w-full min-w-[920px] border-collapse text-left text-sm text-kopi">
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
                      <button
                        type="button"
                        onClick={header.column.getToggleSortingHandler()}
                        className="inline-flex min-h-12 min-w-12 cursor-pointer items-center gap-1.5 font-semibold text-kopi hover:text-pandan"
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
                  No waste log entries match the current outlet filter.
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
                      className="group h-12 border-b border-kopi/10 hover:bg-marble"
                    >
                      {row.getVisibleCells().map((cell) => {
                        const isPinnedLeft = cell.column.getIsPinned() === 'left';
                        const isNumeric =
                          cell.column.id === 'qtyUnits' ||
                          cell.column.id === 'kg' ||
                          cell.column.id === 'liveMyrLoss';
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
                                'sticky left-0 z-10 border-r border-kopi/20 bg-porcelain font-semibold group-hover:bg-marble',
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
