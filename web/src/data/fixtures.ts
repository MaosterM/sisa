import { isSafeIdentifierKey } from '@/lib/storage';
import { computeNewsvendorMetrics, interpolateNewsvendorQty } from '@/lib/utils';
import type {
  BacktestFoldResult,
  DriftPoint,
  FreshnessMeta,
  HourlyForecastPoint,
  MenuItem,
  ModelChampionPersistedState,
  ModelVersion,
  OnboardingState,
  Outlet,
  PrepTask,
  SchoolGroup,
  SettingsPersistedState,
  TeamMember,
  TodayPrepPersistedState,
  WasteLogEntry,
  WeekendPattern,
} from '@/types/domain';

export const SAMPLE_BUSINESS_DATE = '2026-11-26';

export const MALAYSIAN_STATES: ReadonlyArray<{
  state: string;
  defaultSchoolGroup: SchoolGroup;
  defaultWeekendPattern: WeekendPattern;
}> = [
  { state: 'WPKL', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'Selangor', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'Pulau Pinang', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'Johor', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'Kelantan', defaultSchoolGroup: 'A', defaultWeekendPattern: 'FRI_SAT' },
  { state: 'Terengganu', defaultSchoolGroup: 'A', defaultWeekendPattern: 'FRI_SAT' },
  { state: 'Kedah', defaultSchoolGroup: 'A', defaultWeekendPattern: 'FRI_SAT' },
  { state: 'Perak', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'Melaka', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'Negeri Sembilan', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'Pahang', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'Perlis', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'Sabah', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'Sarawak', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'WP Putrajaya', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
  { state: 'WP Labuan', defaultSchoolGroup: 'B', defaultWeekendPattern: 'SAT_SUN' },
];

export function getDefaultSchoolGroupForState(state: string): SchoolGroup {
  return MALAYSIAN_STATES.find((s) => s.state === state)?.defaultSchoolGroup ?? 'B';
}

export function getDefaultWeekendPatternForState(state: string): WeekendPattern {
  return MALAYSIAN_STATES.find((s) => s.state === state)?.defaultWeekendPattern ?? 'SAT_SUN';
}

export function resolveItemForOutlet(
  item: MenuItem | undefined,
  outletId: string,
): MenuItem {
  const base = item ?? FIXTURE_MENU_ITEMS[0];
  const rawOverride =
    isSafeIdentifierKey(outletId) &&
    base.outletOverrides &&
    typeof base.outletOverrides === 'object' &&
    !Array.isArray(base.outletOverrides) &&
    Object.hasOwn(base.outletOverrides, outletId)
      ? base.outletOverrides[outletId]
      : undefined;
  const override =
    rawOverride && typeof rawOverride === 'object' && !Array.isArray(rawOverride)
      ? rawOverride
      : undefined;
  if (!override) return base;

  const sellingPriceMyr = override.sellingPriceMyr ?? base.sellingPriceMyr;
  const unitCostMyr = override.unitCostMyr ?? base.unitCostMyr;
  const disposalCostMyr = override.disposalCostMyr ?? base.disposalCostMyr;
  const salvageValueMyr = override.salvageValueMyr ?? base.salvageValueMyr;
  const batchSize = override.batchSize ?? base.batchSize;

  const econ = computeNewsvendorMetrics({
    sellingPriceMyr,
    unitCostMyr,
    disposalCostMyr,
    salvageValueMyr,
  });

  return {
    ...base,
    sellingPriceMyr,
    unitCostMyr,
    disposalCostMyr,
    salvageValueMyr,
    batchSize,
    marginCuMyr: econ.cu,
    wasteCostCoMyr: econ.co,
    criticalRatio: econ.criticalRatio,
    isActive: override.isActive ?? base.isActive,
  };
}

export const FIXTURE_OUTLETS: Outlet[] = [
  {
    outletId: 'out_bangsar_01',
    chainId: 'chn_kopi_kawan',
    code: 'BGS-01',
    name: 'Bangsar Kopitiam',
    state: 'WPKL',
    weekendPattern: 'SAT_SUN',
    schoolGroup: 'B',
    timezone: 'Asia/Kuala_Lumpur',
    businessDayCutoffHour: 0,
    halalStatus: 'halal_certified',
    operatingHours: { openHour: 6, closeHour: 22, is24h: false },
    location: { lat: 3.1304, lon: 101.6712, weatherGridId: 'my_kl_03' },
    stations: ['Kopi Bar', 'Toast & Egg', 'Hot Kitchen', 'Pastry Counter'],
    posProvider: 'storehub',
    isActive: true,
    createdAt: '2026-09-01T02:00:00+08:00',
    updatedAt: '2026-11-26T01:00:00+08:00',
  },
  {
    outletId: 'out_gtown_02',
    chainId: 'chn_kopi_kawan',
    code: 'GTN-02',
    name: 'George Town Heritage',
    state: 'Pulau Pinang',
    weekendPattern: 'SAT_SUN',
    schoolGroup: 'B',
    timezone: 'Asia/Kuala_Lumpur',
    businessDayCutoffHour: 0,
    halalStatus: 'muslim_friendly',
    operatingHours: { openHour: 6, closeHour: 22, is24h: false },
    location: { lat: 5.4141, lon: 100.3288, weatherGridId: 'my_pg_01' },
    stations: ['Kopi Bar', 'Toast & Egg', 'Hot Kitchen', 'Pastry Counter'],
    posProvider: 'feedme',
    isActive: true,
    createdAt: '2026-09-01T02:00:00+08:00',
    updatedAt: '2026-11-26T01:00:00+08:00',
  },
  {
    outletId: 'out_jb_03',
    chainId: 'chn_kopi_kawan',
    code: 'MTA-03',
    name: 'Mount Austin Kopitiam',
    state: 'Johor',
    weekendPattern: 'SAT_SUN',
    schoolGroup: 'B',
    timezone: 'Asia/Kuala_Lumpur',
    businessDayCutoffHour: 0,
    halalStatus: 'halal_certified',
    operatingHours: { openHour: 6, closeHour: 22, is24h: false },
    location: { lat: 1.5632, lon: 103.7779, weatherGridId: 'my_jh_02' },
    stations: ['Kopi Bar', 'Toast & Egg', 'Hot Kitchen', 'Pastry Counter'],
    posProvider: 'qashier',
    isActive: true,
    createdAt: '2026-09-05T02:00:00+08:00',
    updatedAt: '2026-11-26T01:00:00+08:00',
  },
  {
    outletId: 'out_kb_04',
    chainId: 'chn_kopi_kawan',
    code: 'KBR-04',
    name: 'Kota Bharu Central',
    state: 'Kelantan',
    weekendPattern: 'FRI_SAT',
    schoolGroup: 'A',
    timezone: 'Asia/Kuala_Lumpur',
    businessDayCutoffHour: 0,
    halalStatus: 'halal_certified',
    operatingHours: { openHour: 6, closeHour: 22, is24h: false },
    location: { lat: 6.1254, lon: 102.2381, weatherGridId: 'my_kn_01' },
    stations: ['Kopi Bar', 'Toast & Egg', 'Hot Kitchen', 'Pastry Counter'],
    posProvider: 'loyverse',
    isActive: true,
    createdAt: '2026-09-10T02:00:00+08:00',
    updatedAt: '2026-11-26T01:00:00+08:00',
  },
  {
    outletId: 'out_ss2_05',
    chainId: 'chn_kopi_kawan',
    code: 'SS2-05',
    name: 'SS2 Kopitiam',
    state: 'Selangor',
    weekendPattern: 'SAT_SUN',
    schoolGroup: 'B',
    timezone: 'Asia/Kuala_Lumpur',
    businessDayCutoffHour: 0,
    halalStatus: 'halal_certified',
    operatingHours: { openHour: 6, closeHour: 22, is24h: false },
    location: { lat: 3.1182, lon: 101.6223, weatherGridId: 'my_sl_04' },
    stations: ['Kopi Bar', 'Toast & Egg', 'Hot Kitchen', 'Pastry Counter'],
    posProvider: 'storehub',
    isActive: true,
    createdAt: '2026-09-14T02:00:00+08:00',
    updatedAt: '2026-11-26T01:00:00+08:00',
  },
];

function createMenuItem(
  base: Omit<MenuItem, 'marginCuMyr' | 'wasteCostCoMyr' | 'criticalRatio'>,
): MenuItem {
  const econ = computeNewsvendorMetrics({
    sellingPriceMyr: base.sellingPriceMyr,
    unitCostMyr: base.unitCostMyr,
    disposalCostMyr: base.disposalCostMyr,
    salvageValueMyr: base.salvageValueMyr,
  });
  return {
    ...base,
    marginCuMyr: econ.cu,
    wasteCostCoMyr: econ.co,
    criticalRatio: econ.criticalRatio,
  };
}

export const FIXTURE_MENU_ITEMS: MenuItem[] = [
  createMenuItem({
    itemId: 'itm_curry_puff',
    chainId: 'chn_kopi_kawan',
    skuCode: 'PST-KRP-01',
    name: 'Curry Puff (Karipap)',
    category: 'pastry',
    station: 'Pastry Counter',
    unit: 'pcs',
    unitWeightKg: 0.085,
    batchSize: 1,
    shelfLifeHours: 1,
    unitCostMyr: 1.1,
    sellingPriceMyr: 3.5,
    disposalCostMyr: 0,
    salvageValueMyr: 0,
    posAliases: ['Karipap Ayam', 'Curry Puff Ala Carte'],
    outletOverrides: {},
    isActive: true,
    updatedAt: '2026-11-26T01:00:00+08:00',
  }),
  createMenuItem({
    itemId: 'itm_egg_tart',
    chainId: 'chn_kopi_kawan',
    skuCode: 'PST-EGT-02',
    name: 'Egg Tart (Dan Tat)',
    category: 'pastry',
    station: 'Pastry Counter',
    unit: 'pcs',
    unitWeightKg: 0.075,
    batchSize: 12,
    shelfLifeHours: 3,
    unitCostMyr: 1.45,
    sellingPriceMyr: 4.2,
    disposalCostMyr: 0,
    salvageValueMyr: 0,
    posAliases: ['Portuguese Egg Tart', 'Dan Tat'],
    outletOverrides: {},
    isActive: true,
    updatedAt: '2026-11-26T01:00:00+08:00',
  }),
  createMenuItem({
    itemId: 'itm_kaya_toast',
    chainId: 'chn_kopi_kawan',
    skuCode: 'TST-KYA-01',
    name: 'Kaya Butter Toast',
    category: 'toast',
    station: 'Toast & Egg',
    unit: 'portions',
    unitWeightKg: 0.14,
    batchSize: 2,
    shelfLifeHours: 1,
    unitCostMyr: 1.3,
    sellingPriceMyr: 4.8,
    disposalCostMyr: 0,
    salvageValueMyr: 0,
    posAliases: ['Roti Bakar Kaya', 'Kaya Toast Set'],
    outletOverrides: {},
    isActive: true,
    updatedAt: '2026-11-26T01:00:00+08:00',
  }),
  createMenuItem({
    itemId: 'itm_half_boiled_eggs',
    chainId: 'chn_kopi_kawan',
    skuCode: 'TST-EGG-02',
    name: 'Half-Boiled Kampung Eggs',
    category: 'eggs',
    station: 'Toast & Egg',
    unit: 'portions',
    unitWeightKg: 0.12,
    batchSize: 5,
    shelfLifeHours: 1,
    unitCostMyr: 1.2,
    sellingPriceMyr: 3.6,
    disposalCostMyr: 0,
    salvageValueMyr: 0,
    posAliases: ['Telur Separuh Masak', 'Kampung Eggs (2pcs)'],
    outletOverrides: {},
    isActive: true,
    updatedAt: '2026-11-26T01:00:00+08:00',
  }),
  createMenuItem({
    itemId: 'itm_nasi_lemak',
    chainId: 'chn_kopi_kawan',
    skuCode: 'HOT-NLK-01',
    name: 'Nasi Lemak Bungkus',
    category: 'hot_meal',
    station: 'Hot Kitchen',
    unit: 'portions',
    unitWeightKg: 0.32,
    batchSize: 5,
    shelfLifeHours: 2,
    unitCostMyr: 2.8,
    sellingPriceMyr: 7.5,
    disposalCostMyr: 0,
    salvageValueMyr: 0,
    posAliases: ['Nasi Lemak Classic', 'NL Bungkus'],
    outletOverrides: {},
    isActive: true,
    updatedAt: '2026-11-26T01:00:00+08:00',
  }),
  createMenuItem({
    itemId: 'itm_curry_laksa',
    chainId: 'chn_kopi_kawan',
    skuCode: 'HOT-LKS-02',
    name: 'Nyonya Curry Laksa',
    category: 'hot_meal',
    station: 'Hot Kitchen',
    unit: 'bowls',
    unitWeightKg: 0.45,
    batchSize: 4,
    shelfLifeHours: 2,
    unitCostMyr: 4.5,
    sellingPriceMyr: 12.9,
    disposalCostMyr: 0,
    salvageValueMyr: 0,
    posAliases: ['Curry Mee', 'Nyonya Laksa'],
    outletOverrides: {},
    isActive: true,
    updatedAt: '2026-11-26T01:00:00+08:00',
  }),
  createMenuItem({
    itemId: 'itm_kopi_o',
    chainId: 'chn_kopi_kawan',
    skuCode: 'KPI-KPO-01',
    name: 'Kopi O Kaw (Hot/Iced)',
    category: 'beverage',
    station: 'Kopi Bar',
    unit: 'cups',
    unitWeightKg: 0.25,
    batchSize: 5,
    shelfLifeHours: 1,
    unitCostMyr: 0.75,
    sellingPriceMyr: 3.4,
    disposalCostMyr: 0,
    salvageValueMyr: 0,
    posAliases: ['Kopi O', 'Kopi O Ais'],
    outletOverrides: {},
    isActive: true,
    updatedAt: '2026-11-26T01:00:00+08:00',
  }),
  createMenuItem({
    itemId: 'itm_teh_tarik',
    chainId: 'chn_kopi_kawan',
    skuCode: 'KPI-THT-02',
    name: 'Teh Tarik Kaw',
    category: 'beverage',
    station: 'Kopi Bar',
    unit: 'cups',
    unitWeightKg: 0.28,
    batchSize: 5,
    shelfLifeHours: 1,
    unitCostMyr: 0.9,
    sellingPriceMyr: 3.8,
    disposalCostMyr: 0,
    salvageValueMyr: 0,
    posAliases: ['Teh Tarik', 'Teh Tarik Ais'],
    outletOverrides: {},
    isActive: true,
    updatedAt: '2026-11-26T01:00:00+08:00',
  }),
];

/**
 * Bangsar Kopitiam (out_bangsar_01) x Curry Puff (itm_curry_puff) 24h profile.
 * Hour 08:00 MYT preserves the exact Phase 2 §4.5 worked example:
 * Cu = RM 2.40, Co = RM 1.10, CR = 0.6857, P10 = 28, P50 = 40, P90 = 56,
 * actual = 48, lastWeekActual = 38, recommendedPrepQty = 47 (+RM 16.80/hr gain).
 */
const KARIPAP_HOURLY_BASE: Array<{
  hour: number;
  p10: number;
  p50: number;
  p90: number;
  actual: number | null;
  lastWeekActual: number | null;
  drivers?: string[];
}> = [
  { hour: 0, p10: 0, p50: 0, p90: 0, actual: 0, lastWeekActual: 0 },
  { hour: 1, p10: 0, p50: 0, p90: 0, actual: 0, lastWeekActual: 0 },
  { hour: 2, p10: 0, p50: 0, p90: 0, actual: 0, lastWeekActual: 0 },
  { hour: 3, p10: 0, p50: 0, p90: 0, actual: 0, lastWeekActual: 0 },
  { hour: 4, p10: 0, p50: 0, p90: 0, actual: 0, lastWeekActual: 0 },
  { hour: 5, p10: 0, p50: 0, p90: 0, actual: 0, lastWeekActual: 0 },
  { hour: 6, p10: 8, p50: 13, p90: 19, actual: 15, lastWeekActual: 12, drivers: ['Early Commuters'] },
  { hour: 7, p10: 18, p50: 26, p90: 36, actual: 29, lastWeekActual: 24, drivers: ['Morning Rush'] },
  { hour: 8, p10: 28, p50: 40, p90: 56, actual: 48, lastWeekActual: 38, drivers: ['Morning Rush', 'Light Rain'] },
  { hour: 9, p10: 22, p50: 31, p90: 44, actual: 34, lastWeekActual: 30, drivers: ['Morning Rush'] },
  { hour: 10, p10: 14, p50: 20, p90: 29, actual: 21, lastWeekActual: 19, drivers: ['Mid-Morning'] },
  { hour: 11, p10: 12, p50: 17, p90: 24, actual: 18, lastWeekActual: 16, drivers: ['Pre-Lunch'] },
  { hour: 12, p10: 16, p50: 24, p90: 33, actual: 26, lastWeekActual: 22, drivers: ['Lunch Peak'] },
  { hour: 13, p10: 14, p50: 20, p90: 28, actual: 21, lastWeekActual: 19, drivers: ['Lunch Peak'] },
  { hour: 14, p10: 10, p50: 15, p90: 22, actual: 14, lastWeekActual: 15, drivers: ['Afternoon'] },
  { hour: 15, p10: 19, p50: 27, p90: 38, actual: 31, lastWeekActual: 25, drivers: ['Minum Petang'] },
  { hour: 16, p10: 23, p50: 33, p90: 45, actual: 37, lastWeekActual: 31, drivers: ['Minum Petang', 'School Pickup'] },
  { hour: 17, p10: 17, p50: 25, p90: 35, actual: 26, lastWeekActual: 24, drivers: ['Evening Tapau'] },
  { hour: 18, p10: 12, p50: 18, p90: 26, actual: 17, lastWeekActual: 18, drivers: ['Evening'] },
  { hour: 19, p10: 8, p50: 12, p90: 18, actual: 13, lastWeekActual: 11, drivers: ['Dinner Side'] },
  { hour: 20, p10: 5, p50: 8, p90: 12, actual: 8, lastWeekActual: 7, drivers: ['Late Evening'] },
  { hour: 21, p10: 2, p50: 4, p90: 7, actual: 3, lastWeekActual: 4, drivers: ['Closing Taper'] },
  { hour: 22, p10: 0, p50: 0, p90: 0, actual: 0, lastWeekActual: 0 },
  { hour: 23, p10: 0, p50: 0, p90: 0, actual: 0, lastWeekActual: 0 },
];

const KARIPAP_CR = FIXTURE_MENU_ITEMS[0].criticalRatio; // 0.6857

export const LANDING_SAMPLE_FORECAST: HourlyForecastPoint[] = KARIPAP_HOURLY_BASE.map((row) => {
  const hh = String(row.hour).padStart(2, '0');
  return {
    hour: row.hour,
    tsMyt: `${SAMPLE_BUSINESS_DATE}T${hh}:00:00+08:00`,
    p10: row.p10,
    p50: row.p50,
    p90: row.p90,
    actual: row.actual,
    lastWeekActual: row.lastWeekActual,
    recommendedPrepQty: interpolateNewsvendorQty(row.p10, row.p50, row.p90, KARIPAP_CR, 1),
    drivers: row.drivers,
  };
});

function addDaysIso(isoDate: string, offsetDays: number): string {
  const [y, m, d] = isoDate.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d + offsetDays));
  return dt.toISOString().slice(0, 10);
}

