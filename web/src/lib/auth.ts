import { useSyncExternalStore } from 'react';
import type { QueryClient } from '@tanstack/react-query';
import {
  clearOfflineSessionProfile,
  readOfflineSessionProfile,
  registerTenantWipeHook,
  writeOfflineSessionProfile,
} from '@/lib/storage';
import type { AssignedOutletSummary, AuthSessionProfile, UserRole } from '@/types/domain';

// --- Section 1: Canonical Role RBAC Maps ---

export const ROLE_HOME_ROUTE: Record<UserRole, string> = {
  supervisor: '/today',
  hq_ops: '/forecasts',
  ds_admin: '/model-lab',
};

export const ALLOWED_ROUTES_BY_ROLE: Record<UserRole, readonly string[]> = {
  supervisor: ['/today', '/waste'],
  hq_ops: ['/today', '/forecasts', '/waste', '/model-lab', '/settings', '/onboarding'],
  ds_admin: ['/forecasts', '/model-lab', '/settings', '/onboarding', '/users'],
};

/** Resolve default landing route for a canonical Sisa role. */
export function getDefaultRouteForRole(role: UserRole): string {
  return ROLE_HOME_ROUTE[role] ?? '/today';
}

/** Check whether a canonical role is permitted to access an authenticated route path. */
export function canAccessRoute(role: UserRole, pathname: string): boolean {
  const allowed = ALLOWED_ROUTES_BY_ROLE[role];
  if (!allowed) return false;
  const normalized = pathname.replace(/\/+$/, '') || '/';
  return allowed.some((route) => normalized === route || normalized.startsWith(`${route}/`));
}

// --- Section 2: Strictly In-Memory Token & Auth Snapshot Store ---

export interface AuthSnapshot {
  isAuthenticated: boolean;
  session: AuthSessionProfile | null;
  replayPausedForReauth: boolean;
  reauthMessage: string | null;
  accessTokenPresent: boolean;
}

// Tokens live strictly in module memory (never written to localStorage, sessionStorage, or IndexedDB)
let inMemoryAccessToken: string | null = null;
let inMemoryCsrfToken: string | null = null;
let authEpoch = 0;
let sessionProfile: AuthSessionProfile | null = null;
let replayPausedForReauth = false;
let reauthMessage: string | null = null;

let registeredQueryClient: QueryClient | undefined;
let loginNavigator: ((options?: { reauth?: boolean; redirect?: string }) => void) | null = null;
let sameUserReauthHandler: (() => Promise<unknown> | unknown) | null = null;

const listeners = new Set<() => void>();
let cachedSnapshot: AuthSnapshot = {
  isAuthenticated: false,
  session: null,
  replayPausedForReauth: false,
  reauthMessage: null,
  accessTokenPresent: false,
};

function rebuildSnapshot(): void {
  cachedSnapshot = {
    isAuthenticated: sessionProfile !== null,
    session: sessionProfile,
    replayPausedForReauth,
    reauthMessage,
    accessTokenPresent: inMemoryAccessToken !== null,
  };
  for (const listener of listeners) {
    listener();
  }
}

export function getAccessToken(): string | null {
  return inMemoryAccessToken;
}

export function getAuthEpoch(): number {
  return authEpoch;
}

/** Advance authEpoch to invalidate pre-login in-flight refreshes on same-user re-auth without touching offline storage. */
export function advanceAuthEpoch(): number {
  authEpoch += 1;
  return authEpoch;
}

/** Read double-submit CSRF token from document.cookie, falling back to in-memory value. */
export function getCsrfToken(): string | null {
  if (typeof document !== 'undefined' && typeof document.cookie === 'string') {
    const pairs = document.cookie.split(';');
    for (const pair of pairs) {
      const idx = pair.indexOf('=');
      if (idx === -1) continue;
      const name = pair.slice(0, idx).trim();
      if (name === 'sisa_csrf_token') {
        const rawVal = pair.slice(idx + 1).trim();
        try {
          return decodeURIComponent(rawVal);
        } catch {
          return rawVal;
        }
      }
    }
  }
  return inMemoryCsrfToken;
}

/** Store fresh in-memory access and fallback CSRF tokens; passing null clears tokens & advances epoch. */
export function setAuthTokens(accessToken: string | null, csrfToken?: string | null): void {
  if (accessToken === null) {
    inMemoryAccessToken = null;
    inMemoryCsrfToken = null;
    authEpoch += 1;
  } else {
    inMemoryAccessToken = accessToken;
    if (typeof csrfToken === 'string' && csrfToken.length > 0) {
      inMemoryCsrfToken = csrfToken;
    }
  }
  rebuildSnapshot();
}

