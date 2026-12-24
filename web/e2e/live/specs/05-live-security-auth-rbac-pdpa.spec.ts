// -----------------------------------------------------------------------------
// Live E2E Security Suite: Auth, Canonical RBAC, PDPA Hygiene & Tablet Wipe
// -----------------------------------------------------------------------------
// Validates Milestone 5 security invariants end-to-end against the live FastAPI
// backend (`/v1/auth/*`, `/v1/users*`) and `/web` PWA shell.

import {
  DEFAULT_CHAIN_ID,
  SISA_STORAGE_KEYS,
  apiRequestJson,
  captureApiRequests,
  expect,
  listAllCachedUrls,
  loginInBrowser,
  resetClientAndSw,
  test,
  warmUpServiceWorker,
} from '../fixtures/live-context';

test.describe('Live Security: Auth, RBAC, PDPA & Shared-Tablet Wipe', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientAndSw(page);
  });

  // ---------------------------------------------------------------------------
  // 1. Live /login flow, zero X-Sisa-* headers, and zero token persistence
  // ---------------------------------------------------------------------------
  test('enforces live login, Bearer JWT headers, and zero token/PII persistence', async ({
    page,
  }) => {
    const capture = captureApiRequests(page, /\/v1\//);

    // Unauthenticated navigation to protected /today must redirect to /login.
    await page.goto('/today');
    await expect(page).toHaveURL(/\/login/);
    await expect(page.getByRole('heading', { name: 'Sign in to Sisa Ops' })).toBeVisible();

    // Sign in via real /v1/auth/login using showcase demo helper when enabled.
    await loginInBrowser(page, 'supervisor', DEFAULT_CHAIN_ID);
    await expect(page).toHaveURL(/\/today/);

    // Verify identity badge uses displayInitials/role/chainId (no legacy staff PII).
    const identityBadge = page.getByTestId('auth-identity-badge');
    await expect(identityBadge).toBeVisible();
    await expect(identityBadge).toContainText('supervisor');
    await expect(identityBadge).toContainText(DEFAULT_CHAIN_ID);

    // Verify zero X-Sisa-Chain-Id / X-Sisa-Role / X-Sisa-User-Id headers are sent
    // and protected operational calls carry Bearer JWT authorization.
    const protectedRequests = capture.requests.filter(
      (req) => !req.url.includes('/v1/auth/'),
    );
    expect(protectedRequests.length).toBeGreaterThan(0);
    for (const req of protectedRequests) {
      const headerKeys = Object.keys(req.headers).map((k) => k.toLowerCase());
      expect(headerKeys).not.toContain('x-sisa-chain-id');
      expect(headerKeys).not.toContain('x-sisa-role');
      expect(headerKeys).not.toContain('x-sisa-user-id');
      expect(req.headers['authorization'] ?? req.headers['Authorization']).toMatch(
        /^Bearer\s+.+/,
      );
    }

    // Verify tokens and legacy fixture names never appear in localStorage/sessionStorage/DOM.
    const storageAudit = await page.evaluate((keys) => {
      const lsDump: Record<string, string> = {};
      for (let i = 0; i < window.localStorage.length; i += 1) {
        const key = window.localStorage.key(i);
        if (key) {
          lsDump[key] = window.localStorage.getItem(key) ?? '';
        }
      }
      const ssDump: Record<string, string> = {};
      for (let i = 0; i < window.sessionStorage.length; i += 1) {
        const key = window.sessionStorage.key(i);
        if (key) {
          ssDump[key] = window.sessionStorage.getItem(key) ?? '';
        }
      }
      return {
        lsDump,
        ssDump,
        settingsRaw: window.localStorage.getItem(keys.SETTINGS) ?? '',
        bodyText: document.body.innerText,
      };
    }, SISA_STORAGE_KEYS);

    const combinedStorage = JSON.stringify({
      ls: storageAudit.lsDump,
      ss: storageAudit.ssDump,
    });
    expect(combinedStorage).not.toContain('accessToken');
    expect(combinedStorage).not.toContain('refreshToken');
    expect(combinedStorage).not.toContain('Ali Rahman');
    expect(combinedStorage).not.toContain('Mei Ling Tan');
    expect(combinedStorage).not.toContain('Farid Hakim');
    expect(combinedStorage).not.toContain('@kopikawan.my');
    expect(storageAudit.settingsRaw).not.toContain('teamMembers');
    expect(storageAudit.bodyText).not.toContain('Ali Rahman');
    expect(storageAudit.bodyText).not.toContain('Mei Ling Tan');
    expect(storageAudit.bodyText).not.toContain('Farid Hakim');

    capture.stop();
  });

  // ---------------------------------------------------------------------------
  // 2. Canonical RBAC enforcement across supervisor, hq_ops, and ds_admin
  // ---------------------------------------------------------------------------
  test('enforces canonical RBAC route guards and read-only states across roles', async ({
    page,
  }) => {
    // Supervisor: allowed /today and /waste; denied /forecasts, /model-lab, /settings, /users.
    await loginInBrowser(page, 'supervisor', DEFAULT_CHAIN_ID);
    await expect(page).toHaveURL(/\/today/);
    for (const forbidden of ['/forecasts', '/model-lab', '/settings', '/users']) {
      await page.goto(forbidden);
      await expect(page).toHaveURL(/\/today\?denied=1/);
      await expect(page.getByTestId('rbac-denied-alert')).toBeVisible();
    }

    // HQ Ops: /today and /model-lab are strictly read-only; /users is denied.
    await loginInBrowser(page, 'hq_ops', DEFAULT_CHAIN_ID);
    await page.goto('/today');
    await expect(page.getByTestId('today-readonly-badge')).toBeVisible();

    await page.goto('/model-lab');
    await expect(page.getByTestId('modellab-readonly-badge')).toBeVisible();

    await page.goto('/users');
    await expect(page).toHaveURL(/\/forecasts\?denied=1/);
    await expect(page.getByTestId('rbac-denied-alert')).toBeVisible();

    // DS Admin: /today and /waste are denied; /users and /model-lab are allowed.
    await loginInBrowser(page, 'ds_admin', DEFAULT_CHAIN_ID);
    await expect(page).toHaveURL(/\/model-lab/);
    await page.goto('/today');
    await expect(page).toHaveURL(/\/model-lab\?denied=1/);
    await page.goto('/waste');
    await expect(page).toHaveURL(/\/model-lab\?denied=1/);
    await page.goto('/settings');
    await expect(page.getByTestId('manage-users-link')).toBeVisible();
  });

  // ---------------------------------------------------------------------------
  // 3. ds_admin /users CRUD against live /v1/users* API
  // ---------------------------------------------------------------------------
  test('allows ds_admin to list, create, and update users via /users', async ({
    page,
  }) => {
    await loginInBrowser(page, 'ds_admin', DEFAULT_CHAIN_ID);
    await page.goto('/users');
    await expect(page.getByRole('heading', { name: 'User Directory' })).toBeVisible();

    const uniqueSuffix = Date.now();
    const createdEmail = `qa.live.${uniqueSuffix}@example.test`;
    await page.getByTestId('new-user-fullname').fill('Live QA Supervisor');
    await page.getByTestId('new-user-email').fill(createdEmail);
    await page.getByTestId('new-user-password').fill('SisaLivePass!2026');
    await page.getByTestId('create-user-submit-btn').click();

    await expect(page.getByTestId('users-notice-banner')).toBeVisible();

    // Confirm user was persisted in live API and inspect ID for edit check.
    const listRes = await apiRequestJson<{
      items: Array<{ userId: string; email: string; fullName: string }>;
    }>(page, 'GET', '/v1/users', { role: 'ds_admin', chainId: DEFAULT_CHAIN_ID });
    expect(listRes.status).toBe(200);
    expect(Array.isArray(listRes.data.items)).toBe(true);
    const created = listRes.data.items.find((u) => u.email === createdEmail);
    expect(created).toBeTruthy();

    if (created) {
      await page.getByTestId(`edit-user-btn-${created.userId}`).click();
      await page.getByTestId('edit-user-fullname').fill('Live QA Supervisor Updated');
      await page.getByTestId('save-user-edit-btn').click();
      await expect(page.getByTestId(`user-row-${created.userId}`)).toContainText(
        'Live QA Supervisor Updated',
      );
    }
  });

  // ---------------------------------------------------------------------------
  // 4. Shared-tablet logout wipe across localStorage, IndexedDB, and SW caches
  // ---------------------------------------------------------------------------
  test('wipes all localStorage, IndexedDB, and SW caches on logout', async ({ page }) => {
    await warmUpServiceWorker(page, '/login');
    await loginInBrowser(page, 'supervisor', DEFAULT_CHAIN_ID);
    await expect(page).toHaveURL(/\/today/);
    await expect(page.getByRole('heading', { name: /Today's Kitchen Prep List/i })).toBeVisible();

    // Wait for /today hydration to populate IndexedDB 'kv' store before logout so wipe check is non-vacuous.
    const readKvCount = async (): Promise<number> => {
      return page.evaluate(async () => {
        if (!('indexedDB' in window)) return 0;
        if (typeof window.indexedDB.databases === 'function') {
          const dbs = await window.indexedDB.databases();
          if (!dbs.some((d) => d.name === 'sisa-offline-db')) {
            return 0;
          }
        }
        return new Promise<number>((resolve) => {
          const req = window.indexedDB.open('sisa-offline-db', 1);
          req.onupgradeneeded = () => {
            req.transaction?.abort();
            resolve(0);
          };
          req.onsuccess = () => {
            const db = req.result;
            if (!db.objectStoreNames.contains('kv')) {
              db.close();
              resolve(0);
              return;
            }
            const tx = db.transaction('kv', 'readonly');
            const countReq = tx.objectStore('kv').count();
            countReq.onsuccess = () => {
              const count = countReq.result;
              db.close();
              resolve(count);
            };
            countReq.onerror = () => {
              db.close();
              resolve(-1);
            };
          };
          req.onerror = () => resolve(-1);
        });
      });
    };

    await expect.poll(readKvCount, { timeout: 10_000 }).toBeGreaterThan(0);

    // Trigger logout and verify full tablet wipe + redirect to /login.
    await page.getByTestId('logout-btn').click();
    await expect(page).toHaveURL(/\/login/);

    const postLogoutAudit = await page.evaluate(async () => {
      const sisaKeys: string[] = [];
      for (let i = 0; i < window.localStorage.length; i += 1) {
        const key = window.localStorage.key(i);
        if (key && key.startsWith('sisa:')) {
          sisaKeys.push(key);
        }
      }
      // Verify IndexedDB sisa-offline-db ('kv' store) was deleted or emptied.
      let dbEmpty = false;
      if (!('indexedDB' in window)) {
        dbEmpty = true;
      } else {
        const dbs =
          typeof window.indexedDB.databases === 'function'
            ? await window.indexedDB.databases()
            : null;
        if (dbs && !dbs.some((d) => d.name === 'sisa-offline-db')) {
          dbEmpty = true;
        } else {
          dbEmpty = await new Promise<boolean>((resolve) => {
            const req = window.indexedDB.open('sisa-offline-db', 1);
            req.onupgradeneeded = () => {
              req.transaction?.abort();
              resolve(true);
            };
            req.onsuccess = () => {
              const db = req.result;
              if (!db.objectStoreNames.contains('kv')) {
                db.close();
                resolve(true);
                return;
              }
              const tx = db.transaction('kv', 'readonly');
              const countReq = tx.objectStore('kv').count();
              countReq.onsuccess = () => {
                db.close();
                resolve(countReq.result === 0);
              };
              countReq.onerror = () => {
                db.close();
                resolve(false);
              };
            };
            req.onerror = () => resolve(false);
          });
        }
      }
      return { sisaKeys, dbEmpty };
    });

    expect(postLogoutAudit.sisaKeys).toEqual([]);
    expect(postLogoutAudit.dbEmpty).toBe(true);

    // Ensure no dynamic API cache entries remain in CacheStorage.
    const cachesAfterLogout = await listAllCachedUrls(page);
    for (const bucket of cachesAfterLogout) {
      for (const url of bucket.urls) {
        expect(url).not.toContain('/v1/');
      }
    }
  });
});