export function buildForecastSeries(
  outletId: string,
  itemId: string,
  days = 7,
  itemsSource: MenuItem[] = FIXTURE_MENU_ITEMS,
  outletsSource: Outlet[] = FIXTURE_OUTLETS,
  startDate = SAMPLE_BUSINESS_DATE,
  modelVersionId = 'lgbm_q_v2.4.0',
): HourlyForecastPoint[] {
  const baseItem =
    itemsSource.find((it) => it.itemId === itemId) ?? itemsSource[0] ?? FIXTURE_MENU_ITEMS[0];
  const outlet =
    outletsSource.find((out) => out.outletId === outletId) ??
    outletsSource[0] ??
    FIXTURE_OUTLETS[0];
  const item = resolveItemForOutlet(baseItem, outlet.outletId);

  const outletMultiplierMap = new Map<string, number>([
    ['out_bangsar_01', 1.0],
    ['out_gtown_02', 0.92],
    ['out_jb_03', 1.08],
    ['out_kb_04', 0.84],
    ['out_ss2_05', 1.12],
  ]);
  const itemMultiplierMap = new Map<string, number>([
    ['itm_curry_puff', 1.0],
    ['itm_egg_tart', 0.85],
    ['itm_kaya_toast', 1.35],
    ['itm_half_boiled_eggs', 1.15],
    ['itm_nasi_lemak', 1.1],
    ['itm_curry_laksa', 0.65],
    ['itm_kopi_o', 1.85],
    ['itm_teh_tarik', 1.65],
  ]);

  const outletFactor = outletMultiplierMap.get(outlet.outletId) ?? 1.0;
  const itemFactor = itemMultiplierMap.get(item.itemId) ?? 1.0;
  const points: HourlyForecastPoint[] = [];

  for (let dayIdx = 0; dayIdx < days; dayIdx++) {
    const dateStr = addDaysIso(startDate, dayIdx);
    const dayDate = new Date(`${dateStr}T00:00:00Z`);
    const dow = dayDate.getUTCDay(); // 0=Sun, 5=Fri, 6=Sat
    const isWeekend =
      outlet.weekendPattern === 'FRI_SAT' ? dow === 5 || dow === 6 : dow === 6 || dow === 0;
    const dayFactor = isWeekend ? 1.18 : 1.0;

    for (const base of KARIPAP_HOURLY_BASE) {
      const isExactWorkedExample =
        outlet.outletId === 'out_bangsar_01' &&
        item.itemId === 'itm_curry_puff' &&
        dayIdx === 0 &&
        modelVersionId === 'lgbm_q_v2.4.0';

      const scale = isExactWorkedExample ? 1 : outletFactor * itemFactor * dayFactor;
      let p10 = Math.round(base.p10 * scale);
      let p50 = Math.max(p10, Math.round(base.p50 * scale));
      let p90 = Math.max(p50, Math.round(base.p90 * scale));

      if (!isExactWorkedExample && p50 > 0) {
        if (modelVersionId === 'lgbm_q_v2.5.0_rc1') {
          const lowerSpread = p50 - p10;
          const upperSpread = p90 - p50;
          p50 = Math.max(1, Math.round(p50 * 1.02));
          p10 = Math.max(0, Math.round(p50 - lowerSpread * 0.92));
          p90 = Math.max(p50, Math.round(p50 + upperSpread * 0.91));
        } else if (modelVersionId === 'ets_mstl_v1.4.0') {
          p10 = Math.max(0, Math.round(p10 * 0.9));
          p50 = Math.max(p10, Math.round(p50 * 0.97));
          p90 = Math.max(p50, Math.round(p90 * 1.12));
        } else if (modelVersionId === 'seasonal_naive_v1.0.0') {
          p10 = Math.max(0, Math.round(p10 * 0.82));
          p50 = Math.max(p10, Math.round(p50 * 0.94));
          p90 = Math.max(p50, Math.round(p90 * 1.2));
        }
      }

      const lastWeekActual =
        base.lastWeekActual === null ? null : Math.round(base.lastWeekActual * scale);

      let actual =
        dayIdx === 0 && base.actual !== null ? Math.round(base.actual * scale) : null;

      // Introduce realistic P90 exceedance on non-Landing-hero series for /forecasts visualization
      if (
        dayIdx === 0 &&
        actual !== null &&
        !(outlet.outletId === 'out_bangsar_01' && item.itemId === 'itm_curry_puff') &&
        (base.hour === 12 || base.hour === 16)
      ) {
        actual = Math.max(actual, p90 + Math.max(3, Math.round(p90 * 0.1)));
      }

      const hh = String(base.hour).padStart(2, '0');
      const drivers = [...(base.drivers ?? [])];
      if (isWeekend && p50 > 0 && !drivers.includes('Weekend Surge')) {
        drivers.push('Weekend Surge');
      }

      points.push({
        hour: base.hour,
        tsMyt: `${dateStr}T${hh}:00:00+08:00`,
        p10,
        p50,
        p90,
        actual,
        lastWeekActual,
        recommendedPrepQty: interpolateNewsvendorQty(
          p10,
          p50,
          p90,
          item.criticalRatio,
          item.batchSize,
        ),
        drivers,
      });
    }
  }

  return points;
}

