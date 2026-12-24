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
  createItem,
  createOutlet,
  createUser,
  createWasteLog,
  fetchAuthConfig,
  fetchForecastSeries,
  fetchForecastsGrid,
  fetchItems,
  fetchModelBacktests,
  fetchModels,
  fetchOutlets,
  fetchPrepToday,
  fetchPublicModelCard,
  fetchPublicSampleForecast,
  fetchUsers,
  fetchWasteLogs,
  fetchWasteSummary,
  ingestCsv,
  patchItem,
  patchOutlet,
  patchPrepTask,
  patchUser,
  probeApiReachability,
  promoteModel,
  SisaApiHttpError,
  SisaApiUnavailableError,
  triggerModelBacktest,
} from '@/lib/api';
import {
  clearReplayPausedForReauth,
  getCurrentSession,
  markReplayPausedForReauth,
  registerSameUserReauthHandler,
  setRegisteredQueryClient,
} from '@/lib/auth';
import {
  isSafeIdentifierKey,
  readStorage,
  STORAGE_KEYS,
  updateStorage,
  writeStorage,
} from '@/lib/storage';
import { computeNewsvendorMetrics, interpolateNewsvendorQty } from '@/lib/utils';
import type {
  AdminUser,
  AuthConfigResponse,
  BacktestFoldResult,
  DataQualityReport,
  DriftPoint,
  ForecastGridRow,
  ForecastSeriesResponse,
  HourlyForecastPoint,
  MenuItem,
  ModelChampionPersistedState,
  ModelVersion,
  OnboardingState,
  Outlet,
  PaginatedResponse,
  PendingMutation,
  PosProvider,
  PrepTask,
  PrepTaskStatus,
  PrepTodayResponse,
  SettingsPersistedState,
  TodayPrepPersistedState,
  UserCreateBody,
  UserPatchBody,
  WasteDaySummary,
  WasteLogEntry,
  WasteReason,
  WasteReasonSummary,
  WasteSummaryResponse,
} from '@/types/domain';

// --- Section 1: Unique IDs, State Map Helpers, & Connectivity Hook ---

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

// --- Section 2: TanStack Query Client & Cache Keys ---

