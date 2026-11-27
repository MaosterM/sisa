import { clsx, type ClassValue } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatMyr(
  amount: number,
  opts?: { signed?: boolean; decimals?: number },
): string {
  const decimals = opts?.decimals ?? 2;
  const absFormatted = Math.abs(amount).toLocaleString('en-MY', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  if (opts?.signed) {
    const sign = amount > 0 ? '+' : amount < 0 ? '-' : '';
    return `${sign}RM ${absFormatted}`;
  }
  const sign = amount < 0 ? '-' : '';
  return `${sign}RM ${absFormatted}`;
}

export function formatSignedPct(ratio: number, decimals = 1): string {
  if (!Number.isFinite(ratio)) return '+0.0%';
  const pct = Number((ratio * 100).toFixed(decimals));
  const safePct = Math.abs(pct) === 0 ? 0 : pct;
  return `${safePct >= 0 ? '+' : ''}${safePct.toFixed(decimals)}%`;
}

export function formatKg(kg: number, decimals = 2): string {
  return `${kg.toFixed(decimals)} kg`;
}

export function formatMytHour(hour: number): string {
  const normalized = ((Math.trunc(hour) % 24) + 24) % 24;
  return `${String(normalized).padStart(2, '0')}:00 MYT`;
}

export function getTodayMytDateString(now: Date = new Date()): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kuala_Lumpur',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(now);
  const year = parts.find((p) => p.type === 'year')?.value ?? '2026';
  const month = parts.find((p) => p.type === 'month')?.value ?? '11';
  const day = parts.find((p) => p.type === 'day')?.value ?? '26';
  return `${year}-${month}-${day}`;
}

export function formatMytDateTime(date: Date | string): string {
  const d = typeof date === 'string' ? new Date(date) : date;
  if (Number.isNaN(d.getTime())) {
    return '— MYT';
  }
  const formatted = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kuala_Lumpur',
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(d);
  return `${formatted} MYT`;
}

export interface NewsvendorMetricsInput {
  sellingPriceMyr: number;
  unitCostMyr: number;
  disposalCostMyr?: number;
  salvageValueMyr?: number;
}

export interface NewsvendorMetricsResult {
  cu: number;
  co: number;
  criticalRatio: number;
  hasNegativeMargin: boolean;
}

export function computeNewsvendorMetrics({
  sellingPriceMyr,
  unitCostMyr,
  disposalCostMyr = 0,
  salvageValueMyr = 0,
}: NewsvendorMetricsInput): NewsvendorMetricsResult {
  const safeDisposal = Number.isFinite(disposalCostMyr) ? disposalCostMyr : 0;
  const safeSalvage = Number.isFinite(salvageValueMyr) ? salvageValueMyr : 0;

  if (
    !Number.isFinite(sellingPriceMyr) ||
    !Number.isFinite(unitCostMyr) ||
    sellingPriceMyr < 0
  ) {
    const safeCo = Number.isFinite(unitCostMyr)
      ? Math.max(0.01, unitCostMyr + safeDisposal - safeSalvage)
      : 0.01;
    const rawCu =
      Number.isFinite(sellingPriceMyr) && Number.isFinite(unitCostMyr)
        ? Math.min(0, sellingPriceMyr - unitCostMyr)
        : 0;
    return {
      cu: Number(rawCu.toFixed(2)),
      co: Number(safeCo.toFixed(2)),
      criticalRatio: 0.5,
      hasNegativeMargin: true,
    };
  }

  const rawCu = sellingPriceMyr - unitCostMyr;
  const rawCo = unitCostMyr + safeDisposal - safeSalvage;
  const safeCo = Math.max(0.01, rawCo);
  const hasNegativeMargin = rawCu <= 0;

  if (hasNegativeMargin) {
    return {
      cu: Number(rawCu.toFixed(2)),
      co: Number(safeCo.toFixed(2)),
      criticalRatio: 0.5,
      hasNegativeMargin: true,
    };
  }

  const unboundedCr = rawCu / (rawCu + safeCo);
  const clampedCr = Math.min(0.99, Math.max(0.01, unboundedCr));

  return {
    cu: Number(rawCu.toFixed(2)),
    co: Number(safeCo.toFixed(2)),
    criticalRatio: Number(clampedCr.toFixed(4)),
    hasNegativeMargin: false,
  };
}

export function interpolateNewsvendorQty(
  p10: number,
  p50: number,
  p90: number,
  criticalRatio: number,
  batchSize = 1,
): number {
  if (
    !Number.isFinite(p10) ||
    !Number.isFinite(p50) ||
    !Number.isFinite(p90) ||
    !Number.isFinite(criticalRatio)
  ) {
    return 0;
  }

  const safeBatchSize = Number.isFinite(batchSize) ? batchSize : 1;
  const cr = Math.min(1, Math.max(0, criticalRatio));
  const q10 = Math.max(0, p10);
  const q50 = Math.max(q10, p50);
  const q90 = Math.max(q50, p90);

  let rawQ: number;
  if (cr <= 0) {
    rawQ = 0;
  } else if (cr < 0.1) {
    rawQ = (cr / 0.1) * q10;
  } else if (cr <= 0.5) {
    rawQ = q10 + ((cr - 0.1) / 0.4) * (q50 - q10);
  } else if (cr <= 0.9) {
    rawQ = q50 + ((cr - 0.5) / 0.4) * (q90 - q50);
  } else {
    rawQ = q90 + ((cr - 0.9) / 0.4) * (q90 - q50);
  }

  if (safeBatchSize <= 1) {
    return Math.max(0, Math.round(rawQ));
  }
  if (rawQ <= 0.5) {
    return 0;
  }
  return Math.max(safeBatchSize, Math.round(rawQ / safeBatchSize) * safeBatchSize);
}
