import { QueryClient } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getDefaultTodayPrepState } from '@/data/fixtures';
import { getAccessToken, setAuthSessionForTests } from '@/lib/auth';
import {
  AUTH_SESSION_STORAGE_KEY,
  clearAllTenantAndUserState,
  readStorage,
  resetAllSisaStorage,
  STORAGE_KEYS,
  writeStorage,
} from '@/lib/storage';

describe('Sisa Local Storage & Corrupt JSON Recovery', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('defines all 5 canonical sisa:* storage keys', () => {
    expect(Object.values(STORAGE_KEYS)).toEqual([
      'sisa:onboarding-state',
      'sisa:today-prep-state',
      'sisa:waste-logs',
      'sisa:model-champion',
      'sisa:settings',
    ]);
  });

  it('persists and reads back structured state', () => {
    const defaults = getDefaultTodayPrepState();
    defaults.simulateFallback = true;
    writeStorage(STORAGE_KEYS.TODAY_PREP_STATE, defaults);

    const loaded = readStorage(
      STORAGE_KEYS.TODAY_PREP_STATE,
      getDefaultTodayPrepState(),
    );
    expect(loaded.simulateFallback).toBe(true);
    expect(loaded.selectedOutletId).toBe('out_bangsar_01');
  });

  it('recovers gracefully from corrupt JSON in localStorage without throwing', () => {
    window.localStorage.setItem(STORAGE_KEYS.TODAY_PREP_STATE, '{corrupt_json_payload');
    const fallback = getDefaultTodayPrepState();

    const recovered = readStorage(STORAGE_KEYS.TODAY_PREP_STATE, fallback);
    expect(recovered).toEqual(fallback);
    expect(window.localStorage.getItem(STORAGE_KEYS.TODAY_PREP_STATE)).toBeNull();
  });

  it('clears all canonical keys via resetAllSisaStorage', () => {
    writeStorage(STORAGE_KEYS.SETTINGS, { test: 1 });
    writeStorage(STORAGE_KEYS.WASTE_LOGS, []);
    resetAllSisaStorage();

    expect(window.localStorage.getItem(STORAGE_KEYS.SETTINGS)).toBeNull();
    expect(window.localStorage.getItem(STORAGE_KEYS.WASTE_LOGS)).toBeNull();
  });

  it('wipes in-memory auth, QueryClient, localStorage, and CacheStorage via clearAllTenantAndUserState', async () => {
    setAuthSessionForTests('supervisor', {}, 'secret-jwt-token');
    expect(getAccessToken()).toBe('secret-jwt-token');
    expect(window.localStorage.getItem(AUTH_SESSION_STORAGE_KEY)).not.toBeNull();

    writeStorage(STORAGE_KEYS.TODAY_PREP_STATE, getDefaultTodayPrepState());
    window.localStorage.setItem('sisa:extra-tenant-key', '123');

    const qc = new QueryClient();
    qc.setQueryData(['app', 'prep'], { secret: true });

    const deletedCaches: string[] = [];
    vi.stubGlobal('caches', {
      keys: vi.fn(async () => ['sisa-shell-v1', 'sisa-fonts-v1']),
      delete: vi.fn(async (name: string) => {
        deletedCaches.push(name);
        return true;
      }),
    });

    await clearAllTenantAndUserState(qc);

    expect(getAccessToken()).toBeNull();
    expect(qc.getQueryData(['app', 'prep'])).toBeUndefined();
    expect(window.localStorage.getItem(STORAGE_KEYS.TODAY_PREP_STATE)).toBeNull();
    expect(window.localStorage.getItem(AUTH_SESSION_STORAGE_KEY)).toBeNull();
    expect(window.localStorage.getItem('sisa:extra-tenant-key')).toBeNull();
    expect(deletedCaches).toEqual(['sisa-shell-v1']);
    vi.unstubAllGlobals();
  });
});