export const DEFAULT_FRESHNESS_READY: FreshnessMeta = {
  status: 'READY',
  sourceRunDate: SAMPLE_BUSINESS_DATE,
  generatedAtMyt: `${SAMPLE_BUSINESS_DATE}T01:38:10+08:00`,
  banner: null,
};

export const FALLBACK_PRIOR_FRESHNESS: FreshnessMeta = {
  status: 'FALLBACK_PRIOR_HORIZON',
  sourceRunDate: '2026-11-25',
  generatedAtMyt: '2026-11-25T01:42:10+08:00',
  banner: {
    severity: 'warning',
    title: "Using yesterday's 7-day forecast for today",
    message:
      "Last night's 04:00 MYT forecast refresh did not complete. Prep targets below come from 25 Nov's Day+2 projection — double-check hero items before peak rush.",
  },
};

export const FIXTURE_MODEL_VERSIONS: ModelVersion[] = [
  {
    modelVersionId: 'seasonal_naive_v1.0.0',
    chainId: '__global__',
    name: 'SeasonalNaive (168h)',
    algorithm: 'seasonal_naive',
    mlflowRunId: '1a40b2c9f1184c2ea8911234',
    artifactUri: 's3://sisa-mlflow/models/seasonal_naive_v1.0.0',
    featureSchemaVersion: 'sisa_features_v1.0',
    trainedAt: '2026-11-23T17:10:00Z',
    backtestWindow: { startDate: '2026-09-28', endDate: '2026-11-22', folds: 8 },
    wape: 0.254,
    bias: 0.042,
    pinballLoss: 2.18,
    metricsDetail: {
      pinballP10: 1.44,
      pinballP50: 3.01,
      pinballP90: 2.09,
      coverage80: 0.712,
    },
    status: 'archived',
    promotedAt: null,
    promotedBy: null,
  },
  {
    modelVersionId: 'ets_mstl_v1.4.0',
    chainId: '__global__',
    name: 'AutoETS (24h)',
    algorithm: 'ets',
    mlflowRunId: '5e29f81a44214b099a310299',
    artifactUri: 's3://sisa-mlflow/models/ets_mstl_v1.4.0',
    featureSchemaVersion: 'sisa_features_v1.1',
    trainedAt: '2026-11-23T17:22:00Z',
    backtestWindow: { startDate: '2026-09-28', endDate: '2026-11-22', folds: 8 },
    wape: 0.209,
    bias: 0.026,
    pinballLoss: 1.79,
    metricsDetail: {
      pinballP10: 1.15,
      pinballP50: 2.48,
      pinballP90: 1.74,
      coverage80: 0.768,
    },
    status: 'archived',
    promotedAt: null,
    promotedBy: null,
  },
  {
    modelVersionId: 'lgbm_q_v2.4.0',
    chainId: '__global__',
    name: 'LightGBM Quantile v2.4',
    algorithm: 'lgbm_quantile',
    mlflowRunId: '9f82c1e740b541c8b6e04210',
    artifactUri: 's3://sisa-mlflow/models/lgbm_q_v2.4.0',
    featureSchemaVersion: 'sisa_features_v1.2',
    trainedAt: '2026-11-23T17:35:00Z',
    backtestWindow: { startDate: '2026-09-28', endDate: '2026-11-22', folds: 8 },
    wape: 0.168,
    bias: 0.014,
    pinballLoss: 1.42,
    metricsDetail: {
      pinballP10: 0.89,
      pinballP50: 1.98,
      pinballP90: 1.39,
      coverage80: 0.804,
    },
    status: 'champion',
    promotedAt: '2026-11-24T02:10:00+08:00',
    promotedBy: 'usr_ds_admin',
  },
  {
    modelVersionId: 'lgbm_q_v2.5.0_rc1',
    chainId: '__global__',
    name: 'LightGBM Quantile v2.5 RC1 (Ramadan + Rain)',
    algorithm: 'lgbm_quantile',
    mlflowRunId: 'b74d921c88124e2fa1097721',
    artifactUri: 's3://sisa-mlflow/models/lgbm_q_v2.5.0_rc1',
    featureSchemaVersion: 'sisa_features_v1.3',
    trainedAt: '2026-11-25T17:40:00Z',
    backtestWindow: { startDate: '2026-09-28', endDate: '2026-11-22', folds: 8 },
    wape: 0.156,
    bias: 0.009,
    pinballLoss: 1.34,
    metricsDetail: {
      pinballP10: 0.84,
      pinballP50: 1.86,
      pinballP90: 1.32,
      coverage80: 0.812,
    },
    status: 'challenger',
    promotedAt: null,
    promotedBy: null,
  },
];

