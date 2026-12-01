export const STORAGE_KEYS = {
  ONBOARDING_STATE: 'sisa:onboarding-state',
  TODAY_PREP_STATE: 'sisa:today-prep-state',
  WASTE_LOGS: 'sisa:waste-logs',
  MODEL_CHAMPION: 'sisa:model-champion',
  SETTINGS: 'sisa:settings',
} as const;

export type SisaStorageKey = (typeof STORAGE_KEYS)[keyof typeof STORAGE_KEYS];

const RESERVED_PROTOTYPE_KEYS = new Set([
  '__proto__',
  'constructor',
  'prototype',
  'toString',
  'valueOf',
  'hasOwnProperty',
  'isPrototypeOf',
  'propertyIsEnumerable',
  'toLocaleString',
]);

export function isSafeIdentifierKey(key: unknown): key is string {
  return (
    typeof key === 'string' &&
    key.trim().length > 0 &&
    !RESERVED_PROTOTYPE_KEYS.has(key) &&
    !Object.prototype.hasOwnProperty.call(Object.prototype, key)
  );
}

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === 'object' && val !== null && !Array.isArray(val);
}

function isFiniteNumber(val: unknown): val is number {
  return typeof val === 'number' && Number.isFinite(val);
}

function isStringArray(val: unknown): val is string[] {
  return Array.isArray(val) && val.every((item) => typeof item === 'string');
}

function isStringRecord(val: unknown): val is Record<string, string> {
  if (!isPlainObject(val)) return false;
  return Object.getOwnPropertyNames(val).every(
    (k) => isSafeIdentifierKey(k) && typeof val[k] === 'string',
  );
}

function isOptionalString(val: unknown): boolean {
  return val === undefined || typeof val === 'string';
}

function isOptionalNullableString(val: unknown): boolean {
  return val === undefined || val === null || typeof val === 'string';
}

function isOptionalFiniteNumber(val: unknown): boolean {
  return val === undefined || isFiniteNumber(val);
}

function isValidOutletOverride(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  return (
    isOptionalFiniteNumber(val.sellingPriceMyr) &&
    isOptionalFiniteNumber(val.unitCostMyr) &&
    isOptionalFiniteNumber(val.disposalCostMyr) &&
    isOptionalFiniteNumber(val.salvageValueMyr) &&
    isOptionalFiniteNumber(val.marginCuMyr) &&
    isOptionalFiniteNumber(val.wasteCostCoMyr) &&
    isOptionalFiniteNumber(val.criticalRatio) &&
    isOptionalFiniteNumber(val.batchSize) &&
    (val.isActive === undefined || typeof val.isActive === 'boolean')
  );
}

function isValidOnboardingState(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  if (val.chainId !== undefined && !isSafeIdentifierKey(val.chainId)) return false;
  if (
    val.signedInRole !== 'supervisor' &&
    val.signedInRole !== 'hq_ops' &&
    val.signedInRole !== 'ds_admin'
  ) {
    return false;
  }
  if (!isOptionalString(val.signedInEmail)) return false;
  if (!isOptionalNullableString(val.signedInAtMyt)) return false;
  if (typeof val.chainName !== 'string') return false;
  if (val.connectionMode !== 'pos' && val.connectionMode !== 'csv') return false;
  if (typeof val.posProvider !== 'string') return false;
  if (!isOptionalString(val.posWebhookUrl)) return false;
  if (!isOptionalNullableString(val.posConnectedAtMyt)) return false;
  if (!isOptionalNullableString(val.uploadedFileName)) return false;
  if (!isStringRecord(val.columnMapping)) return false;
  if (!isOptionalNullableString(val.completedAtMyt)) return false;

  if (val.csvHeaders !== undefined && !isStringArray(val.csvHeaders)) {
    return false;
  }
  if (
    val.csvPreviewRows !== undefined &&
    (!Array.isArray(val.csvPreviewRows) || !val.csvPreviewRows.every(isStringArray))
  ) {
    return false;
  }
  if (val.dataQualityReport !== null) {
    if (!isPlainObject(val.dataQualityReport)) return false;
    const r = val.dataQualityReport;
    if (
      !isFiniteNumber(r.totalRows) ||
      !isFiniteNumber(r.validRows) ||
      !isFiniteNumber(r.invalidRows) ||
      !isFiniteNumber(r.duplicateRows) ||
      !isFiniteNumber(r.dateSpanDays) ||
      (r.timezoneAssumed !== 'Asia/Kuala_Lumpur' &&
        r.timezoneAssumed !== 'naive_tz_assumed_myt') ||
      !isStringArray(r.unmappedSkus) ||
      !isStringRecord(r.columnMapping) ||
      (r.posProvider !== undefined && typeof r.posProvider !== 'string') ||
      (r.errors !== undefined && !isStringArray(r.errors)) ||
      (r.warnings !== undefined && !isStringArray(r.warnings)) ||
      (r.mappedOutlets !== undefined && !isStringArray(r.mappedOutlets)) ||
      !isOptionalNullableString(r.minDateMyt) ||
      !isOptionalNullableString(r.maxDateMyt) ||
      !isOptionalFiniteNumber(r.totalUnitsSold) ||
      !isOptionalFiniteNumber(r.totalRevenueMyr) ||
      (r.isReadyToComplete !== undefined && typeof r.isReadyToComplete !== 'boolean')
    ) {
      return false;
    }
    if (r.invalidReasons !== undefined) {
      if (
        !isPlainObject(r.invalidReasons) ||
        !isFiniteNumber(r.invalidReasons.badDates) ||
        !isFiniteNumber(r.invalidReasons.badQuantities) ||
        !isFiniteNumber(r.invalidReasons.badPrices) ||
        !isFiniteNumber(r.invalidReasons.missingRequiredValues)
      ) {
        return false;
      }
    }
  }
  return true;
}

