import { beforeEach, describe, expect, it } from 'vitest';
import { getDefaultTodayPrepState } from '@/data/fixtures';
import {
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
});