export const FIXTURE_BACKTEST_FOLDS: BacktestFoldResult[] = [
  { fold: 1, foldOriginDate: '2026-09-28', seasonalNaiveWape: 0.271, etsWape: 0.224, lgbmWape: 0.181, seasonalNaivePinball: 2.31, etsPinball: 1.88, lgbmPinball: 1.52, bias: 0.019, coverage80: 0.79 },
  { fold: 2, foldOriginDate: '2026-10-05', seasonalNaiveWape: 0.262, etsWape: 0.215, lgbmWape: 0.174, seasonalNaivePinball: 2.24, etsPinball: 1.83, lgbmPinball: 1.47, bias: 0.016, coverage80: 0.80 },
  { fold: 3, foldOriginDate: '2026-10-12', seasonalNaiveWape: 0.258, etsWape: 0.211, lgbmWape: 0.170, seasonalNaivePinball: 2.20, etsPinball: 1.81, lgbmPinball: 1.44, bias: 0.012, coverage80: 0.81 },
  { fold: 4, foldOriginDate: '2026-10-19', seasonalNaiveWape: 0.249, etsWape: 0.206, lgbmWape: 0.165, seasonalNaivePinball: 2.15, etsPinball: 1.77, lgbmPinball: 1.40, bias: 0.011, coverage80: 0.80 },
  { fold: 5, foldOriginDate: '2026-10-26', seasonalNaiveWape: 0.264, etsWape: 0.218, lgbmWape: 0.172, seasonalNaivePinball: 2.26, etsPinball: 1.84, lgbmPinball: 1.45, bias: 0.018, coverage80: 0.79 },
  { fold: 6, foldOriginDate: '2026-11-02', seasonalNaiveWape: 0.246, etsWape: 0.203, lgbmWape: 0.163, seasonalNaivePinball: 2.12, etsPinball: 1.74, lgbmPinball: 1.38, bias: 0.013, coverage80: 0.81 },
  { fold: 7, foldOriginDate: '2026-11-09', seasonalNaiveWape: 0.243, etsWape: 0.200, lgbmWape: 0.161, seasonalNaivePinball: 2.10, etsPinball: 1.73, lgbmPinball: 1.36, bias: 0.012, coverage80: 0.82 },
  { fold: 8, foldOriginDate: '2026-11-16', seasonalNaiveWape: 0.239, etsWape: 0.195, lgbmWape: 0.158, seasonalNaivePinball: 2.06, etsPinball: 1.70, lgbmPinball: 1.34, bias: 0.010, coverage80: 0.81 },
];