export function getCurrentSession(): AuthSessionProfile | null {
  return sessionProfile;
}

export function setSessionProfile(profile: AuthSessionProfile | null): void {
  sessionProfile = profile;
  rebuildSnapshot();
}

export function isReplayPausedForReauth(): boolean {
  return replayPausedForReauth;
}

export function markReplayPausedForReauth(
  message = 'Session expired while offline. Re-authenticate as the same operator to sync queued changes, or logout to wipe this tablet.',
): void {
  inMemoryAccessToken = null;
  inMemoryCsrfToken = null;
  authEpoch += 1;
  replayPausedForReauth = true;
  reauthMessage = message;
  if (!sessionProfile) {
    sessionProfile = readOfflineSessionProfile();
  }
  rebuildSnapshot();
}

export function clearReplayPausedForReauth(): void {
  if (!replayPausedForReauth && reauthMessage === null) return;
  replayPausedForReauth = false;
  reauthMessage = null;
  rebuildSnapshot();
}

/** Clear all in-memory auth tokens, session metadata, and re-auth flags. */
export function clearInMemoryAuth(): void {
  inMemoryAccessToken = null;
  inMemoryCsrfToken = null;
  sessionProfile = null;
  replayPausedForReauth = false;
  reauthMessage = null;
  authEpoch += 1;
  rebuildSnapshot();
}

// Register memory wipe hook so storage.clearAllTenantAndUserState() always zeroes auth memory first
registerTenantWipeHook(clearInMemoryAuth);

// --- Section 3: React Subscription Hook & Lifecycle Hooks ---

function subscribeAuth(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getAuthSnapshot(): AuthSnapshot {
  return cachedSnapshot;
}

export function useAuthSession(): AuthSnapshot {
  return useSyncExternalStore(subscribeAuth, getAuthSnapshot, getAuthSnapshot);
}

export function setRegisteredQueryClient(queryClient: QueryClient | undefined): void {
  registeredQueryClient = queryClient;
}

export function getRegisteredQueryClient(): QueryClient | undefined {
  return registeredQueryClient;
}

export function registerLoginNavigator(
  fn: ((options?: { reauth?: boolean; redirect?: string }) => void) | null,
): void {
  loginNavigator = fn;
}

export function navigateToLogin(options?: { reauth?: boolean; redirect?: string }): void {
  loginNavigator?.(options);
}

export function registerSameUserReauthHandler(
  fn: (() => Promise<unknown> | unknown) | null,
): void {
  sameUserReauthHandler = fn;
}

export function triggerSameUserReauth(): void {
  void sameUserReauthHandler?.();
}

// --- Section 4: Deterministic Vitest Auth Helpers (Test Use Only) ---

const DEFAULT_TEST_OUTLETS: AssignedOutletSummary[] = [
  { outletId: 'out_bangsar_01', name: 'Bangsar Kopitiam', state: 'WPKL' },
  { outletId: 'out_ss2_05', name: 'SS2 Kopitiam', state: 'Selangor' },
];

/** Seed in-memory Bearer token and PII-free AuthSessionProfile in Vitest unit/integration tests. */
export function setAuthSessionForTests(
  role: UserRole = 'hq_ops',
  overrides: Partial<AuthSessionProfile> = {},
  token = 'test-jwt-access-token',
): AuthSessionProfile {
  const outletIds =
    overrides.outletIds ??
    (role === 'supervisor'
      ? ['out_bangsar_01', 'out_ss2_05']
      : ['out_bangsar_01', 'out_klcc_02', 'out_gtown_03', 'out_kb_04', 'out_ss2_05']);

  const profile: AuthSessionProfile = {
    userId:
      overrides.userId ??
      (role === 'supervisor'
        ? 'usr_sup_01'
        : role === 'ds_admin'
          ? 'usr_ds_01'
          : 'usr_hq_01'),
    chainId: overrides.chainId ?? 'chn_kopi_kawan',
    role,
    outletIds,
    displayInitials:
      overrides.displayInitials ??
      (role === 'supervisor' ? 'AR' : role === 'ds_admin' ? 'FH' : 'ML'),
    assignedOutlets:
      overrides.assignedOutlets ??
      DEFAULT_TEST_OUTLETS.filter((o) => outletIds.includes(o.outletId)),
  };

  setAuthTokens(token, 'test-csrf-token');
  writeOfflineSessionProfile(profile);
  setSessionProfile(profile);
  clearReplayPausedForReauth();
  return profile;
}

export function resetAuthStateForTests(): void {
  clearInMemoryAuth();
  clearOfflineSessionProfile();
  registeredQueryClient = undefined;
}
