export type WeekendPattern = 'SAT_SUN' | 'FRI_SAT';
export type SchoolGroup = 'A' | 'B';
export type HalalStatus = 'halal_certified' | 'muslim_friendly' | 'non_halal';
export type PosProvider = 'storehub' | 'feedme' | 'qashier' | 'loyverse' | 'csv';
export type MenuItemUnit = 'pcs' | 'cups' | 'portions' | 'bowls';
export type PrepTaskStatus = 'pending' | 'completed' | 'skipped';
export type WasteReason =
  | 'end_of_day_unsold'
  | 'burnt_spoiled'
  | 'over_prepped'
  | 'quality_reject'
  | 'other';
export type ModelAlgorithm = 'seasonal_naive' | 'ets' | 'lgbm_quantile';
export type ModelStatus = 'champion' | 'challenger' | 'archived';
export type FreshnessStatus =
  | 'READY'
  | 'FALLBACK_PRIOR_HORIZON'
  | 'FALLBACK_SHIFTED_DAY'
  | 'CLIENT_OFFLINE_CACHE';
export type UserRole = 'supervisor' | 'hq_ops' | 'ds_admin';

export interface OutletLocation {
  lat: number;
  lon: number;
  weatherGridId: string;
}

export interface OperatingHours {
  openHour: number;
  closeHour: number;
  is24h: boolean;
}

export interface Outlet {
  outletId: string;
  chainId: string;
  code: string;
  name: string;
  state: string;
  weekendPattern: WeekendPattern;
  schoolGroup: SchoolGroup;
  timezone: 'Asia/Kuala_Lumpur';
  businessDayCutoffHour: 0 | 4;
  halalStatus: HalalStatus;
  operatingHours: OperatingHours;
  location?: OutletLocation;
  stations: string[];
  posProvider: PosProvider;
  isActive: boolean;
  createdAt?: string;
  updatedAt: string;
}

export interface OutletItemOverride {
  sellingPriceMyr?: number;
  unitCostMyr?: number;
  disposalCostMyr?: number;
  salvageValueMyr?: number;
  marginCuMyr?: number;
  wasteCostCoMyr?: number;
  criticalRatio?: number;
  batchSize?: number;
  isActive?: boolean;
}

export interface MenuItem {
  itemId: string;
  chainId: string;
  skuCode: string;
  name: string;
  category: string;
  station: string;
  unit: MenuItemUnit;
  unitWeightKg: number;
  batchSize: number;
  shelfLifeHours: number;
  unitCostMyr: number;
  sellingPriceMyr: number;
  disposalCostMyr: number;
  salvageValueMyr: number;
  marginCuMyr: number;
  wasteCostCoMyr: number;
  criticalRatio: number;
  posAliases: string[];
  outletOverrides: Record<string, OutletItemOverride>;
  isActive: boolean;
  updatedAt: string;
}

export interface HourlyForecastPoint {
  hour: number;
  tsMyt: string;
  p10: number;
  p50: number;
  p90: number;
  actual: number | null;
  lastWeekActual: number | null;
  recommendedPrepQty: number;
  drivers?: string[];
}

export interface PrepTask {
  taskId: string;
  outletId: string;
  itemId: string;
  itemName: string;
  station: string;
  hour: number;
  recommendedPrepQty: number;
  p10: number;
  p50: number;
  p90: number;
  criticalRatio: number;
  drivers: string[];
  status: PrepTaskStatus;
  actualPreppedQty: number | null;
  updatedAt?: string;
  idempotencyKey?: string;
}

export interface WasteLogEntry {
  wasteLogId: string;
  outletId: string;
  itemId: string;
  itemName?: string;
  station?: string;
  businessDate: string;
  kg: number;
  qtyUnits: number;
  unitCostMyrSnapshot?: number;
  myrLoss: number;
  reason: WasteReason;
  notes?: string;
  loggedAt: string;
  idempotencyKey?: string;
}

export interface BacktestWindow {
  startDate: string;
  endDate: string;
  folds: number;
}

export interface ModelMetricsDetail {
  pinballP10: number;
  pinballP50: number;
  pinballP90: number;
  coverage80: number;
}

export interface ModelVersion {
  modelVersionId: string;
  chainId: string;
  name: string;
  algorithm: ModelAlgorithm;
  mlflowRunId: string;
  artifactUri: string;
  featureSchemaVersion: string;
  trainedAt: string;
  backtestWindow: BacktestWindow;
  wape: number;
  bias: number;
  pinballLoss: number;
  metricsDetail: ModelMetricsDetail;
  status: ModelStatus;
  promotedAt: string | null;
  promotedBy: string | null;
}

export interface BacktestFoldResult {
  fold: number;
  foldOriginDate: string;
  seasonalNaiveWape: number;
  etsWape: number;
  lgbmWape: number;
  seasonalNaivePinball: number;
  etsPinball: number;
  lgbmPinball: number;
  bias: number;
  coverage80: number;
}

export type CanonicalCsvField = 'timestamp' | 'outlet' | 'sku' | 'units_sold' | 'price';

export interface DriftPoint {
  fold: number;
  foldOriginDate: string;
  bias: number;
  coverage80: number;
  psi: number;
}

