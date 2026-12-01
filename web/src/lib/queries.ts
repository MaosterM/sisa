import { useSyncExternalStore } from 'react';
import {
  QueryClient,
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';
import {
  buildForecastSeries,
  buildInitialPrepTasksForOutlet,
  DEFAULT_FRESHNESS_READY,
  FALLBACK_PRIOR_FRESHNESS,
  FIXTURE_BACKTEST_FOLDS,
  FIXTURE_DRIFT_SERIES,
  FIXTURE_INITIAL_WASTE_LOGS,
  getDefaultModelChampionState,
  getDefaultOnboardingState,
  getDefaultSettingsState,
  getDefaultTodayPrepState,
  LANDING_SAMPLE_FORECAST,
  resolveItemForOutlet,
  SAMPLE_BUSINESS_DATE,
} from '@/data/fixtures';
import {
  checkApiReachable,
  fetchPublicModelCard,
  fetchPublicSampleForecast,
  ingestCsv,
  SisaApiUnavailableError,
} from '@/lib/api';
import {
  isSafeIdentifierKey,
  readStorage,
  STORAGE_KEYS,
  updateStorage,
  writeStorage,
} from '@/lib/storage';
import { computeNewsvendorMetrics, interpolateNewsvendorQty } from '@/lib/utils';
import type {
  BacktestFoldResult,
  DataQualityReport,
  DriftPoint,
  ForecastSeriesResponse,
  HourlyForecastPoint,
  MenuItem,
  ModelChampionPersistedState,
  ModelVersion,
  OnboardingState,
  Outlet,
  PendingMutation,
  PosProvider,
  PrepTask,
  PrepTodayResponse,
  SettingsPersistedState,
  TodayPrepPersistedState,
  WasteLogEntry,
  WasteReason,
} from '@/types/domain';

let idSequence = 0;

export function nextUniqueSuffix(): string {
  idSequence = (idSequence + 1) % 1_000_000;
  const rand =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID().replace(/-/g, '').slice(0, 6).toUpperCase()
      : '';
  const seq = idSequence.toString(36).toUpperCase().padStart(3, '0');
  return `${Date.now().toString(36).toUpperCase()}_${seq}${rand ? `_${rand}` : ''}`;
}

function getOwnOutletTasks(
  map: Record<string, PrepTask[]> | undefined,
  key: string,
): PrepTask[] | undefined {
  return map && Object.hasOwn(map, key) && Array.isArray(map[key]) ? map[key] : undefined;
}

function cloneAndSetOutletTasks(
  prevMap: Record<string, PrepTask[]> | undefined,
  outletId: string,
  tasks: PrepTask[],
): Record<string, PrepTask[]> {
  const next: Record<string, PrepTask[]> = {};
  if (prevMap && typeof prevMap === 'object' && !Array.isArray(prevMap)) {
    for (const key of Object.keys(prevMap)) {
      if (isSafeIdentifierKey(key) && Array.isArray(prevMap[key])) {
        Object.defineProperty(next, key, {
          value: prevMap[key],
          enumerable: true,
          writable: true,
          configurable: true,
        });
      }
    }
  }
  if (isSafeIdentifierKey(outletId)) {
    Object.defineProperty(next, outletId, {
      value: tasks,
      enumerable: true,
      writable: true,
      configurable: true,
    });
  }
  return next;
}

export function getNowMytIsoString(date: Date = new Date()): string {
  const utcPlus8 = new Date(date.getTime() + 8 * 60 * 60 * 1000);
  return `${utcPlus8.toISOString().slice(0, 19)}+08:00`;
}

function subscribeOnlineStatus(callback: () => void): () => void {
  if (typeof window === 'undefined') return () => {};
  window.addEventListener('online', callback);
  window.addEventListener('offline', callback);
  return () => {
    window.removeEventListener('online', callback);
    window.removeEventListener('offline', callback);
  };
}

function getOnlineSnapshot(): boolean {
  if (typeof navigator === 'undefined') return true;
  return navigator.onLine;
}

export function useOnlineStatus(): boolean {
  return useSyncExternalStore(
    subscribeOnlineStatus,
    getOnlineSnapshot,
    () => true,
  );
}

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
  todayMeta: ['app', 'today-meta'] as const,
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

function buildFixtureLandingSample(): LandingSamplePayload {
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
}

export function useLandingSampleForecast() {
  return useQuery<LandingSamplePayload>({
    queryKey: sisaQueryKeys.landingSample,
    queryFn: async () => {
      if (!(await checkApiReachable())) {
        return buildFixtureLandingSample();
      }
      try {
        const resp = await fetchPublicSampleForecast('out_bangsar_01', 'itm_curry_puff', 1);
        const settings = getDefaultSettingsState();
        const outlet =
          settings.outlets.find((o) => o.outletId === resp.outletId) ?? settings.outlets[0];
        const rawItem =
          settings.items.find((it) => it.itemId === resp.itemId) ?? settings.items[0];
        const item: MenuItem = {
          ...rawItem,
          criticalRatio: resp.criticalRatio,
        };
        const points = resp.points.length > 0 ? resp.points : LANDING_SAMPLE_FORECAST;
        const workedHour = points.find((pt) => pt.hour === 8) ?? points[0];
        return {
          outlet,
          item,
          points,
          workedHour,
          modelVersionId: resp.modelVersionId,
        };
      } catch {
        // Public showcase falls back cleanly to local fixtures when API/data is unavailable
        return buildFixtureLandingSample();
      }
    },
    initialData: buildFixtureLandingSample,
    initialDataUpdatedAt: 0,
  });
}

export interface PublicModelCardPayload {
  champion: ModelVersion;
  models: ModelVersion[];
  folds: BacktestFoldResult[];
}

function buildFixturePublicModelCard(): PublicModelCardPayload {
  const state = getDefaultModelChampionState();
  const champion =
    state.versions.find((m) => m.modelVersionId === state.championModelId) ??
    state.versions[2];
  return {
    champion,
    models: state.versions.filter((m) => m.status !== 'challenger'),
    folds: FIXTURE_BACKTEST_FOLDS,
  };
}

export function usePublicModelCard() {
  return useQuery<PublicModelCardPayload>({
    queryKey: sisaQueryKeys.publicModelCard,
    queryFn: async () => {
      if (!(await checkApiReachable())) {
        return buildFixturePublicModelCard();
      }
      try {
        const resp = await fetchPublicModelCard();
        return {
          champion: resp.champion,
          models: resp.versions.length > 0 ? resp.versions : [resp.champion],
          folds: resp.folds,
        };
      } catch {
        return buildFixturePublicModelCard();
      }
    },
    initialData: buildFixturePublicModelCard,
    initialDataUpdatedAt: 0,
  });
}

export function useOnboardingState() {
  return useQuery<OnboardingState>({
    queryKey: sisaQueryKeys.onboarding,
    queryFn: () => readStorage(STORAGE_KEYS.ONBOARDING_STATE, getDefaultOnboardingState()),
    initialData: () => readStorage(STORAGE_KEYS.ONBOARDING_STATE, getDefaultOnboardingState()),
    initialDataUpdatedAt: 0,
  });
}

export function useSettingsState() {
  return useQuery<SettingsPersistedState>({
    queryKey: sisaQueryKeys.settings,
    queryFn: () => readStorage(STORAGE_KEYS.SETTINGS, getDefaultSettingsState()),
    initialData: () => readStorage(STORAGE_KEYS.SETTINGS, getDefaultSettingsState()),
  });
}

export interface TodayPersistedMeta {
  selectedOutletId: string;
  businessDate: string;
  simulateFallback: boolean;
  pendingMutations: PendingMutation[];
  lastSyncedAtMyt: string;
}

export function useTodayMeta() {
  return useQuery<TodayPersistedMeta>({
    queryKey: sisaQueryKeys.todayMeta,
    queryFn: () => {
      const stored = readStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
      );
      return {
        selectedOutletId: stored.selectedOutletId,
        businessDate: stored.businessDate || SAMPLE_BUSINESS_DATE,
        simulateFallback: stored.simulateFallback,
        pendingMutations: stored.pendingMutations ?? [],
        lastSyncedAtMyt: stored.lastSyncedAtMyt,
      };
    },
    initialData: () => {
      const stored = readStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
      );
      return {
        selectedOutletId: stored.selectedOutletId,
        businessDate: stored.businessDate || SAMPLE_BUSINESS_DATE,
        simulateFallback: stored.simulateFallback,
        pendingMutations: stored.pendingMutations ?? [],
        lastSyncedAtMyt: stored.lastSyncedAtMyt,
      };
    },
  });
}