export function createSisaQueryClient(): QueryClient {
  const qc = new QueryClient({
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
  // Register global QueryClient so logout/401 tablet wipe clears in-memory query cache
  setRegisteredQueryClient(qc);
  registerSameUserReauthHandler(() => replayPendingMutationsNow(qc));
  return qc;
}

export const sisaQueryKeys = {
  authConfig: ['auth', 'config'] as const,
  users: ['app', 'users'] as const,
  landingSample: ['public', 'landing-sample'] as const,
  publicModelCard: ['public', 'model-card'] as const,
  onboarding: ['app', 'onboarding'] as const,
  settings: ['app', 'settings'] as const,
  todayMeta: ['app', 'today-meta'] as const,
  todayPrep: (outletId: string) => ['app', 'today-prep', outletId] as const,
  forecasts: (outletId: string, itemId: string, days: number) =>
    ['app', 'forecasts', outletId, itemId, days] as const,
  forecastsGrid: (outletId: string, businessDate: string) =>
    ['app', 'forecasts-grid', outletId, businessDate] as const,
  wasteLogs: ['app', 'waste-logs'] as const,
  wasteSummary: (outletId: string, days: number) =>
    ['app', 'waste-summary', outletId, days] as const,
  models: ['app', 'models'] as const,
  backtests: ['app', 'model-backtests'] as const,
};

// --- Section 3: Slice 5 Public Showcase Queries ---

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

// --- Section 4: Onboarding & Settings Queries ---

export function useOnboardingState() {
  return useQuery<OnboardingState>({
    queryKey: sisaQueryKeys.onboarding,
    queryFn: () => readStorage(STORAGE_KEYS.ONBOARDING_STATE, getDefaultOnboardingState()),
    initialData: () => readStorage(STORAGE_KEYS.ONBOARDING_STATE, getDefaultOnboardingState()),
    initialDataUpdatedAt: 0,
  });
}

/** Build role-safe supervisor outlets from /v1/auth/me assignedOutlets without calling /v1/outlets. */
function buildSupervisorSettingsFallback(
  prev: SettingsPersistedState,
): SettingsPersistedState {
  const session = getCurrentSession();
  if (!session || session.role !== 'supervisor') {
    return prev;
  }
  const nowMyt = getNowMytIsoString();
  const prevOutletById = new Map(prev.outlets.map((o) => [o.outletId, o]));
  const outlets: Outlet[] =
    session.assignedOutlets.length > 0
      ? session.assignedOutlets.map((ao) => {
          const existing = prevOutletById.get(ao.outletId);
          if (existing && existing.chainId === session.chainId) {
            return { ...existing, name: ao.name, state: ao.state };
          }
          return {
            outletId: ao.outletId,
            chainId: session.chainId,
            code: ao.outletId,
            name: ao.name,
            state: ao.state,
            weekendPattern:
              ao.state === 'Kelantan' || ao.state === 'Terengganu' ? 'FRI_SAT' : 'SAT_SUN',
            schoolGroup:
              ao.state === 'Kelantan' || ao.state === 'Terengganu' || ao.state === 'Kedah'
                ? 'A'
                : 'B',
            timezone: 'Asia/Kuala_Lumpur',
            businessDayCutoffHour: 0,
            halalStatus: 'halal_certified',
            operatingHours: { openHour: 6, closeHour: 22, is24h: false },
            stations: ['Kopi Bar', 'Toast & Egg', 'Hot Kitchen', 'Pastry Counter'],
            posProvider: 'storehub',
            isActive: true,
            updatedAt: nowMyt,
          };
        })
      : prev.outlets.filter(
          (o) =>
            o.chainId === session.chainId &&
            (session.outletIds.length === 0 || session.outletIds.includes(o.outletId)),
        );

  const items =
    prev.items.length > 0 && prev.items[0]?.chainId === session.chainId
      ? prev.items
      : session.chainId === 'chn_kopi_kawan'
        ? getDefaultSettingsState().items
        : prev.items;

  if (outlets.length === 0 || items.length === 0) {
    return prev;
  }

  return writeStorage<SettingsPersistedState>(STORAGE_KEYS.SETTINGS, {
    outlets,
    items,
    updatedAtMyt: nowMyt,
  });
}

export function useSettingsState() {
  return useQuery<SettingsPersistedState>({
    queryKey: sisaQueryKeys.settings,
    queryFn: async () => {
      const prev = readStorage(STORAGE_KEYS.SETTINGS, getDefaultSettingsState());
      const session = getCurrentSession();
      // Supervisors receive 403 on /v1/outlets and /v1/items; synthesize strictly from /v1/auth/me
      if (session?.role === 'supervisor') {
        return buildSupervisorSettingsFallback(prev);
      }
      if (!(await checkApiReachable())) {
        return prev;
      }
      try {
        const [outlets, itemsPage] = await Promise.all([
          fetchOutlets(),
          fetchItems(undefined, 200),
        ]);
        if (outlets.length === 0 || itemsPage.items.length === 0) {
          return prev;
        }
        return writeStorage<SettingsPersistedState>(STORAGE_KEYS.SETTINGS, {
          outlets,
          items: itemsPage.items,
          updatedAtMyt: getNowMytIsoString(),
        });
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return prev;
        }
        throw err;
      }
    },
    initialData: () => {
      const stored = readStorage(STORAGE_KEYS.SETTINGS, getDefaultSettingsState());
      const session = getCurrentSession();
      if (session?.role === 'supervisor' && session.assignedOutlets.length > 0) {
        const assignedSet = new Set(session.assignedOutlets.map((ao) => ao.outletId));
        const filtered = stored.outlets.filter(
          (o) => o.chainId === session.chainId && assignedSet.has(o.outletId),
        );
        if (filtered.length > 0) {
          return { ...stored, outlets: filtered };
        }
      }
      return stored;
    },
    initialDataUpdatedAt: 0,
  });
}

// --- Section 5: Slice 2 Today Prep & Forecast Queries ---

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
    initialDataUpdatedAt: 0,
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

/** Overlay queued offline prep mutations onto server tasks so local checkoffs are never lost. */
function overlayPendingPrepMutations(
  tasks: PrepTask[],
  outletId: string,
  pendingMutations: PendingMutation[],
): PrepTask[] {
  if (!Array.isArray(pendingMutations) || pendingMutations.length === 0) {
    return tasks;
  }
  const byTaskId = new Map<
    string,
    { status?: PrepTaskStatus; actualPreppedQty?: number | null; updatedAt?: string; idempotencyKey?: string }
  >();
  for (const mutation of pendingMutations) {
    if (!mutation.endpoint.startsWith('/v1/prep/tasks/')) continue;
    const taskId = mutation.endpoint.slice('/v1/prep/tasks/'.length);
    const payload =
      mutation.payload && typeof mutation.payload === 'object'
        ? (mutation.payload as Record<string, unknown>)
        : {};
    if (typeof payload.outletId === 'string' && payload.outletId !== outletId) {
      continue;
    }
    const prevOverlay = byTaskId.get(taskId) ?? {};
    byTaskId.set(taskId, {
      status:
        payload.status === 'pending' ||
        payload.status === 'completed' ||
        payload.status === 'skipped'
          ? payload.status
          : prevOverlay.status,
      actualPreppedQty:
        typeof payload.actualPreppedQty === 'number' || payload.actualPreppedQty === null
          ? payload.actualPreppedQty
          : prevOverlay.actualPreppedQty,
      updatedAt: mutation.createdAtMyt,
      idempotencyKey: mutation.idempotencyKey,
    });
  }
  if (byTaskId.size === 0) return tasks;
  return tasks.map((task) => {
    const patch = byTaskId.get(task.taskId);
    if (!patch) return task;
    return {
      ...task,
      ...(patch.status ? { status: patch.status } : {}),
      ...(patch.actualPreppedQty !== undefined
        ? { actualPreppedQty: patch.actualPreppedQty }
        : {}),
      ...(patch.updatedAt ? { updatedAt: patch.updatedAt } : {}),
      ...(patch.idempotencyKey ? { idempotencyKey: patch.idempotencyKey } : {}),
    };
  });
}

export function useTodayPrep(outletId = 'out_bangsar_01', enabled = true) {
  return useQuery<PrepTodayResponse>({
    queryKey: sisaQueryKeys.todayPrep(outletId),
    enabled,
    queryFn: async () => {
      if (!(await checkApiReachable())) {
        return loadTodayPrepResponse(outletId);
      }
      try {
        const resp = await fetchPrepToday(outletId);
        // For supervisor on non-default chains, hydrate missing menu items from /v1/prep/today tasks
        const session = getCurrentSession();
        if (session?.role === 'supervisor' && resp.tasks.length > 0) {
          const prevSettings = readStorage(STORAGE_KEYS.SETTINGS, getDefaultSettingsState());
          const hasChainItems = prevSettings.items.some((it) => it.chainId === session.chainId);
          if (!hasChainItems) {
            const seen = new Map<string, MenuItem>();
            for (const t of resp.tasks) {
              if (!isSafeIdentifierKey(t.itemId) || seen.has(t.itemId)) continue;
              seen.set(t.itemId, {
                itemId: t.itemId,
                chainId: session.chainId,
                skuCode: t.itemId.toUpperCase(),
                name: t.itemName,
                category: 'general',
                station: t.station,
                unit: 'pcs',
                unitWeightKg: 0.1,
                batchSize: 1,
                shelfLifeHours: 4,
                unitCostMyr: 1.0,
                sellingPriceMyr: 3.0,
                disposalCostMyr: 0,
                salvageValueMyr: 0,
                marginCuMyr: 2.0,
                wasteCostCoMyr: 1.0,
                criticalRatio: t.criticalRatio,
                posAliases: [],
                outletOverrides: {},
                isActive: true,
                updatedAt: getNowMytIsoString(),
              });
            }
            const synthesized = Array.from(seen.values());
            if (synthesized.length > 0) {
              const supSettings = buildSupervisorSettingsFallback(prevSettings);
              writeStorage<SettingsPersistedState>(STORAGE_KEYS.SETTINGS, {
                ...supSettings,
                items: synthesized,
                updatedAtMyt: getNowMytIsoString(),
              });
            }
          }
        }
        const stored = readStorage<TodayPrepPersistedState>(
          STORAGE_KEYS.TODAY_PREP_STATE,
          getDefaultTodayPrepState(),
        );
        const overlaidTasks = overlayPendingPrepMutations(
          resp.tasks,
          outletId,
          stored.pendingMutations ?? [],
        );
        const nowMyt = getNowMytIsoString();
        updateStorage<TodayPrepPersistedState>(
          STORAGE_KEYS.TODAY_PREP_STATE,
          getDefaultTodayPrepState(),
          (prev) => ({
            ...prev,
            businessDate: resp.businessDate || prev.businessDate,
            tasksByOutlet: cloneAndSetOutletTasks(
              prev.tasksByOutlet,
              outletId,
              overlaidTasks,
            ),
            lastSyncedAtMyt:
              (prev.pendingMutations ?? []).length === 0 ? nowMyt : prev.lastSyncedAtMyt,
          }),
        );

        const isFallback = resp.isFallback || Boolean(stored.simulateFallback);
        return {
          ...resp,
          isFallback,
          freshness:
            !resp.isFallback && stored.simulateFallback
              ? FALLBACK_PRIOR_FRESHNESS
              : resp.freshness,
          tasks: overlaidTasks,
        };
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return loadTodayPrepResponse(outletId);
        }
        throw err;
      }
    },
    initialData: () => loadTodayPrepResponse(outletId),
    initialDataUpdatedAt: 0,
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
  enabled = true,
) {
  return useQuery<ForecastSeriesResponse>({
    queryKey: sisaQueryKeys.forecasts(outletId, itemId, days),
    enabled,
    queryFn: async () => {
      if (!(await checkApiReachable())) {
        return loadForecastSeriesResponse(outletId, itemId, days);
      }
      try {
        const resp = await fetchForecastSeries(outletId, itemId, days);
        const todayState = readStorage<TodayPrepPersistedState>(
          STORAGE_KEYS.TODAY_PREP_STATE,
          getDefaultTodayPrepState(),
        );
        if (todayState.simulateFallback && !resp.isFallback) {
          return {
            ...resp,
            isFallback: true,
            freshness: FALLBACK_PRIOR_FRESHNESS,
          };
        }
        return resp;
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return loadForecastSeriesResponse(outletId, itemId, days);
        }
        throw err;
      }
    },
    initialData: () => loadForecastSeriesResponse(outletId, itemId, days),
    initialDataUpdatedAt: 0,
  });
}

function buildOfflineForecastGridPage(
  outletId: string,
  businessDate: string,
): PaginatedResponse<ForecastGridRow> {
  const settings = readStorage<SettingsPersistedState>(
    STORAGE_KEYS.SETTINGS,
    getDefaultSettingsState(),
  );
  const modelState = readStorage<ModelChampionPersistedState>(
    STORAGE_KEYS.MODEL_CHAMPION,
    getDefaultModelChampionState(),
  );
  const outlet =
    settings.outlets.find((o) => o.outletId === outletId) ?? settings.outlets[0];
  const item = resolveItemForOutlet(settings.items[0], outlet.outletId);
  const points = buildForecastSeries(
    outlet.outletId,
    item.itemId,
    1,
    settings.items,
    settings.outlets,
    businessDate,
    modelState.championModelId,
  );
  return {
    items: points.map((pt) => ({
      outletId: outlet.outletId,
      outletCode: outlet.code,
      itemId: item.itemId,
      itemName: item.name,
      skuCode: item.skuCode,
      station: item.station,
      unit: item.unit,
      targetDate: businessDate,
      modelVersionId: modelState.championModelId,
      criticalRatio: item.criticalRatio,
      ...pt,
    })),
    pageInfo: { nextCursor: null, hasMore: false, limit: 100 },
  };
}

export function useForecastsGrid(
  outletId = 'out_bangsar_01',
  businessDate = SAMPLE_BUSINESS_DATE,
  enabled = true,
) {
  return useQuery<PaginatedResponse<ForecastGridRow>>({
    queryKey: sisaQueryKeys.forecastsGrid(outletId, businessDate),
    enabled,
    queryFn: async () => {
      if (!(await checkApiReachable())) {
        return buildOfflineForecastGridPage(outletId, businessDate);
      }
      try {
        return await fetchForecastsGrid({ outletId, businessDate });
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return buildOfflineForecastGridPage(outletId, businessDate);
        }
        throw err;
      }
    },
    initialData: () => buildOfflineForecastGridPage(outletId, businessDate),
    initialDataUpdatedAt: 0,
  });
}