function isValidPrepTask(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  return (
    typeof val.taskId === 'string' &&
    isSafeIdentifierKey(val.outletId) &&
    isSafeIdentifierKey(val.itemId) &&
    typeof val.itemName === 'string' &&
    typeof val.station === 'string' &&
    isFiniteNumber(val.hour) &&
    isFiniteNumber(val.recommendedPrepQty) &&
    isFiniteNumber(val.p10) &&
    isFiniteNumber(val.p50) &&
    isFiniteNumber(val.p90) &&
    isFiniteNumber(val.criticalRatio) &&
    isStringArray(val.drivers) &&
    (val.status === 'pending' || val.status === 'completed' || val.status === 'skipped') &&
    (val.actualPreppedQty === null || isFiniteNumber(val.actualPreppedQty)) &&
    isOptionalString(val.updatedAt) &&
    isOptionalString(val.idempotencyKey)
  );
}

function isValidPendingMutation(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  return (
    typeof val.idempotencyKey === 'string' &&
    typeof val.endpoint === 'string' &&
    'payload' in val &&
    typeof val.createdAtMyt === 'string'
  );
}

function isValidTodayPrepState(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  if (
    !isSafeIdentifierKey(val.selectedOutletId) ||
    typeof val.businessDate !== 'string' ||
    typeof val.simulateFallback !== 'boolean' ||
    !isPlainObject(val.tasksByOutlet) ||
    !Array.isArray(val.pendingMutations) ||
    !val.pendingMutations.every(isValidPendingMutation) ||
    typeof val.lastSyncedAtMyt !== 'string'
  ) {
    return false;
  }
  const tasksMap = val.tasksByOutlet as Record<string, unknown>;
  return Object.getOwnPropertyNames(tasksMap).every(
    (outletKey) =>
      isSafeIdentifierKey(outletKey) &&
      Array.isArray(tasksMap[outletKey]) &&
      tasksMap[outletKey].every(isValidPrepTask),
  );
}

const VALID_WASTE_REASONS = new Set([
  'end_of_day_unsold',
  'burnt_spoiled',
  'over_prepped',
  'quality_reject',
  'other',
]);

function isValidWasteLogsState(val: unknown): boolean {
  if (!Array.isArray(val)) return false;
  return val.every(
    (e) =>
      isPlainObject(e) &&
      typeof e.wasteLogId === 'string' &&
      isSafeIdentifierKey(e.outletId) &&
      isSafeIdentifierKey(e.itemId) &&
      isOptionalString(e.itemName) &&
      isOptionalString(e.station) &&
      typeof e.businessDate === 'string' &&
      isFiniteNumber(e.kg) &&
      isFiniteNumber(e.qtyUnits) &&
      isOptionalFiniteNumber(e.unitCostMyrSnapshot) &&
      isFiniteNumber(e.myrLoss) &&
      typeof e.reason === 'string' &&
      VALID_WASTE_REASONS.has(e.reason) &&
      isOptionalString(e.notes) &&
      typeof e.loggedAt === 'string' &&
      isOptionalString(e.loggedBy) &&
      isOptionalString(e.idempotencyKey),
  );
}

