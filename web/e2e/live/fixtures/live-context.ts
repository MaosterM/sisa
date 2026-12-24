// Live browser Playwright fixtures, runtime guards, storage isolation, and state-restoration helpers
import { test as base, expect, type Page, type Request, type Response } from '@playwright/test';
import type { CsvUploadPayload } from '../../fixtures/csv';

// Persisted localStorage keys managed by web/src/lib/storage.ts
export const SISA_STORAGE_KEYS = [
  'sisa:onboarding-state',
  'sisa:today-prep-state',
  'sisa:waste-logs',
  'sisa:model-champion',
  'sisa:settings',
] as const;

// Default tenant chain ID used by /web caller context headers
export const DEFAULT_CHAIN_ID = process.env.SISA_CHAIN_ID || 'chn_kopi_kawan';

// Runtime guard configuration with opt-in flags for negative/offline/503 tests
export interface LiveRuntimeGuardState {
  allowConsoleErrorsWhileOffline: boolean;
  allowApiErrors: boolean;
  allowedApiErrorStatuses: number[];
}

// Captured HTTP request metadata for header, SW-bypass, and status assertions
export interface CapturedApiRequest {
  method: string;
  url: string;
  pathname: string;
  headers: Record<string, string>;
  status: number | null;
}

export interface ApiCaptureHandle {
  requests: CapturedApiRequest[];
  clear: () => void;
  stop: () => void;
}

// Resolve fallback origin cleanly without hardcoding port 4173
function resolveDefaultOrigin(): string {
  if (process.env.LIVE_BASE_URL) return new URL(process.env.LIVE_BASE_URL).origin;
  const port = Number(process.env.LIVE_WEB_PORT || 4174);
  return `http://127.0.0.1:${port}`;
}

