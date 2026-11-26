import { QueryClient, useQuery } from '@tanstack/react-query';
import {
  buildForecastSeries,
  DEFAULT_FRESHNESS_READY,
  FALLBACK_PRIOR_FRESHNESS,
  FIXTURE_BACKTEST_FOLDS,
  FIXTURE_INITIAL_WASTE_LOGS,
  getDefaultModelChampionState,
  getDefaultOnboardingState,
  getDefaultSettingsState,
  getDefaultTodayPrepState,
  LANDING_SAMPLE_FORECAST,
  SAMPLE_BUSINESS_DATE,
} from '@/data/fixtures';
import { readStorage, STORAGE_KEYS } from '@/lib/storage';
import type {
  BacktestFoldResult,
  ForecastSeriesResponse,
  HourlyForecastPoint,
  MenuItem,
  ModelChampionPersistedState,
  ModelVersion,
  OnboardingState,
  Outlet,
  PrepTodayResponse,
  SettingsPersistedState,
  TodayPrepPersistedState,
  WasteLogEntry,
} from '@/types/domain';

export function createSisaQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        networkMode: 'offlineFirst',
        staleTime: 60_000,
        gcTime: 1000 * 60 * 60 * 24,
        retry: false,
      },
      mutations: {
        networkMode: 'offlineFirst',
        retry: false,
      },
    },
  });
}

export const sisaQueryKeys = {
  landingSample: ['public', 'landing-sample'] as const,
  publicModelCard: ['public', 'model-card'] as const,
  onboarding: ['app', 'onboarding'] as const,
  settings: ['app', 'settings'] as const,
  todayPrep: (outletId: string) => ['app', 'today-prep', outletId] as const,
  forecasts: (outletId: string, itemId: string, days: number) =>
    ['app', 'forecasts', outletId, itemId, days] as const,
  wasteLogs: ['app', 'waste-logs'] as const,
  models: ['app', 'models'] as const,
  backtests: ['app', 'model-backtests'] as const,
};

export interface LandingSamplePayload {
  outlet: Outlet;
  item: MenuItem;
  points: HourlyForecastPoint[];
  workedHour: HourlyForecastPoint;
  modelVersionId: string;
}

export function useLandingSampleForecast() {
  return useQuery<LandingSamplePayload>({
    queryKey: sisaQueryKeys.landingSample,
    queryFn: () => {
      const settings = getDefaultSettingsState();
      const outlet = settings.outlets[0];
      const item = settings.items[0];
      const workedHour =
        LANDING_SAMPLE_FORECAST.find((pt) => pt.hour === 8) ?? LANDING_SAMPLE_FORECAST[8];
      return {
        outlet,
        item,
        points: LANDING_SAMPLE_FORECAST,
        workedHour,
        modelVersionId: 'lgbm_q_v2.4.0',
      };
    },
    initialData: () => {
      const settings = getDefaultSettingsState();
      const workedHour =
        LANDING_SAMPLE_FORECAST.find((pt) => pt.hour === 8) ?? LANDING_SAMPLE_FORECAST[8];
      return {
        outlet: settings.outlets[0],
        item: settings.items[0],
        points: LANDING_SAMPLE_FORECAST,
        workedHour,
        modelVersionId: 'lgbm_q_v2.4.0',
      };
    },
  });
}

export interface PublicModelCardPayload {
  champion: ModelVersion;
  models: ModelVersion[];
  folds: BacktestFoldResult[];
}

export function usePublicModelCard() {
  return useQuery<PublicModelCardPayload>({
    queryKey: sisaQueryKeys.publicModelCard,
    queryFn: () => {
      const state = getDefaultModelChampionState();
      const champion =
        state.versions.find((m) => m.modelVersionId === state.championModelId) ??
        state.versions[2];
      return {
        champion,
        models: state.versions.filter((m) => m.status !== 'challenger'),
        folds: FIXTURE_BACKTEST_FOLDS,
      };
    },
    initialData: () => {
      const state = getDefaultModelChampionState();
      const champion =
        state.versions.find((m) => m.modelVersionId === state.championModelId) ??
        state.versions[2];
      return {
        champion,
        models: state.versions.filter((m) => m.status !== 'challenger'),
        folds: FIXTURE_BACKTEST_FOLDS,
      };
    },
  });
}