export const FIXTURE_DRIFT_SERIES: DriftPoint[] = FIXTURE_BACKTEST_FOLDS.map(
  (fold, idx) => ({
    fold: fold.fold,
    foldOriginDate: fold.foldOriginDate,
    bias: fold.bias,
    coverage80: fold.coverage80,
    psi: Number((0.04 + idx * 0.009 + (idx === 4 ? 0.032 : 0)).toFixed(3)),
  }),
);

export function generateSample90DayCsv(): string {
  const header = 'receipt_time_myt,outlet_code,item_sku,qty,unit_price_myr';
  const rows: string[] = [header];
  const sampleOutlets = ['BGS-01', 'GTN-02', 'SS2-05'];
  const sampleItems = [
    { sku: 'PST-KRP-01', price: '3.50', baseQty: 34 },
    { sku: 'TST-KYA-01', price: '4.80', baseQty: 42 },
    { sku: 'HOT-NLK-01', price: '7.50', baseQty: 28 },
    { sku: 'KPI-KPO-01', price: '3.40', baseQty: 58 },
  ];

  // 90 inclusive days ending on SAMPLE_BUSINESS_DATE (2026-08-29 .. 2026-11-26)
  for (let offset = -89; offset <= 0; offset++) {
    const dateStr = addDaysIso(SAMPLE_BUSINESS_DATE, offset);
    const outletCode = sampleOutlets[Math.abs(offset) % sampleOutlets.length];
    const hourSlots = ['08:00:00+08:00', '12:00:00+08:00'];

    for (let sIdx = 0; sIdx < sampleItems.length; sIdx++) {
      const itm = sampleItems[sIdx];
      const slot = hourSlots[(Math.abs(offset) + sIdx) % hourSlots.length];
      const qty = itm.baseQty + ((Math.abs(offset) * 3 + sIdx * 5) % 14);
      rows.push(`${dateStr}T${slot},${outletCode},${itm.sku},${qty},${itm.price}`);
    }
  }

  return rows.join('\n');
}

