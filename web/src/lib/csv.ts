import type {
  CanonicalCsvField,
  DataQualityReport,
  MenuItem,
  PosProvider,
} from '@/types/domain';

export const REQUIRED_CSV_FIELDS: CanonicalCsvField[] = [
  'timestamp',
  'outlet',
  'sku',
  'units_sold',
  'price',
];

export const CSV_FIELD_LABELS: Record<CanonicalCsvField, { label: string; hint: string }> = {
  timestamp: {
    label: 'Timestamp / Sale Date (MYT)',
    hint: 'ISO-8601 or DD/MM/YYYY in Asia/Kuala_Lumpur (UTC+8)',
  },
  outlet: {
    label: 'Outlet Code / Branch',
    hint: 'e.g. BGS-01, GTN-02, SS2-05',
  },
  sku: {
    label: 'Item SKU / Name',
    hint: 'e.g. PST-KRP-01 or Karipap Ayam',
  },
  units_sold: {
    label: 'Quantity Sold',
    hint: 'Non-negative units sold',
  },
  price: {
    label: 'Unit Price (MYR)',
    hint: 'Selling price in RM (e.g. 3.50)',
  },
};

export interface ParsedCsvData {
  headers: string[];
  rows: string[][];
}

/**
 * Preserves positional column indices for blank headers (e.g. "Column 2") and
 * disambiguates duplicate raw CSV header names (e.g. "price", "price (2)").
 */
export function normalizeCsvHeaders(rawHeaders: string[]): string[] {
  const trimmed = rawHeaders.map((h) => h.trim());
  if (trimmed.length === 0 || trimmed.every((h) => h.length === 0)) {
    return [];
  }

  const used = new Set<string>();
  return trimmed.map((cell, idx) => {
    const base = cell.length > 0 ? cell : `Column ${idx + 1}`;
    if (!used.has(base)) {
      used.add(base);
      return base;
    }

    let suffix = 2;
    let candidate = `${base} (${suffix})`;
    while (used.has(candidate)) {
      suffix++;
      candidate = `${base} (${suffix})`;
    }
    used.add(candidate);
    return candidate;
  });
}

/**
 * Zero-dependency RFC-4180 CSV parser handling BOM, CRLF/LF/CR, quoted fields,
 * embedded commas, and escaped double quotes ("").
 */
export function parseCsvText(rawText: string): ParsedCsvData {
  const cleaned = rawText.replace(/^\uFEFF/, '');
  if (!cleaned.trim()) {
    return { headers: [], rows: [] };
  }

  const records: string[][] = [];
  let currentRow: string[] = [];
  let currentField = '';
  let inQuotes = false;

  for (let i = 0; i < cleaned.length; i++) {
    const ch = cleaned[i];
    const next = cleaned[i + 1];

    if (inQuotes) {
      if (ch === '"' && next === '"') {
        currentField += '"';
        i++;
      } else if (ch === '"') {
        inQuotes = false;
      } else {
        currentField += ch;
      }
      continue;
    }

    if (ch === '"' && currentField.trim() === '') {
      currentField = '';
      inQuotes = true;
    } else if (ch === ',') {
      currentRow.push(currentField.trim());
      currentField = '';
    } else if (ch === '\r' || ch === '\n') {
      if (ch === '\r' && next === '\n') {
        i++;
      }
      currentRow.push(currentField.trim());
      if (currentRow.some((cell) => cell !== '')) {
        records.push(currentRow);
      }
      currentRow = [];
      currentField = '';
    } else {
      currentField += ch;
    }
  }

  currentRow.push(currentField.trim());
  if (currentRow.some((cell) => cell !== '')) {
    records.push(currentRow);
  }

  if (records.length === 0) {
    return { headers: [], rows: [] };
  }

  const headers = normalizeCsvHeaders(records[0]);
  if (headers.length === 0) {
    return { headers: [], rows: [] };
  }

  const rows = records.slice(1).map((row) => {
    const normalized = new Array<string>(headers.length).fill('');
    for (let c = 0; c < headers.length; c++) {
      normalized[c] = (row[c] ?? '').trim();
    }
    return normalized;
  });

  return { headers, rows };
}