function projectTasksWithLiveSettings(
  outletId: string,
  storedTasks: PrepTask[] | undefined,
  settings: SettingsPersistedState,
  modelVersionId: string,
): PrepTask[] {
  const generated = buildInitialPrepTasksForOutlet(
    outletId,
    settings.items,
    settings.outlets,
    modelVersionId,
  );
  if (!Array.isArray(storedTasks) || storedTasks.length === 0) {
    return generated;
  }

  const storedMap = new Map(storedTasks.map((t) => [t.taskId, t]));
  return generated.map((freshTask) => {
    const prev = storedMap.get(freshTask.taskId);
    if (!prev) return freshTask;
    return {
      ...freshTask,
      status: prev.status,
      actualPreppedQty: prev.actualPreppedQty,
      updatedAt: prev.updatedAt,
      idempotencyKey: prev.idempotencyKey,
    };
  });
}

function loadTodayPrepResponse(outletId: string): PrepTodayResponse {
  const stored = readStorage<TodayPrepPersistedState>(
    STORAGE_KEYS.TODAY_PREP_STATE,
    getDefaultTodayPrepState(),
  );
  const settings = readStorage<SettingsPersistedState>(
    STORAGE_KEYS.SETTINGS,
    getDefaultSettingsState(),
  );
  const modelState = readStorage<ModelChampionPersistedState>(
    STORAGE_KEYS.MODEL_CHAMPION,
    getDefaultModelChampionState(),
  );
  const tasks = projectTasksWithLiveSettings(
    outletId,
    getOwnOutletTasks(stored.tasksByOutlet, outletId),
    settings,
    modelState.championModelId,
  );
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
}

