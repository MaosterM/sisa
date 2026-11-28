// Live browser Playwright fixtures, runtime guards, storage isolation, and state-restoration helpers
import { test as base, expect, type Page, type Request, type Response } from '@playwright/test';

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

// Clear browser storage, CacheStorage, and unregister all Service Workers for a cold start
export async function resetClientAndSw(page: Page): Promise<void> {
  await clearLocalStorageOnly(page);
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

// Direct API call helper for deterministic baseline capture and teardown restoration
export async function apiRequestJson<T>(
  page: Page,
  method: 'GET' | 'POST' | 'PATCH',
  path: string,
  options: {
    body?: unknown;
    role?: 'supervisor' | 'hq_ops' | 'ds_admin';
    chainId?: string;
  } = {},
): Promise<{ status: number; data: T }> {
  const baseUrl = resolveApiBaseUrl(page);
  const url = `${baseUrl}${path.startsWith('/') ? path : `/${path}`}`;
  const headers: Record<string, string> = {
    'X-Sisa-Chain-Id': options.chainId ?? DEFAULT_CHAIN_ID,
    'X-Sisa-Role': options.role ?? 'ds_admin',
    'X-Sisa-User-Id': 'usr_e2e_live',
  };
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }
  const res = await page.context().request.fetch(url, {
    method,
    headers,
    data: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  const text = await res.text();
  let parsed: T;
  try {
    parsed = JSON.parse(text) as T;
  } catch {
    parsed = text as unknown as T;
  }
  return { status: res.status(), data: parsed };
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

// Restore champion model on /v1/models/<id>/promote cleanly in teardown
export async function restoreChampionModel(
  page: Page,
  originalChampionId: string | null,
): Promise<void> {
  if (!originalChampionId) return;
  const current = await apiRequestJson<{ championModelId?: string }>(page, 'GET', '/v1/models', {
    role: 'ds_admin',
  });
  if (current.status === 200 && current.data?.championModelId !== originalChampionId) {
    await apiRequestJson(page, 'POST', `/v1/models/${originalChampionId}/promote`, {
      role: 'ds_admin',
      body: { promotedBy: 'usr_e2e_restore', force: true },
    });
  }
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