export interface DataQualityReport {
  totalRows: number;
  validRows: number;
  invalidRows: number;
  duplicateRows: number;
  dateSpanDays: number;
  timezoneAssumed: 'Asia/Kuala_Lumpur' | 'naive_tz_assumed_myt';
  unmappedSkus: string[];
  posProvider?: PosProvider;
  columnMapping: Record<string, string>;
  invalidReasons?: {
    badDates: number;
    badQuantities: number;
    badPrices: number;
    missingRequiredValues: number;
  };
  warnings?: string[];
  errors?: string[];
  mappedOutlets?: string[];
  minDateMyt?: string | null;
  maxDateMyt?: string | null;
  totalUnitsSold?: number;
  totalRevenueMyr?: number;
  isReadyToComplete?: boolean;
}

export interface FreshnessBanner {
  severity: 'warning' | 'info';
  title: string;
  message: string;
}

export interface FreshnessMeta {
  status: FreshnessStatus;
  sourceRunDate: string;
  generatedAtMyt: string;
  banner: FreshnessBanner | null;
}

export interface PageInfo {
  nextCursor: string | null;
  hasMore: boolean;
  limit: number;
}

export interface PaginatedResponse<T> {
  items: T[];
  pageInfo: PageInfo;
}

export interface PrepTodayResponse {
  outletId: string;
  businessDate: string;
  timezone: 'Asia/Kuala_Lumpur';
  modelVersionId: string;
  isFallback: boolean;
  freshness: FreshnessMeta;
  tasks: PrepTask[];
}

export interface ForecastSeriesResponse {
  outletId: string;
  itemId: string;
  timezone: 'Asia/Kuala_Lumpur';
  modelVersionId: string;
  criticalRatio: number;
  isFallback: boolean;
  freshness: FreshnessMeta;
  points: HourlyForecastPoint[];
}

export interface PendingMutation {
  idempotencyKey: string;
  endpoint: string;
  payload: unknown;
  createdAtMyt: string;
}

export interface OnboardingState {
  chainId?: string;
  signedInRole: UserRole;
  signedInEmail?: string;
  signedInAtMyt?: string | null;
  chainName: string;
  connectionMode: 'pos' | 'csv';
  posProvider: PosProvider;
  posWebhookUrl?: string;
  posConnectedAtMyt?: string | null;
  uploadedFileName?: string | null;
  csvHeaders?: string[];
  csvPreviewRows?: string[][];
  columnMapping: Record<string, string>;
  dataQualityReport: DataQualityReport | null;
  completedAtMyt: string | null;
}

export interface TodayPrepPersistedState {
  selectedOutletId: string;
  businessDate: string;
  simulateFallback: boolean;
  tasksByOutlet: Record<string, PrepTask[]>;
  pendingMutations: PendingMutation[];
  lastSyncedAtMyt: string;
}

export interface TeamMember {
  userId: string;
  name: string;
  email: string;
  role: UserRole;
  assignedOutlets: string[];
}

export interface SettingsPersistedState {
  outlets: Outlet[];
  items: MenuItem[];
  teamMembers: TeamMember[];
  updatedAtMyt: string;
}

export interface ModelChampionPersistedState {
  championModelId: string;
  versions: ModelVersion[];
  promotedHistory: Array<{
    modelVersionId: string;
    promotedAtMyt: string;
    promotedBy: string;
  }>;
}

// --- M4 API DTO Contracts (matching FastAPI /v1 schemas) ---

export interface HealthzResponse {
  status: string;
  mongo: string;
  redis: string;
  mlflow: string;
  timezone: string;
}

export interface PosWebhookErrorItem {
  index: number;
  reason: string;
  posTxId: string | null;
}

export interface PosWebhookResponse {
  acceptedCount: number;
  deduplicatedCount: number;
  rejectedCount: number;
  errors: PosWebhookErrorItem[];
}

export interface PromotionGateDetail {
  gateId: string;
  label: string;
  passed: boolean;
  detail: string;
}

export interface ModelComparisonSummary {
  modelVersionId: string;
  name: string;
  algorithm: ModelAlgorithm;
  status: ModelStatus;
  wape: number;
  bias: number;
  pinballLoss: number;
  coverage80: number;
}

export interface ModelsListResponse {
  championModelId: string;
  versions: ModelVersion[];
}

export interface ModelBacktestsResponse {
  modelVersionId: string;
  folds: BacktestFoldResult[];
  drift: DriftPoint[];
  comparison: ModelComparisonSummary[];
}

export interface BacktestTriggerResponse {
  status: 'queued' | 'completed';
  jobId: string;
  championModelId: string | null;
}

export interface PublicModelCardResponse {
  champion: ModelVersion;
  versions: ModelVersion[];
  folds: BacktestFoldResult[];
  drift: DriftPoint[];
}

export interface WasteReasonSummary {
  reason: WasteReason;
  label: string;
  kg: number;
  myrLoss: number;
  entryCount: number;
}

export interface WasteDaySummary {
  businessDate: string;
  kg: number;
  myrLoss: number;
  entryCount: number;
}

export interface WasteSummaryResponse {
  outletId: string | null;
  days: number;
  startDate: string;
  endDate: string;
  totalKg: number;
  totalMyrLoss: number;
  estimatedSavingsMyr: number;
  avoidedStockoutCount: number;
  entryCount: number;
  topReason: WasteReason | null;
  byReason: WasteReasonSummary[];
  byDay: WasteDaySummary[];
}

export interface ForecastGridRow {
  outletId: string;
  outletCode: string;
  itemId: string;
  itemName: string;
  skuCode: string;
  station: string;
  unit: MenuItemUnit;
  targetDate: string;
  modelVersionId: string;
  criticalRatio: number;
  hour: number;
  tsMyt: string;
  p10: number;
  p50: number;
  p90: number;
  actual: number | null;
  lastWeekActual: number | null;
  recommendedPrepQty: number;
  drivers?: string[];
}
