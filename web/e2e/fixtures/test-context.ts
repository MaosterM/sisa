import { test as base, expect, type Page } from '@playwright/test';

export const SISA_STORAGE_KEYS = [
  'sisa:onboarding-state',
  'sisa:today-prep-state',
  'sisa:waste-logs',
  'sisa:model-champion',
  'sisa:settings',
] as const;

export type OfflineAuthRole = 'supervisor' | 'hq_ops' | 'ds_admin';

interface MockUserRecord {
  userId: string;
  chainId: string;
  email: string;
  fullName: string;
  displayInitials: string;
  role: OfflineAuthRole;
  outletIds: string[];
  isActive: boolean;
}

const OFFLINE_DEMO_USERS: Record<OfflineAuthRole, MockUserRecord> = {
  supervisor: {
    userId: 'usr_sup_01',
    chainId: 'chn_kopi_kawan',
    email: 'sup.demo@sisa.local',
    fullName: 'Supervisor Demo',
    displayInitials: 'SD',
    role: 'supervisor',
    outletIds: ['out_bangsar_01', 'out_ss2_05'],
    isActive: true,
  },
  hq_ops: {
    userId: 'usr_hq_01',
    chainId: 'chn_kopi_kawan',
    email: 'hq.demo@sisa.local',
    fullName: 'HQ Ops Demo',
    displayInitials: 'HQ',
    role: 'hq_ops',
    outletIds: ['out_bangsar_01', 'out_klcc_02', 'out_gtown_03', 'out_kb_04', 'out_ss2_05'],
    isActive: true,
  },
  ds_admin: {
    userId: 'usr_ds_01',
    chainId: 'chn_kopi_kawan',
    email: 'ds.demo@sisa.local',
    fullName: 'DS Admin Demo',
    displayInitials: 'DS',
    role: 'ds_admin',
    outletIds: ['out_bangsar_01', 'out_klcc_02', 'out_gtown_03', 'out_kb_04', 'out_ss2_05'],
    isActive: true,
  },
};

const ALL_MOCK_OUTLETS = [
  { outletId: 'out_bangsar_01', name: 'Bangsar Kopitiam', state: 'WPKL' },
  { outletId: 'out_klcc_02', name: 'KLCC Express', state: 'WPKL' },
  { outletId: 'out_gtown_03', name: 'George Town Heritage', state: 'Penang' },
  { outletId: 'out_kb_04', name: 'Kota Bharu Central', state: 'Kelantan' },
  { outletId: 'out_ss2_05', name: 'SS2 Kopitiam', state: 'Selangor' },
];

/**
 * Install Playwright route mocks for /v1/auth/* and /v1/users* (test harness only;
 * never adds fake-login bypasses in web/src/) and sign in via the real /login UI.
 */