export function buildInitialPrepTasksForOutlet(
  outletId: string,
  items: MenuItem[] = FIXTURE_MENU_ITEMS,
  outlets: Outlet[] = FIXTURE_OUTLETS,
  modelVersionId = 'lgbm_q_v2.4.0',
): PrepTask[] {
  const outlet =
    outlets.find((o) => o.outletId === outletId) ?? outlets[0] ?? FIXTURE_OUTLETS[0];
  const keyHours = [6, 8, 12, 15];
  const tasks: PrepTask[] = [];

  for (const hour of keyHours) {
    for (const rawItem of items) {
      const item = resolveItemForOutlet(rawItem, outlet.outletId);
      if (!item.isActive) continue;
      const series = buildForecastSeries(
        outlet.outletId,
        item.itemId,
        1,
        items,
        outlets,
        SAMPLE_BUSINESS_DATE,
        modelVersionId,
      );
      const pt = series.find((p) => p.hour === hour);
      if (!pt || pt.recommendedPrepQty <= 0) continue;

      const isPreDawnDone = hour === 6 && outlet.outletId === 'out_bangsar_01';
      tasks.push({
        taskId: `tsk_${outlet.outletId}_${item.itemId}_${String(hour).padStart(2, '0')}`,
        outletId: outlet.outletId,
        itemId: item.itemId,
        itemName: item.name,
        station: item.station,
        hour,
        recommendedPrepQty: pt.recommendedPrepQty,
        p10: pt.p10,
        p50: pt.p50,
        p90: pt.p90,
        criticalRatio: item.criticalRatio,
        drivers: pt.drivers ?? ['Baseline Service'],
        status: isPreDawnDone ? 'completed' : 'pending',
        actualPreppedQty: isPreDawnDone ? pt.recommendedPrepQty : null,
        updatedAt: isPreDawnDone ? `${SAMPLE_BUSINESS_DATE}T05:12:00+08:00` : undefined,
      });
    }
  }

  return tasks;
}

