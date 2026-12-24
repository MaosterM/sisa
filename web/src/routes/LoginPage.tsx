import { useState } from 'react';
import { Link, useNavigate, useSearch } from '@tanstack/react-router';
import { useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ChefHat, KeyRound, LogIn, Trash2 } from 'lucide-react';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
} from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { loginWithCredentials, logoutAndWipe, SisaApiHttpError } from '@/lib/api';
import { canAccessRoute, getDefaultRouteForRole, useAuthSession } from '@/lib/auth';
import { useAuthConfig, useTodayMeta } from '@/lib/queries';
import type { DemoAccountSummary } from '@/types/domain';

// --- Section 1: Non-Prod Showcase Password Constant (Disabled in Production by Backend) ---

const SHOWCASE_DEMO_PASSWORD =
  (import.meta.env.VITE_DEMO_USER_PASSWORD as string | undefined)?.trim() ||
  'dev-only-sisa-demo-password';

// --- Section 2: Login Page Component ---

/**
 * Authenticated entry view (/login) styled with Kopitiam tokens and zero decorative animations.
 * Showcase quick-login helpers render ONLY when backend /v1/auth/config enables demoLoginEnabled.
 */
export function LoginPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const search = useSearch({ strict: false }) as {
    redirect?: string;
    reauth?: string | number;
  };
  const { session, replayPausedForReauth } = useAuthSession();
  const { data: authConfig } = useAuthConfig();
  const { data: todayMeta } = useTodayMeta();

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const pendingCount = todayMeta.pendingMutations.length;
  const showReauthNotice =
    (search.reauth === '1' || search.reauth === 1 || replayPausedForReauth) &&
    pendingCount > 0;
  const demoAccounts =
    authConfig?.demoLoginEnabled === true && Array.isArray(authConfig.demoAccounts)
      ? authConfig.demoAccounts
      : [];

  const navigateAfterLogin = async (
    role: 'supervisor' | 'hq_ops' | 'ds_admin',
  ) => {
    const requested = typeof search.redirect === 'string' ? search.redirect : '';
    const target =
      requested && canAccessRoute(role, requested)
        ? requested
        : getDefaultRouteForRole(role);
    await navigate({ to: target });
  };

  const handlePasswordLogin = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!email.trim() || !password) return;
    setErrorMessage(null);
    setIsSubmitting(true);
    try {
      const profile = await loginWithCredentials(email, password);
      await navigateAfterLogin(profile.role);
    } catch (err) {
      if (err instanceof SisaApiHttpError) {
        setErrorMessage(err.detail);
      } else {
        setErrorMessage(
          err instanceof Error ? err.message : 'Unable to sign in right now.',
        );
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleDemoAccountLogin = async (account: DemoAccountSummary) => {
    setErrorMessage(null);
    setIsSubmitting(true);
    try {
      const profile = await loginWithCredentials(
        account.email,
        SHOWCASE_DEMO_PASSWORD,
      );
      await navigateAfterLogin(profile.role);
    } catch (err) {
      if (err instanceof SisaApiHttpError) {
        setErrorMessage(err.detail);
      } else {
        setErrorMessage(
          err instanceof Error ? err.message : 'Demo login request failed.',
        );
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleWipeTablet = async () => {
    await logoutAndWipe(queryClient);
    setErrorMessage(null);
    await navigate({ to: '/login', search: {} });
  };

  return (
    <div
      data-auth-shell="true"
      className="flex min-h-screen flex-col bg-marble text-kopi"
    >
      <header className="border-b border-kopi/20 bg-kopi text-marble">
        <div className="mx-auto flex max-w-5xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <Link
            to="/"
            className="inline-flex items-center gap-2 font-display text-lg font-bold text-marble"
          >
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-amber text-kopi">
              <ChefHat className="h-4 w-4" aria-hidden="true" />
            </span>
            <span>SISA OPS</span>
          </Link>
          <div className="flex items-center gap-2">
            <Badge variant="warning" className="font-tabular">
              MYT · UTC+8
            </Badge>
            <Button
              asChild
              variant="outline"
              size="sm"
              className="border-marble/30 bg-transparent text-marble hover:bg-marble/10 hover:text-marble"
            >
              <Link to="/">Public Overview</Link>
            </Button>
          </div>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-xl flex-1 flex-col justify-center px-4 py-10 sm:px-6">
        <div className="space-y-5">
          {showReauthNotice && (
            <Alert
              variant="warning"
              role="alert"
              data-testid="reauth-notice-alert"
              className="border-2 border-kopi bg-amber text-kopi"
            >
              <AlertTriangle className="mt-0.5 h-5 w-5 text-kopi" aria-hidden="true" />
              <AlertTitle className="font-bold text-kopi">
                Offline Queue Paused ({pendingCount} Pending)
              </AlertTitle>
              <AlertDescription className="space-y-3 text-kopi">
                <p>
                  Sign back in as the same operator (
                  <span className="font-tabular font-semibold">
                    {session?.displayInitials ?? 'active shift'}
                  </span>
                  ) to resume syncing queued checkoffs and waste logs. Signing in as a
                  different user wipes all cached tablet data first.
                </p>
                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  className="min-h-11"
                  data-testid="login-wipe-tablet-btn"
                  onClick={handleWipeTablet}
                >
                  <Trash2 className="h-4 w-4" aria-hidden="true" />
                  <span>Discard &amp; Wipe Tablet</span>
                </Button>
              </AlertDescription>
            </Alert>
          )}

          <Card className="border-kopi/20 bg-porcelain">
            <CardHeader className="space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="outline" className="font-tabular">
                  Authenticated Workspace
                </Badge>
                <Badge variant="secondary" className="font-tabular">
                  Cookie + Bearer JWT
                </Badge>
              </div>
              <h1 className="font-display text-2xl font-bold text-kopi sm:text-3xl">
                Sign in to Sisa Ops
              </h1>
              <CardDescription>
                Access your chain&apos;s MYT kitchen prep lists, Newsvendor forecasts,
                and waste telemetry.
              </CardDescription>
            </CardHeader>

            <CardContent className="space-y-6">
              {errorMessage && (
                <Alert
                  variant="destructive"
                  role="alert"
                  data-testid="login-error-alert"
                >
                  <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                  <AlertTitle>Authentication Failed</AlertTitle>
                  <AlertDescription>{errorMessage}</AlertDescription>
                </Alert>
              )}

              <form onSubmit={handlePasswordLogin} className="space-y-4">
                <div className="space-y-1.5">
                  <label
                    htmlFor="login-email"
                    className="block text-xs font-semibold uppercase tracking-wide text-pass"
                  >
                    Work Email
                  </label>
                  <Input
                    id="login-email"
                    type="email"
                    required
                    autoComplete="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="operator@chain.my"
                    className="min-h-11"
                    data-testid="login-email-input"
                  />
                </div>

                <div className="space-y-1.5">
                  <label
                    htmlFor="login-password"
                    className="block text-xs font-semibold uppercase tracking-wide text-pass"
                  >
                    Password
                  </label>
                  <Input
                    id="login-password"
                    type="password"
                    required
                    autoComplete="current-password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="Enter your password"
                    className="min-h-11"
                    data-testid="login-password-input"
                  />
                </div>

                <Button
                  type="submit"
                  size="lg"
                  disabled={isSubmitting || !email.trim() || !password}
                  className="min-h-12 w-full"
                  data-testid="login-submit-btn"
                >
                  <LogIn className="h-4 w-4" aria-hidden="true" />
                  <span>{isSubmitting ? 'Signing in...' : 'Sign In'}</span>
                </Button>
              </form>

              {/* Non-Production Showcase Quick-Login Helpers (Gated by /v1/auth/config) */}
              {demoAccounts.length > 0 && (
                <div
                  className="space-y-3 border-t border-kopi/15 pt-5"
                  data-testid="demo-login-section"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-pass">
                      <KeyRound className="h-3.5 w-3.5" aria-hidden="true" />
                      Non-Production Showcase Quick Login
                    </span>
                    <Badge variant="warning" className="font-tabular text-[11px]">
                      {authConfig?.appEnv ?? 'dev'}
                    </Badge>
                  </div>

                  <div className="grid gap-2 sm:grid-cols-2">
                    {demoAccounts.map((acct) => (
                      <Button
                        key={`${acct.chainId}-${acct.email}`}
                        type="button"
                        variant="outline"
                        disabled={isSubmitting}
                        onClick={() => handleDemoAccountLogin(acct)}
                        data-testid={`demo-login-${acct.userId ?? `${acct.chainId}-${acct.role}`}`}
                        className="min-h-12 h-auto justify-between px-3 py-2 text-left"
                      >
                        <div className="min-w-0">
                          <div className="truncate text-xs font-bold text-kopi">
                            {acct.label ?? acct.role}
                          </div>
                          <div className="font-tabular truncate text-[11px] text-pass">
                            {acct.chainId} · {acct.role}
                          </div>
                        </div>
                        {acct.displayInitials && (
                          <Badge variant="secondary" className="font-tabular shrink-0">
                            {acct.displayInitials}
                          </Badge>
                        )}
                      </Button>
                    ))}
                  </div>
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      </main>
    </div>
  );
}
