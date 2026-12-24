/// <reference types="node" />
import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

const ORIGIN = 'http://127.0.0.1:4181';

interface MockRequestInit {
  method?: string;
  mode?: RequestMode;
  credentials?: RequestCredentials;
  cache?: RequestCache;
  headers?: Record<string, string>;
}

class MockHeaders {
  private map = new Map<string, string>();

  constructor(init?: Record<string, string>) {
    if (init) {
      for (const [k, v] of Object.entries(init)) {
        this.map.set(k.toLowerCase(), v);
      }
    }
  }

  get(name: string): string | null {
    return this.map.get(name.toLowerCase()) ?? null;
  }

  set(name: string, value: string): void {
    this.map.set(name.toLowerCase(), value);
  }
}

class MockRequest {
  readonly url: string;
  readonly method: string;
  readonly mode: RequestMode;
  readonly credentials: RequestCredentials;
  readonly cache: RequestCache;
  readonly headers: MockHeaders;

  constructor(input: string | MockRequest, init: MockRequestInit = {}) {
    if (input instanceof MockRequest) {
      this.url = input.url;
      this.method = init.method ?? input.method;
      this.mode = init.mode ?? input.mode;
      this.credentials = init.credentials ?? input.credentials;
      this.cache = init.cache ?? input.cache;
      this.headers = new MockHeaders(init.headers);
      if (!init.headers) {
        const origin = input.headers.get('origin');
        if (origin) this.headers.set('origin', origin);
        const ae = input.headers.get('accept-encoding');
        if (ae) this.headers.set('accept-encoding', ae);
      }
    } else {
      this.url = new URL(input, ORIGIN).toString();
      this.method = init.method ?? 'GET';
      this.mode = init.mode ?? 'cors';
      this.credentials = init.credentials ?? 'same-origin';
      this.cache = init.cache ?? 'default';
      this.headers = new MockHeaders(init.headers);
    }
  }
}

class MockResponse {
  readonly status: number;
  readonly ok: boolean;
  readonly headers: MockHeaders;
  private readonly bodyText: string;

  constructor(
    body = '',
    init: { status?: number; headers?: Record<string, string> } = {},
  ) {
    this.status = init.status ?? 200;
    this.ok = this.status >= 200 && this.status < 300;
    this.headers = new MockHeaders(init.headers);
    this.bodyText = body;
  }

  clone(): MockResponse {
    const clonedHeaders: Record<string, string> = {};
    const vary = this.headers.get('vary');
    if (vary) clonedHeaders.vary = vary;
    const contentType = this.headers.get('content-type');
    if (contentType) clonedHeaders['content-type'] = contentType;
    return new MockResponse(this.bodyText, {
      status: this.status,
      headers: clonedHeaders,
    });
  }

  async text(): Promise<string> {
    return this.bodyText;
  }
}

interface CacheMatchCall {
  cacheName: string;
  query: string | MockRequest;
  queryUrl: string;
  options?: CacheQueryOptions;
}

class MockCache {
  private entries: Array<{ request: MockRequest; response: MockResponse }> = [];
  readonly matchCalls: CacheMatchCall[];
  private readonly cacheName: string;

  constructor(cacheName: string, matchCalls: CacheMatchCall[]) {
    this.cacheName = cacheName;
    this.matchCalls = matchCalls;
  }

  async put(key: string | MockRequest, response: MockResponse): Promise<void> {
    // Store string keys without request headers (reproducing Chromium's precache key behavior)
    const req = typeof key === 'string' ? new MockRequest(key, { mode: 'no-cors', credentials: 'omit' }) : key;
    const normalizedUrl = req.url;
    this.entries = this.entries.filter((entry) => entry.request.url !== normalizedUrl);
    this.entries.push({ request: req, response: response.clone() });
  }

  async match(
    query: string | MockRequest,
    options?: CacheQueryOptions,
  ): Promise<MockResponse | undefined> {
    const queryReq = typeof query === 'string' ? new MockRequest(query) : query;
    this.matchCalls.push({
      cacheName: this.cacheName,
      query,
      queryUrl: queryReq.url,
      options,
    });

    const queryUrl = new URL(queryReq.url);
    const ignoreSearch = Boolean(options?.ignoreSearch);
    const ignoreVary = Boolean(options?.ignoreVary);

    for (const entry of this.entries) {
      const entryUrl = new URL(entry.request.url);
      const urlMatches = ignoreSearch
        ? entryUrl.origin === queryUrl.origin && entryUrl.pathname === queryUrl.pathname
        : entryUrl.href === queryUrl.href;

      if (!urlMatches) continue;

      const varyHeader = entry.response.headers.get('vary');
      if (varyHeader && !ignoreVary) {
        const variedHeaders = varyHeader
          .split(',')
          .map((h) => h.trim().toLowerCase())
          .filter(Boolean);
        const varyMismatch = variedHeaders.some(
          (headerName) =>
            headerName === '*' ||
            entry.request.headers.get(headerName) !== queryReq.headers.get(headerName),
        );
        if (varyMismatch) {
          continue;
        }
      }

      return entry.response.clone();
    }

    return undefined;
  }
}