export function useTodayPrep(outletId = 'out_bangsar_01') {
  return useQuery<PrepTodayResponse>({
    queryKey: sisaQueryKeys.todayPrep(outletId),
    queryFn: () => loadTodayPrepResponse(outletId),
    initialData: () => loadTodayPrepResponse(outletId),
  });
}

function loadForecastSeriesResponse(
  outletId: string,
  itemId: string,
  days: number,
): ForecastSeriesResponse {
  const settings = readStorage<SettingsPersistedState>(
    STORAGE_KEYS.SETTINGS,
    getDefaultSettingsState(),
  );
  const modelState = readStorage<ModelChampionPersistedState>(
    STORAGE_KEYS.MODEL_CHAMPION,
    getDefaultModelChampionState(),
  );
  const todayState = readStorage<TodayPrepPersistedState>(
    STORAGE_KEYS.TODAY_PREP_STATE,
    getDefaultTodayPrepState(),
  );
  const rawItem =
    settings.items.find((it) => it.itemId === itemId) ?? settings.items[0];
  const item = resolveItemForOutlet(rawItem, outletId);
  const points = buildForecastSeries(
    outletId,
    item.itemId,
    days,
    settings.items,
    settings.outlets,
    SAMPLE_BUSINESS_DATE,
    modelState.championModelId,
  );
  const isFallback = Boolean(todayState.simulateFallback);
  return {
    outletId,
    itemId: item.itemId,
    timezone: 'Asia/Kuala_Lumpur',
    modelVersionId: modelState.championModelId,
    criticalRatio: item.criticalRatio,
    isFallback,
    freshness: isFallback ? FALLBACK_PRIOR_FRESHNESS : DEFAULT_FRESHNESS_READY,
    points,
  };
}