const FIELD_SYNONYMS: Record<CanonicalCsvField, string[]> = {
  timestamp: [
    'timestamp',
    'receipt_time_myt',
    'sold_at',
    'sale_date',
    'business_date',
    'date_myt',
    'datetime',
    'date',
    'time',
    'created_at',
  ],
  outlet: ['outlet', 'outlet_code', 'outlet_id', 'branch', 'branch_code', 'store', 'store_code'],
  sku: ['sku', 'item_sku', 'sku_code', 'item', 'item_name', 'product', 'product_name', 'menu_item'],
  units_sold: ['units_sold', 'qty', 'qty_sold', 'quantity', 'units', 'count', 'sold_qty'],
  price: ['price', 'price_myr', 'unit_price_myr', 'unit_price', 'selling_price', 'price_rm', 'rm'],
};

function normalizeHeaderName(header: string): string {
  return header
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_');
}

export function suggestColumnMapping(headers: string[]): Record<CanonicalCsvField, string> {
  const mapping: Record<CanonicalCsvField, string> = {
    timestamp: '',
    outlet: '',
    sku: '',
    units_sold: '',
    price: '',
  };

  const usedHeaders = new Set<string>();
  const normalizedHeaders = headers.map((h) => ({
    raw: h,
    norm: normalizeHeaderName(h),
  }));

  // Pass 1: exact synonym match in priority order
  for (const field of REQUIRED_CSV_FIELDS) {
    const synonyms = FIELD_SYNONYMS[field];
    for (const syn of synonyms) {
      const match = normalizedHeaders.find(
        (h) => !usedHeaders.has(h.raw) && h.norm === syn,
      );
      if (match) {
        mapping[field] = match.raw;
        usedHeaders.add(match.raw);
        break;
      }
    }
  }

  // Pass 2: substring match for unmapped fields
  for (const field of REQUIRED_CSV_FIELDS) {
    if (mapping[field]) continue;
    const synonyms = FIELD_SYNONYMS[field];
    const match = normalizedHeaders.find(
      (h) =>
        !usedHeaders.has(h.raw) &&
        synonyms.some((syn) => h.norm.includes(syn) || syn.includes(h.norm)),
    );
    if (match) {
      mapping[field] = match.raw;
      usedHeaders.add(match.raw);
    }
  }

  return mapping;
}

export interface ParsedMytDate {
  ms: number;
  dateStr: string;
  hasExplicitTz: boolean;
}

export function parseMytDate(rawValue: string): ParsedMytDate | null {
  const raw = rawValue.trim();
  if (!raw) return null;

  const hasExplicitTz = /(Z|[+-]\d{2}:?\d{2})$/i.test(raw);

  // ISO-8601: YYYY-MM-DD or YYYY-MM-DD[T ]HH:mm[:ss[.sss]][tz]
  const isoMatch = raw.match(
    /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(Z|z|[+-]\d{2}:?\d{2})?)?$/,
  );
  if (isoMatch) {
    const year = Number(isoMatch[1]);
    const month = Number(isoMatch[2]);
    const day = Number(isoMatch[3]);
    const hour = isoMatch[4] ? Number(isoMatch[4]) : 0;
    const minute = isoMatch[5] ? Number(isoMatch[5]) : 0;
    const second = isoMatch[6] ? Number(isoMatch[6]) : 0;
    const fracMs = isoMatch[7] ? `.${isoMatch[7].slice(0, 3).padEnd(3, '0')}` : '';

    if (!isValidCalendarDate(year, month, day, hour, minute, second)) {
      return null;
    }

    const tzPart = isoMatch[8] ?? '+08:00';
    const normalizedTz =
      tzPart === 'Z' || tzPart === 'z'
        ? 'Z'
        : tzPart.includes(':')
          ? tzPart
          : `${tzPart.slice(0, 3)}:${tzPart.slice(3)}`;

    const isoString = `${isoMatch[1]}-${isoMatch[2]}-${isoMatch[3]}T${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}:${String(second).padStart(2, '0')}${fracMs}${normalizedTz}`;
    const dt = new Date(isoString);
    if (Number.isNaN(dt.getTime())) return null;

    return {
      ms: dt.getTime(),
      dateStr: formatMsAsMytDate(dt.getTime()),
      hasExplicitTz,
    };
  }

  // Malaysian DD/MM/YYYY[ HH:mm[:ss]]
  const myMatch = raw.match(
    /^(\d{1,2})\/(\d{1,2})\/(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$/,
  );
  if (myMatch) {
    const day = Number(myMatch[1]);
    const month = Number(myMatch[2]);
    const year = Number(myMatch[3]);
    const hour = myMatch[4] ? Number(myMatch[4]) : 0;
    const minute = myMatch[5] ? Number(myMatch[5]) : 0;
    const second = myMatch[6] ? Number(myMatch[6]) : 0;

    if (!isValidCalendarDate(year, month, day, hour, minute, second)) {
      return null;
    }

    const isoString = `${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}T${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}:${String(second).padStart(2, '0')}+08:00`;
    const dt = new Date(isoString);
    if (Number.isNaN(dt.getTime())) return null;

    return {
      ms: dt.getTime(),
      dateStr: formatMsAsMytDate(dt.getTime()),
      hasExplicitTz: false,
    };
  }

  return null;
}