export const FIXTURE_INITIAL_WASTE_LOGS: WasteLogEntry[] = [
  {
    wasteLogId: 'wst_01JDF92K',
    outletId: 'out_bangsar_01',
    itemId: 'itm_curry_puff',
    itemName: 'Curry Puff (Karipap)',
    station: 'Pastry Counter',
    businessDate: '2026-11-26',
    kg: 1.02,
    qtyUnits: 12,
    unitCostMyrSnapshot: 1.1,
    myrLoss: 13.2,
    reason: 'end_of_day_unsold',
    notes: 'Afternoon thunderstorm slowed walk-ins after 16:00 MYT',
    loggedAt: '2026-11-26T22:05:12+08:00',
  },
  {
    wasteLogId: 'wst_01JDF88A',
    outletId: 'out_bangsar_01',
    itemId: 'itm_egg_tart',
    itemName: 'Egg Tart (Dan Tat)',
    station: 'Pastry Counter',
    businessDate: '2026-11-25',
    kg: 0.6,
    qtyUnits: 8,
    unitCostMyrSnapshot: 1.45,
    myrLoss: 11.6,
    reason: 'end_of_day_unsold',
    loggedAt: '2026-11-25T22:02:40+08:00',
  },
  {
    wasteLogId: 'wst_01JDF77B',
    outletId: 'out_ss2_05',
    itemId: 'itm_nasi_lemak',
    itemName: 'Nasi Lemak Bungkus',
    station: 'Hot Kitchen',
    businessDate: '2026-11-25',
    kg: 1.92,
    qtyUnits: 6,
    unitCostMyrSnapshot: 2.8,
    myrLoss: 16.8,
    reason: 'over_prepped',
    loggedAt: '2026-11-25T21:58:10+08:00',
  },
  {
    wasteLogId: 'wst_01JDF65C',
    outletId: 'out_gtown_02',
    itemId: 'itm_kaya_toast',
    itemName: 'Kaya Butter Toast',
    station: 'Toast & Egg',
    businessDate: '2026-11-24',
    kg: 0.84,
    qtyUnits: 6,
    unitCostMyrSnapshot: 1.3,
    myrLoss: 7.8,
    reason: 'burnt_spoiled',
    loggedAt: '2026-11-24T15:20:00+08:00',
  },
];

