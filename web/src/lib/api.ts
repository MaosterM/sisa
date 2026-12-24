import type { QueryClient } from '@tanstack/react-query';
import {
  advanceAuthEpoch,
  clearReplayPausedForReauth,
  getAccessToken,
  getAuthEpoch,
  getCsrfToken,
  getCurrentSession,
  getRegisteredQueryClient,
  isReplayPausedForReauth,
  markReplayPausedForReauth,
  navigateToLogin,
  setAuthTokens,
  setSessionProfile,
  triggerSameUserReauth,
} from '@/lib/auth';
import {
  clearAllTenantAndUserState,
  getPendingMutationsCount,
  isSafeIdentifierKey,
  readOfflineSessionProfile,
  registerTenantWipeHook,
  writeOfflineSessionProfile,
} from '@/lib/storage';
import type {
  AdminUser,
  AuthConfigResponse,
  AuthMeResponse,
  AuthSessionProfile,
  AuthTokenResponse,
  BacktestTriggerResponse,
  DataQualityReport,
  ForecastGridRow,
  ForecastSeriesResponse,
  HalalStatus,
  HealthzResponse,
  MenuItem,
  MenuItemUnit,
  ModelBacktestsResponse,
  ModelsListResponse,
  ModelVersion,
  OperatingHours,
  Outlet,
  OutletItemOverride,
  OutletLocation,
  PaginatedResponse,
  PosProvider,
  PosWebhookResponse,
  PrepTask,
  PrepTaskStatus,
  PrepTodayResponse,
  PromotionGateDetail,
  PublicModelCardResponse,
  SchoolGroup,
  UserCreateBody,
  UserPatchBody,
  WasteLogEntry,
  WasteReason,
  WasteSummaryResponse,
  WeekendPattern,
} from '@/types/domain';

// --- Section 1: Configuration & Typed Errors ---

const PROBE_TTL_MS = 5_000;
const PROBE_TIMEOUT_MS = 2_500;
const REQUEST_TIMEOUT_MS = 10_000;

/** Resolve configured API base URL (empty string for same-origin proxy / Nginx). */
export function getApiBaseUrl(): string {
  return (import.meta.env.VITE_API_URL ?? '').trim().replace(/\/+$/, '');
}

/** Structured 4xx HTTP error returned by FastAPI /v1 endpoints (never treated as offline). */
export class SisaApiHttpError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string;
  readonly failedGates?: PromotionGateDetail[];

  constructor(
    status: number,
    code: string,
    detail: string,
    failedGates?: PromotionGateDetail[],
  ) {
    super(detail || `API HTTP ${status} (${code})`);
    this.name = 'SisaApiHttpError';
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.failedGates = failedGates;
  }
}

/** Transport, timeout, 5xx, or static-SPA-HTML fallback error triggering offline fallback. */
export class SisaApiUnavailableError extends Error {
  readonly causeError?: unknown;

  constructor(message = 'Sisa API is unreachable', causeError?: unknown) {
    super(message);
    this.name = 'SisaApiUnavailableError';
    this.causeError = causeError;
  }
}

// --- Section 2: Single-Flight Refresh & Unrecoverable Auth Failure Handling ---

let inFlightRefreshPromise: Promise<AuthTokenResponse | null> | null = null;
let inFlightSessionBootstrap: Promise<AuthSessionProfile | null> | null = null;

/** Handle unrecoverable 401/403 refresh failures safely for shared tablets. */
async function handleUnrecoverableAuthFailure(): Promise<void> {
  const hasExistingSession =
    getCurrentSession() !== null || readOfflineSessionProfile() !== null;
  if (getPendingMutationsCount() > 0 && hasExistingSession) {
    // Preserve queued offline mutations until same-user re-auth or explicit wipe
    markReplayPausedForReauth();
    return;
  }
  await clearAllTenantAndUserState(getRegisteredQueryClient());
  navigateToLogin();
}

/** Deduplicate concurrent 401 refresh calls so single-use refresh tokens never trigger reuse revocation. */
export async function refreshSessionSingleFlight(): Promise<AuthTokenResponse | null> {
  if (!inFlightRefreshPromise) {
    const startEpoch = getAuthEpoch();
    const promise = requestJson<AuthTokenResponse>(
      '/v1/auth/refresh',
      { method: 'POST', body: JSON.stringify({}) },
      {
        authenticated: false,
        withCredentials: true,
        includeCsrf: true,
        skipAuthRefresh: true,
      },
    )
      .then((resp) => {
        // Discard stale refresh result if a logout/wipe happened while request was in flight
        if (startEpoch !== getAuthEpoch()) {
          return null;
        }
        setAuthTokens(resp.accessToken, resp.csrfToken);
        return resp;
      })
      .finally(() => {
        // Only clear if this promise is still the active in-flight refresh
        if (inFlightRefreshPromise === promise) {
          inFlightRefreshPromise = null;
        }
      });
    inFlightRefreshPromise = promise;
  }
  return inFlightRefreshPromise;
}

// --- Section 3: /healthz Reachability Probe & Cache ---