class MockCacheStorage {
  readonly stores = new Map<string, MockCache>();
  readonly matchCalls: CacheMatchCall[] = [];

  async open(name: string): Promise<MockCache> {
    let cache = this.stores.get(name);
    if (!cache) {
      cache = new MockCache(name, this.matchCalls);
      this.stores.set(name, cache);
    }
    return cache;
  }

  async keys(): Promise<string[]> {
    return Array.from(this.stores.keys());
  }

  async delete(name: string): Promise<boolean> {
    return this.stores.delete(name);
  }
}

function loadServiceWorker(options: {
  fetchImpl: (req: MockRequest) => Promise<MockResponse>;
  precacheOverride?: string[];
}) {
  const swPath = path.resolve(process.cwd(), 'public/sw.js');
  let swSource = fs.readFileSync(swPath, 'utf8');
  if (options.precacheOverride) {
    swSource = swSource.replace(
      /const PRECACHE_URLS = \[[\s\S]*?\];/,
      `const PRECACHE_URLS = ${JSON.stringify(options.precacheOverride, null, 2)};`,
    );
  }

  const listeners = new Map<string, Array<(event: unknown) => void>>();
  const caches = new MockCacheStorage();
  const selfMock = {
    location: { origin: ORIGIN },
    skipWaiting: () => Promise.resolve(),
    clients: { claim: () => Promise.resolve() },
    addEventListener: (type: string, cb: (event: unknown) => void) => {
      const list = listeners.get(type) ?? [];
      list.push(cb);
      listeners.set(type, list);
    },
  };

  const factory = new Function(
    'self',
    'caches',
    'fetch',
    'Request',
    'Response',
    'URL',
    swSource,
  );
  factory(selfMock, caches, options.fetchImpl, MockRequest, MockResponse, URL);

  async function dispatchInstall(): Promise<void> {
    const waiters: Promise<unknown>[] = [];
    for (const cb of listeners.get('install') ?? []) {
      cb({
        waitUntil: (p: Promise<unknown>) => waiters.push(p),
      });
    }
    await Promise.all(waiters);
  }

  async function dispatchFetch(request: MockRequest): Promise<MockResponse | undefined> {
    let responsePromise: Promise<MockResponse> | undefined;
    for (const cb of listeners.get('fetch') ?? []) {
      cb({
        request,
        respondWith: (p: Promise<MockResponse>) => {
          responsePromise = p;
        },
      });
    }
    return responsePromise ? await responsePromise : undefined;
  }

  async function dispatchMessage(data: unknown): Promise<void> {
    const waiters: Promise<unknown>[] = [];
    for (const cb of listeners.get('message') ?? []) {
      cb({
        data,
        waitUntil: (p: Promise<unknown>) => waiters.push(p),
      });
    }
    await Promise.all(waiters);
  }

  return { caches, dispatchInstall, dispatchFetch, dispatchMessage };
}