export const FIXTURE_TEAM_MEMBERS: TeamMember[] = [
  {
    userId: 'usr_sup_ali',
    name: 'Ali Rahman',
    email: 'ali@kopikawan.my',
    role: 'supervisor',
    assignedOutlets: ['out_bangsar_01', 'out_ss2_05'],
  },
  {
    userId: 'usr_hq_mei',
    name: 'Mei Ling Tan',
    email: 'meiling@kopikawan.my',
    role: 'hq_ops',
    assignedOutlets: FIXTURE_OUTLETS.map((o) => o.outletId),
  },
  {
    userId: 'usr_ds_admin',
    name: 'Farid Hakim',
    email: 'farid@kopikawan.my',
    role: 'ds_admin',
    assignedOutlets: FIXTURE_OUTLETS.map((o) => o.outletId),
  },
];

export function getDefaultOnboardingState(): OnboardingState {
  return {
    chainId: 'chn_kopi_kawan',
    signedInRole: 'hq_ops',
    signedInEmail: 'meiling@kopikawan.my',
    signedInAtMyt: `${SAMPLE_BUSINESS_DATE}T08:00:00+08:00`,
    chainName: 'Kopi Kawan Malaysia Sdn Bhd',
    connectionMode: 'csv',
    posProvider: 'storehub',
    posWebhookUrl: 'https://api.sisa.my/v1/ingest/pos-webhook/chn_kopi_kawan',
    posConnectedAtMyt: null,
    uploadedFileName: null,
    csvHeaders: [],
    csvPreviewRows: [],
    columnMapping: {
      timestamp: 'receipt_time_myt',
      outlet: 'outlet_code',
      sku: 'item_sku',
      units_sold: 'qty',
      price: 'unit_price_myr',
    },
    dataQualityReport: null,
    completedAtMyt: null,
  };
}

export function getDefaultTodayPrepState(): TodayPrepPersistedState {
  const tasksByOutlet: Record<string, PrepTask[]> = {};
  for (const outlet of FIXTURE_OUTLETS) {
    if (!isSafeIdentifierKey(outlet.outletId)) continue;
    Object.defineProperty(tasksByOutlet, outlet.outletId, {
      value: buildInitialPrepTasksForOutlet(outlet.outletId),
      enumerable: true,
      writable: true,
      configurable: true,
    });
  }
  return {
    selectedOutletId: 'out_bangsar_01',
    businessDate: SAMPLE_BUSINESS_DATE,
    simulateFallback: false,
    tasksByOutlet,
    pendingMutations: [],
    lastSyncedAtMyt: `${SAMPLE_BUSINESS_DATE}T05:02:00+08:00`,
  };
}

export function getDefaultSettingsState(): SettingsPersistedState {
  return {
    outlets: FIXTURE_OUTLETS,
    items: FIXTURE_MENU_ITEMS,
    teamMembers: FIXTURE_TEAM_MEMBERS,
    updatedAtMyt: '2026-11-26T01:00:00+08:00',
  };
}

export function getDefaultModelChampionState(): ModelChampionPersistedState {
  return {
    championModelId: 'lgbm_q_v2.4.0',
    versions: FIXTURE_MODEL_VERSIONS,
    promotedHistory: [
      {
        modelVersionId: 'lgbm_q_v2.4.0',
        promotedAtMyt: '2026-11-24T02:10:00+08:00',
        promotedBy: 'usr_ds_admin',
      },
    ],
  };
}