// --- Section 6: Slice 4 Waste Log & Summary Queries ---

export function useWasteLogs() {
  return useQuery<WasteLogEntry[]>({
    queryKey: sisaQueryKeys.wasteLogs,
    queryFn: async () => {
      if (!(await checkApiReachable())) {
        return readStorage(STORAGE_KEYS.WASTE_LOGS, FIXTURE_INITIAL_WASTE_LOGS);
      }
      try {
        const page = await fetchWasteLogs(undefined, undefined, 200);
        return writeStorage<WasteLogEntry[]>(STORAGE_KEYS.WASTE_LOGS, page.items);
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return readStorage(STORAGE_KEYS.WASTE_LOGS, FIXTURE_INITIAL_WASTE_LOGS);
        }
        throw err;
      }
    },
    initialData: () => readStorage(STORAGE_KEYS.WASTE_LOGS, FIXTURE_INITIAL_WASTE_LOGS),
    initialDataUpdatedAt: 0,
  });
}

const WASTE_REASON_SUMMARY_LABELS: Record<WasteReason, string> = {
  end_of_day_unsold: 'End-of-day unsold',
  burnt_spoiled: 'Burnt / spoiled',
  over_prepped: 'Over-prepped',
  quality_reject: 'Quality reject',
  other: 'Other',
};

function computeLocalWasteSummary(
  outletId: string,
  days: number,
): WasteSummaryResponse {
  const logs = readStorage<WasteLogEntry[]>(
    STORAGE_KEYS.WASTE_LOGS,
    FIXTURE_INITIAL_WASTE_LOGS,
  );
  const filtered =
    outletId === 'ALL' ? logs : logs.filter((entry) => entry.outletId === outletId);

  let totalKg = 0;
  let totalMyrLoss = 0;
  const byReasonMap = new Map<WasteReason, WasteReasonSummary>();
  const byDayMap = new Map<string, WasteDaySummary>();

  for (const row of filtered) {
    totalKg += row.kg;
    totalMyrLoss += row.myrLoss;
    const prevReason = byReasonMap.get(row.reason) ?? {
      reason: row.reason,
      label: WASTE_REASON_SUMMARY_LABELS[row.reason],
      kg: 0,
      myrLoss: 0,
      entryCount: 0,
    };
    byReasonMap.set(row.reason, {
      ...prevReason,
      kg: Number((prevReason.kg + row.kg).toFixed(2)),
      myrLoss: Number((prevReason.myrLoss + row.myrLoss).toFixed(2)),
      entryCount: prevReason.entryCount + 1,
    });

    const prevDay = byDayMap.get(row.businessDate) ?? {
      businessDate: row.businessDate,
      kg: 0,
      myrLoss: 0,
      entryCount: 0,
    };
    byDayMap.set(row.businessDate, {
      ...prevDay,
      kg: Number((prevDay.kg + row.kg).toFixed(2)),
      myrLoss: Number((prevDay.myrLoss + row.myrLoss).toFixed(2)),
      entryCount: prevDay.entryCount + 1,
    });
  }

  const byReason = Array.from(byReasonMap.values()).sort((a, b) => b.myrLoss - a.myrLoss);
  const byDay = Array.from(byDayMap.values()).sort((a, b) =>
    a.businessDate.localeCompare(b.businessDate),
  );

  return {
    outletId: outletId === 'ALL' ? null : outletId,
    days,
    startDate: byDay[0]?.businessDate ?? SAMPLE_BUSINESS_DATE,
    endDate: byDay[byDay.length - 1]?.businessDate ?? SAMPLE_BUSINESS_DATE,
    totalKg: Number(totalKg.toFixed(2)),
    totalMyrLoss: Number(totalMyrLoss.toFixed(2)),
    estimatedSavingsMyr: 0,
    avoidedStockoutCount: 0,
    entryCount: filtered.length,
    topReason: byReason[0]?.reason ?? null,
    byReason,
    byDay,
  };
}