// Resolve API base URL for direct teardown/restoration requests via Playwright request context
export function resolveApiBaseUrl(page: Page): string {
  const configured = process.env.LIVE_API_URL || process.env.VITE_API_URL;
  if (configured) return configured.replace(/\/+$/, '');
  if (process.env.LIVE_BASE_URL) return new URL(process.env.LIVE_BASE_URL).origin;
  try {
    if (/^https?:\/\//i.test(page.url())) return new URL(page.url()).origin;
  } catch {
    // Fallback below if page URL is still about:blank
  }
  return 'http://127.0.0.1:8000';
}

// Extended Playwright test fixture enforcing zero uncaught errors and unexpected 5xx API failures
export const test = base.extend<{ liveRuntimeGuard: LiveRuntimeGuardState }>({
  liveRuntimeGuard: async ({ page }, use) => {
    const state: LiveRuntimeGuardState = {
      allowConsoleErrorsWhileOffline: false,
      allowApiErrors: false,
      allowedApiErrorStatuses: [],
    };
    const pageErrors: string[] = [];
    const consoleErrors: string[] = [];
    const failedAssetRequests: string[] = [];
    const unexpectedApiErrors: string[] = [];

    // Stub external Google Fonts CDN so sandboxed/offline live E2E runners
    // do not emit net::ERR_NAME_NOT_RESOLVED console errors.
    await page.route('https://fonts.googleapis.com/**', (route) =>
      route.fulfill({ status: 200, contentType: 'text/css', body: '' }),
    );
    await page.route('https://fonts.gstatic.com/**', (route) =>
      route.fulfill({ status: 204, body: '' }),
    );

    const isSameOriginAsset = (urlStr: string): boolean => {
      try {
        const u = new URL(urlStr);
        const pageOrigin = /^https?:\/\//i.test(page.url())
          ? new URL(page.url()).origin
          : resolveDefaultOrigin();
        return u.origin === pageOrigin && u.pathname.includes('/assets/');
      } catch {
        return false;
      }
    };

    const isApiEndpoint = (urlStr: string): boolean => {
      try {
        const u = new URL(urlStr);
        return u.pathname.startsWith('/v1/') || u.pathname === '/healthz';
      } catch {
        return false;
      }
    };

    page.on('pageerror', (err) => {
      pageErrors.push(`${err.name}: ${err.message}`);
    });

    page.on('console', (msg) => {
      if (msg.type() !== 'error') return;
      const text = msg.text();
      if (
        (state.allowConsoleErrorsWhileOffline || state.allowApiErrors) &&
        /ERR_INTERNET_DISCONNECTED|Failed to fetch|net::ERR_FAILED|503|Service Unavailable|Failed to load resource/i.test(
          text,
        )
      ) {
        return;
      }
      // Allow browser resource-error log only when the status code is explicitly permitted by the test
      if (
        state.allowedApiErrorStatuses.length > 0 &&
        /Failed to load resource/i.test(text) &&
        state.allowedApiErrorStatuses.some((code) => new RegExp(`\\b${code}\\b`).test(text))
      ) {
        return;
      }
      consoleErrors.push(text);
    });

    page.on('requestfailed', (req) => {
      if (isSameOriginAsset(req.url())) {
        failedAssetRequests.push(
          `requestfailed: ${req.url()} (${req.failure()?.errorText ?? 'unknown'})`,
        );
      }
      if (isApiEndpoint(req.url()) && !state.allowApiErrors && !state.allowConsoleErrorsWhileOffline) {
        unexpectedApiErrors.push(
          `api-requestfailed: ${req.method()} ${req.url()} (${req.failure()?.errorText ?? 'unknown'})`,
        );
      }
    });

    page.on('response', (res) => {
      if (isSameOriginAsset(res.url()) && res.status() >= 400) {
        failedAssetRequests.push(`http-${res.status()}: ${res.url()}`);
      }
      if (isApiEndpoint(res.url()) && res.status() >= 500) {
        const isAllowed =
          state.allowApiErrors || state.allowedApiErrorStatuses.includes(res.status());
        if (!isAllowed) {
          unexpectedApiErrors.push(`http-${res.status()}: ${res.request().method()} ${res.url()}`);
        }
      }
    });

    await use(state);

    expect(pageErrors, `Uncaught pageerror(s): ${pageErrors.join(' | ')}`).toEqual([]);
    expect(consoleErrors, `Unexpected console.error(s): ${consoleErrors.join(' | ')}`).toEqual([]);
    expect(
      failedAssetRequests,
      `Failed same-origin /assets/ request(s): ${failedAssetRequests.join(' | ')}`,
    ).toEqual([]);
    expect(
      unexpectedApiErrors,
      `Unexpected /v1/ API failure(s): ${unexpectedApiErrors.join(' | ')}`,
    ).toEqual([]);
  },
});

export { expect };

// Clear ONLY browser localStorage, sessionStorage, and sisa-offline-db IndexedDB (keep SW & server DB)
export async function clearLocalStorageOnly(page: Page): Promise<void> {
  if (!/^https?:\/\//i.test(page.url())) {
    await page.goto('/', { waitUntil: 'load' });
  }
  await page.evaluate(async () => {
    if (window.location.origin === 'null') {
      throw new Error('Cannot clear browser storage on opaque origin');
    }
    localStorage.clear();
    sessionStorage.clear();
    if ('indexedDB' in window) {
      // Delete sisa-offline-db explicitly plus any discovered databases
      await new Promise<void>((resolve) => {
        const req = indexedDB.deleteDatabase('sisa-offline-db');
        req.onsuccess = () => resolve();
        req.onerror = () => resolve();
        req.onblocked = () => resolve();
      });
      if (typeof indexedDB.databases === 'function') {
        const dbs = await indexedDB.databases();
        await Promise.all(
          dbs.map((db) =>
            db.name
              ? new Promise<void>((resolve) => {
                  const req = indexedDB.deleteDatabase(db.name!);
                  req.onsuccess = () => resolve();
                  req.onerror = () => resolve();
                  req.onblocked = () => resolve();
                })
              : Promise.resolve(),
          ),
        );
      }
    }
  });
}

// Clear browser storage, cookies, CacheStorage, and unregister all Service Workers for a cold start
export async function resetClientAndSw(page: Page): Promise<void> {
  await clearLocalStorageOnly(page);
  await page.context().clearCookies();
  await page.evaluate(async () => {
    if ('caches' in window) {
      const keys = await caches.keys();
      await Promise.all(keys.map((k) => caches.delete(k)));
    }
    if ('serviceWorker' in navigator) {
      const regs = await navigator.serviceWorker.getRegistrations();
      await Promise.all(regs.map((r) => r.unregister()));
    }
  });
}

// Capture outgoing API requests, lowercase headers, and response statuses matching a URL pattern
export function captureApiRequests(
  page: Page,
  urlPattern: RegExp = /\/v1\/|\/healthz/,
): ApiCaptureHandle {
  const requests: CapturedApiRequest[] = [];
  const byRequest = new Map<Request, CapturedApiRequest>();

  const onRequest = (req: Request) => {
    const rawUrl = req.url();
    if (!urlPattern.test(rawUrl)) return;
    let pathname = rawUrl;
    try {
      pathname = new URL(rawUrl).pathname;
    } catch {
      // Keep raw string if URL parsing fails
    }
    const normalizedHeaders: Record<string, string> = {};
    for (const [k, v] of Object.entries(req.headers())) {
      normalizedHeaders[k.toLowerCase()] = v;
    }
    const entry: CapturedApiRequest = {
      method: req.method(),
      url: rawUrl,
      pathname,
      headers: normalizedHeaders,
      status: null,
    };
    requests.push(entry);
    byRequest.set(req, entry);
  };

  const onResponse = (res: Response) => {
    const entry = byRequest.get(res.request());
    if (entry) {
      entry.status = res.status();
    }
  };

  page.on('request', onRequest);
  page.on('response', onResponse);

  return {
    requests,
    clear: () => {
      requests.length = 0;
      byRequest.clear();
    },
    stop: () => {
      page.off('request', onRequest);
      page.off('response', onResponse);
    },
  };
}

// Select an option from a Radix Select combobox trigger cleanly
export async function selectRadixOption(
  page: Page,
  triggerName: string | RegExp,
  optionName: string | RegExp,
): Promise<void> {
  const trigger = page.getByRole('combobox', { name: triggerName });
  await expect(trigger).toBeVisible();
  await trigger.click();
  await page
    .getByRole('option', {
      name: optionName,
      exact: typeof optionName === 'string',
    })
    .click();
}

// Navigate to a route, wait for Service Worker activation, and reload so SW controls the client
export async function warmUpServiceWorker(page: Page, route = '/today'): Promise<void> {
  await page.goto(route, { waitUntil: 'networkidle' });
  await page.evaluate(async () => {
    if (!('serviceWorker' in navigator)) {
      throw new Error('navigator.serviceWorker is unavailable');
    }
    const reg = await navigator.serviceWorker.ready;
    if (!reg.active) {
      throw new Error('Service Worker failed to reach active state');
    }
  });
  await page.reload({ waitUntil: 'networkidle' });
  const hasController = await page.evaluate(() => navigator.serviceWorker.controller !== null);
  expect(hasController, 'Service Worker must control page after warmup reload').toBe(true);
}

// Inspect all CacheStorage keys and cached URLs across every cache bucket
export async function listAllCachedUrls(
  page: Page,
): Promise<Array<{ cacheName: string; urls: string[] }>> {
  return page.evaluate(async () => {
    if (!('caches' in window)) return [];
    const names = await caches.keys();
    const out: Array<{ cacheName: string; urls: string[] }> = [];
    for (const name of names) {
      const cache = await caches.open(name);
      const reqs = await cache.keys();
      out.push({ cacheName: name, urls: reqs.map((r) => r.url) });
    }
    return out;
  });
}

// Parse MYR currency label (e.g. "RM 49.40") into a finite 2-decimal number
export function parseMyrText(raw: string): number {
  const cleaned = raw.replace(/[^0-9.-]/g, '');
  const val = Number.parseFloat(cleaned);
  if (!Number.isFinite(val)) {
    throw new Error(`Unable to parse MYR value from "${raw}"`);
  }
  return Number(val.toFixed(2));
}

// Parse kg weight label (e.g. "4.38 kg") into a finite 2-decimal number
export function parseKgText(raw: string): number {
  const cleaned = raw.replace(/[^0-9.-]/g, '');
  const val = Number.parseFloat(cleaned);
  if (!Number.isFinite(val)) {
    throw new Error(`Unable to parse kg value from "${raw}"`);
  }
  return Number(val.toFixed(2));
}

export type LiveRole = 'supervisor' | 'hq_ops' | 'ds_admin';

const LIVE_DEMO_EMAIL_BY_CHAIN_ROLE: Record<string, Record<LiveRole, string>> = {
  chn_kopi_kawan: {
    supervisor: 'ali@kopikawan.my',
    hq_ops: 'meiling@kopikawan.my',
    ds_admin: 'farid@kopikawan.my',
  },
  chn_mamak_maju: {
    supervisor: 'sup@mamakmaju.my',
    hq_ops: 'hq@mamakmaju.my',
    ds_admin: 'ds@mamakmaju.my',
  },
};

const LIVE_DEMO_PASSWORD =
  process.env.DEMO_USER_PASSWORD || 'dev-only-sisa-demo-password';

const liveJwtCache = new Map<string, string>();

// Resolve demo account email via isolated Node fetch so page.context() cookies remain untouched
async function resolveDemoAccountEmail(
  page: Page,
  role: LiveRole,
  chainId: string,
): Promise<string> {
  const baseUrl = resolveApiBaseUrl(page);
  try {
    const cfgRes = await fetch(`${baseUrl}/v1/auth/config`);
    if (cfgRes.ok) {
      const cfg = (await cfgRes.json()) as {
        demoAccounts?: Array<{ email: string; role: string; chainId: string }>;
      };
      const matched = cfg.demoAccounts?.find(
        (a) => a.chainId === chainId && a.role === role,
      );
      if (matched?.email) return matched.email;
    }
  } catch {
    // Fallback to static seeded map below
  }
  return (
    LIVE_DEMO_EMAIL_BY_CHAIN_ROLE[chainId]?.[role] ??
    LIVE_DEMO_EMAIL_BY_CHAIN_ROLE.chn_kopi_kawan[role]
  );
}

// Obtain Bearer JWT via isolated Node fetch so background helper logins never overwrite browser cookies
async function getLiveBearerToken(
  page: Page,
  role: LiveRole,
  chainId: string,
): Promise<string> {
  const baseUrl = resolveApiBaseUrl(page);
  const cacheKey = `${baseUrl}|${chainId}|${role}`;
  const cached = liveJwtCache.get(cacheKey);
  if (cached) return cached;

  const email = await resolveDemoAccountEmail(page, role, chainId);
  const res = await fetch(`${baseUrl}/v1/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password: LIVE_DEMO_PASSWORD }),
  });
  if (!res.ok) {
    throw new Error(
      `Live auth login failed for ${email} (${res.status}): ${await res.text()}`,
    );
  }
  const body = (await res.json()) as { accessToken: string };
  liveJwtCache.set(cacheKey, body.accessToken);
  return body.accessToken;
}

// --- Browser Login Helper With Landing-Route Network Settle ---
/** Sign in through the real /login UI against the live FastAPI /v1/auth/login endpoint. */
export async function loginInBrowser(
  page: Page,
  role: LiveRole = 'hq_ops',
  chainId: string = DEFAULT_CHAIN_ID,
): Promise<void> {
  const email = await resolveDemoAccountEmail(page, role, chainId);
  await page.goto('/login?reauth=1', { waitUntil: 'networkidle' });

  // Track in-flight /v1/* and /healthz requests plus last activity timestamp so SPA landing queries settle
  const inFlightApi = new Set<Request>();
  let lastApiActivityMs = Date.now();
  const isTrackedApi = (url: string): boolean => /\/v1\/|\/healthz/.test(url);
  const onReq = (req: Request): void => {
    if (isTrackedApi(req.url())) {
      inFlightApi.add(req);
      lastApiActivityMs = Date.now();
    }
  };
  const onDone = (req: Request): void => {
    if (inFlightApi.delete(req)) {
      lastApiActivityMs = Date.now();
    }
  };
  page.on('request', onReq);
  page.on('requestfinished', onDone);
  page.on('requestfailed', onDone);

  try {
    const loginPromise = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes('/v1/auth/login'),
    );
    const mePromise = page.waitForResponse(
      (res) => res.request().method() === 'GET' && res.url().includes('/v1/auth/me'),
    );

    await page.getByTestId('login-email-input').fill(email);
    await page.getByTestId('login-password-input').fill(LIVE_DEMO_PASSWORD);
    await page.getByTestId('login-submit-btn').click();

    const loginRes = await loginPromise;
    expect(loginRes.status(), `Expected 200 on /v1/auth/login for ${email}`).toBe(200);
    const meRes = await mePromise;
    expect(meRes.status(), `Expected 200 on /v1/auth/me for ${email}`).toBe(200);
    await expect(page).not.toHaveURL(/\/login/);

    // Anchor quiet window after SPA route transition so /healthz -> /v1/* waterfall finishes before caller goto()
    lastApiActivityMs = Date.now();
    await expect
      .poll(() => inFlightApi.size === 0 && Date.now() - lastApiActivityMs >= 500, {
        timeout: 15_000,
        intervals: [100],
      })
      .toBe(true);
  } finally {
    page.off('request', onReq);
    page.off('requestfinished', onDone);
    page.off('requestfailed', onDone);
  }
}

// Direct API call helper for deterministic baseline capture and teardown restoration (Bearer JWT)
export async function apiRequestJson<T>(
  page: Page,
  method: 'GET' | 'POST' | 'PATCH',
  path: string,
  options: {
    body?: unknown;
    role?: LiveRole;
    chainId?: string;
  } = {},
): Promise<{ status: number; data: T }> {
  const baseUrl = resolveApiBaseUrl(page);
  const url = `${baseUrl}${path.startsWith('/') ? path : `/${path}`}`;
  const role = options.role ?? 'ds_admin';
  const chainId = options.chainId ?? DEFAULT_CHAIN_ID;
  const token = await getLiveBearerToken(page, role, chainId);
  const headers: Record<string, string> = {
    Authorization: `Bearer ${token}`,
  };
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }
  // Use isolated Node fetch so direct API helpers do not share or mutate page.context() cookies
  const res = await fetch(url, {
    method,
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  const text = await res.text();
  let parsed: T;
  try {
    parsed = JSON.parse(text) as T;
  } catch {
    parsed = text as unknown as T;
  }
  return { status: res.status, data: parsed };
}

// Capture and restore a MenuItem's economics & batchSize so settings mutations stay idempotent
export async function captureItemBaseline(
  page: Page,
  itemId: string,
): Promise<{
  sellingPriceMyr: number;
  unitCostMyr: number;
  disposalCostMyr: number;
  salvageValueMyr: number;
  batchSize: number;
} | null> {
  const res = await apiRequestJson<{ items?: Array<Record<string, unknown>> }>(
    page,
    'GET',
    '/v1/items?limit=100',
  );
  if (res.status !== 200 || !Array.isArray(res.data?.items)) return null;
  const found = res.data.items.find((it) => it.itemId === itemId);
  if (!found) return null;
  return {
    sellingPriceMyr: Number(found.sellingPriceMyr),
    unitCostMyr: Number(found.unitCostMyr),
    disposalCostMyr: Number(found.disposalCostMyr ?? 0),
    salvageValueMyr: Number(found.salvageValueMyr ?? 0),
    batchSize: Number(found.batchSize ?? 1),
  };
}

export async function restoreItemBaseline(
  page: Page,
  itemId: string,
  baseline: {
    sellingPriceMyr: number;
    unitCostMyr: number;
    disposalCostMyr: number;
    salvageValueMyr: number;
    batchSize: number;
  } | null,
): Promise<void> {
  if (!baseline) return;
  await apiRequestJson(page, 'PATCH', `/v1/items/${itemId}`, {
    role: 'hq_ops',
    body: baseline,
  });
}

// Typed model-version contract matching GET /v1/models and docs/02-system-design.md §4.4
export interface LiveModelVersion {
  modelVersionId: string;
  algorithm: string;
  status: string;
  wape: number;
  bias: number;
  pinballLoss: number;
  metricsDetail?: {
    pinballP10?: number;
    pinballP50?: number;
    pinballP90?: number;
    coverage80?: number;
  };
}

export interface LiveModelsApiPayload {
  championModelId: string;
  versions: LiveModelVersion[];
}

// Check the 4 quantitative promotion gates defined in docs/02-system-design.md §4.4
export function passesPromotionGates(
  candidate: LiveModelVersion,
  champion: LiveModelVersion,
): boolean {
  if (candidate.modelVersionId === champion.modelVersionId) return false;
  const coverage80 = candidate.metricsDetail?.coverage80 ?? 0;
  return (
    candidate.pinballLoss <= champion.pinballLoss * 0.98 &&
    candidate.wape <= champion.wape &&
    Math.abs(candidate.bias) <= 0.03 &&
    coverage80 >= 0.74 &&
    coverage80 <= 0.86
  );
}

// Return the lowest-WAPE candidate that passes all 4 quantitative promotion gates, or null if none qualify
export function findQualifyingChallenger(
  versions: LiveModelVersion[],
  champion: LiveModelVersion | undefined,
): LiveModelVersion | null {
  if (!champion) return null;
  const qualifying = versions
    .filter((v) => passesPromotionGates(v, champion))
    .sort((a, b) => a.wape - b.wape || a.pinballLoss - b.pinballLoss);
  return qualifying[0] ?? null;
}

// Restore champion model on /v1/models/<id>/promote cleanly in teardown without undocumented force flags
export async function restoreChampionModel(
  page: Page,
  originalChampionId: string | null,
): Promise<void> {
  if (!originalChampionId) return;
  const current = await apiRequestJson<LiveModelsApiPayload>(page, 'GET', '/v1/models', {
    role: 'ds_admin',
  });
  if (current.status !== 200 || !current.data?.championModelId) return;
  if (current.data.championModelId === originalChampionId) return;

  const currentChampion = current.data.versions.find(
    (v) => v.modelVersionId === current.data.championModelId,
  );
  const originalModel = current.data.versions.find(
    (v) => v.modelVersionId === originalChampionId,
  );
  // Only promote originalChampionId back if it satisfies promotion gates against current champion
  if (currentChampion && originalModel && passesPromotionGates(originalModel, currentChampion)) {
    await apiRequestJson(page, 'POST', `/v1/models/${originalChampionId}/promote`, {
      role: 'ds_admin',
      body: {},
    });
  }
}

// Snapshot of a single prep task's server state for faithful try/finally restoration
export interface PrepTaskSnapshot {
  outletId: string;
  status: 'pending' | 'completed' | 'skipped';
  actualPreppedQty: number | null;
}

// Capture both status and actualPreppedQty from GET /v1/prep/today before mutating a task
export async function capturePrepTaskState(
  page: Page,
  taskId: string,
  outletId = 'out_bangsar_01',
): Promise<PrepTaskSnapshot | null> {
  const res = await apiRequestJson<{ tasks?: Array<Record<string, unknown>> }>(
    page,
    'GET',
    `/v1/prep/today?outletId=${encodeURIComponent(outletId)}`,
    { role: 'supervisor' },
  );
  if (res.status !== 200 || !Array.isArray(res.data?.tasks)) return null;
  const found = res.data.tasks.find((t) => t.taskId === taskId);
  if (!found) return null;
  const rawStatus = found.status;
  const status: PrepTaskSnapshot['status'] =
    rawStatus === 'completed' || rawStatus === 'skipped' ? rawStatus : 'pending';
  const rawQty = found.actualPreppedQty;
  const actualPreppedQty =
    typeof rawQty === 'number' && Number.isFinite(rawQty) ? rawQty : null;
  return { outletId, status, actualPreppedQty };
}

// Restore a single prep task's status and actualPreppedQty on /v1/prep/tasks/{taskId}
export async function restorePrepTask(
  page: Page,
  taskId: string,
  snapshot: { status: string; actualPreppedQty: number | null; outletId?: string } | null,
): Promise<void> {
  if (!snapshot) return;
  await apiRequestJson(page, 'PATCH', `/v1/prep/tasks/${taskId}`, {
    role: 'supervisor',
    body: {
      outletId: snapshot.outletId ?? 'out_bangsar_01',
      status: snapshot.status,
      actualPreppedQty: snapshot.actualPreppedQty,
      idempotencyKey: `restore_${taskId}_${Date.now()}`,
    },
  });
}

// Server waste summary contract returned by GET /v1/waste-logs/summary
export interface WasteSummaryApiPayload {
  totalKg: number;
  totalMyrLoss: number;
  estimatedSavingsMyr?: number;
  avoidedStockoutCount?: number;
  entryCount: number;
  byReason?: Record<string, unknown>;
  byDay?: Array<Record<string, unknown>>;
}

// Fetch authoritative MongoDB waste summary metrics independent of GET /v1/waste-logs limit=50 pagination
export async function getWasteSummary(
  page: Page,
  outletId?: string,
  days = 7,
): Promise<WasteSummaryApiPayload> {
  const qs = new URLSearchParams({ days: String(days) });
  if (outletId) qs.set('outletId', outletId);
  const res = await apiRequestJson<WasteSummaryApiPayload>(
    page,
    'GET',
    `/v1/waste-logs/summary?${qs.toString()}`,
    { role: 'supervisor' },
  );
  expect(res.status, 'Expected GET /v1/waste-logs/summary to return 200').toBe(200);
  return res.data;
}

// Monotonic per-process sequence counter ensuring distinct CSV SHA-256 digests within the same millisecond
let csvBuildSeq = 0;

function formatCsvMytDateTime(baseUtcMs: number, dayOffset: number, hourMyt: number): string {
  const d = new Date(baseUtcMs + dayOffset * 86_400_000);
  const yyyy = d.getUTCFullYear();
  const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
  const dd = String(d.getUTCDate()).padStart(2, '0');
  const hh = String(hourMyt).padStart(2, '0');
  return `${yyyy}-${mm}-${dd}T${hh}:00:00+08:00`;
}

// Build a valid 90-day (540-row) Kopitiam CSV with FIXTURE_MENU_ITEMS SKUs/aliases and a run-unique SHA-256 salt
export function buildRunUniqueKopitiam90dCsv(
  tag: string,
  options: {
    filename?: string;
    days?: number;
    reorderedHeaders?: boolean;
  } = {},
): CsvUploadPayload {
  const days = options.days ?? 90;
  const reordered = options.reorderedHeaders ?? false;
  const filename = options.filename ?? `live-${tag}-${days}d.csv`;
  const header = reordered
    ? 'branch_name,date_myt,item_title,qty_sold,unit_rm'
    : 'sold_at,outlet_name,sku_name,units_sold,price_myr';

  // Valid outlet codes & SKU codes/aliases from FIXTURE_OUTLETS and FIXTURE_MENU_ITEMS
  const outlets = ['BGS-01', 'SS2-05'];
  const items = [
    { sku: 'PST-KRP-01', price: '3.50', baseQty: 28 },
    { sku: 'HOT-NLK-01', price: '7.50', baseQty: 18 },
    { sku: 'Kopi O', price: '3.40', baseQty: 32 },
  ];

  // Encode run-unique timestamp + sequence digits across the first 6 rows so SHA-256 is unique across tests/runs
  csvBuildSeq += 1;
  const uniqueSeed = BigInt(Date.now()) * 1000n + BigInt(csvBuildSeq);
  const baseMs = Date.UTC(2026, 7, 28);
  const lines: string[] = [header];

  let rowIdx = 0;
  for (let day = 0; day < days; day++) {
    for (let o = 0; o < outlets.length; o++) {
      for (let i = 0; i < items.length; i++) {
        const hour = i === 1 ? 12 : 8;
        const saltBump = rowIdx < 6 ? Number((uniqueSeed / 100n ** BigInt(rowIdx)) % 100n) : 0;
        const qty = items[i].baseQty + ((day * 3 + o * 5 + i * 7) % 24) + saltBump;
        const ts = formatCsvMytDateTime(baseMs, day, hour);
        lines.push(
          reordered
            ? `${outlets[o]},${ts},${items[i].sku},${qty},${items[i].price}`
            : `${ts},${outlets[o]},${items[i].sku},${qty},${items[i].price}`,
        );
        rowIdx += 1;
      }
    }
  }

  return {
    name: filename,
    mimeType: 'text/csv',
    buffer: Buffer.from(lines.join('\n') + '\n', 'utf-8'),
  };
}