function isValidModelChampionState(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  if (
    typeof val.championModelId !== 'string' ||
    val.championModelId.length === 0 ||
    !Array.isArray(val.versions) ||
    val.versions.length === 0 ||
    !Array.isArray(val.promotedHistory)
  ) {
    return false;
  }
  const historyOk = val.promotedHistory.every(
    (h) =>
      isPlainObject(h) &&
      typeof h.modelVersionId === 'string' &&
      typeof h.promotedAtMyt === 'string' &&
      typeof h.promotedBy === 'string',
  );
  if (!historyOk) return false;

  return val.versions.every(
    (m) =>
      isPlainObject(m) &&
      typeof m.modelVersionId === 'string' &&
      typeof m.chainId === 'string' &&
      typeof m.name === 'string' &&
      (m.algorithm === 'seasonal_naive' ||
        m.algorithm === 'ets' ||
        m.algorithm === 'lgbm_quantile') &&
      typeof m.mlflowRunId === 'string' &&
      typeof m.artifactUri === 'string' &&
      typeof m.featureSchemaVersion === 'string' &&
      typeof m.trainedAt === 'string' &&
      isPlainObject(m.backtestWindow) &&
      typeof m.backtestWindow.startDate === 'string' &&
      typeof m.backtestWindow.endDate === 'string' &&
      isFiniteNumber(m.backtestWindow.folds) &&
      isFiniteNumber(m.wape) &&
      isFiniteNumber(m.bias) &&
      isFiniteNumber(m.pinballLoss) &&
      isPlainObject(m.metricsDetail) &&
      isFiniteNumber(m.metricsDetail.pinballP10) &&
      isFiniteNumber(m.metricsDetail.pinballP50) &&
      isFiniteNumber(m.metricsDetail.pinballP90) &&
      isFiniteNumber(m.metricsDetail.coverage80) &&
      (m.status === 'champion' || m.status === 'challenger' || m.status === 'archived') &&
      (m.promotedAt === null || typeof m.promotedAt === 'string') &&
      (m.promotedBy === null || typeof m.promotedBy === 'string'),
  );
}

function isValidSettingsState(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  if (
    !Array.isArray(val.outlets) ||
    val.outlets.length === 0 ||
    !Array.isArray(val.items) ||
    val.items.length === 0 ||
    !Array.isArray(val.teamMembers) ||
    typeof val.updatedAtMyt !== 'string'
  ) {
    return false;
  }
  const outletsOk = val.outlets.every(
    (o) =>
      isPlainObject(o) &&
      isSafeIdentifierKey(o.outletId) &&
      typeof o.chainId === 'string' &&
      typeof o.name === 'string' &&
      typeof o.code === 'string' &&
      typeof o.state === 'string' &&
      (o.weekendPattern === 'SAT_SUN' || o.weekendPattern === 'FRI_SAT') &&
      (o.schoolGroup === 'A' || o.schoolGroup === 'B') &&
      typeof o.posProvider === 'string' &&
      typeof o.isActive === 'boolean' &&
      isStringArray(o.stations) &&
      isPlainObject(o.operatingHours) &&
      isFiniteNumber(o.operatingHours.openHour) &&
      isFiniteNumber(o.operatingHours.closeHour) &&
      typeof o.operatingHours.is24h === 'boolean' &&
      (o.location === undefined ||
        (isPlainObject(o.location) &&
          isFiniteNumber(o.location.lat) &&
          isFiniteNumber(o.location.lon) &&
          typeof o.location.weatherGridId === 'string')) &&
      typeof o.updatedAt === 'string',
  );
  if (!outletsOk) return false;

  const itemsOk = val.items.every(
    (it) =>
      isPlainObject(it) &&
      isSafeIdentifierKey(it.itemId) &&
      typeof it.chainId === 'string' &&
      typeof it.skuCode === 'string' &&
      typeof it.name === 'string' &&
      typeof it.category === 'string' &&
      typeof it.station === 'string' &&
      typeof it.unit === 'string' &&
      isFiniteNumber(it.unitWeightKg) &&
      isFiniteNumber(it.batchSize) &&
      isFiniteNumber(it.shelfLifeHours) &&
      isFiniteNumber(it.unitCostMyr) &&
      isFiniteNumber(it.sellingPriceMyr) &&
      isFiniteNumber(it.disposalCostMyr) &&
      isFiniteNumber(it.salvageValueMyr) &&
      isFiniteNumber(it.marginCuMyr) &&
      isFiniteNumber(it.wasteCostCoMyr) &&
      isFiniteNumber(it.criticalRatio) &&
      isStringArray(it.posAliases) &&
      isPlainObject(it.outletOverrides) &&
      Object.getOwnPropertyNames(it.outletOverrides).every(
        (overrideKey) =>
          isSafeIdentifierKey(overrideKey) &&
          isValidOutletOverride(
            (it.outletOverrides as Record<string, unknown>)[overrideKey],
          ),
      ) &&
      typeof it.isActive === 'boolean' &&
      typeof it.updatedAt === 'string',
  );
  if (!itemsOk) return false;

  return val.teamMembers.every(
    (m) =>
      isPlainObject(m) &&
      typeof m.userId === 'string' &&
      typeof m.name === 'string' &&
      typeof m.email === 'string' &&
      (m.role === 'supervisor' || m.role === 'hq_ops' || m.role === 'ds_admin') &&
      isStringArray(m.assignedOutlets),
  );
}