export function useWasteSummary(outletId = 'ALL', days = 7) {
  return useQuery<WasteSummaryResponse>({
    queryKey: sisaQueryKeys.wasteSummary(outletId, days),
    queryFn: async () => {
      if (!(await checkApiReachable())) {
        return computeLocalWasteSummary(outletId, days);
      }
      try {
        return await fetchWasteSummary(outletId === 'ALL' ? undefined : outletId, days);
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return computeLocalWasteSummary(outletId, days);
        }
        throw err;
      }
    },
    initialData: () => computeLocalWasteSummary(outletId, days),
    initialDataUpdatedAt: 0,
  });
}

// --- Section 7: Slice 3 Model Registry & Backtest Queries ---

export function useModelVersions() {
  return useQuery<ModelChampionPersistedState>({
    queryKey: sisaQueryKeys.models,
    queryFn: async () => {
      if (!(await checkApiReachable())) {
        return readStorage(STORAGE_KEYS.MODEL_CHAMPION, getDefaultModelChampionState());
      }
      try {
        const resp = await fetchModels();
        if (!Array.isArray(resp.versions) || resp.versions.length === 0) {
          return readStorage(STORAGE_KEYS.MODEL_CHAMPION, getDefaultModelChampionState());
        }
        const prev = readStorage(
          STORAGE_KEYS.MODEL_CHAMPION,
          getDefaultModelChampionState(),
        );
        const derivedHistory = resp.versions
          .filter((v) => typeof v.promotedAt === 'string' && v.promotedAt.length > 0)
          .map((v) => ({
            modelVersionId: v.modelVersionId,
            promotedAtMyt: v.promotedAt as string,
            promotedBy: v.promotedBy ?? 'usr_ds_admin',
          }));
        const nextState: ModelChampionPersistedState = {
          championModelId: resp.championModelId || resp.versions[0].modelVersionId,
          versions: resp.versions,
          promotedHistory:
            derivedHistory.length > 0 ? derivedHistory : prev.promotedHistory ?? [],
        };
        return writeStorage(STORAGE_KEYS.MODEL_CHAMPION, nextState);
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return readStorage(STORAGE_KEYS.MODEL_CHAMPION, getDefaultModelChampionState());
        }
        throw err;
      }
    },
    initialData: () => readStorage(STORAGE_KEYS.MODEL_CHAMPION, getDefaultModelChampionState()),
    initialDataUpdatedAt: 0,
  });
}

export function useModelBacktests(modelVersionId?: string, enabled = true) {
  return useQuery<{ folds: BacktestFoldResult[]; drift: DriftPoint[] }>({
    queryKey: [...sisaQueryKeys.backtests, modelVersionId ?? 'default'],
    enabled,
    queryFn: async () => {
      if (!(await checkApiReachable())) {
        return {
          folds: FIXTURE_BACKTEST_FOLDS,
          drift: FIXTURE_DRIFT_SERIES,
        };
      }
      const storedModel = readStorage(
        STORAGE_KEYS.MODEL_CHAMPION,
        getDefaultModelChampionState(),
      );
      const targetId =
        modelVersionId || storedModel.championModelId || 'lgbm_q_v2.4.0';
      try {
        const resp = await fetchModelBacktests(targetId);
        return {
          folds: resp.folds,
          drift: resp.drift,
        };
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return {
            folds: FIXTURE_BACKTEST_FOLDS,
            drift: FIXTURE_DRIFT_SERIES,
          };
        }
        throw err;
      }
    },
    initialData: () => ({
      folds: FIXTURE_BACKTEST_FOLDS,
      drift: FIXTURE_DRIFT_SERIES,
    }),
    initialDataUpdatedAt: 0,
  });
}

// --- Section 8: Slice 1 Onboarding & CSV Ingestion Mutations ---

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

// --- Section 9: Slice 2 Today Prep Mutations & Offline Sync Replay ---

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