export type ApiProbeMode = 'ok' | 'static_html' | 'unreachable';

interface ProbeCacheEntry {
  reachable: boolean;
  mode: ApiProbeMode;
  expiresAt: number;
  fetchRef: typeof globalThis.fetch | undefined;
}

let probeCache: ProbeCacheEntry | null = null;
let inFlightProbe: Promise<{ reachable: boolean; mode: ApiProbeMode }> | null = null;

/** Reset cached /healthz reachability status (used on connectivity events & Vitest isolation). */
export function resetApiProbeCacheForTests(): void {
  probeCache = null;
  inFlightProbe = null;
  inFlightRefreshPromise = null;
  inFlightSessionBootstrap = null;
}

registerTenantWipeHook(() => {
  probeCache = null;
  inFlightProbe = null;
  inFlightRefreshPromise = null;
  inFlightSessionBootstrap = null;
});

if (typeof window !== 'undefined') {
  window.addEventListener('online', resetApiProbeCacheForTests);
  window.addEventListener('offline', resetApiProbeCacheForTests);
}

/** Execute a fetch with a cross-environment AbortController timeout. */
async function fetchWithTimeout(
  input: string,
  init: RequestInit,
  timeoutMs: number,
): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(input, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function runHealthzProbe(): Promise<{ reachable: boolean; mode: ApiProbeMode }> {
  if (typeof navigator !== 'undefined' && !navigator.onLine) {
    return { reachable: false, mode: 'unreachable' };
  }
  if (typeof fetch !== 'function') {
    return { reachable: false, mode: 'unreachable' };
  }

  const baseUrl = getApiBaseUrl();
  try {
    const res = await fetchWithTimeout(
      `${baseUrl}/healthz`,
      {
        method: 'GET',
        cache: 'no-store',
        headers: { Accept: 'application/json' },
      },
      PROBE_TIMEOUT_MS,
    );
    if (!res.ok) {
      return { reachable: false, mode: 'unreachable' };
    }
    const contentType = (res.headers.get('content-type') ?? '').toLowerCase();
    // Static `vite preview` serves index.html (200 text/html) for unknown routes when no API proxy exists
    if (contentType.includes('text/html')) {
      return { reachable: false, mode: 'static_html' };
    }
    const payload = (await res.json()) as Partial<HealthzResponse> | null;
    if (payload && typeof payload === 'object' && payload.status === 'ok') {
      return { reachable: true, mode: 'ok' };
    }
    return { reachable: false, mode: 'unreachable' };
  } catch {
    return { reachable: false, mode: 'unreachable' };
  }
}

/** Probe GET /healthz with short TTL cache to decide live API vs clean offline fallback. */
export async function probeApiReachability(): Promise<{
  reachable: boolean;
  mode: ApiProbeMode;
}> {
  if (typeof navigator !== 'undefined' && !navigator.onLine) {
    return { reachable: false, mode: 'unreachable' };
  }

  const now = Date.now();
  const currentFetch = typeof fetch === 'function' ? fetch : undefined;
  if (probeCache && probeCache.expiresAt > now && probeCache.fetchRef === currentFetch) {
    return { reachable: probeCache.reachable, mode: probeCache.mode };
  }

  if (!inFlightProbe) {
    inFlightProbe = runHealthzProbe()
      .then((result) => {
        probeCache = {
          reachable: result.reachable,
          mode: result.mode,
          expiresAt: Date.now() + PROBE_TTL_MS,
          fetchRef: currentFetch,
        };
        return result;
      })
      .finally(() => {
        inFlightProbe = null;
      });
  }

  return inFlightProbe;
}

export async function checkApiReachable(): Promise<boolean> {
  const result = await probeApiReachability();
  return result.reachable;
}

// --- Section 4: Low-Level HTTP Request Helper (Bearer JWT + CSRF + Single-Flight 401 Retry) ---

interface RequestOptions {
  authenticated?: boolean;
  withCredentials?: boolean;
  includeCsrf?: boolean;
  skipAuthRefresh?: boolean;
  timeoutMs?: number;
  _retried?: boolean;
}

async function requestJson<T>(
  path: string,
  init: RequestInit = {},
  options: RequestOptions = {},
): Promise<T> {
  if (typeof navigator !== 'undefined' && !navigator.onLine) {
    throw new SisaApiUnavailableError('Browser is offline');
  }
  if (typeof fetch !== 'function') {
    throw new SisaApiUnavailableError('fetch is unavailable in this environment');
  }

  const authenticated = options.authenticated ?? true;
  const headers = new Headers(init.headers);
  if (!headers.has('Accept')) {
    headers.set('Accept', 'application/json');
  }
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  if (options.includeCsrf) {
    const csrf = getCsrfToken();
    if (csrf) {
      headers.set('X-Sisa-CSRF', csrf);
    }
  }

  const requestEpoch = getAuthEpoch();
  if (authenticated) {
    let token = getAccessToken();
    if (!token) {
      try {
        await refreshSessionSingleFlight();
      } catch (err) {
        if (requestEpoch !== getAuthEpoch()) {
          throw new SisaApiUnavailableError('Session invalidated while request was in flight', err);
        }
        if (err instanceof SisaApiHttpError && (err.status === 401 || err.status === 403)) {
          await handleUnrecoverableAuthFailure();
          throw new SisaApiHttpError(401, err.code, err.detail);
        }
        throw err;
      }
      if (requestEpoch !== getAuthEpoch()) {
        throw new SisaApiUnavailableError('Session invalidated while request was in flight');
      }
      token = getAccessToken();
      if (!token) {
        await handleUnrecoverableAuthFailure();
        throw new SisaApiHttpError(401, 'MISSING_CALLER_CONTEXT', 'Authentication required');
      }
    }
    headers.set('Authorization', `Bearer ${token}`);
  }

  const fetchInit: RequestInit = {
    ...init,
    headers,
    ...(options.withCredentials ? { credentials: 'include' as const } : {}),
  };

  let res: Response;
  try {
    res = await fetchWithTimeout(
      `${getApiBaseUrl()}${path}`,
      fetchInit,
      options.timeoutMs ?? REQUEST_TIMEOUT_MS,
    );
  } catch (err) {
    throw new SisaApiUnavailableError('Network request failed', err);
  }

  if (authenticated && requestEpoch !== getAuthEpoch()) {
    throw new SisaApiUnavailableError('Session invalidated while request was in flight');
  }

  if (res.status >= 500) {
    throw new SisaApiUnavailableError(`Backend HTTP ${res.status}`);
  }

  // On 401 for protected routes, execute single-flight refresh + single retry
  if (res.status === 401 && authenticated && !options.skipAuthRefresh && !options._retried) {
    try {
      const refreshed = await refreshSessionSingleFlight();
      if (refreshed && requestEpoch === getAuthEpoch()) {
        return requestJson<T>(path, init, { ...options, _retried: true });
      }
      // Abort without wiping if a logout/login superseded this request's authEpoch
      if (requestEpoch !== getAuthEpoch()) {
        throw new SisaApiUnavailableError('Session invalidated while request was in flight');
      }
    } catch (refreshErr) {
      if (refreshErr instanceof SisaApiUnavailableError) {
        throw refreshErr;
      }
      if (requestEpoch !== getAuthEpoch()) {
        throw new SisaApiUnavailableError('Session invalidated while request was in flight', refreshErr);
      }
      await handleUnrecoverableAuthFailure();
      if (refreshErr instanceof SisaApiHttpError) {
        throw new SisaApiHttpError(401, refreshErr.code, refreshErr.detail);
      }
      throw new SisaApiHttpError(401, 'TOKEN_REFRESH_FAILED', 'Session expired. Please sign in again.');
    }
    await handleUnrecoverableAuthFailure();
    throw new SisaApiHttpError(401, 'TOKEN_REFRESH_FAILED', 'Session expired. Please sign in again.');
  }

  if (!res.ok) {
    let code = `HTTP_${res.status}`;
    let detail = `Request failed with status ${res.status}`;
    let failedGates: PromotionGateDetail[] | undefined;
    try {
      const body = (await res.json()) as {
        code?: unknown;
        detail?: unknown;
        failedGates?: unknown;
      };
      if (typeof body.code === 'string' && body.code.length > 0) {
        code = body.code;
      }
      if (typeof body.detail === 'string' && body.detail.length > 0) {
        detail = body.detail;
      }
      if (Array.isArray(body.failedGates)) {
        failedGates = body.failedGates as PromotionGateDetail[];
      }
    } catch {
      // Non-JSON 4xx error body fallback
    }
    throw new SisaApiHttpError(res.status, code, detail, failedGates);
  }

  const contentType = (res.headers.get('content-type') ?? '').toLowerCase();
  if (contentType.includes('text/html')) {
    throw new SisaApiUnavailableError('Received static HTML instead of API JSON');
  }

  try {
    return (await res.json()) as T;
  } catch (err) {
    throw new SisaApiUnavailableError('Invalid JSON response from API', err);
  }
}

// --- Section 5: Null-to-Undefined Normalizers for Strict storage.ts ---

/** Strip null values from optional OutletItemOverride fields so storage.ts validation stays strict. */
export function normalizeOutletOverride(
  raw: Record<string, unknown>,
): OutletItemOverride {
  const out: OutletItemOverride = {};
  if (typeof raw.sellingPriceMyr === 'number') out.sellingPriceMyr = raw.sellingPriceMyr;
  if (typeof raw.unitCostMyr === 'number') out.unitCostMyr = raw.unitCostMyr;
  if (typeof raw.disposalCostMyr === 'number') out.disposalCostMyr = raw.disposalCostMyr;
  if (typeof raw.salvageValueMyr === 'number') out.salvageValueMyr = raw.salvageValueMyr;
  if (typeof raw.marginCuMyr === 'number') out.marginCuMyr = raw.marginCuMyr;
  if (typeof raw.wasteCostCoMyr === 'number') out.wasteCostCoMyr = raw.wasteCostCoMyr;
  if (typeof raw.criticalRatio === 'number') out.criticalRatio = raw.criticalRatio;
  if (typeof raw.batchSize === 'number') out.batchSize = raw.batchSize;
  if (typeof raw.isActive === 'boolean') out.isActive = raw.isActive;
  return out;
}

type RawOperatingHours = OperatingHours & { is24H?: boolean };

/** Normalize Outlet DTO, mapping FastAPI OperatingHours.is24H -> frontend is24h for storage.ts. */
export function normalizeOutlet(raw: Outlet): Outlet {
  const rawOh = (raw.operatingHours ?? {
    openHour: 7,
    closeHour: 22,
    is24h: false,
  }) as RawOperatingHours;
  const normalized: Outlet = {
    ...raw,
    operatingHours: {
      openHour: typeof rawOh.openHour === 'number' ? rawOh.openHour : 7,
      closeHour: typeof rawOh.closeHour === 'number' ? rawOh.closeHour : 22,
      is24h: Boolean(rawOh.is24h ?? rawOh.is24H),
    },
    stations: Array.isArray(raw.stations) ? raw.stations : [],
  };
  if (raw.location === null || raw.location === undefined) {
    delete normalized.location;
  }
  if (raw.createdAt === null || raw.createdAt === undefined) {
    delete normalized.createdAt;
  }
  return normalized;
}

export function normalizeMenuItem(raw: MenuItem): MenuItem {
  const overrides: Record<string, OutletItemOverride> = {};
  if (raw.outletOverrides && typeof raw.outletOverrides === 'object') {
    for (const [k, v] of Object.entries(raw.outletOverrides)) {
      if (isSafeIdentifierKey(k) && v && typeof v === 'object') {
        overrides[k] = normalizeOutletOverride(v as Record<string, unknown>);
      }
    }
  }
  return {
    ...raw,
    posAliases: Array.isArray(raw.posAliases) ? raw.posAliases : [],
    outletOverrides: overrides,
  };
}

export function normalizePrepTask(raw: PrepTask): PrepTask {
  const normalized: PrepTask = {
    ...raw,
    drivers: Array.isArray(raw.drivers) ? raw.drivers : [],
  };
  if (raw.updatedAt === null || raw.updatedAt === undefined) {
    delete normalized.updatedAt;
  }
  if (raw.idempotencyKey === null || raw.idempotencyKey === undefined) {
    delete normalized.idempotencyKey;
  }
  return normalized;
}

export function normalizePrepTodayResponse(raw: PrepTodayResponse): PrepTodayResponse {
  return {
    ...raw,
    tasks: Array.isArray(raw.tasks) ? raw.tasks.map(normalizePrepTask) : [],
  };
}

export function normalizeWasteLogEntry(raw: WasteLogEntry): WasteLogEntry {
  const normalized: WasteLogEntry = { ...raw };
  if (raw.itemName === null || raw.itemName === undefined) delete normalized.itemName;
  if (raw.station === null || raw.station === undefined) delete normalized.station;
  if (raw.unitCostMyrSnapshot === null || raw.unitCostMyrSnapshot === undefined) {
    delete normalized.unitCostMyrSnapshot;
  }
  if (raw.notes === null || raw.notes === undefined) delete normalized.notes;
  if (raw.idempotencyKey === null || raw.idempotencyKey === undefined) {
    delete normalized.idempotencyKey;
  }
  return normalized;
}

export function normalizeModelVersion(raw: ModelVersion): ModelVersion {
  return {
    ...raw,
    promotedAt: raw.promotedAt ?? null,
    promotedBy: raw.promotedBy ?? null,
  };
}

export function normalizeDataQualityReport(raw: DataQualityReport): DataQualityReport {
  const normalized: DataQualityReport = {
    totalRows: raw.totalRows,
    validRows: raw.validRows,
    invalidRows: raw.invalidRows,
    duplicateRows: raw.duplicateRows,
    dateSpanDays: raw.dateSpanDays,
    timezoneAssumed: raw.timezoneAssumed,
    unmappedSkus: Array.isArray(raw.unmappedSkus) ? raw.unmappedSkus : [],
    columnMapping: raw.columnMapping ?? {},
    minDateMyt: raw.minDateMyt ?? null,
    maxDateMyt: raw.maxDateMyt ?? null,
  };
  if (raw.posProvider !== undefined && raw.posProvider !== null) {
    normalized.posProvider = raw.posProvider;
  }
  if (raw.invalidReasons !== undefined && raw.invalidReasons !== null) {
    normalized.invalidReasons = raw.invalidReasons;
  }
  if (Array.isArray(raw.warnings)) normalized.warnings = raw.warnings;
  if (Array.isArray(raw.errors)) normalized.errors = raw.errors;
  if (Array.isArray(raw.mappedOutlets)) normalized.mappedOutlets = raw.mappedOutlets;
  if (typeof raw.totalUnitsSold === 'number') normalized.totalUnitsSold = raw.totalUnitsSold;
  if (typeof raw.totalRevenueMyr === 'number') normalized.totalRevenueMyr = raw.totalRevenueMyr;
  if (typeof raw.isReadyToComplete === 'boolean') {
    normalized.isReadyToComplete = raw.isReadyToComplete;
  }
  return normalized;
}

// --- Section 6: Public & Health Endpoints (Slice 5 — No Auth Headers) ---

export async function fetchHealthz(): Promise<HealthzResponse> {
  return requestJson<HealthzResponse>('/healthz', { method: 'GET' }, { authenticated: false });
}

export async function fetchPublicSampleForecast(
  outletId = 'out_bangsar_01',
  itemId = 'itm_curry_puff',
  days = 1,
): Promise<ForecastSeriesResponse> {
  const params = new URLSearchParams({
    outletId,
    itemId,
    days: String(days),
  });
  return requestJson<ForecastSeriesResponse>(
    `/v1/public/sample-forecast?${params.toString()}`,
    { method: 'GET' },
    { authenticated: false },
  );
}

export async function fetchPublicModelCard(): Promise<PublicModelCardResponse> {
  const raw = await requestJson<PublicModelCardResponse>(
    '/v1/public/model-card',
    { method: 'GET' },
    { authenticated: false },
  );
  return {
    ...raw,
    champion: normalizeModelVersion(raw.champion),
    versions: Array.isArray(raw.versions) ? raw.versions.map(normalizeModelVersion) : [],
  };
}

// --- Section 7: Ingestion Endpoints (Slice 1) ---

export async function ingestCsv(
  file: Blob,
  fileName: string,
  columnMapping: Record<string, string>,
  posProvider: PosProvider = 'csv',
): Promise<DataQualityReport> {
  const formData = new FormData();
  formData.append('file', file, fileName);
  formData.append('columnMapping', JSON.stringify(columnMapping));
  formData.append('posProvider', posProvider);

  const raw = await requestJson<DataQualityReport>(
    '/v1/ingest/csv',
    { method: 'POST', body: formData },
    { authenticated: true, timeoutMs: 20_000 },
  );
  return normalizeDataQualityReport(raw);
}

export async function ingestPosWebhook(
  provider: Exclude<PosProvider, 'csv'>,
  events: Record<string, unknown>[],
  chainId?: string,
): Promise<PosWebhookResponse> {
  const path = chainId
    ? `/v1/ingest/pos-webhook/${encodeURIComponent(chainId)}`
    : '/v1/ingest/pos-webhook';
  // POS webhooks use machine HMAC credentials (never browser JWT or caller headers)
  return requestJson<PosWebhookResponse>(
    path,
    {
      method: 'POST',
      body: JSON.stringify({ provider, events }),
    },
    { authenticated: false },
  );
}

// --- Section 8: Today Prep & Forecast Endpoints (Slice 2) ---

export async function fetchPrepToday(
  outletId?: string,
  businessDate?: string,
): Promise<PrepTodayResponse> {
  const params = new URLSearchParams();
  if (outletId) params.set('outletId', outletId);
  if (businessDate) params.set('businessDate', businessDate);
  const qs = params.toString();
  const raw = await requestJson<PrepTodayResponse>(
    `/v1/prep/today${qs ? `?${qs}` : ''}`,
    { method: 'GET' },
  );
  return normalizePrepTodayResponse(raw);
}

export interface PrepTaskPatchBody {
  outletId?: string;
  businessDate?: string;
  status?: PrepTaskStatus;
  actualPreppedQty?: number | null;
  idempotencyKey?: string;
}

export async function patchPrepTask(
  taskId: string,
  body: PrepTaskPatchBody,
): Promise<PrepTask> {
  const raw = await requestJson<PrepTask>(
    `/v1/prep/tasks/${encodeURIComponent(taskId)}`,
    {
      method: 'PATCH',
      body: JSON.stringify(body),
    },
  );
  return normalizePrepTask(raw);
}

export async function fetchForecastSeries(
  outletId: string,
  itemId: string,
  days = 7,
  startDate?: string,
): Promise<ForecastSeriesResponse> {
  const params = new URLSearchParams({
    outletId,
    itemId,
    days: String(days),
  });
  if (startDate) params.set('startDate', startDate);
  return requestJson<ForecastSeriesResponse>(`/v1/forecasts?${params.toString()}`, {
    method: 'GET',
  });
}

export async function fetchForecastsGrid(options: {
  outletId?: string;
  businessDate?: string;
  cursor?: string;
  limit?: number;
} = {}): Promise<PaginatedResponse<ForecastGridRow>> {
  const params = new URLSearchParams();
  if (options.outletId) params.set('outletId', options.outletId);
  if (options.businessDate) params.set('businessDate', options.businessDate);
  if (options.cursor) params.set('cursor', options.cursor);
  if (typeof options.limit === 'number') params.set('limit', String(options.limit));
  const qs = params.toString();
  return requestJson<PaginatedResponse<ForecastGridRow>>(
    `/v1/forecasts/grid${qs ? `?${qs}` : ''}`,
    { method: 'GET' },
  );
}

// --- Section 9: Model Lab & Promotion Endpoints (Slice 3) ---

export async function fetchModels(): Promise<ModelsListResponse> {
  const raw = await requestJson<ModelsListResponse>('/v1/models', { method: 'GET' });
  return {
    championModelId: raw.championModelId,
    versions: Array.isArray(raw.versions) ? raw.versions.map(normalizeModelVersion) : [],
  };
}

export async function fetchModelBacktests(
  modelVersionId: string,
): Promise<ModelBacktestsResponse> {
  return requestJson<ModelBacktestsResponse>(
    `/v1/models/${encodeURIComponent(modelVersionId)}/backtests`,
    { method: 'GET' },
  );
}

export async function promoteModel(modelVersionId: string): Promise<ModelsListResponse> {
  // Server derives promotedBy strictly from verified CallerContext (zero client spoofing)
  const raw = await requestJson<ModelsListResponse>(
    `/v1/models/${encodeURIComponent(modelVersionId)}/promote`,
    {
      method: 'POST',
      body: JSON.stringify({}),
    },
  );
  return {
    championModelId: raw.championModelId,
    versions: Array.isArray(raw.versions) ? raw.versions.map(normalizeModelVersion) : [],
  };
}

export async function triggerModelBacktest(nFolds = 4): Promise<BacktestTriggerResponse> {
  return requestJson<BacktestTriggerResponse>('/v1/models/backtest', {
    method: 'POST',
    body: JSON.stringify({ nFolds }),
  });
}

// --- Section 10: Waste Logs & Settings CRUD Endpoints (Slice 4) ---

export async function fetchWasteLogs(
  outletId?: string,
  cursor?: string,
  limit = 200,
): Promise<PaginatedResponse<WasteLogEntry>> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (outletId && outletId !== 'ALL') params.set('outletId', outletId);
  if (cursor) params.set('cursor', cursor);
  const raw = await requestJson<PaginatedResponse<WasteLogEntry>>(
    `/v1/waste-logs?${params.toString()}`,
    { method: 'GET' },
  );
  return {
    ...raw,
    items: Array.isArray(raw.items) ? raw.items.map(normalizeWasteLogEntry) : [],
  };
}

