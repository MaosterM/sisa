export const STORAGE_KEYS = {
  ONBOARDING_STATE: 'sisa:onboarding-state',
  TODAY_PREP_STATE: 'sisa:today-prep-state',
  WASTE_LOGS: 'sisa:waste-logs',
  MODEL_CHAMPION: 'sisa:model-champion',
  SETTINGS: 'sisa:settings',
} as const;

export type SisaStorageKey = (typeof STORAGE_KEYS)[keyof typeof STORAGE_KEYS];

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
    const parsed = JSON.parse(raw) as T;
    if (parsed === null || parsed === undefined) {
      return fallback;
    }
    return parsed;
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