export function useOnboardingState() {
  return useQuery<OnboardingState>({
    queryKey: sisaQueryKeys.onboarding,
    queryFn: () => readStorage(STORAGE_KEYS.ONBOARDING_STATE, getDefaultOnboardingState()),
    initialData: () => readStorage(STORAGE_KEYS.ONBOARDING_STATE, getDefaultOnboardingState()),
  });
}

export function useSettingsState() {
  return useQuery<SettingsPersistedState>({
    queryKey: sisaQueryKeys.settings,
    queryFn: () => readStorage(STORAGE_KEYS.SETTINGS, getDefaultSettingsState()),
    initialData: () => readStorage(STORAGE_KEYS.SETTINGS, getDefaultSettingsState()),
  });
}

export function useTodayPrep(outletId = 'out_bangsar_01') {
  return useQuery<PrepTodayResponse>({
    queryKey: sisaQueryKeys.todayPrep(outletId),
    queryFn: () => {
      const stored = readStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
      );
      const modelState = readStorage<ModelChampionPersistedState>(
        STORAGE_KEYS.MODEL_CHAMPION,
        getDefaultModelChampionState(),
      );
      const tasks = stored.tasksByOutlet[outletId] ?? [];
      const isFallback = stored.simulateFallback;
      return {
        outletId,
        businessDate: stored.businessDate || SAMPLE_BUSINESS_DATE,
        timezone: 'Asia/Kuala_Lumpur',
        modelVersionId: modelState.championModelId,
        isFallback,
        freshness: isFallback ? FALLBACK_PRIOR_FRESHNESS : DEFAULT_FRESHNESS_READY,
        tasks,
      };
    },
  });
}

export function useForecastSeries(
  outletId = 'out_bangsar_01',
  itemId = 'itm_curry_puff',
  days = 7,
) {
  return useQuery<ForecastSeriesResponse>({
    queryKey: sisaQueryKeys.forecasts(outletId, itemId, days),
    queryFn: () => {
      const settings = readStorage<SettingsPersistedState>(
        STORAGE_KEYS.SETTINGS,
        getDefaultSettingsState(),
      );
      const modelState = readStorage<ModelChampionPersistedState>(
        STORAGE_KEYS.MODEL_CHAMPION,
        getDefaultModelChampionState(),
      );
      const item =
        settings.items.find((it) => it.itemId === itemId) ?? settings.items[0];
      const points = buildForecastSeries(
        outletId,
        item.itemId,
        days,
        settings.items,
        settings.outlets,
      );
      return {
        outletId,
        itemId: item.itemId,
        timezone: 'Asia/Kuala_Lumpur',
        modelVersionId: modelState.championModelId,
        criticalRatio: item.criticalRatio,
        isFallback: false,
        freshness: DEFAULT_FRESHNESS_READY,
        points,
      };
    },
  });
}

export function useWasteLogs() {
  return useQuery<WasteLogEntry[]>({
    queryKey: sisaQueryKeys.wasteLogs,
    queryFn: () => readStorage(STORAGE_KEYS.WASTE_LOGS, FIXTURE_INITIAL_WASTE_LOGS),
    initialData: () => readStorage(STORAGE_KEYS.WASTE_LOGS, FIXTURE_INITIAL_WASTE_LOGS),
  });
}

export function useModelVersions() {
  return useQuery<ModelChampionPersistedState>({
    queryKey: sisaQueryKeys.models,
    queryFn: () => readStorage(STORAGE_KEYS.MODEL_CHAMPION, getDefaultModelChampionState()),
    initialData: () => readStorage(STORAGE_KEYS.MODEL_CHAMPION, getDefaultModelChampionState()),
  });
}