function enqueuePendingMutation(
  state: TodayPrepPersistedState,
  mutation: PendingMutation,
): PendingMutation[] {
  const existing = state.pendingMutations ?? [];
  if (existing.some((m) => m.idempotencyKey === mutation.idempotencyKey)) {
    return existing;
  }
  return [...existing, mutation];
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

      let updatedTargetTask: PrepTask | undefined;
      let activeBusinessDate = SAMPLE_BUSINESS_DATE;

      // Apply optimistic local update immediately so tablet UI and offline persistence stay instant
      const optimisticState = updateStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
        (prev) => {
          activeBusinessDate = prev.businessDate || SAMPLE_BUSINESS_DATE;
          const settings = readStorage<SettingsPersistedState>(
            STORAGE_KEYS.SETTINGS,
            getDefaultSettingsState(),
          );
          const modelState = readStorage<ModelChampionPersistedState>(
            STORAGE_KEYS.MODEL_CHAMPION,
            getDefaultModelChampionState(),
          );
          const existingOutletTasks = getOwnOutletTasks(prev.tasksByOutlet, vars.outletId);
          const currentList =
            existingOutletTasks && existingOutletTasks.length > 0
              ? existingOutletTasks
              : projectTasksWithLiveSettings(
                  vars.outletId,
                  existingOutletTasks,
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

          updatedTargetTask = updatedList.find((t) => t.taskId === vars.taskId);
          const pendingPayload = {
            outletId: vars.outletId,
            businessDate: activeBusinessDate,
            status: updatedTargetTask?.status,
            actualPreppedQty: updatedTargetTask?.actualPreppedQty,
          };
          const nextPending = isOffline
            ? enqueuePendingMutation(prev, {
                idempotencyKey,
                endpoint: `/v1/prep/tasks/${vars.taskId}`,
                method: 'PATCH',
                payload: pendingPayload,
                createdAtMyt: nowMyt,
              })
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

      const optimisticTasks = getOwnOutletTasks(optimisticState.tasksByOutlet, vars.outletId);
      if (optimisticTasks) {
        queryClient.setQueryData<PrepTodayResponse>(
          sisaQueryKeys.todayPrep(vars.outletId),
          (old) => (old ? { ...old, tasks: optimisticTasks } : old),
        );
      }

      if (isOffline || !updatedTargetTask) {
        return optimisticState;
      }

      const probe = await probeApiReachability();
      if (!probe.reachable) {
        if (probe.mode === 'unreachable') {
          return updateStorage<TodayPrepPersistedState>(
            STORAGE_KEYS.TODAY_PREP_STATE,
            getDefaultTodayPrepState(),
            (prev) => ({
              ...prev,
              pendingMutations: enqueuePendingMutation(prev, {
                idempotencyKey,
                endpoint: `/v1/prep/tasks/${vars.taskId}`,
                method: 'PATCH',
                payload: {
                  outletId: vars.outletId,
                  businessDate: activeBusinessDate,
                  status: updatedTargetTask?.status,
                  actualPreppedQty: updatedTargetTask?.actualPreppedQty,
                },
                createdAtMyt: nowMyt,
              }),
            }),
          );
        }
        return optimisticState;
      }

      try {
        const syncedTask = await patchPrepTask(vars.taskId, {
          outletId: vars.outletId,
          businessDate: activeBusinessDate,
          status: updatedTargetTask.status,
          actualPreppedQty: updatedTargetTask.actualPreppedQty,
          idempotencyKey,
        });
        queryClient.setQueryData<PrepTodayResponse>(
          sisaQueryKeys.todayPrep(vars.outletId),
          (old) =>
            old
              ? {
                  ...old,
                  tasks: old.tasks.map((t) =>
                    t.taskId === syncedTask.taskId ? syncedTask : t,
                  ),
                }
              : old,
        );
        return updateStorage<TodayPrepPersistedState>(
          STORAGE_KEYS.TODAY_PREP_STATE,
          getDefaultTodayPrepState(),
          (prev) => {
            const existing = getOwnOutletTasks(prev.tasksByOutlet, vars.outletId) ?? [];
            const merged = existing.map((t) =>
              t.taskId === syncedTask.taskId ? syncedTask : t,
            );
            return {
              ...prev,
              tasksByOutlet: cloneAndSetOutletTasks(
                prev.tasksByOutlet,
                vars.outletId,
                merged,
              ),
              lastSyncedAtMyt: getNowMytIsoString(),
            };
          },
        );
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return updateStorage<TodayPrepPersistedState>(
            STORAGE_KEYS.TODAY_PREP_STATE,
            getDefaultTodayPrepState(),
            (prev) => ({
              ...prev,
              pendingMutations: enqueuePendingMutation(prev, {
                idempotencyKey,
                endpoint: `/v1/prep/tasks/${vars.taskId}`,
                method: 'PATCH',
                payload: {
                  outletId: vars.outletId,
                  businessDate: activeBusinessDate,
                  status: updatedTargetTask?.status,
                  actualPreppedQty: updatedTargetTask?.actualPreppedQty,
                },
                createdAtMyt: nowMyt,
              }),
            }),
          );
        }
        throw err;
      }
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

      let updatedTargetTask: PrepTask | undefined;
      let activeBusinessDate = SAMPLE_BUSINESS_DATE;

      const optimisticState = updateStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
        (prev) => {
          activeBusinessDate = prev.businessDate || SAMPLE_BUSINESS_DATE;
          const settings = readStorage<SettingsPersistedState>(
            STORAGE_KEYS.SETTINGS,
            getDefaultSettingsState(),
          );
          const modelState = readStorage<ModelChampionPersistedState>(
            STORAGE_KEYS.MODEL_CHAMPION,
            getDefaultModelChampionState(),
          );
          const existingOutletTasks = getOwnOutletTasks(prev.tasksByOutlet, vars.outletId);
          const currentList =
            existingOutletTasks && existingOutletTasks.length > 0
              ? existingOutletTasks
              : projectTasksWithLiveSettings(
                  vars.outletId,
                  existingOutletTasks,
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

          updatedTargetTask = updatedList.find((t) => t.taskId === vars.taskId);
          const pendingPayload = {
            outletId: vars.outletId,
            businessDate: activeBusinessDate,
            actualPreppedQty: updatedTargetTask?.actualPreppedQty,
          };
          const nextPending = isOffline
            ? enqueuePendingMutation(prev, {
                idempotencyKey,
                endpoint: `/v1/prep/tasks/${vars.taskId}`,
                method: 'PATCH',
                payload: pendingPayload,
                createdAtMyt: nowMyt,
              })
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

      const optimisticTasks = getOwnOutletTasks(optimisticState.tasksByOutlet, vars.outletId);
      if (optimisticTasks) {
        queryClient.setQueryData<PrepTodayResponse>(
          sisaQueryKeys.todayPrep(vars.outletId),
          (old) => (old ? { ...old, tasks: optimisticTasks } : old),
        );
      }

      if (isOffline || !updatedTargetTask) {
        return optimisticState;
      }

      const probe = await probeApiReachability();
      if (!probe.reachable) {
        if (probe.mode === 'unreachable') {
          return updateStorage<TodayPrepPersistedState>(
            STORAGE_KEYS.TODAY_PREP_STATE,
            getDefaultTodayPrepState(),
            (prev) => ({
              ...prev,
              pendingMutations: enqueuePendingMutation(prev, {
                idempotencyKey,
                endpoint: `/v1/prep/tasks/${vars.taskId}`,
                method: 'PATCH',
                payload: {
                  outletId: vars.outletId,
                  businessDate: activeBusinessDate,
                  actualPreppedQty: updatedTargetTask?.actualPreppedQty,
                },
                createdAtMyt: nowMyt,
              }),
            }),
          );
        }
        return optimisticState;
      }

      try {
        const syncedTask = await patchPrepTask(vars.taskId, {
          outletId: vars.outletId,
          businessDate: activeBusinessDate,
          actualPreppedQty: updatedTargetTask.actualPreppedQty,
          idempotencyKey,
        });
        queryClient.setQueryData<PrepTodayResponse>(
          sisaQueryKeys.todayPrep(vars.outletId),
          (old) =>
            old
              ? {
                  ...old,
                  tasks: old.tasks.map((t) =>
                    t.taskId === syncedTask.taskId ? syncedTask : t,
                  ),
                }
              : old,
        );
        return updateStorage<TodayPrepPersistedState>(
          STORAGE_KEYS.TODAY_PREP_STATE,
          getDefaultTodayPrepState(),
          (prev) => {
            const existing = getOwnOutletTasks(prev.tasksByOutlet, vars.outletId) ?? [];
            const merged = existing.map((t) =>
              t.taskId === syncedTask.taskId ? syncedTask : t,
            );
            return {
              ...prev,
              tasksByOutlet: cloneAndSetOutletTasks(
                prev.tasksByOutlet,
                vars.outletId,
                merged,
              ),
              lastSyncedAtMyt: getNowMytIsoString(),
            };
          },
        );
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          return updateStorage<TodayPrepPersistedState>(
            STORAGE_KEYS.TODAY_PREP_STATE,
            getDefaultTodayPrepState(),
            (prev) => ({
              ...prev,
              pendingMutations: enqueuePendingMutation(prev, {
                idempotencyKey,
                endpoint: `/v1/prep/tasks/${vars.taskId}`,
                method: 'PATCH',
                payload: {
                  outletId: vars.outletId,
                  businessDate: activeBusinessDate,
                  actualPreppedQty: updatedTargetTask?.actualPreppedQty,
                },
                createdAtMyt: nowMyt,
              }),
            }),
          );
        }
        throw err;
      }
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

/** Replay queued /v1/prep/tasks/* and /v1/waste-logs mutations; pauses safely on 401 expiry. */
export async function replayPendingMutationsNow(
  queryClient?: QueryClient,
): Promise<TodayPrepPersistedState> {
  const probe = await probeApiReachability();
  const current = readStorage<TodayPrepPersistedState>(
    STORAGE_KEYS.TODAY_PREP_STATE,
    getDefaultTodayPrepState(),
  );

  if (!probe.reachable) {
    if (
      probe.mode === 'static_html' &&
      (typeof navigator === 'undefined' || navigator.onLine)
    ) {
      return updateStorage<TodayPrepPersistedState>(
        STORAGE_KEYS.TODAY_PREP_STATE,
        getDefaultTodayPrepState(),
        (prev) => ({
          ...prev,
          pendingMutations: [],
          lastSyncedAtMyt: getNowMytIsoString(),
        }),
      );
    }
    return current;
  }

  const queue = current.pendingMutations ?? [];
  const remaining: PendingMutation[] = [];
  const blockedTaskIds = new Set<string>();
  const syncedTasksByOutlet = new Map<string, PrepTask[]>();
  const syncedWasteByKey = new Map<string, WasteLogEntry>();
  let pausedOnAuth = false;

  for (let idx = 0; idx < queue.length; idx += 1) {
    const mutation = queue[idx];

    if (mutation.endpoint === '/v1/waste-logs') {
      const payload =
        mutation.payload && typeof mutation.payload === 'object'
          ? (mutation.payload as Record<string, unknown>)
          : {};
      try {
        const created = await createWasteLog({
          outletId: String(payload.outletId ?? current.selectedOutletId),
          itemId: String(payload.itemId ?? ''),
          qtyUnits: Math.max(1, Math.round(Number(payload.qtyUnits) || 1)),
          ...(typeof payload.kg === 'number' && Number.isFinite(payload.kg)
            ? { kg: payload.kg }
            : {}),
          reason: (payload.reason as WasteReason) ?? 'other',
          ...(typeof payload.notes === 'string' && payload.notes.trim()
            ? { notes: payload.notes.trim() }
            : {}),
          ...(typeof payload.businessDate === 'string'
            ? { businessDate: payload.businessDate }
            : {}),
          idempotencyKey: mutation.idempotencyKey,
        });
        syncedWasteByKey.set(mutation.idempotencyKey, created);
      } catch (err) {
        if (err instanceof SisaApiHttpError && err.status === 401) {
          pausedOnAuth = true;
          markReplayPausedForReauth();
          remaining.push(...queue.slice(idx));
          break;
        }
        if (
          err instanceof SisaApiHttpError &&
          err.status >= 400 &&
          err.status < 500 &&
          err.status !== 403 &&
          err.status !== 408 &&
          err.status !== 429
        ) {
          continue;
        }
        remaining.push(mutation);
      }
      continue;
    }

    if (!mutation.endpoint.startsWith('/v1/prep/tasks/')) {
      remaining.push(mutation);
      continue;
    }

    const taskId = mutation.endpoint.slice('/v1/prep/tasks/'.length);
    // Preserve strict per-task FIFO order when an earlier mutation for the same task failed transiently
    if (blockedTaskIds.has(taskId)) {
      remaining.push(mutation);
      continue;
    }
    const payload =
      mutation.payload && typeof mutation.payload === 'object'
        ? (mutation.payload as Record<string, unknown>)
        : {};
    try {
      const updated = await patchPrepTask(taskId, {
        outletId:
          typeof payload.outletId === 'string'
            ? payload.outletId
            : current.selectedOutletId,
        businessDate:
          typeof payload.businessDate === 'string'
            ? payload.businessDate
            : current.businessDate || SAMPLE_BUSINESS_DATE,
        ...(payload.status === 'pending' ||
        payload.status === 'completed' ||
        payload.status === 'skipped'
          ? { status: payload.status }
          : {}),
        ...(typeof payload.actualPreppedQty === 'number' ||
        payload.actualPreppedQty === null
          ? { actualPreppedQty: payload.actualPreppedQty }
          : {}),
        idempotencyKey: mutation.idempotencyKey,
      });
      const list = syncedTasksByOutlet.get(updated.outletId) ?? [];
      list.push(updated);
      syncedTasksByOutlet.set(updated.outletId, list);
    } catch (err) {
      if (err instanceof SisaApiHttpError && err.status === 401) {
        pausedOnAuth = true;
        markReplayPausedForReauth();
        remaining.push(...queue.slice(idx));
        break;
      }
      // Drop permanent 4xx rejections (except auth/rate-limit/timeout) so stale mutations do not block replay
      if (
        err instanceof SisaApiHttpError &&
        err.status >= 400 &&
        err.status < 500 &&
        err.status !== 403 &&
        err.status !== 408 &&
        err.status !== 429
      ) {
        continue;
      }
      blockedTaskIds.add(taskId);
      remaining.push(mutation);
    }
  }

  if (syncedWasteByKey.size > 0) {
    updateStorage<WasteLogEntry[]>(
      STORAGE_KEYS.WASTE_LOGS,
      FIXTURE_INITIAL_WASTE_LOGS,
      (prevLogs) => {
        const replaced = prevLogs.map((entry) =>
          entry.idempotencyKey && syncedWasteByKey.has(entry.idempotencyKey)
            ? (syncedWasteByKey.get(entry.idempotencyKey) as WasteLogEntry)
            : entry,
        );
        const existingKeys = new Set(replaced.map((e) => e.idempotencyKey).filter(Boolean));
        const extra = Array.from(syncedWasteByKey.values()).filter(
          (e) => !e.idempotencyKey || !existingKeys.has(e.idempotencyKey),
        );
        return [...extra, ...replaced];
      },
    );
  }

  if (!pausedOnAuth && remaining.length === 0) {
    clearReplayPausedForReauth();
  }

  const nowMyt = getNowMytIsoString();
  const saved = updateStorage<TodayPrepPersistedState>(
    STORAGE_KEYS.TODAY_PREP_STATE,
    getDefaultTodayPrepState(),
    (prev) => {
      let nextMap = prev.tasksByOutlet;
      for (const [outletKey, syncedTasks] of syncedTasksByOutlet.entries()) {
        const existing = getOwnOutletTasks(nextMap, outletKey) ?? [];
        const byId = new Map(syncedTasks.map((t) => [t.taskId, t]));
        const merged = existing.map((t) => byId.get(t.taskId) ?? t);
        // Re-apply remaining failed mutations so newer local edits are not overwritten by older synced ones
        const overlaid = overlayPendingPrepMutations(merged, outletKey, remaining);
        nextMap = cloneAndSetOutletTasks(nextMap, outletKey, overlaid);
      }
      return {
        ...prev,
        tasksByOutlet: nextMap,
        pendingMutations: remaining,
        lastSyncedAtMyt: remaining.length === 0 ? nowMyt : prev.lastSyncedAtMyt,
      };
    },
  );

  if (queryClient) {
    void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayMeta });
    void queryClient.invalidateQueries({ queryKey: ['app', 'today-prep'] });
    if (syncedWasteByKey.size > 0) {
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.wasteLogs });
      void queryClient.invalidateQueries({ queryKey: ['app', 'waste-summary'] });
    }
  }

  return saved;
}

