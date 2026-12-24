const CACHE_VERSION = 'sisa-dev-v1';
const SHELL_CACHE = `sisa-shell-${CACHE_VERSION}`;
const FONT_CACHE = 'sisa-fonts-v1';
const PRECACHE_URLS = [
  '/',
  '/index.html',
  '/login',
  '/today',
  '/onboarding',
  '/forecasts',
  '/waste',
  '/model-lab',
  '/settings',
  '/users',
];

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(SHELL_CACHE).then(async (cache) => {
      await Promise.allSettled(
        PRECACHE_URLS.map(async (url) => {
          try {
            let response;
            try {
              response = await fetch(
                new Request(url, {
                  cache: 'reload',
                  mode: 'cors',
                  credentials: 'same-origin',
                }),
              );
            } catch {
              response = await fetch(new Request(url, { cache: 'reload' }));
            }
            if (response && response.ok) {
              await cache.put(url, response.clone());
            }
          } catch {
            // Ignore optional precache failure in offline/dev environments
          }
        }),
      );
    }),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const cacheNames = await caches.keys();
      await Promise.all(
        cacheNames
          .filter((name) => name.startsWith('sisa-shell-') && name !== SHELL_CACHE)
          .map((name) => caches.delete(name)),
      );
      await self.clients.claim();
    })(),
  );
});

function handleFontRequest(request, event) {
  const networkPromise = fetch(request)
    .then(async (response) => {
      if (response && response.ok) {
        const cache = await caches.open(FONT_CACHE);
        await cache.put(request, response.clone());
      }
      return response;
    })
    .catch(() => null);

  if (event && typeof event.waitUntil === 'function') {
    event.waitUntil(networkPromise);
  }

  return (async () => {
    const cache = await caches.open(FONT_CACHE);
    const cached = await cache.match(request, { ignoreVary: true });

    if (cached) {
      return cached;
    }

    const networkResponse = await networkPromise;
    if (networkResponse) {
      return networkResponse;
    }

    if (request.url.includes('fonts.googleapis.com')) {
      return new Response('', {
        status: 200,
        headers: { 'Content-Type': 'text/css; charset=utf-8' },
      });
    }

    return new Response('', {
      status: 200,
      headers: { 'Content-Type': 'font/woff2' },
    });
  })();
}

async function handleNavigateRequest(request) {
  const cache = await caches.open(SHELL_CACHE);
  try {
    const response = await fetch(request);
    if (response && response.ok) {
      await cache.put(request, response.clone());
      const reqUrl = new URL(request.url);
      if (reqUrl.pathname === '/' || reqUrl.pathname === '/index.html') {
        await cache.put('/index.html', response.clone());
      }
    }
    return response;
  } catch {
    return (
      (await cache.match(request, { ignoreSearch: true, ignoreVary: true })) ||
      (await cache.match('/index.html', { ignoreVary: true })) ||
      (await cache.match('/', { ignoreVary: true })) ||
      new Response('Offline — open /today after first online load.', {
        status: 503,
        headers: { 'Content-Type': 'text/plain; charset=utf-8' },
      })
    );
  }
}

async function handleStaticAssetRequest(request) {
  const cache = await caches.open(SHELL_CACHE);
  const url = new URL(request.url);
  const cached =
    (await cache.match(request, { ignoreSearch: true, ignoreVary: true })) ||
    (await cache.match(url.pathname, { ignoreVary: true }));
  if (cached) {
    return cached;
  }

  try {
    const response = await fetch(request);
    if (response && response.ok) {
      await cache.put(request, response.clone());
    }
    return response;
  } catch {
    return new Response('', { status: 504 });
  }
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return;

  // Never cache sw.js itself
  if (url.origin === self.location.origin && url.pathname === '/sw.js') {
    return;
  }

  // Never intercept or cache live API (/v1/*) or healthcheck (/healthz) requests
  if (
    url.origin === self.location.origin &&
    (url.pathname === '/healthz' || url.pathname === '/v1' || url.pathname.startsWith('/v1/'))
  ) {
    return;
  }

  // Google Fonts stale-while-revalidate + offline empty-200 fallback
  if (
    url.hostname === 'fonts.googleapis.com' ||
    url.hostname === 'fonts.gstatic.com'
  ) {
    event.respondWith(handleFontRequest(request, event));
    return;
  }

  // App navigation requests: network-first with cached /index.html fallback
  if (request.mode === 'navigate') {
    event.respondWith(handleNavigateRequest(request));
    return;
  }

  // Same-origin static assets (/assets/*, scripts, styles, icons)
  if (url.origin === self.location.origin) {
    event.respondWith(handleStaticAssetRequest(request));
  }
});

// Shared-tablet wipe listener: deletes app shell caches on logout or unrecoverable 401
self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SISA_CLEAR_CACHES') {
    event.waitUntil(
      caches.keys().then((names) =>
        Promise.all(
          names
            .filter((name) => name.startsWith('sisa-shell-') || name.startsWith('sisa-api-'))
            .map((name) => caches.delete(name)),
        ),
      ),
    );
  }
});