export function useForecastSeries(
  outletId = 'out_bangsar_01',
  itemId = 'itm_curry_puff',
  days = 7,
) {
  return useQuery<ForecastSeriesResponse>({
    queryKey: sisaQueryKeys.forecasts(outletId, itemId, days),
    queryFn: () => loadForecastSeriesResponse(outletId, itemId, days),
    initialData: () => loadForecastSeriesResponse(outletId, itemId, days),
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

export function useModelBacktests() {
  return useQuery<{ folds: BacktestFoldResult[]; drift: DriftPoint[] }>({
    queryKey: sisaQueryKeys.backtests,
    queryFn: () => ({
      folds: FIXTURE_BACKTEST_FOLDS,
      drift: FIXTURE_DRIFT_SERIES,
    }),
    initialData: () => ({
      folds: FIXTURE_BACKTEST_FOLDS,
      drift: FIXTURE_DRIFT_SERIES,
    }),
  });
}

export function useSaveOnboardingMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (next: OnboardingState) => {
      return writeStorage<OnboardingState>(STORAGE_KEYS.ONBOARDING_STATE, next);
    },
    onSuccess: (saved) => {
      queryClient.setQueryData(sisaQueryKeys.onboarding, saved);
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.onboarding });
    },
  });
}

export function useIngestCsvMutation() {
  return useMutation({
    mutationFn: async (vars: {
      file?: File | null;
      fileName: string;
      rawText: string;
      columnMapping: Record<string, string>;
      posProvider?: PosProvider;
      fallbackReport: DataQualityReport;
    }): Promise<{ report: DataQualityReport; source: 'api' | 'offline' }> => {
      if (!(await checkApiReachable())) {
        return { report: vars.fallbackReport, source: 'offline' };
      }
      try {
        const blob = vars.file ?? new Blob([vars.rawText], { type: 'text/csv' });
        const report = await ingestCsv(
          blob,
          vars.fileName,
          vars.columnMapping,
          vars.posProvider ?? 'csv',
        );
        return { report, source: 'api' };
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return { report: vars.fallbackReport, source: 'offline' };
        }
        throw err;
      }
    },
  });
}

export function useSelectTodayOutletMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (outletId: string) => {
      return updateStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
        (prev) => {
          const settings = readStorage<SettingsPersistedState>(
            STORAGE_KEYS.SETTINGS,
            getDefaultSettingsState(),
          );
          const modelState = readStorage<ModelChampionPersistedState>(
            STORAGE_KEYS.MODEL_CHAMPION,
            getDefaultModelChampionState(),
          );
          const existingTasks = getOwnOutletTasks(prev.tasksByOutlet, outletId);
          const resolvedTasks =
            existingTasks && existingTasks.length > 0
              ? existingTasks
              : buildInitialPrepTasksForOutlet(
                  outletId,
                  settings.items,
                  settings.outlets,
                  modelState.championModelId,
                );
          return {
            ...prev,
            selectedOutletId: isSafeIdentifierKey(outletId)
              ? outletId
              : prev.selectedOutletId,
            tasksByOutlet: cloneAndSetOutletTasks(
              prev.tasksByOutlet,
              outletId,
              resolvedTasks,
            ),
          };
        },
      );
    },
    onSuccess: (_saved, outletId) => {
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayMeta });
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayPrep(outletId) });
    },
  });
}

