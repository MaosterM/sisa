import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './e2e/specs',
  fullyParallel: true,
  workers: process.env.CI ? 2 : 4,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: [['list'], ['html', { open: 'never' }]],
  timeout: 45_000,
  expect: { timeout: 10_000 },
  use: {
    baseURL: 'http://127.0.0.1:4173',
    serviceWorkers: 'allow',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
    timezoneId: 'Asia/Kuala_Lumpur',
    locale: 'en-MY',
  },
  webServer: {
    command: 'npm run build && npx vite preview --host 127.0.0.1 --port 4173 --strictPort',
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: false,
    timeout: 120_000,
    env: {
      // Disable vite preview /v1 & /healthz proxy during offline Playwright suite
      VITE_API_PROXY_TARGET: '',
    },
  },
  projects: [
    {
      name: 'desktop-hq',
      use: {
        viewport: { width: 1280, height: 800 },
        hasTouch: false,
      },
    },
    {
      name: 'tablet-supervisor-portrait',
      use: {
        viewport: { width: 768, height: 1024 },
        hasTouch: true,
        isMobile: false,
      },
      testMatch: /03-today-offline|06-cross-route-pairwise|07-real-world-scenarios/,
    },
    {
      name: 'tablet-supervisor-landscape',
      use: {
        viewport: { width: 1024, height: 768 },
        hasTouch: true,
        isMobile: false,
      },
      testMatch: /03-today-offline/,
    },
  ],
});
