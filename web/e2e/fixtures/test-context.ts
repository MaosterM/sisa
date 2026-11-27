import { test as base, expect, type Page } from '@playwright/test';

export const SISA_STORAGE_KEYS = [
  'sisa:onboarding-state',
  'sisa:today-prep-state',
  'sisa:waste-logs',
  'sisa:model-champion',
  'sisa:settings',
] as const;

export async function resetClientPersistence(page: Page): Promise<void> {
  const currentUrl = page.url();
  if (!/^https?:\/\//i.test(currentUrl)) {
    await page.goto('/', { waitUntil: 'load' });
  }
  await page.evaluate(async () => {
    if (window.location.origin === 'null') {
      throw new Error('Cannot reset client persistence on opaque origin');
    }
    localStorage.clear();
    sessionStorage.clear();
    if ('indexedDB' in window && typeof indexedDB.databases === 'function') {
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

export interface RuntimeGuardState {
  allowConsoleErrorsWhileOffline: boolean;
}

export const test = base.extend<{ runtimeGuard: RuntimeGuardState }>({
  runtimeGuard: async ({ page }, use) => {
    const state: RuntimeGuardState = { allowConsoleErrorsWhileOffline: false };
    const pageErrors: string[] = [];
    const consoleErrors: string[] = [];
    const failedAssetRequests: string[] = [];

    const isSameOriginAsset = (urlStr: string): boolean => {
      try {
        const u = new URL(urlStr);
        const pageOrigin = /^https?:\/\//i.test(page.url())
          ? new URL(page.url()).origin
          : 'http://127.0.0.1:4173';
        return u.origin === pageOrigin && u.pathname.includes('/assets/');
      } catch {
        return false;
      }
    };

    page.on('pageerror', (err) => {
      pageErrors.push(`${err.name}: ${err.message}`);
    });
    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        const text = msg.text();
        if (
          state.allowConsoleErrorsWhileOffline &&
          /ERR_INTERNET_DISCONNECTED|Failed to fetch|net::ERR_FAILED/i.test(text)
        ) {
          return;
        }
        consoleErrors.push(text);
      }
    });
    page.on('requestfailed', (req) => {
      if (isSameOriginAsset(req.url())) {
        failedAssetRequests.push(
          `requestfailed: ${req.url()} (${req.failure()?.errorText ?? 'unknown'})`,
        );
      }
    });
    page.on('response', (res) => {
      if (isSameOriginAsset(res.url()) && res.status() >= 400) {
        failedAssetRequests.push(`http-${res.status()}: ${res.url()}`);
      }
    });

    await use(state);

    expect(pageErrors, `Uncaught pageerror(s): ${pageErrors.join(' | ')}`).toEqual([]);
    expect(consoleErrors, `Unexpected console.error(s): ${consoleErrors.join(' | ')}`).toEqual(
      [],
    );
    expect(
      failedAssetRequests,
      `Failed same-origin /assets/ request(s): ${failedAssetRequests.join(' | ')}`,
    ).toEqual([]);
  },
});

export { expect };