export function useTogglePrepTaskMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (vars: {
      outletId: string;
      taskId: string;
      isOffline?: boolean;
    }) => {
      const nowMyt = getNowMytIsoString();
      const idempotencyKey = `prep_${vars.taskId}_${nextUniqueSuffix()}`;
      const isOffline =
        vars.isOffline ?? (typeof navigator !== 'undefined' ? !navigator.onLine : false);

      return updateStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
        (prev) => {
          const settings = readStorage<SettingsPersistedState>(
            STORAGE_KEYS.SETTINGS,
            getDefaultSettingsState(),
          );
          const modelState = readStorage<ModelChampionPersistedState>(
            STORAGE_KEYS.MODEL_CHAMPION,
            getDefaultModelChampionState(),
          );
          const currentList = projectTasksWithLiveSettings(
            vars.outletId,
            getOwnOutletTasks(prev.tasksByOutlet, vars.outletId),
            settings,
            modelState.championModelId,
          );
          const updatedList: PrepTask[] = currentList.map((task) => {
            if (task.taskId !== vars.taskId) return task;
            const nextStatus = task.status === 'completed' ? 'pending' : 'completed';
            const nextQty =
              nextStatus === 'completed'
                ? (task.actualPreppedQty ?? task.recommendedPrepQty)
                : task.actualPreppedQty;
            return {
              ...task,
              status: nextStatus,
              actualPreppedQty: nextQty,
              updatedAt: nowMyt,
              idempotencyKey,
            };
          });

          const targetTask = updatedList.find((t) => t.taskId === vars.taskId);
          const nextPending = isOffline
            ? [
                ...(prev.pendingMutations ?? []),
                {
                  idempotencyKey,
                  endpoint: `/v1/prep/tasks/${vars.taskId}`,
                  payload: {
                    status: targetTask?.status,
                    actualPreppedQty: targetTask?.actualPreppedQty,
                  },
                  createdAtMyt: nowMyt,
                },
              ]
            : prev.pendingMutations ?? [];

          return {
            ...prev,
            tasksByOutlet: cloneAndSetOutletTasks(
              prev.tasksByOutlet,
              vars.outletId,
              updatedList,
            ),
            pendingMutations: nextPending,
            lastSyncedAtMyt: isOffline ? prev.lastSyncedAtMyt : nowMyt,
          };
        },
      );
    },
    onSuccess: (_saved, vars) => {
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayMeta });
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayPrep(vars.outletId) });
    },
  });
}

export function useOverridePrepQtyMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (vars: {
      outletId: string;
      taskId: string;
      delta?: number;
      absoluteQty?: number;
      isOffline?: boolean;
    }) => {
      const nowMyt = getNowMytIsoString();
      const idempotencyKey = `qty_${vars.taskId}_${nextUniqueSuffix()}`;
      const isOffline =
        vars.isOffline ?? (typeof navigator !== 'undefined' ? !navigator.onLine : false);

      return updateStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
        (prev) => {
          const settings = readStorage<SettingsPersistedState>(
            STORAGE_KEYS.SETTINGS,
            getDefaultSettingsState(),
          );
          const modelState = readStorage<ModelChampionPersistedState>(
            STORAGE_KEYS.MODEL_CHAMPION,
            getDefaultModelChampionState(),
          );
          const currentList = projectTasksWithLiveSettings(
            vars.outletId,
            getOwnOutletTasks(prev.tasksByOutlet, vars.outletId),
            settings,
            modelState.championModelId,
          );
          const updatedList: PrepTask[] = currentList.map((task) => {
            if (task.taskId !== vars.taskId) return task;
            const baseline = task.actualPreppedQty ?? task.recommendedPrepQty;
            const computed =
              typeof vars.absoluteQty === 'number'
                ? vars.absoluteQty
                : baseline + (vars.delta ?? 0);
            const nextQty = Math.max(0, Math.round(computed));
            return {
              ...task,
              actualPreppedQty: nextQty,
              updatedAt: nowMyt,
              idempotencyKey,
            };
          });

          const targetTask = updatedList.find((t) => t.taskId === vars.taskId);
          const nextPending = isOffline
            ? [
                ...(prev.pendingMutations ?? []),
                {
                  idempotencyKey,
                  endpoint: `/v1/prep/tasks/${vars.taskId}`,
                  payload: { actualPreppedQty: targetTask?.actualPreppedQty },
                  createdAtMyt: nowMyt,
                },
              ]
            : prev.pendingMutations ?? [];

          return {
            ...prev,
            tasksByOutlet: cloneAndSetOutletTasks(
              prev.tasksByOutlet,
              vars.outletId,
              updatedList,
            ),
            pendingMutations: nextPending,
            lastSyncedAtMyt: isOffline ? prev.lastSyncedAtMyt : nowMyt,
          };
        },
      );
    },
    onSuccess: (_saved, vars) => {
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayMeta });
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayPrep(vars.outletId) });
    },
  });
}