export function useSyncTodayNowMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => replayPendingMutationsNow(queryClient),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayMeta });
      void queryClient.invalidateQueries({ queryKey: ['app', 'today-prep'] });
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.wasteLogs });
      void queryClient.invalidateQueries({ queryKey: ['app', 'waste-summary'] });
    },
  });
}

// --- Section 10: Slice 4 Waste Log Mutation ---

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

      const safeQty = Math.max(1, Math.round(vars.qtyUnits));
      const validKg =
        typeof vars.kg === 'number' && Number.isFinite(vars.kg) && vars.kg > 0
          ? Number(vars.kg.toFixed(2))
          : undefined;
      const trimmedNotes = vars.notes?.trim() ? vars.notes.trim() : undefined;
      const idempotencyKey = `waste_${vars.outletId}_${item.itemId}_${nextUniqueSuffix()}`;

      const requestBody = {
        outletId: vars.outletId,
        itemId: item.itemId,
        qtyUnits: safeQty,
        ...(validKg !== undefined ? { kg: validKg } : {}),
        reason: vars.reason,
        ...(trimmedNotes ? { notes: trimmedNotes } : {}),
        ...(vars.businessDate ? { businessDate: vars.businessDate } : {}),
        idempotencyKey,
      };

      const isOffline = typeof navigator !== 'undefined' ? !navigator.onLine : false;
      const probe = isOffline
        ? { reachable: false, mode: 'unreachable' as const }
        : await probeApiReachability();
      let shouldQueuePending = isOffline || probe.mode === 'unreachable';

      if (probe.reachable) {
        try {
          const created = await createWasteLog(requestBody);
          const updated = updateStorage<WasteLogEntry[]>(
            STORAGE_KEYS.WASTE_LOGS,
            FIXTURE_INITIAL_WASTE_LOGS,
            (prev) => [created, ...prev],
          );
          return { newEntry: created, updated };
        } catch (err) {
          if (!(err instanceof SisaApiUnavailableError)) {
            throw err;
          }
          shouldQueuePending = true;
        }
      }

      const computedKg =
        validKg ?? Number((safeQty * item.unitWeightKg).toFixed(2));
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
        notes: trimmedNotes,
        loggedAt: nowMyt,
        idempotencyKey,
      };

      const updated = updateStorage<WasteLogEntry[]>(
        STORAGE_KEYS.WASTE_LOGS,
        FIXTURE_INITIAL_WASTE_LOGS,
        (prev) => [newEntry, ...prev],
      );

      // Enqueue offline waste log into shared pendingMutations[] so it replays cleanly on reconnect/re-auth
      if (shouldQueuePending) {
        updateStorage<TodayPrepPersistedState>(
          STORAGE_KEYS.TODAY_PREP_STATE,
          getDefaultTodayPrepState(),
          (prev) => ({
            ...prev,
            pendingMutations: enqueuePendingMutation(prev, {
              idempotencyKey,
              endpoint: '/v1/waste-logs',
              method: 'POST',
              payload: requestBody,
              createdAtMyt: nowMyt,
            }),
          }),
        );
      }
      return { newEntry, updated };
    },
    onSuccess: (res) => {
      queryClient.setQueryData(sisaQueryKeys.wasteLogs, res.updated);
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.wasteLogs });
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.todayMeta });
      void queryClient.invalidateQueries({ queryKey: ['app', 'waste-summary'] });
    },
  });
}

