import type { QueryClient } from '@tanstack/react-query';
import type { AuthSessionProfile } from '@/types/domain';

// --- Section 1: Canonical Storage Keys & PII-Free Auth Session Key ---

export const STORAGE_KEYS = {
  ONBOARDING_STATE: 'sisa:onboarding-state',
  TODAY_PREP_STATE: 'sisa:today-prep-state',
  WASTE_LOGS: 'sisa:waste-logs',
  MODEL_CHAMPION: 'sisa:model-champion',
  SETTINGS: 'sisa:settings',
} as const;

export type SisaStorageKey = (typeof STORAGE_KEYS)[keyof typeof STORAGE_KEYS];

/** Stored outside STORAGE_KEYS so Object.values(STORAGE_KEYS) remains the exact 5 canonical keys. */
export const AUTH_SESSION_STORAGE_KEY = 'sisa:auth-session';

const tenantWipeHooks = new Set<() => void>();

/** Register a synchronous memory-wipe hook (e.g., auth memory tokens & API probe cache). */
export function registerTenantWipeHook(hook: () => void): void {
  tenantWipeHooks.add(hook);
}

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

// --- Section 2: Strict Schema & Prototype-Pollution Validators ---

function isValidOnboardingState(val: unknown): boolean {
  if (!isPlainObject(val)) return false;
  if (val.chainId !== undefined && !isSafeIdentifierKey(val.chainId)) return false;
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
  if (
    val.method !== undefined &&
    val.method !== 'PATCH' &&
    val.method !== 'POST'
  ) {
    return false;
  }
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
  // Reject legacy PDPA-violating teamMembers arrays in operational sisa:settings
  if ('teamMembers' in val && val.teamMembers !== undefined) {
    return false;
  }
  if (
    !Array.isArray(val.outlets) ||
    val.outlets.length === 0 ||
    !Array.isArray(val.items) ||
    val.items.length === 0 ||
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

  return val.items.every(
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
}

/** Validate PII-free offline session profile (zero email, fullName, or tokens). */
export function isValidAuthSessionProfile(val: unknown): val is AuthSessionProfile {
  if (!isPlainObject(val)) return false;
  if ('email' in val || 'fullName' in val || 'accessToken' in val || 'refreshToken' in val) {
    return false;
  }
  if (!isSafeIdentifierKey(val.userId) || !isSafeIdentifierKey(val.chainId)) return false;
  if (val.role !== 'supervisor' && val.role !== 'hq_ops' && val.role !== 'ds_admin') {
    return false;
  }
  if (typeof val.displayInitials !== 'string' || val.displayInitials.trim().length === 0) {
    return false;
  }
  if (!Array.isArray(val.outletIds) || !val.outletIds.every(isSafeIdentifierKey)) {
    return false;
  }
  if (!Array.isArray(val.assignedOutlets)) return false;
  return val.assignedOutlets.every(
    (ao) =>
      isPlainObject(ao) &&
      !('email' in ao || 'fullName' in ao || 'accessToken' in ao || 'refreshToken' in ao) &&
      isSafeIdentifierKey(ao.outletId) &&
      typeof ao.name === 'string' &&
      typeof ao.state === 'string',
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

// --- Section 3: IndexedDB Mirror & Read/Write Storage Helpers ---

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
        // Skip write if database exists in a store-less state (defensive guard)
        if (!db.objectStoreNames.contains(IDB_STORE)) {
          db.close();
          return;
        }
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

// --- Section 4: LocalStorage, IndexedDB & Shared-Tablet Cache Wipe ---

function clearAllSisaLocalStorageKeys(): void {
  if (!canUseLocalStorage()) return;
  try {
    Object.values(STORAGE_KEYS).forEach((key) => {
      window.localStorage.removeItem(key);
    });
    window.localStorage.removeItem(AUTH_SESSION_STORAGE_KEY);
    // Sweep any additional sisa:* keys so no tenant/session metadata survives
    const extraKeys: string[] = [];
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const k = window.localStorage.key(i);
      if (k && k.startsWith('sisa:')) {
        extraKeys.push(k);
      }
    }
    for (const k of extraKeys) {
      window.localStorage.removeItem(k);
    }
  } catch {
    // Ignore localStorage failures in restricted contexts
  }
}

export function readOfflineSessionProfile(): AuthSessionProfile | null {
  if (!canUseLocalStorage()) return null;
  try {
    const raw = window.localStorage.getItem(AUTH_SESSION_STORAGE_KEY);
    if (!raw || raw.trim() === '') return null;
    const parsed = JSON.parse(raw) as unknown;
    if (!isValidAuthSessionProfile(parsed)) {
      window.localStorage.removeItem(AUTH_SESSION_STORAGE_KEY);
      return null;
    }
    return parsed;
  } catch {
    try {
      window.localStorage.removeItem(AUTH_SESSION_STORAGE_KEY);
    } catch {
      // Ignore
    }
    return null;
  }
}

export function writeOfflineSessionProfile(profile: AuthSessionProfile): AuthSessionProfile {
  if (canUseLocalStorage()) {
    try {
      const sanitized: AuthSessionProfile = {
        userId: profile.userId,
        chainId: profile.chainId,
        role: profile.role,
        outletIds: [...profile.outletIds],
        displayInitials: profile.displayInitials,
        assignedOutlets: profile.assignedOutlets.map((ao) => ({
          outletId: ao.outletId,
          name: ao.name,
          state: ao.state,
        })),
      };
      window.localStorage.setItem(AUTH_SESSION_STORAGE_KEY, JSON.stringify(sanitized));
    } catch {
      // Ignore
    }
  }
  return profile;
}

export function clearOfflineSessionProfile(): void {
  if (!canUseLocalStorage()) return;
  try {
    window.localStorage.removeItem(AUTH_SESSION_STORAGE_KEY);
  } catch {
    // Ignore
  }
}

/** Return queued offline mutation count safely without importing fixture defaults. */
export function getPendingMutationsCount(): number {
  if (!canUseLocalStorage()) return 0;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEYS.TODAY_PREP_STATE);
    if (!raw) return 0;
    const parsed = JSON.parse(raw) as { pendingMutations?: unknown };
    return Array.isArray(parsed?.pendingMutations) ? parsed.pendingMutations.length : 0;
  } catch {
    return 0;
  }
}

/** Synchronously clear all sisa:* localStorage keys and trigger best-effort IDB cleanup. */
export function resetAllSisaStorage(): void {
  clearAllSisaLocalStorageKeys();
  Object.values(STORAGE_KEYS).forEach((key) => {
    deleteFromIndexedDb(key);
  });
  void clearIndexedDbAll();
}

/** Clear and delete the sisa-offline-db IndexedDB store awaitably for shared-tablet hygiene. */
export async function clearIndexedDbAll(): Promise<void> {
  if (typeof indexedDB === 'undefined') return;
  await new Promise<void>((resolve) => {
    let settled = false;
    const finish = () => {
      if (!settled) {
        settled = true;
        resolve();
      }
    };
    const timer = setTimeout(finish, 300);

    try {
      const openReq = indexedDB.open(IDB_NAME, IDB_VERSION);
      // Abort upgrade so clearing an absent DB never creates a store-less v1 database
      openReq.onupgradeneeded = () => {
        openReq.transaction?.abort();
      };
      openReq.onerror = () => {
        clearTimeout(timer);
        finish();
      };
      openReq.onsuccess = () => {
        try {
          const db = openReq.result;
          if (!db.objectStoreNames.contains(IDB_STORE)) {
            db.close();
            // Self-heal any pre-existing store-less v1 database before resolving
            const delReq = indexedDB.deleteDatabase(IDB_NAME);
            delReq.onsuccess = () => {
              clearTimeout(timer);
              finish();
            };
            delReq.onerror = () => {
              clearTimeout(timer);
              finish();
            };
            delReq.onblocked = () => {
              clearTimeout(timer);
              finish();
            };
            return;
          }
          const tx = db.transaction(IDB_STORE, 'readwrite');
          tx.objectStore(IDB_STORE).clear();
          tx.oncomplete = () => {
            db.close();
            clearTimeout(timer);
            finish();
          };
          tx.onerror = () => {
            db.close();
            clearTimeout(timer);
            finish();
          };
        } catch {
          clearTimeout(timer);
          finish();
        }
      };
    } catch {
      clearTimeout(timer);
      finish();
    }
  });
}

/** Purge Service Worker sisa-shell-* and sisa-api-* caches via CacheStorage and SW message. */
export async function clearServiceWorkerCaches(): Promise<void> {
  if (typeof navigator !== 'undefined' && navigator.serviceWorker?.controller) {
    try {
      navigator.serviceWorker.controller.postMessage({ type: 'SISA_CLEAR_CACHES' });
    } catch {
      // Ignore postMessage failure
    }
  }
  if (typeof caches !== 'undefined') {
    try {
      const names = await caches.keys();
      await Promise.all(
        names
          .filter((name) => name.startsWith('sisa-shell-') || name.startsWith('sisa-api-'))
          .map((name) => caches.delete(name)),
      );
    } catch {
      // Ignore CacheStorage errors
    }
  }
}

/**
 * Complete 5-layer shared-tablet wipe executed on explicit logout, user switch,
 * or unrecoverable 401/403 when no offline pending mutations require preservation.
 */
export async function clearAllTenantAndUserState(
  queryClient?: QueryClient,
  options?: { preserveCookies?: boolean },
): Promise<void> {
  for (const hook of tenantWipeHooks) {
    try {
      hook();
    } catch {
      // Ignore individual memory wipe hook failures
    }
  }
  if (queryClient) {
    queryClient.clear();
  }
  // Keep fresh server-set sisa_csrf_token cookie when wiping stale tenant state right after login
  if (typeof document !== 'undefined' && !options?.preserveCookies) {
    document.cookie = 'sisa_csrf_token=; Max-Age=0; path=/';
  }
  clearAllSisaLocalStorageKeys();
  await Promise.allSettled([clearIndexedDbAll(), clearServiceWorkerCaches()]);
}