export function isValidStorageShape(key: SisaStorageKey, value: unknown): boolean {
  switch (key) {
    case STORAGE_KEYS.ONBOARDING_STATE:
      return isValidOnboardingState(value);
    case STORAGE_KEYS.TODAY_PREP_STATE:
      return isValidTodayPrepState(value);
    case STORAGE_KEYS.WASTE_LOGS:
      return isValidWasteLogsState(value);
    case STORAGE_KEYS.MODEL_CHAMPION:
      return isValidModelChampionState(value);
    case STORAGE_KEYS.SETTINGS:
      return isValidSettingsState(value);
    default:
      return value !== null && value !== undefined;
  }
}

const IDB_NAME = 'sisa-offline-db';
const IDB_STORE = 'kv';
const IDB_VERSION = 1;

function canUseLocalStorage(): boolean {
  try {
    return typeof window !== 'undefined' && typeof window.localStorage !== 'undefined';
  } catch {
    return false;
  }
}

function mirrorToIndexedDb(key: string, value: unknown): void {
  if (typeof indexedDB === 'undefined') return;
  try {
    const req = indexedDB.open(IDB_NAME, IDB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(IDB_STORE)) {
        db.createObjectStore(IDB_STORE);
      }
    };
    req.onsuccess = () => {
      try {
        const db = req.result;
        const tx = db.transaction(IDB_STORE, 'readwrite');
        const store = tx.objectStore(IDB_STORE);
        store.put(value, key);
        tx.oncomplete = () => db.close();
        tx.onerror = () => db.close();
      } catch {
        // Ignore IndexedDB mirror failures; localStorage remains authoritative sync source
      }
    };
  } catch {
    // Ignore IndexedDB open errors in restricted/private contexts
  }
}

function deleteFromIndexedDb(key: string): void {
  if (typeof indexedDB === 'undefined') return;
  try {
    const req = indexedDB.open(IDB_NAME, IDB_VERSION);
    req.onsuccess = () => {
      try {
        const db = req.result;
        if (!db.objectStoreNames.contains(IDB_STORE)) {
          db.close();
          return;
        }
        const tx = db.transaction(IDB_STORE, 'readwrite');
        tx.objectStore(IDB_STORE).delete(key);
        tx.oncomplete = () => db.close();
        tx.onerror = () => db.close();
      } catch {
        // Ignore
      }
    };
  } catch {
    // Ignore
  }
}

export function readStorage<T>(key: SisaStorageKey, fallback: T): T {
  if (!canUseLocalStorage()) {
    return fallback;
  }
  try {
    const raw = window.localStorage.getItem(key);
    if (raw === null || raw.trim() === '') {
      return fallback;
    }
    const parsed = JSON.parse(raw) as unknown;
    if (parsed === null || parsed === undefined || !isValidStorageShape(key, parsed)) {
      try {
        window.localStorage.removeItem(key);
      } catch {
        // Ignore storage removal errors
      }
      return fallback;
    }
    return parsed as T;
  } catch {
    // Corrupt JSON recovery: clear malformed payload and return safe default
    try {
      window.localStorage.removeItem(key);
    } catch {
      // Ignore storage removal errors
    }
    return fallback;
  }
}

export function writeStorage<T>(key: SisaStorageKey, value: T): T {
  if (canUseLocalStorage()) {
    try {
      window.localStorage.setItem(key, JSON.stringify(value));
    } catch {
      // Quota exceeded or restricted storage
    }
  }
  mirrorToIndexedDb(key, value);
  return value;
}

export function updateStorage<T>(
  key: SisaStorageKey,
  fallback: T,
  updater: (current: T) => T,
): T {
  const current = readStorage<T>(key, fallback);
  const next = updater(current);
  return writeStorage<T>(key, next);
}

export function removeStorage(key: SisaStorageKey): void {
  if (canUseLocalStorage()) {
    try {
      window.localStorage.removeItem(key);
    } catch {
      // Ignore
    }
  }
  deleteFromIndexedDb(key);
}

export function resetAllSisaStorage(): void {
  Object.values(STORAGE_KEYS).forEach((key) => {
    removeStorage(key);
  });
}