export function useToggleFallbackMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (nextVal?: boolean) => {
      return updateStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
        (prev) => ({
          ...prev,
          simulateFallback:
            typeof nextVal === 'boolean' ? nextVal : !prev.simulateFallback,
        }),
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayMeta });
      void queryClient.invalidateQueries({ queryKey: ['app', 'today-prep'] });
      void queryClient.invalidateQueries({ queryKey: ['app', 'forecasts'] });
    },
  });
}

export function useSyncTodayNowMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const nowMyt = getNowMytIsoString();
      return updateStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
        (prev) => ({
          ...prev,
          pendingMutations: [],
          lastSyncedAtMyt: nowMyt,
        }),
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayMeta });
    },
  });
}

export function useCreateWasteLogMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (vars: {
      outletId: string;
      itemId: string;
      qtyUnits: number;
      kg?: number;
      reason: WasteReason;
      notes?: string;
      businessDate?: string;
    }) => {
      const settings = readStorage<SettingsPersistedState>(
        STORAGE_KEYS.SETTINGS,
        getDefaultSettingsState(),
      );
      const rawItem =
        settings.items.find((it) => it.itemId === vars.itemId) ?? settings.items[0];
      const item = resolveItemForOutlet(rawItem, vars.outletId);

      const safeQty = Math.max(0, Math.round(vars.qtyUnits));
      const computedKg =
        typeof vars.kg === 'number' && Number.isFinite(vars.kg) && vars.kg > 0
          ? Number(vars.kg.toFixed(2))
          : Number((safeQty * item.unitWeightKg).toFixed(2));
      const computedMyr = Number((safeQty * item.wasteCostCoMyr).toFixed(2));
      const nowMyt = getNowMytIsoString();

      const newEntry: WasteLogEntry = {
        wasteLogId: `wst_${nextUniqueSuffix()}`,
        outletId: vars.outletId,
        itemId: item.itemId,
        itemName: item.name,
        station: item.station,
        businessDate: vars.businessDate ?? SAMPLE_BUSINESS_DATE,
        kg: computedKg,
        qtyUnits: safeQty,
        unitCostMyrSnapshot: item.wasteCostCoMyr,
        myrLoss: computedMyr,
        reason: vars.reason,
        notes: vars.notes?.trim() ? vars.notes.trim() : undefined,
        loggedAt: nowMyt,
        idempotencyKey: `waste_${vars.outletId}_${item.itemId}_${nextUniqueSuffix()}`,
      };

      const updated = updateStorage<WasteLogEntry[]>(
        STORAGE_KEYS.WASTE_LOGS,
        FIXTURE_INITIAL_WASTE_LOGS,
        (prev) => [newEntry, ...prev],
      );
      return { newEntry, updated };
    },
    onSuccess: (res) => {
      queryClient.setQueryData(sisaQueryKeys.wasteLogs, res.updated);
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.wasteLogs });
    },
  });
}