function isValidCalendarDate(
  year: number,
  month: number,
  day: number,
  hour: number,
  minute: number,
  second: number,
): boolean {
  if (year < 2000 || year > 2100) return false;
  if (month < 1 || month > 12) return false;
  if (day < 1 || day > 31) return false;
  if (hour < 0 || hour > 23) return false;
  if (minute < 0 || minute > 59) return false;
  if (second < 0 || second > 59) return false;

  const probe = new Date(Date.UTC(year, month - 1, day));
  return (
    probe.getUTCFullYear() === year &&
    probe.getUTCMonth() === month - 1 &&
    probe.getUTCDate() === day
  );
}

function formatMsAsMytDate(ms: number): string {
  const mytDate = new Date(ms + 8 * 60 * 60 * 1000);
  return mytDate.toISOString().slice(0, 10);
}

function parsePriceMyr(raw: string): number {
  const cleaned = raw.trim().replace(/^(RM|MYR)\s*/i, '').replace(/,/g, '');
  if (!cleaned) return Number.NaN;
  return Number(cleaned);
}

function parseQuantityUnits(raw: string): number {
  const trimmed = raw.trim();
  if (!trimmed) return Number.NaN;
  if (/^-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$/.test(trimmed)) {
    return Number(trimmed.replace(/,/g, ''));
  }
  return Number(trimmed);
}

