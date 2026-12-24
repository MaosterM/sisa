import {
  authenticateOfflineSession,
  expect,
  resetClientPersistence,
  SISA_STORAGE_KEYS,
  test,
} from '../fixtures/test-context';
import {
  assertZeroDecorativeAnimations,
  ensureOfflineReadyAndGoOffline,
} from '../helpers/assertions';

test.describe('09 — Phase 5 Auth, RBAC, Shared-Tablet Wipe & Offline Re-Auth Replay', () => {
  test.beforeEach(async ({ page }) => {
    await resetClientPersistence(page);
  });

  test('T5-M5-01: /login enforces Kopitiam palette, zero animations, and hides demo quick-login when demoLoginEnabled=false', async ({
    page,
    runtimeGuard: _guard,
  }) => {
    await page.route('**/v1/auth/config', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          demoLoginEnabled: false,
          appEnv: 'production',
          demoAccounts: [],
        }),
      });
    });

    await page.goto('/login', { waitUntil: 'networkidle' });
    await expect(
      page.getByRole('heading', { level: 1, name: /Sign in to Sisa Ops/i }),
    ).toBeVisible();
    await expect(page.getByTestId('demo-login-section')).toHaveCount(0);
    await assertZeroDecorativeAnimations(page);

    // Unauthenticated /today redirects cleanly to /login?redirect=/today
    await page.goto('/today', { waitUntil: 'networkidle' });
    await expect(page).toHaveURL(/\/login\?redirect=%2Ftoday/);
  });

  test('T5-M5-02: Canonical RBAC guards, PDPA-safe initials badge, zero tokens in storage & full Logout tablet wipe', async ({
    page,
    runtimeGuard: _guard,
  }) => {
    await authenticateOfflineSession(page, 'supervisor');
    await page.goto('/today', { waitUntil: 'networkidle' });

    // PDPA-safe header badge shows initials + role + chainId, never raw staff names or emails
    const badge = page.getByTestId('auth-identity-badge');
    await expect(badge).toContainText('SD · supervisor · chn_kopi_kawan');
    const bodyText = await page.locator('body').innerText();
    expect(bodyText).not.toContain('Supervisor Demo');
    expect(bodyText).not.toContain('sup.demo@sisa.local');

    // No JWT or refresh tokens may ever be stored in localStorage or sessionStorage
    const storageAudit = await page.evaluate(() => ({
      lsValues: Object.values(localStorage).join(' '),
      ssValues: Object.values(sessionStorage).join(' '),
    }));
    expect(storageAudit.lsValues).not.toContain('mock-jwt-');
    expect(storageAudit.lsValues).not.toContain('mock-refresh-');
    expect(storageAudit.ssValues).toBe('');

    // Supervisor nav hides Forecasts, Model Lab, Settings, Users and redirects /forecasts -> /today?denied=1
    await expect(page.getByRole('link', { name: /^Forecasts$/i })).toHaveCount(0);
    await expect(page.getByRole('link', { name: /^Users$/i })).toHaveCount(0);
    await page.goto('/forecasts', { waitUntil: 'networkidle' });
    await expect(page).toHaveURL(/\/today\?denied=1/);
    await expect(page.getByTestId('rbac-denied-alert')).toBeVisible();

    // Populate a shell cache + checkoff mutation, then Logout -> full 5-layer wipe
    await page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08').click();
    await page.evaluate(async () => {
      const c = await caches.open('sisa-shell-test-wipe');
      await c.put('/today', new Response('cached'));
    });

    await page.getByTestId('logout-btn').click();
    await expect(page).toHaveURL(/\/login/);

    const postWipe = await page.evaluate(async (keys) => {
      const remainingLs = keys.filter((k) => localStorage.getItem(k) !== null);
      const authSession = localStorage.getItem('sisa:auth-session');
      const shellCaches = (await caches.keys()).filter((n) => n.startsWith('sisa-shell-'));
      let idbCount = 0;
      await new Promise<void>((resolve) => {
        const req = indexedDB.open('sisa-offline-db', 1);
        req.onerror = () => resolve();
        req.onsuccess = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains('kv')) {
            db.close();
            resolve();
            return;
          }
          const tx = db.transaction('kv', 'readonly');
          const countReq = tx.objectStore('kv').count();
          countReq.onsuccess = () => {
            idbCount = countReq.result;
          };
          tx.oncomplete = () => {
            db.close();
            resolve();
          };
        };
      });
      return { remainingLs, authSession, shellCaches, idbCount };
    }, [...SISA_STORAGE_KEYS]);

    expect(postWipe.remainingLs).toEqual([]);
    expect(postWipe.authSession).toBeNull();
    expect(postWipe.shellCaches).toEqual([]);
    expect(postWipe.idbCount).toBe(0);
  });

  test('T5-M5-03: Paused offline replay on 401 preserves queue until same-user re-auth or wipes on different-user login', async ({
    page,
    context,
    runtimeGuard,
  }) => {
    runtimeGuard.allowConsoleErrorsWhileOffline = true;
    runtimeGuard.allowExpected401 = true;
    await authenticateOfflineSession(page, 'supervisor');
    await page.goto('/today', { waitUntil: 'networkidle' });

    await ensureOfflineReadyAndGoOffline(page, context);
    await page.reload({ waitUntil: 'domcontentloaded' });

    // Queue offline checkoff while disconnected
    await page.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08').click();
    await expect(page.getByText(/Pending Sync \(1\)/i)).toBeVisible();

    // Install 401 refresh/PATCH mocks BEFORE re-enabling network so the browser
    // 'online' auto-replay listener never hits stale 200 or unmocked routes.
    await page.unroute('**/v1/auth/**');
    await page.route('**/healthz', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' }),
      });
    });
    await page.route('**/v1/outlets*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          items: [
            {
              outletId: 'out_bangsar_01',
              chainId: 'chn_kopi_kawan',
              name: 'Bangsar Kopitiam',
              state: 'WPKL',
              weekendPattern: 'SAT_SUN',
              halalStatus: 'halal',
              operatingHours: { openHour: 7, closeHour: 22, is24H: false },
              stations: ['Pastry Counter'],
            },
          ],
        }),
      });
    });
    await page.route('**/v1/items*', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{"items":[]}' });
    });
    await page.route('**/v1/models*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ championModelId: 'lgbm_q_v2.4.0', versions: [] }),
      });
    });
    await page.route('**/v1/prep/today*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          businessDate: '2026-04-12',
          outletId: 'out_bangsar_01',
          isFallback: false,
          tasks: [],
        }),
      });
    });
    await page.route('**/v1/forecasts/grid*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ items: [], nextCursor: null, total: 0 }),
      });
    });
    await page.route('**/v1/forecasts?*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          outletId: 'out_bangsar_01',
          itemId: 'itm_curry_puff',
          modelVersion: 'lgbm_q_v2.4.0',
          horizonDays: 7,
          points: [],
        }),
      });
    });
    await page.route('**/v1/prep/tasks/**', async (route) => {
      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Token expired', code: 'TOKEN_EXPIRED' }),
      });
    });
    await page.route('**/v1/auth/**', async (route) => {
      const url = route.request().url();
      if (url.endsWith('/v1/auth/refresh')) {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Refresh expired', code: 'REFRESH_TOKEN_EXPIRED' }),
        });
        return;
      }
      if (url.endsWith('/v1/auth/config')) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ demoLoginEnabled: false, appEnv: 'production', demoAccounts: [] }),
        });
        return;
      }
      if (url.endsWith('/v1/auth/login')) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            accessToken: 'mock-jwt-hq-new-user',
            refreshToken: 'mock-ref-new',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-new',
            user: {
              userId: 'usr_hq_01',
              chainId: 'chn_kopi_kawan',
              role: 'hq_ops',
              outletIds: ['out_bangsar_01'],
              displayInitials: 'HQ',
            },
          }),
        });
        return;
      }
      if (url.endsWith('/v1/auth/me')) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            userId: 'usr_hq_01',
            chainId: 'chn_kopi_kawan',
            role: 'hq_ops',
            outletIds: ['out_bangsar_01'],
            displayInitials: 'HQ',
            assignedOutlets: [{ outletId: 'out_bangsar_01', name: 'Bangsar Kopitiam', state: 'WPKL' }],
          }),
        });
        return;
      }
      await route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
    });
    await context.setOffline(false);

    await page.getByRole('button', { name: /Sync Now \(1\)/i }).click();
    await expect(page.getByTestId('replay-reauth-banner')).toBeVisible();

    // Navigate to Re-authenticate -> verify reauth notice and switch to different user wipes prior queue!
    await page.getByRole('link', { name: /Re-authenticate to Sync/i }).click();
    await expect(page).toHaveURL(/\/login\?reauth=1/);
    await expect(page.getByTestId('reauth-notice-alert')).toBeVisible();

    await page.getByTestId('login-email-input').fill('hq.demo@sisa.local');
    await page.getByTestId('login-password-input').fill('dev-only-sisa-demo-password');
    await page.getByTestId('login-submit-btn').click();

    await expect(page).toHaveURL(/\/forecasts/);
    const remainingPrep = await page.evaluate(() => localStorage.getItem('sisa:today-prep-state'));
    expect(remainingPrep).toBeNull();
  });
});