export function usePromoteModelMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (vars: { modelVersionId: string; promotedBy?: string }) => {
      const nowMyt = getNowMytIsoString();
      const promotedBy = vars.promotedBy ?? 'usr_ds_admin';

      const nextModelState = updateStorage<ModelChampionPersistedState>(
        STORAGE_KEYS.MODEL_CHAMPION,
        getDefaultModelChampionState(),
        (prev) => ({
          championModelId: vars.modelVersionId,
          versions: prev.versions.map((v) => {
            if (v.modelVersionId === vars.modelVersionId) {
              return {
                ...v,
                status: 'champion',
                promotedAt: nowMyt,
                promotedBy,
              };
            }
            if (v.status === 'champion') {
              return {
                ...v,
                status: 'archived',
              };
            }
            return v;
          }),
          promotedHistory: [
            {
              modelVersionId: vars.modelVersionId,
              promotedAtMyt: nowMyt,
              promotedBy,
            },
            ...(prev.promotedHistory ?? []),
          ],
        }),
      );

      return nextModelState;
    },
    onSuccess: (saved) => {
      queryClient.setQueryData(sisaQueryKeys.models, saved);
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.models });
      void queryClient.invalidateQueries({ queryKey: ['app', 'forecasts'] });
      void queryClient.invalidateQueries({ queryKey: ['app', 'today-prep'] });
    },
  });
}

export function useUpdateSettingsMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (
      updater: (current: SettingsPersistedState) => SettingsPersistedState,
    ) => {
      const nowMyt = getNowMytIsoString();
      const current = readStorage<SettingsPersistedState>(
        STORAGE_KEYS.SETTINGS,
        getDefaultSettingsState(),
      );
      const draft = updater(current);
      const normalizedItems: MenuItem[] = draft.items.map((item) => {
        const econ = computeNewsvendorMetrics({
          sellingPriceMyr: item.sellingPriceMyr,
          unitCostMyr: item.unitCostMyr,
          disposalCostMyr: item.disposalCostMyr,
          salvageValueMyr: item.salvageValueMyr,
        });
        return {
          ...item,
          batchSize: Math.max(1, Math.round(item.batchSize || 1)),
          unitWeightKg: Math.max(0.01, Number(item.unitWeightKg) || 0.05),
          marginCuMyr: econ.cu,
          wasteCostCoMyr: econ.co,
          criticalRatio: econ.criticalRatio,
          updatedAt: nowMyt,
        };
      });

      const savedSettings = writeStorage<SettingsPersistedState>(STORAGE_KEYS.SETTINGS, {
        ...draft,
        items: normalizedItems,
        updatedAtMyt: nowMyt,
      });

      const modelState = readStorage<ModelChampionPersistedState>(
        STORAGE_KEYS.MODEL_CHAMPION,
        getDefaultModelChampionState(),
      );

      // Re-project today's prep tasks in storage with updated Newsvendor Q* and CR
      updateStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
        (prevToday) => {
          const nextTasksByOutlet: Record<string, PrepTask[]> = {};
          for (const outlet of savedSettings.outlets) {
            if (!isSafeIdentifierKey(outlet.outletId)) continue;
            const projected = projectTasksWithLiveSettings(
              outlet.outletId,
              getOwnOutletTasks(prevToday.tasksByOutlet, outlet.outletId),
              savedSettings,
              modelState.championModelId,
            );
            Object.defineProperty(nextTasksByOutlet, outlet.outletId, {
              value: projected,
              enumerable: true,
              writable: true,
              configurable: true,
            });
          }
          return {
            ...prevToday,
            tasksByOutlet: nextTasksByOutlet,
          };
        },
      );

      // Keep waste logs consistent with updated live item wasteCostCoMyr?
      // WastePage computes live MYR loss dynamically from settings, while keeping historical snapshot intact.
      return savedSettings;
    },
    onSuccess: (saved) => {
      queryClient.setQueryData(sisaQueryKeys.settings, saved);
      void queryClient.invalidateQueries({ queryKey: ['app'] });
    },
  });
}

export function recomputePrepQuantityForTask(
  task: PrepTask,
  item: MenuItem,
): number {
  return interpolateNewsvendorQty(
    task.p10,
    task.p50,
    task.p90,
    item.criticalRatio,
    item.batchSize,
  );
}
