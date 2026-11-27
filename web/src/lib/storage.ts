export const STORAGE_KEYS = {
  ONBOARDING_STATE: 'sisa:onboarding-state',
  TODAY_PREP_STATE: 'sisa:today-prep-state',
  WASTE_LOGS: 'sisa:waste-logs',
  MODEL_CHAMPION: 'sisa:model-champion',
  SETTINGS: 'sisa:settings',
} as const;

export type SisaStorageKey = (typeof STORAGE_KEYS)[keyof typeof STORAGE_KEYS];

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === 'object' && val !== null && !Array.isArray(val);
}

function isFiniteNumber(val: unknown): val is number {
  return typeof val === 'number' && Number.isFinite(val);
}

function isValidOnboardingState(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  if (
    val.signedInRole !== 'supervisor' &&
    val.signedInRole !== 'hq_ops' &&
    val.signedInRole !== 'ds_admin'
  ) {
    return false;
  }
  if (typeof val.chainName !== 'string') return false;
  if (val.connectionMode !== 'pos' && val.connectionMode !== 'csv') return false;
  if (typeof val.posProvider !== 'string') return false;
  if (!isPlainObject(val.columnMapping)) return false;

  if (
    val.csvHeaders !== undefined &&
    (!Array.isArray(val.csvHeaders) || !val.csvHeaders.every((h) => typeof h === 'string'))
  ) {
    return false;
  }
  if (
    val.csvPreviewRows !== undefined &&
    (!Array.isArray(val.csvPreviewRows) ||
      !val.csvPreviewRows.every(
        (r) => Array.isArray(r) && r.every((c) => typeof c === 'string'),
      ))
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
      !Array.isArray(r.unmappedSkus) ||
      !isPlainObject(r.columnMapping)
    ) {
      return false;
    }
  }
  return true;
}

function isValidPrepTask(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  return (
    typeof val.taskId === 'string' &&
    typeof val.outletId === 'string' &&
    typeof val.itemId === 'string' &&
    typeof val.itemName === 'string' &&
    typeof val.station === 'string' &&
    isFiniteNumber(val.hour) &&
    isFiniteNumber(val.recommendedPrepQty) &&
    isFiniteNumber(val.p10) &&
    isFiniteNumber(val.p50) &&
    isFiniteNumber(val.p90) &&
    isFiniteNumber(val.criticalRatio) &&
    Array.isArray(val.drivers) &&
    typeof val.status === 'string'
  );
}

function isValidTodayPrepState(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  if (
    typeof val.selectedOutletId !== 'string' ||
    typeof val.businessDate !== 'string' ||
    typeof val.simulateFallback !== 'boolean' ||
    !isPlainObject(val.tasksByOutlet) ||
    !Array.isArray(val.pendingMutations) ||
    typeof val.lastSyncedAtMyt !== 'string'
  ) {
    return false;
  }
  return Object.values(val.tasksByOutlet).every(
    (list) => Array.isArray(list) && list.every(isValidPrepTask),
  );
}

function isValidWasteLogsState(val: unknown): boolean {
  if (!Array.isArray(val)) return false;
  return val.every(
    (e) =>
      isPlainObject(e) &&
      typeof e.wasteLogId === 'string' &&
      typeof e.outletId === 'string' &&
      typeof e.itemId === 'string' &&
      typeof e.businessDate === 'string' &&
      isFiniteNumber(e.kg) &&
      isFiniteNumber(e.qtyUnits) &&
      isFiniteNumber(e.myrLoss) &&
      typeof e.reason === 'string' &&
      typeof e.loggedAt === 'string',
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
  return val.versions.every(
    (m) =>
      isPlainObject(m) &&
      typeof m.modelVersionId === 'string' &&
      typeof m.name === 'string' &&
      typeof m.algorithm === 'string' &&
      isFiniteNumber(m.wape) &&
      isFiniteNumber(m.bias) &&
      isFiniteNumber(m.pinballLoss) &&
      isPlainObject(m.metricsDetail) &&
      isFiniteNumber(m.metricsDetail.coverage80) &&
      typeof m.status === 'string',
  );
}

function isValidSettingsState(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  if (
    !Array.isArray(val.outlets) ||
    val.outlets.length === 0 ||
    !Array.isArray(val.items) ||
    val.items.length === 0 ||
    !Array.isArray(val.teamMembers)
  ) {
    return false;
  }
  const outletsOk = val.outlets.every(
    (o) =>
      isPlainObject(o) &&
      typeof o.outletId === 'string' &&
      typeof o.name === 'string' &&
      typeof o.code === 'string' &&
      typeof o.state === 'string' &&
      typeof o.weekendPattern === 'string' &&
      typeof o.schoolGroup === 'string',
  );
  if (!outletsOk) return false;

  const itemsOk = val.items.every(
    (it) =>
      isPlainObject(it) &&
      typeof it.itemId === 'string' &&
      typeof it.skuCode === 'string' &&
      typeof it.name === 'string' &&
      typeof it.station === 'string' &&
      typeof it.unit === 'string' &&
      isFiniteNumber(it.unitWeightKg) &&
      isFiniteNumber(it.batchSize) &&
      isFiniteNumber(it.unitCostMyr) &&
      isFiniteNumber(it.sellingPriceMyr) &&
      isFiniteNumber(it.marginCuMyr) &&
      isFiniteNumber(it.wasteCostCoMyr) &&
      isFiniteNumber(it.criticalRatio),
  );
  if (!itemsOk) return false;

  return val.teamMembers.every(
    (m) =>
      isPlainObject(m) &&
      typeof m.userId === 'string' &&
      typeof m.name === 'string' &&
      typeof m.email === 'string' &&
      typeof m.role === 'string',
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