describe('Service Worker (public/sw.js) Vary: Origin & Offline Cache Matching', () => {
  it('precaches with cors/same-origin and serves Vary: Origin static assets offline after first load', async () => {
    const installFetchRequests: MockRequest[] = [];
    let isOnline = true;

    const { caches, dispatchInstall, dispatchFetch } = loadServiceWorker({
      precacheOverride: [
        '/',
        '/index.html',
        '/today',
        '/assets/index-Bjwu6uTI.js',
        '/assets/index-QpxBRxtj.css',
      ],
      fetchImpl: async (req) => {
        if (!isOnline) {
          throw new TypeError('Failed to fetch');
        }
        installFetchRequests.push(req);
        return new MockResponse(`/* payload for ${req.url} */`, {
          status: 200,
          headers: {
            Vary: 'Origin',
            'Content-Type': req.url.endsWith('.css')
              ? 'text/css'
              : 'application/javascript',
          },
        });
      },
    });

    await dispatchInstall();

    expect(installFetchRequests.length).toBe(5);
    for (const req of installFetchRequests) {
      expect(req.cache).toBe('reload');
      expect(req.mode).toBe('cors');
      expect(req.credentials).toBe('same-origin');
    }

    // Immediate offline reload without an intermediate online refresh
    isOnline = false;

    const jsReq = new MockRequest(`${ORIGIN}/assets/index-Bjwu6uTI.js`, {
      mode: 'cors',
      credentials: 'same-origin',
      headers: { Origin: ORIGIN },
    });
    const cssReq = new MockRequest(`${ORIGIN}/assets/index-QpxBRxtj.css`, {
      mode: 'cors',
      credentials: 'same-origin',
      headers: { Origin: ORIGIN },
    });

    const jsRes = await dispatchFetch(jsReq);
    const cssRes = await dispatchFetch(cssReq);

    expect(jsRes?.status).toBe(200);
    expect(cssRes?.status).toBe(200);
    expect(await jsRes?.text()).toContain('/assets/index-Bjwu6uTI.js');
    expect(await cssRes?.text()).toContain('/assets/index-QpxBRxtj.css');

    const staticMatches = caches.matchCalls.filter((c) =>
      c.queryUrl.includes('/assets/'),
    );
    expect(staticMatches.length).toBeGreaterThanOrEqual(2);
    for (const call of staticMatches) {
      expect(call.options).toEqual({ ignoreSearch: true, ignoreVary: true });
    }
  });

  it('falls back safely during install precaching if first fetch throws', async () => {
    const fetchCalls: MockRequest[] = [];
    let isOnline = true;
    const { caches, dispatchInstall, dispatchFetch } = loadServiceWorker({
      precacheOverride: ['/assets/fallback.js'],
      fetchImpl: async (req) => {
        if (!isOnline) {
          throw new TypeError('Offline');
        }
        fetchCalls.push(req);
        if (fetchCalls.length === 1) {
          throw new TypeError('Transient cors fetch error');
        }
        return new MockResponse('console.log("ok")', {
          status: 200,
          headers: { Vary: 'Origin' },
        });
      },
    });

    await dispatchInstall();
    expect(fetchCalls.length).toBe(2);
    expect(fetchCalls[0]?.mode).toBe('cors');
    expect(fetchCalls[0]?.credentials).toBe('same-origin');
    expect(fetchCalls[1]?.cache).toBe('reload');

    isOnline = false;
    const res = await dispatchFetch(
      new MockRequest(`${ORIGIN}/assets/fallback.js`, {
        headers: { Origin: ORIGIN },
      }),
    );
    expect(res?.status).toBe(200);
    expect(await res?.text()).toBe('console.log("ok")');
    expect(caches.matchCalls[0]?.options).toEqual({
      ignoreSearch: true,
      ignoreVary: true,
    });
  });

  it('falls back to cache.match(url.pathname, { ignoreVary: true }) in handleStaticAssetRequest', async () => {
    const { caches, dispatchFetch } = loadServiceWorker({
      fetchImpl: async () => {
        throw new TypeError('Offline');
      },
    });

    const shellCache = await caches.open('sisa-shell-sisa-dev-v1');
    await shellCache.put(
      '/assets/chunk-only-path.js',
      new MockResponse('export const x = 1;', {
        status: 200,
        headers: { Vary: 'Origin' },
      }),
    );

    const originalMatch = shellCache.match.bind(shellCache);
    shellCache.match = async (query, options) => {
      // Simulate primary Request-based match missing, forcing url.pathname fallback
      if (typeof query !== 'string') {
        caches.matchCalls.push({
          cacheName: 'sisa-shell-sisa-dev-v1',
          query,
          queryUrl: query.url,
          options,
        });
        return undefined;
      }
      return originalMatch(query, options);
    };

    const res = await dispatchFetch(
      new MockRequest(`${ORIGIN}/assets/chunk-only-path.js?v=1`, {
        headers: { Origin: ORIGIN },
      }),
    );

    expect(res?.status).toBe(200);
    expect(await res?.text()).toBe('export const x = 1;');
    expect(caches.matchCalls).toEqual([
      expect.objectContaining({
        options: { ignoreSearch: true, ignoreVary: true },
      }),
      expect.objectContaining({
        query: '/assets/chunk-only-path.js',
        options: { ignoreVary: true },
      }),
    ]);
  });

  it('passes ignoreVary: true in handleNavigateRequest for request, /index.html, and / fallbacks', async () => {
    const { caches, dispatchFetch } = loadServiceWorker({
      fetchImpl: async () => {
        throw new TypeError('Offline');
      },
    });

    const shellCache = await caches.open('sisa-shell-sisa-dev-v1');
    await shellCache.put(
      '/',
      new MockResponse('<html>root-shell</html>', {
        status: 200,
        headers: { Vary: 'Origin' },
      }),
    );

    // Misses /unmapped-route and /index.html, falls back to /
    const navReq = new MockRequest(`${ORIGIN}/unmapped-route?tab=pastry`, {
      mode: 'navigate',
      headers: { Origin: ORIGIN },
    });
    const res = await dispatchFetch(navReq);

    expect(res?.status).toBe(200);
    expect(await res?.text()).toBe('<html>root-shell</html>');
    expect(caches.matchCalls).toEqual([
      expect.objectContaining({
        queryUrl: `${ORIGIN}/unmapped-route?tab=pastry`,
        options: { ignoreSearch: true, ignoreVary: true },
      }),
      expect.objectContaining({
        query: '/index.html',
        options: { ignoreVary: true },
      }),
      expect.objectContaining({
        query: '/',
        options: { ignoreVary: true },
      }),
    ]);

    // Now populate /index.html with Vary: Origin and confirm /index.html fallback hits
    caches.matchCalls.length = 0;
    await shellCache.put(
      '/index.html',
      new MockResponse('<html>index-shell</html>', {
        status: 200,
        headers: { Vary: 'Origin' },
      }),
    );
    const res2 = await dispatchFetch(navReq);
    expect(res2?.status).toBe(200);
    expect(await res2?.text()).toBe('<html>index-shell</html>');
    expect(caches.matchCalls[1]).toMatchObject({
      query: '/index.html',
      options: { ignoreVary: true },
    });
  });

  it('passes ignoreVary: true in handleFontRequest when cached font carries Vary headers', async () => {
    const { caches, dispatchFetch } = loadServiceWorker({
      fetchImpl: async () => {
        throw new TypeError('Offline');
      },
    });

    const fontCache = await caches.open('sisa-fonts-v1');
    const fontUrl = 'https://fonts.googleapis.com/css2?family=Instrument+Serif';
    await fontCache.put(
      fontUrl,
      new MockResponse('@font-face { font-family: "Instrument Serif"; }', {
        status: 200,
        headers: {
          Vary: 'Origin, Accept-Encoding',
          'Content-Type': 'text/css; charset=utf-8',
        },
      }),
    );

    const fontReq = new MockRequest(fontUrl, {
      mode: 'cors',
      headers: {
        Origin: ORIGIN,
        'Accept-Encoding': 'br',
      },
    });
    const res = await dispatchFetch(fontReq);

    expect(res?.status).toBe(200);
    expect(await res?.text()).toContain('Instrument Serif');
    expect(caches.matchCalls).toEqual([
      expect.objectContaining({
        cacheName: 'sisa-fonts-v1',
        queryUrl: fontUrl,
        options: { ignoreVary: true },
      }),
    ]);
  });

  it('bypasses same-origin /v1/* and /healthz requests without calling respondWith or caching', async () => {
    let networkCalled = false;
    const { caches, dispatchFetch } = loadServiceWorker({
      fetchImpl: async () => {
        networkCalled = true;
        return new MockResponse('{"status":"ok"}', { status: 200 });
      },
    });

    const bypassUrls = [
      `${ORIGIN}/healthz`,
      `${ORIGIN}/v1`,
      `${ORIGIN}/v1/prep/today?outletId=out_bangsar_01`,
      `${ORIGIN}/v1/models`,
      `${ORIGIN}/v1/public/sample-forecast`,
    ];

    for (const url of bypassUrls) {
      const normalRes = await dispatchFetch(new MockRequest(url));
      expect(normalRes, `Expected ${url} GET to bypass SW`).toBeUndefined();

      const navRes = await dispatchFetch(
        new MockRequest(url, { mode: 'navigate' }),
      );
      expect(navRes, `Expected ${url} navigate to bypass SW`).toBeUndefined();
    }

    expect(networkCalled).toBe(false);
    expect(caches.matchCalls).toHaveLength(0);
  });

  it('deletes sisa-shell-* caches on SISA_CLEAR_CACHES message without touching fonts', async () => {
    const { caches, dispatchMessage } = loadServiceWorker({
      fetchImpl: async () => new MockResponse('ok', { status: 200 }),
    });

    const shellCache = await caches.open('sisa-shell-abc123');
    await shellCache.put('/today', new MockResponse('<html>today</html>'));
    const fontCache = await caches.open('sisa-fonts-v1');
    await fontCache.put('https://fonts.gstatic.com/s/test.woff2', new MockResponse('font'));

    expect(await caches.keys()).toEqual(['sisa-shell-abc123', 'sisa-fonts-v1']);

    await dispatchMessage({ type: 'SISA_CLEAR_CACHES' });

    expect(await caches.keys()).toEqual(['sisa-fonts-v1']);
  });
});