export async function authenticateOfflineSession(
  page: Page,
  role: OfflineAuthRole = 'hq_ops',
  options: {
    demoLoginEnabled?: boolean;
    chainId?: string;
  } = {},
): Promise<void> {
  await page.unroute('**/v1/auth/**').catch(() => undefined);
  await page.unroute(/\/v1\/users(\/.*)?(\?.*)?$/).catch(() => undefined);

  const baseUser = OFFLINE_DEMO_USERS[role];
  const activeUser: MockUserRecord = {
    ...baseUser,
    chainId: options.chainId ?? baseUser.chainId,
  };
  const mockUsersDb: MockUserRecord[] = Object.values(OFFLINE_DEMO_USERS).map((u) => ({
    ...u,
    chainId: activeUser.chainId,
  }));
  const demoEnabled = options.demoLoginEnabled ?? true;
  // Require real /v1/auth/login before /v1/auth/refresh can succeed
  let sessionRevoked = true;

  await page.route('**/v1/auth/**', async (route) => {
    const req = route.request();
    const url = req.url();

    if (url.endsWith('/v1/auth/config')) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          demoLoginEnabled: demoEnabled,
          appEnv: demoEnabled ? 'development' : 'production',
          demoAccounts: demoEnabled
            ? mockUsersDb.map((u) => ({
                email: u.email,
                role: u.role,
                chainId: u.chainId,
                label: u.fullName,
                userId: u.userId,
                displayInitials: u.displayInitials,
                outletIds: u.outletIds,
              }))
            : [],
        }),
      });
      return;
    }

    if (url.endsWith('/v1/auth/login') && req.method() === 'POST') {
      const body = JSON.parse(req.postData() || '{}') as { email?: string };
      const matched =
        mockUsersDb.find((u) => u.email.toLowerCase() === String(body.email ?? '').toLowerCase()) ??
        activeUser;
      sessionRevoked = false;
      const csrfVal = `csrf_${matched.role}_token`;
      await page.context().addCookies([
        { name: 'sisa_csrf_token', value: csrfVal, url: 'http://127.0.0.1:4173/' },
      ]);
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          accessToken: `mock-jwt-${matched.role}-${Date.now()}`,
          refreshToken: `mock-refresh-${matched.role}`,
          tokenType: 'Bearer',
          expiresIn: 900,
          csrfToken: csrfVal,
          user: {
            userId: matched.userId,
            chainId: matched.chainId,
            role: matched.role,
            outletIds: matched.outletIds,
            displayInitials: matched.displayInitials,
          },
        }),
      });
      return;
    }

    if (url.endsWith('/v1/auth/refresh') && req.method() === 'POST') {
      if (sessionRevoked) {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Session revoked', code: 'TOKEN_REVOKED' }),
        });
        return;
      }
      const csrfVal = `csrf_${activeUser.role}_refreshed`;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          accessToken: `mock-jwt-${activeUser.role}-refreshed`,
          refreshToken: `mock-refresh-${activeUser.role}-2`,
          tokenType: 'Bearer',
          expiresIn: 900,
          csrfToken: csrfVal,
          user: {
            userId: activeUser.userId,
            chainId: activeUser.chainId,
            role: activeUser.role,
            outletIds: activeUser.outletIds,
            displayInitials: activeUser.displayInitials,
          },
        }),
      });
      return;
    }

    if (url.endsWith('/v1/auth/logout') && req.method() === 'POST') {
      sessionRevoked = true;
      await page.context().clearCookies();
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'ok' }),
      });
      return;
    }

    if (url.endsWith('/v1/auth/me') && req.method() === 'GET') {
      const assignedOutlets =
        activeUser.role === 'supervisor'
          ? ALL_MOCK_OUTLETS.filter((o) => activeUser.outletIds.includes(o.outletId))
          : ALL_MOCK_OUTLETS;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          userId: activeUser.userId,
          chainId: activeUser.chainId,
          role: activeUser.role,
          outletIds: activeUser.outletIds,
          displayInitials: activeUser.displayInitials,
          assignedOutlets,
        }),
      });
      return;
    }

    await route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
  });

  await page.route(/\/v1\/users(\/.*)?(\?.*)?$/, async (route) => {
    const req = route.request();
    const method = req.method();
    const url = req.url();
    if (method === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ items: mockUsersDb }),
      });
      return;
    }
    if (method === 'POST') {
      const body = JSON.parse(req.postData() || '{}') as Partial<MockUserRecord>;
      const created: MockUserRecord = {
        userId: `usr_mock_${Date.now()}`,
        chainId: activeUser.chainId,
        email: String(body.email ?? ''),
        fullName: String(body.fullName ?? ''),
        displayInitials: String(body.fullName ?? 'NU')
          .split(/\s+/)
          .map((p) => p[0]?.toUpperCase() ?? '')
          .join('')
          .slice(0, 2) || 'NU',
        role: (body.role as OfflineAuthRole) ?? 'supervisor',
        outletIds: Array.isArray(body.outletIds) ? body.outletIds : [],
        isActive: body.isActive ?? true,
      };
      mockUsersDb.push(created);
      await route.fulfill({
        status: 201,
        contentType: 'application/json',
        body: JSON.stringify(created),
      });
      return;
    }
    if (method === 'PATCH') {
      const targetId = decodeURIComponent(url.split('/v1/users/')[1] ?? '');
      const body = JSON.parse(req.postData() || '{}') as Partial<MockUserRecord>;
      const idx = mockUsersDb.findIndex((u) => u.userId === targetId);
      if (idx === -1) {
        await route.fulfill({ status: 404, contentType: 'application/json', body: '{"detail":"Not found"}' });
        return;
      }
      mockUsersDb[idx] = { ...mockUsersDb[idx], ...body };
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(mockUsersDb[idx]),
      });
      return;
    }
    await route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
  });

  await page.goto('/login?reauth=1', { waitUntil: 'networkidle' });
  await page.getByTestId('login-email-input').fill(activeUser.email);
  await page.getByTestId('login-password-input').fill('dev-only-sisa-demo-password');
  await page.getByTestId('login-submit-btn').click();
  await expect(page).not.toHaveURL(/\/login/);
}

export async function resetClientPersistence(page: Page): Promise<void> {
  await page.context().clearCookies();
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
  allowExpected401?: boolean;
}

export const test = base.extend<{ runtimeGuard: RuntimeGuardState }>({
  runtimeGuard: async ({ page }, use) => {
    const state: RuntimeGuardState = { allowConsoleErrorsWhileOffline: false };
    const pageErrors: string[] = [];
    const consoleErrors: string[] = [];
    const failedAssetRequests: string[] = [];

    // Stub external Google Fonts CDN so sandboxed/offline mock E2E runners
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
        if (state.allowExpected401 && /401 \(Unauthorized\)/i.test(text)) {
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
