import { QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  FIXTURE_MENU_ITEMS,
  FIXTURE_MODEL_VERSIONS,
  FIXTURE_OUTLETS,
  getDefaultTodayPrepState,
  SAMPLE_BUSINESS_DATE,
} from '@/data/fixtures';
import {
  ensureAuthenticatedSession,
  fetchPrepToday,
  loginWithCredentials,
  logoutAndWipe,
  resetApiProbeCacheForTests,
  SisaApiUnavailableError,
} from '@/lib/api';
import {
  getAccessToken,
  getAuthEpoch,
  getCurrentSession,
  isReplayPausedForReauth,
  resetAuthStateForTests,
  setAuthSessionForTests,
} from '@/lib/auth';
import { createSisaQueryClient } from '@/lib/queries';
import {
  AUTH_SESSION_STORAGE_KEY,
  isValidAuthSessionProfile,
  readOfflineSessionProfile,
  readStorage,
  resetAllSisaStorage,
  STORAGE_KEYS,
  writeOfflineSessionProfile,
  writeStorage,
} from '@/lib/storage';
import { createSisaRouter } from '@/router';
import type { TodayPrepPersistedState } from '@/types/domain';

// --- Section 1: Test Harness & Response Builders ---

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function renderAt(initialPath: string) {
  const queryClient = createSisaQueryClient();
  const router = createSisaRouter();
  router.update({
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  const rendered = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { ...rendered, queryClient, router };
}

describe('Phase 5 Auth, RBAC, Offline Replay Re-Auth & Tablet Wipe', () => {
  beforeEach(() => {
    resetAllSisaStorage();
    resetAuthStateForTests();
    resetApiProbeCacheForTests();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    resetAuthStateForTests();
    resetApiProbeCacheForTests();
  });

  // --- Section 2: /login Demo Gate & Authentication Errors ---

  it('shows demo quick-login only when demoLoginEnabled=true and hides it in production', async () => {
    let demoEnabled = true;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/config')) {
          return jsonResponse({
            demoLoginEnabled: demoEnabled,
            appEnv: demoEnabled ? 'development' : 'production',
            demoAccounts: demoEnabled
              ? [
                  {
                    email: 'sup@chain.test',
                    role: 'supervisor',
                    chainId: 'chn_kopi_kawan',
                    label: 'Bangsar Shift Supervisor',
                    userId: 'usr_sup_01',
                    displayInitials: 'AR',
                    outletIds: ['out_bangsar_01'],
                  },
                ]
              : [],
          });
        }
        return jsonResponse({ detail: 'Unauthorized' }, 401);
      }),
    );

    const first = renderAt('/login');
    expect(await screen.findByTestId('demo-login-section')).toBeInTheDocument();
    expect(screen.getByTestId('demo-login-usr_sup_01')).toBeInTheDocument();
    first.unmount();

    demoEnabled = false;
    renderAt('/login');
    expect(
      await screen.findByRole('heading', { name: /Sign in to Sisa Ops/i }),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.queryByTestId('demo-login-section')).not.toBeInTheDocument();
    });
  });

  it('renders invalid-credentials error on 401 login failure without writing tokens', async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/config')) {
          return jsonResponse({ demoLoginEnabled: false, appEnv: 'production', demoAccounts: [] });
        }
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({ detail: 'Invalid email or password', code: 'INVALID_CREDENTIALS' }, 401);
        }
        return jsonResponse({}, 404);
      }),
    );

    renderAt('/login');
    await user.type(await screen.findByTestId('login-email-input'), 'bad@chain.test');
    await user.type(screen.getByTestId('login-password-input'), 'wrong-pass');
    await user.click(screen.getByTestId('login-submit-btn'));

    expect(await screen.findByTestId('login-error-alert')).toHaveTextContent(
      /Invalid email or password/i,
    );
    expect(getAccessToken()).toBeNull();
    expect(window.localStorage.getItem(AUTH_SESSION_STORAGE_KEY)).toBeNull();
  });

  // --- Section 3: Canonical RBAC Route Guards & Read-Only Enforcement ---

  it('redirects unauthenticated requests to /login and enforces canonical RBAC per role', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/refresh')) {
          return jsonResponse({ detail: 'Missing refresh token', code: 'MISSING_REFRESH_TOKEN' }, 401);
        }
        if (url.endsWith('/v1/auth/config')) {
          return jsonResponse({ demoLoginEnabled: false, appEnv: 'production', demoAccounts: [] });
        }
        return jsonResponse({}, 404);
      }),
    );

    // Unauthenticated /today -> /login
    const unauth = renderAt('/today');
    expect(
      await screen.findByRole('heading', { name: /Sign in to Sisa Ops/i }),
    ).toBeInTheDocument();
    unauth.unmount();

    // Supervisor blocked from /forecasts -> redirected to /today with RBAC alert
    setAuthSessionForTests('supervisor');
    const sup = renderAt('/forecasts');
    expect(
      await screen.findByRole('heading', { name: /Today's Kitchen Prep List/i }),
    ).toBeInTheDocument();
    expect(screen.getByTestId('rbac-denied-alert')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /^Forecasts$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /^Settings$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /^Users$/i })).not.toBeInTheDocument();
    sup.unmount();

    // DS Admin blocked from /today -> redirected to /model-lab and /today link hidden
    setAuthSessionForTests('ds_admin');
    const ds = renderAt('/today');
    expect(await screen.findByRole('heading', { name: /Model Lab/i })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /^Today$/i })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: /^Users$/i })).toBeInTheDocument();
    ds.unmount();

    // HQ Ops sees read-only /today (disabled checkoffs) and read-only /model-lab (zero backtests/promote)
    const hqCalls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        hqCalls.push(url);
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/outlets')) return jsonResponse(FIXTURE_OUTLETS);
        if (url.includes('/v1/items')) {
          return jsonResponse({ items: FIXTURE_MENU_ITEMS, pageInfo: { nextCursor: null, hasMore: false, limit: 200 } });
        }
        if (url.endsWith('/v1/models')) {
          return jsonResponse({ championModelId: 'lgbm_q_v2.4.0', versions: FIXTURE_MODEL_VERSIONS });
        }
        if (url.includes('/v1/prep/today')) {
          return jsonResponse({
            outletId: 'out_bangsar_01',
            businessDate: SAMPLE_BUSINESS_DATE,
            timezone: 'Asia/Kuala_Lumpur',
            modelVersionId: 'lgbm_q_v2.4.0',
            isFallback: false,
            freshness: { status: 'READY', sourceRunDate: SAMPLE_BUSINESS_DATE, generatedAtMyt: `${SAMPLE_BUSINESS_DATE}T04:00:00+08:00`, banner: null },
            tasks: [],
          });
        }
        return jsonResponse({}, 404);
      }),
    );

    setAuthSessionForTests('hq_ops');
    const hqModel = renderAt('/model-lab');
    expect(await screen.findByTestId('modellab-readonly-badge')).toBeInTheDocument();
    expect(screen.queryByTestId('promote-btn-lgbm_q_v2.5.0_rc1')).not.toBeInTheDocument();
    expect(hqCalls.some((u) => u.includes('/backtests'))).toBe(false);
    hqModel.unmount();

    renderAt('/today');
    expect(await screen.findByTestId('today-readonly-badge')).toBeInTheDocument();
    expect(
      screen.getByTestId('prep-toggle-tsk_out_bangsar_01_itm_curry_puff_08'),
    ).toBeDisabled();
  });

  // --- Section 4: Supervisor Zero-403 Settings & Model Promotion Body Purity ---

  it('never fetches /v1/outlets or /v1/items as supervisor and omits promotedBy from /promote', async () => {
    const calledUrls: string[] = [];
    let promoteBody = '';
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        calledUrls.push(url);
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.includes('/v1/prep/today')) {
          return jsonResponse({
            outletId: 'out_bangsar_01',
            businessDate: SAMPLE_BUSINESS_DATE,
            timezone: 'Asia/Kuala_Lumpur',
            modelVersionId: 'lgbm_q_v2.4.0',
            isFallback: false,
            freshness: { status: 'READY', sourceRunDate: SAMPLE_BUSINESS_DATE, generatedAtMyt: `${SAMPLE_BUSINESS_DATE}T04:00:00+08:00`, banner: null },
            tasks: [],
          });
        }
        if (url.endsWith('/promote') && init?.method === 'POST') {
          promoteBody = String(init.body ?? '');
          return jsonResponse({ championModelId: 'lgbm_q_v2.5.0_rc1', versions: FIXTURE_MODEL_VERSIONS });
        }
        return jsonResponse({}, 404);
      }),
    );

    setAuthSessionForTests('supervisor');
    const supToday = renderAt('/today');
    expect(await screen.findByTestId('auth-identity-badge')).toHaveTextContent(
      'AR · supervisor · chn_kopi_kawan',
    );
    await waitFor(() => {
      expect(calledUrls.some((u) => u.includes('/v1/prep/today'))).toBe(true);
    });
    expect(calledUrls.some((u) => u.includes('/v1/outlets'))).toBe(false);
    expect(calledUrls.some((u) => u.includes('/v1/items'))).toBe(false);
    supToday.unmount();

    setAuthSessionForTests('ds_admin');
    const { promoteModel } = await import('@/lib/api');
    await promoteModel('lgbm_q_v2.5.0_rc1');
    expect(JSON.parse(promoteBody)).toEqual({});
    expect(promoteBody).not.toContain('promotedBy');
  });

  // --- Section 5: Logout Wipe, Offline Waste Queueing, 401 Pause & User Switch Wipe ---

  it('queues offline waste logs, pauses replay on 401, wipes on user switch, and resumes on same-user re-login', async () => {
    const user = userEvent.setup();
    setAuthSessionForTests('supervisor', { userId: 'usr_sup_01', chainId: 'chn_kopi_kawan' }, 'jwt-1');

    // 1. Offline /waste mutation queues /v1/waste-logs into pendingMutations[]
    vi.stubGlobal('fetch', vi.fn(async () => {
      throw new TypeError('Offline');
    }));
    const wasteRender = renderAt('/waste');
    await screen.findByRole('heading', { name: /10-Second Waste Log/i });
    await user.click(screen.getByTestId('submit-waste-btn'));

    await waitFor(() => {
      const todayState = readStorage<TodayPrepPersistedState | null>(STORAGE_KEYS.TODAY_PREP_STATE, null);
      expect(todayState?.pendingMutations.some((m) => m.endpoint === '/v1/waste-logs')).toBe(true);
    });
    wasteRender.unmount();

    // 2. Reconnect replay hits unrecoverable 401 -> pauses replay & shows banner without dropping queue
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/waste-logs') || url.endsWith('/v1/auth/refresh')) {
          return jsonResponse({ detail: 'Refresh expired', code: 'REFRESH_TOKEN_EXPIRED' }, 401);
        }
        if (url.includes('/v1/prep/today')) {
          return jsonResponse({
            outletId: 'out_bangsar_01',
            businessDate: SAMPLE_BUSINESS_DATE,
            timezone: 'Asia/Kuala_Lumpur',
            modelVersionId: 'lgbm_q_v2.4.0',
            isFallback: false,
            freshness: { status: 'READY', sourceRunDate: SAMPLE_BUSINESS_DATE, generatedAtMyt: `${SAMPLE_BUSINESS_DATE}T04:00:00+08:00`, banner: null },
            tasks: [],
          });
        }
        return jsonResponse({}, 404);
      }),
    );

    const todayRender = renderAt('/today');
    await screen.findByRole('heading', { name: /Today's Kitchen Prep List/i });
    await user.click(screen.getByRole('button', { name: /Sync Now/i }));

    expect(await screen.findByTestId('replay-reauth-banner')).toBeInTheDocument();
    const pausedQueue = readStorage<TodayPrepPersistedState | null>(STORAGE_KEYS.TODAY_PREP_STATE, null);
    expect(pausedQueue?.pendingMutations.length).toBeGreaterThan(0);

    // 3. Same-user re-login resumes replay and clears pendingMutations[]
    let replaySucceeded = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({
            accessToken: 'jwt-reauth-same',
            refreshToken: 'ref-2',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-2',
            user: {
              userId: 'usr_sup_01',
              chainId: 'chn_kopi_kawan',
              role: 'supervisor',
              outletIds: ['out_bangsar_01'],
              displayInitials: 'AR',
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          return jsonResponse({
            userId: 'usr_sup_01',
            chainId: 'chn_kopi_kawan',
            role: 'supervisor',
            outletIds: ['out_bangsar_01'],
            displayInitials: 'AR',
            assignedOutlets: [{ outletId: 'out_bangsar_01', name: 'Bangsar Kopitiam', state: 'WPKL' }],
          });
        }
        if (url.endsWith('/v1/waste-logs') && init?.method === 'POST') {
          replaySucceeded = true;
          return jsonResponse({
            wasteLogId: 'wst_replayed_1',
            outletId: 'out_bangsar_01',
            itemId: 'itm_curry_puff',
            businessDate: SAMPLE_BUSINESS_DATE,
            kg: 0.43,
            qtyUnits: 5,
            myrLoss: 5.5,
            reason: 'end_of_day_unsold',
            loggedAt: `${SAMPLE_BUSINESS_DATE}T22:00:00+08:00`,
          }, 201);
        }
        return jsonResponse({}, 404);
      }),
    );

    await loginWithCredentials('sup@chain.test', 'valid-pass');
    await waitFor(() => expect(replaySucceeded).toBe(true));
    await waitFor(() => {
      const synced = readStorage<TodayPrepPersistedState | null>(STORAGE_KEYS.TODAY_PREP_STATE, null);
      expect(synced?.pendingMutations).toEqual([]);
    });

    // 4. Different-user login over queued state wipes previous user's pendingMutations first!
    writeStorage(STORAGE_KEYS.TODAY_PREP_STATE, {
      ...getDefaultTodayPrepState(),
      pendingMutations: [
        {
          idempotencyKey: 'prev_user_mut',
          endpoint: '/v1/waste-logs',
          method: 'POST',
          payload: { outletId: 'out_bangsar_01', itemId: 'itm_curry_puff', qtyUnits: 2, reason: 'other' },
          createdAtMyt: `${SAMPLE_BUSINESS_DATE}T22:00:00+08:00`,
        },
      ],
    });
    let replayedAfterUserSwitch = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({
            accessToken: 'jwt-other-user',
            refreshToken: 'ref-3',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-3',
            user: {
              userId: 'usr_hq_other',
              chainId: 'chn_mamak_maju',
              role: 'hq_ops',
              outletIds: ['out_mamak_01'],
              displayInitials: 'OT',
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          return jsonResponse({
            userId: 'usr_hq_other',
            chainId: 'chn_mamak_maju',
            role: 'hq_ops',
            outletIds: ['out_mamak_01'],
            displayInitials: 'OT',
            assignedOutlets: [{ outletId: 'out_mamak_01', name: 'Mamak Maju', state: 'Selangor' }],
          });
        }
        if (url.endsWith('/v1/waste-logs') && init?.method === 'POST') {
          replayedAfterUserSwitch = true;
        }
        return jsonResponse({}, 404);
      }),
    );

    await loginWithCredentials('other@mamak.test', 'valid-pass');
    expect(replayedAfterUserSwitch).toBe(false);
    expect(window.localStorage.getItem(STORAGE_KEYS.TODAY_PREP_STATE)).toBeNull();
    todayRender.unmount();
  });

  // --- Section 6: DS Admin /users CRUD & Logout Wipe ---

  it('supports ds_admin /users CRUD and wipes tablet state on Logout click', async () => {
    const user = userEvent.setup();
    const usersDb = [
      {
        userId: 'usr_ds_01',
        chainId: 'chn_kopi_kawan',
        email: 'ds@chain.test',
        fullName: 'Test DS Admin',
        displayInitials: 'TD',
        role: 'ds_admin',
        outletIds: ['out_bangsar_01'],
        isActive: true,
      },
    ];
    let logoutCalled = false;

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = init?.method ?? 'GET';
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/outlets')) return jsonResponse(FIXTURE_OUTLETS);
        if (url.includes('/v1/items')) {
          return jsonResponse({ items: FIXTURE_MENU_ITEMS, pageInfo: { nextCursor: null, hasMore: false, limit: 200 } });
        }
        if (url.endsWith('/v1/users') && method === 'GET') {
          return jsonResponse({ items: usersDb });
        }
        if (url.endsWith('/v1/users') && method === 'POST') {
          const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
          const created = {
            userId: 'usr_new_01',
            chainId: 'chn_kopi_kawan',
            email: String(body.email),
            fullName: String(body.fullName),
            displayInitials: 'NH',
            role: body.role as 'supervisor' | 'hq_ops' | 'ds_admin',
            outletIds: (body.outletIds as string[]) ?? [],
            isActive: Boolean(body.isActive),
          };
          usersDb.push(created);
          return jsonResponse(created, 201);
        }
        if (url.endsWith('/v1/auth/logout')) {
          logoutCalled = true;
          return jsonResponse({ status: 'ok' });
        }
        if (url.endsWith('/v1/auth/config')) {
          return jsonResponse({ demoLoginEnabled: false, appEnv: 'production', demoAccounts: [] });
        }
        return jsonResponse({}, 404);
      }),
    );

    setAuthSessionForTests('ds_admin');
    renderAt('/users');

    expect(await screen.findByTestId('user-row-usr_ds_01')).toBeInTheDocument();
    await user.type(screen.getByTestId('new-user-fullname'), 'Nurul Huda');
    await user.type(screen.getByTestId('new-user-email'), 'nurul@chain.test');
    await user.type(screen.getByTestId('new-user-password'), 'StrongPass123!');
    await user.click(screen.getByTestId('create-user-submit-btn'));

    expect(await screen.findByTestId('users-notice-banner')).toHaveTextContent(/NH/i);
    expect(await screen.findByTestId('user-row-usr_new_01')).toBeInTheDocument();

    // Click Logout button -> revokes API + wipes localStorage & memory + transitions to /login
    await user.click(screen.getByTestId('logout-btn'));
    expect(
      await screen.findByRole('heading', { name: /Sign in to Sisa Ops/i }),
    ).toBeInTheDocument();
    expect(logoutCalled).toBe(true);
    expect(getAccessToken()).toBeNull();
    expect(window.localStorage.getItem(AUTH_SESSION_STORAGE_KEY)).toBeNull();
  });

  // --- Section 7: Iteration 2 Security Regressions (authEpoch Race, Orphaned Wipe, Nested PII, Chain Outlets) ---

  it('prevents stale 401 refresh race from wiping a newly logged-in user session (Obj2c)', async () => {
    let resolveDeferredRefresh!: (res: Response) => void;
    const deferredRefreshPromise = new Promise<Response>((resolve) => {
      resolveDeferredRefresh = resolve;
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/v1/prep/today')) {
          return jsonResponse({ detail: 'Token expired', code: 'TOKEN_EXPIRED' }, 401);
        }
        if (url.endsWith('/v1/auth/refresh')) {
          return deferredRefreshPromise;
        }
        if (url.endsWith('/v1/auth/logout')) {
          return jsonResponse({ status: 'ok' });
        }
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({
            accessToken: 'USER_B_ACTIVE_JWT',
            refreshToken: 'ref-b-1',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-b-1',
            user: {
              userId: 'usr_b',
              chainId: 'chn_mamak_maju',
              role: 'supervisor',
              outletIds: ['out_mamak_01'],
              displayInitials: 'UB',
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          return jsonResponse({
            userId: 'usr_b',
            chainId: 'chn_mamak_maju',
            role: 'supervisor',
            outletIds: ['out_mamak_01'],
            displayInitials: 'UB',
            assignedOutlets: [{ outletId: 'out_mamak_01', name: 'Mamak Maju', state: 'Selangor' }],
          });
        }
        return jsonResponse({}, 404);
      }),
    );

    setAuthSessionForTests('supervisor', { userId: 'usr_a', chainId: 'chn_kopi_kawan' }, 'USER_A_EXPIRED_JWT');
    const inflightReq = fetchPrepToday('out_bangsar_01');

    // Wait until User A's 401 triggers /v1/auth/refresh, then logout & immediately sign in as User B
    await waitFor(() => {
      const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
      expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith('/v1/auth/refresh'))).toBe(true);
    });

    await logoutAndWipe();
    await loginWithCredentials('userb@mamak.test', 'valid-pass');
    expect(getAccessToken()).toBe('USER_B_ACTIVE_JWT');
    expect(getCurrentSession()?.userId).toBe('usr_b');

    // Resolve User A's stale refresh after User B is active
    resolveDeferredRefresh(
      jsonResponse({
        accessToken: 'STALE_USER_A_JWT',
        refreshToken: 'ref-a-stale',
        tokenType: 'Bearer',
        expiresIn: 900,
        csrfToken: 'csrf-a-stale',
        user: {
          userId: 'usr_a',
          chainId: 'chn_kopi_kawan',
          role: 'supervisor',
          outletIds: ['out_bangsar_01'],
          displayInitials: 'UA',
        },
      }),
    );

    await expect(inflightReq).rejects.toBeInstanceOf(SisaApiUnavailableError);
    expect(getAccessToken()).toBe('USER_B_ACTIVE_JWT');
    expect(getCurrentSession()?.userId).toBe('usr_b');
  });

  it('prevents stale 401 bootstrap refresh in ensureAuthenticatedSession() from wiping a newer login (Obj2c-4)', async () => {
    let resolveDeferredBootstrapRefresh!: (res: Response) => void;
    const deferredBootstrapRefresh = new Promise<Response>((resolve) => {
      resolveDeferredBootstrapRefresh = resolve;
    });

    // Seed prior User A offline profile with empty in-memory access token so bootstrap enters refresh
    writeOfflineSessionProfile({
      userId: 'usr_a',
      chainId: 'chn_kopi_kawan',
      role: 'supervisor',
      outletIds: ['out_bangsar_01'],
      displayInitials: 'UA',
      assignedOutlets: [{ outletId: 'out_bangsar_01', name: 'Bangsar Kopitiam', state: 'WPKL' }],
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/refresh')) {
          return deferredBootstrapRefresh;
        }
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({
            accessToken: 'USER_B_ACTIVE_JWT',
            refreshToken: 'ref-b-2',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-b-2',
            user: {
              userId: 'usr_b',
              chainId: 'chn_mamak_maju',
              role: 'supervisor',
              outletIds: ['out_mamak_01'],
              displayInitials: 'UB',
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          return jsonResponse({
            userId: 'usr_b',
            chainId: 'chn_mamak_maju',
            role: 'supervisor',
            outletIds: ['out_mamak_01'],
            displayInitials: 'UB',
            assignedOutlets: [{ outletId: 'out_mamak_01', name: 'Mamak Maju', state: 'Selangor' }],
          });
        }
        return jsonResponse({}, 404);
      }),
    );

    const bootstrapPromise = ensureAuthenticatedSession();
    await waitFor(() => {
      const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
      expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith('/v1/auth/refresh'))).toBe(true);
    });

    // User B signs in while User A's bootstrap /v1/auth/refresh is still pending
    await loginWithCredentials('userb@mamak.test', 'pass1234');
    expect(getAccessToken()).toBe('USER_B_ACTIVE_JWT');
    expect(getCurrentSession()?.userId).toBe('usr_b');

    // Stale bootstrap /v1/auth/refresh now fails with 401 REFRESH_EXPIRED
    resolveDeferredBootstrapRefresh(
      jsonResponse({ detail: 'Refresh token expired', code: 'REFRESH_EXPIRED' }, 401),
    );

    const resolvedSession = await bootstrapPromise;
    expect(resolvedSession?.userId).toBe('usr_b');
    expect(getAccessToken()).toBe('USER_B_ACTIVE_JWT');
    expect(getCurrentSession()?.userId).toBe('usr_b');
  });

  it('wipes orphaned pendingMutations when sisa:auth-session is absent before login (Obj3b)', async () => {
    writeStorage(STORAGE_KEYS.TODAY_PREP_STATE, {
      ...getDefaultTodayPrepState(),
      pendingMutations: [
        {
          idempotencyKey: 'orphan_mut',
          endpoint: '/v1/waste-logs',
          method: 'POST',
          payload: { outletId: 'out_bangsar_01', itemId: 'itm_curry_puff', qtyUnits: 3, reason: 'other' },
          createdAtMyt: `${SAMPLE_BUSINESS_DATE}T22:00:00+08:00`,
        },
      ],
    });
    window.localStorage.removeItem(AUTH_SESSION_STORAGE_KEY);
    resetAuthStateForTests();

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({
            accessToken: 'jwt-new-shift',
            refreshToken: 'ref-new-shift',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-new-shift',
            user: {
              userId: 'usr_new_shift',
              chainId: 'chn_mamak_maju',
              role: 'supervisor',
              outletIds: ['out_mamak_01'],
              displayInitials: 'NS',
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          return jsonResponse({
            userId: 'usr_new_shift',
            chainId: 'chn_mamak_maju',
            role: 'supervisor',
            outletIds: ['out_mamak_01'],
            displayInitials: 'NS',
            assignedOutlets: [{ outletId: 'out_mamak_01', name: 'Mamak Maju', state: 'Selangor' }],
          });
        }
        return jsonResponse({}, 404);
      }),
    );

    await loginWithCredentials('newshift@mamak.test', 'valid-pass');
    const postLoginState = readStorage<TodayPrepPersistedState | null>(STORAGE_KEYS.TODAY_PREP_STATE, null);
    expect(postLoginState?.pendingMutations ?? []).toEqual([]);
    expect(window.localStorage.getItem(STORAGE_KEYS.TODAY_PREP_STATE)).toBeNull();
  });

  it('rejects nested PII/token keys inside assignedOutlets in isValidAuthSessionProfile', () => {
    const poisoned = {
      userId: 'usr_sup_01',
      chainId: 'chn_kopi_kawan',
      role: 'supervisor',
      displayInitials: 'AR',
      outletIds: ['out_bangsar_01'],
      assignedOutlets: [
        {
          outletId: 'out_bangsar_01',
          name: 'Bangsar Kopitiam',
          state: 'WPKL',
          email: 'leaked@chain.test',
        },
      ],
    };
    expect(isValidAuthSessionProfile(poisoned)).toBe(false);

    window.localStorage.setItem(AUTH_SESSION_STORAGE_KEY, JSON.stringify(poisoned));
    expect(readOfflineSessionProfile()).toBeNull();
    expect(window.localStorage.getItem(AUTH_SESSION_STORAGE_KEY)).toBeNull();
  });

  it('reconciles UsersPage default outletIds to the active chain outlets for non-default ds_admin', async () => {
    const user = userEvent.setup();
    const createdPayloads: Array<Record<string, unknown>> = [];
    const mamakOutlets = [
      {
        ...FIXTURE_OUTLETS[0],
        outletId: 'out_mamak_01',
        chainId: 'chn_mamak_maju',
        code: 'MMJ-01',
        name: 'Mamak Maju PJ',
      },
    ];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = init?.method ?? 'GET';
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/outlets')) {
          return jsonResponse(mamakOutlets);
        }
        if (url.includes('/v1/items')) {
          return jsonResponse({
            items: [{ ...FIXTURE_MENU_ITEMS[0], chainId: 'chn_mamak_maju' }],
            pageInfo: { nextCursor: null, hasMore: false, limit: 200 },
          });
        }
        if (url.endsWith('/v1/users') && method === 'GET') {
          return jsonResponse({ items: [] });
        }
        if (url.endsWith('/v1/users') && method === 'POST') {
          const payload = JSON.parse(String(init?.body)) as Record<string, unknown>;
          createdPayloads.push(payload);
          return jsonResponse({
            userId: 'usr_mm_sup_1',
            chainId: 'chn_mamak_maju',
            email: String(payload.email),
            fullName: String(payload.fullName),
            displayInitials: 'RS',
            role: 'supervisor',
            outletIds: payload.outletIds,
            isActive: true,
          }, 201);
        }
        return jsonResponse({}, 404);
      }),
    );

    setAuthSessionForTests('ds_admin', {
      userId: 'usr_mm_ds',
      chainId: 'chn_mamak_maju',
      outletIds: ['out_mamak_01'],
      displayInitials: 'MD',
    });
    renderAt('/users');

    expect(await screen.findByText(/Mamak Maju PJ \(MMJ-01\)/i)).toBeInTheDocument();
    await user.type(screen.getByTestId('new-user-fullname'), 'Razi Supervisor');
    await user.type(screen.getByTestId('new-user-email'), 'razi.new@mamak.test');
    await user.type(screen.getByTestId('new-user-password'), 'StrongPass123!');
    await user.click(screen.getByTestId('create-user-submit-btn'));

    await waitFor(() => expect(createdPayloads.length).toBe(1));
    expect(createdPayloads[0]?.outletIds).toEqual(['out_mamak_01']);
  });

  // --- Section 8: Iteration 4 Same-User Re-Auth authEpoch Race Regressions (Probes 4a, 4b, 4c) ---

  it('keeps fresh session intact when same-user login races a stale 401 bootstrap refresh with empty queue (Probe 4a)', async () => {
    let resolveDeferredBootstrapRefresh!: (res: Response) => void;
    const deferredBootstrapRefresh = new Promise<Response>((resolve) => {
      resolveDeferredBootstrapRefresh = resolve;
    });
    let refreshCalls = 0;

    const userAProfile = {
      userId: 'usr_a',
      chainId: 'chn_kopi_kawan',
      role: 'supervisor' as const,
      outletIds: ['out_bangsar_01'],
      displayInitials: 'UA',
      assignedOutlets: [{ outletId: 'out_bangsar_01', name: 'Bangsar Kopitiam', state: 'WPKL' }],
    };
    writeOfflineSessionProfile(userAProfile);
    const epochBefore = getAuthEpoch();

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/refresh')) {
          refreshCalls += 1;
          return deferredBootstrapRefresh;
        }
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({
            accessToken: 'USER_A_FRESH_JWT',
            refreshToken: 'ref-a-fresh',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-a-fresh',
            user: {
              userId: userAProfile.userId,
              chainId: userAProfile.chainId,
              role: userAProfile.role,
              outletIds: userAProfile.outletIds,
              displayInitials: userAProfile.displayInitials,
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          return jsonResponse(userAProfile);
        }
        return jsonResponse({}, 404);
      }),
    );

    const bootstrapPromise = ensureAuthenticatedSession();
    await waitFor(() => expect(refreshCalls).toBe(1));

    // Same-user re-auth completes while bootstrap /v1/auth/refresh is still pending
    await loginWithCredentials('usera@kopi.test', 'pass1234');
    expect(getAuthEpoch()).toBeGreaterThan(epochBefore);
    expect(getAccessToken()).toBe('USER_A_FRESH_JWT');

    // Stale pre-login refresh fails with 401 -> must not wipe User A's fresh session
    resolveDeferredBootstrapRefresh(
      jsonResponse({ detail: 'Refresh token expired', code: 'REFRESH_EXPIRED' }, 401),
    );

    const resolvedSession = await bootstrapPromise;
    expect(resolvedSession?.userId).toBe('usr_a');
    expect(getAccessToken()).toBe('USER_A_FRESH_JWT');
    expect(getCurrentSession()?.userId).toBe('usr_a');
    expect(readOfflineSessionProfile()?.userId).toBe('usr_a');
    expect(isReplayPausedForReauth()).toBe(false);
  });

  it('preserves fresh JWT, unpaused replay, and queued mutations on stale 401 bootstrap race (Probe 4b)', async () => {
    let resolveDeferredBootstrapRefresh!: (res: Response) => void;
    const deferredBootstrapRefresh = new Promise<Response>((resolve) => {
      resolveDeferredBootstrapRefresh = resolve;
    });
    let refreshCalls = 0;

    const userAProfile = {
      userId: 'usr_a',
      chainId: 'chn_kopi_kawan',
      role: 'supervisor' as const,
      outletIds: ['out_bangsar_01'],
      displayInitials: 'UA',
      assignedOutlets: [{ outletId: 'out_bangsar_01', name: 'Bangsar Kopitiam', state: 'WPKL' }],
    };
    writeOfflineSessionProfile(userAProfile);
    writeStorage(STORAGE_KEYS.TODAY_PREP_STATE, {
      ...getDefaultTodayPrepState(),
      pendingMutations: [
        {
          idempotencyKey: 'mut_same_user_1',
          endpoint: '/v1/waste-logs',
          method: 'POST',
          payload: { outletId: 'out_bangsar_01', itemId: 'itm_curry_puff', qtyUnits: 2, reason: 'other' },
          createdAtMyt: `${SAMPLE_BUSINESS_DATE}T22:00:00+08:00`,
        },
      ],
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/refresh')) {
          refreshCalls += 1;
          return deferredBootstrapRefresh;
        }
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({
            accessToken: 'USER_A_FRESH_JWT',
            refreshToken: 'ref-a-fresh',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-a-fresh',
            user: {
              userId: userAProfile.userId,
              chainId: userAProfile.chainId,
              role: userAProfile.role,
              outletIds: userAProfile.outletIds,
              displayInitials: userAProfile.displayInitials,
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          return jsonResponse(userAProfile);
        }
        return jsonResponse({}, 404);
      }),
    );

    const bootstrapPromise = ensureAuthenticatedSession();
    await waitFor(() => expect(refreshCalls).toBe(1));

    await loginWithCredentials('usera@kopi.test', 'pass1234');
    expect(getAccessToken()).toBe('USER_A_FRESH_JWT');

    // Stale pre-login refresh fails with 401 -> must not pause replay or null fresh JWT
    resolveDeferredBootstrapRefresh(
      jsonResponse({ detail: 'Refresh token expired', code: 'REFRESH_EXPIRED' }, 401),
    );

    const resolvedSession = await bootstrapPromise;
    expect(resolvedSession?.userId).toBe('usr_a');
    expect(getAccessToken()).toBe('USER_A_FRESH_JWT');
    expect(isReplayPausedForReauth()).toBe(false);
    const persisted = readStorage<TodayPrepPersistedState | null>(STORAGE_KEYS.TODAY_PREP_STATE, null);
    expect(persisted?.pendingMutations.map((m) => m.idempotencyKey)).toEqual(['mut_same_user_1']);
  });

  it('prevents stale 200 bootstrap refresh from overwriting fresh same-user JWT (Probe 4c)', async () => {
    let resolveDeferredBootstrapRefresh!: (res: Response) => void;
    const deferredBootstrapRefresh = new Promise<Response>((resolve) => {
      resolveDeferredBootstrapRefresh = resolve;
    });
    let refreshCalls = 0;
    let meCalls = 0;

    const userAProfile = {
      userId: 'usr_a',
      chainId: 'chn_kopi_kawan',
      role: 'supervisor' as const,
      outletIds: ['out_bangsar_01'],
      displayInitials: 'UA',
      assignedOutlets: [{ outletId: 'out_bangsar_01', name: 'Bangsar Kopitiam', state: 'WPKL' }],
    };
    writeOfflineSessionProfile(userAProfile);

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/refresh')) {
          refreshCalls += 1;
          return deferredBootstrapRefresh;
        }
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({
            accessToken: 'USER_A_FRESH_JWT',
            refreshToken: 'ref-a-fresh',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-a-fresh',
            user: {
              userId: userAProfile.userId,
              chainId: userAProfile.chainId,
              role: userAProfile.role,
              outletIds: userAProfile.outletIds,
              displayInitials: userAProfile.displayInitials,
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          meCalls += 1;
          return jsonResponse(userAProfile);
        }
        return jsonResponse({}, 404);
      }),
    );

    const bootstrapPromise = ensureAuthenticatedSession();
    await waitFor(() => expect(refreshCalls).toBe(1));

    await loginWithCredentials('usera@kopi.test', 'pass1234');
    expect(getAccessToken()).toBe('USER_A_FRESH_JWT');
    expect(meCalls).toBe(1);

    // Stale pre-login refresh resolves 200 with STALE_USER_A_JWT -> must be discarded
    resolveDeferredBootstrapRefresh(
      jsonResponse({
        accessToken: 'STALE_USER_A_JWT',
        refreshToken: 'ref-a-stale',
        tokenType: 'Bearer',
        expiresIn: 900,
        csrfToken: 'csrf-a-stale',
        user: {
          userId: userAProfile.userId,
          chainId: userAProfile.chainId,
          role: userAProfile.role,
          outletIds: userAProfile.outletIds,
          displayInitials: userAProfile.displayInitials,
        },
      }),
    );

    const resolvedSession = await bootstrapPromise;
    expect(resolvedSession?.userId).toBe('usr_a');
    expect(getAccessToken()).toBe('USER_A_FRESH_JWT');
    expect(getCurrentSession()?.userId).toBe('usr_a');
    expect(meCalls).toBe(1);
  });

  // --- Section 9: Post-Login CSRF Cookie Preservation Regression ---

  it('preserves sisa_csrf_token cookie set by /v1/auth/login while wiping stale tenant data', async () => {
    writeStorage(STORAGE_KEYS.TODAY_PREP_STATE, {
      ...getDefaultTodayPrepState(),
      selectedOutletId: 'out_stale_prev',
    });
    window.localStorage.setItem('sisa:stale-tenant-key', 'stale-value');
    document.cookie = 'sisa_csrf_token=stale-csrf-before-login; path=/';

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/login')) {
          // Simulate browser applying Set-Cookie: sisa_csrf_token from /v1/auth/login response
          document.cookie = 'sisa_csrf_token=fresh-csrf-from-login; path=/';
          return jsonResponse({
            accessToken: 'USER_NEW_JWT',
            refreshToken: 'ref-new',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'fresh-csrf-from-login',
            user: {
              userId: 'usr_fresh',
              chainId: 'chn_mamak_maju',
              role: 'supervisor',
              outletIds: ['out_mamak_01'],
              displayInitials: 'UF',
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          return jsonResponse({
            userId: 'usr_fresh',
            chainId: 'chn_mamak_maju',
            role: 'supervisor',
            outletIds: ['out_mamak_01'],
            displayInitials: 'UF',
            assignedOutlets: [{ outletId: 'out_mamak_01', name: 'Mamak Maju', state: 'Selangor' }],
          });
        }
        return jsonResponse({}, 404);
      }),
    );

    const profile = await loginWithCredentials('sup@mamakmaju.my', 'valid-pass');
    expect(profile.userId).toBe('usr_fresh');
    expect(document.cookie).toContain('sisa_csrf_token=fresh-csrf-from-login');
    expect(window.localStorage.getItem('sisa:stale-tenant-key')).toBeNull();
    expect(window.localStorage.getItem(STORAGE_KEYS.TODAY_PREP_STATE)).toBeNull();
  });

  // --- Section 10: Tier 5 Cold-Boot Authoritative 401/403 Re-Auth Guard (GAP-T5-02) ---

  it('T5-02: cold-boot /today with offlineProfile + pendingMutations + 401 refresh redirects to /login?reauth=1 and enforces same-user vs user-switch queue handling', async () => {
    const supProfile = {
      userId: 'usr_sup_01',
      chainId: 'chn_kopi_kawan',
      role: 'supervisor' as const,
      outletIds: ['out_bangsar_01'],
      displayInitials: 'AR',
      assignedOutlets: [{ outletId: 'out_bangsar_01', name: 'Bangsar Kopitiam', state: 'WPKL' }],
    };

    const seedPendingOfflineState = () => {
      resetAuthStateForTests();
      writeOfflineSessionProfile(supProfile);
      writeStorage(STORAGE_KEYS.TODAY_PREP_STATE, {
        ...getDefaultTodayPrepState(),
        pendingMutations: [
          {
            idempotencyKey: 'cold_boot_mut_1',
            endpoint: '/v1/waste-logs',
            method: 'POST',
            payload: { outletId: 'out_bangsar_01', itemId: 'itm_curry_puff', qtyUnits: 4, reason: 'other' },
            createdAtMyt: `${SAMPLE_BUSINESS_DATE}T21:00:00+08:00`,
          },
        ],
      });
    };

    // 1. Cold-boot with authoritative 401 REFRESH_TOKEN_EXPIRED must NOT enter /today
    seedPendingOfflineState();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/refresh')) {
          return jsonResponse({ detail: 'Refresh expired', code: 'REFRESH_TOKEN_EXPIRED' }, 401);
        }
        if (url.endsWith('/v1/auth/config')) {
          return jsonResponse({ demoLoginEnabled: false, appEnv: 'production', demoAccounts: [] });
        }
        return jsonResponse({}, 404);
      }),
    );

    const firstBoot = renderAt('/today');
    await waitFor(() => {
      expect(firstBoot.router.state.location.pathname).toBe('/login');
    });
    expect(firstBoot.router.state.location.searchStr).toContain('reauth=1');
    expect(await screen.findByTestId('reauth-notice-alert')).toBeInTheDocument();
    expect(getCurrentSession()).toBeNull();
    expect(isReplayPausedForReauth()).toBe(true);
    expect(screen.queryByRole('heading', { name: /Today's Kitchen Prep List/i })).toBeNull();

    const preservedQueue = readStorage<TodayPrepPersistedState | null>(STORAGE_KEYS.TODAY_PREP_STATE, null);
    expect(preservedQueue?.pendingMutations).toHaveLength(1);

    // 2. Same-user login preserves and replays pendingMutations
    let sameUserReplayed = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/healthz')) {
          return jsonResponse({ status: 'ok', mongo: 'ok', redis: 'ok', mlflow: 'ok', timezone: 'Asia/Kuala_Lumpur' });
        }
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({
            accessToken: 'jwt-same-user-reauth',
            refreshToken: 'ref-same-2',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-same-2',
            user: {
              userId: 'usr_sup_01',
              chainId: 'chn_kopi_kawan',
              role: 'supervisor',
              outletIds: ['out_bangsar_01'],
              displayInitials: 'AR',
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          return jsonResponse(supProfile);
        }
        if (url.endsWith('/v1/waste-logs') && init?.method === 'POST') {
          sameUserReplayed = true;
          return jsonResponse({
            wasteLogId: 'wst_cold_reauth_1',
            outletId: 'out_bangsar_01',
            itemId: 'itm_curry_puff',
            businessDate: SAMPLE_BUSINESS_DATE,
            kg: 0.34,
            qtyUnits: 4,
            myrLoss: 4.4,
            reason: 'other',
            loggedAt: `${SAMPLE_BUSINESS_DATE}T21:05:00+08:00`,
          }, 201);
        }
        return jsonResponse({}, 404);
      }),
    );

    await loginWithCredentials('ali@kopikawan.my', 'valid-pass');
    await waitFor(() => expect(sameUserReplayed).toBe(true));
    await waitFor(() => {
      const afterSame = readStorage<TodayPrepPersistedState | null>(STORAGE_KEYS.TODAY_PREP_STATE, null);
      expect(afterSame?.pendingMutations).toEqual([]);
    });
    firstBoot.unmount();

    // 3. Cold-boot 401 followed by DIFFERENT-user login wipes pendingMutations first
    seedPendingOfflineState();
    let otherUserReplayed = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/v1/auth/refresh')) {
          return jsonResponse({ detail: 'Refresh expired', code: 'REFRESH_TOKEN_EXPIRED' }, 401);
        }
        if (url.endsWith('/v1/auth/config')) {
          return jsonResponse({ demoLoginEnabled: false, appEnv: 'production', demoAccounts: [] });
        }
        if (url.endsWith('/v1/auth/login')) {
          return jsonResponse({
            accessToken: 'jwt-different-user',
            refreshToken: 'ref-diff-3',
            tokenType: 'Bearer',
            expiresIn: 900,
            csrfToken: 'csrf-diff-3',
            user: {
              userId: 'usr_mmj_hq',
              chainId: 'chn_mamak_maju',
              role: 'hq_ops',
              outletIds: ['out_mamak_01'],
              displayInitials: 'MH',
            },
          });
        }
        if (url.endsWith('/v1/auth/me')) {
          return jsonResponse({
            userId: 'usr_mmj_hq',
            chainId: 'chn_mamak_maju',
            role: 'hq_ops',
            outletIds: ['out_mamak_01'],
            displayInitials: 'MH',
            assignedOutlets: [{ outletId: 'out_mamak_01', name: 'Mamak Maju', state: 'Selangor' }],
          });
        }
        if (url.endsWith('/v1/waste-logs') && init?.method === 'POST') {
          otherUserReplayed = true;
        }
        return jsonResponse({}, 404);
      }),
    );

    const secondBoot = renderAt('/today');
    await waitFor(() => {
      expect(secondBoot.router.state.location.pathname).toBe('/login');
    });
    await loginWithCredentials('hq@mamakmaju.my', 'valid-pass');
    expect(otherUserReplayed).toBe(false);
    expect(window.localStorage.getItem(STORAGE_KEYS.TODAY_PREP_STATE)).toBeNull();
    secondBoot.unmount();
  });
});
