export interface CsvUploadPayload {
  name: string;
  mimeType: 'text/csv';
  buffer: Buffer;
}

function formatMytDateTime(baseUtcMs: number, dayOffset: number, hourMyt: number): string {
  const d = new Date(baseUtcMs + dayOffset * 86_400_000);
  const yyyy = d.getUTCFullYear();
  const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
  const dd = String(d.getUTCDate()).padStart(2, '0');
  const hh = String(hourMyt).padStart(2, '0');
  return `${yyyy}-${mm}-${dd}T${hh}:00:00+08:00`;
}

export function buildValidKopitiam90dCsv(
  filename = 'valid-kopitiam-90d.csv',
  days = 90,
): CsvUploadPayload {
  const header = 'sold_at,outlet_name,sku_name,units_sold,price_myr';
  const outlets = ['Bangsar Kopitiam', 'SS2 Kopitiam'];
  const items = [
    { name: 'Kopi O Panas', price: '3.20', baseQty: 28 },
    { name: 'Kaya Butter Toast', price: '4.50', baseQty: 22 },
    { name: 'Nasi Lemak Bungkus', price: '6.80', baseQty: 18 },
  ];
  // 2026-08-28 -> 2026-11-25: 90 distinct MYT calendar days (89 elapsed days between min & max)
  const baseMs = Date.UTC(2026, 7, 28);
  const lines: string[] = [header];

  for (let day = 0; day < days; day++) {
    for (let o = 0; o < outlets.length; o++) {
      for (let i = 0; i < items.length; i++) {
        const hour = i === 2 ? 12 : 8;
        const qty = items[i].baseQty + ((day * 3 + o * 5 + i * 7) % 24);
        lines.push(
          `${formatMytDateTime(baseMs, day, hour)},${outlets[o]},${items[i].name},${qty},${items[i].price}`,
        );
      }
    }
  }
  return {
    name: filename,
    mimeType: 'text/csv',
    buffer: Buffer.from(lines.join('\n') + '\n', 'utf-8'),
  };
}

export function buildReorderedHeaders90dCsv(
  filename = 'reordered-kopitiam-90d.csv',
  days = 90,
): CsvUploadPayload {
  const header = 'branch_name,date_myt,item_title,qty_sold,unit_rm';
  const outlets = ['Bangsar Kopitiam', 'SS2 Kopitiam'];
  const items = [
    { name: 'Kopi O Panas', price: '3.20', baseQty: 28 },
    { name: 'Kaya Butter Toast', price: '4.50', baseQty: 22 },
    { name: 'Nasi Lemak Bungkus', price: '6.80', baseQty: 18 },
  ];
  const baseMs = Date.UTC(2026, 7, 28);
  const lines: string[] = [header];

  for (let day = 0; day < days; day++) {
    for (let o = 0; o < outlets.length; o++) {
      for (let i = 0; i < items.length; i++) {
        const hour = i === 2 ? 12 : 8;
        const qty = items[i].baseQty + ((day * 3 + o * 5 + i * 7) % 24);
        lines.push(
          `${outlets[o]},${formatMytDateTime(baseMs, day, hour)},${items[i].name},${qty},${items[i].price}`,
        );
      }
    }
  }
  return {
    name: filename,
    mimeType: 'text/csv',
    buffer: Buffer.from(lines.join('\n') + '\n', 'utf-8'),
  };
}

export function buildMalformedMissingColumnsCsv(): CsvUploadPayload {
  const content = [
    'sold_at,outlet_name',
    '2026-11-01T08:00:00+08:00,Bangsar Kopitiam',
    '2026-11-01T09:00:00+08:00,SS2 Kopitiam',
  ].join('\n');
  return {
    name: 'malformed-missing-columns.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(content + '\n', 'utf-8'),
  };
}

export function buildMalformedBadDatesCsv(): CsvUploadPayload {
  const content = [
    'sold_at,outlet_name,sku_name,units_sold,price_myr',
    '2026-11-01T08:00:00+08:00,Bangsar Kopitiam,Kopi O Panas,24,3.20',
    'invalid-date,Bangsar Kopitiam,Kopi O Panas,18,3.20',
    '2026-13-45,Bangsar Kopitiam,Kaya Butter Toast,15,4.50',
    ',SS2 Kopitiam,Nasi Lemak Bungkus,12,6.80',
    '99/99/9999,SS2 Kopitiam,Kopi O Panas,20,3.20',
    '2026-11-02T08:00:00Z,SS2 Kopitiam,Kaya Butter Toast,19,4.50',
    '2026-11-03T08:00:00+08:00,Bangsar Kopitiam,Kopi O Panas,26,3.20',
    '2026-11-04T08:00:00+08:00,Bangsar Kopitiam,Kaya Butter Toast,21,4.50',
    '2026-11-05T12:00:00+08:00,SS2 Kopitiam,Nasi Lemak Bungkus,17,6.80',
    '2026-11-06T08:00:00+08:00,Bangsar Kopitiam,Kopi O Panas,30,3.20',
  ].join('\n');
  return {
    name: 'malformed-bad-dates.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(content + '\n', 'utf-8'),
  };
}

export function buildMalformedNegativeQtyCsv(): CsvUploadPayload {
  const content = [
    'sold_at,outlet_name,sku_name,units_sold,price_myr',
    '2026-11-01T08:00:00+08:00,Bangsar Kopitiam,Kopi O Panas,-5,3.20',
    '2026-11-01T09:00:00+08:00,Bangsar Kopitiam,Kaya Butter Toast,-12,4.50',
    '2026-11-01T10:00:00+08:00,SS2 Kopitiam,Kopi O Panas,abc,3.20',
    '2026-11-02T08:00:00+08:00,SS2 Kopitiam,Nasi Lemak Bungkus,14,-3.00',
    '2026-11-03T08:00:00+08:00,Bangsar Kopitiam,Kopi O Panas,22,3.20',
    '2026-11-04T08:00:00+08:00,Bangsar Kopitiam,Kaya Butter Toast,18,4.50',
    '2026-11-05T08:00:00+08:00,SS2 Kopitiam,Kopi O Panas,25,3.20',
    '2026-11-06T08:00:00+08:00,SS2 Kopitiam,Kaya Butter Toast,16,4.50',
    '2026-11-07T12:00:00+08:00,Bangsar Kopitiam,Nasi Lemak Bungkus,19,6.80',
    '2026-11-08T08:00:00+08:00,Bangsar Kopitiam,Kopi O Panas,27,3.20',
  ].join('\n');
  return {
    name: 'malformed-negative-qty.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(content + '\n', 'utf-8'),
  };
}

export function buildMalformedEmptyCsv(): CsvUploadPayload {
  return {
    name: 'malformed-empty.csv',
    mimeType: 'text/csv',
    buffer: Buffer.alloc(0),
  };
}

export function buildWarningShort7dCsv(): CsvUploadPayload {
  return buildValidKopitiam90dCsv('warning-short-7d.csv', 7);
}