// --- Section 11: Slice 3 Model Promotion & Backtest Trigger Mutations ---

export function usePromoteModelMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (vars: { modelVersionId: string }) => {
      const nowMyt = getNowMytIsoString();

      if (await checkApiReachable()) {
        try {
          const resp = await promoteModel(vars.modelVersionId);
          const serverPromotedBy =
            resp.versions.find((v) => v.modelVersionId === vars.modelVersionId)?.promotedBy ??
            getCurrentSession()?.userId ??
            'usr_ds_admin';
          return updateStorage<ModelChampionPersistedState>(
            STORAGE_KEYS.MODEL_CHAMPION,
            getDefaultModelChampionState(),
            (prev) => ({
              championModelId: resp.championModelId,
              versions: resp.versions,
              promotedHistory: [
                {
                  modelVersionId: vars.modelVersionId,
                  promotedAtMyt: nowMyt,
                  promotedBy: serverPromotedBy,
                },
                ...(prev.promotedHistory ?? []),
              ],
            }),
          );
        } catch (err) {
          // Propagate 4xx gate rejections (e.g. 422 PROMOTION_GATE_FAILED) without mutating local champion
          if (!(err instanceof SisaApiUnavailableError)) {
            throw err;
          }
        }
      }

      const localActorId = getCurrentSession()?.userId ?? 'usr_ds_admin';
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
                promotedBy: localActorId,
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
              promotedBy: localActorId,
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
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.backtests });
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.publicModelCard });
      void queryClient.invalidateQueries({ queryKey: ['app', 'forecasts'] });
      void queryClient.invalidateQueries({ queryKey: ['app', 'today-prep'] });
    },
  });
}

export function useTriggerModelBacktestMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (nFolds?: number) => {
      return triggerModelBacktest(nFolds ?? 4);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.models });
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.backtests });
    },
  });
}