export interface WasteLogCreateBody {
  outletId: string;
  itemId: string;
  qtyUnits: number;
  kg?: number;
  reason: WasteReason;
  notes?: string;
  businessDate?: string;
  idempotencyKey?: string;
}

export async function createWasteLog(body: WasteLogCreateBody): Promise<WasteLogEntry> {
  const raw = await requestJson<WasteLogEntry>('/v1/waste-logs', {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return normalizeWasteLogEntry(raw);
}

export async function fetchWasteSummary(
  outletId?: string,
  days = 7,
): Promise<WasteSummaryResponse> {
  const params = new URLSearchParams({ days: String(days) });
  if (outletId && outletId !== 'ALL') params.set('outletId', outletId);
  return requestJson<WasteSummaryResponse>(`/v1/waste-logs/summary?${params.toString()}`, {
    method: 'GET',
  });
}

export async function fetchOutlets(): Promise<Outlet[]> {
  const raw = await requestJson<Outlet[]>('/v1/outlets', { method: 'GET' });
  return Array.isArray(raw) ? raw.map(normalizeOutlet) : [];
}

export interface OutletCreateBody {
  outletId?: string;
  code: string;
  name: string;
  state: string;
  weekendPattern?: WeekendPattern;
  schoolGroup?: SchoolGroup;
  timezone?: 'Asia/Kuala_Lumpur';
  businessDayCutoffHour?: 0 | 4;
  halalStatus?: HalalStatus;
  operatingHours?: OperatingHours;
  location?: OutletLocation;
  stations?: string[];
  posProvider?: PosProvider;
  isActive?: boolean;
}

export type OutletPatchBody = Partial<Omit<OutletCreateBody, 'outletId' | 'timezone'>>;

/** Serialize OperatingHours using FastAPI Pydantic v2 camelCase alias (is24H). */
function serializeOperatingHoursForApi(
  oh: OperatingHours,
): { openHour: number; closeHour: number; is24H: boolean } {
  return {
    openHour: oh.openHour,
    closeHour: oh.closeHour,
    is24H: Boolean(oh.is24h),
  };
}

export async function createOutlet(body: OutletCreateBody): Promise<Outlet> {
  const payload = body.operatingHours
    ? { ...body, operatingHours: serializeOperatingHoursForApi(body.operatingHours) }
    : body;
  const raw = await requestJson<Outlet>('/v1/outlets', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  return normalizeOutlet(raw);
}

export async function patchOutlet(
  outletId: string,
  body: OutletPatchBody,
): Promise<Outlet> {
  const payload = body.operatingHours
    ? { ...body, operatingHours: serializeOperatingHoursForApi(body.operatingHours) }
    : body;
  const raw = await requestJson<Outlet>(`/v1/outlets/${encodeURIComponent(outletId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
  return normalizeOutlet(raw);
}

export async function fetchItems(
  cursor?: string,
  limit = 200,
): Promise<PaginatedResponse<MenuItem>> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (cursor) params.set('cursor', cursor);
  const raw = await requestJson<PaginatedResponse<MenuItem>>(
    `/v1/items?${params.toString()}`,
    { method: 'GET' },
  );
  return {
    ...raw,
    items: Array.isArray(raw.items) ? raw.items.map(normalizeMenuItem) : [],
  };
}

export interface MenuItemCreateBody {
  itemId?: string;
  skuCode: string;
  name: string;
  category?: string;
  station?: string;
  unit?: MenuItemUnit;
  unitWeightKg?: number;
  batchSize?: number;
  shelfLifeHours?: number;
  unitCostMyr: number;
  sellingPriceMyr: number;
  disposalCostMyr?: number;
  salvageValueMyr?: number;
  posAliases?: string[];
  outletOverrides?: Record<string, OutletItemOverride>;
  isActive?: boolean;
}

export type MenuItemPatchBody = Partial<Omit<MenuItemCreateBody, 'itemId' | 'skuCode'>>;

export async function createItem(body: MenuItemCreateBody): Promise<MenuItem> {
  const raw = await requestJson<MenuItem>('/v1/items', {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return normalizeMenuItem(raw);
}

export async function patchItem(
  itemId: string,
  body: MenuItemPatchBody,
): Promise<MenuItem> {
  const raw = await requestJson<MenuItem>(`/v1/items/${encodeURIComponent(itemId)}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  });
  return normalizeMenuItem(raw);
}

// --- Section 11: Phase 5 Auth Endpoints, Lifecycle & DS Admin User Directory ---

export async function fetchAuthConfig(): Promise<AuthConfigResponse> {
  return requestJson<AuthConfigResponse>(
    '/v1/auth/config',
    { method: 'GET' },
    { authenticated: false },
  );
}

export async function loginWithPassword(
  email: string,
  password: string,
): Promise<AuthTokenResponse> {
  return requestJson<AuthTokenResponse>(
    '/v1/auth/login',
    {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    },
    {
      authenticated: false,
      withCredentials: true,
      includeCsrf: true,
      skipAuthRefresh: true,
    },
  );
}

export async function logoutFromApi(): Promise<{ status: string }> {
  const token = getAccessToken();
  const headers: Record<string, string> = {};
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  return requestJson<{ status: string }>(
    '/v1/auth/logout',
    {
      method: 'POST',
      headers,
      body: JSON.stringify({}),
    },
    {
      authenticated: false,
      withCredentials: true,
      includeCsrf: true,
      skipAuthRefresh: true,
    },
  );
}

export async function fetchAuthMe(): Promise<AuthMeResponse> {
  return requestJson<AuthMeResponse>('/v1/auth/me', { method: 'GET' });
}

export async function fetchUsers(): Promise<{ items: AdminUser[] }> {
  return requestJson<{ items: AdminUser[] }>('/v1/users', { method: 'GET' });
}

export async function createUser(body: UserCreateBody): Promise<AdminUser> {
  return requestJson<AdminUser>('/v1/users', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export async function patchUser(
  userId: string,
  body: UserPatchBody,
): Promise<AdminUser> {
  return requestJson<AdminUser>(`/v1/users/${encodeURIComponent(userId)}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  });
}

function toSessionProfile(me: AuthMeResponse): AuthSessionProfile {
  return {
    userId: me.userId,
    chainId: me.chainId,
    role: me.role,
    outletIds: Array.isArray(me.outletIds) ? me.outletIds : [],
    displayInitials: me.displayInitials,
    assignedOutlets: Array.isArray(me.assignedOutlets) ? me.assignedOutlets : [],
  };
}

/**
 * Bootstrap or validate active session on protected route entry:
 * 1. Returns existing in-memory authenticated session immediately.
 * 2. Offline: resumes PII-free AuthSessionProfile from sisa:auth-session.
 * 3. Online: attempts single-flight cookie refresh + /v1/auth/me hydration.
 */
export async function ensureAuthenticatedSession(): Promise<AuthSessionProfile | null> {
  const existing = getCurrentSession();
  if (getAccessToken() && existing) {
    return existing;
  }

  if (typeof navigator !== 'undefined' && !navigator.onLine) {
    const offlineProfile = readOfflineSessionProfile();
    if (offlineProfile && !isReplayPausedForReauth()) {
      setSessionProfile(offlineProfile);
      return offlineProfile;
    }
    return null;
  }

  // Skip blind /v1/auth/refresh when neither CSRF cookie nor cached session exists
  if (!getCsrfToken() && !readOfflineSessionProfile()) {
    return null;
  }

  if (!inFlightSessionBootstrap) {
    // Capture auth epoch before async refresh so superseded bootstraps cannot clobber newer logins
    const bootstrapEpoch = getAuthEpoch();
    const bootstrapPromise = (async () => {
      try {
        const refreshed = await refreshSessionSingleFlight();
        // Abort before /v1/auth/me if logout or another user's login superseded this bootstrap
        if (bootstrapEpoch !== getAuthEpoch()) {
          return getCurrentSession();
        }
        if (!refreshed) {
          return null;
        }
        let profile: AuthSessionProfile;
        try {
          const me = await fetchAuthMe();
          profile = toSessionProfile(me);
        } catch (meErr) {
          // Do not fall back or rethrow stale errors after authEpoch advances
          if (bootstrapEpoch !== getAuthEpoch()) {
            return getCurrentSession();
          }
          if (meErr instanceof SisaApiHttpError && (meErr.status === 401 || meErr.status === 403)) {
            throw meErr;
          }
          const cached = readOfflineSessionProfile();
          profile = {
            userId: refreshed.user.userId,
            chainId: refreshed.user.chainId,
            role: refreshed.user.role,
            outletIds: refreshed.user.outletIds,
            displayInitials: refreshed.user.displayInitials,
            assignedOutlets:
              cached && cached.chainId === refreshed.user.chainId
                ? cached.assignedOutlets
                : [],
          };
        }
        // Guard storage & memory profile writes against a newer login/logout epoch
        if (bootstrapEpoch !== getAuthEpoch()) {
          return getCurrentSession();
        }
        writeOfflineSessionProfile(profile);
        setSessionProfile(profile);
        clearReplayPausedForReauth();
        return profile;
      } catch (err) {
        // Stale bootstrap 401/403 or network error must never wipe a newer user's active session
        if (bootstrapEpoch !== getAuthEpoch()) {
          return getCurrentSession();
        }
        // --- Cold-Boot Offline Fallback vs Authoritative 401/403 Enforcement ---
        if (err instanceof SisaApiUnavailableError) {
          const offlineProfile = readOfflineSessionProfile();
          if (offlineProfile && !isReplayPausedForReauth()) {
            setSessionProfile(offlineProfile);
            return offlineProfile;
          }
          return null;
        }
        // On authoritative 401/403, never auto-authenticate into cached views; force /login?reauth=1
        const offlineProfile = readOfflineSessionProfile();
        if (getPendingMutationsCount() > 0 && offlineProfile) {
          markReplayPausedForReauth();
          setSessionProfile(null);  // Keep unauthenticated so router redirects to /login?reauth=1
          return null;
        }
        await clearAllTenantAndUserState(getRegisteredQueryClient());
        return null;
      }
    })().finally(() => {
      // Only clear if this promise is still the active in-flight bootstrap
      if (inFlightSessionBootstrap === bootstrapPromise) {
        inFlightSessionBootstrap = null;
      }
    });
    inFlightSessionBootstrap = bootstrapPromise;
  }

  return inFlightSessionBootstrap;
}

/**
 * Authenticate via /v1/auth/login. Enforces shared-tablet isolation: if a different
 * (userId, chainId) logs in over an un-wiped session, all client caches & queued
 * mutations are immediately wiped BEFORE persisting the new session.
 */
export async function loginWithCredentials(
  email: string,
  password: string,
): Promise<AuthSessionProfile> {
  const prevProfile = getCurrentSession() ?? readOfflineSessionProfile();
  const resp = await loginWithPassword(email.trim(), password);

  const isSameUserAndChain = Boolean(
    prevProfile &&
      prevProfile.userId === resp.user.userId &&
      prevProfile.chainId === resp.user.chainId,
  );

  if (!isSameUserAndChain) {
    // Wipe previous or orphaned user/tenant state while preserving fresh login CSRF cookie
    await clearAllTenantAndUserState(getRegisteredQueryClient(), { preserveCookies: true });
  }

  // Advance authEpoch and clear pre-login single-flight promises (including same-user re-auth)
  advanceAuthEpoch();
  inFlightRefreshPromise = null;
  inFlightSessionBootstrap = null;
  setAuthTokens(resp.accessToken, resp.csrfToken);

  let profile: AuthSessionProfile;
  try {
    const me = await fetchAuthMe();
    profile = toSessionProfile(me);
  } catch (err) {
    if (err instanceof SisaApiHttpError && (err.status === 401 || err.status === 403)) {
      throw err;
    }
    profile = {
      userId: resp.user.userId,
      chainId: resp.user.chainId,
      role: resp.user.role,
      outletIds: resp.user.outletIds,
      displayInitials: resp.user.displayInitials,
      assignedOutlets: [],
    };
  }

  writeOfflineSessionProfile(profile);
  setSessionProfile(profile);
  clearReplayPausedForReauth();

  const qc = getRegisteredQueryClient();
  if (qc) {
    void qc.invalidateQueries({ queryKey: ['app'] });
  }

  if (isSameUserAndChain && getPendingMutationsCount() > 0) {
    triggerSameUserReauth();
  }

  return profile;
}

/** Revoke server session best-effort and wipe all 5 browser persistence layers. */
export async function logoutAndWipe(queryClient?: QueryClient): Promise<void> {
  try {
    await logoutFromApi();
  } catch {
    // Best-effort revocation; local shared-tablet wipe must always succeed even offline
  } finally {
    await clearAllTenantAndUserState(queryClient ?? getRegisteredQueryClient());
  }
}