export function evaluateCsvDataQuality(
  headers: string[],
  rows: string[][],
  columnMapping: Record<string, string>,
  knownItems: MenuItem[],
  posProvider: PosProvider = 'csv',
): DataQualityReport {
  const errors: string[] = [];
  const warnings: string[] = [];

  if (headers.length === 0 || rows.length === 0) {
    errors.push('CSV file is empty or contains no data rows.');
    return {
      totalRows: 0,
      validRows: 0,
      invalidRows: 0,
      duplicateRows: 0,
      dateSpanDays: 0,
      timezoneAssumed: 'naive_tz_assumed_myt',
      unmappedSkus: [],
      posProvider,
      columnMapping,
      invalidReasons: {
        badDates: 0,
        badQuantities: 0,
        badPrices: 0,
        missingRequiredValues: 0,
      },
      warnings,
      errors,
      mappedOutlets: [],
      minDateMyt: null,
      maxDateMyt: null,
      totalUnitsSold: 0,
      totalRevenueMyr: 0,
      isReadyToComplete: false,
    };
  }

  // Check missing & duplicate mapped columns
  const missingFields: CanonicalCsvField[] = [];
  const assignedColumns: string[] = [];
  const headerIndexMap = new Map<string, number>();
  headers.forEach((h, idx) => {
    if (!headerIndexMap.has(h)) {
      headerIndexMap.set(h, idx);
    }
  });

  for (const field of REQUIRED_CSV_FIELDS) {
    const rawCol = columnMapping[field];
    const colName = typeof rawCol === 'string' ? rawCol.trim() : '';
    if (!colName || !headerIndexMap.has(colName)) {
      missingFields.push(field);
    } else {
      assignedColumns.push(colName);
    }
  }

  if (missingFields.length > 0) {
    errors.push(
      `Missing required column mapping: ${missingFields.join(', ')}. Map all 5 Sisa fields to continue.`,
    );
  }

  const seenColumns = new Set<string>();
  const duplicateMappedCols = new Set<string>();
  for (const col of assignedColumns) {
    if (seenColumns.has(col)) {
      duplicateMappedCols.add(col);
    }
    seenColumns.add(col);
  }
  if (duplicateMappedCols.size > 0) {
    errors.push(
      `Duplicate column mapping detected (${Array.from(duplicateMappedCols).join(', ')}). Each Sisa field must map to a distinct CSV column.`,
    );
  }

  if (errors.length > 0) {
    return {
      totalRows: rows.length,
      validRows: 0,
      invalidRows: rows.length,
      duplicateRows: 0,
      dateSpanDays: 0,
      timezoneAssumed: 'naive_tz_assumed_myt',
      unmappedSkus: [],
      posProvider,
      columnMapping,
      invalidReasons: {
        badDates: 0,
        badQuantities: 0,
        badPrices: 0,
        missingRequiredValues: rows.length,
      },
      warnings,
      errors,
      mappedOutlets: [],
      minDateMyt: null,
      maxDateMyt: null,
      totalUnitsSold: 0,
      totalRevenueMyr: 0,
      isReadyToComplete: false,
    };
  }

  const tsIdx = headerIndexMap.get(columnMapping.timestamp)!;
  const outletIdx = headerIndexMap.get(columnMapping.outlet)!;
  const skuIdx = headerIndexMap.get(columnMapping.sku)!;
  const qtyIdx = headerIndexMap.get(columnMapping.units_sold)!;
  const priceIdx = headerIndexMap.get(columnMapping.price)!;

  const knownSkuLookup = new Set<string>();
  for (const item of knownItems) {
    if (typeof item.skuCode === 'string') {
      knownSkuLookup.add(item.skuCode.trim().toLowerCase());
    }
    if (typeof item.name === 'string') {
      knownSkuLookup.add(item.name.trim().toLowerCase());
    }
    if (Array.isArray(item.posAliases)) {
      for (const alias of item.posAliases) {
        if (typeof alias === 'string') {
          knownSkuLookup.add(alias.trim().toLowerCase());
        }
      }
    }
  }

  let validRows = 0;
  let invalidRows = 0;
  let duplicateRows = 0;
  let badDates = 0;
  let badQuantities = 0;
  let badPrices = 0;
  let missingRequiredValues = 0;
  let explicitTzCount = 0;
  let totalUnitsSold = 0;
  let totalRevenueMyr = 0;

  let minDayMs = Number.POSITIVE_INFINITY;
  let maxDayMs = Number.NEGATIVE_INFINITY;
  let minDateMyt: string | null = null;
  let maxDateMyt: string | null = null;

  const dedupKeys = new Set<string>();
  const unmappedSkuSet = new Set<string>();
  const outletSet = new Set<string>();

  for (const row of rows) {
    const rawTs = (row[tsIdx] ?? '').trim();
    const rawOutlet = (row[outletIdx] ?? '').trim();
    const rawSku = (row[skuIdx] ?? '').trim();
    const rawQty = (row[qtyIdx] ?? '').trim();
    const rawPrice = (row[priceIdx] ?? '').trim();

    if (!rawTs || !rawOutlet || !rawSku || !rawQty || !rawPrice) {
      missingRequiredValues++;
      invalidRows++;
      continue;
    }

    const parsedDate = parseMytDate(rawTs);
    if (!parsedDate) {
      badDates++;
      invalidRows++;
      continue;
    }

    const qty = parseQuantityUnits(rawQty);
    if (!Number.isFinite(qty) || qty < 0) {
      badQuantities++;
      invalidRows++;
      continue;
    }

    const price = parsePriceMyr(rawPrice);
    if (!Number.isFinite(price) || price < 0) {
      badPrices++;
      invalidRows++;
      continue;
    }

    const dedupKey = `${rawTs.toLowerCase()}|${rawOutlet.toLowerCase()}|${rawSku.toLowerCase()}`;
    if (dedupKeys.has(dedupKey)) {
      duplicateRows++;
    } else {
      dedupKeys.add(dedupKey);
    }

    validRows++;
    if (parsedDate.hasExplicitTz) {
      explicitTzCount++;
    }
    outletSet.add(rawOutlet);
    totalUnitsSold += qty;
    totalRevenueMyr += qty * price;

    if (!knownSkuLookup.has(rawSku.toLowerCase())) {
      unmappedSkuSet.add(rawSku);
    }

    const dayMs = Date.parse(`${parsedDate.dateStr}T00:00:00Z`);
    if (dayMs < minDayMs) {
      minDayMs = dayMs;
      minDateMyt = parsedDate.dateStr;
    }
    if (dayMs > maxDayMs) {
      maxDayMs = dayMs;
      maxDateMyt = parsedDate.dateStr;
    }
  }

  const dateSpanDays =
    Number.isFinite(minDayMs) && Number.isFinite(maxDayMs)
      ? Math.floor((maxDayMs - minDayMs) / (24 * 60 * 60 * 1000)) + 1
      : 0;

  const timezoneAssumed: DataQualityReport['timezoneAssumed'] =
    validRows > 0 && explicitTzCount === validRows
      ? 'Asia/Kuala_Lumpur'
      : 'naive_tz_assumed_myt';

  if (validRows === 0) {
    errors.push('No valid POS rows passed validation. Check timestamp, quantity, and MYR price formats.');
  }

  if (dateSpanDays > 0 && dateSpanDays < 90) {
    warnings.push(
      `Uploaded span is ${dateSpanDays} days (< 90-day recommended history). Cold-start items will lean on SeasonalNaive / global LightGBM priors.`,
    );
  }

  if (timezoneAssumed === 'naive_tz_assumed_myt' && validRows > 0) {
    warnings.push(
      'Naive timestamps detected without explicit +08:00 offset — interpreted as Asia/Kuala_Lumpur (MYT).',
    );
  }

  if (invalidRows > 0) {
    warnings.push(
      `${invalidRows} row(s) rejected (${badDates} bad date, ${badQuantities} invalid qty, ${badPrices} invalid MYR price, ${missingRequiredValues} blank cell).`,
    );
  }

  if (duplicateRows > 0) {
    warnings.push(
      `${duplicateRows} duplicate (timestamp, outlet, SKU) row(s) detected and flagged for idempotent deduplication.`,
    );
  }

  if (unmappedSkuSet.size > 0) {
    warnings.push(
      `${unmappedSkuSet.size} SKU(s) are not yet linked in Menu Settings (${Array.from(unmappedSkuSet).slice(0, 3).join(', ')}).`,
    );
  }

  return {
    totalRows: rows.length,
    validRows,
    invalidRows,
    duplicateRows,
    dateSpanDays,
    timezoneAssumed,
    unmappedSkus: Array.from(unmappedSkuSet),
    posProvider,
    columnMapping,
    invalidReasons: {
      badDates,
      badQuantities,
      badPrices,
      missingRequiredValues,
    },
    warnings,
    errors,
    mappedOutlets: Array.from(outletSet),
    minDateMyt,
    maxDateMyt,
    totalUnitsSold: Number(totalUnitsSold.toFixed(2)),
    totalRevenueMyr: Number(totalRevenueMyr.toFixed(2)),
    isReadyToComplete: errors.length === 0 && validRows > 0,
  };
}