// --- Section 12: Slice 4 Settings Mutations & Newsvendor Re-Projection ---

function hasOutletChanged(prev: Outlet, next: Outlet): boolean {
  return (
    prev.code !== next.code ||
    prev.name !== next.name ||
    prev.state !== next.state ||
    prev.weekendPattern !== next.weekendPattern ||
    prev.schoolGroup !== next.schoolGroup ||
    prev.businessDayCutoffHour !== next.businessDayCutoffHour ||
    prev.halalStatus !== next.halalStatus ||
    prev.posProvider !== next.posProvider ||
    prev.isActive !== next.isActive ||
    JSON.stringify(prev.operatingHours) !== JSON.stringify(next.operatingHours) ||
    JSON.stringify(prev.stations) !== JSON.stringify(next.stations)
  );
}

function hasItemChanged(prev: MenuItem, next: MenuItem): boolean {
  return (
    prev.name !== next.name ||
    prev.category !== next.category ||
    prev.station !== next.station ||
    prev.unit !== next.unit ||
    prev.unitWeightKg !== next.unitWeightKg ||
    prev.batchSize !== next.batchSize ||
    prev.shelfLifeHours !== next.shelfLifeHours ||
    prev.unitCostMyr !== next.unitCostMyr ||
    prev.sellingPriceMyr !== next.sellingPriceMyr ||
    prev.disposalCostMyr !== next.disposalCostMyr ||
    prev.salvageValueMyr !== next.salvageValueMyr ||
    prev.isActive !== next.isActive ||
    JSON.stringify(prev.posAliases) !== JSON.stringify(next.posAliases) ||
    JSON.stringify(prev.outletOverrides) !== JSON.stringify(next.outletOverrides)
  );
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

      let syncedOutlets = draft.outlets;
      let syncedItems = normalizedItems;

      if (await checkApiReachable()) {
        try {
          const prevOutletMap = new Map(current.outlets.map((o) => [o.outletId, o]));
          const nextOutlets: Outlet[] = [];
          for (const outlet of draft.outlets) {
            const prevOutlet = prevOutletMap.get(outlet.outletId);
            if (!prevOutlet) {
              nextOutlets.push(
                await createOutlet({
                  outletId: outlet.outletId,
                  code: outlet.code,
                  name: outlet.name,
                  state: outlet.state,
                  weekendPattern: outlet.weekendPattern,
                  schoolGroup: outlet.schoolGroup,
                  timezone: outlet.timezone,
                  businessDayCutoffHour: outlet.businessDayCutoffHour,
                  halalStatus: outlet.halalStatus,
                  operatingHours: outlet.operatingHours,
                  location: outlet.location,
                  stations: outlet.stations,
                  posProvider: outlet.posProvider,
                  isActive: outlet.isActive,
                }),
              );
            } else if (hasOutletChanged(prevOutlet, outlet)) {
              nextOutlets.push(
                await patchOutlet(outlet.outletId, {
                  code: outlet.code,
                  name: outlet.name,
                  state: outlet.state,
                  weekendPattern: outlet.weekendPattern,
                  schoolGroup: outlet.schoolGroup,
                  businessDayCutoffHour: outlet.businessDayCutoffHour,
                  halalStatus: outlet.halalStatus,
                  operatingHours: outlet.operatingHours,
                  stations: outlet.stations,
                  posProvider: outlet.posProvider,
                  isActive: outlet.isActive,
                }),
              );
            } else {
              nextOutlets.push(outlet);
            }
          }

          const prevItemMap = new Map(current.items.map((it) => [it.itemId, it]));
          const nextItems: MenuItem[] = [];
          for (const item of normalizedItems) {
            const prevItem = prevItemMap.get(item.itemId);
            if (!prevItem) {
              nextItems.push(
                await createItem({
                  itemId: item.itemId,
                  skuCode: item.skuCode,
                  name: item.name,
                  category: item.category,
                  station: item.station,
                  unit: item.unit,
                  unitWeightKg: item.unitWeightKg,
                  batchSize: item.batchSize,
                  shelfLifeHours: item.shelfLifeHours,
                  unitCostMyr: item.unitCostMyr,
                  sellingPriceMyr: item.sellingPriceMyr,
                  disposalCostMyr: item.disposalCostMyr,
                  salvageValueMyr: item.salvageValueMyr,
                  posAliases: item.posAliases,
                  outletOverrides: item.outletOverrides,
                  isActive: item.isActive,
                }),
              );
            } else if (hasItemChanged(prevItem, item)) {
              nextItems.push(
                await patchItem(item.itemId, {
                  name: item.name,
                  category: item.category,
                  station: item.station,
                  unit: item.unit,
                  unitWeightKg: item.unitWeightKg,
                  batchSize: item.batchSize,
                  shelfLifeHours: item.shelfLifeHours,
                  unitCostMyr: item.unitCostMyr,
                  sellingPriceMyr: item.sellingPriceMyr,
                  disposalCostMyr: item.disposalCostMyr,
                  salvageValueMyr: item.salvageValueMyr,
                  posAliases: item.posAliases,
                  outletOverrides: item.outletOverrides,
                  isActive: item.isActive,
                }),
              );
            } else {
              nextItems.push(item);
            }
          }

          syncedOutlets = nextOutlets;
          syncedItems = nextItems;
        } catch (err) {
          if (!(err instanceof SisaApiUnavailableError)) {
            throw err;
          }
        }
      }

      const savedSettings = writeStorage<SettingsPersistedState>(STORAGE_KEYS.SETTINGS, {
        ...draft,
        outlets: syncedOutlets,
        items: syncedItems,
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

// --- Section 13: Phase 5 Auth Config & DS Admin User Management Queries ---

export function useAuthConfig() {
  return useQuery<AuthConfigResponse>({
    queryKey: sisaQueryKeys.authConfig,
    queryFn: async () => {
      try {
        return await fetchAuthConfig();
      } catch (err) {
        if (err instanceof SisaApiUnavailableError) {
          // Fail closed when offline: never synthesize demo quick-login accounts on client
          return { demoLoginEnabled: false, appEnv: 'offline', demoAccounts: [] };
        }
        throw err;
      }
    },
    staleTime: 30_000,
  });
}

export function useUsersList(enabled = true) {
  return useQuery<{ items: AdminUser[] }>({
    queryKey: sisaQueryKeys.users,
    enabled,
    queryFn: () => fetchUsers(),
  });
}

export function useCreateUserMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: UserCreateBody) => createUser(body),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.users });
    },
  });
}

export function usePatchUserMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (vars: { userId: string; body: UserPatchBody }) =>
      patchUser(vars.userId, vars.body),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sisaQueryKeys.users });
    },
  });
}
